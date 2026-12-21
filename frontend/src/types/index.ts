// User types
export interface User {
  id: string
  email: string
  full_name: string | null
  is_active: boolean
  is_superuser: boolean
  created_at: string
}

export interface Organization {
  id: string
  name: string
  slug: string
  timezone: string
  created_at: string
}

export interface AuthTokens {
  access_token: string
  refresh_token: string
  token_type: string
}

// Amazon Account types
export type AccountType = 'seller' | 'vendor'
export type SyncStatus = 'pending' | 'syncing' | 'success' | 'error'

// Brand Pulse
export interface PulsePeriod {
  retail_complete?: boolean
  previous_retail_complete?: boolean
  products_comparable?: boolean
  start: string
  end: string
  previous_start: string
  previous_end: string
  window_days: number
  cadence: string
  awaiting_data: boolean
}
export interface PulsePeriodMetrics {
  revenue: number
  units: number
  orders: number
  average_order_value: number
  active_asins: number
}
export interface PulseMetricChange {
  absolute: number
  percent: number
  trend: 'up' | 'down' | 'stable'
}
export interface PulseOverview {
  current: PulsePeriodMetrics
  previous: PulsePeriodMetrics
  changes: Record<string, PulseMetricChange>
}
export interface PulseAsin {
  asin: string
  title: string | null
  revenue: number
  previous_revenue: number
  change_percent: number | null
}
export interface PulseDecliningAsin extends PulseAsin {
  trend_class: 'declining' | 'declining_fast'
}
export interface PulseAds {
  coverage?: 'full' | 'partial' | 'none'
  is_available: boolean
  unavailable_reason?: string | null
  spend?: number | null
  ad_sales?: number | null
  acos?: number | null
  tacos?: number | null
  roas?: number | null
  attribution_window?: string | null
}
export interface PulseRecommendation {
  title: string
  priority: 'high' | 'medium' | 'low'
  confidence: 'high' | 'medium' | 'low'
  source: string
  evidence: string
  rationale?: string | null
}
export interface BrandPulseResponse {
  currency?: string | null
  period: PulsePeriod
  overview: PulseOverview
  top_asins: PulseAsin[]
  declining_asins: PulseDecliningAsin[]
  ads: PulseAds
  recommendations: PulseRecommendation[]
}

// ── Weekly Brand Intelligence ──
export type BrandIntelligenceStatus = 'pending' | 'generating' | 'completed' | 'failed'

export type BrandIntelligenceSectionKey =
  | 'market_category'
  | 'brand_evolution'
  | 'competitor_activity'
  | 'opportunities'
  | 'risks'
  | 'product_trends'
  | 'strategic_recommendations'

export type BrandIntelligenceConfidence = 'high' | 'medium' | 'low'

export interface BrandIntelligenceKpi {
  label: string
  value: string
  delta_percent: number | null
  trend: 'up' | 'down' | 'flat'
}

export interface BrandIntelligenceItem {
  title: string
  detail: string
  source: string | null
  confidence: BrandIntelligenceConfidence | null
  evidence: string | null
}

export interface BrandIntelligenceSection {
  key: BrandIntelligenceSectionKey
  title: string
  narrative: string
  items: BrandIntelligenceItem[]
  delta: number | null
}

export interface BrandIntelligencePeriod {
  start: string
  end: string
  previous_start: string
  previous_end: string
  week_label: string
  window_days: number
}

export interface BrandIntelligenceExecSummary {
  headline: string
  kpis: BrandIntelligenceKpi[]
}

export interface BrandIntelligenceReport {
  id: string
  account_id: string
  brand_label: string
  period: BrandIntelligencePeriod
  status: BrandIntelligenceStatus
  generated_at: string | null
  model: string | null
  coverage_note: string | null
  exec_summary: BrandIntelligenceExecSummary
  sections: BrandIntelligenceSection[]
}

export interface BrandIntelligenceReportListItem {
  id: string
  account_id: string
  brand_label: string
  period_start: string
  period_end: string
  week_label: string
  status: BrandIntelligenceStatus
  generated_at: string | null
}

export interface BrandIntelligenceGenerateResponse {
  id: string
  status: BrandIntelligenceStatus
}

export interface BrandIntelligenceSchedule {
  account_id: string
  is_enabled: boolean
  day_of_week: number
  timezone: string
}

export interface AmazonAccount {
  ads_refresh?: {
    window_end: string
    completed: number
    expected: number
    pending: number
    missing: string[]
    latest_common_end: string | null
    completed_at: string | null
  } | null
  id: string
  organization_id: string
  account_name: string
  reporting_group?: string | null
  account_type: AccountType
  marketplace_id: string
  marketplace_country: string
  advertising_profile_id: string | null
  is_active: boolean
  last_sync_at: string | null
  sync_status: SyncStatus
  sync_error_message: string | null
  last_sync_started_at?: string | null
  last_sync_succeeded_at?: string | null
  last_sync_failed_at?: string | null
  last_sync_attempt_at?: string | null
  last_sync_heartbeat_at?: string | null
  sync_error_code?: string | null
  sync_error_kind?: string | null
  has_refresh_token: boolean
  has_advertising_refresh_token: boolean
  has_ads_client_credentials?: boolean
  ads_connection_state?: AdsConnectionState
  ads_connection_detail?: string | null
  last_backfill_status?: BackfillStatus | null
  last_backfill_started_at?: string | null
  last_backfill_completed_at?: string | null
  last_backfill_records?: number | null
  last_backfill_windows_skipped?: number | null
  last_backfill_error?: string | null
  last_backfill_range_start?: string | null
  last_backfill_range_end?: string | null
  created_at: string
  updated_at: string
}

