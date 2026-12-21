"""Analytics and dashboard schemas."""
from datetime import date, datetime
from typing import Annotated, Optional, List, Dict, Any, Literal
from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, Field

from app.schemas.catalog import ASIN_PATTERN


class MetricValue(BaseModel):
    """Single metric with trend."""
    value: float
    previous_value: Optional[float] = None
    change_percent: Optional[float] = None
    trend: str = "stable"  # up, down, stable
    is_available: bool = True
    unavailable_reason: Optional[str] = None


class DashboardKPIs(BaseModel):
    """Dashboard KPI overview."""
    total_revenue: MetricValue
    total_units: MetricValue
    total_orders: MetricValue = Field(description="Seller order lines (totalOrderItems), not distinct orders.")
    average_order_value: MetricValue = Field(description="Revenue per Seller order line.")
    average_unit_revenue: float | None = None
    units_per_reporting_day: float | None = None
    return_rate: MetricValue
    total_ad_spend: MetricValue
    roas: MetricValue
    acos: MetricValue
    ctr: MetricValue
    conversion_rate: MetricValue
    active_asins: int
    accounts_synced: int
    period_start: date
    period_end: date
    currency: str | None = None
    missing_retail_marketplaces: list[str] = Field(default_factory=list)
    ads_data_from: Optional[date] = None
    ads_data_until: Optional[date] = None


class TrendDataPoint(BaseModel):
    """Single data point for trends."""
    date: date
    value: float
    label: Optional[str] = None


class TrendData(BaseModel):
    """Trend data series."""
    metric_name: str
    data_points: List[TrendDataPoint]
    total: float
    average: float
    min_value: float
    max_value: float


class HourlyOrdersData(BaseModel):
    """Seller purchase counts in local marketplace hours."""
    coverage: Literal["full", "partial", "none"] = "none"
    timezone: str = "UTC"
    vendor_purchase_orders: int | None = None
    hour: int
    orders: int | None


class SellerReturnReportDays(BaseModel):
    """Calendar days with verified channel reports across the selected Seller accounts."""
    expected: int
    fba: int
    mfn: int
    both: int
    last_fba: date | None = None
    last_mfn: date | None = None


class ReturnsSummary(BaseModel):
    """High-level summary for returns analytics."""
    total_returns: int | None
    seller_report_days: SellerReturnReportDays | None = None
    coverage: Literal["full", "partial", "none"] = "none"
    missing_marketplaces: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    denominator_sources: list[str] = Field(default_factory=list)
    total_ordered_units: int | None = None
    return_rate: Optional[float] = None
    return_rate_available: bool = False
    top_reason: Optional[str] = None
    unique_asins: int = 0


class ReturnsTrendPoint(BaseModel):
    """Daily returns trend with optional rate denominator."""
    date: date
    returned_units: int
    ordered_units: Optional[int] = None
    return_rate: Optional[float] = None


class ReturnReasonBreakdown(BaseModel):
    """Return reason distribution."""
    reason: str
    quantity: int
    share_percent: float


class ReturnAsinMetric(BaseModel):
    """Per-ASIN returns aggregate."""
    marketplace_countries: list[str] = Field(default_factory=list)
    asin: str
    title: Optional[str] = None
    sku: Optional[str] = None
    quantity_returned: int
    primary_reason: Optional[str] = None
    disposition: Optional[str] = None
    ordered_units: Optional[int] = None
    return_rate: Optional[float] = None


class ReturnsAnalyticsResponse(BaseModel):
    """Returns analytics payload."""
    summary: ReturnsSummary
    return_rate_over_time: List[ReturnsTrendPoint]
    reason_breakdown: List[ReturnReasonBreakdown]
    top_asins_by_returns: List[ReturnAsinMetric]
    top_asins_by_return_rate: List[ReturnAsinMetric]


class ComparisonPeriod(BaseModel):
    """Date range used in period comparison."""
    start: date
    end: date


