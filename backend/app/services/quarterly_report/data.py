"""Figures of the quarterly business review (R5).

One quarter for a scope (accounts = countries, optional brand, category and
ASIN list) against two comparison periods: the previous quarter and the same
quarter last year.

Account totals come from the per-account daily total rows (asin
``__DAILY_TOTAL__``). A brand, category or ASIN filter sums the per-ASIN rows
of the matching products instead, never both, so nothing is counted twice.
Revenue and units follow the display rule of ``sales_metrics``: shipments
for Vendor and orders for Seller. Every figure here comes from Amazon reports, so its
provenance is "actual"; forecasts and Helium 10 figures would be "estimated".

Each query is a small ``fetch_*`` function so tests can replace it.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any, Literal, Optional
from uuid import UUID

from dateutil.relativedelta import relativedelta
from sqlalchemy import Text, and_, func, literal_column, select
from sqlalchemy.dialects.postgresql import JSONB, array

from app.core.amazon.sp_api_client import MARKETPLACE_MAP
from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics, AdvertisingMetricsByAsin
from app.models.amazon_account import AmazonAccount
from app.models.brand_search_term import BrandSearchTerm
from app.models.catalog_monitor import CatalogAnomaly
from app.models.competitor import Competitor, CompetitorHistory
from app.models.listing_quality import ListingQualitySnapshot
from app.models.product import Product
from app.models.sales_data import SalesData
from app.services.ads_attribution import complete_sum, console_sales
from app.services.analytics_service import AnalyticsService
from app.services.catalog_service import _marketplace_currency
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.quarterly_report.deck import t
from app.services.return_metrics import return_period_metrics
from app.services.product_scope import product_scope_conditions
from app.services.sales_metrics import display_revenue_expr, display_units_expr, has_display_sale

Provenance = Literal["actual", "estimated"]

TOP_ASINS = 10
SEARCH_TERMS_PER_ACCOUNT = 10
QUALITY_STATES = ("green", "yellow", "red", "grey")
# Additional euro marketplaces present in historical reports.
EURO_MARKETPLACES = frozenset({"IT", "DE", "FR", "ES", "NL", "BE", "IE", "AT"})

# (key, unit, provenance). Every KPI is read from Amazon reports.
KPI_SPECS: tuple[tuple[str, str, Provenance], ...] = (
    ("revenue", "EUR", "actual"),
    ("units", "units", "actual"),
    ("ad_spend", "EUR", "actual"),
    ("ad_sales", "EUR", "actual"),
    ("roas", "x", "actual"),
    ("acos", "%", "actual"),
    ("tacos", "%", "actual"),
    ("return_rate", "%", "actual"),
)


@dataclass
class QuarterScope:
    organization_id: UUID
    account_ids: list[UUID]
    year: int
    quarter: int
    brand: Optional[str] = None
    category: Optional[str] = None
    asins: Optional[list[str]] = None
    language: Literal["it", "en"] = "it"
    presentation_mode: bool = False
    start_date: date | None = None
    end_date: date | None = None
    competitor_asins: list[str] | None = None

    @property
    def filtered(self) -> bool:
        return bool(self.brand or self.category or self.asins)


@dataclass
class Metric:
    key: str
    value: Optional[float]
    previous: Optional[float]
    last_year: Optional[float]
    provenance: Provenance
    unit: str


@dataclass
class QuarterData:
    scope: QuarterScope
    kpis: list[Metric]
    monthly: list[dict]
    top_asins: list[dict]
    bottom_asins: list[dict]
    catalogue: dict
    search_terms: list[dict]
    competitors: list[dict]
    data_gaps: list[str]
    # {"id", "name", "type": "seller"|"vendor", "country"} per account in scope.
    accounts: list[dict] = field(default_factory=list)
    coverage_note: Optional[str] = None
    current_coverage: Optional[ReportCoverage] = None
    # Only reported spend and attributed sales, scoped to the selected products and period.
    partial_ads_amounts: Optional[tuple[float, float]] = None
    currency_code: str | None = "EUR"


@dataclass
class PeriodTotals:
    """Raw sums of one period; None means no data at all."""

    revenue: Optional[float] = None
    units: Optional[float] = None
    ad_spend: Optional[float] = None
    ad_sales: Optional[float] = None
    return_rate: Optional[float] = None
    retail_complete: bool = False
    ads_complete: bool = False


@dataclass(frozen=True)
class ReportCoverage:
    required_days: int
    retail_days: int
    ads: str

    @property
    def retail_complete(self) -> bool:
        return self.required_days > 0 and self.retail_days == self.required_days


def presentation_figures(data: QuarterData) -> QuarterData:
    """Project only figures and fixed labels after the original account and product filters ran."""
    scope = replace(data.scope, account_ids=[], brand=None, category=None, asins=None, competitor_asins=None)
    countries = {account.get("country") for account in data.accounts}
    known_countries = sorted(countries.intersection(MARKETPLACE_MAP.keys() | EURO_MARKETPLACES))
    coverage = data.current_coverage
    if coverage and coverage.required_days > 0 and coverage.ads in {"full", "partial", "none"}:
        coverage_note = t(scope.language, "gap_report_coverage", quarter=report_periods(scope)["current"][0],
                          observed=int(coverage.retail_days), required=int(coverage.required_days),
                          ads=t(scope.language, f"coverage_{coverage.ads}"))
    else:
        coverage_note = t(scope.language, "presentation_coverage_unavailable")
    if data.currency_code is None:
        coverage_note += "\n" + t(scope.language, "presentation_currency")

    catalogue = data.catalogue or {}
    states = catalogue.get("states") or {}
    anomalies = sum(int(n) for n in (catalogue.get("open_anomalies") or {}).values())
    allowed_metrics = {(key, data.currency_code or unit) if unit == "EUR" else (key, unit)
                       for key, unit, _ in KPI_SPECS}
    return QuarterData(
        scope=scope,
        kpis=[metric for metric in data.kpis
              if (metric.key, metric.unit) in allowed_metrics and metric.provenance in {"actual", "estimated"}],
        monthly=[{key: row.get(key) for key in ("month", "revenue", "revenue_last_year", "label")}
                 for row in data.monthly],
        catalogue={
            "states": {state: int(states.get(state, 0)) for state in QUALITY_STATES},
            "total": int(catalogue.get("total") or 0),
            "as_of": catalogue.get("as_of"),
            "open_anomalies": {"total": anomalies} if anomalies else {},
        },
        accounts=[{"country": country} for country in known_countries],
        coverage_note=coverage_note, top_asins=[], bottom_asins=[], search_terms=[], competitors=[], data_gaps=[],
        partial_ads_amounts=data.partial_ads_amounts, currency_code=data.currency_code,
    )


# --- periods and arithmetic ----------------------------------------------------------


def quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4, got {quarter}")
    last_month = quarter * 3
    return (
        date(year, last_month - 2, 1),
        date(year, last_month, calendar.monthrange(year, last_month)[1]),
    )


def previous_quarter(year: int, quarter: int) -> tuple[int, int]:
    return (year - 1, 4) if quarter == 1 else (year, quarter - 1)


def quarter_label(year: int, quarter: int) -> str:
    return f"Q{quarter} {year}"


def report_periods(scope: QuarterScope):
    """Calendar quarters or explicit dates, with the preceding window and last year."""
    if not scope.start_date or not scope.end_date:
        prev_year, prev_q = previous_quarter(scope.year, scope.quarter)
        return {
            key: (quarter_label(year, q), quarter_bounds(year, q))
            for key, year, q in (("current", scope.year, scope.quarter), ("previous", prev_year, prev_q),
                                 ("last_year", scope.year - 1, scope.quarter))
        }
    start, end = scope.start_date, scope.end_date
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - (end - start)
    if start.day == 1 and end.day == calendar.monthrange(end.year, end.month)[1]:
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        prev_start = start - relativedelta(months=months)
    ranges = {"current": (start, end), "previous": (prev_start, prev_end),
              "last_year": (start - relativedelta(years=1), end - relativedelta(years=1))}
    return {key: (f"{a:%d/%m/%y} – {b:%d/%m/%y}", (a, b)) for key, (a, b) in ranges.items()}


def ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    """numerator / denominator; None when either is missing or the denominator is 0."""
    if numerator is None or not denominator:
        return None
    return numerator / denominator


def relative_change(value: Optional[float], base: Optional[float]) -> Optional[float]:
    """Percent change of ``value`` against ``base``; None when not comparable."""
    if value is None or not base:
        return None
    return (value - base) * 100.0 / abs(base)


def point_change(value: Optional[float], base: Optional[float]) -> Optional[float]:
    """Difference in percentage points between two fractions (0.12 vs 0.10 → 2.0)."""
    if value is None or base is None:
        return None
    return (value - base) * 100.0


def derive_metrics(totals: PeriodTotals) -> dict[str, Optional[float]]:
    spend = totals.ad_spend if totals.ads_complete else None
    ad_sales = totals.ad_sales if totals.ads_complete else None
    return {
        "revenue": totals.revenue,
        "units": totals.units,
        "ad_spend": spend,
        "ad_sales": ad_sales,
        "roas": ratio(ad_sales, spend),
        "acos": ratio(spend, ad_sales),
        "tacos": ratio(spend, totals.revenue) if totals.retail_complete else None,
        "return_rate": totals.return_rate,
    }


def build_kpis(current: PeriodTotals, previous: PeriodTotals, last_year: PeriodTotals) -> list[Metric]:
    now, before, year_ago = derive_metrics(current), derive_metrics(previous), derive_metrics(last_year)
    return [
        Metric(key=key, value=now[key], previous=before[key], last_year=year_ago[key],
               provenance=provenance, unit=unit)
        for key, unit, provenance in KPI_SPECS
    ]


def _float(value: Any) -> Optional[float]:
    return None if value is None else float(value)


# --- queries ---------------------------------------------------------------------------


async def fetch_accounts(db, organization_id: UUID, account_ids: list[UUID]) -> list[dict]:
    """The organization's accounts in scope; all of them when ``account_ids`` is empty."""
    query = select(
        AmazonAccount.id,
        AmazonAccount.account_name,
        AmazonAccount.account_type,
        AmazonAccount.marketplace_country,
    ).where(AmazonAccount.organization_id == organization_id)
    if account_ids:
        query = query.where(AmazonAccount.id.in_(account_ids))
    rows = (await db.execute(query.order_by(AmazonAccount.marketplace_country))).all()
    return [
        {
            "id": row.id,
            "name": row.account_name,
            "type": getattr(row.account_type, "value", row.account_type),
            "country": (row.marketplace_country or "").upper(),
        }
        for row in rows
    ]