export interface VendorReconnectCandidate {
  id: string
  account_id: string
  marketplace_country: string
  marketplace_id: string
  prior_partner_id: string | null
  returned_partner_id: string
  status: 'pending' | 'verified' | 'failed' | 'superseded' | 'activated'
  created_at: string
  expires_at: string
  report_date: string | null
  sales_verified_at: string | null
  inventory_verified_at: string | null
  verified_at: string | null
  activated_at: string | null
  failure_code: string | null
}

export type BackfillStatus = 'running' | 'success' | 'partial' | 'error'

export type AdsConnectionState =
  | 'ok'
  | 'missing_refresh_token'
  | 'missing_profile'
  | 'missing_client_credentials'
  | 'auth_failure'

export interface AdvertisingProfilesRequest {
  refresh_token?: string
  account_id?: string
  marketplace_country?: string
  client_id?: string
  client_secret?: string
}

export interface AdvertisingProfile {
  profile_id: string
  account_name: string | null
  country_code: string | null
  marketplace_id: string | null
  account_type: string | null
  currency: string | null
  timezone: string | null
}

export interface AccountSummary {
  total_accounts: number
  active_accounts: number
  syncing_accounts: number
  error_accounts: number
  accounts: AccountStatus[]
}

export interface AccountStatus {
  id: string
  account_name: string
  marketplace_country: string
  sync_status: SyncStatus
  last_sync_at: string | null
  sync_error_message: string | null
  last_sync_started_at?: string | null
  last_sync_succeeded_at?: string | null
  last_sync_failed_at?: string | null
  last_sync_attempt_at?: string | null
  last_sync_heartbeat_at?: string | null
  sync_error_code?: string | null
  sync_error_kind?: string | null
  total_sales_30d: number | null
  total_units_30d: number | null
  active_asins: number
}

// Analytics types
export interface MetricValue {
  value: number
  previous_value: number | null
  change_percent: number | null
  trend: 'up' | 'down' | 'stable'
  is_available?: boolean
  unavailable_reason?: string | null
}

export interface DashboardKPIs {
  total_revenue: MetricValue
  total_units: MetricValue
  total_orders: MetricValue
  average_order_value: MetricValue
  average_unit_revenue?: number | null
  units_per_reporting_day?: number | null
  return_rate: MetricValue
  total_ad_spend: MetricValue
  roas: MetricValue
  acos: MetricValue
  ctr: MetricValue
  conversion_rate: MetricValue
  active_asins: number
  accounts_synced: number
  period_start: string
  period_end: string
  currency: string | null
  missing_retail_marketplaces?: string[]
  ads_data_from?: string | null
  ads_data_until?: string | null
}

export interface TodayMetrics {
  as_of: string
  revenue: number | null
  units: number
  orders: number
  currency: string | null
  last_order_at: string | null
  yesterday_revenue: number | null
  yesterday_units: number
  yesterday_orders: number
}

export interface TrendDataPoint {
  date: string
  value: number
}

export interface TrendData {
  metric_name: string
  data_points: TrendDataPoint[]
  total: number
  average: number
  min_value: number
  max_value: number
}

export interface ComparisonPeriod {
  start: string
  end: string
}

export interface ComparisonMetric {
  current_coverage?: ReturnCoverage | null
  previous_coverage?: ReturnCoverage | null
  current_missing_marketplaces?: string[]
  previous_missing_marketplaces?: string[]
  metric_name: 'revenue' | 'units' | 'orders' | 'returns' | 'roas' | 'ctr'
  label: string
  current_value: number | null
  previous_value: number | null
  change_percent: number | null
  trend: 'up' | 'down' | 'stable'
  format: 'currency' | 'number' | 'percent' | 'ratio'
  is_available: boolean
  unavailable_reason: string | null
}

export interface ComparisonDailyPoint {
  day_offset: number
  period_1_date: string | null
  period_1_revenue: number | null
  period_2_date: string | null
  period_2_revenue: number | null
}

export interface ComparisonResponse {
  currency?: string | null
  preset: 'mom' | 'qoq' | 'yoy' | null
  category: string | null
  period_1: ComparisonPeriod
  period_2: ComparisonPeriod
  metrics: ComparisonMetric[]
  daily_series: ComparisonDailyPoint[] | null
}

export interface AdsVsOrganicTimeSeriesPoint {
  date: string
  total_sales: number | null
  ad_spend?: number | null
  ad_sales: number | null
  organic_sales: number | null
  ad_share_pct: number | null
  organic_share_pct: number | null
}

export type AdsVsOrganicMetric = Omit<MetricValue, 'value'> & { value: number | null }
export type ReportCoverage = 'none' | 'partial' | 'full'

export interface AdsVsOrganicSummary {
  total_sales: AdsVsOrganicMetric
  ad_spend?: AdsVsOrganicMetric
  ad_sales: AdsVsOrganicMetric
  organic_sales: AdsVsOrganicMetric
  ad_share_pct: AdsVsOrganicMetric
  organic_share_pct: AdsVsOrganicMetric
  tacos?: AdsVsOrganicMetric
  acos?: AdsVsOrganicMetric
  roas?: AdsVsOrganicMetric
  period_start: string
  period_end: string
  previous_period_start: string | null
  previous_period_end: string | null
}

export interface AdsVsOrganicAsinBreakdownItem {
  asin: string
  title: string | null
  total_sales: number
  sales_share_pct: number
}