class ComparisonMetric(BaseModel):
    """Single metric in a period-over-period comparison."""
    metric_name: str
    label: str
    current_value: Optional[float] = None
    previous_value: Optional[float] = None
    change_percent: Optional[float] = None
    trend: str = "stable"
    format: str = "number"
    is_available: bool = True
    unavailable_reason: Optional[str] = None
    current_coverage: Literal["full", "partial", "none"] | None = None
    previous_coverage: Literal["full", "partial", "none"] | None = None
    current_missing_marketplaces: list[str] = Field(default_factory=list)
    previous_missing_marketplaces: list[str] = Field(default_factory=list)


class ComparisonDailyPoint(BaseModel):
    """Aligned daily revenue point across two comparison periods."""
    day_offset: int
    period_1_date: Optional[date] = None
    period_1_revenue: Optional[float] = None
    period_2_date: Optional[date] = None
    period_2_revenue: Optional[float] = None


class ComparisonResponse(BaseModel):
    currency: str | None = None
    """Period-over-period comparison response."""
    preset: Optional[str] = None
    category: Optional[str] = None
    brand: Optional[str] = None
    period_1: ComparisonPeriod
    period_2: ComparisonPeriod
    metrics: List[ComparisonMetric]
    daily_series: Optional[List[ComparisonDailyPoint]] = None


class AdsVsOrganicTimeSeriesPoint(BaseModel):
    """Single ads vs organic time-series row."""
    date: date
    total_sales: float | None
    ad_sales: float | None
    ad_spend: float | None
    organic_sales: float | None
    ad_share_pct: float | None
    organic_share_pct: float | None


class AdsVsOrganicMetric(MetricValue):
    value: float | None
    previous_value: float | None
    change_percent: float | None


class AdsVsOrganicSummary(BaseModel):
    """Summary KPI block for ads vs organic analysis."""
    total_sales: AdsVsOrganicMetric
    ad_sales: AdsVsOrganicMetric
    ad_spend: AdsVsOrganicMetric
    organic_sales: AdsVsOrganicMetric
    ad_share_pct: AdsVsOrganicMetric
    organic_share_pct: AdsVsOrganicMetric
    acos: AdsVsOrganicMetric | None = None
    tacos: AdsVsOrganicMetric | None = None
    roas: AdsVsOrganicMetric | None = None
    period_start: date
    period_end: date
    previous_period_start: Optional[date] = None
    previous_period_end: Optional[date] = None


class AdsVsOrganicAsinBreakdownItem(BaseModel):
    """Sales breakdown by ASIN for the selected period."""
    asin: str
    title: Optional[str] = None
    total_sales: float
    sales_share_pct: float


class AdsVsOrganicResponse(BaseModel):
    """Ads vs organic analytics response."""
    currency: str | None = None
    currencies: list[str] = Field(default_factory=list)
    summary: AdsVsOrganicSummary
    comparable_days: int = 0
    comparable_from: date | None = None
    comparable_to: date | None = None
    comparable_summary: AdsVsOrganicSummary | None = None
    time_series: List[AdsVsOrganicTimeSeriesPoint]
    asin_breakdown: Optional[List[AdsVsOrganicAsinBreakdownItem]] = None
    breakdown_notes: List[str] = Field(default_factory=list)
    group_by: str = "day"
    granularity: str = "unknown"
    asin: Optional[str] = None
    attribution_notes: List[str] = Field(default_factory=list)
    ads_data_from: Optional[date] = None
    ads_data_until: Optional[date] = None
    ads_coverage: Literal["none", "partial", "full"] = "none"
    previous_ads_coverage: Literal["none", "partial", "full"] = "none"
    retail_coverage: Literal["none", "partial", "full"] = "none"
    previous_retail_coverage: Literal["none", "partial", "full"] = "none"
    required_account_days: int = 0
    retail_account_days: int = 0
    previous_retail_account_days: int = 0


