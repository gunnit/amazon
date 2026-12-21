"""Market research endpoints."""
import asyncio
from datetime import datetime
import logging
import re
import time
from typing import List, Optional
from uuid import UUID
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select as sa_select

from app.api.deps import CurrentUser, CurrentOrganization, DbSession
from app.core import helium10
from app.schemas.market_research import (
    MarketResearchCreate,
    MarketResearchResponse,
    MarketResearchListItem,
    ComparisonMatrixResponse,
    MarketMetricRequest,
    MarketSearchRequest,
    MarketSearchResult,
    MarketSearchResponse,
    ProductSnapshot,
    CompetitorSnapshot,
    AIAnalysis,
    AIRecommendation,
)
from app.services.market_research_service import (
    MarketResearchService,
    process_report_background,
    _backfill_missing_prices,
    _detect_sentinel_prices,
    _metric_value,
    _flag_sentinel_prices,
    related_catalog_rows,
)
from app.config import settings
from workers.tasks.market_research import process_market_research

logger = logging.getLogger(__name__)

router = APIRouter()

MARKET_SEARCH_RESULT_LIMIT = 20
MARKET_SEARCH_CANDIDATE_LIMIT = 60


def _classify_market_search_pricing_failure(exc: Exception) -> str:
    """Map pricing lookup failures to stable UI-facing reason codes."""
    error_code = str(getattr(exc, "error_code", "") or getattr(exc, "code", "")).lower()
    message = str(exc).lower()
    if "throttl" in error_code or "throttl" in message:
        return "pricing_throttled"
    if (
        "forbidden" in error_code
        or "unauthorized" in error_code
        or "accessdenied" in error_code
        or "403" in message
        or "forbidden" in message
        or "not authorized" in message
    ):
        return "pricing_forbidden"
    return "pricing_failed"


def _mark_missing_price(row: dict, reason: str) -> None:
    missing = list(row.get("missing_data") or [])
    if "price" not in missing:
        missing.append("price")
    row["missing_data"] = missing
    row["price_unavailable_reason"] = reason


def _coerce_positive_price(value) -> Optional[float]:
    return _metric_value("price", value)


def _report_to_response(report) -> MarketResearchResponse:
    """Convert a MarketResearchReport model to response schema."""
    product_snapshot = None
    if report.product_snapshot:
        product_snapshot = ProductSnapshot(**report.product_snapshot)

    competitor_data = None
    if report.competitor_data:
        competitor_data = [CompetitorSnapshot(**c) for c in report.competitor_data]

    # Distinguish "AI narrative is off because no key is configured" from
    # "the AI call failed for this report" so the UI can be honest about it.
    ai_status = None
    if report.status == "completed":
        if report.ai_analysis:
            ai_status = "ok"
        elif settings.ANTHROPIC_API_KEY:
            ai_status = "unavailable"
        else:
            ai_status = "unconfigured"

    ai_analysis = None
    if report.ai_analysis:
        recs = [
            AIRecommendation(**r) for r in report.ai_analysis.get("recommendations", [])
        ]
        ai_analysis = AIAnalysis(
            strengths=report.ai_analysis.get("strengths", []),
            weaknesses=report.ai_analysis.get("weaknesses", []),
            recommendations=recs,
            overall_score=report.ai_analysis.get("overall_score", 50),
            summary=report.ai_analysis.get("summary", ""),
        )

    return MarketResearchResponse(
        id=str(report.id),
        organization_id=str(report.organization_id),
        account_id=str(report.account_id),
        source_asin=report.source_asin,
        marketplace=report.marketplace,
        language=report.language,
        title=report.title,
        status=report.status,
        progress_step=report.progress_step,
        progress_pct=report.progress_pct or 0,
        error_message=report.error_message,
        product_snapshot=product_snapshot,
        competitor_data=competitor_data,
        ai_analysis=ai_analysis,
        ai_status=ai_status,
        created_at=report.created_at.isoformat() if report.created_at else "",
        completed_at=report.completed_at.isoformat() if report.completed_at else None,
        last_refreshed_at=(
            report.last_refreshed_at.isoformat() if report.last_refreshed_at else None
        ),
    )