async def fetch_scope_asins(db, account_ids: list[UUID], brand: Optional[str],
                            category: Optional[str], asins: Optional[list[str]]) -> list[str]:
    """ASINs of the products matching the brand (any case), category and ASIN list."""
    wanted = sorted({a.strip().upper() for a in asins or [] if a and a.strip()})
    if not brand and not category:
        return wanted
    query = select(Product.asin).where(Product.account_id.in_(account_ids)).distinct()
    query = query.where(*product_scope_conditions(brand, category))
    if wanted:
        query = query.where(Product.asin.in_(wanted))
    return sorted({row.asin for row in (await db.execute(query)).all()})


async def fetch_daily_sales(db, account_ids: list[UUID], start: date, end: date,
                            asins: Optional[list[str]]) -> list:
    """Rows (day, revenue, units): account totals, or the given ASINs' rows."""
    if asins is not None and not asins:
        return []
    query = (
        select(
            SalesData.date.label("day"),
            func.sum(display_revenue_expr()).label("revenue"),
            func.sum(display_units_expr()).label("units"),
        )
        .where(
            SalesData.account_id.in_(account_ids),
            has_display_sale(),
            SalesData.date >= start,
            SalesData.date <= end,
        )
        .group_by(SalesData.date)
        .order_by(SalesData.date)
    )
    if asins is None:
        query = query.where(SalesData.asin == DAILY_TOTAL_ASIN)
    else:
        query = query.where(SalesData.asin.in_(asins))
    return (await db.execute(query)).all()