class ProductPerformance(BaseModel):
    """Product performance metrics."""
    asin: str
    title: Optional[str]
    sku: Optional[str]
    historical_sku: bool = False
    total_units: int
    estimated_units: int = 0
    estimated_revenue: Decimal | None = None
    total_revenue: Decimal | None
    total_orders: Optional[int] = Field(description="Seller order lines (totalOrderItems).")
    avg_price: Optional[Decimal]
    current_bsr: Optional[int]
    bsr_change: Optional[int]
    revenue_share: float | None
    ad_spend: float | None = None
    ad_sales: float | None = None
    ad_orders: int | None = None
    acos: Optional[float] = None
    roas: Optional[float] = None
    # Catalog + market enrichment (snapshot warehouses; None when not ingested).
    rating: Optional[float] = None
    review_count: Optional[int] = None
    buy_box_owned: Optional[bool] = None
    buy_box_price: Optional[float] = None
    # Amazon-computed actuals over the period (Data Kiosk economics)…
    amazon_fees: Optional[float] = None
    net_proceeds: Optional[float] = None
    net_margin_pct: Optional[float] = None
    # …falling back to a fee estimate at the current price when absent.
    estimated_fees: Optional[float] = None
    margin_source: Optional[str] = None


class ProductSearchTerm(BaseModel):
    account_id: UUID
    is_active: bool
    marketplace_country: str
    week_start: date
    week_end: date
    department: str
    search_term: str
    search_frequency_rank: int | None
    asin: str
    rank: int | None
    click_share: float | None = Field(ge=0, le=100, description="Percentage of clicks on this ASIN")
    conversion_share: float | None = Field(ge=0, le=100, description="Percentage of conversions on this ASIN")


class ProductSearchTerms(BaseModel):
    items: list[ProductSearchTerm]
    total: int


class TopPerformers(BaseModel):
    """Top performing products."""
    currency: str | None = None
    by_revenue: List[ProductPerformance]
    by_units: List[ProductPerformance]
    by_growth: List[ProductPerformance]


class VendorListingSelection(BaseModel, extra="forbid"):
    account_id: UUID
    asins: list[Annotated[str, Field(pattern=ASIN_PATTERN)]] = Field(min_length=1, max_length=200)


class VendorListingIdentifiers(BaseModel):
    identifiers: dict[str, str]


class PaginatedProductPerformance(BaseModel):
    """Paginated product performance for the full catalog table."""
    currency: str | None = None
    items: List[ProductPerformance]
    total: int
    offset: int
    limit: int
    ads_coverage: Literal["full", "partial", "none"] = "none"
    catalog_total: int = 0
    sold_asin_count: int | None = Field(None, description="ASINs with positive total units across all matching pages.")
    vendor_only: bool = False
    vendor_po_available: bool = False
    vendor_listings_available: bool = False
    reported_seller_days: int = 0
    expected_seller_days: int = 0
    last_seller_report_date: Optional[date] = None
    exact_seller_accounts: int = 0
    seller_snapshot_at: Optional[datetime] = None


class CompetitorAnalysis(BaseModel):
    """Competitor analysis data."""
    competitor_asin: str
    competitor_title: Optional[str]
    competitor_brand: Optional[str]
    competitor_price: Optional[Decimal]
    competitor_bsr: Optional[int]
    competitor_reviews: Optional[int]
    competitor_rating: Optional[Decimal]
    price_difference: Optional[Decimal]
    bsr_difference: Optional[int]
    reviews_difference: Optional[int]


class ForecastPrediction(BaseModel):
    """Single forecast prediction."""
    date: date
    predicted_value: float
    lower_bound: float
    upper_bound: float


class ForecastHistoricalPoint(BaseModel):
    """Single historical data point for chart context."""
    date: date
    value: float


class ForecastProductOption(BaseModel):
    """ASIN option for the forecast generator.

    The UI uses ``is_eligible`` and ``ineligible_reason`` to render
    disabled options with an actionable explanation instead of silently
    hiding ASINs that lack enough history.
    """
    asin: str
    title: Optional[str] = None
    history_days: int
    last_sale_date: Optional[date] = None
    is_eligible: bool = True
    ineligible_reason: Optional[str] = None


