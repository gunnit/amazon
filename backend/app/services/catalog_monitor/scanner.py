"""Daily catalogue scan: live content, traffic lights, content and variation anomalies (R1-R3).

For every active product of an account (Seller or Vendor) the scan reads
Catalog Items; Listings Items when a seller id or vendor code and a SKU are
known; published A+ documents when the account has A+ access. Fields a
Listings or A+ call could not supply today are carried forward from the
previous version, so a failed call never looks like a change. The scan then
stores a version (a new row only when the content hash changes), today's R1
evaluation as a ``ListingQualitySnapshot``, and opens, touches or resolves:

* ``content_changed`` anomalies against the approved baseline (R3), one per
  ``FieldChange.field``;
* variation anomalies against the stored families (R2): ``child_detached``
  and ``unexpected_child`` on the child ASIN, ``family_broken`` and
  ``theme_changed`` on the parent ASIN, all with field ``parent:<parent ASIN>``.
  An ASIN whose Catalog payload came without relationships, or could not be
  read, is unknown: it neither opens nor resolves a variation anomaly.

A product that fails is counted and the scan moves on: each product's writes run
in a savepoint and are committed at once, and no Amazon call or image download
happens while a transaction is open. Only light family data is kept per ASIN
until the family pass, and baselines are read product by product, so memory does
not grow with the catalogue. ``run_catalog_scan_all`` (scheduler; only with CATALOG_SCAN_ENABLED,
for CATALOG_SCAN_ACCOUNT_IDS) and ``start_account_scan`` ("Scan now", background
thread, always available) never raise; their state lives in process memory,
keyed by account id.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional
from uuid import UUID

from sqlalchemy import func, select

from app.config import settings
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.catalog_monitor import CatalogAnomaly, CatalogScanCheckpoint
from app.models.listing_quality import ListingQualitySnapshot
from app.models.product import Product
from app.services.catalog_monitor.baselines import SOURCE_LIVE
from app.services.catalog_monitor.capabilities import listing_seller_id
from app.services.catalog_monitor.clients import (
    ClientFactory,
    default_client_factory,
    load_organization,
)
from app.services.catalog_monitor.content import (
    ListingContent,
    carry_forward,
    content_from_catalog,
    content_from_dict,
    merge_listing,
    quality_from_listing,
    with_aplus,
)
from app.services.catalog_monitor.diff import diff_content, diff_family
from app.services.catalog_monitor.images import (
    ImageAnalysis,
    cached_image_analysis,
    download_and_analyze,
    store_image_analysis,
)
from app.services.catalog_monitor.keywords import resolve_main_keywords
from app.services.catalog_monitor.listing_health import listing_health_observation
from app.services.catalog_monitor.ptd import ProductTypeDefinitionService, fetch_definition
from app.services.catalog_monitor.repository import CatalogMonitorRepository
from app.services.catalog_monitor.rule_config import resolve_rule_configs
from app.services.catalog_monitor.rules import RuleContext, evaluate_listing
from app.services.extraction_runner import (
    _make_local_session_factory,
    _run_per_account_job,
    list_active_account_ids,
)

logger = logging.getLogger(__name__)

MAX_RECORDED_ERRORS = 50
# Catalog, Listings and A+ use different operations from the Seller/Vendor
# Reports jobs. A long report must neither suppress the scan nor wait for it.
_CATALOG_SCAN_LOCK = threading.Lock()
CATALOG_BATCH_SIZE = 20
CONTENT_CHANGED = "content_changed"
CATALOG_MISSING = "catalog_missing"
CATALOG_ITEM_FIELD = "catalog_item"
VARIATION_KINDS = frozenset(
    {"child_detached", "family_broken", "unexpected_child", "theme_changed"}
)
_FIELD_MAX_LENGTH = 80  # catalog_anomalies.field


class CatalogItemNotFound(LookupError):
    """A single-ASIN Catalog Items request explicitly returned NOT_FOUND."""


def _confirmed_missing(exc: AmazonAPIError) -> bool:
    # The SP-API wrapper carries the HTTP status, the SDK cause carries Amazon's
    # error code. A generic HTTP 404 (e.g. a bad endpoint) is not sufficient.
    code = str(exc.error_code)
    if code in {"NOT_FOUND", "NotFound"}:
        return True
    return code == "404" and getattr(exc.__cause__, "amzn_code", None) in {"NOT_FOUND", "NotFound"}


def family_field(parent_asin: str) -> str:
    """Anomaly ``field`` of every variation finding of one family."""
    return f"parent:{parent_asin}"


@dataclass
class ScanSummary:
    """Counts for one account scan; ``scanned`` counts products read and stored."""

    account_id: UUID
    scanned: int = 0
    new_versions: int = 0
    failed: int = 0
    anomalies_opened: int = 0
    anomalies_resolved: int = 0
    errors: list[str] = field(default_factory=list)
    total: int = 0
    listings_read: int = 0
    aplus_read: int = 0
    listings_reasons: dict[str, int] = field(default_factory=dict)
    aplus_reasons: dict[str, int] = field(default_factory=dict)
    failed_families: int = 0

    def record_reads(self, fetched: _Fetched) -> None:
        self.listings_read += int(fetched.listing_fetched)
        self.aplus_read += int(fetched.aplus_quality is not None)
        for reason, counts in ((fetched.listings_reason, self.listings_reasons),
                               (fetched.aplus_reason, self.aplus_reasons)):
            if reason:
                counts[reason] = counts.get(reason, 0) + 1

    def record_error(self, label: str, exc: Exception) -> None:
        if len(self.errors) < MAX_RECORDED_ERRORS:
            self.errors.append(f"{label}: {type(exc).__name__}")

    def to_dict(self) -> dict:
        data = asdict(self)
        data["account_id"] = str(self.account_id)
        return data


@dataclass(frozen=True)
class FamilyView:
    """What the variation check needs of an ASIN's live content, and nothing more.

    Kept for every scanned ASIN until the family pass: a full ``ListingContent``
    (10-30 KB of Catalog data each) would grow with the catalogue.
    """

    parent_asins: tuple[str, ...]
    child_asins: tuple[str, ...]
    variation_theme: Optional[str]


def family_view(content: ListingContent) -> FamilyView:
    return FamilyView(
        tuple(content.parent_asins), tuple(content.child_asins), content.variation_theme
    )


def _relationships_known(payload: dict, marketplace_id: str) -> bool:
    relationships = payload.get("relationships")
    return isinstance(relationships, list) and (
        not relationships
        or any(
            isinstance(block, dict)
            and block.get("marketplaceId") == marketplace_id
            and isinstance(block.get("relationships"), list)
            for block in relationships
        )
    )


@dataclass
class _Run:
    """Per-scan state shared by the product loop and the family pass."""

    account: Any
    client: Any
    marketplace_id: str
    seller_id: Optional[str]
    aplus_blocked: Optional[str]
    keywords: dict[str, str]
    overrides: list
    now: datetime
    day: date
    summary: ScanSummary
    # asin -> {(kind, field): anomaly}, loaded once per scan
    open: dict[str, dict[tuple[str, str], Any]]
    # family data used for variation decisions; None = unknown
    live: dict[str, Optional[FamilyView]] = field(default_factory=dict)
    images: dict[str, ImageAnalysis] = field(default_factory=dict)
    batch_skus: dict[str, str] = field(default_factory=dict)
    lookup_reason: Optional[str] = None
    temporary_vendor: bool = False
    required: dict[str, Optional[list[str]]] = field(default_factory=dict)


@dataclass
class _Fetched:
    """One product's Amazon answers, read before any transaction is opened."""

    content: ListingContent
    relationships_known: bool
    listing_fetched: bool
    listing_for_version: bool
    aplus_quality: dict | None
    listing_health: dict
    listing_checked_at: datetime
    quality_content: ListingContent
    listings_reason: Optional[str]
    aplus_reason: Optional[str]