export interface AdsVsOrganicResponse {
  currency: string | null
  currencies: string[]
  summary: AdsVsOrganicSummary
  comparable_summary?: AdsVsOrganicSummary | null
  comparable_days?: number
  comparable_from?: string | null
  comparable_to?: string | null
  time_series: AdsVsOrganicTimeSeriesPoint[]
  asin_breakdown: AdsVsOrganicAsinBreakdownItem[] | null
  breakdown_notes: string[]
  group_by: 'day' | 'week' | 'month'
  granularity: 'daily' | 'monthly' | 'mixed' | 'unknown'
  asin: string | null
  attribution_notes: string[]
  ads_coverage?: ReportCoverage
  previous_ads_coverage?: ReportCoverage
  retail_coverage?: ReportCoverage
  previous_retail_coverage?: ReportCoverage
  retail_account_days?: number
  required_account_days?: number
  ads_data_from?: string | null
  ads_data_until?: string | null
}

export interface TopPerformerData {
  asin: string
  title: string | null
  total_revenue: string | number | null
  total_units: number
  total_orders: number | null
  ad_spend: number | null
  ad_sales: number | null
  acos: number | null
  roas: number | null
}

export interface TopPerformersResponse {
  currency: string | null
  by_revenue: TopPerformerData[]
  by_units: TopPerformerData[]
  by_growth: TopPerformerData[]
}

export interface PerProductPerformanceItem {
  asin: string
  title: string | null
  sku: string | null
  historical_sku?: boolean
  total_units: number
  estimated_units?: number
  estimated_revenue?: number | string | null
  total_revenue: string | number | null
  total_orders: number | null
  avg_price: string | number | null
  current_bsr: number | null
  bsr_change: number | null
  revenue_share: number | null
  ad_spend: number | null
  ad_sales: number | null
  ad_orders: number | null
  acos: number | null
  roas: number | null
  rating: number | null
  review_count: number | null
  buy_box_owned: boolean | null
  buy_box_price: number | null
  amazon_fees: number | null
  net_proceeds: number | null
  net_margin_pct: number | null
  estimated_fees: number | null
  margin_source: 'amazon_economics' | 'fee_estimate' | null
}

export interface PaginatedProductPerformance {
  ads_coverage?: 'full' | 'partial' | 'none'
  vendor_only?: boolean
  vendor_po_available?: boolean
  vendor_listings_available?: boolean
  currency: string | null
  items: PerProductPerformanceItem[]
  total: number
  offset: number
  limit: number
  catalog_total: number
  sold_asin_count?: number | null
  reported_seller_days?: number
  expected_seller_days?: number
  exact_seller_accounts?: number
  seller_snapshot_at?: string | null
}

export type PerProductSortKey = 'revenue' | 'units' | 'orders' | 'acos' | 'roas' | 'ad_spend'

export interface HourlyOrdersData {
  hour: number
  orders: number | null
  vendor_purchase_orders?: number | null
  coverage?: ReportCoverage
  timezone?: string
}

export type ReturnCoverage = 'none' | 'partial' | 'full'

export interface ReturnsSummary {
  total_returns: number | null
  seller_report_days?: { expected: number; fba: number; mfn: number; both: number; last_fba?: string | null; last_mfn?: string | null } | null
  total_ordered_units: number | null
  coverage?: ReturnCoverage
  missing_marketplaces?: string[]
  sources?: ('seller_returns' | 'vendor_manufacturing' | 'vendor_sourcing' | 'unknown')[]
  denominator_sources?: ('seller_order_items' | 'seller_sales' | 'vendor_shipped')[]
  return_rate: number | null
  return_rate_available: boolean
  top_reason: string | null
  unique_asins: number
}

export interface ReturnsTrendPoint {
  date: string
  returned_units: number
  ordered_units: number | null
  return_rate: number | null
}

export interface ReturnReasonBreakdown {
  reason: string
  quantity: number
  share_percent: number
}

export interface ReturnAsinMetric {
  marketplace_countries?: string[]
  asin: string
  title?: string | null
  sku: string | null
  quantity_returned: number
  primary_reason: string | null
  disposition: string | null
  ordered_units: number | null
  return_rate: number | null
}

export interface ReturnsAnalyticsResponse {
  summary: ReturnsSummary
  return_rate_over_time: ReturnsTrendPoint[]
  reason_breakdown: ReturnReasonBreakdown[]
  top_asins_by_returns: ReturnAsinMetric[]
  top_asins_by_return_rate: ReturnAsinMetric[]
}

export type TrendDirection = 'up' | 'down' | 'stable'
export type TrendStrength = 'weak' | 'moderate' | 'strong'
export type TrendDataQuality = 'high' | 'medium' | 'low'
export type ProductTrendClass = 'rising_fast' | 'rising' | 'stable' | 'declining' | 'declining_fast'

export interface ProductTrendRecommendation {
  priority: 'high' | 'medium' | 'low'
  action: string
  rationale: string
  expected_impact: string
}

export interface ProductTrendInsights {
  summary: string
  key_trends: string[]
  risks: string[]
  opportunities: string[]
  recommendations: ProductTrendRecommendation[]
}

export interface ProductTrendTimeseriesPoint {
  date: string
  revenue: number
  units: number
}