class ForecastResponse(BaseModel):
    """Forecast response."""
    # Keep the existing public model_used field while protecting Pydantic methods.
    model_config = {"protected_namespaces": ("model_validate", "model_dump")}

    id: str
    account_id: str
    asin: Optional[str]
    forecast_type: str
    generated_at: str
    horizon_days: int
    model_used: str
    confidence_interval: float
    predictions: List[ForecastPrediction]
    historical_data: List[ForecastHistoricalPoint] = Field(default_factory=list)
    mape: Optional[float]
    rmse: Optional[float]
    confidence_level: Optional[str] = None
    data_quality_notes: Optional[List[str]] = None


class AdvertisingRecommendation(BaseModel):
    """A single advertising recommendation.

    ``code`` is a stable identifier the frontend localizes; ``message`` is the
    English fallback rendered when no translation exists.
    """
    code: str
    message: str


class AdvertisingInsights(BaseModel):
    """Advertising performance insights."""
    coverage: Literal["none", "partial", "full"] = "none"
    currency: str | None = None
    currencies: list[str] = Field(default_factory=list)
    total_spend: Decimal | None
    total_sales: Decimal | None
    total_orders: int | None = None
    total_impressions: int
    total_clicks: int
    overall_roas: Decimal | None
    overall_acos: Decimal | None
    overall_ctr: Decimal | None
    campaigns: List[Dict[str, Any]] = Field(default_factory=list)
    top_campaigns: List[Dict[str, Any]]
    underperforming_campaigns: List[Dict[str, Any]]
    recommendations: List[AdvertisingRecommendation]
    ads_data_from: Optional[date] = None
    ads_data_until: Optional[date] = None


class CampaignMetrics(BaseModel):
    impressions: int
    clicks: int
    spend: Decimal
    sales: Decimal | None
    units: int | None
    orders: int | None
    ctr: Decimal | None
    cpc: Decimal | None
    acos: Decimal | None
    roas: Decimal | None
    conversion_rate: Decimal | None


class CampaignDay(CampaignMetrics):
    date: date


class CampaignProductSelection(BaseModel, extra="forbid"):
    asin: str = Field(pattern=r"^[A-Za-z0-9]{1,20}$")


class CampaignKeywordSelection(BaseModel, extra="forbid"):
    keyword: str = Field(min_length=1, max_length=1024, pattern=r"^[^\x00]+$")
    match_type: Literal["BROAD", "EXACT", "PHRASE"]


class CampaignProduct(CampaignMetrics):
    asin: str
    observed_days: int


class CampaignKeyword(CampaignMetrics):
    keyword: str
    match_type: str
    observed_days: int


class CampaignSearchTerm(BaseModel):
    term: str
    clicks: int
    spend: Decimal
    sales: Decimal
    orders: int


class CampaignSearchReport(BaseModel):
    status: Literal["pending", "ready", "unavailable", "expired", "busy"]
    items: list[CampaignSearchTerm] = Field(default_factory=list)
    total: int = 0
    currency: str | None = None


class CampaignDetail(BaseModel):
    account_id: UUID
    campaign_id: str
    campaign_name: str | None
    campaign_type: str | None
    state: str | None
    marketplace_country: str
    currency: str
    start_date: date
    end_date: date
    attribution_window_days: int | None = None
    totals: CampaignMetrics | None
    supported_breakdowns: list[Literal["products", "keywords"]]
    daily: list[CampaignDay]
    products: list[CampaignProduct]
    keywords: list[CampaignKeyword]


class ProductTrendRecommendation(BaseModel):
    """Actionable recommendation for trend insights."""
    priority: str
    action: str
    rationale: str
    expected_impact: str


class ProductTrendInsights(BaseModel):
    """Structured insight block for trends."""
    summary: str
    key_trends: List[str]
    risks: List[str]
    opportunities: List[str]
    recommendations: List[ProductTrendRecommendation]


