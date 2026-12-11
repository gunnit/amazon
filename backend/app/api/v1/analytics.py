"""Analytics and dashboard endpoints."""
from typing import List, Optional
from datetime import date, timedelta, datetime, time as dt_time, timezone
from uuid import UUID
from decimal import Decimal, ROUND_HALF_UP
import logging
import re
from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import Date, Integer, Numeric, String, and_, case, cast, column, func, literal, select, text, true
from sqlalchemy.dialects.postgresql import JSONB

from app.api.deps import CurrentOrganization, CurrentSuperuser, CurrentUser, DbSession
from app.config import settings
from app.models.amazon_account import AmazonAccount
from app.models.order import Order, OrderItem
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics, AdvertisingMetricsByAsin
from app.models.product import Product
from app.services.ads_attribution import complete_sum, console_sales
from app.services.analytics_service import AnalyticsService
from app.services.ai_analysis_service import ProductTrendInsightsAnalysisService
from app.services.product_trends_service import ProductTrendsService, build_rule_based_insights
from app.services.product_scope import has_product_scope, product_scope_conditions
from app.services.sales_metrics import display_revenue_expr, display_units_expr, total_order_items_expr
from app.models.economics import AsinEconomics
from app.models.market_snapshot import FeeEstimate, PriceSnapshot
from app.schemas.analytics import (
    DashboardKPIs, MetricValue, TrendData, TrendDataPoint,
    ComparisonDailyPoint, ComparisonMetric, ComparisonPeriod, ComparisonResponse,
    PaginatedProductPerformance, ProductPerformance, TopPerformers,
    AdvertisingInsights, AdvertisingRecommendation, CampaignDetail, HourlyOrdersData, ProductTrendsResponse,
    ProductTrendInsightsResponse,
    ReturnAsinMetric, ReturnReasonBreakdown, ReturnsAnalyticsResponse, ReturnsSummary,
    ReturnsTrendPoint,
    AdsVsOrganicResponse,
    ProfitabilityProduct, ProfitabilityResponse, ProfitabilityTotals,
    TodayMetricsResponse,
)

router = APIRouter()
logger = logging.getLogger(__name__)

MISSING_DATA_SOURCE = "missing_data_source"
CATEGORY_FILTER_NOT_SUPPORTED = "category_filter_not_supported"
SQL_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
DATA_HEALTH_TABLES = (
    ("sales_data", "date"),
    ("inventory_data", "snapshot_date"),
    ("advertising_metrics", "date"),
    ("returns_data", "return_date"),
    ("bsr_history", "date"),
    ("competitor_history", "date"),
)


def calculate_change(current: float, previous: float) -> tuple:
    """Calculate change percent and trend."""
    if previous == 0:
        change = 100 if current > 0 else 0
    else:
        change = ((current - previous) / previous) * 100

    if change > 5:
        trend = "up"
    elif change < -5:
        trend = "down"
    else:
        trend = "stable"

    return change, trend


def _quoted_identifier(identifier: str) -> str:
    """Return a safely quoted SQL identifier from the static allowlist."""
    if not SQL_IDENTIFIER_RE.fullmatch(identifier):
        raise ValueError(f"Invalid SQL identifier: {identifier}")
    return f'"{identifier}"'


def _decimal_ratio(numerator: Decimal, denominator: Decimal, multiplier: Decimal = Decimal("1")) -> Decimal:
    """Calculate a Decimal ratio with zero protection."""
    if denominator <= 0:
        return Decimal("0")
    return (numerator * multiplier / denominator).quantize(Decimal("0.0001"))


def _validate_period(start_date: date, end_date: date, label: str) -> None:
    """Ensure a date range is valid."""
    if start_date > end_date:
        raise HTTPException(
            status_code=422,
            detail=f"{label}_start must be on or before {label}_end",
        )


def _previous_period(start_date: date, end_date: date) -> tuple[date, date]:
    """Return the immediately preceding period with matching inclusive length."""
    period_days = (end_date - start_date).days + 1
    prev_end = start_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=period_days - 1)
    return prev_start, prev_end


def _accounts_query(organization_id: UUID, account_ids: Optional[List[UUID]]) -> select:
    """Build the organization-scoped account id query."""
    query = select(AmazonAccount.id).where(AmazonAccount.organization_id == organization_id)
    if account_ids:
        query = query.where(AmazonAccount.id.in_(account_ids))
    return query


async def _validate_account_ids(
    db: DbSession,
    organization_id: UUID,
    account_ids: Optional[List[UUID]],
) -> None:
    """Ensure all requested account ids belong to the organization."""
    if not account_ids:
        return
    rows = (
        await db.execute(
            select(AmazonAccount.id).where(
                AmazonAccount.id.in_(account_ids),
                AmazonAccount.organization_id == organization_id,
            )
        )
    ).scalars().all()
    missing = set(account_ids) - set(rows)
    if missing:
        raise HTTPException(status_code=404, detail="Account not found")


def _resolve_optional_date_range(
    date_from: Optional[date],
    date_to: Optional[date],
) -> tuple[Optional[date], Optional[date]]:
    """Default an empty date range to the last 30 days while allowing partial bounds."""
    if date_from is None and date_to is None:
        return date.today() - timedelta(days=30), date.today()
    return date_from, date_to


