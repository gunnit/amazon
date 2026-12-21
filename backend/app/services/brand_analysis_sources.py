"""Data source adapters for the Brand Analysis pipeline.

The Brand Analysis pipeline (metrics → narrative → PPTX) is fed by a
:class:`ParsedBrandExport` per year. The adapters here all produce that
same dataclass so the downstream code does not care whether the data
came from Inthezon's internal SP-API + Market Research path or from
manually uploaded external yearly exports.

Adapters:

* :class:`AmazonAccountDataSource` — the canonical production path.
  Aggregates Inthezon ``sales_data`` for a connected Amazon account by
  ASIN and year, then enriches catalog fields (title, brand,
  subcategory, rating, reviews, images, sellers, Buy Box) via Market
  Research's :func:`_fetch_product_data` helper. Per-ASIN catalog
  results are cached for the lifetime of the adapter so the 2024 and
  2025 years share the same lookup.
* :class:`ManualUploadDataSource` — fallback for when internal data is
  incomplete. Wraps the generic :func:`parse_brand_export` parser.

Legacy external-provider modes (``helium10_api`` & co.) are normalized to
``manual`` by :func:`_canonical_mode`; their adapter and service were removed.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from time import monotonic
from typing import Any, Awaitable, Callable, Optional, Protocol
from uuid import UUID

import pandas as pd
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy.orm import joinedload
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.brand_analysis import AsinOfferSnapshot
from app.models.product import Product
from app.models.sales_data import SalesData
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.sales_metrics import display_revenue_expr, display_units_expr, has_display_sale
from app.services.brand_analysis_service import (
    BRAND_ANALYSIS_YEARS,
    BrandAnalysisDataError,
    InsufficientDataError,
    ParsedBrandExport,
    brand_matches,
    normalize_brand_text,
    parse_brand_export,
    seller_year_report,
)
logger = logging.getLogger(__name__)


def _seller_catalog_price(product):
    if (getattr(getattr(product, "account", None), "account_type", None) == AccountType.SELLER
            and product.is_active and product.current_price is not None):
        return float(product.current_price)
    return None


class BrandDataSource(Protocol):
    """Adapter contract for delivering one year of Brand Analysis source data."""

    source_name: str

    async def fetch_year(self, year: int) -> ParsedBrandExport: ...

    def describe(self) -> dict: ...


@dataclass
class AmazonAccountDataSource:
    """Adapter that builds a :class:`ParsedBrandExport` from Inthezon's
    internal Amazon data.

    This is the canonical production path for Brand Analysis. For each
    requested calendar year it:

    1. Aggregates ``sales_data`` (per-day per-ASIN totals already synced
       from SP-API) into per-ASIN revenue and units.
    2. Optionally filters by an explicit ``asin_list`` (ASIN-list mode)
       and/or by brand name (the catalog ``brand`` field, case-insensitive).
    3. Enriches each surviving ASIN with catalog metadata through Market
       Research's :func:`_fetch_product_data` helper. Per-ASIN catalog
       results are cached for the lifetime of the adapter so 2024 and
       2025 share one set of catalog lookups.

    No field is fabricated when SP-API does not surface it — missing
    catalog values stay ``None`` and the downstream metric layer handles
    them as N/A. Counts of ASINs whose enrichment failed are tracked so
    the processor can mark the job with a
    ``catalog_enrichment_partial`` code if a significant fraction of
    ASINs lack catalog data.
    """

    db: AsyncSession
    account_id: UUID
    organization_id: UUID
    brand_filter: Optional[str] = None
    asin_list: Optional[list[str]] = None
    source_name: str = "internal"
    # Set from the persisted capability matrix; when True the adapter attempts a
    # one-shot Brand Analytics fetch to light up search-share metrics.
    brand_analytics_available: bool = False
    _catalog_cache: dict[str, dict] = field(default_factory=dict)
    enrichment_failed_asins: set[str] = field(default_factory=set)
    enrichment_attempted: int = 0
    discovered_asins: set[str] = field(default_factory=set)
    discovery_errors: list[str] = field(default_factory=list)
    year_diagnostics: dict[int, dict[str, Any]] = field(default_factory=dict)
    _scope_asins_cache: Optional[set[str]] = None
    _scope_ever_sold_cache: Optional[bool] = None
    _account_marketplace_id_cache: Optional[str] = None
    _brand_analytics_cache: Optional[dict] = None
    _brand_analytics_attempted: bool = False
    brand_analytics_error: Optional[str] = None
    catalog_checkpoint: Optional[Callable[[int, int, int], Awaitable[None]]] = None

    async def _daily_sales(self, year: int, scope_asins: set[str]):
        start = date(year, 1, 1)
        end = date(year, 12, 31)

        # Amazon Business orders are already included in the report's totals.
        units_expr = func.sum(display_units_expr())
        revenue_expr = func.sum(display_revenue_expr())
        stmt = (
            select(
                SalesData.asin.label("asin"),
                units_expr.label("units"),
                revenue_expr.label("revenue"),
            )
            .where(
                and_(
                    SalesData.account_id == self.account_id,
                    SalesData.date >= start,
                    SalesData.date <= end,
                    SalesData.asin != DAILY_TOTAL_ASIN,
                    has_display_sale(),
                )
            )
            .group_by(SalesData.asin)
        )
        if scope_asins:
            stmt = stmt.where(SalesData.asin.in_(sorted(scope_asins)))

        result = await self.db.execute(stmt)
        return result.all()

    async def fetch_year(self, year: int) -> ParsedBrandExport:
        scope_asins = await self._resolve_scope_asins()
        period = await seller_year_report(self.db, self.account_id, year)
        if period is not None:
            rows = [(asin, values["units"], values["revenue"]) for asin, values in period.items()]
            account_summary = {
                "year": year, "has_sales": bool(rows), "complete_year": True,
                "account_sales_rows": len(rows), "account_sales_asins": len(rows),
                "first_sales_date": None, "last_sales_date": None, "missing_periods": [],
                "annual_aggregate_only": True,
            }
        else:
            account_summary = await self._year_sales_summary(year)
            rows = await self._daily_sales(year, scope_asins)
        if scope_asins:
            rows = [row for row in rows if str(row[0] or "").upper() in scope_asins]
        sales_by_asin = {
            str(asin or "").upper(): {
                "units": float(units or 0) if units is not None else None,
                "revenue": float(revenue or 0),
            }
            for asin, units, revenue in rows
            if asin
        }

        # A validated empty full-year receipt proves zero sales, unlike an
        # absent report. Still require evidence for the scope in another year.
        if period is None and not account_summary["has_sales"]:
            raise InsufficientDataError(
                year=year,
                source_name=self.source_name,
                detail=self._year_gap_detail(year, account_summary, scoped_asins=len(scope_asins)),
            )

        # Inthezon only holds the connected account's own sales. A brand this
        # account never sold has unknown revenue, not zero revenue: building
        # the deck anyway shows "€0, 100% inactive" as if it were exact.
        if scope_asins and not sales_by_asin and not await self._scope_ever_sold(scope_asins):
            raise InsufficientDataError(
                year=year,
                source_name=self.source_name,
                detail=self._never_sold_detail(len(scope_asins)),
                error_code="brand_not_sold_by_account",
            )

        candidate_asins = sorted(scope_asins or sales_by_asin)
        if not candidate_asins:
            raise InsufficientDataError(
                year=year,
                source_name=self.source_name,
                error_code="insufficient_yearly_data",
                detail=(
                    f"No ASIN could be resolved for '{self.brand_filter or 'the requested scope'}'. "
                    "Provide an explicit ASIN list, sync the catalog, or upload external yearly exports."
                ),
            )

        enriched_rows: list[dict[str, Any]] = []
        matched_sales_count = 0
        next_checkpoint = 0.0
        for index, asin in enumerate(candidate_asins):
            if self.catalog_checkpoint and (now := monotonic()) >= next_checkpoint:
                await self.catalog_checkpoint(year, index, len(candidate_asins))
                next_checkpoint = now + 15
            sales = sales_by_asin.get(asin, {"units": 0, "revenue": 0})
            units = sales.get("units")
            revenue = float(sales.get("revenue") or 0)
            catalog = await self._get_catalog(asin)
            if not self._catalog_matches_scope(catalog, explicit_asin=bool(self.asin_list)):
                continue
            if asin in sales_by_asin:
                matched_sales_count += 1
            title = catalog.get("title") or asin
            category = catalog.get("category")
            subcategory = catalog.get("subcategory") or category or "Uncategorized"
            sellers_count = catalog.get("sellers_count")
            offer_count = catalog.get("offer_count") or sellers_count
            buy_box_owner = catalog.get("buy_box_owner")
            await self._save_offer_snapshot(asin, catalog)
            # Brand Analysis uses the process rule from the legacy prompt:
            # zero-revenue ASINs are considered inactive for the performance
            # audit, even if the current catalog listing is technically live.
            status = "active" if revenue > 0 else "inactive"
            enriched_rows.append(
                {
                    "asin": asin,
                    "title": title,
                    "product_name": title,
                    "brand": catalog.get("brand"),
                    "category": category,
                    "subcategory": subcategory,
                    "revenue": float(revenue or 0),
                    "units": float(units or 0) if units is not None else None,
                    "price": catalog.get("price"),
                    "rating": catalog.get("rating"),
                    "reviews": catalog.get("review_count"),
                    "images": catalog.get("images_count"),
                    "image_count": catalog.get("images_count"),
                    "sellers": sellers_count,
                    "seller_count": sellers_count,
                    "reseller_count": sellers_count,
                    "offer_count": offer_count,
                    "buy_box_owner": buy_box_owner,
                    "buy_box_seller": buy_box_owner,
                    "bsr": catalog.get("bsr"),
                    "status": status,
                    "bullets": catalog.get("bullets"),
                    "bullet_count": catalog.get("bullet_count"),
                    "description": catalog.get("description"),
                    "aplus_content": catalog.get("aplus_content"),
                    "has_aplus_content": catalog.get("has_aplus_content"),
                    "aplus_module_count": catalog.get("aplus_module_count"),
                    "text_module_count": catalog.get("text_module_count"),
                    "image_module_count": catalog.get("image_module_count"),
                    "aplus_source": catalog.get("aplus_source"),
                    "aplus_limitation": catalog.get("aplus_limitation"),
                    "fulfillment": catalog.get("fulfillment"),
                    "fba_fees": catalog.get("fba_fees"),
                    "actual_fba_fees": catalog.get("actual_fba_fees"),
                    "estimated_fba_fees": catalog.get("estimated_fba_fees"),
                    "fee_source": catalog.get("fee_source"),
                    "fee_confidence": catalog.get("fee_confidence"),
                    "fee_limitation": catalog.get("fee_limitation"),
                }
            )

        self.year_diagnostics[year] = {
            **account_summary,
            "scope_asins_count": len(scope_asins),
            "discovered_asins_count": len(self.discovered_asins),
            "scoped_sales_asins_count": matched_sales_count,
            "zero_revenue_asins_count": max(len(enriched_rows) - matched_sales_count, 0),
            "scope_source": "asin_list" if self.asin_list else "brand_discovery",
            "discovery_errors": list(self.discovery_errors),
        }

        if not enriched_rows:
            raise InsufficientDataError(
                year=year,
                source_name=self.source_name,
                detail=(
                    f"No ASIN matched brand filter '{self.brand_filter}' "
                    f"with sales in {year}. Try providing an ASIN list "
                    "explicitly, or upload an external yearly export."
                ),
                error_code="insufficient_yearly_data",
            )

        brand_analytics = await self._fetch_brand_analytics()

        df = pd.DataFrame(enriched_rows)
        columns = [
            "asin",
            "title",
            "product_name",
            "brand",
            "category",
            "subcategory",
            "revenue",
            "units",
            "price",
            "rating",
            "reviews",
            "images",
            "image_count",
            "sellers",
            "seller_count",
            "reseller_count",
            "offer_count",
            "buy_box_owner",
            "buy_box_seller",
            "bsr",
            "status",
            "bullets",
            "bullet_count",
            "description",
            "aplus_content",
            "has_aplus_content",
            "aplus_module_count",
            "text_module_count",
            "image_module_count",
            "aplus_source",
            "aplus_limitation",
            "fulfillment",
            "fba_fees",
            "actual_fba_fees",
            "estimated_fba_fees",
            "fee_source",
            "fee_confidence",
            "fee_limitation",
        ]
        return ParsedBrandExport(
            rows=df,
            columns=columns,
            row_count=len(enriched_rows),
            source_name=self.source_name,
            year=year,
            validation=None,
            brand_analytics=brand_analytics,
        )

    @property
    def enrichment_partial(self) -> bool:
        """True if a non-trivial fraction of ASIN catalog lookups failed."""
        if self.enrichment_attempted == 0:
            return False
        return len(self.enrichment_failed_asins) / max(self.enrichment_attempted, 1) >= 0.2

    async def _resolve_scope_asins(self) -> set[str]:
        """Resolve the ASIN universe for this analysis before loading yearly revenue.

        ASIN-list jobs are deterministic: use the provided list. Brand jobs
        combine local catalog matches with SP-API catalog search results via
        the Market Research client. The resulting scope is cached so 2024 and
        2025 use the same product universe and zero-revenue ASINs can be
        represented consistently.
        """
        if self._scope_asins_cache is not None:
            return set(self._scope_asins_cache)

        explicit = {
            asin.strip().upper()
            for asin in (self.asin_list or [])
            if asin and asin.strip()
        }
        if explicit:
            self._scope_asins_cache = explicit
            return set(explicit)
        if self.asin_list:
            raise BrandAnalysisDataError("Provide at least one non-empty ASIN.")

        scope: set[str] = set()
        scope.update(await self._discover_asins_from_local_products())
        scope.update(await self._discover_asins_via_market_research())

        self.discovered_asins = set(scope)
        self._scope_asins_cache = set(scope)
        return set(scope)

    async def _discover_asins_from_local_products(self) -> set[str]:
        if not self.brand_filter:
            return set()

        result = await self.db.execute(
            select(Product).options(joinedload(Product.account)).where(Product.account_id == self.account_id)
        )
        products = list(result.scalars().all())
        discovered: set[str] = set()
        target_norm = normalize_brand_text(self.brand_filter)
        for product in products:
            asin = str(getattr(product, "asin", "") or "").upper()
            if not asin:
                continue
            title = getattr(product, "title", None)
            brand = getattr(product, "brand", None)
            title_matches = bool(target_norm and target_norm in normalize_brand_text(title))
            if brand_matches(brand, self.brand_filter) or title_matches:
                discovered.add(asin)
                self._catalog_cache.setdefault(
                    asin,
                    {
                        "asin": asin,
                        "title": title,
                        "brand": brand,
                        "category": getattr(product, "category", None),
                        "subcategory": getattr(product, "subcategory", None),
                        "price": _seller_catalog_price(product),
                        "bsr": int(product.current_bsr) if getattr(product, "current_bsr", None) is not None else None,
                        "review_count": int(product.review_count) if getattr(product, "review_count", None) is not None else None,
                        "rating": float(product.rating) if getattr(product, "rating", None) is not None else None,
                        "status": (
                            "active"
                            if bool(getattr(product, "is_active", False) and getattr(product, "is_available", False))
                            else "inactive"
                        ),
                        "_discovery_snapshot": True,
                    },
                )
        return discovered

    async def _discover_asins_via_market_research(self) -> set[str]:
        if not self.brand_filter:
            return set()

        try:
            client = await self._build_sp_api_client()
            if client is None:
                return set()
            raw_results = client.search_catalog_by_keyword(
                self.brand_filter,
                max_results=100,
                brand_names=[self.brand_filter],
            )
        except Exception as exc:
            logger.warning("Brand Analysis market discovery failed for %s: %s", self.brand_filter, exc)
            self.discovery_errors.append(str(exc)[:200])
            return set()

        discovered: set[str] = set()
        target_norm = normalize_brand_text(self.brand_filter)
        for item in raw_results or []:
            asin = str(item.get("asin") or "").upper()
            if not asin:
                continue
            item_brand = item.get("brand")
            item_title = item.get("title")
            title_matches = bool(target_norm and target_norm in normalize_brand_text(item_title))
            if not (brand_matches(item_brand, self.brand_filter) or title_matches):
                continue
            discovered.add(asin)
            self._catalog_cache.setdefault(
                asin,
                {
                    "asin": asin,
                    "title": item_title,
                    "brand": item_brand,
                    "category": item.get("category"),
                    "subcategory": item.get("subcategory") or item.get("category"),
                    "price": item.get("price"),
                    "bsr": item.get("bsr"),
                    "review_count": item.get("review_count"),
                    "rating": item.get("rating"),
                    "_discovery_snapshot": True,
                },
            )
        return discovered

    async def _year_sales_summary(self, year: int) -> dict[str, Any]:
        start = date(year, 1, 1)
        end = date(year, 12, 31)
        result = await self.db.execute(
            select(
                func.count(SalesData.id),
                func.count(func.distinct(SalesData.asin)),
                func.min(SalesData.date),
                func.max(SalesData.date),
            ).where(
                and_(
                    SalesData.account_id == self.account_id,
                    SalesData.date >= start,
                    SalesData.date <= end,
                    SalesData.asin != DAILY_TOTAL_ASIN,
                    has_display_sale(),
                )
            )
        )
        row = result.one()
        row_count = int(row[0] or 0)
        first_date = row[2]
        last_date = row[3]
        complete_year = bool(row_count and first_date and last_date and first_date <= start and last_date >= end)
        missing_periods: list[str] = []
        if row_count and first_date and first_date > start:
            missing_periods.append(f"{start.isoformat()} to {(first_date).isoformat()}")
        if row_count and last_date and last_date < end:
            missing_periods.append(f"{(last_date).isoformat()} to {end.isoformat()}")
        return {
            "year": year,
            "has_sales": row_count > 0,
            "account_sales_rows": row_count,
            "account_sales_asins": int(row[1] or 0),
            "first_sales_date": first_date.isoformat() if first_date else None,
            "last_sales_date": last_date.isoformat() if last_date else None,
            "complete_year": complete_year,
            "missing_periods": missing_periods,
        }

    async def _scope_ever_sold(self, scope_asins: set[str]) -> bool:
        """Whether the account has a reported sale or shipment observation for this scope."""
        if self._scope_ever_sold_cache is None:
            covered_years = []
            for year in BRAND_ANALYSIS_YEARS:
                period = await seller_year_report(self.db, self.account_id, year)
                if period is None:
                    continue
                if not scope_asins.isdisjoint(period):
                    self._scope_ever_sold_cache = True
                    return True
                covered_years.append(year)
            result = await self.db.execute(
                select(SalesData.asin)
                .where(
                    and_(
                        SalesData.account_id == self.account_id,
                        SalesData.asin.in_(sorted(scope_asins)),
                        has_display_sale(),
                        *(~SalesData.date.between(date(y, 1, 1), date(y, 12, 31)) for y in covered_years),
                    )
                )
                .limit(1)
            )
            self._scope_ever_sold_cache = bool(result.all())
        return self._scope_ever_sold_cache

    def _never_sold_detail(self, scoped_asins: int) -> str:
        scope = f"'{self.brand_filter}'" if self.brand_filter else "the requested ASINs"
        return (
            f"This Amazon account has never sold {scope} ({scoped_asins} ASINs found), so Inthezon "
            "has no revenue for them and every figure would show as 0. Pick the account that sells "
            "this brand, or upload 2024 and 2025 product exports with estimated sales "
            "(for example from Helium 10)."
        )

    def _year_gap_detail(self, year: int, summary: dict[str, Any], scoped_asins: int = 0) -> str:
        asin_clause = f" Scope currently contains {scoped_asins} ASINs." if scoped_asins else ""
        return (
            f"Inthezon has no synced sales_data rows for this account in {year}."
            f"{asin_clause} Sync the Amazon account for {year}, check the account connection, "
            "provide an explicit ASIN list if the brand query is too broad, or upload an external yearly product export."
        )

    def _catalog_matches_scope(self, catalog: dict[str, Any], *, explicit_asin: bool = False) -> bool:
        if explicit_asin or not self.brand_filter:
            return True
        brand = catalog.get("brand")
        title = catalog.get("title")
        if brand and brand_matches(brand, self.brand_filter):
            return True
        target = normalize_brand_text(self.brand_filter)
        if title and target and target in normalize_brand_text(title):
            return True
        # If discovery found no products, we inspect all account sales for
        # matches. A failed catalog lookup is not evidence for the brand.
        return bool(catalog.get("_discovery_snapshot")) and not (brand or title)

    async def _get_catalog(self, asin: str) -> dict:
        cached = self._catalog_cache.get(asin)
        if cached and cached.get("_fully_enriched"):
            return cached

        self.enrichment_attempted += 1
        catalog: dict[str, Any] = dict(cached or {})
        if not catalog:
            catalog = await self._fetch_catalog_from_local_products(asin)
        try:
            remote_catalog = await self._fetch_catalog_via_market_research(asin)
            if remote_catalog:
                catalog.update({key: value for key, value in remote_catalog.items() if value is not None})
            if not catalog or not (catalog.get("title") or catalog.get("brand") or catalog.get("category")):
                self.enrichment_failed_asins.add(asin)
        except Exception:
            logger.exception("Catalog enrichment failed for %s; falling back to empty snapshot", asin)
            if not catalog:
                catalog = {"asin": asin}
                self.enrichment_failed_asins.add(asin)
        catalog["_fully_enriched"] = True
        self._catalog_cache[asin] = catalog
        return catalog

    async def _fetch_catalog_from_local_products(self, asin: str) -> dict:
        """Use the locally synced products table before making SP-API calls."""
        result = await self.db.execute(
            select(Product).options(joinedload(Product.account)).where(
                Product.account_id == self.account_id,
                Product.asin == asin,
            )
        )
        product = result.scalar_one_or_none()
        if not product:
            return {}

        status = "active" if bool(product.is_active and product.is_available) else "inactive"
        return {
            "asin": asin,
            "title": product.title,
            "brand": product.brand,
            "category": product.category,
            "subcategory": product.subcategory,
            "price": _seller_catalog_price(product),
            "bsr": int(product.current_bsr) if product.current_bsr is not None else None,
            "review_count": int(product.review_count) if product.review_count is not None else None,
            "rating": float(product.rating) if product.rating is not None else None,
            "status": status,
        }

    async def _build_sp_api_client(self):
        from app.core.amazon.credentials import resolve_credentials
        from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace
        from app.models.user import Organization

        account_result = await self.db.execute(
            select(AmazonAccount).where(
                AmazonAccount.id == self.account_id,
                AmazonAccount.organization_id == self.organization_id,
            )
        )
        account = account_result.scalar_one_or_none()
        if not account:
            return None

        org_result = await self.db.execute(
            select(Organization).where(Organization.id == self.organization_id)
        )
        organization = org_result.scalar_one_or_none()
        credentials = resolve_credentials(account, organization)
        marketplace = resolve_marketplace(account.marketplace_country)
        client = SPAPIClient(
            credentials,
            marketplace,
            account_type=account.account_type.value,
        )
        self._account_marketplace_id_cache = account.marketplace_id
        return client

    async def _fetch_catalog_via_market_research(self, asin: str) -> dict:
        """Use Market Research's SP-API client to enrich one ASIN's catalog fields."""
        from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
        from app.services.market_research_service import _fetch_product_data

        client = await self._build_sp_api_client()
        if client is None:
            return {"asin": asin}
        # _fetch_product_data is synchronous; we run it inline. With a small
        # number of ASINs per analysis this is acceptable; for larger sets a
        # bounded thread pool can be added later without changing this API.
        # Own-catalog ASINs: SP-API is authoritative, so no Helium 10 fill.
        catalog = _fetch_product_data(client, asin, enrich_third_party=False)
        if catalog.get("price") is not None:
            try:
                country = getattr(client.marketplace, "name", None) or getattr(client.marketplace, "code", None)
                currency = _CURRENCY_BY_MARKETPLACE.get(country)
                if not currency:
                    raise ValueError("Product Fees estimate unavailable for an unknown marketplace currency.")
                fee = client.estimate_fba_fee_for_asin(asin, float(catalog["price"]), currency=currency)
                if fee is not None:
                    catalog["estimated_fba_fees"] = float(fee)
                    catalog["fee_source"] = "product_fees_api"
                    catalog["fee_confidence"] = "estimated"
                else:
                    catalog["fee_source"] = "unavailable"
                    catalog["fee_confidence"] = "unavailable"
                    catalog["fee_limitation"] = "Product Fees API did not return a usable fee estimate."
            except Exception as exc:
                logger.info("FBA fee estimate unavailable for %s: %s", asin, exc)
                catalog["fee_source"] = "unavailable"
                catalog["fee_confidence"] = "unavailable"
                catalog["fee_limitation"] = str(exc)[:300]
        else:
            catalog["fee_source"] = "unavailable"
            catalog["fee_confidence"] = "unavailable"
            catalog["fee_limitation"] = "Current price is unavailable, so Product Fees API estimates cannot be requested."
        # The A+ Content API only exposes the connected account's own
        # documents, so "not found" is meaningful for owned ASINs but says
        # nothing about competitors' listings — report unknown, not False.
        if await self._is_owned_asin(asin):
            try:
                aplus = client.get_aplus_content_for_asin(asin)
                catalog.update({key: value for key, value in aplus.items() if key not in {"raw_payload", "aplus_snapshot"}})
            except Exception as exc:
                logger.info("A+ content lookup unavailable for %s: %s", asin, exc)
                catalog.setdefault("has_aplus_content", None)
                catalog.setdefault("aplus_source", "unavailable")
                catalog.setdefault("aplus_limitation", str(exc)[:300])
        else:
            catalog["has_aplus_content"] = None
            catalog["aplus_source"] = "unavailable"
            catalog["aplus_limitation"] = (
                "A+ Content API only exposes this account's own documents; "
                "presence is unknown for non-owned ASINs."
            )
        return catalog

    async def _is_owned_asin(self, asin: str) -> bool:
        result = await self.db.execute(
            select(Product.id).where(
                Product.account_id == self.account_id,
                Product.asin == asin,
            ).limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def _fetch_brand_analytics(self) -> Optional[dict]:
        """Fetch the Brand Analytics search-terms signal once per analysis.

        Only attempted when the persisted capability matrix reports Brand
        Analytics as available (i.e. the account is Brand Registry enrolled and
        the role is granted). Any failure is recorded and degraded to ``None``
        so the metric layer keeps the no-fabrication discipline: search-share
        keys stay N/A rather than being proxied from revenue.
        """
        if self._brand_analytics_attempted:
            return self._brand_analytics_cache
        self._brand_analytics_attempted = True

        if not self.brand_analytics_available:
            return None

        client = await self._build_sp_api_client()
        if client is None:
            self.brand_analytics_error = "No SP-API client available for Brand Analytics."
            return None

        from app.services.brand_analytics_ingest_service import resolve_last_settled_ba_week
        week_start, week_end = resolve_last_settled_ba_week()
        # Scope to the brand's ASINs: the marketplace-wide report is
        # stream-filtered in the client, and the aggregate click/conversion
        # shares then describe the brand's terms instead of the whole
        # marketplace. Without a scope the client still caps memory.
        try:
            scope_asins = await self._resolve_scope_asins()
        except Exception:
            scope_asins = set()
        if not scope_asins:
            self.brand_analytics_error = "No brand ASINs available to scope Amazon search shares."
            return None
        try:
            signal = client.get_brand_analytics_search_terms(
                week_start,
                week_end,
                report_period="WEEK",
                keep_asins=scope_asins,
            )
        except Exception as exc:
            logger.info("Brand Analytics search-terms fetch unavailable: %s", exc)
            self.brand_analytics_error = str(exc)[:300]
            return None

        signal = dict(signal or {})
        signal["period"] = {
            "report_period": "WEEK",
            "start_date": week_start.isoformat(),
            "end_date": week_end.isoformat(),
        }
        self._brand_analytics_cache = signal
        return signal

    async def _save_offer_snapshot(self, asin: str, catalog: dict[str, Any]) -> None:
        """Persist current offer metadata when Product Pricing returned it."""
        if not self.db or not hasattr(self.db, "add"):
            return
        offer_snapshot = catalog.get("offer_snapshot") or {}
        has_offer_fields = any(
            catalog.get(key) is not None
            for key in ("sellers_count", "offer_count", "buy_box_owner", "price")
        ) or bool(offer_snapshot)
        if not has_offer_fields:
            return
        try:
            marketplace_id = self._account_marketplace_id_cache
            if marketplace_id is None:
                account_result = await self.db.execute(
                    select(AmazonAccount.marketplace_id).where(AmazonAccount.id == self.account_id)
                )
                marketplace_id = account_result.scalar_one_or_none()
                self._account_marketplace_id_cache = marketplace_id
            if not marketplace_id:
                return

            price = (
                offer_snapshot.get("buy_box_price")
                if offer_snapshot.get("buy_box_price") is not None
                else catalog.get("price")
            )
            snapshot = AsinOfferSnapshot(
                organization_id=self.organization_id,
                account_id=self.account_id,
                marketplace_id=marketplace_id,
                asin=asin,
                observed_at=datetime.utcnow(),
                seller_count=offer_snapshot.get("seller_count") or catalog.get("sellers_count"),
                offer_count=offer_snapshot.get("offer_count") or catalog.get("offer_count") or catalog.get("sellers_count"),
                buy_box_owner_name=offer_snapshot.get("buy_box_owner_name") or catalog.get("buy_box_owner"),
                buy_box_seller_id=offer_snapshot.get("buy_box_seller_id"),
                buy_box_price=price,
                fulfillment_channel=offer_snapshot.get("fulfillment_channel") or catalog.get("fulfillment"),
                is_fba=offer_snapshot.get("is_fba"),
                source="product_pricing_snapshot",
                raw_payload=offer_snapshot.get("raw_payload") or offer_snapshot or None,
            )
            self.db.add(snapshot)
            await self.db.flush()
        except Exception as exc:
            logger.info("Failed to persist offer snapshot for %s: %s", asin, exc)

    def describe_readiness(self) -> dict[str, Any]:
        return {
            "years": self.year_diagnostics,
            "discovered_asins": sorted(self.discovered_asins),
            "discovered_asins_count": len(self.discovered_asins),
            "catalog_enrichment": {
                "attempted": self.enrichment_attempted,
                "failed_asins": sorted(self.enrichment_failed_asins),
                "partial": self.enrichment_partial,
            },
            "brand_analytics": {
                "available": self.brand_analytics_available,
                "attempted": self._brand_analytics_attempted,
                "fetched": self._brand_analytics_cache is not None,
                "term_count": (self._brand_analytics_cache or {}).get("term_count"),
                "error": self.brand_analytics_error,
            },
            "discovery_errors": list(self.discovery_errors),
        }

    def describe(self) -> dict:
        return {
            "name": self.source_name,
            "details": {
                "account_id": str(self.account_id),
                "brand_filter": self.brand_filter,
                "asin_filter_count": len(self.asin_list or []),
                "discovered_asins_count": len(self.discovered_asins),
            },
        }


@dataclass
class ManualUploadDataSource:
    """Adapter backed by user-uploaded external yearly product exports.

    Supports any CSV/XLSX export keyed by ASIN with revenue columns.
    Column-alias detection lives in :func:`parse_brand_export`.
    """

    source_files: dict[int, tuple[bytes, str]]  # year -> (data, filename)
    source_name: str = "manual_upload"

    async def fetch_year(self, year: int) -> ParsedBrandExport:
        if year not in self.source_files:
            raise InsufficientDataError(
                year=year,
                source_name=self.source_name,
                detail=f"no external export uploaded for {year}",
            )
        data, filename = self.source_files[year]
        return parse_brand_export(data, filename, year=year)

    def describe(self) -> dict:
        return {
            "name": self.source_name,
            "details": {"years": sorted(self.source_files.keys())},
        }


# Row keys produced by parse_brand_export; Helium 10 rows use the same shape so
# metrics, provenance and the prospect deck read them without special cases.
EXPORT_ROW_KEYS = (
    "asin", "product_name", "brand", "category", "subcategory", "revenue", "units", "price",
    "rating", "reviews", "images", "sellers", "offer_count", "buy_box_owner", "bsr", "status",
    "bullets", "bullet_count", "description", "aplus_content", "has_aplus_content",
    "aplus_module_count", "text_module_count", "image_module_count", "aplus_source",
    "aplus_limitation", "fulfillment", "fba_fees", "actual_fba_fees", "estimated_fba_fees",
    "fee_source", "fee_confidence", "fee_limitation", "best_sales_period", "pack_form",
    "manufacturer", "unit_count",
)
MT360_COLUMNS = [
    "asin", "title", "brand", "subCategories", "totalRevenue", "totalSales", "price", "rating",
    "reviews", "numberOfImages", "sellersQty", "bbSeller", "bsr", "FBA", "fbaFee", "bestMonth",
    "manufacturer", "packageQuantity",
]


def mt360_latest_end(today: date) -> date:
    """Latest MT360 end date: Mon-Fri the Saturday of the week before last, weekends last Saturday."""
    last_saturday = today - timedelta(days=(today.weekday() - 5) % 7)
    return last_saturday if today.weekday() >= 5 else last_saturday - timedelta(days=7)


def _positive(value: Any, *, allow_zero: bool = False) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and (number > 0 or allow_zero and number == 0) else None


def _clean_text(value: Any) -> Optional[str]:
    text = str(value).strip() if value is not None else ""
    return text if text and text != "-" else None


def mt360_row(item: dict) -> dict[str, Any]:
    """One MT360 product row in the parse_brand_export shape."""
    row: dict[str, Any] = {key: None for key in EXPORT_ROW_KEYS}
    for key in ("totalRevenue", "totalSales"):
        try:
            amount = float(item[key])
            if isinstance(item[key], bool) or not math.isfinite(amount) or amount < 0:
                raise ValueError
        except (KeyError, ValueError, TypeError) as exc:
            raise BrandAnalysisDataError(f"Helium 10 market product has missing or invalid {key}") from exc
    subcategories = [s for s in (item.get("subCategories") or []) if isinstance(s, dict)]
    first = subcategories[0] if subcategories else {}
    path = first.get("pathByName") or []
    row.update(
        {
            "asin": str(item.get("asin") or "").strip().upper(),
            "product_name": _clean_text(item.get("title")) or str(item.get("asin") or ""),
            "brand": _clean_text(item.get("brand")),
            "category": _clean_text(path[0]) if path else None,
            "subcategory": _clean_text(first.get("title")) or "Uncategorized",
            "revenue": float(item["totalRevenue"]),
            "units": float(item["totalSales"]),
            "price": _positive(item.get("price")),
            "rating": _positive(item.get("rating")),
            "reviews": _positive(item.get("reviews"), allow_zero=True),
            "images": _positive(item.get("numberOfImages")),
            "sellers": _positive(item.get("sellersQty")),
            "buy_box_owner": _clean_text(item.get("bbSeller")),
            "bsr": _positive(item.get("bsr")),
            "fulfillment": _clean_text(item.get("FBA")) if isinstance(item.get("FBA"), str) else None,
            "fba_fees": _positive(item.get("fbaFee")),
            "best_sales_period": _clean_text(item.get("bestMonth")),
            "manufacturer": _clean_text(item.get("manufacturer")),
            "unit_count": _positive(item.get("packageQuantity")),
        }
    )
    if row["rating"] and row["rating"] > 5:
        row["rating"] = None
    return row


def _mt360_rows(items: list[dict]) -> list[dict]:
    rows = [mt360_row(item) for item in items]
    asins = {row["asin"] for row in rows}
    if "" in asins or len(asins) != len(rows):
        raise BrandAnalysisDataError("Missing or repeated ASIN in the Helium 10 market")
    return rows


@dataclass
class Helium10MarketDataSource:
    """Adapter backed by a Helium 10 Market Tracker 360 market.

    For each calendar year it reads every product of the market with its
    estimated revenue and units for that year (``get_market_products``,
    about two calls per year). Helium 10 figures are modelled estimates, like
    the exports Gioia used to upload; rows from other brands in the market
    are filtered out downstream by brand name.
    """

    market_id: int
    client: Any = None  # app.core.helium10.Helium10Client; resolved lazily
    source_name: str = "helium10_mt360"
    market: Optional[dict] = None
    today: Optional[date] = None
    organization_id: Optional[UUID] = None

    def _client(self):
        if self.client is None:
            from app.core import helium10

            self.client = (
                helium10.get_brand_client(self.organization_id) if self.organization_id else helium10.get_client()
            )
        if self.client is None:
            raise BrandAnalysisDataError(
                "An organization administrator can connect Helium 10 from Brand Analysis."
            )
        return self.client

    def _load_market(self) -> dict:
        if self.market is None:
            markets = self._client().list_markets()
            match = next((m for m in markets if str(m.get("id")) == str(self.market_id)), None)
            if match is None:
                raise BrandAnalysisDataError(
                    f"Market Tracker 360 market {self.market_id} is not in the connected Helium 10 account"
                )
            self.market = match
        return self.market

    def _range(self, start: date, end: date) -> list[dict]:
        market = self._load_market()
        return _mt360_rows(self._client().market_products(
            self.market_id,
            start.isoformat(),
            end.isoformat(),
            parent_data_mode=str(market.get("parentDataMode")).lower() in {"1", "true"},
        ))

    def recent_market(self, days: int) -> dict:
        """Complete, settled MT360 weeks, independent of Amazon account selections."""
        if days not in (28, 91):
            raise ValueError("Only 4 or 13 complete weeks are supported")
        end = mt360_latest_end(self.today or date.today())
        start = end - timedelta(days=days - 1)
        rows = self._range(start, end)
        rows.sort(key=lambda row: (-row["revenue"], row["asin"]))
        fields = ("asin", "product_name", "brand", "category", "units", "revenue", "rating",
                  "reviews", "sellers", "price", "images", "bsr", "buy_box_owner")
        return {
            **self.describe()["details"],
            "source": self.source_name,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "total_units": math.fsum(row["units"] for row in rows) if rows else None,
            "total_revenue": round(math.fsum(row["revenue"] for row in rows), 2) if rows else None,
            "products": [{key: row[key] for key in fields} for row in rows],
        }

    def _fetch_rows(self, year: int) -> list[dict]:
        start = date(year, 1, 1)
        end = min(date(year, 12, 31), mt360_latest_end(self.today or date.today()))
        if (end - start).days + 1 < 28:
            raise BrandAnalysisDataError(f"Market Tracker 360 has fewer than 28 days of {year} so far")
        return self._range(start, end)

    async def fetch_year(self, year: int) -> ParsedBrandExport:
        import asyncio

        from app.core.helium10 import Helium10Error, PartialMarketRows

        expected = None
        try:
            rows = await asyncio.to_thread(self._fetch_rows, year)
        except PartialMarketRows as exc:
            # Keep rows only for a product-level report. Recent market
            # snapshots still reject incomplete totals and percentages.
            rows = _mt360_rows(exc.rows)
            expected = exc.expected
        except Helium10Error as exc:
            raise BrandAnalysisDataError(f"Helium 10 request failed: {exc}") from exc
        if not any(row["revenue"] > 0 for row in rows):
            name = (self.market or {}).get("name") or self.market_id
            raise BrandAnalysisDataError(f"Market Tracker 360 has no {year} sales for market '{name}'")
        frame = pd.DataFrame(rows, columns=list(EXPORT_ROW_KEYS))
        return ParsedBrandExport(
            rows=frame,
            columns=MT360_COLUMNS,
            row_count=len(frame),
            expected_row_count=expected,
            source_name=self.source_name,
            year=year,
        )

    def describe(self) -> dict:
        market = self.market or {}
        from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
        marketplace = str(market.get("marketplace") or "").upper()
        return {
            "name": self.source_name,
            "details": {
                "market_id": self.market_id,
                "market_name": market.get("name"),
                "marketplace": marketplace or None,
                "currency": _CURRENCY_BY_MARKETPLACE.get(marketplace),
            },
        }