async def fetch_asin_sales(db, account_ids: list[UUID], start: date, end: date,
                           asins: Optional[list[str]]) -> list:
    """Rows (asin, title, revenue, units) per ASIN, never the daily total rows."""
    if asins is not None and not asins:
        return []
    query = (
        select(
            SalesData.asin,
            func.max(Product.title).label("title"),
            func.sum(display_revenue_expr()).label("revenue"),
            func.sum(display_units_expr()).label("units"),
        )
        .select_from(SalesData)
        .outerjoin(
            Product,
            and_(Product.account_id == SalesData.account_id, Product.asin == SalesData.asin),
        )
        .where(
            SalesData.account_id.in_(account_ids),
            SalesData.asin != DAILY_TOTAL_ASIN,
            has_display_sale(),
            SalesData.date >= start,
            SalesData.date <= end,
        )
        .group_by(SalesData.asin)
    )
    if asins is not None:
        query = query.where(SalesData.asin.in_(asins))
    return (await db.execute(query)).all()


async def fetch_campaign_ads(db, account_ids: list[UUID], start: date,
                             end: date) -> Optional[tuple[float, Optional[float]]]:
    """(spend, ad sales at Amazon campaign attribution window) over all campaigns; None without any metric row."""
    query = (
        select(
            func.sum(AdvertisingMetrics.cost).label("spend"),
            complete_sum(console_sales(AdvertisingMetrics)).label("sales"),
            func.count().label("rows"),
        )
        .select_from(AdvertisingMetrics)
        .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
        .where(
            AdvertisingCampaign.account_id.in_(account_ids),
            AdvertisingMetrics.date >= start,
            AdvertisingMetrics.date <= end,
        )
    )
    row = (await db.execute(query)).one()
    if not row.rows:
        return None
    return float(row.spend or 0), _float(row.sales)