def _order_datetime_bounds(
    date_from: Optional[date],
    date_to: Optional[date],
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Convert inclusive date filters to timestamp bounds for order queries."""
    start = None
    end = None
    if date_from:
        start = datetime.combine(date_from, dt_time.min).replace(tzinfo=timezone.utc)
    if date_to:
        end = datetime.combine(date_to + timedelta(days=1), dt_time.min).replace(tzinfo=timezone.utc)
    return start, end


def _return_rate_percent(returned_units: int, ordered_units: Optional[int]) -> Optional[float]:
    """Return a percentage-based return rate when a denominator is available."""
    if not ordered_units:
        return None
    rate = _decimal_ratio(
        Decimal(returned_units),
        Decimal(ordered_units),
        multiplier=Decimal("100"),
    )
    return float(rate)


def _merge_account_ids(
    account_id: Optional[UUID],
    account_ids: Optional[List[UUID]],
) -> Optional[List[UUID]]:
    """Normalize singular/plural account query params into one list."""
    merged: list[UUID] = []
    if account_id:
        merged.append(account_id)
    if account_ids:
        merged.extend(account_ids)

    if not merged:
        return None

    return list(dict.fromkeys(merged))


def _normalize_optional_asin(asin: Optional[str]) -> Optional[str]:
    """Normalize optional ASIN filters across analytics endpoints."""
    if asin is None:
        return None
    normalized = asin.strip().upper()
    return normalized or None


def _sales_period_query(
    accounts_query,
    start_date: date,
    end_date: date,
    category: Optional[str] = None,
    brand: Optional[str] = None,
):
    """Sales totals of a period: the daily-total rows, or the per-ASIN rows of the
    products matching the brand/category (never both)."""
    columns = (
        func.sum(display_revenue_expr()).label("revenue"),
        func.sum(display_units_expr()).label("units"),
        total_order_items_expr().label("orders"),
        func.sum(SalesData.browser_sessions + SalesData.mobile_sessions).label("sessions"),
        func.array_agg(func.distinct(SalesData.currency)).label("currencies"),
    )
    if has_product_scope(brand, category):
        return (
            select(*columns)
            .select_from(SalesData)
            .join(
                Product,
                and_(
                    Product.account_id == SalesData.account_id,
                    Product.asin == SalesData.asin,
                ),
            )
            .where(
                SalesData.account_id.in_(accounts_query),
                SalesData.asin != DAILY_TOTAL_ASIN,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
                *product_scope_conditions(brand, category),
            )
        )
    return select(*columns).where(
        SalesData.account_id.in_(accounts_query),
        SalesData.asin == DAILY_TOTAL_ASIN,
        SalesData.date >= start_date,
        SalesData.date <= end_date,
    )


async def _get_sales_period_metrics(
    db: DbSession,
    accounts_query,
    start_date: date,
    end_date: date,
    category: Optional[str] = None,
    brand: Optional[str] = None,
) -> dict:
    """Aggregate revenue, units, orders, and AOV for a period."""
    query = _sales_period_query(accounts_query, start_date, end_date, category, brand)

    row = (await db.execute(query)).one()
    currencies = {c for c in row.currencies or [] if c}
    revenue = float(row.revenue) if row.revenue is not None and len(currencies) == 1 else None
    units = int(row.units) if row.units is not None else None
    orders = int(row.orders) if row.orders is not None else None
    sessions = int(row.sessions or 0)

    return {
        "revenue": revenue,
        "units": units,
        "orders": orders,
        "currencies": currencies,
        "average_order_value": revenue / orders if orders and revenue is not None else None,
        "sessions": sessions,
        "conversion_rate": (units / sessions * 100) if sessions > 0 and units is not None else None,
    }


def _sales_daily_revenue_query(
    accounts_query,
    start_date: date,
    end_date: date,
    category: Optional[str] = None,
    brand: Optional[str] = None,
):
    """Daily revenue with the same scope rule as ``_sales_period_query``."""
    columns = (SalesData.date.label("period_date"), func.sum(display_revenue_expr()).label("revenue"))
    if has_product_scope(brand, category):
        query = (
            select(*columns)
            .select_from(SalesData)
            .join(
                Product,
                and_(
                    Product.account_id == SalesData.account_id,
                    Product.asin == SalesData.asin,
                ),
            )
            .where(
                SalesData.account_id.in_(accounts_query),
                SalesData.asin != DAILY_TOTAL_ASIN,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
                *product_scope_conditions(brand, category),
            )
        )
    else:
        query = select(*columns).where(
            SalesData.account_id.in_(accounts_query),
            SalesData.asin == DAILY_TOTAL_ASIN,
            SalesData.date >= start_date,
            SalesData.date <= end_date,
        )
    return query.group_by(SalesData.date).order_by(SalesData.date)


async def _get_sales_daily_revenue(
    db: DbSession,
    accounts_query,
    start_date: date,
    end_date: date,
    category: Optional[str] = None,
    brand: Optional[str] = None,
) -> dict[date, float]:
    """Aggregate daily revenue using the same comparison filters as sales metrics."""
    query = _sales_daily_revenue_query(accounts_query, start_date, end_date, category, brand)

    rows = (await db.execute(query)).all()
    return {
        row.period_date: float(row.revenue or 0)
        for row in rows
    }


async def _get_returns_period_count(
    db: DbSession,
    accounts_query,
    start_date: date,
    end_date: date,
    category: Optional[str] = None,
    brand: Optional[str] = None,
) -> int:
    """Count return records for a comparison period."""
    if has_product_scope(brand, category):
        query = (
            select(func.count(ReturnData.id))
            .select_from(ReturnData)
            .join(
                Product,
                and_(
                    Product.account_id == ReturnData.account_id,
                    Product.asin == ReturnData.asin,
                ),
            )
            .where(
                ReturnData.account_id.in_(accounts_query),
                ReturnData.return_date >= start_date,
                ReturnData.return_date <= end_date,
                *product_scope_conditions(brand, category),
            )
        )
    else:
        query = (
            select(func.count(ReturnData.id))
            .where(
                ReturnData.account_id.in_(accounts_query),
                ReturnData.return_date >= start_date,
                ReturnData.return_date <= end_date,
            )
        )

    return int((await db.execute(query)).scalar() or 0)


async def _get_advertising_period_metrics(
    db: DbSession,
    accounts_query,
    start_date: date,
    end_date: date,
) -> dict:
    """Aggregate advertising metrics for a period."""
    query = (
        select(
            func.sum(AdvertisingMetrics.cost).label("spend"),
            complete_sum(console_sales(AdvertisingMetrics)).label("ad_sales"),
            func.sum(AdvertisingMetrics.impressions).label("impressions"),
            func.sum(AdvertisingMetrics.clicks).label("clicks"),
            func.array_agg(func.distinct(AmazonAccount.marketplace_country)).label("countries"),
        )
        .select_from(AdvertisingMetrics)
        .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
        .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
        .where(
            AmazonAccount.id.in_(accounts_query),
            AdvertisingMetrics.date >= start_date,
            AdvertisingMetrics.date <= end_date,
        )
    )

    row = (await db.execute(query)).one()
    from app.services.catalog_service import _marketplace_currency
    currencies = {_marketplace_currency(c) for c in row.countries or [] if c}
    spend = float(row.spend or 0)
    ad_sales = float(row.ad_sales) if row.ad_sales is not None else None
    impressions = int(row.impressions or 0)
    clicks = int(row.clicks or 0)

    return {
        "currencies": currencies,
        "spend": spend if len(currencies) == 1 else None,
        "ad_sales": ad_sales if len(currencies) == 1 else None,
        "impressions": impressions,
        "clicks": clicks,
        "roas": ad_sales / spend if len(currencies) == 1 and spend > 0 and ad_sales is not None else None,
        "acos": (spend / ad_sales) * 100 if len(currencies) == 1 and ad_sales is not None and ad_sales > 0 else None,
        "ctr": (clicks / impressions) * 100 if impressions > 0 else 0,
    }


async def _get_ads_coverage(
    db: DbSession,
    accounts_query,
) -> tuple[Optional[date], Optional[date]]:
    """Min/max advertising metric dates for the scoped accounts, across all time.

    Lets the frontend distinguish "no ads data yet" from "zero ad performance
    in the selected period".
    """
    campaigns_query = select(AdvertisingCampaign.id).where(
        AdvertisingCampaign.account_id.in_(accounts_query)
    )
    row = (
        await db.execute(
            select(
                func.min(AdvertisingMetrics.date).label("ads_from"),
                func.max(AdvertisingMetrics.date).label("ads_until"),
            ).where(AdvertisingMetrics.campaign_id.in_(campaigns_query))
        )
    ).one()
    return row.ads_from, row.ads_until


def _build_comparison_metric(
    metric_name: str,
    label: str,
    value_format: str,
    current_value: Optional[float] = None,
    previous_value: Optional[float] = None,
    *,
    is_available: bool = True,
    unavailable_reason: Optional[str] = None,
) -> ComparisonMetric:
    """Construct a metric comparison payload with trend metadata."""
    change_percent = None
    trend = "stable"

    if current_value is None:
        is_available = False
        unavailable_reason = unavailable_reason or MISSING_DATA_SOURCE
    if is_available and current_value is not None and previous_value is not None:
        change_percent, trend = calculate_change(current_value, previous_value)

    return ComparisonMetric(
        metric_name=metric_name,
        label=label,
        current_value=current_value,
        previous_value=previous_value,
        change_percent=change_percent,
        trend=trend,
        format=value_format,
        is_available=is_available,
        unavailable_reason=unavailable_reason,
    )


def _metric_value_from_comparison(metric: ComparisonMetric) -> MetricValue:
    """Adapt a comparison metric to dashboard KPI schema."""
    return MetricValue(
        value=metric.current_value or 0,
        previous_value=metric.previous_value,
        change_percent=metric.change_percent,
        trend=metric.trend,
        is_available=metric.is_available,
        unavailable_reason=metric.unavailable_reason,
    )


async def _build_period_comparison(
    db: DbSession,
    organization_id: UUID,
    period_1_start: date,
    period_1_end: date,
    period_2_start: date,
    period_2_end: date,
    account_ids: Optional[List[UUID]] = None,
    category: Optional[str] = None,
    preset: Optional[str] = None,
    brand: Optional[str] = None,
) -> ComparisonResponse:
    """Build a period-over-period comparison response."""
    _validate_period(period_1_start, period_1_end, "period1")
    _validate_period(period_2_start, period_2_end, "period2")

    accounts_query = _accounts_query(organization_id, account_ids)
    current_sales = await _get_sales_period_metrics(db, accounts_query, period_1_start, period_1_end, category, brand)
    previous_sales = await _get_sales_period_metrics(db, accounts_query, period_2_start, period_2_end, category, brand)
    current_returns = await _get_returns_period_count(db, accounts_query, period_1_start, period_1_end, category, brand)
    previous_returns = await _get_returns_period_count(db, accounts_query, period_2_start, period_2_end, category, brand)
    current_daily_revenue = await _get_sales_daily_revenue(
        db, accounts_query, period_1_start, period_1_end, category, brand
    )
    previous_daily_revenue = await _get_sales_daily_revenue(
        db, accounts_query, period_2_start, period_2_end, category, brand
    )

    currencies = current_sales.get("currencies", set()) | previous_sales.get("currencies", set())
    mixed_currency = len(currencies) > 1
    period_1_days = (period_1_end - period_1_start).days + 1
    period_2_days = (period_2_end - period_2_start).days + 1
    series_length = max(period_1_days, period_2_days)
    daily_series = [
        ComparisonDailyPoint(
            day_offset=day_offset,
            period_1_date=(
                period_1_start + timedelta(days=day_offset)
                if day_offset < period_1_days
                else None
            ),
            period_1_revenue=(
                current_daily_revenue.get(period_1_start + timedelta(days=day_offset))
                if day_offset < period_1_days and not mixed_currency
                else None
            ),
            period_2_date=(
                period_2_start + timedelta(days=day_offset)
                if day_offset < period_2_days
                else None
            ),
            period_2_revenue=(
                previous_daily_revenue.get(period_2_start + timedelta(days=day_offset))
                if day_offset < period_2_days and not mixed_currency
                else None
            ),
        )
        for day_offset in range(series_length)
    ]

    metrics = [
        _build_comparison_metric(
            "revenue",
            "Revenue",
            "currency",
            None if mixed_currency else current_sales["revenue"],
            None if mixed_currency else previous_sales["revenue"],
            unavailable_reason="mixed_currency" if mixed_currency else None,
        ),
        _build_comparison_metric(
            "units",
            "Units Sold",
            "number",
            current_sales["units"],
            previous_sales["units"],
        ),
        _build_comparison_metric(
            "orders",
            "Orders",
            "number",
            current_sales["orders"],
            previous_sales["orders"],
        ),
        _build_comparison_metric(
            "returns",
            "Returns",
            "number",
            float(current_returns),
            float(previous_returns),
        ),
    ]

    if has_product_scope(brand, category):
        metrics.extend([
            _build_comparison_metric(
                "roas",
                "ROAS",
                "ratio",
                is_available=False,
                unavailable_reason=CATEGORY_FILTER_NOT_SUPPORTED,
            ),
            _build_comparison_metric(
                "ctr",
                "CTR",
                "percent",
                is_available=False,
                unavailable_reason=CATEGORY_FILTER_NOT_SUPPORTED,
            ),
        ])
    else:
        current_ads = await _get_advertising_period_metrics(db, accounts_query, period_1_start, period_1_end)
        previous_ads = await _get_advertising_period_metrics(db, accounts_query, period_2_start, period_2_end)
        metrics.extend([
            _build_comparison_metric(
                "roas",
                "ROAS",
                "ratio",
                current_ads["roas"],
                previous_ads["roas"],
            ),
            _build_comparison_metric(
                "ctr",
                "CTR",
                "percent",
                current_ads["ctr"],
                previous_ads["ctr"],
            ),
        ])

    return ComparisonResponse(
        currency=next(iter(currencies)) if len(currencies) == 1 else None,
        preset=preset,
        category=category,
        brand=brand,
        period_1=ComparisonPeriod(start=period_1_start, end=period_1_end),
        period_2=ComparisonPeriod(start=period_2_start, end=period_2_end),
        metrics=metrics,
        daily_series=daily_series,
    )


@router.get("/dashboard", response_model=DashboardKPIs)
async def get_dashboard_kpis(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
):
    """Get dashboard KPIs with comparisons.

    A brand or category narrows sales to the matching products. Advertising
    is reported per campaign, not per product, so its metrics are then
    unavailable rather than shown unfiltered.
    """
    await _validate_account_ids(db, organization.id, account_ids)
    _validate_period(start_date, end_date, "period")
    prev_start, prev_end = _previous_period(start_date, end_date)
    accounts_query = _accounts_query(organization.id, account_ids)
    scoped = has_product_scope(brand, category)
    sales_current = await _get_sales_period_metrics(db, accounts_query, start_date, end_date, category, brand)
    sales_previous = await _get_sales_period_metrics(db, accounts_query, prev_start, prev_end, category, brand)
    ads_current = await _get_advertising_period_metrics(db, accounts_query, start_date, end_date)
    ads_previous = await _get_advertising_period_metrics(db, accounts_query, prev_start, prev_end)
    ads_data_from, ads_data_until = await _get_ads_coverage(db, accounts_query)
    ads_available = not scoped and bool(
        ads_current.get("impressions", 0) or ads_current.get("clicks", 0) or ads_current.get("spend", 0)
    )
    if scoped:
        ads_reason = CATEGORY_FILTER_NOT_SUPPORTED
    elif ads_available:
        ads_reason = None
    else:
        # "Not connected" only when no scoped account holds advertising
        # credentials; otherwise the period simply has no ads data.
        ads_connected = bool(
            (
                await db.execute(
                    select(func.count(AmazonAccount.id)).where(
                        AmazonAccount.id.in_(accounts_query),
                        AmazonAccount.advertising_refresh_token_encrypted.isnot(None),
                    )
                )
            ).scalar()
        )
        ads_reason = "no_ads_data_in_period" if ads_connected else "ads_not_connected"

    currencies = sales_current["currencies"] | ads_current["currencies"]
    previous_currencies = sales_previous["currencies"] | ads_previous["currencies"]
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    mixed_currency = len(currencies) > 1
    comparable = bool(currency and previous_currencies == {currency})
    revenue_metric = _build_comparison_metric(
        "revenue", "Revenue", "currency", None if mixed_currency else sales_current["revenue"],
        sales_previous["revenue"] if comparable else None, unavailable_reason="mixed_currency" if mixed_currency else None,
    )
    units_metric = _build_comparison_metric(
        "units", "Units Sold", "number", sales_current["units"], sales_previous["units"]
    )
    orders_metric = _build_comparison_metric(
        "orders", "Orders", "number", sales_current["orders"], sales_previous["orders"]
    )
    aov_metric = _build_comparison_metric(
        "average_order_value",
        "Average Order Value",
        "currency",
        None if mixed_currency else sales_current["average_order_value"],
        sales_previous["average_order_value"] if comparable else None,
    )
    roas_metric = _build_comparison_metric(
        "roas", "ROAS", "ratio", None if mixed_currency else ads_current["roas"], ads_previous["roas"] if comparable else None,
        is_available=ads_available, unavailable_reason="mixed_currency" if mixed_currency else ads_reason,
    )
    acos_metric = _build_comparison_metric(
        "acos", "ACoS", "percent", None if mixed_currency else ads_current["acos"], ads_previous["acos"] if comparable else None,
        is_available=ads_available, unavailable_reason=ads_reason,
    )
    ctr_metric = _build_comparison_metric(
        "ctr", "CTR", "percent", ads_current["ctr"], ads_previous["ctr"],
        is_available=ads_available, unavailable_reason=ads_reason,
    )
    ad_spend_metric = _build_comparison_metric(
        "total_ad_spend",
        "Ad Spend",
        "currency",
        None if mixed_currency else ads_current["spend"],
        ads_previous["spend"] if comparable else None,
        is_available=ads_available,
        unavailable_reason=ads_reason,
    )
    conversion_available = sales_current.get("sessions", 0) > 0
    conversion_metric = _build_comparison_metric(
        "conversion_rate",
        "Conversion Rate",
        "percent",
        sales_current.get("conversion_rate", 0.0),
        sales_previous.get("conversion_rate", 0.0),
        is_available=conversion_available,
        unavailable_reason=None if conversion_available else "Traffic data not yet synced",
    )

    # Count active ASINs and synced accounts (exclude sentinel)
    asin_count_query = select(func.count(func.distinct(SalesData.asin))).where(
        SalesData.account_id.in_(accounts_query),
        SalesData.asin != DAILY_TOTAL_ASIN,
        SalesData.date.between(start_date, end_date),
    )
    if scoped:
        asin_count_query = asin_count_query.join(
            Product,
            and_(Product.account_id == SalesData.account_id, Product.asin == SalesData.asin),
        ).where(*product_scope_conditions(brand, category))
    asin_count = await db.execute(asin_count_query)
    active_asins = asin_count.scalar() or 0

    account_count = await db.execute(
        select(func.count(AmazonAccount.id))
        .where(
            AmazonAccount.organization_id == organization.id,
            AmazonAccount.is_active == True,
        )
    )
    accounts_synced = account_count.scalar() or 0

    missing_marketplaces = (await db.scalars(
        select(AmazonAccount.marketplace_country).distinct()
        .where(
            AmazonAccount.id.in_(accounts_query),
            AmazonAccount.sync_error_code == "VENDOR_MARKETPLACE_MISMATCH",
        )
    )).all()

    return DashboardKPIs(
        total_revenue=_metric_value_from_comparison(revenue_metric),
        total_units=_metric_value_from_comparison(units_metric),
        total_orders=_metric_value_from_comparison(orders_metric),
        average_order_value=_metric_value_from_comparison(aov_metric),
        return_rate=MetricValue(
            value=0,
            trend="stable",
            is_available=False,
            unavailable_reason=MISSING_DATA_SOURCE,
        ),
        total_ad_spend=_metric_value_from_comparison(ad_spend_metric),
        roas=_metric_value_from_comparison(roas_metric),
        acos=_metric_value_from_comparison(acos_metric),
        ctr=_metric_value_from_comparison(ctr_metric),
        conversion_rate=_metric_value_from_comparison(conversion_metric),
        active_asins=active_asins,
        accounts_synced=accounts_synced,
        period_start=start_date,
        period_end=end_date,
        currency=currency,
        missing_retail_marketplaces=sorted(missing_marketplaces),
        ads_data_from=ads_data_from,
        ads_data_until=ads_data_until,
    )


@router.get("/ads-vs-organic", response_model=AdsVsOrganicResponse)
async def get_ads_vs_organic(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    account_id: Optional[UUID] = Query(default=None),
    account_ids: Optional[List[UUID]] = Query(default=None),
    date_from: date = Query(default=date.today() - timedelta(days=30)),
    date_to: date = Query(default=date.today()),
    group_by: str = Query(default="day", pattern="^(day|week|month)$"),
    asin: Optional[str] = Query(default=None),
    language: str = Query(default="it", pattern="^(en|it)$"),
):
    """Get ad-attributed vs organic sales analytics."""
    _validate_period(date_from, date_to, "period")
    selected_account_ids = _merge_account_ids(account_id, account_ids)
    await _validate_account_ids(db, organization.id, selected_account_ids)
    accounts_stmt = _accounts_query(organization.id, selected_account_ids)
    resolved_account_ids = list((await db.execute(accounts_stmt)).scalars().all())
    asin = _normalize_optional_asin(asin)

    service = AnalyticsService(db)
    return await service.get_ads_vs_organic(
        account_ids=resolved_account_ids,
        date_from=date_from,
        date_to=date_to,
        group_by=group_by,
        asin=asin,
        language=language,
    )


@router.get("/trends", response_model=List[TrendData])
async def get_trends(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    metrics: List[str] = Query(default=["revenue", "units"]),
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
):
    """Get trend data for specified metrics, optionally for one brand/category."""
    await _validate_account_ids(db, organization.id, account_ids)
    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_ids:
        accounts_query = accounts_query.where(AmazonAccount.id.in_(account_ids))

    trends = []
    scoped = has_product_scope(brand, category)

    for metric in metrics:
        if metric == "revenue":
            value_expr = func.sum(display_revenue_expr()).label("value")
        elif metric == "units":
            value_expr = func.sum(display_units_expr()).label("value")
        else:
            continue

        if scoped:
            query = (
                select(SalesData.date, value_expr)
                .select_from(SalesData)
                .join(
                    Product,
                    and_(Product.account_id == SalesData.account_id, Product.asin == SalesData.asin),
                )
                .where(
                    SalesData.account_id.in_(accounts_query),
                    SalesData.asin != DAILY_TOTAL_ASIN,
                    SalesData.date >= start_date,
                    SalesData.date <= end_date,
                    *product_scope_conditions(brand, category),
                )
            )
        else:
            query = select(SalesData.date, value_expr).where(
                SalesData.account_id.in_(accounts_query),
                SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
        if metric == "revenue":
            scope_currencies = select(func.count(func.distinct(SalesData.currency))).where(
                SalesData.account_id.in_(accounts_query), SalesData.date.between(start_date, end_date),
            ).correlate(None).scalar_subquery()
            query = query.where(scope_currencies == 1)
        query = query.group_by(SalesData.date).order_by(SalesData.date)

        result = await db.execute(query)
        rows = result.all()

        data_points = [
            TrendDataPoint(date=row.date, value=float(row.value or 0))
            for row in rows
        ]

        values = [dp.value for dp in data_points]
        trends.append(TrendData(
            metric_name=metric,
            data_points=data_points,
            total=sum(values),
            average=sum(values) / len(values) if values else 0,
            min_value=min(values) if values else 0,
            max_value=max(values) if values else 0,
        ))

    return trends


@router.get("/returns", response_model=ReturnsAnalyticsResponse)
async def get_returns_analysis(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    account_id: Optional[UUID] = Query(default=None),
    account_ids: Optional[List[UUID]] = Query(default=None),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    asin: Optional[str] = Query(default=None, min_length=1, max_length=20),
    limit: int = Query(default=10, ge=1, le=50),
    language: str = Query(default="it", pattern="^(en|it)$"),
):
    """Get return trends, reasons, and ASIN-level return metrics."""
    date_from, date_to = _resolve_optional_date_range(date_from, date_to)
    asin = _normalize_optional_asin(asin)
    if date_from and date_to:
        _validate_period(date_from, date_to, "period")

    selected_account_ids = _merge_account_ids(account_id, account_ids)
    await _validate_account_ids(db, organization.id, selected_account_ids)
    accounts_query = _accounts_query(organization.id, selected_account_ids)

    returns_filters = [ReturnData.account_id.in_(accounts_query)]
    if date_from:
        returns_filters.append(ReturnData.return_date >= date_from)
    if date_to:
        returns_filters.append(ReturnData.return_date <= date_to)
    if asin:
        returns_filters.append(ReturnData.asin == asin)

    unknown_label = "Sconosciuto" if language == "it" else "Unknown"
    reason_expr = func.coalesce(func.nullif(ReturnData.reason, ""), unknown_label)
    disposition_expr = func.coalesce(func.nullif(ReturnData.disposition, ""), unknown_label)

    returns_trend_rows = (
        await db.execute(
            select(
                ReturnData.return_date.label("period_date"),
                func.sum(ReturnData.quantity).label("returned_units"),
            )
            .where(*returns_filters)
            .group_by(ReturnData.return_date)
            .order_by(ReturnData.return_date)
        )
    ).all()

    reason_rows = (
        await db.execute(
            select(
                reason_expr.label("reason"),
                func.sum(ReturnData.quantity).label("quantity"),
            )
            .where(*returns_filters)
            .group_by(reason_expr)
            .order_by(func.sum(ReturnData.quantity).desc(), reason_expr)
        )
    ).all()

    returns_asin_rows = (
        await db.execute(
            select(
                ReturnData.asin,
                func.max(func.nullif(ReturnData.sku, "")).label("sku"),
                func.sum(ReturnData.quantity).label("quantity_returned"),
            )
            .where(
                *returns_filters,
                ReturnData.asin.is_not(None),
                ReturnData.asin != "",
            )
            .group_by(ReturnData.asin)
            .order_by(func.sum(ReturnData.quantity).desc(), ReturnData.asin)
        )
    ).all()

    total_returns = sum(int(row.quantity or 0) for row in reason_rows)
    unique_asins = len(returns_asin_rows)

    order_filters = [Order.account_id.in_(accounts_query)]
    order_start, order_end = _order_datetime_bounds(date_from, date_to)
    if order_start:
        order_filters.append(Order.purchase_date >= order_start)
    if order_end:
        order_filters.append(Order.purchase_date < order_end)
    if asin:
        order_filters.append(OrderItem.asin == asin)

    ordered_units_total = int(
        (
            await db.execute(
                select(func.sum(OrderItem.quantity))
                .select_from(OrderItem)
                .join(Order, Order.id == OrderItem.order_id)
                .where(*order_filters)
            )
        ).scalar()
        or 0
    )

    sales_filters = [
        SalesData.account_id.in_(accounts_query),
        SalesData.asin != DAILY_TOTAL_ASIN,
    ]
    if date_from:
        sales_filters.append(SalesData.date >= date_from)
    if date_to:
        sales_filters.append(SalesData.date <= date_to)
    if asin:
        sales_filters.append(SalesData.asin == asin)

    # Vendor accounts have no Order/OrderItem rows; their sold units live in
    # sales_data. Fall back to that denominator whenever the order-based source
    # yields nothing for the scope, preferring shipped units (returns are
    # measured against what shipped).
    use_sales_denominator = ordered_units_total == 0
    if use_sales_denominator:
        ordered_units_total = int(
            (
                await db.execute(
                    select(func.sum(display_units_expr())).where(*sales_filters)
                )
            ).scalar()
            or 0
        )

    return_rate_available = ordered_units_total > 0

    if use_sales_denominator:
        ordered_trend_rows = (
            await db.execute(
                select(
                    SalesData.date.label("period_date"),
                    func.sum(display_units_expr()).label("ordered_units"),
                )
                .where(*sales_filters)
                .group_by(SalesData.date)
                .order_by(SalesData.date)
            )
        ).all()
    else:
        order_day_expr = cast(func.date_trunc("day", Order.purchase_date), Date)
        ordered_trend_rows = (
            await db.execute(
                select(
                    order_day_expr.label("period_date"),
                    func.sum(OrderItem.quantity).label("ordered_units"),
                )
                .select_from(OrderItem)
                .join(Order, Order.id == OrderItem.order_id)
                .where(*order_filters)
                .group_by(order_day_expr)
                .order_by(order_day_expr)
            )
        ).all()
    ordered_units_by_date = {
        row.period_date: int(row.ordered_units or 0)
        for row in ordered_trend_rows
    }

    return_rate_over_time = [
        ReturnsTrendPoint(
            date=row.period_date,
            returned_units=int(row.returned_units or 0),
            ordered_units=ordered_units_by_date.get(row.period_date),
            return_rate=_return_rate_percent(
                int(row.returned_units or 0),
                ordered_units_by_date.get(row.period_date),
            ),
        )
        for row in returns_trend_rows
    ]

    return_asins = [row.asin for row in returns_asin_rows if row.asin]
    ordered_units_by_asin: dict[str, int] = {}
    if return_asins:
        if use_sales_denominator:
            ordered_asin_rows = (
                await db.execute(
                    select(
                        SalesData.asin,
                        func.sum(display_units_expr()).label("ordered_units"),
                    )
                    .where(*sales_filters, SalesData.asin.in_(return_asins))
                    .group_by(SalesData.asin)
                )
            ).all()
        else:
            ordered_asin_rows = (
                await db.execute(
                    select(
                        OrderItem.asin,
                        func.sum(OrderItem.quantity).label("ordered_units"),
                    )
                    .select_from(OrderItem)
                    .join(Order, Order.id == OrderItem.order_id)
                    .where(
                        *order_filters,
                        OrderItem.asin.is_not(None),
                        OrderItem.asin != "",
                        OrderItem.asin.in_(return_asins),
                    )
                    .group_by(OrderItem.asin)
                )
            ).all()
        ordered_units_by_asin = {
            row.asin: int(row.ordered_units or 0)
            for row in ordered_asin_rows
            if row.asin
        }

    asin_metrics_by_asin: dict[str, ReturnAsinMetric] = {}
    for row in returns_asin_rows:
        quantity_returned = int(row.quantity_returned or 0)
        ordered_units = ordered_units_by_asin.get(row.asin)
        asin_metrics_by_asin[row.asin] = ReturnAsinMetric(
            asin=row.asin,
            sku=row.sku,
            quantity_returned=quantity_returned,
            ordered_units=ordered_units,
            return_rate=_return_rate_percent(quantity_returned, ordered_units),
        )

    top_asins_by_returns = sorted(
        asin_metrics_by_asin.values(),
        key=lambda item: (-item.quantity_returned, item.asin),
    )[:limit]
    top_asins_by_return_rate = sorted(
        [item for item in asin_metrics_by_asin.values() if item.return_rate is not None],
        key=lambda item: (-float(item.return_rate or 0), -item.quantity_returned, item.asin),
    )[:limit]

    response_asins = sorted(
        {
            item.asin
            for item in top_asins_by_returns + top_asins_by_return_rate
            if item.asin
        }
    )
    if response_asins:
        asin_detail_rows = (
            await db.execute(
                select(
                    ReturnData.asin,
                    reason_expr.label("reason"),
                    disposition_expr.label("disposition"),
                    func.sum(ReturnData.quantity).label("quantity"),
                )
                .where(*returns_filters, ReturnData.asin.in_(response_asins))
                .group_by(ReturnData.asin, reason_expr, disposition_expr)
                .order_by(ReturnData.asin, func.sum(ReturnData.quantity).desc())
            )
        ).all()

        detail_map: dict[str, tuple[str, str]] = {}
        for row in asin_detail_rows:
            if row.asin not in detail_map:
                detail_map[row.asin] = (row.reason, row.disposition)

        for asin_value, (primary_reason, disposition) in detail_map.items():
            metric = asin_metrics_by_asin.get(asin_value)
            if metric:
                metric.primary_reason = primary_reason
                metric.disposition = disposition

    summary = ReturnsSummary(
        total_returns=total_returns,
        total_ordered_units=ordered_units_total,
        return_rate=_return_rate_percent(total_returns, ordered_units_total),
        return_rate_available=return_rate_available,
        top_reason=reason_rows[0].reason if reason_rows else None,
        unique_asins=unique_asins,
    )
    reason_breakdown = [
        ReturnReasonBreakdown(
            reason=row.reason,
            quantity=int(row.quantity or 0),
            share_percent=(
                float(
                    _decimal_ratio(
                        Decimal(int(row.quantity or 0)),
                        Decimal(total_returns),
                        multiplier=Decimal("100"),
                    )
                )
                if total_returns > 0
                else 0
            ),
        )
        for row in reason_rows
    ]

    return ReturnsAnalyticsResponse(
        summary=summary,
        return_rate_over_time=return_rate_over_time,
        reason_breakdown=reason_breakdown,
        top_asins_by_returns=top_asins_by_returns,
        top_asins_by_return_rate=top_asins_by_return_rate,
    )


@router.get("/comparison", response_model=ComparisonResponse)
async def get_comparison(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    period1_start: date = Query(...),
    period1_end: date = Query(...),
    period2_start: date = Query(...),
    period2_end: date = Query(...),
    account_ids: Optional[List[UUID]] = Query(default=None),
    category: Optional[str] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    preset: Optional[str] = Query(default=None),
):
    """Compare metrics between two periods."""
    await _validate_account_ids(db, organization.id, account_ids)
    return await _build_period_comparison(
        db=db,
        organization_id=organization.id,
        period_1_start=period1_start,
        period_1_end=period1_end,
        period_2_start=period2_start,
        period_2_end=period2_end,
        account_ids=account_ids,
        category=category,
        brand=brand,
        preset=preset,
    )


@router.get("/top-performers", response_model=TopPerformers)
async def get_top_performers(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    limit: int = Query(default=10, le=50),
):
    """Rank the same published/provisional retail series as the per-product table."""
    units = await _product_performance_page(db, organization.id, start_date, end_date, account_ids,
                                            0, limit, "units", "desc", None, None)
    if not units.currency:
        return TopPerformers(currency=None, by_revenue=[], by_units=units.items, by_growth=[])
    if units.total <= limit:
        by_revenue = sorted(units.items, key=lambda row: (-(row.total_revenue or 0), row.asin))
    else:
        revenue = await _product_performance_page(db, organization.id, start_date, end_date, account_ids,
                                                  0, limit, "revenue", "desc", None, None)
        by_revenue = revenue.items
    return TopPerformers(currency=units.currency, by_revenue=by_revenue, by_units=units.items, by_growth=[])


_PER_PRODUCT_SORT_COLUMNS = {
    "revenue": "total_revenue",
    "units": "total_units",
    "orders": "total_orders",
    "acos": "acos",
    "roas": "roas",
    "ad_spend": "ad_spend",
}


@router.get("/per-product-performance", response_model=PaginatedProductPerformance)
async def get_per_product_performance(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    sort_by: str = Query(default="revenue"),
    sort_dir: str = Query(default="desc"),
    search: Optional[str] = Query(default=None),
    asin: Optional[str] = Query(default=None),
):
    """Paginated per-product performance for the Analytics ‘Per product’ tab.

    Returns a flat, sortable, searchable list of every ASIN with sales in the
    range, joined left with ad metrics so products without ads still appear.
    When ``asin`` is supplied the aggregate is scoped to that single product,
    which powers the per-product analytics page.
    """
    return await _product_performance_page(db, organization.id, start_date, end_date, account_ids,
                                           offset, limit, sort_by, sort_dir, search, asin)


async def _product_performance_page(db, organization_id, start_date, end_date, account_ids,
                                    offset, limit, sort_by, sort_dir, search, asin):
    from app.models.amazon_account import AccountType
    from app.models.sales_data import SellerAsinPeriod
    from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE

    await _validate_account_ids(db, organization_id, account_ids)
    asin = _normalize_optional_asin(asin)
    accounts_query = select(AmazonAccount.id).where(AmazonAccount.organization_id == organization_id)
    if account_ids:
        accounts_query = accounts_query.where(AmazonAccount.id.in_(account_ids))
    accounts = (await db.execute(select(AmazonAccount.account_type, AmazonAccount.marketplace_country,
                                        AmazonAccount.marketplace_id).where(AmazonAccount.id.in_(accounts_query)))).all()
    account_currencies = {_CURRENCY_BY_MARKETPLACE.get(a.marketplace_country) for a in accounts}
    single_market = len({a.marketplace_id for a in accounts}) == 1
    sort_col = _PER_PRODUCT_SORT_COLUMNS.get(sort_by, "total_revenue")
    sort_desc = sort_dir.lower() != "asc"

    # Orders provide provisional seller figures before Amazon publishes the child-ASIN report.
    seller_ids = accounts_query.where(AmazonAccount.account_type == AccountType.SELLER)
    seller_count = sum(a.account_type == AccountType.SELLER for a in accounts)
    requested_days = max(0, (end_date - start_date).days + 1)
    daily_coverage = select(SalesData.account_id, func.count().label("days"),
                            func.min(SalesData.asin_report_at).label("oldest")).where(
        SalesData.account_id.in_(seller_ids), SalesData.date.between(start_date, end_date),
        SalesData.asin == DAILY_TOTAL_ASIN, SalesData.asin_report_at.is_not(None),
    ).group_by(SalesData.account_id).subquery()
    exact_periods = select(SellerAsinPeriod).outerjoin(
        daily_coverage, daily_coverage.c.account_id == SellerAsinPeriod.account_id,
    ).where(
        SellerAsinPeriod.account_id.in_(seller_ids),
        SellerAsinPeriod.start_date == start_date, SellerAsinPeriod.end_date == end_date,
        (func.coalesce(daily_coverage.c.days, 0) < requested_days)
        | (daily_coverage.c.oldest <= SellerAsinPeriod.captured_at),
    ).cte("exact_seller_periods")
    exact_count, snapshot_time = (await db.execute(select(
        func.count(), func.min(exact_periods.c.captured_at),
    ).select_from(exact_periods))).one()
    exact_accounts = select(exact_periods.c.account_id)
    published_days = select(SalesData.account_id, SalesData.date).where(
        SalesData.account_id.in_(seller_ids), SalesData.date.between(start_date, end_date),
        SalesData.account_id.not_in(exact_accounts),
        SalesData.asin == DAILY_TOTAL_ASIN, SalesData.asin_report_at.is_not(None),
    ).subquery()
    reported_days, last_report_date = (await db.execute(
        select(func.count(), func.max(published_days.c.date)).select_from(published_days)
    )).one()
    reported = (AmazonAccount.account_type == AccountType.VENDOR) | published_days.c.date.is_not(None)

    daily = (
        select(SalesData.asin, display_units_expr().label("units"), display_revenue_expr().label("revenue"),
               SalesData.total_order_items.label("orders"), reported.label("reported"),
               (AmazonAccount.account_type == AccountType.SELLER).label("seller"), SalesData.currency)
        .join(AmazonAccount, AmazonAccount.id == SalesData.account_id)
        .outerjoin(published_days, and_(published_days.c.account_id == SalesData.account_id,
                                       published_days.c.date == SalesData.date))
        .where(
            SalesData.account_id.in_(accounts_query),
            SalesData.account_id.not_in(exact_accounts),
            SalesData.asin != DAILY_TOTAL_ASIN,
            SalesData.date >= start_date,
            SalesData.date <= end_date,
            *([SalesData.asin == asin] if asin else []),
        )
    )
    products = func.jsonb_each(exact_periods.c.metrics).table_valued(
        column("key", String), column("value", JSONB)
    ).alias("report_products")
    period = select(
        products.c.key, products.c.value["units"].astext.cast(Integer),
        products.c.value["revenue"].astext.cast(Numeric), products.c.value["orders"].astext.cast(Integer),
        literal(True), literal(True), products.c.value["currency"].astext,
    ).select_from(exact_periods.join(products, true()))
    if asin:
        period = period.where(products.c.key == asin)
    retail = daily.union_all(period).subquery()

    currencies = set((await db.scalars(select(retail.c.currency).distinct())).all())
    # Earlier exact-range snapshots omitted the currency field. All sellers in
    # a single-currency scope use that marketplace currency for legacy receipts.
    if not currencies or None in currencies:
        currencies.discard(None)
        currencies.update(account_currencies)
    currency = next(iter(currencies)) if len(currencies) == 1 and len(account_currencies) == 1 else None
    ads_comparable = currency is not None and account_currencies == {currency}
    if not currency and sort_col not in {"total_units", "total_orders"}:
        sort_col = "total_units"

    def primary_sum(metric):
        return func.sum(metric).filter(retail.c.reported) if reported_days or exact_count else func.sum(metric)

    sales_subq = select(
        retail.c.asin, primary_sum(retail.c.units).label("total_units"),
        primary_sum(retail.c.revenue).label("total_revenue"),
        func.sum(retail.c.units).filter(~retail.c.reported).label("estimated_units"),
        func.sum(retail.c.revenue).filter(~retail.c.reported).label("estimated_revenue"),
        case((func.bool_and(retail.c.seller), primary_sum(retail.c.orders)), else_=None).label("total_orders"),
    ).group_by(retail.c.asin).subquery()

    ad_subq = (
        select(
            AdvertisingMetricsByAsin.asin.label("asin"),
            func.sum(AdvertisingMetricsByAsin.cost).label("ad_spend"),
            complete_sum(console_sales(AdvertisingMetricsByAsin)).label("ad_sales"),
        )
        .where(
            AdvertisingMetricsByAsin.account_id.in_(accounts_query),
            AdvertisingMetricsByAsin.date >= start_date,
            AdvertisingMetricsByAsin.date <= end_date,
        )
        .group_by(AdvertisingMetricsByAsin.asin)
        .subquery()
    )

    product_subq = (
        select(
            Product.asin.label("asin"),
            func.max(Product.title).label("title"),
            func.max(Product.sku).label("sku"),
            case((func.count(func.distinct(Product.current_bsr)) == 1, func.min(Product.current_bsr))).label("current_bsr"),
            func.max(Product.rating).label("rating"),
            func.max(Product.review_count).label("review_count"),
        )
        .where(Product.account_id.in_(accounts_query))
        .group_by(Product.asin)
        .subquery()
    )

    # Latest price/Buy Box snapshot per ASIN (sellers only; vendors have none).
    price_ranked = (
        select(
            PriceSnapshot.asin.label("asin"),
            PriceSnapshot.is_buy_box_ours.label("is_buy_box_ours"),
            PriceSnapshot.buy_box_price.label("buy_box_price"),
            func.row_number()
            .over(
                partition_by=PriceSnapshot.asin,
                order_by=PriceSnapshot.snapshot_date.desc(),
            )
            .label("rn"),
        )
        .where(PriceSnapshot.account_id.in_(accounts_query), PriceSnapshot.currency == currency)
        .subquery()
    )
    price_subq = (
        select(price_ranked.c.asin, price_ranked.c.is_buy_box_ours, price_ranked.c.buy_box_price)
        .where(price_ranked.c.rn == 1)
        .subquery()
    )

    # Latest fee estimate per ASIN (fallback when economics actuals are absent).
    fee_ranked = (
        select(
            FeeEstimate.asin.label("asin"),
            FeeEstimate.estimated_fees.label("estimated_fees"),
            func.row_number()
            .over(
                partition_by=FeeEstimate.asin,
                order_by=FeeEstimate.snapshot_date.desc(),
            )
            .label("rn"),
        )
        .where(FeeEstimate.account_id.in_(accounts_query), FeeEstimate.currency == currency)
        .subquery()
    )
    fee_subq = (
        select(fee_ranked.c.asin, fee_ranked.c.estimated_fees)
        .where(fee_ranked.c.rn == 1)
        .subquery()
    )

    # Amazon-computed economics aggregated over the requested period.
    econ_subq = (
        select(
            AsinEconomics.asin.label("asin"),
            func.sum(AsinEconomics.ordered_product_sales).label("econ_sales"),
            func.sum(AsinEconomics.total_fees).label("econ_fees"),
            func.sum(AsinEconomics.net_proceeds_total).label("econ_proceeds"),
        )
        .where(
            AsinEconomics.account_id.in_(accounts_query),
            AsinEconomics.currency == currency,
            AsinEconomics.date >= start_date,
            AsinEconomics.date <= end_date,
        )
        .group_by(AsinEconomics.asin)
        .subquery()
    )

    ad_spend_col = func.coalesce(ad_subq.c.ad_spend, 0).label("ad_spend")
    ad_sales_col = case((ad_subq.c.asin.is_(None), 0), else_=ad_subq.c.ad_sales).label("ad_sales")
    acos_col = case(
        (ad_sales_col > 0, ad_spend_col / ad_sales_col * 100.0),
        else_=None,
    ).label("acos")
    roas_col = case(
        (ad_spend_col > 0, ad_sales_col / ad_spend_col),
        else_=None,
    ).label("roas")

    base = (
        select(
            sales_subq.c.asin,
            sales_subq.c.total_units,
            sales_subq.c.total_revenue,
            sales_subq.c.total_orders,
            sales_subq.c.estimated_units,
            sales_subq.c.estimated_revenue,
            product_subq.c.title,
            product_subq.c.sku,
            product_subq.c.current_bsr,
            product_subq.c.rating,
            product_subq.c.review_count,
            price_subq.c.is_buy_box_ours,
            price_subq.c.buy_box_price,
            fee_subq.c.estimated_fees,
            econ_subq.c.econ_sales,
            econ_subq.c.econ_fees,
            econ_subq.c.econ_proceeds,
            ad_spend_col,
            ad_sales_col,
            acos_col,
            roas_col,
        )
        .select_from(sales_subq)
        .join(product_subq, product_subq.c.asin == sales_subq.c.asin, isouter=True)
        .join(ad_subq, ad_subq.c.asin == sales_subq.c.asin, isouter=True)
        .join(price_subq, price_subq.c.asin == sales_subq.c.asin, isouter=True)
        .join(fee_subq, fee_subq.c.asin == sales_subq.c.asin, isouter=True)
        .join(econ_subq, econ_subq.c.asin == sales_subq.c.asin, isouter=True)
    )

    if search:
        like = f"%{search}%"
        base = base.where(
            (sales_subq.c.asin.ilike(like)) | (product_subq.c.title.ilike(like))
        )

    total_revenue_row = await db.execute(
        select(func.coalesce(func.sum(sales_subq.c.total_revenue), 0))
    )
    total_revenue = float(total_revenue_row.scalar() or 0)

    count_query = select(func.count()).select_from(base.subquery())
    total = int((await db.execute(count_query)).scalar() or 0)

    # Full catalog size for the scoped accounts, so the UI can clarify that the
    # period-scoped list ("products with sales in the period") is a subset.
    catalog_total = int(
        (
            await db.execute(
                select(func.count(func.distinct(Product.asin))).where(
                    Product.account_id.in_(accounts_query)
                )
            )
        ).scalar()
        or 0
    )

    sort_expr = {
        "total_revenue": sales_subq.c.total_revenue,
        "total_units": sales_subq.c.total_units,
        "total_orders": sales_subq.c.total_orders,
        "acos": acos_col,
        "roas": roas_col,
        "ad_spend": ad_spend_col,
    }[sort_col]
    base = base.order_by((sort_expr.desc() if sort_desc else sort_expr.asc()).nulls_last(), sales_subq.c.asin)
    base = base.limit(limit).offset(offset)

    rows = (await db.execute(base)).all()

    def _margin_fields(row) -> dict:
        """Prefer Amazon-computed economics actuals; fall back to fee estimates."""
        econ_sales = float(row.econ_sales) if row.econ_sales is not None else 0.0
        if row.econ_proceeds is not None and econ_sales > 0:
            proceeds = float(row.econ_proceeds)
            return {
                "amazon_fees": round(float(row.econ_fees or 0), 2),
                "net_proceeds": round(proceeds, 2),
                "net_margin_pct": round(proceeds / econ_sales * 100, 1),
                "margin_source": "amazon_economics",
            }
        if row.estimated_fees is not None:
            return {
                "estimated_fees": round(float(row.estimated_fees), 2),
                "margin_source": "fee_estimate",
            }
        return {}

    items = [
        ProductPerformance(
            asin=row.asin,
            title=row.title,
            sku=row.sku,
            total_units=int(row.total_units or 0),
            total_revenue=Decimal(row.total_revenue or 0) if currency else None,
            total_orders=int(row.total_orders) if row.total_orders is not None else None,
            estimated_units=int(row.estimated_units or 0),
            estimated_revenue=Decimal(row.estimated_revenue or 0) if currency else None,
            avg_price=(
                (Decimal(row.total_revenue) / row.total_units).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if currency and row.total_units and row.total_units > 0 and row.total_revenue is not None else None
            ),
            current_bsr=row.current_bsr if single_market else None,
            bsr_change=None,
            revenue_share=(
                float(row.total_revenue or 0) / total_revenue * 100
                if total_revenue > 0
                else 0
            ) if currency else None,
            ad_spend=round(float(row.ad_spend or 0), 2) if ads_comparable else None,
            ad_sales=round(float(row.ad_sales), 2) if ads_comparable and row.ad_sales is not None else None,
            acos=round(float(row.acos), 1) if ads_comparable and row.acos is not None else None,
            roas=round(float(row.roas), 2) if ads_comparable and row.roas is not None else None,
            rating=float(row.rating) if row.rating is not None else None,
            review_count=row.review_count,
            buy_box_owned=row.is_buy_box_ours if len(accounts) == 1 else None,
            buy_box_price=float(row.buy_box_price) if currency and single_market and row.buy_box_price is not None else None,
            **(_margin_fields(row) if currency else {}),
        )
        for row in rows
    ]
    return PaginatedProductPerformance(
        currency=currency, items=items, total=total, offset=offset, limit=limit, catalog_total=catalog_total,
        reported_seller_days=reported_days, last_seller_report_date=last_report_date,
        expected_seller_days=(seller_count - exact_count) * requested_days,
        exact_seller_accounts=exact_count, seller_snapshot_at=snapshot_time,
    )


@router.get("/product-trends", response_model=ProductTrendsResponse)
async def get_product_trends(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_id: Optional[UUID] = Query(default=None),
    account_ids: Optional[List[UUID]] = Query(default=None),
    asin: Optional[str] = Query(default=None),
    trend_class: Optional[str] = Query(
        default=None,
        pattern="^(rising_fast|rising|stable|declining|declining_fast)$",
    ),
    language: str = Query(default="it", pattern="^(en|it)$"),
    limit: int = Query(default=50, ge=1, le=100),
    brand: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
):
    """Get ranked product trends and structured insights."""
    _validate_period(start_date, end_date, "trend period")
    asin = _normalize_optional_asin(asin)

    scoped_account_ids = list(account_ids or [])
    if account_id and account_id not in scoped_account_ids:
        scoped_account_ids.append(account_id)

    await _validate_account_ids(db, organization.id, scoped_account_ids)

    accounts_stmt = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if scoped_account_ids:
        accounts_stmt = accounts_stmt.where(AmazonAccount.id.in_(scoped_account_ids))

    resolved_account_ids = list((await db.execute(accounts_stmt)).scalars().all())
    trends_service = ProductTrendsService(db)
    trend_data = await trends_service.get_product_trends(
        account_ids=resolved_account_ids,
        start_date=start_date,
        end_date=end_date,
        language=language,
        organization_id=organization.id,
        asin=asin,
        trend_class=trend_class,
        limit=limit,
        brand=brand,
        category=category,
    )

    insights = build_rule_based_insights(
        trend_data["summary"],
        trend_data["rising_products"],
        trend_data["declining_products"],
        language=language,
    )

    return ProductTrendsResponse(
        summary=trend_data["summary"],
        comparison_window_days=trend_data["comparison_window_days"],
        rising_products=trend_data["rising_products"],
        declining_products=trend_data["declining_products"],
        products=trend_data["products"],
        insights=insights,
        generated_with_ai=False,
        ai_available=bool(settings.ANTHROPIC_API_KEY),
    )


@router.get("/product-trends/insights", response_model=ProductTrendInsightsResponse)
async def get_product_trend_insights(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_id: Optional[UUID] = Query(default=None),
    account_ids: Optional[List[UUID]] = Query(default=None),
    asin: Optional[str] = Query(default=None),
    trend_class: Optional[str] = Query(
        default=None,
        pattern="^(rising_fast|rising|stable|declining|declining_fast)$",
    ),
    language: str = Query(default="it", pattern="^(en|it)$"),
    limit: int = Query(default=50, ge=1, le=100),
):
    """Generate AI-backed trend insights, loaded separately from the trend data.

    The model call is slow (tens of seconds), so it lives behind its own
    endpoint to keep the trends table responsive. Falls back to deterministic
    insights when AI is unavailable or fails.
    """
    _validate_period(start_date, end_date, "trend period")
    asin = _normalize_optional_asin(asin)

    scoped_account_ids = list(account_ids or [])
    if account_id and account_id not in scoped_account_ids:
        scoped_account_ids.append(account_id)

    await _validate_account_ids(db, organization.id, scoped_account_ids)

    accounts_stmt = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if scoped_account_ids:
        accounts_stmt = accounts_stmt.where(AmazonAccount.id.in_(scoped_account_ids))

    resolved_account_ids = list((await db.execute(accounts_stmt)).scalars().all())
    trends_service = ProductTrendsService(db)
    trend_data = await trends_service.get_product_trends(
        account_ids=resolved_account_ids,
        start_date=start_date,
        end_date=end_date,
        language=language,
        organization_id=organization.id,
        asin=asin,
        trend_class=trend_class,
        limit=limit,
    )

    insights = build_rule_based_insights(
        trend_data["summary"],
        trend_data["rising_products"],
        trend_data["declining_products"],
        language=language,
    )
    generated_with_ai = False
    ai_available = bool(settings.ANTHROPIC_API_KEY)

    if ai_available and trend_data["summary"]["eligible_products"] > 0:
        try:
            ai_service = ProductTrendInsightsAnalysisService(settings.ANTHROPIC_API_KEY)
            insights = await run_in_threadpool(
                ai_service.analyze,
                trend_data=trend_data["insights_context"],
                language=language,
            )
            generated_with_ai = True
        except Exception:
            logger.exception("Falling back to deterministic product trend insights")
            # The key is configured but the provider rejected the call (billing,
            # auth, quota). Reporting it as available would promise AI output
            # that never arrives.
            ai_available = False

    return ProductTrendInsightsResponse(
        insights=insights,
        generated_with_ai=generated_with_ai,
        ai_available=ai_available,
    )


@router.get("/orders-by-hour", response_model=List[HourlyOrdersData])
async def get_orders_by_hour(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    max_pages_per_account: int = Query(default=10, ge=1, le=50),
):
    """Get order counts by hour (UTC) from SP-API Orders endpoint."""
    await _validate_account_ids(db, organization.id, account_ids)
    accounts_stmt = select(AmazonAccount).where(
        AmazonAccount.organization_id == organization.id,
        AmazonAccount.is_active == True,
    )
    if account_ids:
        accounts_stmt = accounts_stmt.where(AmazonAccount.id.in_(account_ids))

    accounts = (await db.execute(accounts_stmt)).scalars().all()
    hourly_counts = {h: 0 for h in range(24)}

    if not accounts:
        return [HourlyOrdersData(hour=h, orders=0) for h in range(24)]

    # Include the full end day by default, but keep the upper bound at least
    # 2 minutes behind current UTC time to satisfy Orders API constraints.
    lower_bound = datetime.combine(start_date, dt_time.min)
    upper_bound = datetime.combine(end_date + timedelta(days=1), dt_time.min)
    safe_now = datetime.utcnow() - timedelta(minutes=2)
    if upper_bound > safe_now:
        upper_bound = safe_now
    if upper_bound <= lower_bound:
        upper_bound = lower_bound + timedelta(minutes=1)

    created_after = lower_bound.isoformat()
    created_before = upper_bound.isoformat()

    from app.core.amazon.credentials import resolve_credentials
    from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace

    from app.models.amazon_account import AccountType

    for account in accounts:
        try:
            credentials = resolve_credentials(account, organization)
            marketplace = resolve_marketplace(account.marketplace_country)
            client = SPAPIClient(credentials, marketplace, account_type=account.account_type.value)

            if account.account_type == AccountType.VENDOR:
                # Vendor accounts use VendorOrders (purchase orders) API
                api = client._vendor_orders_api()
                page_count = 0
                next_token = None

                while True:
                    kwargs = {
                        "createdAfter": created_after,
                        "createdBefore": created_before,
                    }
                    if next_token:
                        kwargs["nextToken"] = next_token

                    response = api.get_purchase_orders(**kwargs)
                    payload = response.payload or {}
                    orders = payload.get("orders", [])

                    for order in orders:
                        po_date = (
                            order.get("orderDetails", {}).get("purchaseOrderDate")
                            or order.get("purchaseOrderDate")
                        )
                        if not po_date:
                            continue
                        try:
                            ts = str(po_date).replace("Z", "+00:00")
                            hour = datetime.fromisoformat(ts).hour
                            hourly_counts[hour] = hourly_counts.get(hour, 0) + 1
                        except Exception:
                            continue

                    page_count += 1
                    pagination = payload.get("pagination", {})
                    next_token = pagination.get("nextToken")
                    if not next_token or page_count >= max_pages_per_account:
                        break
            else:
                # Seller accounts use the Orders API
                api = client._orders_api()

                page_count = 0
                response = api.get_orders(
                    CreatedAfter=created_after,
                    CreatedBefore=created_before,
                )

                while True:
                    payload = response.payload or {}
                    orders = payload.get("Orders") or payload.get("orders") or []

                    for order in orders:
                        purchase_date = (
                            order.get("PurchaseDate")
                            or order.get("purchaseDate")
                            or order.get("LastUpdateDate")
                            or order.get("lastUpdateDate")
                        )
                        if not purchase_date:
                            continue

                        try:
                            ts = str(purchase_date).replace("Z", "+00:00")
                            hour = datetime.fromisoformat(ts).hour
                            hourly_counts[hour] = hourly_counts.get(hour, 0) + 1
                        except Exception:
                            continue

                    page_count += 1
                    next_token = payload.get("NextToken") or payload.get("nextToken")
                    if not next_token or page_count >= max_pages_per_account:
                        break
                    response = api.get_orders(NextToken=next_token)
        except Exception as exc:
            logger.warning(
                "Failed hourly orders extraction for account %s (%s): %s",
                account.account_name,
                account.id,
                exc,
            )

    return [HourlyOrdersData(hour=h, orders=hourly_counts[h]) for h in range(24)]


@router.get("/advertising", response_model=AdvertisingInsights)
async def get_advertising_insights(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default=date.today() - timedelta(days=30)),
    end_date: date = Query(default=date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
):
    """Get advertising performance insights."""
    from app.services.catalog_service import _marketplace_currency

    _validate_period(start_date, end_date, "campaign period")
    await _validate_account_ids(db, organization.id, account_ids)
    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_ids:
        accounts_query = accounts_query.where(AmazonAccount.id.in_(account_ids))
    scoped_accounts = (await db.execute(select(AmazonAccount.id, AmazonAccount.marketplace_country)
                                        .where(AmazonAccount.id.in_(accounts_query)))).all()
    scoped_ids = [a.id for a in scoped_accounts]
    coverage, _ = await AnalyticsService(db)._ads_period_coverage(
        scoped_ids, start_date, end_date, start_date, by_asin=False)
    overall_query = (
        select(
            func.sum(AdvertisingMetrics.cost).label("spend"),
            func.sum(console_sales(AdvertisingMetrics)).label("sales"),
            func.sum(AdvertisingMetrics.impressions).label("impressions"),
            func.sum(AdvertisingMetrics.clicks).label("clicks"),
        )
        .select_from(AdvertisingMetrics)
        .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
        .where(
            AdvertisingCampaign.account_id.in_(accounts_query),
            AdvertisingMetrics.date >= start_date,
            AdvertisingMetrics.date <= end_date,
        )
    )
    overall = (await db.execute(overall_query)).one()
    ads_data_from, ads_data_until = await _get_ads_coverage(db, accounts_query)

    total_spend = Decimal(str(overall.spend or 0))
    total_sales = Decimal(str(overall.sales or 0))
    total_impressions = int(overall.impressions or 0)
    total_clicks = int(overall.clicks or 0)
    overall_roas = _decimal_ratio(total_sales, total_spend)
    overall_acos = _decimal_ratio(total_spend, total_sales, Decimal("100"))
    overall_ctr = (_decimal_ratio(Decimal(total_clicks), Decimal(total_impressions), Decimal("100"))
                   if total_impressions else None)

    campaign_query = (
        select(
            AmazonAccount.marketplace_country,
            AdvertisingCampaign.account_id,
            AdvertisingCampaign.campaign_id.label("campaign_id"),
            AdvertisingCampaign.campaign_name.label("campaign_name"),
            AdvertisingCampaign.campaign_type.label("campaign_type"),
            AdvertisingCampaign.state.label("state"),
            func.sum(AdvertisingMetrics.cost).label("spend"),
            func.sum(console_sales(AdvertisingMetrics)).label("sales"),
            func.sum(AdvertisingMetrics.impressions).label("impressions"),
            func.sum(AdvertisingMetrics.clicks).label("clicks"),
        )
        .select_from(AdvertisingMetrics)
        .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
        .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
        .where(
            AdvertisingCampaign.account_id.in_(accounts_query),
            AdvertisingMetrics.date >= start_date,
            AdvertisingMetrics.date <= end_date,
        )
        .group_by(
            AmazonAccount.marketplace_country,
            AdvertisingCampaign.account_id,
            AdvertisingCampaign.campaign_id,
            AdvertisingCampaign.campaign_name,
            AdvertisingCampaign.campaign_type,
            AdvertisingCampaign.state,
        )
    )
    campaign_rows = (await db.execute(campaign_query)).all()

    campaign_metrics: list[dict[str, object]] = []
    for row in campaign_rows:
        spend = Decimal(str(row.spend or 0))
        sales = Decimal(str(row.sales or 0))
        impressions = int(row.impressions or 0)
        clicks = int(row.clicks or 0)

        campaign_metrics.append(
            {
                "account_id": row.account_id,
                "currency": _marketplace_currency(row.marketplace_country),
                "campaign_id": row.campaign_id,
                "campaign_name": row.campaign_name,
                "campaign_type": row.campaign_type,
                "state": row.state,
                "spend": spend,
                "sales": sales,
                "impressions": impressions,
                "clicks": clicks,
                "roas": _decimal_ratio(sales, spend) if spend else None,
                "acos": _decimal_ratio(spend, sales, Decimal("100")) if sales else None,
                "ctr": _decimal_ratio(Decimal(clicks), Decimal(impressions), Decimal("100")) if impressions else None,
            }
        )

    currencies = sorted({_marketplace_currency(a.marketplace_country) for a in scoped_accounts})
    mixed_currency = len(currencies) > 1
    top_campaigns = [] if mixed_currency else sorted(
        campaign_metrics,
        key=lambda item: (item["sales"], item["roas"] or 0, item["clicks"]),
        reverse=True,
    )[:5]
    underperforming_campaigns = [
        item for item in campaign_metrics
        if item["spend"] > 0 and (
            item["sales"] == 0
            or item["roas"] < Decimal("1")
            or item["acos"] > Decimal("100")
        )
    ][:5]

    recommendations: list[AdvertisingRecommendation] = []
    if mixed_currency:
        recommendations.append(AdvertisingRecommendation(
            code="mixed_currency",
            message="Select accounts using the same currency to compare advertising amounts and returns.",
        ))
    elif coverage != "full":
        recommendations.append(AdvertisingRecommendation(
            code="incomplete_reports",
            message="Campaign recommendations require complete reports for the selected period.",
        ))
    elif total_spend <= 0:
        recommendations.append(AdvertisingRecommendation(
            code="no_spend",
            message="No advertising spend recorded for the selected period.",
        ))
    else:
        if overall_roas >= Decimal("3"):
            recommendations.append(AdvertisingRecommendation(
                code="high_roas",
                message="High overall ROAS suggests room to scale budgets on winning campaigns.",
            ))
        if overall_acos > Decimal("30"):
            recommendations.append(AdvertisingRecommendation(
                code="high_acos",
                message="Overall ACoS is elevated; review bids and search terms on the highest-spend campaigns.",
            ))
        if overall_ctr is not None and overall_ctr < Decimal("0.35"):
            recommendations.append(AdvertisingRecommendation(
                code="low_ctr",
                message="CTR is low; refresh targeting or creative on campaigns with high impressions and weak click-through.",
            ))
        if total_clicks > 0 and total_sales <= 0:
            recommendations.append(AdvertisingRecommendation(
                code="no_conversion",
                message="Clicks are not converting into attributed sales; inspect landing products and keyword relevance.",
            ))

    if not recommendations:
        recommendations.append(AdvertisingRecommendation(
            code="stable",
            message="Advertising performance is stable in the selected period.",
        ))

    return AdvertisingInsights(
        coverage=coverage,
        currency=currencies[0] if len(currencies) == 1 else None,
        currencies=currencies,
        total_spend=None if mixed_currency or coverage == "none" else total_spend,
        total_sales=None if mixed_currency or coverage == "none" else total_sales,
        total_impressions=total_impressions,
        total_clicks=total_clicks,
        overall_roas=None if mixed_currency or not total_spend else overall_roas,
        overall_acos=None if mixed_currency or not total_sales else overall_acos,
        overall_ctr=overall_ctr,
        campaigns=sorted(
            campaign_metrics,
            key=lambda item: (item["currency"], -item["spend"], str(item["account_id"]), item["campaign_id"]),
        ),
        top_campaigns=top_campaigns,
        underperforming_campaigns=underperforming_campaigns,
        recommendations=recommendations,
        ads_data_from=ads_data_from,
        ads_data_until=ads_data_until,
    )


@router.get("/advertising/campaigns/{campaign_id}", response_model=CampaignDetail)
async def get_campaign_detail(
    campaign_id: str,
    organization: CurrentOrganization,
    db: DbSession,
    account_id: UUID,
    start_date: date,
    end_date: date,
) -> CampaignDetail:
    """Read one selected account's campaign and its reported performance in the period."""
    from app.services.campaign_detail import load_campaign_detail

    _validate_period(start_date, end_date, "campaign period")
    detail = await load_campaign_detail(db, organization.id, account_id, campaign_id, start_date, end_date)
    if detail is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return detail


@router.get("/admin/data-health")
async def get_data_health(
    _current_user: CurrentSuperuser,
    db: DbSession,
):
    """Return global retention-managed table health metrics."""
    table_stats: list[dict[str, object]] = []

    for table_name, date_column in DATA_HEALTH_TABLES:
        safe_table_name = _quoted_identifier(table_name)
        safe_date_column = _quoted_identifier(date_column)
        result = await db.execute(
            text(
                f"""
                SELECT
                    COUNT(*) AS record_count,
                    MIN({safe_date_column}) AS min_date,
                    MAX({safe_date_column}) AS max_date
                FROM {safe_table_name}
                """
            )
        )
        row = result.mappings().one()
        table_stats.append(
            {
                "table": table_name,
                "min_date": row["min_date"].isoformat() if row["min_date"] else None,
                "max_date": row["max_date"].isoformat() if row["max_date"] else None,
                "record_count": int(row["record_count"] or 0),
            }
        )

    return {
        "retention_months": settings.DATA_RETENTION_MONTHS,
        "archive_enabled": settings.DATA_ARCHIVE_ENABLED,
        "tables": table_stats,
    }


def _seller_account_ids_subquery(organization_id: UUID, account_ids: Optional[List[UUID]]):
    """Active seller accounts of the org, optionally narrowed to a selection."""
    from app.models.amazon_account import AccountType

    stmt = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization_id,
        AmazonAccount.is_active == True,  # noqa: E712
        AmazonAccount.account_type != AccountType.VENDOR,
    )
    if account_ids:
        stmt = stmt.where(AmazonAccount.id.in_(account_ids))
    return stmt