@dataclass
class _Lookups:
    """What the database already knows about a product, read in one short transaction."""

    baseline: Optional[ListingContent]
    image_url: Optional[str]
    image: Optional[ImageAnalysis]  # cached analysis; None = download needed (or no image)
    product_type: Optional[str]
    required: Optional[list[str]]  # fresh or stale cache; None = unknown
    required_fresh: bool


def _index_open(rows: dict[tuple[str, str, str], Any]) -> dict[str, dict[tuple[str, str], Any]]:
    index: dict[str, dict[tuple[str, str], Any]] = defaultdict(dict)
    for (asin, kind, field_name), anomaly in rows.items():
        index[asin][(kind, field_name)] = anomaly
    return index


def _read_reason(exc: Exception) -> str:
    """Return only safe, localized reason keys to the dashboard."""
    code = str(getattr(exc, "error_code", "") or "").lower()
    if code in {"401", "403", "forbidden", "unauthorized", "accessdenied", "access_denied"}:
        return "access_denied"
    if code in {"429", "throttled", "quotaexceeded", "toomanyrequests"}:
        return "rate_limited"
    return "incomplete" if isinstance(exc, (ValueError, LookupError)) else "read_failed"


def _aplus_blocked(capability: Any, now: datetime) -> Optional[str]:
    """A missing manual check or a failed sample must not disable all future scans."""
    access = (getattr(capability, "results", None) or {}).get("aplus") or {}
    if access.get("ok") or not access.get("error"):
        return None
    checked = getattr(capability, "checked_at", None)
    if checked is not None:
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        if now - checked >= timedelta(days=1):
            return None
    if re.search(r"\b(denied|forbidden|unauthorized|accessdenied|401|403)\b", str(access["error"]), re.I):
        return "access_denied"
    return None


def _main_image_url(content: ListingContent) -> Optional[str]:
    if not content.images or content.images[0].variant != "MAIN":
        return None
    return content.images[0].url