async def fetch_report_coverage(db, account_ids: list[UUID], start: date, end: date,
                                *, by_asin: bool) -> ReportCoverage:
    """Require a source report for each selected account on each elapsed calendar day."""
    required = len(set(account_ids)) * max(0, (end - start).days + 1)
    if not required:
        return ReportCoverage(0, 0, "none")
    service = AnalyticsService(db)
    retail_count, _ = await service.retail_period_day_counts(account_ids, start, end, start, by_asin=by_asin)
    ads, _ = await service._ads_period_coverage(
        account_ids, start, end, previous_start=start, by_asin=by_asin,
    )
    return ReportCoverage(required, retail_count, ads)


async def fetch_asin_ads(db, account_ids: list[UUID], start: date, end: date,
                         asins: list[str]) -> Optional[tuple[float, Optional[float]]]:
    """Spend and attributed sales from SP and SD advertised-product reports."""
    if not asins:
        return None
    query = select(
        func.sum(AdvertisingMetricsByAsin.cost).label("spend"),
        complete_sum(console_sales(AdvertisingMetricsByAsin)).label("sales"),
        func.count().label("rows"),
    ).where(
        AdvertisingMetricsByAsin.account_id.in_(account_ids),
        AdvertisingMetricsByAsin.asin.in_(asins),
        AdvertisingMetricsByAsin.date >= start,
        AdvertisingMetricsByAsin.date <= end,
    )
    row = (await db.execute(query)).one()
    if not row.rows:
        return None
    return float(row.spend or 0), float(row.sales) if row.sales is not None else None


async def fetch_quality_states(db, account_ids: list[UUID], asins: Optional[list[str]]) -> list:
    """Rows (components, snapshot_date) of the latest R1 snapshot per account and ASIN."""
    if asins is not None and not asins:
        return []
    latest = select(
        ListingQualitySnapshot.account_id,
        ListingQualitySnapshot.asin,
        func.max(ListingQualitySnapshot.snapshot_date).label("latest"),
    ).where(ListingQualitySnapshot.account_id.in_(account_ids))
    if asins is not None:
        latest = latest.where(ListingQualitySnapshot.asin.in_(asins))
    latest = latest.group_by(ListingQualitySnapshot.account_id, ListingQualitySnapshot.asin).subquery()
    query = select(ListingQualitySnapshot.components, ListingQualitySnapshot.snapshot_date).join(
        latest,
        and_(
            ListingQualitySnapshot.account_id == latest.c.account_id,
            ListingQualitySnapshot.asin == latest.c.asin,
            ListingQualitySnapshot.snapshot_date == latest.c.latest,
        ),
    )
    return (await db.execute(query)).all()


async def fetch_open_anomalies(db, account_ids: list[UUID], asins: Optional[list[str]]) -> dict[str, int]:
    """Open (not resolved) R2/R3 anomalies counted by kind."""
    if asins is not None and not asins:
        return {}
    query = (
        select(CatalogAnomaly.kind, func.count().label("count"))
        .where(CatalogAnomaly.account_id.in_(account_ids), CatalogAnomaly.status != "resolved")
        .group_by(CatalogAnomaly.kind)
    )
    if asins is not None:
        query = query.where(CatalogAnomaly.asin.in_(asins))
    return {row.kind: int(row.count) for row in (await db.execute(query)).all()}