@router.get("/today", response_model=TodayMetricsResponse)
async def get_today_metrics(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    account_ids: Optional[List[UUID]] = Query(default=None),
):
    """Near-real-time "today so far" sales from the orders warehouse.

    Orders land here via the hourly incremental refresh (plus the daily sync),
    so figures lag minutes-to-an-hour — unlike the Sales & Traffic report's
    ~24h. Yesterday covers the same time-of-day window for comparison."""
    await _validate_account_ids(db, organization.id, account_ids)
    accounts_subq = _seller_account_ids_subquery(organization.id, account_ids)

    now = datetime.utcnow()
    today_start = datetime.combine(date.today(), dt_time.min)
    yesterday_start = today_start - timedelta(days=1)
    yesterday_same_time = now - timedelta(days=1)

    async def _window(start: datetime, end: Optional[datetime]) -> dict:
        conditions = [
            Order.account_id.in_(accounts_subq),
            Order.purchase_date >= start,
            Order.order_status != "Canceled",
        ]
        if end is not None:
            conditions.append(Order.purchase_date < end)
        row = (
            await db.execute(
                select(
                    func.coalesce(func.sum(Order.order_total), 0),
                    func.coalesce(func.sum(Order.number_of_items), 0),
                    func.count(Order.id),
                    func.max(Order.purchase_date),
                    func.array_agg(func.distinct(Order.currency)),
                ).where(and_(*conditions))
            )
        ).one()
        return {
            "revenue": float(row[0] or 0),
            "units": int(row[1] or 0),
            "orders": int(row[2] or 0),
            "last_order_at": row[3],
            "currencies": set(row[4] or []),
        }

    today = await _window(today_start, None)
    yesterday = await _window(yesterday_start, yesterday_same_time)
    currencies = today["currencies"] | yesterday["currencies"]
    currency = next(iter(currencies)) if len(currencies) == 1 else None

    return TodayMetricsResponse(
        as_of=now.isoformat() + "Z",
        revenue=today["revenue"] if currency else None,
        units=today["units"],
        orders=today["orders"],
        currency=currency,
        last_order_at=today["last_order_at"].isoformat() if today["last_order_at"] else None,
        yesterday_revenue=yesterday["revenue"] if currency else None,
        yesterday_units=yesterday["units"],
        yesterday_orders=yesterday["orders"],
    )