export interface ProductTrendItem {
  observed_window_days?: number
  currency?: string
  asin: string
  account_id: string | null
  title: string | null
  category: string | null
  trend_class: ProductTrendClass
  trend_score: number
  direction: TrendDirection
  strength: TrendStrength
  sales_delta_percent: number
  current_revenue: number
  previous_revenue: number
  current_units: number
  previous_units: number
  revenue_change_percent: number
  units_change_percent: number
  current_bsr: number | null
  previous_bsr: number | null
  bsr_change_percent: number | null
  bsr_position_change: number | null
  current_inventory: number | null
  previous_inventory: number | null
  inventory_days_of_cover: number | null
  review_velocity_change_percent: number | null
  ad_spend: number
  ad_sales: number | null
  acos: number | null
  roas: number | null
  supporting_signals: string[]
  recent_sales: ProductTrendTimeseriesPoint[]
  data_quality: TrendDataQuality
  reason_tags: string[]
}

export interface ProductTrendClassCounts {
  rising_fast: number
  rising: number
  stable: number
  declining: number
  declining_fast: number
}

export interface ProductTrendSummary {
  incomplete_products?: number
  mixed_currency_products?: number
  eligible_products: number
  rising_count: number
  declining_count: number
  stable_count: number
  average_trend_score: number
  trend_class_counts: ProductTrendClassCounts
  strongest_riser: ProductTrendItem | null
  strongest_decliner: ProductTrendItem | null
}

export interface ProductTrendsResponse {
  summary: ProductTrendSummary
  comparison_window_days: number
  rising_products: ProductTrendItem[]
  declining_products: ProductTrendItem[]
  products: ProductTrendItem[]
  insights: ProductTrendInsights
  generated_with_ai: boolean
  ai_available: boolean
}

export interface ProductTrendInsightsResponse {
  insights: ProductTrendInsights
  generated_with_ai: boolean
  ai_available: boolean
}

// Sales data types
export interface SalesData {
  id: number
  account_id: string
  date: string
  asin: string
  sku: string | null
  units_ordered: number | null
  units_ordered_b2b: number | null
  ordered_product_sales: number | null
  ordered_product_sales_b2b: number | null
  total_order_items: number | null
  shipped_revenue?: number | null
  shipped_units?: number | null
  currency: string
}

export interface SalesAggregated {
  shipped_account_days?: number
  reported_account_days?: number
  date: string
  total_units: number | null
  total_sales: number | null
  total_orders: number | null
  currency: string
}

export interface InventoryReportItem {
  unverified_fields?: string[]
  id: number
  account_id: string
  snapshot_date: string
  asin: string
  title: string | null
  sku: string | null
  fnsku: string | null
  afn_fulfillable_quantity: number | null
  afn_inbound_working_quantity: number | null
  afn_inbound_shipped_quantity: number | null
  afn_reserved_quantity: number | null
  afn_total_quantity: number | null
  mfn_fulfillable_quantity: number | null
}

export interface AdvertisingMetricsItem {
  id: number
  account_id: string
  campaign_id: string
  campaign_name: string
  campaign_type: string
  date: string
  impressions: number
  clicks: number
  cost: number | string
  currency: string
  attributed_sales: number | string | null
  attributed_units: number | null
  attributed_orders: number | null
  attributed_sales_7d: number | string | null
  attributed_units_ordered_7d: number | null
  ctr: number | string | null
  cpc: number | string | null
  acos: number | string | null
  roas: number | string | null
}

export interface CampaignInsight {
  currency: string
  account_id: string
  campaign_id: string
  campaign_name: string
  campaign_type: string
  state: string
  spend: number
  sales: number | string | null
  orders: number | null
  impressions: number
  clicks: number
  roas: number | null
  acos: number | null
  ctr: number | null
}

export interface CampaignMetrics {
  impressions: number
  clicks: number
  spend: number | string
  sales: number | string | null
  units: number | null
  orders: number | null
  ctr: number | string | null
  cpc: number | string | null
  roas: number | string | null
  acos: number | string | null
  conversion_rate: number | string | null
}

export interface CampaignSearchReport {
  status: 'pending' | 'ready' | 'busy' | 'unavailable' | 'expired'
  currency: string | null
  total: number
  items: { term: string; clicks: number; spend: string; sales: string; orders: number }[]
}

export interface CampaignDetail {
  account_id: string
  campaign_id: string
  campaign_name: string | null
  campaign_type: string | null
  state: string | null
  marketplace_country: string
  currency: string | null
  start_date: string
  end_date: string
  attribution_window_days?: number | null
  totals: CampaignMetrics | null
  supported_breakdowns?: ('products' | 'keywords')[]
  daily: (CampaignMetrics & { date: string })[]
  products: (CampaignMetrics & { asin: string; observed_days?: number })[]
  keywords: (CampaignMetrics & { keyword: string; match_type: string | null; observed_days?: number })[]
}

export interface AdvertisingRecommendation {
  code: string
  message: string
}

export interface AdvertisingInsights {
  coverage: "none" | "partial" | "full"
  currency: string | null
  currencies: string[]
  total_spend: number | null
  total_sales: number | null
  total_orders: number | null
  total_impressions: number
  total_clicks: number
  overall_roas: number | null
  overall_acos: number | null
  overall_ctr: number | null
  top_campaigns: CampaignInsight[]
  underperforming_campaigns: CampaignInsight[]
  campaigns: CampaignInsight[]
  recommendations: AdvertisingRecommendation[]
  ads_data_from?: string | null
  ads_data_until?: string | null
}

export type ScheduledReportType = 'sales' | 'inventory' | 'advertising' | 'quarterly_review'
export type ScheduledReportFrequency = 'weekly' | 'monthly' | 'quarterly'
export type ScheduledReportFormat = 'excel' | 'pdf' | 'pptx'
export type ScheduledReportRunStatus = 'pending' | 'processing' | 'generated' | 'delivered' | 'failed'

