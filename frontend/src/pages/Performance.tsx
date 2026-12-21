import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  Cell,
  ComposedChart,
  Line,
  LineChart,
  Pie,
  PieChart,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Legend,
} from 'recharts'
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpDown,
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  Download,
  Loader2,
  Minus,
} from 'lucide-react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { reportingAccounts, selectedProfiles } from '@/lib/reportingAccounts'
import { accountsApi, analyticsApi, catalogApi, reportsApi } from '@/services/api'
import { formatChangePercent, formatCurrency, formatDecimal, formatLocalizedDate, formatNumber, formatTrendPercent } from '@/lib/utils'
import {
  AREA_FILL,
  BAR_H_FILL,
  BAR_V_FILL,
  CHART_PRIMARY,
  CHART_SERIES,
} from '@/lib/chart-theme'
import {
  FilterBar,
  DateRangeFilter,
  AccountFilter,
  GroupByFilter,
  ToggleFilter,
} from '@/components/filters'
import { useFilterStore, getFilterDateRange } from '@/store/filterStore'
import { useTranslation } from '@/i18n'
import { ExportModal } from '@/components/ExportModal'
import { QuarterlyReportCard } from '@/components/QuarterlyReportCard'
import {
  granularityForSelection,
  formatPeriodLabel,
  fillPeriodGaps,
} from '@/lib/granularity'
import { GranularityBadge } from '@/components/GranularityBadge'
import { CampaignLink } from '@/components/CampaignLink'
import { CampaignPrivacyToggle } from '@/components/CampaignPrivacyToggle'
import { ObservedDays, TrendCoverage } from '@/components/analytics/TrendCoverage'
import { QueryError } from '@/components/QueryError'
import ProductTrendBadge from '@/components/analytics/ProductTrendBadge'
import ProductTrendSparkline from '@/components/analytics/ProductTrendSparkline'
import TrendInsightsCard from '@/components/analytics/TrendInsightsCard'
import { PerProductPerformanceTable } from '@/components/analytics/PerProductPerformanceTable'
import { ComparableSales } from '@/components/analytics/ComparableSales'
import { salesComparison } from '@/lib/adMetrics'
import { getProductCodeType } from '@/lib/productCode'
import { SearchTerms } from '@/components/analytics/SearchTerms'
import { PerformanceSummary } from '@/components/analytics/PerformanceSummary'
import { HistoryCoverage } from '@/components/analytics/HistoryCoverage'
import { knownReturnDetail, returnDetails } from '@/lib/returnDetails'
import { ReturnsCoverageNote } from '@/components/analytics/ReturnsCoverageNote'
import { VendorReportPanel } from '@/components/analytics/VendorReportPanel'
import type {
  AdsConnectionState,
  AdsVsOrganicAsinBreakdownItem,
  AdsVsOrganicMetric,
  AdsVsOrganicResponse,
  AdvertisingInsights,
  AmazonAccount,
  HourlyOrdersData,
  InventoryReportItem,
  Product,
  ProductTrendClass,
  ProductTrendItem,
  ReturnsAnalyticsResponse,
  SalesAggregated,
} from '@/types'

type PerformanceTab = 'overview' | 'per-product' | 'returns' | 'ads-vs-organic' | 'search-terms' | 'inventory' | 'vendor-insights' | 'export'

const ALL_ASINS_VALUE = '__all_asins__'
const RETURN_REASON_COLORS = CHART_SERIES
const VENDOR_COLOR = CHART_SERIES[2]

type SalesRow = SalesAggregated & { origin: 'seller' | 'vendor' }

// Map old ?tab= deep-links and origin pages onto the merged tab set.
const vendorAnalyticsEnabled = import.meta.env.VITE_VENDOR_ANALYTICS === 'true'

const TAB_ALIASES: Record<string, PerformanceTab> = {
  overview: 'overview',
  panoramica: 'overview',
  sales: 'overview',
  vendite: 'overview',
  'per-product': 'per-product',
  'per-asin': 'per-product',
  perasin: 'per-product',
  returns: 'returns',
  resi: 'returns',
  'ads-vs-organic': 'ads-vs-organic',
  'search-terms': 'search-terms',
  advertising: 'ads-vs-organic',
  pubblicita: 'ads-vs-organic',
  inventory: 'inventory',
  inventario: 'inventory',
  'vendor-insights': vendorAnalyticsEnabled ? 'vendor-insights' : 'overview',
  export: 'export',
}

function ContextField({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-0.5 font-medium text-foreground">{value}</p>
    </div>
  )
}

function truncateLabel(value: string, maxLength: number): string {
  if (value.length <= maxLength) {
    return value
  }

  return `${value.slice(0, maxLength - 3)}...`
}

function getChartAxisMax(values: number[]): number {
  const maxValue = Math.max(...values, 0)

  if (maxValue <= 0) {
    return 100
  }

  return Math.ceil(maxValue * 1.1)
}

function formatAxisCurrency(value: number, currency = 'EUR'): string {
  const absoluteValue = Math.abs(value)

  if (absoluteValue >= 1000) {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency,
      notation: 'compact',
      maximumFractionDigits: absoluteValue >= 10000 ? 0 : 1,
    })
      .format(value)
      .replace('K', 'k')
  }

  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency,
    maximumFractionDigits: 0,
  }).format(value)
}

function formatPercentValue(value: number): string {
  return `${value.toFixed(1)}%`
}

function formatOptionalPercent(value: number | null | undefined): string {
  if (value == null) {
    return '-'
  }

  return `${value.toFixed(1)}%`
}

function resolveAdsState(account: AmazonAccount): AdsConnectionState {
  if (account.ads_connection_state) return account.ads_connection_state
  if (account.has_ads_client_credentials === false) return 'missing_client_credentials'
  if (!account.has_advertising_refresh_token) return 'missing_refresh_token'
  if (!account.advertising_profile_id) return 'missing_profile'
  return 'ok'
}

function formatTimeBucketLabel(
  value: string,
  groupBy: 'day' | 'week' | 'month',
  language: 'en' | 'it'
): string {
  const locale = language === 'it' ? 'it-IT' : 'en-US'
  const dateValue = new Date(`${value}T00:00:00`)

  if (groupBy === 'month') {
    return dateValue.toLocaleDateString(locale, {
      month: 'short',
      year: 'numeric',
    })
  }

  return dateValue.toLocaleDateString(locale, {
    month: 'short',
    day: 'numeric',
  })
}

function SummaryHighlight({
  label,
  product,
  tone,
}: {
  label: string
  product: ProductTrendItem | null
  tone: 'up' | 'down' | 'stable'
}) {
  const iconClass =
    tone === 'up'
      ? 'text-green-600 dark:text-green-400'
      : tone === 'down'
        ? 'text-red-600 dark:text-red-400'
        : 'text-muted-foreground'
  const Icon = tone === 'up' ? ArrowUpRight : tone === 'down' ? ArrowDownRight : Minus

  return (
    <div className="rounded-lg border p-4">
      <div className="mb-2 flex items-center gap-2">
        <Icon className={`h-4 w-4 ${iconClass}`} />
        <p className="text-sm font-medium">{label}</p>
      </div>
      {product ? (
        <>
          <p className="truncate text-sm font-semibold">{product.title || product.asin}</p>
          <p className="mt-1 text-xs text-muted-foreground">
            {product.asin} · {product.trend_score > 0 ? '+' : ''}{product.trend_score.toFixed(1)}
          </p>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">-</p>
      )}
    </div>
  )
}

function AdsVsOrganicKpiCard({
  label,
  metric,
  formatter,
  comparisonLabel,
  partial = false,
}: {
  label: string
  metric: AdsVsOrganicMetric | undefined
  formatter: (value: number) => string
  comparisonLabel?: string
  partial?: boolean
}) {
  const { t } = useTranslation()
  const trend = metric?.trend || 'stable'
  const Icon = trend === 'up' ? ArrowUpRight : trend === 'down' ? ArrowDownRight : Minus
  const iconClass =
    trend === 'up'
      ? 'text-green-600 dark:text-green-400'
      : trend === 'down'
        ? 'text-red-600 dark:text-red-400'
        : 'text-muted-foreground'

  return (
    <div className="rounded-lg border p-4">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="mt-2 text-2xl font-bold">{metric?.value != null && metric.is_available !== false ? formatter(metric.value) : t('comparison.valueNotAvailable')}</p>
      {partial && metric?.value != null && metric.is_available !== false && (
        <p className="mt-2 text-xs text-muted-foreground">{t('analytics.reportedDatesOnly')}</p>
      )}
      {comparisonLabel && metric?.value != null && metric.is_available !== false && metric.change_percent != null && (
        <div className="mt-3 flex items-center gap-2 text-xs text-muted-foreground">
          <Icon className={`h-3.5 w-3.5 ${iconClass}`} />
          <span>
            {formatChangePercent(metric.change_percent)} {comparisonLabel}
          </span>
        </div>
      )}
    </div>
  )
}

function AsinBreakdownList({
  items,
  onSelectAsin,
}: {
  items: AdsVsOrganicAsinBreakdownItem[]
  onSelectAsin: (asin: string) => void
}) {
  return (
    <div className="space-y-3">
      {items.map((item) => (
        <button
          key={item.asin}
          type="button"
          onClick={() => onSelectAsin(item.asin)}
          className="flex w-full items-center justify-between gap-3 rounded-lg border px-3 py-3 text-left transition-colors hover:bg-accent"
        >
          <div className="min-w-0">
            <p className="truncate text-sm font-medium">{item.title || item.asin}</p>
            <p className="mt-1 font-mono text-xs text-muted-foreground">{item.asin}</p>
          </div>
          <div className="shrink-0 text-right">
            <p className="text-sm font-semibold">{formatCurrency(item.total_sales)}</p>
            <p className="mt-1 text-xs text-muted-foreground">{formatPercentValue(item.sales_share_pct)}</p>
          </div>
        </button>
      ))}
    </div>
  )
}

type TrendSortKey = 'title' | 'sales_delta_percent' | 'trend_score' | 'current_revenue' | 'current_units'
type TrendSortDirection = 'asc' | 'desc'

type SalesSortKey = 'date' | 'total_units' | 'total_sales' | 'total_orders'
type SalesSortDirection = 'asc' | 'desc'
const SALES_PAGE_SIZE = 20
const CAMPAIGN_PAGE_SIZE = 25
const INVENTORY_PAGE_SIZE = 100
const INVENTORY_LIMIT = 10000

function compareSalesRows(
  left: SalesRow,
  right: SalesRow,
  sortKey: SalesSortKey,
  sortDirection: SalesSortDirection
) {
  const modifier = sortDirection === 'asc' ? 1 : -1

  if (sortKey === 'date') {
    return modifier * (left.date.localeCompare(right.date) || left.origin.localeCompare(right.origin))
  }

  if (left[sortKey] == null || right[sortKey] == null) {
    return Number(left[sortKey] == null) - Number(right[sortKey] == null)
  }
  if (sortKey === 'total_sales' && left.currency !== right.currency) {
    return left.currency.localeCompare(right.currency)
  }
  return modifier * (Number(left[sortKey]) - Number(right[sortKey]))
}

function compareTrendProducts(
  left: ProductTrendItem,
  right: ProductTrendItem,
  sortKey: TrendSortKey,
  sortDirection: TrendSortDirection
) {
  const modifier = sortDirection === 'asc' ? 1 : -1

  if (sortKey === 'title') {
    return modifier * (left.title || left.asin).localeCompare(right.title || right.asin)
  }

  return modifier * ((left[sortKey] || 0) - (right[sortKey] || 0))
}

interface TabProps {
  active: boolean
  dateRange: { start: string; end: string }
  accountIds: string[]
}

function useSalesSplit({ active, dateRange, accountIds }: TabProps, asin = ALL_ASINS_VALUE) {
  const { language } = useTranslation()
  const { analyticsGroupBy } = useFilterStore()
  return useQuery<AdsVsOrganicResponse>({
    queryKey: ['ads-vs-organic', dateRange, accountIds, analyticsGroupBy, asin, language],
    queryFn: () => analyticsApi.getAdsVsOrganic({
      date_from: dateRange.start, date_to: dateRange.end, group_by: analyticsGroupBy,
      account_ids: accountIds.length ? accountIds : undefined,
      language, asin: asin === ALL_ASINS_VALUE ? undefined : asin,
    }),
    enabled: active,
  })
}


// ── Panoramica: org sales KPI/trend + analytics overview ─────────────────────

interface PanoramicaTabProps extends TabProps {
  scopedAccountId?: string
  trendAsinFilter: string
  trendClassFilter: ProductTrendClass | 'all'
  setTrendSearchParam: (key: 'asin' | 'trend_class', value: string | null) => void
}