@router.get("/profitability", response_model=ProfitabilityResponse)
async def get_profitability(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    account_ids: Optional[List[UUID]] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    """Per-ASIN profitability from the Data Kiosk economics dataset.

    Fees, ad spend and net proceeds are Amazon-computed. Empty until the daily
    asin-economics sync has run for the selected accounts."""
    await _validate_account_ids(db, organization.id, account_ids)
    accounts_subq = _seller_account_ids_subquery(organization.id, account_ids)

    # Economics data lags ~2 days; default to the last 30 published days.
    if end_date is None:
        end_date = date.today() - timedelta(days=2)
    if start_date is None:
        start_date = end_date - timedelta(days=29)

    base_conditions = and_(
        AsinEconomics.account_id.in_(accounts_subq),
        AsinEconomics.date >= start_date,
        AsinEconomics.date <= end_date,
    )

    sums = (
        func.coalesce(func.sum(AsinEconomics.ordered_product_sales), 0).label("revenue"),
        func.coalesce(func.sum(AsinEconomics.units_ordered), 0).label("units"),
        func.coalesce(func.sum(AsinEconomics.total_fees), 0).label("fees"),
        func.coalesce(func.sum(AsinEconomics.ads_spend), 0).label("ads_spend"),
        func.coalesce(func.sum(AsinEconomics.net_proceeds_total), 0).label("net_proceeds"),
        func.max(AsinEconomics.currency).label("currency"),
    )

    def _margin(net: float, revenue: float) -> Optional[float]:
        return round(net / revenue * 100, 2) if revenue else None

    totals_row = (await db.execute(select(*sums).where(base_conditions))).one()
    totals = ProfitabilityTotals(
        revenue=float(totals_row.revenue),
        units=int(totals_row.units),
        fees=float(totals_row.fees),
        ads_spend=float(totals_row.ads_spend),
        net_proceeds=float(totals_row.net_proceeds),
        margin_pct=_margin(float(totals_row.net_proceeds), float(totals_row.revenue)),
    )

    product_rows = (
        await db.execute(
            select(AsinEconomics.asin, *sums)
            .where(base_conditions)
            .group_by(AsinEconomics.asin)
            .order_by(func.coalesce(func.sum(AsinEconomics.ordered_product_sales), 0).desc())
            .limit(limit)
        )
    ).all()

    titles: dict[str, Optional[str]] = {}
    if product_rows:
        title_rows = (
            await db.execute(
                select(Product.asin, Product.title).where(
                    Product.account_id.in_(accounts_subq),
                    Product.asin.in_([row.asin for row in product_rows]),
                )
            )
        ).all()
        titles = {row[0]: row[1] for row in title_rows}

    products = [
        ProfitabilityProduct(
            asin=row.asin,
            title=titles.get(row.asin),
            revenue=float(row.revenue),
            units=int(row.units),
            fees=float(row.fees),
            ads_spend=float(row.ads_spend),
            net_proceeds=float(row.net_proceeds),
            margin_pct=_margin(float(row.net_proceeds), float(row.revenue)),
        )
        for row in product_rows
    ]

    return ProfitabilityResponse(
        start_date=start_date,
        end_date=end_date,
        currency=totals_row.currency,
        has_data=bool(product_rows),
        totals=totals,
        products=products,
    )