export interface ScheduledReportParameters {
  group_by: 'day' | 'week' | 'month'
  low_stock_only: boolean
  language: 'en' | 'it'
  include_comparison: boolean
}

export interface ScheduledReport {
  id: string
  name: string
  report_types: ScheduledReportType[]
  frequency: ScheduledReportFrequency
  format: ScheduledReportFormat
  timezone: string
  account_ids: string[]
  recipients: string[]
  parameters: ScheduledReportParameters
  schedule_config: Record<string, unknown>
  is_enabled: boolean
  last_run_at: string | null
  last_run_status: string | null
  next_run_at: string | null
  created_at: string
  updated_at: string
}

export interface ScheduledReportRun {
  id: string
  scheduled_report_id: string
  status: ScheduledReportRunStatus
  generation_status: string
  delivery_status: string
  progress_step: string | null
  error_message: string | null
  triggered_at: string
  period_start: string
  period_end: string
  completed_at: string | null
  artifact_filename: string | null
  download_ready: boolean
  recipients: string[]
}

export type GoogleSheetsDataType = 'sales' | 'inventory' | 'advertising' | 'forecasts' | 'analytics'
export type GoogleSheetsFrequency = 'daily' | 'weekly'
export type GoogleSheetsSyncMode = 'overwrite' | 'append'
export type GoogleSheetsSyncStatus = 'pending' | 'running' | 'completed' | 'failed'

export interface GoogleSheetsConnection {
  id: string
  google_email: string
  is_active: boolean
  connected_at: string
  scopes: string[]
}

export interface GoogleSheetsSync {
  id: string
  name: string
  spreadsheet_id: string | null
  spreadsheet_url: string | null
  frequency: GoogleSheetsFrequency
  sync_mode: GoogleSheetsSyncMode
  data_types: GoogleSheetsDataType[]
  account_ids: string[]
  parameters: Record<string, unknown>
  schedule_config: Record<string, unknown>
  timezone: string
  is_enabled: boolean
  last_run_at: string | null
  last_run_status: string | null
  next_run_at: string | null
  created_at: string
  updated_at: string
}

export interface GoogleSheetsSyncRun {
  id: string
  sync_id: string
  status: GoogleSheetsSyncStatus
  progress_step: string | null
  error_message: string | null
  triggered_at: string
  completed_at: string | null
  rows_written: number | null
  spreadsheet_url: string | null
  data_types_snapshot: GoogleSheetsDataType[]
}

// Product types
export interface Product {
  source?: string | null
  id: string
  account_id: string
  account_type?: AccountType | null
  asin: string
  sku: string | null
  title: string | null
  brand: string | null
  category: string | null
  current_price: number | null
  current_bsr: number | null
  review_count: number | null
  rating: number | null
  is_active: boolean
  has_sales_in_period?: boolean | null
}

// Forecast types
export type ForecastConfidenceLevel = 'high' | 'medium' | 'low'

export interface ForecastPrediction {
  date: string
  predicted_value: number
  lower_bound: number
  upper_bound: number
}

export interface ForecastProductOption {
  asin: string
  title: string | null
  history_days: number
  last_sale_date: string | null
  is_eligible?: boolean
  ineligible_reason?: string | null
}

export interface ForecastHistoricalPoint {
  date: string
  value: number
}

export interface Forecast {
  id: string
  account_id: string
  asin: string | null
  forecast_type: string
  generated_at: string
  horizon_days: number
  model_used: string
  confidence_interval: number
  predictions: ForecastPrediction[]
  historical_data: ForecastHistoricalPoint[]
  mape: number | null
  rmse: number | null
  confidence_level?: ForecastConfidenceLevel | null
  data_quality_notes?: string[] | null
}

export interface ForecastExportJob {
  id: string
  forecast_id: string
  status: 'pending' | 'processing' | 'completed' | 'failed'
  progress_step: string | null
  progress_pct: number
  error_message: string | null
  include_insights: boolean
  template: 'clean' | 'corporate' | 'executive'
  language: 'en' | 'it'
  download_ready: boolean
  created_at: string
  completed_at: string | null
}

// Competitor Tracking types
export interface TrackedCompetitor {
  id: string
  asin: string
  marketplace: string
  title: string | null
  brand: string | null
  current_price: number | null
  current_bsr: number | null
  review_count: number | null
  rating: number | null
  is_tracking: boolean
  created_at: string
  last_snapshot_date: string | null
}

export interface CompetitorHistoryPoint {
  date: string
  price: number | null
  bsr: number | null
  review_count: number | null
  rating: number | null
}

export interface CompetitorHistoryResponse {
  competitor_id: string
  asin: string
  points: CompetitorHistoryPoint[]
}

// Market Research types
export interface ProductSnapshot extends MarketSearchResult {
  fetch_errors?: string[] | null
}

export interface MarketSearchResult {
  estimated_monthly_sales?: number | null
  estimated_revenue?: number | null
  bsr_category?: string | null
  asin: string
  title: string | null
  brand: string | null
  category: string | null
  price: number | null
  bsr: number | null
  review_count: number | null
  rating: number | null
  helium10_fields?: string[] | null
  metric_sources?: Record<string, string> | null
  metric_dates?: Record<string, string> | null
  enrichment_status?: string | null
  missing_data?: string[] | null
  price_unreliable?: boolean | null
  price_unavailable_reason?:
    | 'api_no_price'
    | 'pricing_forbidden'
    | 'pricing_unsupported_account_type'
    | 'pricing_throttled'
    | 'pricing_failed'
    | 'price_unreliable'
    | 'invalid_price'
    | null
}