class CatalogScanService:
    """Scans an account product by product.

    Each product runs in three steps so that no SP-API call or image download
    happens while a database transaction is open: Amazon (Catalog, Listings,
    A+), then the stored data it needs (previous version, baseline, image and
    product type caches) in one short read, then the missing product type
    definition and image download, then the writes in a savepoint, committed at
    once. The family pass works the same way.
    """

    def __init__(
        self,
        db,
        repo: Optional[CatalogMonitorRepository] = None,
        client_factory: ClientFactory = default_client_factory,
        image_fetch: Optional[Callable[[str], Awaitable[bytes]]] = None,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], date] = date.today,
        recover_families: bool = False,
    ):
        self.db = db
        self.repo = repo or CatalogMonitorRepository(db)
        self.client_factory = client_factory
        self.image_fetch = image_fetch
        self.sleep = sleep
        self.today = today
        self.recover_families = recover_families
        self.ptd = ProductTypeDefinitionService(db)
        self._catalog_calls = 0

    async def scan_account(self, account, asins: Optional[list[str]] = None) -> ScanSummary:
        """Scan the account's active products (or only ``asins``); commits product by product."""
        organization = await load_organization(self.db, account)
        client = self.client_factory(account, organization)
        capability = await self.repo.capability(account.id)
        products = [p for p in await self.repo.products_to_scan(account.id) if p.asin]
        family_scope = {p.asin for p in products} if self.recover_families else None
        if asins is not None:
            wanted = set(asins)
            products = [p for p in products if p.asin in wanted]

        now = datetime.now(timezone.utc)
        run = _Run(
            account=account,
            client=client,
            marketplace_id=account.marketplace_id,
            seller_id=listing_seller_id(account, capability),
            aplus_blocked=_aplus_blocked(capability, now),
            keywords=await resolve_main_keywords(self.db, account.id, products),
            overrides=await self.repo.rule_overrides(account.organization_id),
            now=now,
            day=self.today(),
            summary=ScanSummary(account_id=account.id, total=len(products)),
            open=_index_open(await self.repo.open_anomalies(account.id)),
        )
        self._catalog_calls = 0

        _progress(run.summary)
        last_read = 0.0
        for start in range(0, len(products), CATALOG_BATCH_SIZE):
            batch = products[start:start + CATALOG_BATCH_SIZE]
            await self.db.commit()
            if start == 0 and capability is None and account.account_type == AccountType.VENDOR:
                # Resolve at most once, outside any transaction. An unchecked
                # account can score listings without enabling edits or restores.
                try:
                    run.seller_id = client.resolve_vendor_code()
                    run.temporary_vendor = bool(run.seller_id)
                    if not run.seller_id:
                        run.lookup_reason = "missing_identity"
                except Exception as exc:
                    run.lookup_reason = _read_reason(exc)
            cached = self._fetch_batch(run, batch)
            run.batch_skus = self._listing_codes(run, batch)
            for product in batch:
                # Cached Catalog rows must not burst through the Listings/A+ quota.
                if product.asin in cached and (
                    not run.aplus_blocked or (run.seller_id and (product.sku or product.asin in run.batch_skus))
                ):
                    delay = settings.CATALOG_SCAN_REQUEST_INTERVAL_S - (time.monotonic() - last_read)
                    if delay > 0:
                        self.sleep(delay)
                last_read = time.monotonic()
                await self._scan_product(run, product, cached.pop(product.asin, None))
                _progress(run.summary)
        # A crash can occur after the last product commit and before any
        # variation checks. Recover relationships for all affected families
        # without downloading listings, images or A+ documents a second time.
        await self._check_families(
            run, scanned=family_scope if family_scope is not None else {p.asin for p in products},
            subset=asins is not None and family_scope is None,
        )
        await self.db.commit()

        s = run.summary
        logger.info(
            "Catalog scan %s: %d scanned, %d failed, %d new versions, %d anomalies opened, "
            "%d resolved, %d Listings reads, %d A+ reads",
            account.id, s.scanned, s.failed, s.new_versions, s.anomalies_opened,
            s.anomalies_resolved, s.listings_read, s.aplus_read,
        )
        return s

    # ---- one product ----

    @staticmethod
    def _listing_codes(run: _Run, batch) -> dict[str, str]:
        """Use only unambiguous current Listings matches to score products without SKUs."""
        lookup = getattr(run.client, "search_listings_by_asins", None)
        if not lookup or not run.seller_id or run.lookup_reason in {"access_denied", "rate_limited"}:
            return {}
        run.lookup_reason = None
        wanted = [p.asin for p in batch if not p.sku and re.fullmatch(r"[A-Z0-9]{10}", p.asin)]
        if not wanted:
            return {}
        by_asin, by_sku = defaultdict(set), defaultdict(set)
        try:
            for row in lookup(run.seller_id, wanted):
                sku = row.get("sku")
                if not isinstance(sku, str) or not sku.strip():
                    continue
                for summary in row.get("summaries") or []:
                    asin = summary.get("asin")
                    if asin and summary.get("marketplaceId") == run.marketplace_id:
                        by_asin[asin].add(sku)
                        by_sku[sku.casefold()].add(asin)
        except Exception as exc:
            run.lookup_reason = _read_reason(exc)
            return {}
        return {
            asin: sku for asin in wanted if len(by_asin[asin]) == 1
            for sku in by_asin[asin] if len(by_sku[sku.casefold()]) == 1
        }

    def _fetch_batch(self, run: _Run, products) -> dict:
        """Only reuse complete, marketplace-specific rows from Catalog search.

        A missing section in search can look like a removed image or a detached
        child. Re-read such ASINs individually before making those decisions.
        """
        read = getattr(run.client, "get_catalog_metrics_batch", None)
        ids = [p.asin for p in products if re.fullmatch(r"[A-Z0-9]{10}", p.asin)]
        if not read or len(ids) < 2:
            return {}
        if self._catalog_calls:
            self.sleep(settings.CATALOG_SCAN_REQUEST_INTERVAL_S)
        self._catalog_calls += 1
        try:
            rows = read(ids, full=True)
            return {
                asin: row for asin, row in rows.items()
                if asin in ids and isinstance(row, dict) and row.get("asin") == asin
                and isinstance(row.get("attributes"), dict) and row["attributes"]
                and _relationships_known(row, run.marketplace_id)
                and all(any(isinstance(entry, dict) and entry.get("marketplaceId") == run.marketplace_id
                            for entry in row.get(key) or [])
                        for key in ("summaries", "productTypes", "images", "classifications"))
            }
        except Exception as exc:
            logger.warning("Catalog search unavailable for %s (%s), using individual reads",
                           run.account.id, type(exc).__name__)
            return {}

    async def _scan_product(self, run: _Run, product, prefetched: Optional[dict] = None) -> None:
        asin = product.asin
        writing = False
        try:
            await self.db.commit()  # no transaction stays open while Amazon answers
            try:
                fetched = self._fetch_live(run, product, prefetched)
            except CatalogItemNotFound as exc:
                # Preserve all earlier content, scores, family evidence and alerts.
                # This observation is independent of operator-approved baselines.
                writing = True
                async with self.db.begin_nested():
                    _, created = await self.repo.open_or_touch_anomaly(
                        run.account.id, asin, CATALOG_MISSING, CATALOG_ITEM_FIELD, None,
                        {"code": "NOT_FOUND", "marketplace_id": run.marketplace_id}, run.now,
                    )
                await self.db.commit()
                run.summary.anomalies_opened += int(created)
                run.summary.failed += 1
                run.summary.record_error(asin, exc)
                run.live[asin] = None
                logger.warning("Catalog item %s not found for account %s", asin, run.account.id)
                return
            async with self.db.begin_nested():
                content = await self._with_previous(run, asin, fetched)
                lookups = await self._lookups(run, asin, content)
            await self.db.commit()
            image, required, definition = await self._fetch_missing(run, lookups)
            configs = resolve_rule_configs(run.overrides, run.marketplace_id, content.product_type)
            ctx = RuleContext(
                main_keyword=run.keywords.get(asin),
                required_attributes=required,
                main_image=image,
                aplus_breakdown=fetched.aplus_quality or {},
                aplus_reason=fetched.aplus_reason,
                listings_reason=fetched.listings_reason,
            )
            # Baselines from previous releases store publish records, not module counts.
            # Keep their comparison stable and score today's actual document separately.
            aplus = fetched.aplus_quality or {}
            # A carried-forward keyword must not turn a failed read green.
            quality_content = with_aplus(
                fetched.quality_content, aplus.get("aplus_module_count"), fetched.aplus_quality is not None
            )
            evaluation = evaluate_listing(quality_content, ctx, configs)
            writing = True
            async with self.db.begin_nested():
                await self._store_fetched(run, lookups, definition)
                _, is_new = await self.repo.save_version(run.account.id, asin, content, run.now)
                await self.repo.save_quality_snapshot(
                    run.account.id, asin, evaluation, run.day, fetched.listing_health, fetched.listing_checked_at,
                )
                opened, resolved = await self._sync_content_anomalies(
                    run, asin, content, lookups.baseline, fetched.aplus_quality is not None
                )
            await self.db.commit()
        except Exception as exc:  # noqa: BLE001 - one product never stops the scan
            run.live[asin] = None
            run.summary.failed += 1
            run.summary.record_error(asin, exc)
            logger.warning(
                "Catalog scan of %s for account %s failed: %s", asin, run.account.id, exc
            )
            if writing:
                # The savepoint rollback expired the anomalies it touched; reload them.
                run.open = _index_open(await self.repo.open_anomalies(run.account.id))
            return
        run.summary.scanned += 1
        run.summary.record_reads(fetched)
        run.summary.new_versions += int(is_new)
        run.summary.anomalies_opened += opened
        run.summary.anomalies_resolved += resolved
        run.live[asin] = family_view(content) if fetched.relationships_known else None

    def _catalog_item(self, client, asin: str) -> dict:
        """One Catalog Items call, spaced from the previous one to respect the rate limit."""
        if self._catalog_calls:
            self.sleep(settings.CATALOG_SCAN_REQUEST_INTERVAL_S)
        self._catalog_calls += 1
        try:
            payload = client.get_catalog_item_full(asin)
        except AmazonAPIError as exc:
            if _confirmed_missing(exc):
                raise CatalogItemNotFound(asin) from exc
            raise
        if not payload or payload.get("asin") != asin:
            raise LookupError("Catalog Items returned no matching ASIN")
        return payload

    def _fetch_live(self, run: _Run, product, prefetched: Optional[dict] = None) -> _Fetched:
        """Today's Amazon content: Catalog, then Listings and A+ when available. No database."""
        asin = product.asin
        payload = prefetched or self._catalog_item(run.client, asin)
        summaries = payload.get("summaries") or []
        if summaries and not any(s.get("marketplaceId") == run.marketplace_id for s in summaries):
            raise LookupError("Catalog Items returned another marketplace")
        if not summaries and (CATALOG_MISSING, CATALOG_ITEM_FIELD) in run.open.get(asin, {}):
            raise LookupError("Missing item recovery requires a matching marketplace summary")
        relationships_known = _relationships_known(payload, run.marketplace_id)
        content = content_from_catalog(payload, run.marketplace_id)
        del payload

        listing_fetched = False
        sku = product.sku or run.batch_skus.get(asin)
        listings_reason = run.lookup_reason or ("missing_sku" if not sku else "missing_identity")
        listing = None
        if run.seller_id and sku:
            listings_reason = "incomplete"
            try:
                listing = run.client.get_listing(run.seller_id, sku)
                if listing:
                    summaries = listing.get("summaries") or []
                    if (run.temporary_vendor or not product.sku) and (listing.get("sku") != sku or not any(
                        s.get("marketplaceId") == run.marketplace_id and s.get("asin") == asin for s in summaries
                    )):
                        raise LookupError("Unconfirmed listing identity")
                    if ((listing.get("sku") and listing["sku"] != sku)
                            or (summaries and not any(s.get("marketplaceId") == run.marketplace_id
                                                      and s.get("asin", asin) == asin for s in summaries))):
                        raise LookupError("Listings Items returned another product or marketplace")
            except Exception as exc:  # noqa: BLE001 - keep the previous listing fields
                listing = None
                listings_reason = _read_reason(exc)
                logger.info("Listings Items unavailable for %s: %s", asin, listings_reason)
            if listing:  # an empty 200 says nothing: keep the previous listing fields
                listing_fetched = True
        # An ASIN lookup is read-only evidence. It cannot establish a SKU
        # for an approval, a content restore, or a saved version.
        merged = merge_listing(content, listing) if listing_fetched else content
        listing_for_version = listing_fetched and bool(product.sku) and not run.temporary_vendor
        if listing_for_version:
            content = merged
        quality_content = quality_from_listing(merged, listing, run.marketplace_id)
        if listing_fetched and quality_content.backend_keywords_readable:
            listings_reason = None
        health = listing_health_observation(listing, run.marketplace_id, asin, sku, run.account.account_type)
        checked_at = datetime.now(timezone.utc)

        aplus_quality = None
        aplus_reason = run.aplus_blocked
        if not aplus_reason:
            try:
                result = run.client.get_aplus_content_for_asin(asin)
                if not isinstance(result, dict) or any(
                    type(result.get(key)) is not int or result[key] < 0
                    for key in ("publish_record_count", "aplus_module_count")
                ):
                    raise ValueError("Incomplete A+ response")
                content = with_aplus(content, result["publish_record_count"], True, result.get("aplus_snapshot"))
                aplus_quality = result
            except Exception as exc:  # noqa: BLE001 - keep the previous A+ fields
                aplus_reason = _read_reason(exc)
                # Stop after a quota or access refusal. Incomplete documents
                # and transient failures on one ASIN do not affect the next.
                if aplus_reason in {"rate_limited", "access_denied"}:
                    run.aplus_blocked = aplus_reason
                logger.info("A+ publish records unavailable for %s: %s", asin, aplus_reason)
        return _Fetched(content, relationships_known, listing_fetched, listing_for_version, aplus_quality, health, checked_at,
                        quality_content, listings_reason, aplus_reason)

    async def _with_previous(self, run: _Run, asin: str, fetched: _Fetched) -> ListingContent:
        """Today's content with what a failed call could not supply taken from the last version."""
        latest = (await self.repo.latest_versions(run.account.id, [asin])).get(asin)
        previous = content_from_dict(latest.content) if latest is not None else None
        content = carry_forward(
            fetched.content, previous, fetched.listing_for_version, fetched.aplus_quality is not None
        )
        if not fetched.relationships_known and previous is not None:
            # A partial payload says nothing about the family: keep the stored one.
            content = replace(
                content,
                parent_asins=list(previous.parent_asins),
                child_asins=list(previous.child_asins),
                variation_theme=previous.variation_theme,
            )
        return content

    async def _lookups(self, run: _Run, asin: str, content: ListingContent) -> _Lookups:
        baseline_row = (await self.repo.baselines(run.account.id, [asin])).get(asin)
        url = _main_image_url(content)
        image = None
        if url is not None:
            # one download and one image_checks row per URL per scan
            image = run.images.get(url) or await cached_image_analysis(self.db, url)
        product_type = content.product_type
        required, fresh = None, True
        if product_type and product_type not in run.required:
            row = await self.ptd.cached_row(run.marketplace_id, product_type)
            fresh = self.ptd.is_fresh(row)
            required = list(row.required_attributes) if row is not None else None
        elif product_type:
            required = run.required[product_type]
        return _Lookups(
            baseline=content_from_dict(baseline_row.content) if baseline_row is not None else None,
            image_url=url,
            image=image,
            product_type=product_type,
            required=required,
            required_fresh=fresh,
        )

    async def _fetch_missing(
        self, run: _Run, lookups: _Lookups
    ) -> tuple[Optional[ImageAnalysis], Optional[list[str]], Optional[tuple[list[str], list[str]]]]:
        """Main image analysis, required attributes, and a newly fetched product type
        definition (to store), downloading only what no cache held. No database."""
        image = lookups.image
        if lookups.image_url is not None:
            if image is None:
                image = await download_and_analyze(lookups.image_url, self.image_fetch)
            run.images[lookups.image_url] = image

        definition = None
        required = lookups.required
        product_type = lookups.product_type
        if product_type and product_type not in run.required:
            if not lookups.required_fresh:
                try:
                    definition = fetch_definition(run.client, product_type)
                    required = definition[0]
                except Exception as exc:  # noqa: BLE001 - stale cache, else a grey light
                    logger.warning(
                        "Product type %s requirements unavailable: %s", product_type, exc
                    )
            run.required[product_type] = required
        return image, required, definition

    async def _store_fetched(
        self, run: _Run, lookups: _Lookups, definition: Optional[tuple[list[str], list[str]]]
    ) -> None:
        """Cache rows for what ``_fetch_missing`` downloaded for this product."""
        if lookups.image_url is not None and lookups.image is None:
            await store_image_analysis(self.db, lookups.image_url, run.images[lookups.image_url])
        if definition is not None and lookups.product_type:
            await self.ptd.store(run.marketplace_id, lookups.product_type, *definition)

    async def _sync_content_anomalies(
        self, run: _Run, asin: str, content: ListingContent, baseline: Optional[ListingContent],
        aplus_fetched: bool,
    ) -> tuple[int, int]:
        changes = diff_content(baseline, content) if baseline is not None else []
        rows = run.open.get(asin, {})
        opened = resolved = 0
        # Carry-forward is for version continuity. It cannot confirm or clear an A+ alert.
        skip_aplus = not aplus_fetched or bool(baseline and baseline.aplus_snapshot and not content.aplus_snapshot)
        for change in changes:
            if change.field == "aplus" and skip_aplus:
                continue
            name = change.field[:_FIELD_MAX_LENGTH]
            _, is_new = await self.repo.open_or_touch_anomaly(
                run.account.id, asin, CONTENT_CHANGED, name, change.baseline, change.live, run.now
            )
            # Only untouched findings need resolving. Don't retain this
            # product's before/after payloads through the family pass.
            rows.pop((CONTENT_CHANGED, name), None)
            opened += int(is_new)
        for (kind, name), anomaly in list(rows.items()):
            if name == "aplus" and skip_aplus:
                continue
            if (kind, name) == (CATALOG_MISSING, CATALOG_ITEM_FIELD) or kind == CONTENT_CHANGED:
                await self.repo.resolve_anomaly(anomaly, run.now)
                del rows[(kind, name)]
                resolved += 1
        return opened, resolved

    # ---- variation families ----

    async def _capture_missing_families(
        self, account_id: UUID, scanned: set[str], saved_parents: set[str]
    ) -> int:
        """Recover references from approved children when the parent was never scanned."""
        links = await self.repo.approved_variation_parent_links(account_id, SOURCE_LIVE)
        members: dict[str, list[str]] = defaultdict(list)
        themes: dict[str, set[str]] = defaultdict(set)
        for child, (parents, theme) in sorted(links.items()):
            for parent in dict.fromkeys(p for p in parents if isinstance(p, str) and p):
                if parent == child or parent in scanned or parent in saved_parents:
                    continue
                members[parent].append(child)
                if theme:
                    themes[parent].add(theme)

        captured = 0
        for parent, children in members.items():
            if not scanned.intersection(children):
                continue
            parent_themes = themes[parent]
            theme = next(iter(parent_themes)) if len(parent_themes) == 1 else None
            created = await self.repo.create_family_baseline_if_absent(account_id, parent, theme, children)
            captured += int(created)
        return captured

    async def _check_families(self, run: _Run, scanned: set[str], subset: bool) -> None:
        by_family: dict[str, list[tuple[str, str, Any]]] = defaultdict(list)
        for asin, rows in run.open.items():
            for (kind, name), anomaly in rows.items():
                if kind in VARIATION_KINDS:
                    by_family[name].append((asin, kind, anomaly))

        families = await self.repo.family_baselines(run.account.id)
        if not subset:
            captured = await self._capture_missing_families(
                run.account.id, scanned, {family.parent_asin for family in families}
            )
            if captured:
                logger.info("Recovered %d variation references for account %s", captured, run.account.id)
                families = await self.repo.family_baselines(run.account.id)

        for family in families:
            parent = family.parent_asin
            children = [c for c in family.child_asins or [] if c]
            theme = family.variation_theme
            if subset and parent not in scanned and not scanned.intersection(children):
                continue
            try:
                await self.db.commit()  # members outside the scan are read with no transaction open
                for asin in (parent, *children):
                    if asin not in run.live:
                        run.live[asin] = self._relationships_only(run, asin)
                async with self.db.begin_nested():
                    opened, resolved = await self._check_family(
                        run, parent, theme, children, by_family.get(family_field(parent), []),
                        is_partial=family.is_partial,
                    )
                await self.db.commit()
            except Exception as exc:  # noqa: BLE001 - one family never stops the scan
                run.summary.failed_families += 1
                run.summary.record_error(f"family {parent}", exc)
                logger.warning("Variation check of %s failed: %s", parent, exc)
                continue
            run.summary.anomalies_opened += opened
            run.summary.anomalies_resolved += resolved

    def _relationships_only(self, run: _Run, asin: str) -> Optional[FamilyView]:
        """Family data of an ASIN outside the scanned set, for variation decisions only."""
        try:
            payload = self._catalog_item(run.client, asin)
        except Exception as exc:  # noqa: BLE001 - unknown, not detached
            logger.info("Catalog item %s unavailable for the variation check: %s", asin, exc)
            return None
        if not _relationships_known(payload, run.marketplace_id):
            return None
        return family_view(content_from_catalog(payload, run.marketplace_id))

    async def _check_family(
        self,
        run: _Run,
        parent: str,
        theme: Optional[str],
        children: list[str],
        open_rows: list[tuple[str, str, Any]],
        *,
        is_partial: bool,
    ) -> tuple[int, int]:
        """Open, touch or resolve the family's anomalies; every member is already in run.live."""
        live_parent = run.live.get(parent)
        findings = diff_family(
            parent, theme, children, live_parent, {c: run.live.get(c) for c in children},
            is_partial=is_partial,
        )

        name = family_field(parent)
        opened = resolved = 0
        current: set[tuple[str, str]] = set()
        for finding in findings:
            asin = finding.child_asin or finding.parent_asin
            current.add((asin, finding.kind))
            _, is_new = await self.repo.open_or_touch_anomaly(
                run.account.id, asin, finding.kind, name, finding.baseline, finding.live, run.now
            )
            opened += int(is_new)
        for asin, kind, anomaly in open_rows:
            if (asin, kind) in current:
                continue
            if kind == "child_detached":
                # Back only when the child names the parent again: a broken family
                # gets no per-child findings, yet its children are still detached.
                live_child = run.live.get(asin)
                known = asin not in children or (
                    live_child is not None and parent in live_child.parent_asins
                )
            else:
                known = live_parent is not None
            if known:  # an unknown member keeps its anomaly open
                await self.repo.resolve_anomaly(anomaly, run.now)
                resolved += 1
        return opened, resolved