async def fetch_search_terms(db, account_ids: list[UUID], asins: Optional[list[str]],
                             per_account: int, start: date, end: date, *, rivals: set[str] | None = None) -> list:
    """Each account's most searched Brand Analytics terms of its own latest week.

    With ``asins``, only terms whose top clicked ASINs include one of them.
    """
    if asins is not None and not asins:
        return []
    # Pick the latest week with evidence for the selected portfolio. A later
    # report on unrelated products must not erase an earlier valid comparison.
    latest = func.max(BrandSearchTerm.week_start).over(partition_by=BrandSearchTerm.account_id)
    position = func.row_number().over(
        partition_by=(BrandSearchTerm.account_id, BrandSearchTerm.week_start),
        order_by=(BrandSearchTerm.search_frequency_rank.asc().nulls_last(),
                  BrandSearchTerm.search_term, BrandSearchTerm.department),
    )
    ranked = select(
        BrandSearchTerm.account_id,
        BrandSearchTerm.week_start,
        BrandSearchTerm.week_end,
        BrandSearchTerm.search_term,
        BrandSearchTerm.department,
        BrandSearchTerm.search_frequency_rank,
        BrandSearchTerm.top_clicked,
        position.label("position"),
        latest.label("latest"),
    ).where(
        BrandSearchTerm.account_id.in_(account_ids),
        BrandSearchTerm.week_start >= start,
        BrandSearchTerm.week_end <= end,
    )
    # Rank only terms tied to the selected account's products. Global bestsellers
    # in the same country are not evidence of demand for this brand.
    own = select(Product.account_id, func.array_agg(Product.asin.cast(Text)).label("asins")).where(
        Product.account_id.in_(account_ids))
    if asins is not None:
        own = own.where(Product.asin.in_(asins))
    own = own.group_by(Product.account_id).subquery()
    clicked_asins = func.jsonb_path_query_array(
        BrandSearchTerm.top_clicked, literal_column("'$[*].asin'::jsonpath"), type_=JSONB
    )
    ranked = ranked.join(own, own.c.account_id == BrandSearchTerm.account_id).where(
        clicked_asins.has_any(own.c.asins))
    if rivals:
        ranked = ranked.where(clicked_asins.has_any(array(sorted(rivals), type_=Text)))
    ranked = ranked.subquery()
    query = (
        select(ranked)
        .where(ranked.c.week_start == ranked.c.latest, ranked.c.position <= per_account)
        .order_by(ranked.c.account_id, ranked.c.position)
    )
    return (await db.execute(query)).all()


async def fetch_owned_asins(db, account_ids: list[UUID], asins: set[str]) -> dict:
    """Which of ``asins`` are products of the given accounts."""
    if not asins:
        return {}
    query = select(Product.account_id, Product.asin).where(Product.account_id.in_(account_ids), Product.asin.in_(sorted(asins)))
    owned = {}
    for row in (await db.execute(query)).all():
        owned.setdefault(row.account_id, set()).add(row.asin)
    return owned


async def fetch_competitors(db, organization_id: UUID, marketplaces: list[str]) -> list:
    query = (
        select(
            Competitor.id,
            Competitor.asin,
            Competitor.title,
            Competitor.brand,
            Competitor.marketplace,
            Competitor.current_price,
            Competitor.current_bsr,
            Competitor.rating,
        )
        .where(
            Competitor.organization_id == organization_id,
            Competitor.is_tracking.is_(True),
            Competitor.marketplace.in_(marketplaces),
        )
        .order_by(Competitor.marketplace, Competitor.asin)
    )
    return (await db.execute(query)).all()


async def fetch_competitor_history(db, competitor_ids: list[UUID], start: date, end: date) -> list:
    if not competitor_ids:
        return []
    query = (
        select(
            CompetitorHistory.competitor_id,
            CompetitorHistory.date,
            CompetitorHistory.price,
            CompetitorHistory.bsr,
            CompetitorHistory.rating,
        )
        .where(
            CompetitorHistory.competitor_id.in_(competitor_ids),
            CompetitorHistory.date >= start,
            CompetitorHistory.date <= end,
            CompetitorHistory.price.is_not(None) | CompetitorHistory.bsr.is_not(None)
            | CompetitorHistory.rating.is_not(None),
        )
        .order_by(CompetitorHistory.date)
    )
    return (await db.execute(query)).all()


# --- assembly --------------------------------------------------------------------------


def _quality_state(components: Any) -> str:
    """R1 state of a stored snapshot; rows without one (pre-scan format) are grey."""
    state = components.get("state") if isinstance(components, dict) else None
    return state if state in QUALITY_STATES else "grey"