export type CompetitorSnapshot = ProductSnapshot

export interface AIRecommendation {
  area: string
  priority: 'high' | 'medium' | 'low'
  action: string
  expected_impact: string
}

export interface AIAnalysis {
  strengths: string[]
  weaknesses: string[]
  recommendations: AIRecommendation[]
  overall_score: number
  summary: string
}

export interface MarketResearchReport {
  id: string
  organization_id: string
  account_id: string
  source_asin: string
  marketplace: string | null
  language: 'en' | 'it'
  title: string | null
  status: 'pending' | 'processing' | 'completed' | 'failed'
  progress_step: string | null
  progress_pct: number
  error_message: string | null
  product_snapshot: ProductSnapshot | null
  competitor_data: CompetitorSnapshot[] | null
  ai_analysis: AIAnalysis | null
  ai_status: 'ok' | 'unavailable' | 'unconfigured' | null
  created_at: string
  completed_at: string | null
}

export interface MarketResearchListItem {
  id: string
  account_id?: string | null
  title: string | null
  source_asin: string
  status: 'pending' | 'processing' | 'completed' | 'failed'
  language: 'en' | 'it'
  created_at: string
  competitor_count: number
}

export interface ComparisonDimension {
  name: 'price' | 'bsr' | 'reviews' | 'rating'
  client_value: number | null
  competitor_avg: number | null
  competitor_min: number | null
  competitor_max: number | null
  competitor_best: number | null
  competitor_best_name: string | null
  client_rank: number | null
  total_competitors: number
  competitors_with_data?: number
  gap_percent: number | null
}

export interface ComparisonMatrixResponse {
  dimensions: ComparisonDimension[]
  overall_score: number | null
  opportunities: Array<'price' | 'bsr' | 'reviews' | 'rating'>
}

export interface MarketSearchResponse {
  results: MarketSearchResult[]
  total_found: number
  query: string
  search_type: string
  error?: string
  error_code?: string
}

// Brand Analysis Automation types
export type BrandAnalysisStatus =
  | 'pending'
  | 'capability_checking'
  | 'preflight_checking'
  | 'internal_sync_requested'
  | 'syncing_internal_data'
  | 'internal_sync_completed'
  | 'internal_sync_failed'
  | 'collecting_source_data'
  | 'enriching_catalog'
  | 'generating_metrics'
  | 'generating_narrative'
  | 'analyzing'
  | 'generating_pptx'
  | 'completed'
  | 'completed_with_limitations'
  | 'failed'
  | 'waiting_for_user_action'
  | 'cancelling'
  | 'cancelled'
  // Legacy statuses kept for older jobs in the DB:
  | 'configuring_market'
  | 'waiting_for_ready'
  | 'exporting_2025'
  | 'exporting_2024'

// `internal` is the canonical mode (Inthezon SP-API + Market Research).
// The remaining values are kept only for backwards-compatibility with
// older DB rows; the UI no longer exposes them as choices.
export type BrandAnalysisMode =
  | 'internal'
  | 'manual'
  | 'helium10_mt360'
  | 'amazon_sp_api'
  | 'helium10_api'
  | 'helium10'

export type BrandAnalysisErrorCode =
  | 'internal_data_missing'
  | 'brand_not_sold_by_account'
  | 'missing_2024_data'
  | 'missing_2025_data'
  | 'insufficient_yearly_data'
  | 'catalog_enrichment_partial'
  | 'analysis_completed_with_missing_optional_fields'
  | 'connected_account_required'
  | 'manual_upload_required'
  | 'internal_sync_failed'
  | 'capability_missing_permission'

export interface BrandAnalysisColumnValidationReport {
  required_found: string[]
  required_missing: string[]
  optional_found: string[]
  optional_missing: string[]
  detected_mapping: Record<string, string>
  available_columns: string[]
}

export interface BrandAnalysisSourceFile {
  id: string
  year: number
  filename: string
  content_type: string | null
  file_size: number
  row_count: number | null
  columns: string[]
  column_validation?: BrandAnalysisColumnValidationReport | null
  created_at: string
}

export interface BrandAnalysisJob {
  id: string
  organization_id: string
  created_by_id: string | null
  account_id: string | null
  brand_name: string
  language: 'en' | 'it'
  mode: BrandAnalysisMode
  market_type: 'brand' | 'asin'
  market_query: string | null
  asin_list: string[] | null
  status: BrandAnalysisStatus
  progress_step: string | null
  progress_pct: number
  error_message: string | null
  error_code?: BrandAnalysisErrorCode | string | null
  data_source_name?: string | null
  metrics: Record<string, unknown> | null
  metric_provenance?: Record<string, unknown> | null
  capability_matrix?: Record<string, unknown> | null
  data_coverage?: Record<string, unknown> | null
  limitations?: Record<string, unknown> | null
  sync_attempt_count?: number
  last_sync_error?: string | null
  next_retry_at?: string | null
  narrative: Record<string, unknown> | null
  source_files: BrandAnalysisSourceFile[]
  download_ready: boolean
  artifact_filename: string | null
  created_at: string
  updated_at: string | null
  completed_at: string | null
}

export interface BrandAnalysisListItem {
  id: string
  brand_name: string
  language: 'en' | 'it'
  mode: BrandAnalysisMode
  market_type: 'brand' | 'asin'
  status: BrandAnalysisStatus
  progress_step?: string | null
  progress_pct: number
  error_message: string | null
  error_code?: BrandAnalysisErrorCode | string | null
  source_years: number[]
  download_ready: boolean
  created_at: string
  completed_at: string | null
}