# ---- runners and in-process scan state ----

_STATE_LOCK = threading.Lock()
_STATE: dict[UUID, dict] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _idle_state() -> dict:
    return {"running": False, "started_at": None, "finished_at": None, "summary": None}


def _claim(account_id: UUID) -> bool:
    """Mark a scan of the account as running; False if one already is."""
    with _STATE_LOCK:
        state = _STATE.get(account_id)
        if state is not None and state["running"]:
            return False
        _STATE[account_id] = {
            "running": True,
            "started_at": _now_iso(),
            "finished_at": None,
            "summary": None,
        }
        return True


def _release(account_id: UUID, summary: Optional[dict]) -> None:
    with _STATE_LOCK:
        state = _STATE.setdefault(account_id, _idle_state())
        state.update(running=False, finished_at=_now_iso(), summary=summary)


def _progress(summary: ScanSummary) -> None:
    with _STATE_LOCK:
        state = _STATE.get(summary.account_id)
        if state and state["running"]:
            state["summary"] = summary.to_dict()


def scan_state(account_id: UUID) -> dict:
    """``{"running", "started_at", "finished_at", "summary"}`` of the account's last scan."""
    with _STATE_LOCK:
        return dict(_STATE.get(account_id) or _idle_state())


def _failure_summary(account_id: UUID, exc: Exception) -> dict:
    errors = [f"scan failed: {type(exc).__name__}"]
    return ScanSummary(account_id=account_id, errors=errors).to_dict()