def _monthly(start: date, current_rows: list, last_year_rows: list, end: date | None = None) -> list[dict]:
    if end:
        # Up to twelve equal calendar-day buckets for a readable chart across year boundaries.
        days = (end - start).days + 1
        step = (days + 11) // 12
        series = []
        for offset in range(0, days, step):
            left = start + timedelta(days=offset)
            right = min(end, left + timedelta(days=step - 1))
            now = [r for r in current_rows if left <= r.day <= right]
            older = [r for r in last_year_rows if left <= r.day + relativedelta(years=1) <= right]
            series.append({"month": left.month, "label": left.strftime("%d/%m" if days < 366 else "%m/%y"),
                           "revenue": _sales_totals(now)[0], "revenue_last_year": _sales_totals(older)[0]})
        return series
    def by_month(rows):
        sums: dict[int, dict[str, float]] = {}
        for row in rows:
            bucket = sums.setdefault(row.day.month, {"revenue": 0.0, "units": 0.0})
            bucket["revenue"] += float(row.revenue or 0)
            bucket["units"] += float(row.units or 0)
        return sums

    now, year_ago = by_month(current_rows), by_month(last_year_rows)
    months = []
    for month in range(start.month, start.month + 3):
        months.append({
            "month": month,
            "revenue": now.get(month, {}).get("revenue"),
            "units": now.get(month, {}).get("units"),
            "revenue_last_year": year_ago.get(month, {}).get("revenue"),
            "units_last_year": year_ago.get(month, {}).get("units"),
        })
    return months


def _rank_asins(current_rows: list, previous_rows: list) -> tuple[list[dict], list[dict]]:
    """Top ASINs by revenue, and the largest absolute revenue declines."""
    now = {row.asin: row for row in current_rows}
    before = {row.asin: row for row in previous_rows}

    def title(asin):
        for row in (now.get(asin), before.get(asin)):
            if row is not None and row.title:
                return row.title
        return None

    top = []
    for row in sorted(current_rows, key=lambda r: float(r.revenue or 0), reverse=True)[:TOP_ASINS]:
        revenue = float(row.revenue or 0)
        previous = _float(before[row.asin].revenue) if row.asin in before else None
        top.append({
            "asin": row.asin,
            "title": title(row.asin),
            "revenue": revenue,
            "units": float(row.units or 0),
            "previous_revenue": previous,
            "change_pct": relative_change(revenue, previous),
        })

    declines = []
    for asin in set(now) | set(before):
        revenue = float(now[asin].revenue or 0) if asin in now else 0.0
        previous = float(before[asin].revenue or 0) if asin in before else 0.0
        if revenue < previous:
            declines.append({
                "asin": asin,
                "title": title(asin),
                "revenue": revenue,
                "previous_revenue": previous,
                "change": revenue - previous,
            })
    declines.sort(key=lambda d: (d["change"], d["asin"]))
    return top, declines[:TOP_ASINS]


def _shape_search_terms(rows: list, countries: dict, own_asins: dict) -> list[dict]:
    """One dict per term, grouped by country, most searched first within a country."""
    terms = []
    for row in rows:
        clicked = [e for e in row.top_clicked or [] if isinstance(e, dict) and e.get("asin")]
        first = min(clicked, key=lambda e: e.get("rank") or 99, default=None)
        own = [e for e in clicked if e["asin"] in own_asins.get(row.account_id, set())]
        terms.append({
            "term": row.search_term,
            "department": row.department,
            "country": countries.get(row.account_id, ""),
            "rank": row.search_frequency_rank,
            "week_start": row.week_start,
            "week_end": row.week_end,
            "top_asin": first["asin"] if first else None,
            "top_click_share": _float(first.get("click_share")) if first else None,
            "own_click_share": sum(float(e["click_share"]) for e in own)
                              if own and all(e.get("click_share") is not None for e in own) else None,
        })
    terms.sort(key=lambda term: (term["country"], term["rank"] is None, term["rank"] or 0))
    return terms


def _shape_competitors(competitors: list, history: list) -> list[dict]:
    points: dict[Any, list] = {}
    for row in history:
        points.setdefault(row.competitor_id, []).append(row)
    shaped = []
    for comp in competitors:
        rows = points.get(comp.id) or []
        if not rows:
            continue
        first, last = (rows[0] if len(rows) > 1 else None), rows[-1]
        price = _float(last.price)
        bsr = last.bsr
        rating = _float(last.rating)
        shaped.append({
            "asin": comp.asin,
            "title": comp.title,
            "brand": comp.brand,
            "marketplace": comp.marketplace,
            "price": price,
            "price_change_pct": relative_change(price, _float(first.price)) if first else None,
            "bsr": bsr,
            "bsr_change": bsr - first.bsr if first and bsr is not None and first.bsr is not None else None,
            "rating": rating,
            "rating_change": (rating - float(first.rating)
                              if first and rating is not None and first.rating is not None else None),
        })
    return shaped