@router.post("/generate", response_model=MarketResearchResponse)
async def generate_report(
    data: MarketResearchCreate,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Create a new market research report.

    Competitors are discovered automatically via SP-API catalog search.
    Optionally, extra_competitor_asins can be provided to include specific ASINs.
    """
    if data.extra_competitor_asins and len(data.extra_competitor_asins) > settings.MARKET_RESEARCH_MAX_COMPETITORS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Maximum {settings.MARKET_RESEARCH_MAX_COMPETITORS} extra competitors allowed",
        )

    service = MarketResearchService(db)
    try:
        report = await service.create_report(
            org_id=organization.id,
            user_id=current_user.id,
            data=data,
        )
        await db.commit()
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(e),
        )

    task_kwargs = {
        "extra_asins": data.extra_competitor_asins or [],
        "market_competitor_asins": data.market_competitor_asins or [],
        "search_query": data.search_query,
        "search_type": data.search_type,
        "market_search_results": [
            snapshot.model_dump()
            for snapshot in (data.market_search_results or [])
        ],
    }

    def _run_inline() -> None:
        import threading

        thread = threading.Thread(
            target=process_report_background,
            args=(str(report.id),),
            kwargs=task_kwargs,
            daemon=True,
        )
        thread.start()

    if settings.run_tasks_inline:
        # No Celery worker in this deployment: dispatch in-process deterministically.
        _run_inline()
    else:
        try:
            process_market_research.delay(str(report.id), **task_kwargs)
        except Exception:
            logger.exception(
                "Failed to enqueue market research %s on Celery; falling back to in-process thread",
                report.id,
            )
            _run_inline()

    return _report_to_response(report)


@router.get("", response_model=List[MarketResearchListItem])
async def list_reports(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    limit: int = 20,
    offset: int = 0,
    account_id: Optional[UUID] = None,
):
    """List market research reports for the organization."""
    service = MarketResearchService(db)
    reports = await service.list_reports(organization.id, limit, offset, account_id)

    return [
        MarketResearchListItem(
            id=str(r.id),
            account_id=str(r.account_id) if r.account_id else None,
            title=r.title,
            source_asin=r.source_asin,
            status=r.status,
            language=r.language,
            created_at=r.created_at.isoformat() if r.created_at else "",
            competitor_count=len(r.competitor_data) if r.competitor_data else 0,
        )
        for r in reports
    ]


@router.get("/{report_id}", response_model=MarketResearchResponse)
async def get_report(
    report_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Get a market research report by ID."""
    service = MarketResearchService(db)
    report = await service.get_report(report_id, organization.id)

    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not found",
        )

    return _report_to_response(report)


@router.post("/{report_id}/refresh", response_model=MarketResearchResponse)
async def refresh_report(
    report_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Refresh competitor snapshots for an existing completed report."""
    from app.core.amazon.credentials import resolve_credentials
    from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace
    from app.models.amazon_account import AmazonAccount
    from app.models.market_research import MarketResearchReport
    from app.services.market_research_service import _fetch_product_data
    from app.services.market_search_evidence import fill_saved_market_rows

    result = await db.execute(
        sa_select(MarketResearchReport)
        .where(
            MarketResearchReport.id == report_id,
            MarketResearchReport.organization_id == organization.id,
        )
        .with_for_update()
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not found",
        )

    if report.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only completed reports can be refreshed",
        )

    existing_competitors = report.competitor_data or []
    if not existing_competitors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Report has no competitor data to refresh",
        )

    result = await db.execute(
        sa_select(AmazonAccount).where(
            AmazonAccount.id == report.account_id,
            AmazonAccount.organization_id == organization.id,
        )
    )
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found or does not belong to organization",
        )

    try:
        credentials = resolve_credentials(account, organization)
        marketplace = resolve_marketplace(account.marketplace_country)
        client = SPAPIClient(
            credentials,
            marketplace,
            account_type=account.account_type.value,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to connect to Amazon SP-API: {exc}",
        )

    refreshed_competitors = []
    total_competitors = len(existing_competitors)
    for index, existing_snapshot in enumerate(existing_competitors):
        current_snapshot = dict(existing_snapshot or {})
        asin = current_snapshot.get("asin")

        if not asin:
            fetch_errors = list(current_snapshot.get("fetch_errors") or [])
            fetch_errors.append("asin:missing")
            current_snapshot["fetch_errors"] = list(dict.fromkeys(fetch_errors))
            refreshed_competitors.append(current_snapshot)
        else:
            fresh_snapshot = _fetch_product_data(client, str(asin).upper(), organization_id=organization.id)
            merged_snapshot = dict(current_snapshot)
            merged_snapshot.update(fresh_snapshot)
            if fresh_snapshot.get("fetch_errors"):
                merged_snapshot["fetch_errors"] = fresh_snapshot["fetch_errors"]
            else:
                merged_snapshot.pop("fetch_errors", None)
            if "catalog_unavailable_reason" not in fresh_snapshot:
                merged_snapshot.pop("catalog_unavailable_reason", None)
            if "pricing_unavailable_reason" not in fresh_snapshot:
                merged_snapshot.pop("pricing_unavailable_reason", None)
            refreshed_competitors.append(merged_snapshot)

        if index < total_competitors - 1:
            time.sleep(1.0)

    # Re-run the batched price backfill and sentinel detection over the
    # refreshed dataset: a placeholder price that appears for the first time
    # during a refresh must be flagged exactly like at generation time.
    product_snapshot = dict(report.product_snapshot or {})
    all_snapshots = ([product_snapshot] if product_snapshot else []) + refreshed_competitors
    _backfill_missing_prices(client, all_snapshots)
    await fill_saved_market_rows(db, account, all_snapshots)
    _flag_sentinel_prices(all_snapshots)
    if product_snapshot:
        report.product_snapshot = product_snapshot

    report.competitor_data = refreshed_competitors
    report.last_refreshed_at = datetime.utcnow()
    await db.commit()
    await db.refresh(report)

    return _report_to_response(report)


@router.get("/{report_id}/comparison-matrix", response_model=ComparisonMatrixResponse)
async def get_comparison_matrix(
    report_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Get a dimension-by-dimension comparison matrix for a completed report."""
    service = MarketResearchService(db)
    report = await service.get_report(report_id, organization.id)

    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not found",
        )

    if report.status != "completed" or not report.product_snapshot or not report.competitor_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Comparison matrix is only available for completed reports with competitor data",
        )

    return service.get_comparison_matrix(report)