// Alert types
export type AlertType = 'low_stock' | 'bsr_drop' | 'price_change' | 'sync_failure' | 'product_trend'
  | 'brand_analysis_ready' | 'brand_analysis_failed' | 'brand_intelligence_ready'
export type AlertSeverity = 'info' | 'warning' | 'critical'
export type AlertStatus = 'all' | 'read' | 'unread'

export interface AlertScope {
  account_ids?: string[]
  severity?: AlertSeverity
  status?: AlertStatus
  type?: AlertType
}

export interface AlertRule {
  id: string
  organization_id: string
  name: string
  alert_type: AlertType
  conditions: Record<string, unknown>
  applies_to_accounts: string[] | null
  applies_to_asins: string[] | null
  notification_channels: string[] | null
  notification_emails: string[] | null
  effective_notification_emails?: string[]
  webhook_url: string | null
  is_enabled: boolean
  last_triggered_at: string | null
  alert_count: number
}

export interface Alert {
  id: string
  rule_id: string
  account_id: string | null
  asin: string | null
  event_kind: string
  dedup_key: string
  message: string
  details: Record<string, unknown>
  severity: AlertSeverity
  is_read: boolean
  triggered_at: string
  last_seen_at: string
  resolved_at: string | null
  notification_status: string
  delivery?: { channel: 'email' | 'webhook'; ordinal: number; status: 'sent' | 'failed' | 'pending' | 'skipped' }[]
  last_notification_attempt_at: string | null
  notification_sent_at: string | null
  notification_error: string | null
  rule_name: string | null
  alert_type: AlertType | null
}

export interface AlertListResponse {
  items: Alert[]
  total: number
  limit: number
  offset: number
  has_more: boolean
}

export interface AlertMutationResponse {
  item: Alert
  unread_count: number
}

export interface AlertBulkMutationResponse {
  updated: number
  unread_count: number
}

export interface AlertSummary {
  unread_count: number
  critical_count: number
  active_rule_count: number
  total_rule_count: number
}

// Organization API Keys
export interface ApiKeysUpdate {
  sp_api_client_id?: string
  sp_api_client_secret?: string
  sp_api_aws_access_key?: string
  sp_api_aws_secret_key?: string
  sp_api_role_arn?: string
  advertising_client_id?: string
  advertising_client_secret?: string
}

export interface ApiKeysResponse {
  sp_api_client_id: string | null
  sp_api_aws_access_key: string | null
  sp_api_role_arn: string | null
  advertising_client_id: string | null
  has_client_secret: boolean
  has_aws_secret_key: boolean
  has_advertising_client_secret: boolean
  /** Days since the secret was saved here — not since Amazon issued it. */
  client_secret_age_days?: number | null
}

// ── Catalogue monitor: listing quality, rules, scan, Amazon access (R1) ──
// Mirrors backend/app/schemas/catalog_monitor.py.

export type QualityState = 'green' | 'yellow' | 'red' | 'grey'

export const QUALITY_STATES: QualityState[] = ['green', 'yellow', 'red', 'grey']

export const QUALITY_RULE_KEYS = [
  'title',
  'item_highlights',
  'bullets',
  'description',
  'images',
  'main_image',
  'video',
  'aplus',
  'backend_keywords',
  'attributes',
  'category',
] as const

export type QualityRuleKey = (typeof QUALITY_RULE_KEYS)[number]

export interface QualityRuleResult {
  key: QualityRuleKey
  state: QualityState
  mandatory: boolean
  code: string
  details: Record<string, unknown>
}

export interface ListingHealth {
  checked_at: string
  buyability_applicable: boolean
  statuses: string[] | null
  statuses_read: boolean
  statuses_observed_at: string | null
  issues: {
    code: string | null
    severity: string | null
    message: string | null
    attributes: string[]
    actions: string[]
    exemption: string | null
  }[] | null
  issues_observed_at: string | null
  issues_read: boolean
}

export interface QualityItem {
  asin: string
  sku?: string | null
  title?: string | null
  main_image_url?: string | null
  state: QualityState
  score: number
  results: QualityRuleResult[]
  listing_health?: ListingHealth | null
}

export interface QualityItemDetail extends QualityItem {
  content?: Record<string, unknown> | null
  main_keyword?: string | null
  main_keyword_source?: string | null
}

export interface QualitySummary {
  green: number
  yellow: number
  red: number
  grey: number
  per_rule: Record<string, Partial<Record<QualityState, number>>>
}

export interface QualityResponse {
  summary: QualitySummary
  items: QualityItem[]
  total: number
  unscanned: number
  page: number
  page_size: number
  last_scan_at: string | null
  active_products?: number
  checked_today?: number
  daily_utc?: string | null
}

export interface QualityQueryParams {
  state?: QualityState
  rule?: QualityRuleKey
  mandatory_only?: boolean
  health_attention_only?: boolean
  search?: string
  page?: number
  page_size?: number
}

export type RuleParamValue = number | string[]

export interface QualityRuleConfig {
  key: QualityRuleKey
  enabled: boolean
  mandatory: boolean
  params: Record<string, RuleParamValue>
}

export interface QualityRuleOverride {
  id?: string
  marketplace_id: string | null
  product_type: string | null
  rule_key: QualityRuleKey
  enabled: boolean
  mandatory: boolean
  params: Record<string, RuleParamValue> | null
  updated_at?: string | null
}