def _sales_totals(rows: list) -> tuple[Optional[float], Optional[float]]:
    if not rows:
        return None, None
    return sum(float(r.revenue or 0) for r in rows), sum(float(r.units or 0) for r in rows)


def _kpi_gaps(lang: str, label: str, totals: PeriodTotals, filtered: bool) -> list[str]:
    """Why a current-quarter KPI is None, one note per cause."""
    gaps = []
    if totals.revenue is None:
        gaps.append(t(lang, "gap_no_sales", quarter=label))
    if totals.ad_spend is None:
        gaps.append(t(lang, "gap_ads_filter") if filtered else t(lang, "gap_ads_unavailable", quarter=label))
    elif totals.ads_complete:
        if not totals.ad_spend:
            gaps.append(t(lang, "gap_roas_zero_spend"))
        if totals.ad_sales is None:
            gaps.append("Vendite attribuite non disponibili nel periodo" if lang == "it"
                        else "Attributed sales unavailable for this period")
        elif not totals.ad_sales:
            gaps.append(t(lang, "gap_acos_zero_sales"))
        if totals.retail_complete and totals.revenue is not None and not totals.revenue:
            gaps.append(t(lang, "gap_tacos_zero_revenue"))
    if totals.return_rate is None:
        gaps.append(t(lang, "gap_return_rate_unavailable"))
    return gaps