@router.delete("/{report_id}")
async def delete_report(
    report_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Delete a market research report."""
    service = MarketResearchService(db)
    deleted = await service.delete_report(report_id, organization.id)

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not found",
        )

    await db.commit()
    return {"status": "deleted"}


_REFERENCE_FIELDS = ("price", "rating", "review_count")


def _reference_asin(data: MarketSearchRequest) -> str | None:
    """Recognize pasted ASINs without changing intentional brand searches."""
    if data.search_type == "brand":
        return None
    query = data.query.strip().upper()
    link = re.match(
        r"^(?:HTTPS?://)?(?:WWW\.|M\.)?AMAZON\.[A-Z]{2,3}(?:\.[A-Z]{2})?/"
        r"(?:[^?#]*/)?(?:DP|GP/PRODUCT)/([A-Z0-9]{10})(?:[/?#]|$)", query,
    )
    if link:
        return link.group(1)
    if re.fullmatch(r"B0[A-Z0-9]{8}", query):
        return query
    if data.search_type == "asin":
        if not re.fullmatch(r"[A-Z0-9]{10}", query):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid ASIN")
        return query
    return None


def _fill_reference_from_helium(item: dict, organization_id: UUID, country: str) -> None:
    """One opt-in lookup, scoped to this organization's requested ASIN and store."""
    try:
        provider = helium10.get_brand_client(organization_id)
        if not provider or not provider.available:
            item["enrichment_status"] = "not_connected" if not provider else "unavailable"
            return
        asin = item["asin"]
        payload = provider.get_listing_details(asin, country, strict=True)
        metrics = helium10.extract_metrics(payload, asin=asin, country=country)
    except helium10.Helium10QuotaError:
        item["enrichment_status"] = "quota_exceeded"
        return
    except Exception as exc:
        logger.warning("ASIN metric lookup unavailable (%s)", type(exc).__name__)
        item["enrichment_status"] = "unavailable"
        return

    filled = []
    for key in _REFERENCE_FIELDS:
        value = _metric_value(key, metrics.get(key))
        if item.get(key) is None and value is not None:
            item[key] = value
            item.setdefault("metric_sources", {})[key] = "helium10"
            filled.append(key)
    # Optional modeled estimates can arrive alongside the same strict
    # listing response. No additional requests or sales extrapolation.
    for key in ("estimated_monthly_sales", "estimated_revenue"):
        if item.get(key) is None and metrics.get(key) is not None:
            item[key] = metrics[key]
            filled.append(key)
    if filled:
        item["helium10_fields"] = sorted(set(item.get("helium10_fields") or []) | set(filled))
    if any(item.get(k) is None for k in _REFERENCE_FIELDS):
        item["enrichment_status"] = "no_data"


async def _complete_reference(db, account, item: dict, enrich: bool | None) -> None:
    from app.services.market_search_evidence import fill_saved_metrics
    from app.models.product import Product

    for key in _REFERENCE_FIELDS:
        item[key] = _metric_value(key, item.get(key))
        if item[key] is not None:
            item.setdefault("metric_sources", {})[key] = "amazon"
    await fill_saved_metrics(db, account, item)
    if any(item.get(k) is None for k in _REFERENCE_FIELDS):
        # Automatic enrichment remains competitor-only. A user can request
        # the exact product in their own catalog from either ASIN search tab.
        if enrich is None and settings.HELIUM10_MARKET_RESEARCH_FILL:
            owned = await db.execute(sa_select(Product.id).where(
                Product.account_id == account.id, Product.asin == item["asin"]
            ).limit(1))
            enrich = owned.scalar_one_or_none() is None
            if not enrich:
                item["enrichment_status"] = "own_catalog"
        if enrich:
            await asyncio.to_thread(
                _fill_reference_from_helium, item, account.organization_id, account.marketplace_country.upper()
            )
        else:
            item.setdefault("enrichment_status", "disabled")
    if item["price"] is not None:
        item.pop("price_unavailable_reason", None)
    item["missing_data"] = [k for k in (*_REFERENCE_FIELDS, "bsr") if item.get(k) is None] or None


@router.post("/complete-metrics", response_model=List[MarketSearchResult])
async def complete_market_metrics(
    data: MarketMetricRequest,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Return recent observations for up to five chosen listings, without updating a report."""
    from app.core.amazon.credentials import resolve_credentials
    from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.services.market_search_evidence import fill_saved_market_rows

    account = (await db.execute(sa_select(AmazonAccount).where(
        AmazonAccount.id == data.account_id,
        AmazonAccount.organization_id == organization.id,
        AmazonAccount.is_active.is_(True),
    ))).scalar_one_or_none()
    if not account:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Active account not found")
    country = account.marketplace_country.strip().upper()
    requested = {target.asin: target.fields for target in data.targets}
    if len(requested) != len(data.targets) or not country:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Expected unique ASINs and marketplace")
    if data.report_id:
        report = await MarketResearchService(db).get_report(data.report_id, organization.id)
        if not report or report.account_id != account.id or report.status != "completed":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Completed report not found for this account")
        snapshots = [report.product_snapshot or {}, *(report.competitor_data or [])]
        allowed = {(row.get("asin") or "").strip().upper() for row in snapshots}
        if (report.marketplace or "").strip().upper() != country or not requested.keys() <= allowed:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Report listing or marketplace mismatch")

    # A fresh view starts empty, even if an old report had a value for this ASIN.
    rows = [{"asin": asin} for asin in requested]
    prices = [asin for asin, fields in requested.items() if "price" in fields]
    if prices and account.account_type == AccountType.SELLER:
        try:
            client = SPAPIClient(
                resolve_credentials(account, organization), resolve_marketplace(country),
                account_type=account.account_type.value,
            )
            offers = await asyncio.wait_for(
                asyncio.to_thread(client.get_market_prices_for_asins, prices), timeout=15,
            )
            for row in rows:
                value = _metric_value("price", offers.get(row["asin"]))
                if value is not None and row["asin"] in prices:
                    row.update(price=value, metric_sources={"price": "amazon"})
            _flag_sentinel_prices(rows)
            for row in rows:
                if row.pop("price_unreliable", False):
                    row.pop("price")
                    row.pop("metric_sources")
        except Exception as exc:
            logger.warning("Market comparison pricing unavailable (%s)", type(exc).__name__)

    await fill_saved_market_rows(db, account, rows)
    # Check one listing at a time. A quota or connectivity failure stops the
    # batch, retaining the observations already recovered for every listing.
    stop = None
    deadline = time.monotonic() + 45
    for index, row in enumerate(rows):
        fields = requested[row["asin"]]
        if not any(row.get(field) is None for field in fields):
            continue
        if stop:
            row["enrichment_status"] = stop
            continue
        # Never let a late provider thread modify a timed-out response.
        candidate = dict(row, metric_sources=dict(row.get("metric_sources") or {}))
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_fill_reference_from_helium, candidate, organization.id, country),
                timeout=max(0, deadline - time.monotonic()),
            )
            rows[index] = row = candidate
        except asyncio.TimeoutError:
            row["enrichment_status"] = "unavailable"
        if row.get("enrichment_status") in ("quota_exceeded", "not_connected", "unavailable"):
            stop = row["enrichment_status"]
        elif not any(row.get(field) is None for field in fields):
            row.pop("enrichment_status", None)

    _flag_sentinel_prices(rows)
    for row in rows:
        if row.get("price_unreliable"):
            _mark_missing_price(row, "price_unreliable")
        row["missing_data"] = [
            field for field in _REFERENCE_FIELDS
            if row.get(field) is None or (field == "price" and row.get("price_unreliable"))
        ] or None
    return [MarketSearchResult(**row) for row in rows]


@router.post("/market-search", response_model=MarketSearchResponse)
async def market_search(
    data: MarketSearchRequest,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Search the market by keyword, brand, or ASIN (Market Tracker 360).

    Returns a list of products found on Amazon matching the search query,
    with their metrics (price, BSR, reviews, rating).
    """
    from sqlalchemy import select as sa_select
    from app.models.amazon_account import AmazonAccount
    from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace
    from app.core.amazon.credentials import resolve_credentials
    from app.models.user import Organization
    from app.services.market_search_evidence import fill_saved_market_rows

    reference = _reference_asin(data)

    # Verify account belongs to org
    result = await db.execute(
        sa_select(AmazonAccount).where(
            AmazonAccount.id == UUID(data.account_id),
            AmazonAccount.organization_id == organization.id,
        )
    )
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found or does not belong to organization",
        )

    # Load org for credential resolution
    org_result = await db.execute(
        sa_select(Organization).where(Organization.id == organization.id)
    )
    org = org_result.scalar_one_or_none()

    try:
        credentials = resolve_credentials(account, org)
        marketplace = resolve_marketplace(account.marketplace_country)
        client = SPAPIClient(
            credentials, marketplace,
            account_type=account.account_type.value,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to connect to Amazon SP-API: {e}",
        )

    async def _priced_results(items: List[dict], limit: int, *, selected=False) -> List[dict]:
        """Return up to ``limit`` catalog results, enriching with Pricing API data when possible.

        Products without a price are still returned. The previous behaviour
        silently dropped them, which left the user with an empty market search
        whenever SP-API Pricing wasn't available (vendor accounts, throttling,
        403s, or items with no live offers). Missing fields are flagged via
        ``missing_data`` so the UI can display "N/A" markers explicitly.
        """
        items = items[:limit]
        missing_price_asins = [
            item["asin"]
            for item in items
            if item.get("asin") and item.get("price") is None
        ]
        pricing_failure_reason = None
        if getattr(client, "is_vendor", False):
            price_map = {}
            pricing_failure_reason = "pricing_unsupported_account_type"
        else:
            try:
                price_map = await asyncio.to_thread(client.get_market_prices_for_asins, missing_price_asins) if missing_price_asins else {}
            except Exception as exc:
                pricing_failure_reason = _classify_market_search_pricing_failure(exc)
                logger.warning(
                    "Bulk pricing lookup failed for market search; continuing without prices: %s",
                    exc,
                )
                price_map = {}

        enriched_items: List[dict] = []
        for item in items[:limit]:
            enriched = dict(item)
            if enriched.get("price") is None:
                price = price_map.get(str(enriched.get("asin", "")).upper())
                if price is not None:
                    enriched["price"] = float(price)

            if enriched.get("price") is None:
                _mark_missing_price(
                    enriched,
                    pricing_failure_reason or "api_no_price",
                )
            elif _coerce_positive_price(enriched.get("price")) is None:
                enriched["price"] = None
                _mark_missing_price(enriched, "invalid_price")

            missing_fields = [
                field
                for field in ("price", "bsr", "review_count", "rating")
                if enriched.get(field) is None
            ]
            if missing_fields:
                enriched["missing_data"] = missing_fields

            enriched_items.append(enriched)

        if selected:
            await _complete_reference(db, account, enriched_items[0], data.enrich_asin)
            return enriched_items
        # Also use dated, marketplace-scoped observations for related rows,
        # even on Vendor accounts without the seller-only Pricing API.
        await fill_saved_market_rows(db, account, enriched_items)
        for item in enriched_items:
            if item.get("price") is not None:
                item.pop("price_unavailable_reason", None)
            item["missing_data"] = [k for k in (*_REFERENCE_FIELDS, "bsr") if item.get(k) is None] or None

        # A single-ASIN search must never fan out to paid related lookups.
        if reference:
            return enriched_items

        # Helium 10 last: fills fields Amazon never returns here (rating,
        # review_count, sales estimates) and still-missing prices. Amazon
        # values above are never overwritten.
        try:
            filled = await asyncio.to_thread(
                helium10.fill_market_items,
                enriched_items,
                account.marketplace_country,
                organization_id=organization.id,
            )
        except Exception as exc:
            logger.warning("Helium 10 market-search enrichment failed: %s", exc)
            filled = 0
        if filled:
            for enriched in enriched_items:
                if not enriched.get("helium10_fields"):
                    continue
                if enriched.get("price") is not None:
                    enriched.pop("price_unavailable_reason", None)
                still_missing = [
                    field
                    for field in ("price", "bsr", "review_count", "rating")
                    if enriched.get(field) is None
                ]
                enriched["missing_data"] = still_missing or None

        return enriched_items

    # Perform the search based on type
    from app.core.exceptions import AmazonAPIError

    try:
        if reference:
            from app.services.market_research_service import _fetch_product_data
            product = await asyncio.to_thread(
                _fetch_product_data, client, reference, enrich_third_party=False
            )
            if str(product.get("asin", "")).strip().upper() != reference:
                raise AmazonAPIError("Unexpected ASIN for the requested product")
            product["asin"] = reference
            results = await _priced_results([product], limit=1, selected=True)
            title = product.get("title")
            if title and not data.reference_only:
                try:
                    related = await asyncio.to_thread(
                        client.search_catalog_by_keyword, title[:80], max_results=MARKET_SEARCH_CANDIDATE_LIMIT
                    )
                except Exception as exc:
                    logger.warning("Related product lookup unavailable (%s)", type(exc).__name__)
                    related = []
                related = related_catalog_rows(product, related)
                results.extend(await _priced_results(related, limit=MARKET_SEARCH_RESULT_LIMIT - 1))
        else:
            # keyword or brand search
            raw_results = await asyncio.to_thread(
                client.search_catalog_by_keyword, data.query,
                max_results=MARKET_SEARCH_CANDIDATE_LIMIT,
            )
            results = await _priced_results(raw_results, limit=MARKET_SEARCH_RESULT_LIMIT)
    except AmazonAPIError as e:
        error_code = getattr(e, "error_code", "UNKNOWN")
        if error_code == "THROTTLED":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Amazon API rate limited. Please try again in a few seconds.",
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Amazon API error: {e}",
        )
    except Exception as e:
        logger.exception(f"Unexpected error in market search: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Search failed: {str(e)[:200]}",
        )

    # Flag repeated placeholder prices server-side so every client gets
    # honest data, not just the web UI (which re-applies the same guard).
    sentinel_values = _detect_sentinel_prices(
        [float(r["price"]) for r in results if r.get("price") is not None]
    )
    for r in results:
        price = r.get("price")
        if price is not None and float(price) <= 0:
            r["price"] = None
            _mark_missing_price(r, "invalid_price")
        elif price is not None and float(price) in sentinel_values:
            r["price_unreliable"] = True
            _mark_missing_price(r, "price_unreliable")

    search_results = [
        MarketSearchResult(
            asin=r.get("asin", ""),
            title=r.get("title"),
            brand=r.get("brand"),
            category=r.get("category"),
            price=r.get("price"),
            bsr=r.get("bsr"),
            bsr_category=r.get("bsr_category"),
            review_count=r.get("review_count"),
            rating=r.get("rating"),
            estimated_monthly_sales=r.get("estimated_monthly_sales"),
            estimated_revenue=r.get("estimated_revenue"),
            helium10_fields=r.get("helium10_fields"),
            metric_sources=r.get("metric_sources"),
            metric_dates=r.get("metric_dates"),
            enrichment_status=r.get("enrichment_status"),
            missing_data=r.get("missing_data") or None,
            price_unreliable=r.get("price_unreliable") or None,
            price_unavailable_reason=r.get("price_unavailable_reason"),
        )
        for r in results
    ]

    return MarketSearchResponse(
        results=search_results,
        total_found=len(search_results),
        query=reference or data.query,
        search_type="asin" if reference else data.search_type,
    )