function PanoramicaTab({
  active,
  dateRange,
  accountIds,
  scopedAccountId,
  trendAsinFilter,
  trendClassFilter,
  setTrendSearchParam,
}: PanoramicaTabProps) {
  const { t, language } = useTranslation()
  const { reportsGroupBy } = useFilterStore()
  const [trendSortKey, setTrendSortKey] = useState<TrendSortKey>('sales_delta_percent')
  const [trendSortDirection, setTrendSortDirection] = useState<TrendSortDirection>('desc')
  const [selectedTrendAsin, setSelectedTrendAsin] = useState<string | null>(null)
  const [trendPage, setTrendPage] = useState(0)
  const TREND_PAGE_SIZE = 5
  const [salesSortKey, setSalesSortKey] = useState<SalesSortKey>('date')
  const [salesSortDirection, setSalesSortDirection] = useState<SalesSortDirection>('desc')
  const [salesPage, setSalesPage] = useState(0)

  const { data: allAccounts = [] } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })
  const inScopeAccounts =
    accountIds.length > 0
      ? allAccounts.filter((account) => accountIds.includes(account.id))
      : allAccounts
  const sellerAccountIds = inScopeAccounts
    .filter((account) => account.account_type === 'seller')
    .map((account) => account.id)
  const vendorAccountIds = inScopeAccounts
    .filter((account) => account.account_type === 'vendor')
    .map((account) => account.id)
  const hasSeller = sellerAccountIds.length > 0
  const hasVendor = vendorAccountIds.length > 0
  const isMixed = hasSeller && hasVendor

  // Combined query drives the headline totals. It keeps the org-level aggregation
  // intact, so the KPI cards match Dashboard/exports to the cent.
  const { data: combinedSales, isLoading, isError: salesError, refetch: retrySales } = useQuery<SalesAggregated[]>({
    queryKey: ['sales-aggregated', dateRange, accountIds, reportsGroupBy],
    queryFn: () => reportsApi.getSalesAggregated({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: accountIds.length > 0 ? accountIds : undefined,
      group_by: reportsGroupBy !== 'day' ? reportsGroupBy : undefined,
    }),
    enabled: active,
  })

  const { data: sellerSales, isLoading: sellerSalesLoading, isError: sellerError, refetch: retrySeller } = useQuery<SalesAggregated[]>({
    queryKey: ['sales-aggregated-seller', dateRange, sellerAccountIds, reportsGroupBy],
    queryFn: () => reportsApi.getSalesAggregated({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: sellerAccountIds,
      group_by: reportsGroupBy !== 'day' ? reportsGroupBy : undefined,
    }),
    enabled: active && isMixed && hasSeller,
  })

  const { data: vendorSales, isLoading: vendorSalesLoading, isError: vendorError, refetch: retryVendor } = useQuery<SalesAggregated[]>({
    queryKey: ['sales-aggregated-vendor', dateRange, vendorAccountIds, reportsGroupBy],
    queryFn: () => reportsApi.getSalesAggregated({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: vendorAccountIds,
      group_by: reportsGroupBy !== 'day' ? reportsGroupBy : undefined,
    }),
    enabled: active && isMixed && hasVendor,
  })

  // Prioritize sales and avoid overlapping retries of large product queries.
  const salesReady = active && !!combinedSales && !salesError &&
    (!isMixed || (!!sellerSales && !!vendorSales && !sellerError && !vendorError))
  const { data: topPerformers, isFetching: fetchingTop, isError: topError, refetch: retryTop } = useQuery({
    queryKey: ['top-performers', dateRange, accountIds],
    queryFn: () => analyticsApi.getTopPerformers({
      start_date: dateRange.start,
      end_date: dateRange.end,
      limit: 10,
      account_ids: accountIds.length > 0 ? accountIds : undefined,
    }),
    enabled: salesReady,
    retry: false,
  })

  const salesSplit = useSalesSplit({ active, dateRange, accountIds })
  const { data: ordersByHour, isLoading: hourlyLoading, isError: hourlyError, refetch: retryHourly } = useQuery<HourlyOrdersData[]>({
    queryKey: ['orders-by-hour', dateRange, accountIds],
    queryFn: () => analyticsApi.getOrdersByHour({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: accountIds.length > 0 ? accountIds : undefined,
    }),
    enabled: active,
  })
  const hourlyCoverage = ordersByHour?.[0]?.coverage
  const hasHourlySeller = hasSeller && ordersByHour?.some(row => row.orders != null)
  const hasHourlyVendor = hasVendor && ordersByHour?.some(row => row.vendor_purchase_orders != null)
  const hourlyAvailable = hourlyCoverage !== 'none' && (hasHourlySeller || hasHourlyVendor)
  const timezone = ordersByHour?.[0]?.timezone

  const { data: kpis, isLoading: kpisLoading, isError: kpisError, refetch: retryKpis } = useQuery({
    queryKey: ['dashboard-kpis-analytics', dateRange, accountIds],
    queryFn: () => analyticsApi.getDashboard({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: accountIds.length > 0 ? accountIds : undefined,
    }),
    enabled: active,
  })

  const { data: productTrends, isLoading: productTrendsLoading, isError: trendsError, refetch: retryTrends } = useQuery({
    queryKey: ['product-trends', dateRange, accountIds, trendAsinFilter, trendClassFilter, language],
    queryFn: () => analyticsApi.getProductTrends({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_id: scopedAccountId,
      account_ids: scopedAccountId ? undefined : accountIds.length > 0 ? accountIds : undefined,
      asin: trendAsinFilter || undefined,
      trend_class: trendClassFilter === 'all' ? undefined : trendClassFilter,
      language,
      limit: 100,
    }),
    enabled: salesReady && !fetchingTop,
    retry: false,
  })

  const { data: productTrendInsights, isFetching: productTrendInsightsFetching } = useQuery({
    queryKey: ['product-trend-insights', dateRange, accountIds, trendAsinFilter, trendClassFilter, language],
    queryFn: () => analyticsApi.getProductTrendInsights({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_id: scopedAccountId,
      account_ids: scopedAccountId ? undefined : accountIds.length > 0 ? accountIds : undefined,
      asin: trendAsinFilter || undefined,
      trend_class: trendClassFilter === 'all' ? undefined : trendClassFilter,
      language,
      limit: 100,
    }),
    enabled: salesReady && !fetchingTop && (productTrends?.summary.eligible_products ?? 0) > 0,
    retry: false,
  })

  const handleTrendSort = (sortKey: TrendSortKey) => {
    if (trendSortKey === sortKey) {
      setTrendSortDirection((current) => (current === 'desc' ? 'asc' : 'desc'))
      return
    }

    setTrendSortKey(sortKey)
    setTrendSortDirection(sortKey === 'title' ? 'asc' : 'desc')
  }

  useEffect(() => {
    if (trendAsinFilter) {
      setSelectedTrendAsin(trendAsinFilter)
    }
  }, [trendAsinFilter])

  const trendWindowDays = productTrends?.comparison_window_days ?? 0

  const sortedTrendProducts = useMemo(() => {
    return [...(productTrends?.products || [])].sort((left, right) =>
      compareTrendProducts(left, right, trendSortKey, trendSortDirection)
    )
  }, [productTrends?.products, trendSortDirection, trendSortKey])

  const trendTotalPages = Math.max(1, Math.ceil(sortedTrendProducts.length / TREND_PAGE_SIZE))
  const pagedTrendProducts = useMemo(
    () => sortedTrendProducts.slice(trendPage * TREND_PAGE_SIZE, (trendPage + 1) * TREND_PAGE_SIZE),
    [sortedTrendProducts, trendPage]
  )

  useEffect(() => {
    setTrendPage(0)
  }, [sortedTrendProducts.length, trendAsinFilter, trendClassFilter, trendSortKey, trendSortDirection])

  useEffect(() => {
    if (!sortedTrendProducts.length) {
      setSelectedTrendAsin(null)
      return
    }

    if (selectedTrendAsin && sortedTrendProducts.some((product) => product.asin === selectedTrendAsin)) {
      return
    }

    setSelectedTrendAsin(sortedTrendProducts[0].asin)
  }, [selectedTrendAsin, sortedTrendProducts])

  const selectedTrendProduct = useMemo(
    () => sortedTrendProducts.find((product) => product.asin === selectedTrendAsin) || null,
    [selectedTrendAsin, sortedTrendProducts]
  )

  const overviewLoadingStates = [
    isLoading,
    isMixed && (sellerSalesLoading || vendorSalesLoading),
  ]
  const completedRequests = overviewLoadingStates.filter((loading) => !loading).length
  const loadingProgress = (completedRequests / overviewLoadingStates.length) * 100
  const overviewLoading = overviewLoadingStates.some(Boolean)

  const unavailable = t('comparison.valueNotAvailable')
  const revenueByCurrency = new Map<string, number>()
  for (const row of combinedSales ?? []) {
    if (row.total_sales != null && row.currency) {
      revenueByCurrency.set(row.currency, (revenueByCurrency.get(row.currency) ?? 0) + Number(row.total_sales))
    }
  }
  const totalCount = (key: 'total_units' | 'total_orders') =>
    combinedSales?.length && combinedSales.every((row) => row[key] != null)
      ? formatNumber(combinedSales.reduce((sum, row) => sum + Number(row[key]), 0))
      : unavailable
  const requestedDays = 1 + Math.round((Date.parse(dateRange.end) - Date.parse(dateRange.start)) / 86400000)
  const expectedDays = inScopeAccounts.length * requestedDays
  const vendorOnly = hasVendor && !hasSeller
  const coverageField = vendorOnly ? 'shipped_account_days' : 'reported_account_days'
  const reportedDays = combinedSales?.every((row) => row[coverageField] != null)
    ? combinedSales.reduce((sum, row) => sum + Number(row[coverageField]), 0)
    : undefined
  const partialCoverage = reportedDays != null && reportedDays < expectedDays
  const origin = hasVendor ? 'vendor' : 'seller'
  const salesRows: SalesRow[] = isMixed
    ? [
        ...(sellerSales ?? []).map((row): SalesRow => ({ ...row, origin: 'seller' })),
        ...(vendorSales ?? []).map((row): SalesRow => ({ ...row, origin: 'vendor' })),
      ].sort((a, b) => a.date.localeCompare(b.date) || a.origin.localeCompare(b.origin))
    : (combinedSales ?? []).map((row) => ({ ...row, origin }))

  const showOriginColumn = isMixed

  const sortedSalesRows = useMemo(
    () => [...salesRows].sort((left, right) => compareSalesRows(left, right, salesSortKey, salesSortDirection)),
    [salesRows, salesSortKey, salesSortDirection]
  )
  const salesTotalPages = Math.max(1, Math.ceil(sortedSalesRows.length / SALES_PAGE_SIZE))
  const pagedSalesRows = useMemo(
    () => sortedSalesRows.slice(salesPage * SALES_PAGE_SIZE, (salesPage + 1) * SALES_PAGE_SIZE),
    [sortedSalesRows, salesPage]
  )

  useEffect(() => {
    setSalesPage(0)
  }, [sortedSalesRows.length, salesSortKey, salesSortDirection])

  const handleSalesSort = (sortKey: SalesSortKey) => {
    if (salesSortKey === sortKey) {
      setSalesSortDirection((current) => (current === 'desc' ? 'asc' : 'desc'))
      return
    }

    setSalesSortKey(sortKey)
    setSalesSortDirection('desc')
  }

  const groupByLabel =
    reportsGroupBy === 'week'
      ? t('reports.weeklySales')
      : reportsGroupBy === 'month'
      ? t('reports.monthlySales')
      : t('reports.dailySales')

  const currencies = new Set(salesRows.map((row) => row.currency))
  const chartCurrency = currencies.size === 1 ? [...currencies][0] : undefined
  const chartMetric = chartCurrency ? 'total_sales' : 'total_units'
  const chartMetricLabel = t(chartCurrency ? 'common.revenue' : 'common.units')
  const formatChartValue = (value: number) => chartCurrency ? formatCurrency(value, chartCurrency) : formatNumber(value)
  const sumByDate = (rows: SalesAggregated[] | undefined) => {
    const map = new Map<string, number>()
    for (const row of rows ?? []) {
      if (row[chartMetric] != null) {
        map.set(row.date, (map.get(row.date) ?? 0) + Number(row[chartMetric]))
      }
    }
    return map
  }
  const mixedPoints = (() => {
    const seller = sumByDate(sellerSales)
    const vendor = sumByDate(vendorSales)
    const dates = new Set([...seller.keys(), ...vendor.keys()])
    return Array.from(dates)
      .sort()
      .map((date) => ({ date, seller: seller.get(date), vendor: vendor.get(date) }))
  })()
  const singlePoints = Array.from(sumByDate(salesRows), ([date, value]) => ({ date, value }))
  const singleSeries = fillPeriodGaps<{ date: string; value: number | null }>(
    singlePoints, reportsGroupBy, (date) => ({ date, value: null }),
  )
  const mixedSeries = fillPeriodGaps(mixedPoints, reportsGroupBy, (date) => ({ date, seller: undefined, vendor: undefined }))
  const hasChartData = isMixed ? mixedPoints.length > 0 : singlePoints.length > 0
  const axisLabel = (value: string) =>
    formatPeriodLabel(value, reportsGroupBy, language)
  const compactMetric = new Intl.NumberFormat(language === 'it' ? 'it-IT' : 'en-US', {
    ...(chartCurrency ? { style: 'currency', currency: chartCurrency } as const : {}),
    notation: 'compact',
    maximumFractionDigits: 1,
  })

  const salesTrendDescription = t({
    month: 'reports.trendDescMonthly', week: 'reports.trendDescWeekly', day: 'reports.trendDescDaily',
  }[reportsGroupBy])

  const contextAccounts =
    accountIds.length === 0
      ? t('reports.context.allAccounts')
      : reportingAccounts(allAccounts)
          .filter(option => selectedProfiles(option, accountIds).length)
          .map(option => option.name).join(', ')
  const contextMarketplaces =
    Array.from(new Set(inScopeAccounts.map((account) => account.marketplace_country))).join(', ') || '—'
  const contextType =
    hasSeller && hasVendor
      ? t('reports.type.mixed')
      : hasVendor
      ? t('reports.type.vendor')
      : hasSeller
      ? t('reports.type.seller')
      : '—'
  const contextGranularity = t({ month: 'filter.month', week: 'filter.week', day: 'filter.day' }[reportsGroupBy])

  const topCurrency = topPerformers?.currency
  const topMetric = topCurrency ? 'total_revenue' : 'total_units'
  const topProducts = topCurrency ? topPerformers?.by_revenue : topPerformers?.by_units
  const topProductsChartData = (topProducts || []).slice(0, 5).map((product) => ({
    ...product,
    displayLabel: truncateLabel(product.title || product.asin, 22),
  }))
  const topProductsAxisMax = getChartAxisMax(
    topProductsChartData.map((product) => Number(product[topMetric]) || 0)
  )

  if (salesError || (isMixed && (sellerError || vendorError))) {
    return <QueryError message={t('reports.salesError')} retry={() => {
      if (salesError) void retrySales()
      if (sellerError) void retrySeller()
      if (vendorError) void retryVendor()
    }} />
  }

  if (overviewLoading) {
    return (
      <div className="flex h-96 items-center justify-center">
        <div className="w-full max-w-md rounded-lg border bg-card p-6 shadow-sm">
          <div className="flex items-center justify-center gap-3">
            <Loader2 className="h-8 w-8 animate-spin text-primary" />
            <div className="space-y-1">
              <p className="text-sm font-medium">{t('analytics.title')}</p>
              <p className="text-xs text-muted-foreground">{Math.round(loadingProgress)}% loaded</p>
            </div>
          </div>
          <Progress value={loadingProgress} className="mt-4 h-2" />
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Data context — keeps the team from misreading a client's numbers */}
      <Card>
        <CardContent className="flex flex-wrap gap-x-8 gap-y-3 py-4 text-sm">
          <ContextField label={t('reports.context.accounts')} value={contextAccounts} />
          <ContextField label={t('reports.context.marketplace')} value={contextMarketplaces} />
          <ContextField label={t('reports.context.type')} value={contextType} />
          {hasVendor && <p className="order-last w-full text-xs text-muted-foreground">{t('reports.vendorSalesBasis')}</p>}
          <ContextField label={t('reports.context.granularity')} value={contextGranularity} />
          <ContextField
            label={t('reports.context.period')}
            value={`${formatPeriodLabel(dateRange.start, 'day', language)} – ${formatPeriodLabel(dateRange.end, 'day', language)}`}
          />
        </CardContent>
      </Card>

      {(kpis?.missing_retail_marketplaces?.length ?? 0) > 0 && (
        <Alert>
          <AlertTriangle className="h-4 w-4" />
          <AlertDescription>{t('dashboard.retailPermissions', { countries: kpis?.missing_retail_marketplaces?.join(', ') ?? '' })}</AlertDescription>
        </Alert>
      )}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Card>
          <CardContent className="pt-6">
            <div className="text-2xl font-bold">
              {revenueByCurrency.size ? Array.from(revenueByCurrency).sort(([a], [b]) => a.localeCompare(b)).map(([currency, value]) => (
                <div key={currency}>{formatCurrency(value, currency)}</div>
              )) : unavailable}
            </div>
            <p className="text-sm text-muted-foreground">{t(partialCoverage ? 'reports.partialRevenue' : 'reports.totalRevenue')}</p>
            {partialCoverage && <p className="text-xs text-muted-foreground">{t(vendorOnly ? 'reports.shippedCoverage' : 'reports.retailCoverage', { observed: reportedDays, expected: expectedDays })}</p>}
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-6">
            <div className="text-2xl font-bold">{totalCount('total_units')}</div>
            <p className="text-sm text-muted-foreground">{t('reports.unitsSold')}</p>
          </CardContent>
        </Card>
        {!hasVendor && <Card>
          <CardContent className="pt-6">
            <div className="text-2xl font-bold">{totalCount('total_orders')}</div>
            <p className="text-sm text-muted-foreground">{t('reports.totalOrders')}</p>
          </CardContent>
        </Card>}
      </div>

      {salesSplit.isError ? <QueryError message={t('analytics.revenueSplitError')} retry={salesSplit.refetch} />
        : salesSplit.isLoading ? <p role="status">{t('common.loading')}</p>
        : salesSplit.data && <ComparableSales data={salesSplit.data} requestedDays={requestedDays} />}

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-start justify-between gap-2">
            <CardTitle className="text-base">{t('reports.salesTrend')}</CardTitle>
          </div>
          <CardDescription className="text-xs">{salesTrendDescription} {currencies.size > 1 && t('reports.unitsAcrossCurrencies')}</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="h-[280px]">
            {isLoading ? (
              <div className="flex h-full items-center justify-center">
                <Loader2 className="h-8 w-8 animate-spin text-primary" />
              </div>
            ) : !hasChartData ? (
              <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
                {t('reports.noSalesData')}
              </div>
            ) : isMixed ? (
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={mixedSeries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                  <XAxis dataKey="date" tickFormatter={axisLabel} />
                  <YAxis tickFormatter={(value) => compactMetric.format(value)} />
                  <Tooltip
                    formatter={(value: number) => formatChartValue(value)}
                    labelFormatter={axisLabel}
                  />
                  <Legend />
                  <Bar
                    dataKey="vendor"
                    name={t('reports.type.vendor')}
                    fill={VENDOR_COLOR}
                    fillOpacity={0.85}
                    radius={[4, 4, 0, 0]}
                    maxBarSize={36}
                  />
                  <Area
                    type="monotone"
                    dataKey="seller"
                    name={t('reports.type.seller')}
                    stroke={CHART_PRIMARY}
                    strokeWidth={2}
                    fill={AREA_FILL}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            ) : reportsGroupBy === 'month' ? (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={singleSeries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                  <XAxis dataKey="date" tickFormatter={axisLabel} />
                  <YAxis tickFormatter={(value) => compactMetric.format(value)} />
                  <Tooltip
                    formatter={(value: number) => [formatChartValue(value), chartMetricLabel]}
                    labelFormatter={axisLabel}
                  />
                  <Bar dataKey="value" fill={VENDOR_COLOR} fillOpacity={0.85} radius={[4, 4, 0, 0]} maxBarSize={36} />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={singleSeries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                  <XAxis dataKey="date" tickFormatter={axisLabel} />
                  <YAxis tickFormatter={(value) => compactMetric.format(value)} />
                  <Tooltip
                    formatter={(value: number) => [formatChartValue(value), chartMetricLabel]}
                    labelFormatter={axisLabel}
                  />
                  <Area type="monotone" dataKey="value" stroke={CHART_PRIMARY} strokeWidth={2} fill={AREA_FILL} />
                </AreaChart>
              </ResponsiveContainer>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <div className="flex items-start justify-between gap-2">
            <CardTitle>{groupByLabel}</CardTitle>
          </div>
          <CardDescription>
            {formatPeriodLabel(dateRange.start, 'day', language)} – {formatPeriodLabel(dateRange.end, 'day', language)}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <div className="flex items-center justify-center h-32">
              <Loader2 className="h-8 w-8 animate-spin text-primary" />
            </div>
          ) : sortedSalesRows.length > 0 ? (
            <div className="space-y-3">
              <div className="overflow-x-auto">
                <table className="w-full">
                  <thead>
                    <tr className="border-b">
                      <th className="py-3 px-4 font-medium">
                        <button
                          type="button"
                          onClick={() => handleSalesSort('date')}
                          className="flex items-center gap-1.5 font-medium"
                        >
                          {t('reports.date')}
                          <ArrowUpDown className="h-3.5 w-3.5 text-muted-foreground" />
                        </button>
                      </th>
                      {showOriginColumn && (
                        <th className="text-left py-3 px-4 font-medium">{t('reports.colOrigin')}</th>
                      )}
                      <th className="py-3 px-4 font-medium">
                        <button
                          type="button"
                          onClick={() => handleSalesSort('total_units')}
                          className="ml-auto flex items-center gap-1.5 font-medium"
                        >
                          {t('common.units')}
                          <ArrowUpDown className="h-3.5 w-3.5 text-muted-foreground" />
                        </button>
                      </th>
                      <th className="py-3 px-4 font-medium">
                        <button
                          type="button"
                          onClick={() => handleSalesSort('total_sales')}
                          className="ml-auto flex items-center gap-1.5 font-medium"
                        >
                          {t('common.revenue')}
                          <ArrowUpDown className="h-3.5 w-3.5 text-muted-foreground" />
                        </button>
                      </th>
                      {!hasVendor && <th className="py-3 px-4 font-medium">
                        <button
                          type="button"
                          onClick={() => handleSalesSort('total_orders')}
                          className="ml-auto flex items-center gap-1.5 font-medium"
                        >
                          {t('common.orders')}
                          <ArrowUpDown className="h-3.5 w-3.5 text-muted-foreground" />
                        </button>
                      </th>}
                    </tr>
                  </thead>
                  <tbody>
                    {pagedSalesRows.map((row) => (
                      <tr key={`${row.date}-${row.origin}-${row.currency}`} className="border-b last:border-0">
                        <td className="py-3 px-4">
                          {axisLabel(row.date)}
                        </td>
                        {showOriginColumn && (
                          <td className="py-3 px-4">
                            <Badge variant={row.origin === 'vendor' ? 'secondary' : 'outline'}>
                              {t(row.origin === 'vendor' ? 'reports.type.vendor' : 'reports.type.seller')}
                            </Badge>
                          </td>
                        )}
                        <td className="py-3 px-4 text-right">{row.total_units != null ? formatNumber(Number(row.total_units)) : unavailable}</td>
                        <td className="py-3 px-4 text-right">{row.total_sales != null ? formatCurrency(Number(row.total_sales), row.currency) : unavailable}</td>
                        {!hasVendor && <td className="py-3 px-4 text-right">{row.total_orders != null ? formatNumber(Number(row.total_orders)) : unavailable}</td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {salesTotalPages > 1 && (
                <div className="flex items-center justify-between border-t pt-3 text-sm">
                  <span className="text-muted-foreground">
                    {t('reports.salesRowsShowing', {
                      from: salesPage * SALES_PAGE_SIZE + 1,
                      to: Math.min((salesPage + 1) * SALES_PAGE_SIZE, sortedSalesRows.length),
                      total: sortedSalesRows.length,
                    })}
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setSalesPage((p) => Math.max(0, p - 1))}
                      disabled={salesPage === 0}
                    >
                      <ChevronLeft className="h-4 w-4" />
                    </Button>
                    <span className="tabular-nums">
                      {salesPage + 1} / {salesTotalPages}
                    </span>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setSalesPage((p) => Math.min(salesTotalPages - 1, p + 1))}
                      disabled={salesPage >= salesTotalPages - 1}
                    >
                      <ChevronRight className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="text-center py-8 text-muted-foreground">
              {t('reports.noSalesData')}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t(topCurrency ? 'analytics.topProducts' : 'analytics.topProductsByUnits')}</CardTitle>
          <CardDescription>{t('analytics.topProductsDesc')}</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="h-[300px]">
            {topError ? <QueryError message={t('analytics.summary.topError')} retry={retryTop} />
              : fetchingTop && !topPerformers ? <p role="status">{t('common.loading')}</p>
              : topProductsChartData.length > 0 ? (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart
                  data={topProductsChartData}
                  layout="vertical"
                  margin={{ top: 8, right: 16, bottom: 8, left: 8 }}
                >
                  <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                  <XAxis
                    type="number"
                    domain={[0, topProductsAxisMax]}
                    tickCount={6}
                    axisLine={false}
                    tickLine={false}
                    tickFormatter={(value) => topCurrency ? formatAxisCurrency(Number(value), topCurrency) : formatNumber(Number(value))}
                  />
                  <YAxis
                    type="category"
                    dataKey="displayLabel"
                    width={132}
                    axisLine={false}
                    tickLine={false}
                  />
                  <Tooltip
                    labelFormatter={(_label, payload) => {
                      const product = payload?.[0]?.payload
                      if (!product) {
                        return ''
                      }

                      return product.title ? `${product.title} (${product.asin})` : product.asin
                    }}
                    formatter={(value: number) => [
                      topCurrency ? formatCurrency(Number(value), topCurrency) : formatNumber(Number(value)),
                      t(topCurrency ? 'common.revenue' : 'common.units'),
                    ]}
                  />
                  <Bar
                    dataKey={topMetric}
                    fill={BAR_H_FILL}
                    radius={[0, 4, 4, 0]}
                    maxBarSize={26}
                  />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
                {t('analytics.topProductsDesc')}
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t('analytics.ordersByHour')}</CardTitle>
          <CardDescription>
            {t('analytics.ordersByHourDesc')}{timezone && hourlyAvailable && ' · ' + (timezone === 'marketplace' ? t('analytics.hourly.marketplace') : timezone)}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {hourlyError ? <QueryError message={t('analytics.hourly.error')} retry={retryHourly} />
            : hourlyLoading ? <p role="status">{t('common.loading')}</p>
            : hourlyAvailable ? (
            <div className="space-y-2">
              {hourlyCoverage !== 'full' && <p className="text-sm text-muted-foreground">{t('analytics.hourly.partial')}</p>}
              {isMixed && !hasHourlySeller && <p className="text-sm text-muted-foreground">{t('analytics.hourly.sellerUnavailable')}</p>}
              {isMixed && !hasHourlyVendor && <p className="text-sm text-muted-foreground">{t('analytics.hourly.vendorUnavailable')}</p>}
              {hasHourlyVendor && <p className="text-sm text-muted-foreground">{t('analytics.hourly.vendorNote')}</p>}
              <div className="h-[300px]">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={ordersByHour}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="hour" tickFormatter={(hour) => `${String(hour).padStart(2, '0')}:00`} />
                  <YAxis allowDecimals={false} />
                  <Tooltip
                    labelFormatter={(hour) => `${String(hour).padStart(2, '0')}:00`}
                    formatter={(value: number, name: string) => [formatNumber(value), name]}
                  />
                  <Legend />
                  {hasHourlySeller && <Bar name={t('analytics.hourly.seller')} dataKey="orders" fill={BAR_V_FILL} radius={[4, 4, 0, 0]} maxBarSize={32} />}
                  {hasHourlyVendor && <Bar name={t('analytics.hourly.vendor')} dataKey="vendor_purchase_orders" fill={VENDOR_COLOR} radius={[4, 4, 0, 0]} maxBarSize={32} />}
                </BarChart>
              </ResponsiveContainer>
              </div>
              <details className="rounded-md border">
                <summary className="cursor-pointer px-3 py-2 text-sm font-medium">{t('analytics.hourly.table')}</summary>
                <div className="max-h-80 overflow-auto border-t">
                  <table aria-label={t('analytics.ordersByHour')} className="w-full text-right text-sm tabular-nums">
                    <thead className="sticky top-0 bg-muted">
                      <tr>
                        <th scope="col" className="px-3 py-2 text-left">{t('analytics.hourly.hour')}</th>
                        {hasHourlySeller && <th scope="col" className="px-3 py-2">{t('analytics.hourly.seller')}</th>}
                        {hasHourlyVendor && <th scope="col" className="px-3 py-2">{t('analytics.hourly.vendor')}</th>}
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {ordersByHour?.map(row => (
                        <tr key={row.hour}>
                          <th scope="row" className="px-3 py-1.5 text-left font-normal">{String(row.hour).padStart(2, '0')}:00</th>
                          {hasHourlySeller && <td className="px-3 py-1.5">{row.orders == null ? unavailable : formatNumber(row.orders)}</td>}
                          {hasHourlyVendor && <td className="px-3 py-1.5">{row.vendor_purchase_orders == null ? unavailable : formatNumber(row.vendor_purchase_orders)}</td>}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            </div>
          ) : <p className="text-sm text-muted-foreground">{t(vendorOnly ? 'analytics.hourly.vendorUnavailable' : 'analytics.ordersByHourEmpty')}</p>}
        </CardContent>
      </Card>

      {kpisError ? <QueryError message={t('dashboard.kpiLoadError')} retry={retryKpis} />
        : kpisLoading ? <p role="status">{t('common.loading')}</p>
        : kpis && <PerformanceSummary kpis={kpis} vendor={vendorOnly} mixed={isMixed}
            accounts={inScopeAccounts.length} reportedDays={reportedDays} expectedDays={expectedDays}
            sellerSales={sellerSales} vendorSales={vendorSales} />}

      <Card>
        <CardHeader>
          <div className="flex items-start justify-between gap-3">
            <div>
              <CardTitle>{t('analytics.productTrends')}</CardTitle>
              <CardDescription>{t('analytics.productTrendsDesc')}</CardDescription>
              <TrendCoverage data={productTrends} />
            </div>
            <Badge variant="outline">
              {t('analytics.eligibleProducts', {
                count: trendsError || !productTrends ? '—' : productTrends?.summary?.eligible_products ?? 0,
              })}
            </Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {trendsError ? <QueryError message={t('analytics.trendError')} retry={retryTrends} />
            : productTrendsLoading || (fetchingTop && !productTrends) ? <p role="status">{t('common.loading')}</p>
            : productTrends?.summary?.eligible_products ? (
            <>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-3 xl:grid-cols-6">
                <div className="rounded-lg border p-4">
                  <p className="text-sm text-muted-foreground">{t('analytics.fastRisers')}</p>
                  <p className="mt-2 text-2xl font-bold">
                    {formatNumber(productTrends.summary.trend_class_counts.rising_fast)}
                  </p>
                </div>
                <div className="rounded-lg border p-4">
                  <p className="text-sm text-muted-foreground">{t('analytics.fastDecliners')}</p>
                  <p className="mt-2 text-2xl font-bold">
                    {formatNumber(productTrends.summary.trend_class_counts.declining_fast)}
                  </p>
                </div>
                <div className="rounded-lg border p-4">
                <p className="text-sm text-muted-foreground">{t('analytics.risingProducts')}</p>
                <p className="mt-2 text-2xl font-bold">{formatNumber(productTrends.summary.rising_count)}</p>
                </div>
                <div className="rounded-lg border p-4">
                <p className="text-sm text-muted-foreground">{t('analytics.decliningProducts')}</p>
                <p className="mt-2 text-2xl font-bold">{formatNumber(productTrends.summary.declining_count)}</p>
                </div>
                <div className="rounded-lg border p-4">
                <p className="text-sm text-muted-foreground">{t('analytics.stableProducts')}</p>
                <p className="mt-2 text-2xl font-bold">{formatNumber(productTrends.summary.stable_count)}</p>
                </div>
                <div className="rounded-lg border p-4">
                <p className="text-sm text-muted-foreground">{t('analytics.avgTrendScore')}</p>
                <p className="mt-2 text-2xl font-bold">
                  {productTrends.summary.average_trend_score > 0 ? '+' : ''}
                  {productTrends.summary.average_trend_score.toFixed(1)}
                </p>
                </div>
              </div>

              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                <SummaryHighlight
                  label={t('analytics.strongestRiser')}
                  product={productTrends.summary.strongest_riser}
                  tone="up"
                />
                <SummaryHighlight
                  label={t('analytics.strongestDecliner')}
                  product={productTrends.summary.strongest_decliner}
                  tone="down"
                />
              </div>

              <div className="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_220px_auto]">
                <Input
                  value={trendAsinFilter}
                  onChange={(event) => setTrendSearchParam('asin', event.target.value || null)}
                  placeholder={t('analytics.filterAsinPlaceholder')}
                />
                <Select
                  value={trendClassFilter}
                  onValueChange={(value) => setTrendSearchParam('trend_class', value)}
                >
                  <SelectTrigger>
                    <SelectValue placeholder={t('analytics.trendClassFilter')} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t('analytics.trendClass.all')}</SelectItem>
                    <SelectItem value="rising_fast">{t('analytics.trendClass.rising_fast')}</SelectItem>
                    <SelectItem value="rising">{t('analytics.trendClass.rising')}</SelectItem>
                    <SelectItem value="stable">{t('analytics.trendClass.stable')}</SelectItem>
                    <SelectItem value="declining">{t('analytics.trendClass.declining')}</SelectItem>
                    <SelectItem value="declining_fast">{t('analytics.trendClass.declining_fast')}</SelectItem>
                  </SelectContent>
                </Select>
                <div className="flex items-center justify-end gap-2">
                  {scopedAccountId ? (
                    <Badge variant="outline">{t('analytics.accountScopeApplied')}</Badge>
                  ) : null}
                  {(trendAsinFilter || trendClassFilter !== 'all') ? (
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        setTrendSearchParam('asin', null)
                        setTrendSearchParam('trend_class', null)
                      }}
                    >
                      {t('analytics.clearTrendFilters')}
                    </Button>
                  ) : null}
                </div>
              </div>

              <div className="space-y-4">
                <div className="overflow-hidden rounded-lg border">
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead className="bg-muted/40 text-left">
                        <tr className="border-b">
                          <th className="px-4 py-3">
                            <button
                              type="button"
                              onClick={() => handleTrendSort('title')}
                              className="flex items-center gap-2 font-semibold"
                            >
                              {t('analytics.tableProduct')}
                              <ArrowUpDown className="h-3.5 w-3.5" />
                            </button>
                          </th>
                          <th className="px-4 py-3 font-semibold">{t('analytics.tableTrend')}</th>
                          <th className="px-4 py-3">
                            <button
                              type="button"
                              onClick={() => handleTrendSort('sales_delta_percent')}
                              className="flex items-center gap-2 font-semibold"
                            >
                              {t('analytics.tableSalesDelta', { n: trendWindowDays })}
                              <ArrowUpDown className="h-3.5 w-3.5" />
                            </button>
                          </th>
                          <th className="px-4 py-3">
                            <button
                              type="button"
                              onClick={() => handleTrendSort('trend_score')}
                              className="flex items-center gap-2 font-semibold"
                            >
                              {t('analytics.tableScore')}
                              <ArrowUpDown className="h-3.5 w-3.5" />
                            </button>
                          </th>
                          <th className="px-4 py-3 font-semibold">{t('analytics.tableAdSpend')}</th>
                          <th className="px-4 py-3 font-semibold">{t('analytics.tableSignal')}</th>
                          <th className="px-4 py-3 font-semibold">{t('analytics.tableSparkline')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {pagedTrendProducts.map((product) => (
                          <tr
                            key={product.asin}
                            className="cursor-pointer border-b transition-colors hover:bg-muted/20"
                            onClick={() => setSelectedTrendAsin(product.asin)}
                          >
                            <td className="px-4 py-3">
                              <div className="min-w-[280px] max-w-[640px]">
                                <p className="font-medium" title={product.title || product.asin}>
                                  {product.title || product.asin}
                                </p>
                                <p className="mt-1 font-mono text-xs text-muted-foreground">{product.asin}</p>
                              </div>
                            </td>
                            <td className="px-4 py-3">
                              <ProductTrendBadge trendClass={product.trend_class} />
                              <ObservedDays product={product} />
                            </td>
                            <td className="px-4 py-3 font-semibold">
                              {formatTrendPercent(product.sales_delta_percent)}
                            </td>
                            <td className="px-4 py-3">
                              {product.trend_score > 0 ? '+' : ''}
                              {product.trend_score.toFixed(1)}
                            </td>
                            <td className="px-4 py-3 tabular-nums text-right">
                              {product.ad_spend > 0 ? (
                                <div>
                                  <span className="text-sm">{product.currency ? formatCurrency(product.ad_spend, product.currency) : unavailable}</span>
                                  {product.ad_sales != null && product.ad_sales <= 0 ? (
                                    <p className="text-xs text-destructive mt-0.5">
                                      ACoS {t('reports.acosNoSales')}
                                    </p>
                                  ) : product.acos != null ? (
                                    <p className="text-xs text-muted-foreground mt-0.5">
                                      ACoS {formatDecimal(Number(product.acos), 1)}%
                                    </p>
                                  ) : null}
                                  {product.roas != null && product.ad_sales != null && (
                                    <p className="text-xs text-muted-foreground mt-0.5">
                                      ROAS {formatDecimal(Number(product.roas))}×
                                    </p>
                                  )}
                                </div>
                              ) : (
                                <span className="text-muted-foreground">-</span>
                              )}
                            </td>
                            <td className="px-4 py-3 text-muted-foreground">
                              <div className="max-w-[260px]">
                                {product.supporting_signals[0] || '-'}
                              </div>
                            </td>
                            <td className="px-4 py-3">
                              <div className="w-[140px]">
                                <ProductTrendSparkline
                                  currency={product.currency} data={product.recent_sales}
                                  trendClass={product.trend_class}
                                  metric="revenue"
                                  height={40}
                                />
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {trendTotalPages > 1 && (
                    <div className="flex items-center justify-between border-t px-4 py-3">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setTrendPage((p) => Math.max(0, p - 1))}
                        disabled={trendPage === 0}
                      >
                        <ChevronLeft className="h-4 w-4" />
                      </Button>
                      <span className="text-xs text-muted-foreground">
                        {trendPage + 1} / {trendTotalPages}
                      </span>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setTrendPage((p) => Math.min(trendTotalPages - 1, p + 1))}
                        disabled={trendPage >= trendTotalPages - 1}
                      >
                        <ChevronRight className="h-4 w-4" />
                      </Button>
                    </div>
                  )}
                </div>

                <Card>
                  <CardHeader>
                    <CardTitle>{t('analytics.productDrilldown')}</CardTitle>
                    <CardDescription>{t('analytics.productDrilldownDesc')}</CardDescription>
                  </CardHeader>
                  <CardContent>
                    {selectedTrendProduct ? (
                      <div className="space-y-4">
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0">
                            <p className="truncate text-lg font-semibold">
                              {selectedTrendProduct.title || selectedTrendProduct.asin}
                            </p>
                            <p className="mt-1 font-mono text-xs text-muted-foreground">
                              {selectedTrendProduct.asin}
                            </p>
                          </div>
                          <ProductTrendBadge trendClass={selectedTrendProduct.trend_class} />
                          <ObservedDays product={selectedTrendProduct} />
                        </div>

                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                          <div className="rounded-lg border p-3">
                            <p className="text-xs text-muted-foreground">{t('analytics.tableSalesDelta', { n: trendWindowDays })}</p>
                            <p className="mt-2 text-xl font-semibold">
                              {formatTrendPercent(selectedTrendProduct.sales_delta_percent)}
                            </p>
                          </div>
                          <div className="rounded-lg border p-3">
                            <p className="text-xs text-muted-foreground">{t('analytics.tableScore')}</p>
                            <p className="mt-2 text-xl font-semibold">
                              {selectedTrendProduct.trend_score > 0 ? '+' : ''}
                              {selectedTrendProduct.trend_score.toFixed(1)}
                            </p>
                          </div>
                          <div className="rounded-lg border p-3">
                            <p className="text-xs text-muted-foreground">{t('analytics.current7DaySales', { n: trendWindowDays })}</p>
                            <p className="mt-2 text-xl font-semibold">
                              {selectedTrendProduct.currency ? formatCurrency(selectedTrendProduct.current_revenue, selectedTrendProduct.currency) : unavailable}
                            </p>
                          </div>
                          <div className="rounded-lg border p-3">
                            <p className="text-xs text-muted-foreground">{t('analytics.previous7DaySales', { n: trendWindowDays })}</p>
                            <p className="mt-2 text-xl font-semibold">
                              {selectedTrendProduct.currency ? formatCurrency(selectedTrendProduct.previous_revenue, selectedTrendProduct.currency) : unavailable}
                            </p>
                          </div>
                        </div>

                        <div className="h-36 rounded-lg border p-3">
                          <ProductTrendSparkline
                            currency={selectedTrendProduct.currency} data={selectedTrendProduct.recent_sales}
                            trendClass={selectedTrendProduct.trend_class}
                            metric="revenue"
                            height={120}
                            showTooltip
                          />
                        </div>

                        <div className="space-y-2">
                          <p className="text-sm font-semibold">{t('analytics.supportingSignals')}</p>
                          <div className="space-y-2">
                            {selectedTrendProduct.supporting_signals.map((signal) => (
                              <div key={signal} className="rounded-lg border p-3 text-sm text-muted-foreground">
                                {signal}
                              </div>
                            ))}
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div className="flex min-h-[240px] items-center justify-center text-sm text-muted-foreground">
                        {t('analytics.noTrendData')}
                      </div>
                    )}
                  </CardContent>
                </Card>
              </div>
            </>
          ) : (
            <div className="flex min-h-[160px] items-center justify-center text-sm text-muted-foreground">
              {t('analytics.noTrendData')}
            </div>
          )}
        </CardContent>
      </Card>

      {productTrends && (
        <TrendInsightsCard
          insights={productTrendInsights?.insights ?? productTrends.insights}
          generatedWithAi={productTrendInsights?.generated_with_ai ?? false}
          aiAvailable={productTrendInsights?.ai_available ?? productTrends.ai_available}
          loading={
            productTrends.summary.eligible_products > 0 &&
            !productTrendInsights &&
            productTrendInsightsFetching
          }
        />
      )}
    </div>
  )
}

// ── Resi: returns analysis ───────────────────────────────────────────────────

function ResiTab({ active, dateRange, accountIds }: TabProps) {
  const { t, language } = useTranslation()

  const { data: returnsAnalytics, isLoading: returnsLoading, isError: returnsError, refetch: retryReturns } = useQuery<ReturnsAnalyticsResponse>({
    queryKey: ['returns-analysis', dateRange, accountIds, language],
    queryFn: () => analyticsApi.getReturnsAnalysis({
      language,
      date_from: dateRange.start,
      date_to: dateRange.end,
      account_ids: accountIds.length > 0 ? accountIds : undefined,
      limit: 10,
    }),
    enabled: active,
  })

  const { reasons: returnReasonChartData, topReason, showReason, showDisposition, showRate } = returnDetails(returnsAnalytics)
  const returnAsinChartData = (returnsAnalytics?.top_asins_by_returns || []).slice(0, 8).map((item) => ({
    ...item,
    displayLabel: truncateLabel(item.asin, 16),
  }))
  const returnTrendChartData = (returnsAnalytics?.return_rate_over_time || []).map((point) => ({
    ...point,
    displayDate: formatTimeBucketLabel(point.date, 'day', language),
  }))
  const returnAsinAxisMax = getChartAxisMax(
    returnAsinChartData.map((item) => item.quantity_returned || 0)
  )
  const returnTrendAxisMax = getChartAxisMax(
    returnTrendChartData.map((point) => point.returned_units || 0)
  )
  const showReturnTitle = returnsAnalytics?.top_asins_by_returns?.some(item => item.title)
  const highestReturnRateAsin = returnsAnalytics?.top_asins_by_return_rate?.[0]

  if (returnsError) return <QueryError message={t('reports.returnsError')} retry={retryReturns} />

  if (returnsLoading) {
    return (
      <Card>
        <CardContent className="flex min-h-[320px] items-center justify-center">
          <div className="flex items-center gap-3 text-sm text-muted-foreground">
            <Loader2 className="h-5 w-5 animate-spin" />
            <span>{t('common.loading')}</span>
          </div>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-[repeat(auto-fit,minmax(210px,1fr))]">
        <div className="rounded-lg border p-4">
          <p className="text-sm text-muted-foreground">{t('analytics.returns.totalReturns')}</p>
          <p className="mt-2 text-2xl font-bold">
            {returnsAnalytics?.summary.total_returns == null
              ? t('comparison.valueNotAvailable') : formatNumber(returnsAnalytics.summary.total_returns)}
          </p>
        </div>
        {returnsAnalytics?.summary.return_rate != null && <div className="rounded-lg border p-4">
          <p className="text-sm text-muted-foreground">{t('analytics.returns.overallRate')}</p>
          <p className="mt-2 text-2xl font-bold">
            {formatOptionalPercent(returnsAnalytics.summary.return_rate)}
          </p>
        </div>}
        {topReason && <div className="rounded-lg border p-4">
          <p className="text-sm text-muted-foreground">{t('analytics.returns.topReason')}</p>
          <p className="mt-2 text-2xl font-bold">{topReason}</p>
        </div>}
        {highestReturnRateAsin && <div className="rounded-lg border p-4">
          <p className="text-sm text-muted-foreground">{t('analytics.returns.highestRateAsin')}</p>
          <p className="mt-2 text-2xl font-bold">{highestReturnRateAsin.asin}</p>
          {highestReturnRateAsin.title && <p className="text-sm">{highestReturnRateAsin.title}</p>}
          <p className="mt-1 text-sm text-muted-foreground">{formatOptionalPercent(highestReturnRateAsin.return_rate)}</p>
        </div>}
      </div>

      <ReturnsCoverageNote summary={returnsAnalytics?.summary} />

      {(returnReasonChartData.length > 0 || returnAsinChartData.length > 0) && (
      <div className="grid gap-4 xl:grid-flow-col xl:auto-cols-fr">
        {returnReasonChartData.length > 0 && <Card>
          <CardHeader>
            <CardTitle>{t('analytics.returns.reasonBreakdown')}</CardTitle>
            <CardDescription>{t('analytics.returns.reasonBreakdownDesc')}</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="h-[320px]">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie
                      data={returnReasonChartData}
                      dataKey="quantity"
                      nameKey="reason"
                      innerRadius={68}
                      outerRadius={108}
                      paddingAngle={3}
                      stroke="hsl(var(--card))"
                      strokeWidth={2}
                    >
                      {returnReasonChartData.map((entry, index) => (
                        <Cell
                          key={entry.reason}
                          fill={RETURN_REASON_COLORS[index % RETURN_REASON_COLORS.length]}
                        />
                      ))}
                    </Pie>
                    <Tooltip
                      formatter={(value: number) => [
                        formatNumber(Number(value)),
                        t('analytics.returns.quantityReturned'),
                      ]}
                    />
                    <Legend />
                  </PieChart>
                </ResponsiveContainer>
            </div>
          </CardContent>
        </Card>}

        {returnAsinChartData.length > 0 && <Card>
          <CardHeader>
            <CardTitle>{t('analytics.returns.topReturnedAsins')}</CardTitle>
            <CardDescription>{t('analytics.returns.topReturnedAsinsDesc')}</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="h-[320px]">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={returnAsinChartData}
                    layout="vertical"
                    margin={{ top: 8, right: 16, bottom: 8, left: 8 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis
                      type="number"
                      domain={[0, returnAsinAxisMax]}
                      tickCount={6}
                      axisLine={false}
                      tickLine={false}
                    />
                    <YAxis
                      type="category"
                      dataKey="displayLabel"
                      width={118}
                      axisLine={false}
                      tickLine={false}
                    />
                    <Tooltip
                      labelFormatter={(_label, payload) => payload?.[0]?.payload?.asin || ''}
                      formatter={(value: number) => [
                        formatNumber(Number(value)),
                        t('analytics.returns.quantityReturned'),
                      ]}
                    />
                    <Bar
                      dataKey="quantity_returned"
                      fill={BAR_H_FILL}
                      radius={[0, 4, 4, 0]}
                      maxBarSize={26}
                    />
                  </BarChart>
                </ResponsiveContainer>
            </div>
          </CardContent>
        </Card>}
      </div>
      )}

      {returnTrendChartData.length > 0 && <Card>
        <CardHeader>
          <CardTitle>{t('analytics.returns.trend')}</CardTitle>
          <CardDescription>{t('analytics.returns.trendDesc')}</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="h-[320px]">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart
                  key={`${returnTrendChartData.length}_${returnTrendChartData[0]?.date ?? ''}_${returnTrendChartData[returnTrendChartData.length - 1]?.date ?? ''}`}
                  data={returnTrendChartData}
                  margin={{ top: 8, right: 16, bottom: 8, left: 8 }}
                >
                  <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                  <XAxis dataKey="displayDate" axisLine={false} tickLine={false} />
                  <YAxis
                    domain={[0, returnTrendAxisMax]}
                    tickCount={6}
                    axisLine={false}
                    tickLine={false}
                  />
                  <Tooltip
                    labelFormatter={(_label, payload) => {
                      const point = payload?.[0]?.payload
                      if (!point) {
                        return ''
                      }

                      const rateLabel =
                        point.return_rate != null
                          ? ` · ${formatOptionalPercent(point.return_rate)}`
                          : ''
                      return `${point.displayDate}${rateLabel}`
                    }}
                    formatter={(value: number) => [
                      formatNumber(Number(value)),
                      t('analytics.returns.quantityReturned'),
                    ]}
                  />
                  <Line
                    type="monotone"
                    dataKey="returned_units"
                    stroke={CHART_PRIMARY}
                    strokeWidth={2.5}
                    dot={returnTrendChartData.length === 1}
                    activeDot={{ r: 4 }}
                  />
                </LineChart>
              </ResponsiveContainer>
          </div>
        </CardContent>
      </Card>}

      {!!returnsAnalytics?.top_asins_by_returns?.length && <Card>
        <CardHeader>
          <CardTitle>{t('analytics.returns.detailTitle')}</CardTitle>
          <CardDescription>{t('analytics.returns.detailDesc')}</CardDescription>
        </CardHeader>
        <CardContent>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b">
                    <th className="px-2 py-3 text-left font-medium">{t('reports.asin')}</th>
                    {showReturnTitle && <th className="px-2 py-3 text-left font-medium">{t('reports.product')}</th>}
                    <th className="px-2 py-3 text-right font-medium">{t('analytics.returns.quantityReturned')}</th>
                    {showReason && <th className="px-2 py-3 text-left font-medium">{t('analytics.returns.primaryReason')}</th>}
                    {showDisposition && <th className="px-2 py-3 text-left font-medium">{t('analytics.returns.disposition')}</th>}
                    {showRate && <th className="px-2 py-3 text-right font-medium">{t('analytics.returns.overallRate')}</th>}
                  </tr>
                </thead>
                <tbody>
                  {returnsAnalytics.top_asins_by_returns.map((item) => (
                    <tr key={item.asin} className="border-b last:border-0">
                      <td className="px-2 py-3 align-top">
                        <Link className="font-mono text-primary hover:underline" to={'/analytics/product/' + encodeURIComponent(item.asin)}>
                          {item.asin}
                        </Link>
                        {item.sku && (
                          <div className="text-xs text-muted-foreground">{getProductCodeType(item.sku)} {item.sku}</div>
                        )}
                      </td>
                      {showReturnTitle && <td className="min-w-40 max-w-sm break-words px-2 py-3 align-top">
                        {item.title || '—'}
                      </td>}
                      <td className="px-2 py-3 text-right align-top">
                        {formatNumber(item.quantity_returned)}
                      </td>
                      {showReason && <td className="px-2 py-3 align-top">
                        {knownReturnDetail(item.primary_reason) ?? t('analytics.returns.unavailable')}
                      </td>}
                      {showDisposition && <td className="px-2 py-3 align-top">
                        {knownReturnDetail(item.disposition) ?? t('analytics.returns.unavailable')}
                      </td>}
                      {showRate && <td className="px-2 py-3 text-right align-top">
                        {formatOptionalPercent(item.return_rate)}
                      </td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
        </CardContent>
      </Card>}
    </div>
  )
}

// ── Ads vs Organic: analytics ads-vs-organic + reports advertising table ─────

interface AdsVsOrganicTabProps extends TabProps {
  trendAccountIds: string[]
  selectedAsin: string
  selectedAsinTitle?: string
  setSelectedAsin: (asin: string) => void
}

function AdsVsOrganicTab({
  active,
  dateRange,
  trendAccountIds,
  selectedAsin,
  selectedAsinTitle,
  setSelectedAsin,
}: AdsVsOrganicTabProps) {
  const { t, language } = useTranslation()
  const { analyticsGroupBy } = useFilterStore()
  const [campaignPage, setCampaignPage] = useState(0)
  const { hash } = useLocation()

  const { data: adsVsOrganicData, isLoading: adsVsOrganicLoading, isError: adsVsOrganicError } =
    useSalesSplit({ active, dateRange, accountIds: trendAccountIds }, selectedAsin)

  const { data: accountsList = [] } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
    enabled: active,
  })

  const { data: advertisingData, isLoading: advertisingLoading, isError: advertisingError } = useQuery<AdvertisingInsights>({
    queryKey: ['advertising-insights', dateRange, trendAccountIds, selectedAsin],
    queryFn: () => analyticsApi.getAdvertisingInsights({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: trendAccountIds.length > 0 ? trendAccountIds : undefined,
      asin: selectedAsin === ALL_ASINS_VALUE ? undefined : selectedAsin,
    }),
    enabled: active,
  })
  useEffect(() => {
    if (active && hash === '#campaigns' && !adsVsOrganicLoading && !advertisingLoading) {
      document.getElementById('campaigns')?.scrollIntoView({ block: 'start' })
    }
  }, [active, hash, adsVsOrganicLoading, advertisingLoading])

  const adsScopedAccounts = trendAccountIds.length > 0
    ? accountsList.filter((account) => trendAccountIds.includes(account.id))
    : accountsList
  const showNoAdsBanner =
    adsScopedAccounts.length > 0 &&
    adsScopedAccounts.every((account) => resolveAdsState(account) !== 'ok')

  const currency = adsVsOrganicData?.currency
  const formatSalesAmount = (value: number) => currency ? formatCurrency(value, currency) : '—'
  const adsDataFrom = adsVsOrganicData?.ads_data_from
  const adsDataUntil = adsVsOrganicData?.ads_data_until
  const retail = adsVsOrganicData?.retail_coverage
  const ads = adsVsOrganicData?.ads_coverage
  const hasRetailReports = retail === 'full' || retail === 'partial'
  const hasAdsReports = ads === 'full' || ads === 'partial'
  const { full: fullCoverage, excess, split: hasAdsSplit, separate } = salesComparison(adsVsOrganicData)
  // Partial reports already show the three derived metrics in the card
  // for matching dates. The independent source totals below cannot replace them.
  const matchedDays = !fullCoverage && (adsVsOrganicData?.comparable_days ?? 0) > 0 &&
    !!adsVsOrganicData?.comparable_summary && !!currency && adsVsOrganicData.granularity !== 'mixed' &&
    (adsVsOrganicData.currencies?.length ?? 0) <= 1
  const hasAdsShare = hasAdsSplit && (adsVsOrganicData?.summary.total_sales.value ?? 0) > 0
  const periodLabel = t('analytics.vsPreviousPeriod')
  const adsComparisonLabel = ads === 'full' && adsVsOrganicData?.previous_ads_coverage === 'full' ? periodLabel : undefined
  const retailComparisonLabel = retail === 'full' && adsVsOrganicData?.previous_retail_coverage === 'full' ? periodLabel : undefined
  const splitComparisonLabel = adsComparisonLabel && retailComparisonLabel
  const shareComparisonLabel = (adsVsOrganicData?.summary.total_sales.previous_value ?? 0) > 0
    ? splitComparisonLabel
    : undefined


  const campaignTotals = advertisingData?.campaigns || []
  const lastCampaignPage = Math.max(0, Math.ceil(campaignTotals.length / CAMPAIGN_PAGE_SIZE) - 1)
  const currentCampaignPage = Math.min(campaignPage, lastCampaignPage)
  const campaignOffset = currentCampaignPage * CAMPAIGN_PAGE_SIZE
  const visibleCampaigns = campaignTotals.slice(campaignOffset, campaignOffset + CAMPAIGN_PAGE_SIZE)

  const adsEffectiveGroupBy = adsVsOrganicData?.group_by ?? analyticsGroupBy
  const adsChartData = hasAdsSplit || separate ? (adsVsOrganicData?.time_series || []).flatMap(point => {
    if (point.total_sales == null || point.ad_sales == null || (!separate && point.organic_sales == null)) return []
    return [{
      ...point,
      total_sales: point.total_sales,
      displayDate: formatTimeBucketLabel(point.date, adsEffectiveGroupBy, language),
      chartTotal: separate ? point.ad_sales : point.ad_sales + (point.organic_sales ?? 0),
    }]
  }) : []
  const adsChartAxisMax = getChartAxisMax(
    adsChartData.map((point) => Math.max(point.chartTotal, point.total_sales))
  )

  if (adsVsOrganicLoading) {
    return (
      <Card>
        <CardContent className="flex min-h-[320px] items-center justify-center">
          <div className="flex items-center gap-3 text-sm text-muted-foreground">
            <Loader2 className="h-5 w-5 animate-spin" />
            <span>{t('common.loading')}</span>
          </div>
        </CardContent>
      </Card>
    )
  }

  if (adsVsOrganicError) {
    return (
      <Alert variant="destructive">
        <AlertTriangle className="h-4 w-4" />
        <AlertDescription>{t('advertising.loadError')}</AlertDescription>
      </Alert>
    )
  }

  return (
    <div className="space-y-6">
      {campaignTotals.some(row => row.sales == null || row.orders == null) &&
        <Alert><AlertDescription>{t('analytics.incompleteAttribution')}</AlertDescription></Alert>}
      {showNoAdsBanner && !hasAdsReports && !adsDataFrom && !advertisingData?.campaigns?.length && (
        <Alert variant="warning">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>{t('advertising.noAdsConnectionsTitle')}</AlertTitle>
          <AlertDescription>
            {t('advertising.noAdsConnectionsDesc')}{' '}
            <Link to="/accounts" className="font-medium underline">
              {t('advertising.openAccounts')}
            </Link>
          </AlertDescription>
        </Alert>
      )}
      {adsVsOrganicData && <ComparableSales data={adsVsOrganicData} compact
        requestedDays={1 + Math.round((Date.parse(dateRange.end) - Date.parse(dateRange.start)) / 86400000)} />}
      {adsVsOrganicData && !hasAdsSplit && !excess && (
        <Alert>
          <AlertDescription>
            <p>{t(adsVsOrganicData.granularity === 'mixed' ? 'analytics.commonDays.mixed'
              : adsVsOrganicData.comparable_summary && !fullCoverage ? 'analytics.commonDays.partial'
              : fullCoverage ? 'analytics.splitIncomparable' : 'analytics.splitRequiresReports')}</p>
            {retail !== 'full' && (
              <p>
                {t(`analytics.retailCoverage.${retail || 'unknown'}`)}{' '}
                {adsVsOrganicData.retail_account_days != null && adsVsOrganicData.required_account_days != null &&
                  t('analytics.retailCoverageCount', { observed: adsVsOrganicData.retail_account_days, required: adsVsOrganicData.required_account_days })}
              </p>
            )}
            {ads !== 'full' && <p>{t(`analytics.adsCoverage.${ads || 'unknown'}`)}</p>}
            {ads !== 'full' && selectedAsin === ALL_ASINS_VALUE && adsDataFrom && adsDataUntil &&
              ` ${t('analytics.adsCoverageDates', {
                from: formatLocalizedDate(adsDataFrom, language),
                until: formatLocalizedDate(adsDataUntil, language),
              })}`}
          </AlertDescription>
        </Alert>
      )}
      {(adsVsOrganicData?.currencies?.length ?? 0) > 1 && <Alert><AlertDescription>{t('advertising.mixedCurrency')}</AlertDescription></Alert>}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <AdsVsOrganicKpiCard
          label={t('analytics.totalSales')}
          metric={hasRetailReports ? adsVsOrganicData?.summary.total_sales : undefined}
          formatter={formatSalesAmount}
          comparisonLabel={retailComparisonLabel}
          partial={retail === 'partial'}
        />
        <AdsVsOrganicKpiCard
          label={t('analytics.adSpend')}
          metric={hasAdsReports ? adsVsOrganicData?.summary.ad_spend : undefined}
          formatter={formatSalesAmount}
          comparisonLabel={adsComparisonLabel}
          partial={ads === 'partial'}
        />
        <AdsVsOrganicKpiCard
          label={t('analytics.advertisingSales')}
          metric={hasAdsReports ? adsVsOrganicData?.summary.ad_sales : undefined}
          formatter={formatSalesAmount}
          comparisonLabel={adsComparisonLabel}
          partial={ads === 'partial'}
        />
        {!excess && !matchedDays && <>
          <AdsVsOrganicKpiCard
            label={t('analytics.organicSales')}
            metric={hasAdsSplit ? adsVsOrganicData?.summary.organic_sales : undefined}
            formatter={formatSalesAmount}
            comparisonLabel={splitComparisonLabel}
          />
          <AdsVsOrganicKpiCard
            label={t('analytics.shareFromAds')}
            metric={hasAdsShare ? adsVsOrganicData?.summary.ad_share_pct : undefined}
            formatter={formatPercentValue}
            comparisonLabel={shareComparisonLabel}
          />
          <AdsVsOrganicKpiCard
            label={t('analytics.shareOrganic')}
            metric={hasAdsShare ? adsVsOrganicData?.summary.organic_share_pct : undefined}
            formatter={formatPercentValue}
            comparisonLabel={shareComparisonLabel}
          />
        </>}
      </div>

      {hasAdsReports && selectedAsin !== ALL_ASINS_VALUE && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <p className="font-medium">{t('analytics.productAttribution')}</p>
          {(adsVsOrganicData?.attribution_notes || []).length > 0 && (
            <ul className="mt-2 list-disc pl-5 text-xs">
              {adsVsOrganicData?.attribution_notes.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {(hasAdsSplit || separate) && <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card className={selectedAsin === ALL_ASINS_VALUE ? 'lg:col-span-2' : 'lg:col-span-3'}>
          <CardHeader>
            <CardTitle>{t(separate ? 'analytics.commonDays.sources' : 'analytics.adsVsOrganic')}</CardTitle>
            <CardDescription>
              {selectedAsin !== ALL_ASINS_VALUE
                ? `${selectedAsinTitle || selectedAsin} (${selectedAsin})`
                : t(separate ? 'analytics.commonDays.sourcesDesc' : 'analytics.adsVsOrganicDesc')}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <div className="h-[360px]">
              {adsChartData.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    key={`${adsEffectiveGroupBy}_${adsChartData.length}_${adsChartData[0]?.date ?? ''}`}
                    data={adsChartData}
                    margin={{ top: 8, right: 12, left: 8, bottom: 12 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis
                      dataKey="displayDate"
                      axisLine={false}
                      tickLine={false}
                    />
                    <YAxis
                      domain={[0, adsChartAxisMax]}
                      tickCount={6}
                      axisLine={false}
                      tickLine={false}
                      tickFormatter={(value) => currency ? formatAxisCurrency(Number(value), currency) : "—"}
                    />
                    <Tooltip
                      labelFormatter={(_label, payload) => payload?.[0]?.payload?.displayDate || ''}
                      formatter={(value: number, name: string) => [
                        formatSalesAmount(Number(value)),
                        name,
                      ]}
                    />
                    <Legend />
                    <Bar
                      dataKey="ad_sales"
                      name={t('analytics.advertisingSales')}
                      stackId={separate ? undefined : 'sales'}
                      fill={CHART_SERIES[2]}
                      radius={[0, 0, 0, 0]}
                      maxBarSize={42}
                    />
                    <Bar
                      dataKey={separate ? 'total_sales' : 'organic_sales'}
                      name={t(separate ? 'analytics.totalSales' : 'analytics.organicSales')}
                      stackId={separate ? undefined : 'sales'}
                      fill={CHART_SERIES[1]}
                      radius={[4, 4, 0, 0]}
                      maxBarSize={42}
                    />
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
                  {t('analytics.noAdsVsOrganicData')}
                </div>
              )}
            </div>
          </CardContent>
        </Card>

        {selectedAsin === ALL_ASINS_VALUE &&
          ((adsVsOrganicData?.asin_breakdown?.length || 0) > 0 ? (
            <Card>
              <CardHeader>
                <CardTitle>{t('analytics.topAsinSales')}</CardTitle>
                <CardDescription>{t('analytics.topAsinSalesDesc')}</CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                {(adsVsOrganicData?.breakdown_notes || []).map((note, idx) => (
                  <p key={idx} className="text-xs text-muted-foreground">
                    {note}
                  </p>
                ))}
                <AsinBreakdownList
                  items={(adsVsOrganicData?.asin_breakdown || []).slice(0, 8)}
                  onSelectAsin={setSelectedAsin}
                />
              </CardContent>
            </Card>
          ) : (
            <Card>
              <CardHeader>
                <CardTitle>{t('analytics.topAsinSales')}</CardTitle>
                <CardDescription>{t('analytics.topAsinSalesDesc')}</CardDescription>
              </CardHeader>
              <CardContent className="flex min-h-[220px] items-center justify-center text-sm text-muted-foreground">
                {t('analytics.noAdsVsOrganicData')}
              </CardContent>
            </Card>
          ))}
      </div>}

      <Card id="campaigns" className="scroll-mt-20">
        <CardHeader>
          <CardTitle>{t('reports.advertisingPerformance')}</CardTitle>
          <CardDescription>{t(selectedAsin === ALL_ASINS_VALUE ? 'reports.ppcMetrics' : 'campaign.asinScope')}</CardDescription>
        </CardHeader>
        <CardContent>
          {advertisingLoading ? (
            <div className="flex items-center justify-center h-32">
              <Loader2 className="h-8 w-8 animate-spin text-primary" />
            </div>
          ) : advertisingError ? (
            <div className="text-center py-8 text-sm text-destructive">
              {t('advertising.loadError')}
            </div>
          ) : campaignTotals.length > 0 ? (
            <div className="space-y-3">
              <div className="flex justify-end"><CampaignPrivacyToggle /></div>
              <div className="overflow-x-auto">
                <table className="w-full">
                  <thead>
                    <tr className="border-b">
                      <th className="text-left py-3 px-4 font-medium">{t('reports.campaign')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('reports.spend')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('campaign.sales')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('campaign.orders')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('reports.impressions')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('reports.clicks')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('reports.ctr')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('reports.acos')}</th>
                      <th className="text-right py-3 px-4 font-medium">{t('reports.roas')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleCampaigns.map((campaign) => (
                      <tr key={`${campaign.account_id}/${campaign.campaign_id}`} className="border-b last:border-0">
                        <td className="py-3 px-4">
                          <CampaignLink accountId={campaign.account_id} campaignId={campaign.campaign_id} name={campaign.campaign_name} dateRange={dateRange} />
                        </td>
                        <td className="py-3 px-4 text-right">{formatCurrency(Number(campaign.spend), campaign.currency)}</td>
                        <td className="py-3 px-4 text-right">{campaign.sales == null ? '—' : formatCurrency(Number(campaign.sales), campaign.currency)}</td>
                        <td className="py-3 px-4 text-right">{campaign.orders == null ? '—' : formatNumber(campaign.orders)}</td>
                        <td className="py-3 px-4 text-right">{formatNumber(campaign.impressions)}</td>
                        <td className="py-3 px-4 text-right">{formatNumber(campaign.clicks)}</td>
                        <td className="py-3 px-4 text-right">
                          {campaign.ctr != null && campaign.impressions > 0
                            ? formatDecimal(Number(campaign.ctr)) + '%' : '—'}
                        </td>
                        <td className="py-3 px-4 text-right">
                          {campaign.sales != null && Number(campaign.sales) > 0 && campaign.acos != null
                            ? formatDecimal(Number(campaign.acos), 1) + '%' : '—'}
                        </td>
                        <td className="py-3 px-4 text-right">
                          {campaign.sales != null && Number(campaign.spend) > 0 && campaign.roas != null
                            ? formatDecimal(Number(campaign.roas)) + '×' : '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {lastCampaignPage > 0 && (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-xs text-muted-foreground">
                    {t('reports.salesRowsShowing', {
                      from: campaignOffset + 1, to: campaignOffset + visibleCampaigns.length, total: campaignTotals.length,
                    })}
                  </p>
                  <div className="flex gap-2">
                    <Button variant="outline" size="sm" disabled={currentCampaignPage === 0} onClick={() => setCampaignPage(currentCampaignPage - 1)}>{t('alerts.previousPage')}</Button>
                    <Button variant="outline" size="sm" disabled={currentCampaignPage === lastCampaignPage} onClick={() => setCampaignPage(currentCampaignPage + 1)}>{t('alerts.nextPage')}</Button>
                  </div>
                </div>
              )}
            </div>
          ) : adsDataFrom ? (
            <div className="py-8 text-center text-muted-foreground space-y-1">
              <p>{t('advertising.noDataInPeriodTitle')}</p>
              <p className="text-sm">
                {t('advertising.dataAvailableFrom', {
                  date: formatLocalizedDate(adsDataFrom, language),
                })}
              </p>
            </div>
          ) : (
            <div className="text-center py-8 text-muted-foreground">
              {t('reports.noAdvertising')}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

// ── Inventario: reports inventory ─────────────────────────────────────────────

function InventarioTab({ active, accountIds }: TabProps) {
  const { t, language } = useTranslation()
  const { reportsLowStockOnly } = useFilterStore()
  const [inventoryPage, setInventoryPage] = useState(0)
  const [search, setSearch] = useState('')

  const { data: inventoryData = [], isLoading: inventoryLoading, isError: inventoryError, refetch: retryInventory } = useQuery<InventoryReportItem[]>({
    queryKey: ['inventory', accountIds, reportsLowStockOnly],
    queryFn: () => reportsApi.getInventory({
      account_ids: accountIds.length > 0 ? accountIds : undefined,
      low_stock_only: reportsLowStockOnly || undefined,
      limit: INVENTORY_LIMIT,
    }),
    enabled: active,
  })

  const { data: inventoryAccounts = [], isLoading: inventoryAccountsLoading, isError: accountsError, refetch: retryAccounts } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
    enabled: active,
  })

  const scopedInventoryAccounts =
    accountIds.length > 0
      ? inventoryAccounts.filter((account) => accountIds.includes(account.id))
      : inventoryAccounts
  const inventoryAccountMap = new Map(scopedInventoryAccounts.map((account) => [account.id, account]))
  const term = search.trim().toLowerCase()
  const matchingRows = !term ? inventoryData : inventoryData.filter(item =>
    [item.asin, item.sku, item.title].some(value => value?.toLowerCase().includes(term))
  )
  const lastPage = Math.max(0, Math.ceil(matchingRows.length / INVENTORY_PAGE_SIZE) - 1)
  const page = Math.min(inventoryPage, lastPage)
  const offset = page * INVENTORY_PAGE_SIZE
  const visibleRows = matchingRows.slice(offset, offset + INVENTORY_PAGE_SIZE)
  const stockAmount = (primary: number | null, secondary: number | null, type?: string, unverified?: boolean) => {
    if (unverified) return t('reports.stockUnverified')
    if (primary == null) return t('comparison.valueNotAvailable')
    if (type === 'vendor') return formatNumber(primary)
    if (type === 'seller' && secondary != null) return formatNumber(primary + secondary)
    return t('comparison.valueNotAvailable')
  }
  const inventoryErrorAccounts = scopedInventoryAccounts.filter(
    (account) => /inventory|inventario/i.test(account.sync_error_code ?? '') ||
      /inventory|inventario/i.test(account.sync_error_message ?? ''),
  )
  const inventoryEmptyMessage =
    inventoryErrorAccounts.length > 0
      ? t('reports.inventoryUnavailable')
      : reportsLowStockOnly
      ? t('reports.noLowStock')
      : scopedInventoryAccounts.length > 0
      ? t('reports.inventoryUnavailableGeneric')
      : t('reports.noInventory')
  // The raw SP-API string leaks merchant/report IDs and is English; the full
  // text stays available in Impostazioni > dettagli account.
  const inventoryDetailMessage =
    inventoryErrorAccounts.length > 0
      ? inventoryErrorAccounts
          .map((account) => {
            if (account.sync_error_code === 'VENDOR_INVENTORY_PENDING') {
              return `${account.account_name} · ${t('accounts.syncError.VENDOR_INVENTORY_PENDING')}`
            }
            return t(
              /not registered in marketplace/i.test(account.sync_error_message || '')
                ? 'reports.inventoryErrorNotRegistered'
                : 'reports.inventoryErrorNoData',
              { account: account.account_name }
            )
          })
          .join(' ')
      : null

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t('reports.inventoryStatus')}</CardTitle>
        <CardDescription>
          {accountIds.length > 0 ? t('reports.inventoryDescAccount') : t('reports.inventoryDesc')}
        </CardDescription>
      </CardHeader>
      <CardContent>
        {inventoryError || accountsError ? (
          <QueryError message={t('reports.inventoryError')} retry={() => {
            if (inventoryError) void retryInventory()
            if (accountsError) void retryAccounts()
          }} />
        ) : inventoryLoading || inventoryAccountsLoading ? (
          <div className="flex items-center justify-center h-32">
            <Loader2 className="h-8 w-8 animate-spin text-primary" />
          </div>
        ) : inventoryData.length > 0 ? (
          <div className="overflow-x-auto">
            {inventoryDetailMessage && (
              <p role="status" className="mb-3 text-sm text-amber-700">{inventoryDetailMessage}</p>
            )}
            {inventoryData.length >= INVENTORY_LIMIT && (
              <p role="status" className="mb-3 text-sm text-amber-700">
                {t('reports.inventoryLimit', { count: formatNumber(INVENTORY_LIMIT) })}
              </p>
            )}
            {(inventoryData.length > INVENTORY_PAGE_SIZE || search) && (
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <Input
                  type="search"
                  className="max-w-xs"
                  aria-label={t('catalog.products.searchPlaceholder')}
                  placeholder={t('catalog.products.searchPlaceholder')}
                  value={search}
                  onChange={event => {
                    setSearch(event.target.value)
                    setInventoryPage(0)
                  }}
                />
                <span className="text-sm text-muted-foreground" aria-live="polite">
                  {t('alerts.pageRange', {
                    start: matchingRows.length ? offset + 1 : 0, end: offset + visibleRows.length, total: matchingRows.length,
                  })}
                </span>
                {lastPage > 0 && (
                  <div className="flex gap-2">
                    <Button variant="outline" size="sm" disabled={page === 0} onClick={() => setInventoryPage(page - 1)}>{t('alerts.previousPage')}</Button>
                    <Button variant="outline" size="sm" disabled={page === lastPage} onClick={() => setInventoryPage(page + 1)}>{t('alerts.nextPage')}</Button>
                  </div>
                )}
              </div>
            )}
            <table className="w-full">
              <thead>
                <tr className="border-b">
                  <th className="text-left py-3 px-4 font-medium">{t('reports.asin')}</th>
                  <th className="text-left py-3 px-4 font-medium">{t('reports.product')}</th>
                  {scopedInventoryAccounts.length > 1 && <th className="text-left py-3 px-4 font-medium">{t('accounts.accountName')}</th>}
                  <th className="text-left py-3 px-4 font-medium">{t('reports.date')}</th>
                  <th className="text-right py-3 px-4 font-medium">{t('reports.onHand')}</th>
                  <th className="text-right py-3 px-4 font-medium">{t('reports.inbound')}</th>
                </tr>
              </thead>
              <tbody>
                {visibleRows.map((item) => {
                  const account = inventoryAccountMap.get(item.account_id)
                  return (
                    <tr key={item.id} className="border-b last:border-0">
                      <td className="py-3 px-4 font-mono text-sm">{item.asin}</td>
                      <td className="py-3 px-4">{item.title || (item.sku ? getProductCodeType(item.sku) + ' ' + item.sku : '-')}</td>
                      {scopedInventoryAccounts.length > 1 && <td className="py-3 px-4">{account?.account_name ?? '—'}</td>}
                      <td className="py-3 px-4">{formatPeriodLabel(item.snapshot_date, 'day', language)}</td>
                      <td className="py-3 px-4 text-right">
                        {stockAmount(item.afn_fulfillable_quantity, item.mfn_fulfillable_quantity, account?.account_type,
                          item.unverified_fields?.includes('afn_fulfillable_quantity'))}
                      </td>
                      <td className="py-3 px-4 text-right">
                        {stockAmount(item.afn_inbound_working_quantity, item.afn_inbound_shipped_quantity, account?.account_type,
                          item.unverified_fields?.includes('afn_inbound_working_quantity'))}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="py-8 text-center text-muted-foreground space-y-2">
            <p>{inventoryEmptyMessage}</p>
            {inventoryDetailMessage && (
              <p className="text-sm text-destructive">{inventoryDetailMessage}</p>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

// ── Export: export modal trigger + scheduled reports ──────────────────────────

function ExportTab({ accountIds }: { accountIds: string[] }) {
  const { t } = useTranslation()
  const [exportModalOpen, setExportModalOpen] = useState(false)

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>{t('performance.exportTitle')}</CardTitle>
          <CardDescription>{t('performance.exportDesc')}</CardDescription>
        </CardHeader>
        <CardContent>
          <Button variant="outline" size="sm" onClick={() => setExportModalOpen(true)} className="h-9">
            <Download className="mr-2 h-4 w-4" />
            {t('export.button')}
          </Button>
        </CardContent>
      </Card>
      <QuarterlyReportCard key={accountIds.join(',')} initialAccountIds={accountIds} />
      {exportModalOpen && (
        <ExportModal
          key={accountIds.join(',')}
          open={exportModalOpen}
          onOpenChange={setExportModalOpen}
          accountIds={accountIds}
        />
      )}
    </div>
  )
}

export default function Performance() {
  const { t } = useTranslation()
  const [searchParams, setSearchParams] = useSearchParams()
  const filterState = useFilterStore()
  const {
    datePreset,
    customStartDate,
    customEndDate,
    accountIds,
    reportsGroupBy,
    reportsLowStockOnly,
    analyticsGroupBy,
    setReportsGroupBy,
    setAccountIds,
    setReportsLowStockOnly,
    setAnalyticsGroupBy,
    resetDashboard,
    resetReports,
    resetAnalytics,
  } = filterState

  const tabParam = (searchParams.get('tab') || '').toLowerCase()
  const activeTab = TAB_ALIASES[tabParam] || 'overview'
  const [selectedAsin, setSelectedAsin] = useState(ALL_ASINS_VALUE)

  const dateRange = getFilterDateRange({ datePreset, customStartDate, customEndDate })
  const scopedAccountId = searchParams.get('account_id') || undefined
  const trendAsinFilter = searchParams.get('asin') || ''
  const trendClassFilter = (searchParams.get('trend_class') || 'all') as ProductTrendClass | 'all'
  const trendAccountIds = scopedAccountId ? [scopedAccountId] : accountIds
  useEffect(() => {
    if (scopedAccountId) setAccountIds([scopedAccountId])
  }, [scopedAccountId, setAccountIds])

  const clearLinkedAccount = () => {
    if (!scopedAccountId) return
    const params = new URLSearchParams(searchParams)
    params.delete('account_id')
    setSearchParams(params, { replace: true })
  }

  const changeTab = (tab: string) => {
    const params = new URLSearchParams(searchParams)
    params.set('tab', tab)
    setSearchParams(params)
  }

  const setTrendSearchParam = (key: 'asin' | 'trend_class', value: string | null) => {
    const nextParams = new URLSearchParams(searchParams)
    if (value && value !== 'all') {
      nextParams.set(key, value)
    } else {
      nextParams.delete(key)
    }
    setSearchParams(nextParams, { replace: true })
  }

  const handleResetAll = () => {
    if (activeTab === 'inventory') {
      setAccountIds([])
      setReportsLowStockOnly(false)
    } else {
      resetDashboard()
      resetReports()
      resetAnalytics()
      setSelectedAsin(ALL_ASINS_VALUE)
    }
    setSearchParams({ tab: activeTab }, { replace: true })
  }

  const { data: allAccounts = [], isError: accountsFailed, isLoading: loadingAccounts, refetch: retryAccounts } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })
  const salesGranularity = granularityForSelection(allAccounts, trendAccountIds)

  const { data: products, isError: productsError, refetch: retryProducts } = useQuery<Product[]>({
    queryKey: ['analytics-products', trendAccountIds],
    queryFn: ({ signal }) => catalogApi.getProducts({
      active_only: true,
      account_ids: trendAccountIds.length > 0 ? trendAccountIds : undefined,
    }, signal),
    enabled: activeTab === 'ads-vs-organic',
  })

  const asinOptions = useMemo(() => {
    const deduped = new Map<string, Product>()
    for (const product of products || []) {
      if (!deduped.has(product.asin)) {
        deduped.set(product.asin, product)
      }
    }
    return Array.from(deduped.values()).sort((a, b) =>
      (a.title || a.asin).localeCompare(b.title || b.asin)
    )
  }, [products])

  useEffect(() => {
    if (
      selectedAsin !== ALL_ASINS_VALUE &&
      !asinOptions.some((product) => product.asin === selectedAsin)
    ) {
      setSelectedAsin(ALL_ASINS_VALUE)
    }
  }, [asinOptions, selectedAsin])

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-3xl font-bold tracking-tight">{t('nav.performance')}</h1>
          <p className="text-muted-foreground">{t('performance.subtitle')}</p>
        </div>
        {activeTab !== 'vendor-insights' && <FilterBar onReset={handleResetAll}>
          {activeTab !== 'inventory' && <DateRangeFilter />}
          <AccountFilter onSelectionChange={clearLinkedAccount} />
          {activeTab === 'overview' && (
            <GroupByFilter
              value={reportsGroupBy}
              onChange={setReportsGroupBy}
            />
          )}
          {activeTab === 'inventory' && (
            <ToggleFilter
              label={t('filter.lowStockOnly')}
              checked={reportsLowStockOnly}
              onChange={setReportsLowStockOnly}
              id="low-stock-toggle"
            />
          )}
          {activeTab === 'ads-vs-organic' && (
            <>
              <GroupByFilter
                value={analyticsGroupBy}
                onChange={setAnalyticsGroupBy}
                granularity={salesGranularity}
              />
              <GranularityBadge granularity={salesGranularity} />
              <Select value={selectedAsin} onValueChange={setSelectedAsin}>
                <SelectTrigger className="h-9 w-[220px] text-sm">
                  <SelectValue placeholder={t('analytics.asinFilter')} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL_ASINS_VALUE}>{t('analytics.allAsins')}</SelectItem>
                  {asinOptions.length > 0 ? (
                    asinOptions.map((product) => (
                      <SelectItem key={product.asin} value={product.asin}>
                        <span className="font-mono text-xs mr-2">{product.asin}</span>
                        {product.title ? truncateLabel(product.title, 36) : product.asin}
                      </SelectItem>
                    ))
                  ) : (
                    <SelectItem value="__no_asins__" disabled>
                      {t('analytics.noAsinsAvailable')}
                    </SelectItem>
                  )}
                </SelectContent>
              </Select>
            </>
          )}
        </FilterBar>}
      </div>

      {productsError && activeTab === 'ads-vs-organic' && (
        <QueryError message={t('analytics.productsError')} retry={retryProducts} />
      )}
      {accountsFailed && activeTab !== 'inventory' && (
        <QueryError message={t('accounts.loadFailed')} retry={retryAccounts} />
      )}
      <Tabs value={activeTab} onValueChange={changeTab} className="space-y-4">
        <TabsList>
          <TabsTrigger value="overview">{t('analytics.overviewTab')}</TabsTrigger>
          <TabsTrigger value="per-product">{t('performance.perAsinTab')}</TabsTrigger>
          <TabsTrigger value="returns">{t('analytics.returnsTab')}</TabsTrigger>
          <TabsTrigger value="ads-vs-organic">{t('analytics.adsVsOrganicTab')}</TabsTrigger>
          <TabsTrigger value="search-terms">{t('analytics.searchTermsTab')}</TabsTrigger>
          <TabsTrigger value="inventory">{t('reports.inventory')}</TabsTrigger>
          {vendorAnalyticsEnabled && <TabsTrigger value="vendor-insights">Vendor Analytics</TabsTrigger>}
          <TabsTrigger value="export">{t('performance.exportTab')}</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="space-y-4">
          <HistoryCoverage key={trendAccountIds.join(',')} accountIds={trendAccountIds} dateRange={dateRange} />
          <PanoramicaTab
            active={activeTab === 'overview'}
            dateRange={dateRange}
            accountIds={trendAccountIds}
            scopedAccountId={scopedAccountId}
            trendAsinFilter={trendAsinFilter}
            trendClassFilter={trendClassFilter}
            setTrendSearchParam={setTrendSearchParam}
          />
        </TabsContent>

        <TabsContent value="per-product" className="space-y-6">
          <PerProductPerformanceTable
            key={JSON.stringify([dateRange, trendAccountIds])}
            dateRange={dateRange}
            accountIds={trendAccountIds}
            enabled={activeTab === 'per-product'}
          />
        </TabsContent>

        <TabsContent value="returns" className="space-y-6">
          <ResiTab
            active={activeTab === 'returns'}
            dateRange={dateRange}
            accountIds={trendAccountIds}
          />
        </TabsContent>

        <TabsContent value="ads-vs-organic" className="space-y-6">
          <AdsVsOrganicTab
            active={activeTab === 'ads-vs-organic'}
            dateRange={dateRange}
            accountIds={trendAccountIds}
            trendAccountIds={trendAccountIds}
            selectedAsin={selectedAsin}
            selectedAsinTitle={asinOptions.find((product) => product.asin === selectedAsin)?.title ?? undefined}
            setSelectedAsin={setSelectedAsin}
          />
        </TabsContent>

        <TabsContent value="search-terms">
          <SearchTerms accountIds={trendAccountIds} dateRange={dateRange} />
        </TabsContent>

        <TabsContent value="inventory">
          <InventarioTab
            key={JSON.stringify([trendAccountIds, reportsLowStockOnly])}
            active={activeTab === 'inventory'}
            dateRange={dateRange}
            accountIds={trendAccountIds}
          />
        </TabsContent>

        {vendorAnalyticsEnabled && <TabsContent value="vendor-insights">
          {activeTab === 'vendor-insights' && !accountsFailed && (
            loadingAccounts ? <p role="status">{t('common.loading')}</p> : (
              <VendorReportPanel key={trendAccountIds.join(',')} accounts={allAccounts} selectedIds={trendAccountIds} />
            )
          )}
        </TabsContent>}

        <TabsContent value="export" className="space-y-6">
          <ExportTab accountIds={trendAccountIds} />
        </TabsContent>
      </Tabs>
    </div>
  )
}