@asynccontextmanager
async def _account_scan_lock(account_id: UUID, session_factory):
    """Serialize scans across Render instances, including during rolling updates.

    The private runner pool has a second connection for this lock. The scan
    commits after every item, so it cannot hold its own transaction lock.
    Autocommit avoids keeping a snapshot open during Amazon requests.
    """
    key = func.hashtextextended(f"catalog-scan:{account_id}", 0)
    async with session_factory() as guard:
        conn = await guard.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        try:
            await asyncio.wait_for(conn.scalar(select(func.pg_advisory_lock(key))), timeout=240)
            try:
                yield
            finally:
                await conn.scalar(select(func.pg_advisory_unlock(key)))
        except BaseException:
            # A cancelled command may already have acquired the session lock.
            # Never return a possibly locked connection to the pool.
            await conn.invalidate()
            raise


def _checked_today(day: date):
    """A confirmed missing listing is an observation, never a quality score."""
    start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    scored = select(ListingQualitySnapshot.id).where(
        ListingQualitySnapshot.account_id == Product.account_id,
        ListingQualitySnapshot.asin == Product.asin,
        ListingQualitySnapshot.snapshot_date == day,
    ).exists()
    missing = select(CatalogAnomaly.id).where(
        CatalogAnomaly.account_id == Product.account_id,
        CatalogAnomaly.asin == Product.asin,
        CatalogAnomaly.kind == CATALOG_MISSING, CatalogAnomaly.field == CATALOG_ITEM_FIELD,
        CatalogAnomaly.status != "resolved",
        CatalogAnomaly.last_seen_at >= start, CatalogAnomaly.last_seen_at < start + timedelta(days=1),
    ).exists()
    return scored | missing