async def collect_quarter_data(db, scope: QuarterScope) -> QuarterData:
    """Every figure of the quarterly review for ``scope``.

    Raises ValueError for a quarter outside 1-4 or a scope without accounts.
    """
    lang = scope.language
    periods = report_periods(scope)
    start, end = periods["current"][1]

    accounts = await fetch_accounts(db, scope.organization_id, scope.account_ids)
    if not accounts:
        raise ValueError("No Amazon account in scope")
    account_ids = [a["id"] for a in accounts]
    gaps: list[str] = []
    countries = {a["country"] for a in accounts}
    currencies = {_marketplace_currency(c) if c in MARKETPLACE_MAP or c in EURO_MARKETPLACES else None
                  for c in countries}
    currency = next(iter(currencies)) if len(currencies) == 1 else None

    scope_asins: Optional[list[str]] = None
    if scope.filtered:
        scope_asins = await fetch_scope_asins(db, account_ids, scope.brand, scope.category, scope.asins)
        if not scope_asins:
            gaps.append(t(lang, "gap_no_products"))

    totals: dict[str, PeriodTotals] = {}
    daily: dict[str, list] = {}
    current_coverage = None
    current_coverage_note = None
    for name, (label, (p_start, p_end)) in periods.items():
        # The KPI slide describes the current quarter as quarter-to-date.
        p_end = min(p_end, date.today())
        coverage = await fetch_report_coverage(db, account_ids, p_start, p_end, by_asin=scope.filtered)
        if name == "current":
            current_coverage = coverage
        if coverage.required_days and (not coverage.retail_complete or coverage.ads != "full"):
            note = t(lang, "gap_report_coverage", quarter=label,
                     observed=coverage.retail_days, required=coverage.required_days,
                     ads=t(lang, f"coverage_{coverage.ads}"))
            gaps.append(note)
            if name == "current":
                current_coverage_note = note
        daily[name] = await fetch_daily_sales(db, account_ids, p_start, p_end, scope_asins)
        revenue, units = _sales_totals(daily[name])
        if scope_asins is None:
            ads = await fetch_campaign_ads(db, account_ids, p_start, p_end)
        else:
            ads = await fetch_asin_ads(db, account_ids, p_start, p_end, scope_asins)
        returns = await return_period_metrics(db, account_ids, p_start, p_end, asins=scope_asins)
        totals[name] = PeriodTotals(
            revenue=revenue if currency else None,
            units=units,
            ad_spend=ads[0] if ads and currency else None,
            ad_sales=ads[1] if ads and currency else None,
            return_rate=returns.return_rate / 100 if returns.return_rate is not None else None,
            retail_complete=coverage.retail_complete,
            ads_complete=coverage.ads == "full",
        )

    current_label = periods["current"][0]
    gaps.extend(_kpi_gaps(lang, current_label, totals["current"], scope_asins is not None))
    for name in ("previous", "last_year"):
        if totals[name].revenue is None:
            gaps.append(t(lang, "gap_no_sales_comparison", quarter=periods[name][0]))
    if end >= date.today():
        gaps.append(t(lang, "gap_quarter_in_progress", quarter=current_label,
                      today=date.today().strftime("%d/%m/%Y")))
    if currency is None:
        gaps.append(t(lang, "presentation_currency"))

    snapshots = await fetch_quality_states(db, account_ids, scope_asins)
    states = {state: 0 for state in QUALITY_STATES}
    for row in snapshots:
        states[_quality_state(row.components)] += 1
    catalogue = {
        "states": states,
        "total": len(snapshots),
        "as_of": max((row.snapshot_date for row in snapshots), default=None),
        "open_anomalies": await fetch_open_anomalies(db, account_ids, scope_asins),
    }
    if not snapshots:
        gaps.append(t(lang, "gap_catalogue_empty"))

    kpis = build_kpis(totals["current"], totals["previous"], totals["last_year"])
    if currency:
        kpis = [replace(metric, unit=currency) if metric.unit == "EUR" else metric for metric in kpis]
    data = QuarterData(
        scope=scope, kpis=kpis, currency_code=currency,
        monthly=_monthly(start, daily["current"], daily["last_year"], scope.end_date) if currency else [], catalogue=catalogue,
        accounts=accounts, data_gaps=gaps, current_coverage=current_coverage, coverage_note=current_coverage_note,
        top_asins=[], bottom_asins=[], search_terms=[], competitors=[],
    )
    current = totals["current"]
    if (current_coverage and current_coverage.ads == "partial" and currency
            and current.ad_spend is not None and current.ad_sales is not None):
        data.partial_ads_amounts = (current.ad_spend, current.ad_sales)
    if scope.presentation_mode:
        return data

    prev_start, prev_end = periods["previous"][1]
    if currency:
        data.top_asins, data.bottom_asins = _rank_asins(
            await fetch_asin_sales(db, account_ids, start, end, scope_asins),
            await fetch_asin_sales(db, account_ids, prev_start, prev_end, scope_asins),
        )

    search_terms: list[dict] = []
    related = set()
    sellers = [a["id"] for a in accounts if a["type"] == "seller"]
    if any(a["type"] == "vendor" for a in accounts):
        gaps.append(t(lang, "gap_search_terms_vendor"))
    if sellers:
        rows = await fetch_search_terms(db, sellers, scope_asins, SEARCH_TERMS_PER_ACCOUNT, start, min(end, date.today()))
        clicked = {e.get("asin") for r in rows for e in r.top_clicked or [] if isinstance(e, dict)}
        own = await fetch_owned_asins(db, sellers, clicked - {None})
        countries = {a["id"]: a["country"] for a in accounts}
        for row in rows:
            products = own.get(row.account_id, set())
            rivals = {entry.get("asin") for entry in row.top_clicked or [] if isinstance(entry, dict)} - products
            related.update((countries[row.account_id], asin) for asin in rivals if asin)
        selected = {acc: values.intersection(scope_asins) for acc, values in own.items()} if scope_asins is not None else own
        search_terms = _shape_search_terms(rows, countries, selected)
        if not search_terms:
            gaps.append(t(lang, "gap_search_terms_empty"))

    competitor_rows = await fetch_competitors(
        db, scope.organization_id, sorted({a["country"] for a in accounts})
    )
    explicit = {value.strip().upper() for value in scope.competitor_asins or [] if value.strip()}
    if explicit:
        owned = await fetch_owned_asins(db, account_ids, explicit)
        if any(explicit.intersection(products) for products in owned.values()):
            raise ValueError("Competitor ASINs cannot include own products")
    competitor_rows = [c for c in competitor_rows if (c.asin in explicit if explicit else
                                                        (c.marketplace, c.asin) in related)]
    history = await fetch_competitor_history(db, [c.id for c in competitor_rows], start, end)
    competitors = _shape_competitors(competitor_rows, history)
    if not competitors:
        gaps.append(t(lang, "gap_competitors_empty"))

    data.search_terms = search_terms
    if currency is None:
        for competitor in competitors:
            competitor.update(price=None, price_change_pct=None)
    data.competitors = competitors
    return data