export interface QualityRulesResponse {
  defaults: Record<string, QualityRuleConfig>
  overrides: QualityRuleOverride[]
}

export interface ScanState {
  running: boolean
  started_at: string | null
  finished_at: string | null
  summary: {
    scanned?: number
    total?: number
    listings_read?: number
    aplus_read?: number
    listings_reasons?: Record<string, number>
    aplus_reasons?: Record<string, number>
    failed?: number
    new_versions?: number
    anomalies_opened?: number
    anomalies_resolved?: number
    errors?: string[]
  } | null
}

export type CapabilityKey =
  | 'catalog_items'
  | 'listings_read'
  | 'product_type_definitions'
  | 'aplus'
  | 'feeds'

export const CAPABILITY_KEYS: CapabilityKey[] = [
  'catalog_items',
  'listings_read',
  'product_type_definitions',
  'aplus',
  'feeds',
]

export interface CatalogCapabilities {
  account_id: string
  results: Partial<Record<CapabilityKey, { ok: boolean; error: string | null }>>
  vendor_code: string | null
  checked_at: string
}

// ── Catalogue monitor: content protection, variations, bulk and approvals (R2-R4) ──
// Mirrors backend/app/schemas/catalog_monitor.py.

export type AnomalyKind =
  | 'content_changed'
  | 'catalog_missing'
  | 'child_detached'
  | 'unexpected_child'
  | 'family_broken'
  | 'theme_changed'

export type AnomalyStatus = 'open' | 'acknowledged' | 'restore_requested' | 'resolved'

/** A divergence from the approved content. ``field`` is title|bullets|description|images|aplus|attribute:<name>. */
export interface CatalogAnomaly {
  id: string
  account_id: string
  asin: string
  title: string | null
  kind: AnomalyKind
  field: string
  /** content_changed only: how the field changed, as the backend diff reports it. */
  change: FieldChangeType | null
  status: AnomalyStatus
  baseline_value: unknown
  live_value: unknown
  detected_at: string
  last_seen_at: string
  change_request_id: string | null
  /** Status of the linked restore request (null when none is linked). */
  change_request_status?: ChangeRequestStatus | null
}

export interface RestoreNotice {
  anomaly_id: string
  asin: string
  field: string
  reason: string
}

export type ChangeRequestStatus =
  | 'pending'
  | 'valid'
  | 'invalid'
  | 'approved'
  | 'rejected'
  | 'submitted'
  | 'accepted'
  | 'failed'
  | 'file_only'

export const CHANGE_REQUEST_STATUSES: ChangeRequestStatus[] = [
  'pending',
  'valid',
  'invalid',
  'approved',
  'file_only',
  'submitted',
  'accepted',
  'failed',
  'rejected',
]

export type ChangeKind = 'bulk_update' | 'content_restore' | 'variation_restore' | 'new_item'

/** One Amazon validation or submission issue. */
export interface ChangeIssue {
  code?: string
  message?: string
  severity?: string
  attributeNames?: string[]
}

export interface ChangeRequest {
  id: string
  account_id: string
  batch_id: string
  asin: string | null
  sku: string | null
  kind: ChangeKind
  operation: string
  product_type: string | null
  status: ChangeRequestStatus
  file_only: boolean
  /** Shape depends on ``kind``: see ChangePreview. */
  summary: Record<string, unknown> | null
  validation_issues: ChangeIssue[] | null
  submission_result: Record<string, unknown> | null
  feed_id: string | null
  created_at: string
  approved_at: string | null
  submitted_at: string | null
}

export interface ChangeBatchResponse {
  batch_id: string | null
  requests: ChangeRequest[]
  not_restorable: RestoreNotice[]
  skipped: RestoreNotice[]
}

export interface ChangeActionResponse {
  requests: ChangeRequest[]
  /** request id -> reason (not_found, not_validated, file_only, status_<status>) */
  skipped: Record<string, string>
}

export type FieldChangeType = 'modified' | 'missing' | 'added' | 'reordered'

export interface FieldChange {
  field: string
  change: FieldChangeType
  baseline: unknown
  live: unknown
}

export interface HistoryVersion {
  id: string
  content_hash: string
  first_seen_at: string
  last_seen_at: string
  /** Changes against the next older version; empty for the oldest one. */
  changes: FieldChange[]
}

export interface BaselineStatus {
  asins_with_baseline: number
  asins_total: number
  families: number
}

export type VariationChildState = 'ok' | 'detached' | 'unexpected' | 'unknown'
export type VariationFamilyStatus = 'ok' | 'partial' | 'broken'

export interface VariationFamily {
  parent_asin: string
  variation_theme: string | null
  is_partial: boolean
  status: VariationFamilyStatus
  children: Array<{ asin: string; state: VariationChildState }>
  anomaly_ids: string[]
}

export interface UploadRowError {
  row: number | null
  asin: string | null
  sku: string | null
  message: string
}

export interface BulkUploadResponse {
  batch_id: string | null
  rows: number
  changes: number
  unchanged: number
  keywords_updated: number
  row_errors: UploadRowError[]
  requests: ChangeRequest[]
}

export interface BaselineUploadResponse {
  updated: number
  keywords_updated: number
  row_errors: UploadRowError[]
}

export type BulkUploadMode = 'update' | 'baseline'

export interface FeedFileDownload {
  blob: Blob
  filename: string
  /** Messages in the file. */
  messages: number
  /** Ids from X-Skipped-Requests; null when the header is not readable (cross-origin). */
  skippedIds: string[] | null
}