async def _daily_remaining(db, account_id: UUID, day: date):
    """Recheck durable progress under the per-account lock, including after restart."""
    rows = (await db.execute(select(Product.asin, _checked_today(day)).where(
        Product.account_id == account_id, Product.is_active.is_(True), Product.asin != "",
    ))).all()
    remaining = [asin for asin, checked in rows if not checked]
    if remaining and len(remaining) == len(rows):
        return None  # full scan, including variation baseline discovery
    return sorted(remaining)


async def _scan_account_by_id(
    account_id: UUID, session_factory, asins: Optional[list[str]] = None, *, scheduled: bool = False
) -> Optional[ScanSummary]:
    async with _account_scan_lock(account_id, session_factory), session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None or not account.is_active:
            return None
        try:
            if not scheduled:
                return await CatalogScanService(db).scan_account(account, asins)
            day = datetime.now(timezone.utc).date()
            asins = await _daily_remaining(db, account_id, day)
            checkpoint = await db.get(CatalogScanCheckpoint, account_id)
            interrupted = checkpoint is not None and checkpoint.snapshot_date == day
            if asins == [] and not interrupted:
                logger.info("Daily catalog scan already complete for %s", account_id)
                return ScanSummary(account_id=account_id)
            if checkpoint is None:
                checkpoint = CatalogScanCheckpoint(account_id=account_id)
                db.add(checkpoint)
            checkpoint.snapshot_date = day
            await db.commit()
            # An earlier worker can have committed only some products before
            # checkpoints were introduced. Include those families on resume.
            service = CatalogScanService(db, today=lambda: day, recover_families=interrupted or bool(asins))
            summary = await service.scan_account(account, asins)
            if not summary.failed_families:
                await db.delete(checkpoint)
            await db.commit()
            return summary
        except Exception:
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise


async def _scan_and_record(account_id: UUID, session_factory, *, scheduled=False) -> Optional[ScanSummary]:
    """Scan an account already claimed and record the outcome; never raises."""
    summary: Optional[ScanSummary] = None
    record: Optional[dict] = None
    try:
        summary = await _scan_account_by_id(account_id, session_factory, scheduled=scheduled)
        record = summary.to_dict() if summary is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.exception("Catalog scan failed for account %s", account_id)
        record = _failure_summary(account_id, exc)
    finally:
        _release(account_id, record)
    return summary


async def _scheduled_scan_one(account_id: UUID, session_factory) -> int:
    if not _claim(account_id):
        logger.info("Catalog scan of %s skipped: a scan is already running", account_id)
        return 0
    summary = await _scan_and_record(account_id, session_factory, scheduled=True)
    return summary.scanned if summary is not None else 0


def scan_account_allowlist(raw: str) -> Optional[set[UUID]]:
    """Accounts the daily scan may cover: None (every active account) when ``raw`` is empty.

    Entries that are not UUIDs are logged and ignored; a list with no valid entry
    scans nothing rather than everything.
    """
    entries = [e.strip() for e in (raw or "").split(",") if e.strip()]
    if not entries:
        return None
    allowed: set[UUID] = set()
    for entry in entries:
        try:
            allowed.add(UUID(entry))
        except ValueError:
            logger.warning("CATALOG_SCAN_ACCOUNT_IDS: %r is not an account id, ignored", entry)
    return allowed