class ProductTrendTimeseriesPoint(BaseModel):
    """Sparkline-friendly recent sales point."""
    date: date
    revenue: float
    units: int


class ProductTrendItem(BaseModel):
    """Single product trend record."""
    asin: str
    observed_window_days: int = 0
    currency: Optional[str] = None
    account_id: Optional[UUID] = None
    title: Optional[str] = None
    category: Optional[str] = None
    trend_class: str
    trend_score: float
    direction: str
    strength: str
    sales_delta_percent: float
    current_revenue: float
    previous_revenue: float
    current_units: int
    previous_units: int
    revenue_change_percent: float
    units_change_percent: float
    current_bsr: Optional[int] = None
    previous_bsr: Optional[int] = None
    bsr_change_percent: Optional[float] = None
    bsr_position_change: Optional[int] = None
    current_inventory: Optional[int] = None
    previous_inventory: Optional[int] = None
    inventory_days_of_cover: Optional[float] = None
    review_velocity_change_percent: Optional[float] = None
    ad_spend: float = 0.0
    ad_sales: float | None = 0.0
    acos: Optional[float] = None
    roas: Optional[float] = None
    supporting_signals: List[str] = Field(default_factory=list)
    recent_sales: List[ProductTrendTimeseriesPoint] = Field(default_factory=list)
    data_quality: str
    reason_tags: List[str]


class ProductTrendClassCounts(BaseModel):
    """Counts per trend class."""
    rising_fast: int = 0
    rising: int = 0
    stable: int = 0
    declining: int = 0
    declining_fast: int = 0


class ProductTrendSummary(BaseModel):
    """Aggregate summary for product trends."""
    eligible_products: int
    incomplete_products: int = 0
    mixed_currency_products: int = 0
    rising_count: int
    declining_count: int
    stable_count: int
    average_trend_score: float
    trend_class_counts: ProductTrendClassCounts
    strongest_riser: Optional[ProductTrendItem] = None
    strongest_decliner: Optional[ProductTrendItem] = None


class ProductTrendsResponse(BaseModel):
    """Product trends response."""
    summary: ProductTrendSummary
    comparison_window_days: int
    rising_products: List[ProductTrendItem]
    declining_products: List[ProductTrendItem]
    products: List[ProductTrendItem]
    insights: ProductTrendInsights
    generated_with_ai: bool
    ai_available: bool


class ProductTrendInsightsResponse(BaseModel):
    """Insights block for product trends, fetched separately from the data.

    The deterministic trends response returns immediately; the (slower) AI
    narrative is loaded through its own request so it never blocks the table.
    """
    insights: ProductTrendInsights
    generated_with_ai: bool
    ai_available: bool


class TodayMetricsResponse(BaseModel):
    """Near-real-time "today so far" metrics from the orders warehouse.

    Sourced from the Orders API (minutes of latency), not the Sales & Traffic
    report (~24h latency). Vendor accounts are excluded — purchase orders are
    not consumer sales. Yesterday values cover the same time-of-day window for
    a like-for-like comparison.
    """
    as_of: str
    revenue: float | None = None
    units: int = 0
    orders: int = 0
    currency: Optional[str] = None
    last_order_at: Optional[str] = None
    yesterday_revenue: float | None = None
    yesterday_units: int = 0
    yesterday_orders: int = 0


class ProfitabilityTotals(BaseModel):
    revenue: float = 0
    units: int = 0
    fees: float = 0
    ads_spend: float = 0
    net_proceeds: float = 0
    margin_pct: Optional[float] = None


class ProfitabilityProduct(ProfitabilityTotals):
    asin: str
    title: Optional[str] = None


class ProfitabilityResponse(BaseModel):
    """Per-ASIN margin from the Data Kiosk economics dataset."""
    start_date: date
    end_date: date
    currency: Optional[str] = None
    has_data: bool = False
    totals: ProfitabilityTotals
    products: List[ProfitabilityProduct]