async def _scheduled_account_ids(db) -> list[UUID]:
    """Active accounts, narrowed to CATALOG_SCAN_ACCOUNT_IDS when it is set."""
    ids = await list_active_account_ids(db)
    allowed = scan_account_allowlist(settings.CATALOG_SCAN_ACCOUNT_IDS)
    return ids if allowed is None else [i for i in ids if i in allowed]


async def _recovery_account_ids(db) -> list[UUID]:
    # Skip completed accounts before claiming them, preserving their scan summaries.
    ids = await _scheduled_account_ids(db)
    if not ids:
        return []
    day = datetime.now(timezone.utc).date()
    products = select(Product.account_id).where(
        Product.account_id.in_(ids), Product.is_active.is_(True), Product.asin != "",
        ~_checked_today(day),
    )
    interrupted = select(CatalogScanCheckpoint.account_id).where(
        CatalogScanCheckpoint.account_id.in_(ids), CatalogScanCheckpoint.snapshot_date == day,
    )
    pending = set(await db.scalars(products.union(interrupted)))
    return [account_id for account_id in ids if account_id in pending]


def run_catalog_scan_all(*, recovery: bool = False) -> dict:
    """Scheduler entry (and its Celery twin): the daily scan; never raises.

    Does nothing unless CATALOG_SCAN_ENABLED; then scans the active accounts of
    CATALOG_SCAN_ACCOUNT_IDS (all when empty). "Scan now" (``start_account_scan``)
    does not depend on either setting.
    """
    if not settings.CATALOG_SCAN_ENABLED:
        logger.info("Catalog monitor scan skipped: CATALOG_SCAN_ENABLED is off")
        return {"status": "disabled", "accounts": 0, "records": 0}
    now = datetime.now(timezone.utc)
    if recovery and (now.hour, now.minute) < (settings.CATALOG_SCAN_HOUR_UTC, settings.CATALOG_SCAN_MINUTE_UTC):
        return {"status": "skipped", "accounts": 0, "records": 0}
    try:
        issues = []

        async def scan(account_id, factory):
            if recovery and datetime.now(timezone.utc).date() != now.date():
                return 0
            count = await _scheduled_scan_one(account_id, factory)
            state = scan_state(account_id)
            summary = state.get("summary") or {}
            if state["running"] or summary.get("failed") or summary.get("errors"):
                issues.append(str(account_id))
            return count

        result = _run_per_account_job(
            "Catalog monitor recovery" if recovery else "Catalog monitor scan",
            scan,
            _recovery_account_ids if recovery else _scheduled_account_ids,
            lock=_CATALOG_SCAN_LOCK,
        )
        if issues:
            result.update(status="partial", incomplete_accounts=issues)
            logger.warning("Catalog scan incomplete for %d account(s)", len(issues))
        return result
    except Exception:  # noqa: BLE001
        logger.exception("Catalog monitor scan failed")
        return {"status": "error", "accounts": 0, "records": 0}


def _scan_in_thread(account_id: UUID) -> None:
    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(_scan_and_record(account_id, session_factory))
    except Exception as exc:  # noqa: BLE001 - setup failed before the scan recorded itself
        logger.exception("Catalog scan thread failed for account %s", account_id)
        _release(account_id, _failure_summary(account_id, exc))
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        except Exception:  # noqa: BLE001
            logger.exception("Catalog scan engine cleanup failed")
        finally:
            if loop is not None:
                loop.close()


def start_account_scan(account_id: UUID) -> bool:
    """Start a background scan of one account; False if one is already running."""
    if not _claim(account_id):
        return False
    try:
        threading.Thread(
            target=_scan_in_thread,
            args=(account_id,),
            name=f"catalog-scan-{account_id}",
            daemon=True,
        ).start()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Could not start the catalog scan of %s", account_id)
        _release(account_id, _failure_summary(account_id, exc))
        return False
    return True
