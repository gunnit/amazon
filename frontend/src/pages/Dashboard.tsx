import { AdsRefresh } from '@/components/AdsRefresh'
import { useEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import {
  TrendingUp,
  TrendingDown,
  DollarSign,
  Package,
  ShoppingCart,
  Loader2,
  ArrowLeft,
  Globe,
  ArrowRight,
  ChevronRight,
  Megaphone,
  Target,
  Info,
  Store,
  AlertTriangle,
} from 'lucide-react'
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  AreaChart,
  Area,
  ComposedChart,
  BarChart,
  Bar,
  Legend,
} from 'recharts'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { analyticsApi, accountsApi, catalogApi } from '@/services/api'
import { QueryError } from '@/components/QueryError'
import { ObservedDays, TrendCoverage } from '@/components/analytics/TrendCoverage'
import { marketCurrency, formatCurrency, formatDecimal, formatLocalizedDate, formatNumber, formatPercent, formatRatio, formatTrendPercent, cn } from '@/lib/utils'
import { AREA_FILL, CHART_PRIMARY, CHART_SERIES } from '@/lib/chart-theme'
import { buildDashboardSearchParams, resolveDashboardScope } from '@/lib/dashboardScope'
import { granularityForAccountTypes } from '@/lib/granularity'
import { GranularityBadge } from '@/components/GranularityBadge'
import {
  FilterBar,
  DateRangeFilter,
  AccountFilter,
  ComparisonFilter,
  BrandFilter,
  CategoryFilter,
} from '@/components/filters'
import ProductTrendBadge from '@/components/analytics/ProductTrendBadge'
import ProductTrendSparkline from '@/components/analytics/ProductTrendSparkline'
import { PeriodComparisonCard } from '@/components/PeriodComparisonCard'
import { EmptyState } from '@/components/EmptyState'
import { SecretRotationBanner } from '@/components/SecretRotationBanner'
import { StaleDataBanner } from '@/components/StaleDataBanner'
import { useFilterStore, getComparisonPeriods, getFilterDateRange } from '@/store/filterStore'
import { reportingAccounts } from '@/lib/reportingAccounts'
import { useTranslation } from '@/i18n'
import { useToast } from '@/components/ui/use-toast'
import type {
  AmazonAccount,
  DashboardKPIs,
  TodayMetrics,
  TrendData,
  AccountSummary,
  ComparisonResponse,
  ProductTrendItem,
  ProductTrendsResponse,
} from '@/types'

function KPICard({
  title,
  value,
  change,
  trend,
  icon: Icon,
  format = 'number',
  currency = 'EUR',
  emphasis = 'secondary',
  className,
}: {
  title: string
  value: number | null
  change?: number | null
  trend?: 'up' | 'down' | 'stable'
  icon: React.ElementType
  format?: 'number' | 'currency' | 'percent' | 'ratio'
  currency?: string
  emphasis?: 'primary' | 'secondary'
  className?: string
}) {
  const { t } = useTranslation()
  const formattedValue = value == null ? '—' :
    format === 'currency'
      ? formatCurrency(value, currency)
      : format === 'percent'
      ? `${formatDecimal(value, 1)}%`
      : format === 'ratio'
      ? formatRatio(value)
      : formatNumber(value)

  const isPrimary = emphasis === 'primary'

  // A zeroed current value against a non-zero baseline yields a misleading
  // "-100%" drop. Show a neutral placeholder instead of an alarming delta.
  const suppressChange = value === 0 && typeof change === 'number' && change < 0

  return (
    <Card
      className={cn(
        isPrimary
          ? "relative overflow-hidden border-0 bg-gradient-to-br from-slate-900 via-blue-950 to-indigo-950 text-white shadow-md"
          : "border-border/60",
        className
      )}
    >
      {isPrimary && (
        <div className="pointer-events-none absolute -right-12 -top-16 h-48 w-48 rounded-full bg-white/5 blur-3xl" />
      )}
      <CardHeader className="relative flex flex-row items-center justify-between space-y-0 pb-2">
        <CardTitle
          className={cn(
            "uppercase tracking-wide",
            isPrimary
              ? "text-xs font-semibold text-white/70"
              : "text-[11px] font-medium text-muted-foreground"
          )}
        >
          {title}
        </CardTitle>
        <Icon className={cn("h-3.5 w-3.5", isPrimary ? "text-white/40" : "text-muted-foreground/70")} />
      </CardHeader>
      <CardContent className="relative">
        <div className={cn(isPrimary ? "text-3xl font-semibold" : "text-2xl font-semibold")}>
          {formattedValue}
        </div>
        {suppressChange ? (
          <div className={cn("flex items-center text-xs mt-2", isPrimary ? "text-white/60" : "text-muted-foreground")}>
            <span>—</span>
            <span className={cn("ml-1", isPrimary && "text-white/50")}>{t('common.vsPreviousPeriod')}</span>
          </div>
        ) : change !== null && change !== undefined && (
          <div className={cn("flex items-center text-xs mt-2", isPrimary ? "text-white/60" : "text-muted-foreground")}>
            {trend === 'up' ? (
              <TrendingUp className={cn("h-3 w-3 mr-1", isPrimary ? "text-emerald-400" : "text-emerald-500")} />
            ) : trend === 'down' ? (
              <TrendingDown className={cn("h-3 w-3 mr-1", isPrimary ? "text-rose-400" : "text-rose-500")} />
            ) : null}
            <span
              className={cn(
                trend === 'up'
                  ? isPrimary ? 'text-emerald-400' : 'text-emerald-500'
                  : trend === 'down'
                  ? isPrimary ? 'text-rose-400' : 'text-rose-500'
                  : ''
              )}
            >
              {formatPercent(change)}
            </span>
            <span className={cn("ml-1", isPrimary && "text-white/50")}>{t('common.vsPreviousPeriod')}</span>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function ChartEmptyState({
  title,
  description,
}: {
  title: string
  description: string
}) {
  const bars = [5, 8, 3, 10, 6, 9, 4, 7, 5, 8]

  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 text-center">
      <div className="w-full max-w-sm rounded-md border border-dashed border-border/60 bg-muted/20 p-4">
        <div className="grid grid-cols-10 items-end gap-2 h-16">
          {bars.map((height, index) => (
            <div
              key={`${title}-bar-${index}`}
              className="w-full rounded-sm bg-muted/40"
              style={{ height: `${height * 6}%` }}
            />
          ))}
        </div>
      </div>
      <div className="space-y-1 text-sm text-muted-foreground">
        <p className="text-foreground/90">{title}</p>
        <p className="text-xs">{description}</p>
      </div>
    </div>
  )
}

function ScopeStatusBadge({
  status,
}: {
  status: 'pending' | 'syncing' | 'success' | 'error' | 'warning'
}) {
  const { t } = useTranslation()

  if (status === 'success') {
    return null
  }

  if (status === 'warning') {
    return <Badge variant="warning">{t('accounts.status.syncedWithWarnings')}</Badge>
  }

  if (status === 'error') {
    return <Badge variant="destructive">{t('dashboard.errors')}</Badge>
  }

  if (status === 'syncing') {
    return <Badge variant="warning">{t('dashboard.syncing')}</Badge>
  }

  return <Badge variant="secondary">{t('dashboard.pending')}</Badge>
}

function LockedAccountScope({
  accountName,
  marketplace,
  status,
  onExit,
}: {
  accountName: string
  marketplace: string
  status: 'pending' | 'syncing' | 'success' | 'error' | 'warning'
  onExit: () => void
}) {
  const { t } = useTranslation()

  return (
    <div className="flex flex-wrap min-h-9 max-w-full items-center gap-2 py-1 rounded-md border border-border/70 bg-background px-3">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        {t('dashboard.viewingAccount')}
      </span>
      <span className="max-w-[180px] truncate text-sm font-medium">{accountName}</span>
      <Badge variant="outline" className="shrink-0">
        {marketplace}
      </Badge>
      <ScopeStatusBadge status={status} />
      <Button variant="ghost" size="sm" onClick={onExit} className="h-7 px-2 text-xs">
        {t('dashboard.exitAccountView')}
      </Button>
    </div>
  )
}

function buildAnalyticsTrendLink({
  asin,
  accountId,
}: {
  asin: string
  accountId?: string
}) {
  const params = new URLSearchParams()
  params.set('asin', asin)
  if (accountId) {
    params.set('account_id', accountId)
  }
  return `/performance?${params.toString()}`
}

function TrendingProductsList({
  title,
  products,
  emptyKey,
  accountId,
}: {
  title: string
  products: ProductTrendItem[]
  emptyKey: 'dashboard.noRisingProducts' | 'dashboard.noDecliningProducts'
  accountId?: string
}) {
  const { t } = useTranslation()

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-sm font-semibold text-foreground">{title}</p>
        <Badge variant="outline">{products.length}</Badge>
      </div>
      {products.length ? (
        <div className="space-y-3">
          {products.map((product) => (
            <Link
              key={`${product.asin}-${title}`}
              to={buildAnalyticsTrendLink({ asin: product.asin, accountId })}
              className="block rounded-lg border border-border/70 p-3 transition-colors hover:border-primary/50"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold">{product.title || product.asin}</p>
                  <p className="mt-1 text-xs text-muted-foreground">{product.asin}</p>
                </div>
                <div className="shrink-0 text-right">
                  <ProductTrendBadge trendClass={product.trend_class} className="ml-auto" />
                  <ObservedDays product={product} />
                  {/* The sparkline shows an "insufficient history" placeholder below
                      2 points; a delta next to it (typically -100%) is noise. */}
                  {product.recent_sales.length >= 2 && (
                    <p
                      className={cn(
                        'mt-2 text-sm font-semibold',
                        product.sales_delta_percent >= 0 ? 'text-emerald-600' : 'text-rose-600'
                      )}
                    >
                      {formatTrendPercent(product.sales_delta_percent)}
                    </p>
                  )}
                </div>
              </div>
              <div className="mt-3 h-12">
                <ProductTrendSparkline
                  data={product.recent_sales}
                  trendClass={product.trend_class}
                  metric="revenue"
                  height={48}
                />
              </div>
            </Link>
          ))}
        </div>
      ) : (
        <div className="flex min-h-[160px] items-center justify-center rounded-lg border border-dashed text-sm text-muted-foreground">
          {t(emptyKey)}
        </div>
      )}
    </div>
  )
}

export default function Dashboard() {
  const { t, language } = useTranslation()
  const { toast } = useToast()
  const [searchParams, setSearchParams] = useSearchParams()
  const requestedAccountId = searchParams.get('account')
  const invalidAccountToastRef = useRef<string | null>(null)

  const filterState = useFilterStore()
  const filtersRef = useRef<HTMLDivElement>(null)
  const {
    datePreset,
    customStartDate,
    customEndDate,
    accountIds,
    dashboardBrand,
    dashboardCategory,
    setDashboardBrand,
    setDashboardCategory,
    resetDashboard,
    resetComparison,
  } = filterState
  const dateRange = getFilterDateRange({ datePreset, customStartDate, customEndDate })
  const comparisonPeriods = getComparisonPeriods(filterState)
  // KPI deltas use the immediately preceding equal-length range, even in calendar MoM mode.
  const firstDay = Date.parse(dateRange.start + 'T00:00:00Z')
  const lastDay = Date.parse(dateRange.end + 'T00:00:00Z')
  const previousDay = (stamp: number) => Number.isFinite(stamp)
    ? formatLocalizedDate(new Date(stamp - 86400000).toISOString().slice(0, 10), language)
    : '—'
  const kpiBaseline = previousDay(firstDay - (lastDay - firstDay)) + ' – ' + previousDay(firstDay)

  const handleReset = () => {
    resetDashboard()
    resetComparison()
  }

  const { data: accountSummary, isLoading: accountsLoading, isError: summaryFailed, refetch: retrySummary } = useQuery<AccountSummary>({
    queryKey: ['accounts-summary', dateRange],
    queryFn: () => accountsApi.getSummary({ start_date: dateRange.start, end_date: dateRange.end }),
  })

  const { data: accounts, isLoading: accountListLoading, isError: accountsFailed, refetch: retryAccounts } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  const scope = resolveDashboardScope(
    requestedAccountId,
    accountsLoading ? undefined : accountSummary?.accounts
  )
  const queriesEnabled = scope.mode !== 'resolving' && !summaryFailed && !accountsFailed
  const effectiveAccountIds = scope.mode === 'account' ? [scope.accountId] : accountIds
  const group = reportingAccounts(accounts ?? []).find(option => option.profiles.length > 1)
  const groupRows = (accountSummary?.accounts ?? []).filter(row => group?.profiles.some(p => p.id === row.id))
  const showGroup = group && groupRows.length === group.profiles.length
  const groupCurrency = marketCurrency(groupRows[0]?.marketplace_country ?? '')
  const groupRevenue = groupCurrency && groupRows.every(row =>
    marketCurrency(row.marketplace_country) === groupCurrency && row.total_sales_30d != null
  ) ? formatCurrency(groupRows.reduce((sum, row) => sum + Number(row.total_sales_30d), 0), groupCurrency)
    : t('comparison.valueNotAvailable')
  const productFilter = {
    brand: dashboardBrand || undefined,
    category: dashboardCategory || undefined,
  }
  const productFiltered = Boolean(dashboardBrand || dashboardCategory)

  // Choices of the brand and category filters: those of the accounts in scope.
  const { data: brandOptions = [], isSuccess: brandOptionsLoaded } = useQuery<string[]>({
    queryKey: ['catalog-brands', effectiveAccountIds],
    queryFn: () =>
      catalogApi.getBrands({
        account_ids: effectiveAccountIds.length > 0 ? effectiveAccountIds : undefined,
      }),
    enabled: queriesEnabled,
  })
  const { data: scopedProducts = [], isSuccess: productsLoaded } = useQuery({
    queryKey: ['catalog-products-categories', effectiveAccountIds],
    queryFn: ({ signal }) =>
      catalogApi.getProducts({
        account_ids: effectiveAccountIds.length > 0 ? effectiveAccountIds : undefined,
      }, signal),
    enabled: queriesEnabled,
  })
  const categoryOptions = Array.from(
    new Set(scopedProducts.map((product) => product.category).filter((value): value is string => Boolean(value)))
  ).sort((a, b) => a.localeCompare(b))

  // A selection kept from an earlier session may no longer exist in the current
  // accounts: drop it once the options are known, instead of filtering on nothing.
  useEffect(() => {
    if (!brandOptionsLoaded || !dashboardBrand) return
    if (!brandOptions.includes(dashboardBrand)) setDashboardBrand('')
  }, [brandOptionsLoaded, brandOptions, dashboardBrand, setDashboardBrand])
  useEffect(() => {
    if (!productsLoaded || !dashboardCategory) return
    if (!categoryOptions.includes(dashboardCategory)) setDashboardCategory('')
  }, [productsLoaded, categoryOptions, dashboardCategory, setDashboardCategory])

  // Surface the Retail reporting lag whenever the current scope includes a Vendor.
  const vendorSelected = (() => {
    if (!accounts) return false
    const vendors = accounts.filter((a) => a.account_type === 'vendor')
    if (vendors.length === 0) return false
    if (scope.mode === 'account') {
      return vendors.some((v) => v.id === scope.accountId)
    }
    if (effectiveAccountIds.length === 0) {
      return true // "All accounts" selection includes the vendor(s)
    }
    return vendors.some((v) => effectiveAccountIds.includes(v.id))
  })()

  // Split the in-scope accounts by type so we can plot seller (daily) and vendor
  // (monthly) as separate series instead of fusing the vendor monthly lump into
  // the seller daily line (which renders as a false spike on the 1st of a month).
  // In "all" mode effectiveAccountIds is empty and means every account.
  const inScopeAccounts = (accounts ?? []).filter((a) =>
    effectiveAccountIds.length === 0 ? true : effectiveAccountIds.includes(a.id)
  )
  const sellerAccountIds = inScopeAccounts
    .filter((a) => a.account_type === 'seller')
    .map((a) => a.id)
  const vendorAccountIds = inScopeAccounts
    .filter((a) => a.account_type === 'vendor')
    .map((a) => a.id)
  const hasSeller = sellerAccountIds.length > 0
  const hasVendor = vendorAccountIds.length > 0
  const mixed = hasSeller && hasVendor
  const granularity = granularityForAccountTypes(inScopeAccounts.map((a) => a.account_type))

  const { data: kpis, isLoading: kpisLoading, isError: kpisError, refetch: retryKpis } = useQuery<DashboardKPIs>({
    queryKey: ['dashboard-kpis', dateRange, effectiveAccountIds, dashboardBrand, dashboardCategory],
    queryFn: () => analyticsApi.getDashboard({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: effectiveAccountIds.length > 0 ? effectiveAccountIds : undefined,
      ...productFilter,
    }),
    enabled: queriesEnabled,
  })

  // Near-real-time "today so far" (orders warehouse, hourly refresh). Sellers
  // only — vendors have no consumer orders — so it hides for vendor-only scope.
  const { data: today } = useQuery<TodayMetrics>({
    queryKey: ['dashboard-today', effectiveAccountIds],
    queryFn: () => analyticsApi.getToday({
      account_ids: effectiveAccountIds.length > 0 ? effectiveAccountIds : undefined,
    }),
    enabled: queriesEnabled && hasSeller && !productFiltered,
    refetchInterval: 5 * 60 * 1000,
  })

  // A single account type needs only one series. When mixed, both scoped
  // requests must succeed before we can display a complete chart.
  const { data: trends, isLoading: trendsLoading, isError: seriesError, refetch: retrySeries } = useQuery<TrendData[]>({
    queryKey: ['dashboard-trends', dateRange, effectiveAccountIds, dashboardBrand, dashboardCategory],
    queryFn: () => analyticsApi.getTrends({
      metrics: ['revenue', 'units'],
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: effectiveAccountIds.length > 0 ? effectiveAccountIds : undefined,
      ...productFilter,
    }),
    enabled: queriesEnabled && !!accounts && !mixed,
  })

  const { data: sellerTrends, isLoading: sellerLoading, isError: sellerError, refetch: retrySeller } = useQuery<TrendData[]>({
    queryKey: ['dashboard-trends-seller', dateRange, sellerAccountIds, dashboardBrand, dashboardCategory],
    queryFn: () => analyticsApi.getTrends({
      metrics: ['revenue', 'units'],
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: sellerAccountIds,
      ...productFilter,
    }),
    enabled: queriesEnabled && mixed && hasSeller,
  })

  const { data: vendorTrends, isLoading: vendorLoading, isError: vendorError, refetch: retryVendor } = useQuery<TrendData[]>({
    queryKey: ['dashboard-trends-vendor', dateRange, vendorAccountIds, dashboardBrand, dashboardCategory],
    queryFn: () => analyticsApi.getTrends({
      metrics: ['revenue', 'units'],
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: vendorAccountIds,
      ...productFilter,
    }),
    enabled: queriesEnabled && mixed,
  })

  const { data: trendingProducts, isLoading: trendingProductsLoading, isError: trendError, refetch: retryTrends } = useQuery<ProductTrendsResponse>({
    queryKey: ['dashboard-product-trends', dateRange, effectiveAccountIds, language, dashboardBrand, dashboardCategory],
    queryFn: () => analyticsApi.getProductTrends({
      start_date: dateRange.start,
      end_date: dateRange.end,
      language,
      account_id: scope.mode === 'account' ? scope.accountId : undefined,
      account_ids: scope.mode === 'account'
        ? undefined
        : effectiveAccountIds.length > 0
          ? effectiveAccountIds
          : undefined,
      limit: 5,
      ...productFilter,
    }),
    enabled: queriesEnabled,
  })

  useEffect(() => {
    if ((scope.mode === 'invalid' || scope.mode === 'missing') && requestedAccountId) {
      if (invalidAccountToastRef.current === requestedAccountId) {
        return
      }

      invalidAccountToastRef.current = requestedAccountId
      toast({
        title: t('dashboard.accountScopeCleared'),
        description:
          scope.mode === 'invalid'
            ? t('dashboard.accountParamInvalid')
            : t('dashboard.accountNotFound'),
      })
      setSearchParams(buildDashboardSearchParams(searchParams, null), { replace: true })
      return
    }

    if (scope.mode === 'all' || scope.mode === 'account') {
      invalidAccountToastRef.current = null
    }
  }, [requestedAccountId, scope, searchParams, setSearchParams, t, toast])

  const { data: comparison, isError: comparisonError, refetch: retryComparison } = useQuery<ComparisonResponse>({
    queryKey: ['dashboard-comparison', comparisonPeriods, effectiveAccountIds, dashboardBrand, dashboardCategory],
    queryFn: () => analyticsApi.getComparison({
      period1_start: comparisonPeriods.period1.start,
      period1_end: comparisonPeriods.period1.end,
      period2_start: comparisonPeriods.period2.start,
      period2_end: comparisonPeriods.period2.end,
      preset: comparisonPeriods.preset || undefined,
      account_ids: effectiveAccountIds.length > 0 ? effectiveAccountIds : undefined,
      ...productFilter,
    }),
    enabled: queriesEnabled,
  })

  const handleExitAccountView = () => {
    setSearchParams(buildDashboardSearchParams(searchParams, null))
  }

  const chartError = mixed ? sellerError || vendorError : seriesError
  const retryCharts = () => {
    if (!mixed) void retrySeries()
    if (mixed && sellerError) void retrySeller()
    if (mixed && vendorError) void retryVendor()
  }
  const isLoading =
    accountsLoading ||
    accountListLoading ||
    !queriesEnabled ||
    kpisLoading ||
    (mixed ? sellerLoading || vendorLoading : trendsLoading) ||
    trendingProductsLoading

  const headerSubtitle =
    scope.mode === 'account'
      ? t('dashboard.accountSubtitle', {
          accountName: scope.accountName,
          marketplace: scope.marketplace,
        })
      : t('dashboard.subtitle')
  const comparisonDescription =
    scope.mode === 'account'
      ? t('comparison.dashboardDescriptionScoped', { accountName: scope.accountName })
      : t('comparison.dashboardDescription')

  if (summaryFailed || accountsFailed) {
    return (
      <QueryError message={t('accounts.summaryError')} retry={() => {
        if (summaryFailed) void retrySummary()
        if (accountsFailed) void retryAccounts()
      }} />
    )
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-96">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </div>
    )
  }

  // Zeroed KPIs and blank charts say nothing when there is simply no account yet.
  if (accountSummary && accountSummary.total_accounts === 0) {
    return (
      <EmptyState
        icon={Store}
        title={t('dashboard.noAccountsTitle')}
        description={t('dashboard.noAccountsDesc')}
        action={
          <Button asChild>
            <Link to="/accounts">
              <Store className="mr-2 h-4 w-4" />
              {t('dashboard.noAccountsCta')}
            </Link>
          </Button>
        }
      />
    )
  }

  // The selected window genuinely has no sales (not a load error). Show an honest
  // empty-state instead of alarming "-100%" deltas on the zeroed KPI cards.
  const hasNoSalesData =
    !kpisError &&
    !!kpis &&
    !kpis.total_revenue.is_available && !kpis.total_units.is_available

  // The previous window ends the day before period_start. When it predates ads
  // coverage entirely, the "+100%" deltas on ads KPIs are an artifact of the
  // missing baseline, not a real jump — suppress the change badge.
  const adsPrevPeriodCovered =
    !kpis?.ads_data_from || kpis.period_start > kpis.ads_data_from

  const revenueTrend = trends?.find((t) => t.metric_name === 'revenue')
  const unitsTrend = trends?.find((t) => t.metric_name === 'units')

  // Per-type series for the vendor-only and mixed chart paths.
  const sellerRevenue = sellerTrends?.find((t) => t.metric_name === 'revenue')
  const sellerUnits = sellerTrends?.find((t) => t.metric_name === 'units')

  // Vendor reporting is monthly, but raw points can carry off-month dates
  // (settlement adjustments). Roll them up to one bucket per month — a pure
  // display sum that leaves the totals untouched — so each month is a single
  // legible bar instead of several stray spikes.
  const toMonthly = (trend: TrendData | undefined): TrendData | undefined => {
    if (!trend) return trend
    const byMonth = new Map<string, number>()
    for (const point of trend.data_points) {
      const monthKey = point.date.slice(0, 7) + '-01'
      byMonth.set(monthKey, (byMonth.get(monthKey) ?? 0) + point.value)
    }
    const data_points = Array.from(byMonth.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([date, value]) => ({ date, value }))
    return { ...trend, data_points }
  }
  const vendorRevenue = toMonthly(mixed ? vendorTrends?.find((t) => t.metric_name === 'revenue') : revenueTrend)
  const vendorUnits = toMonthly(mixed ? vendorTrends?.find((t) => t.metric_name === 'units') : unitsTrend)

  const vendorColor = CHART_SERIES[2]

  // Merge a seller daily series and a vendor monthly series into rows keyed by
  // date. Missing values stay undefined so Recharts skips them instead of
  // plotting a misleading 0.
  const mergeSeries = (
    seller: TrendData | undefined,
    vendor: TrendData | undefined
  ) => {
    const byDate = new Map<string, { date: string; seller?: number; vendor?: number }>()
    for (const point of seller?.data_points ?? []) {
      byDate.set(point.date, { ...(byDate.get(point.date) ?? { date: point.date }), seller: point.value })
    }
    for (const point of vendor?.data_points ?? []) {
      byDate.set(point.date, { ...(byDate.get(point.date) ?? { date: point.date }), vendor: point.value })
    }
    return Array.from(byDate.values()).sort((a, b) => a.date.localeCompare(b.date))
  }

  const revenueComposed = mergeSeries(sellerRevenue, vendorRevenue)
  const unitsComposed = mergeSeries(sellerUnits, vendorUnits)

  const chartLocale = language === 'it' ? 'it-IT' : 'en-US'
  const tickFormatter = (value: string) =>
    new Date(value + 'T00:00:00').toLocaleDateString(chartLocale, { month: 'short', day: 'numeric' })
  const labelFormatter = (label: string) =>
    new Date(label + 'T00:00:00').toLocaleDateString(chartLocale)
  // Vendor points are monthly (date = first of month); show month/year so the
  // bars don't read as a single day's sale on a daily-formatted axis.
  const monthTickFormatter = (value: string) =>
    new Date(value + 'T00:00:00').toLocaleDateString(chartLocale, { month: 'short', year: '2-digit' })
  const monthLabelFormatter = (label: string) =>
    new Date(label + 'T00:00:00').toLocaleDateString(chartLocale, { month: 'long', year: 'numeric' })

  const currency = kpis?.currency || undefined
  const compactCurrency = new Intl.NumberFormat(chartLocale, {
    ...(currency ? { style: 'currency', currency } as const : {}),
    notation: 'compact',
    maximumFractionDigits: 1,
  })

  // Presets are not all numeric ('12m', 'ytd', 'lastyear') — feeding them into
  // "{n} giorni" produced "ultimi 12m giorni".
  const days =
    datePreset === 'custom'
      ? t('common.selectedPeriod')
      : /^\d+$/.test(datePreset)
        ? t('common.lastNDays', { n: datePreset })
        : t(`common.datePreset.${datePreset}`)
  const revenueTrendDescription =
    mixed
      ? t('dashboard.trendDescMixed')
      : hasVendor && !hasSeller
        ? t('dashboard.revenueTrendDescVendor')
        : scope.mode === 'account'
          ? t('dashboard.revenueTrendDescAccount', { days, accountName: scope.accountName })
          : t('dashboard.revenueTrendDesc', { days })
  const unitsTrendDescription =
    mixed
      ? t('dashboard.trendDescMixed')
      : hasVendor && !hasSeller
        ? t('dashboard.unitsTrendDescVendor')
        : scope.mode === 'account'
          ? t('dashboard.unitsTrendDescAccount', { days, accountName: scope.accountName })
          : t('dashboard.unitsTrendDesc', { days })
  const revenueEmptyTitle =
    scope.mode === 'account' ? t('dashboard.accountRevenueEmptyTitle') : t('dashboard.revenueEmptyTitle')
  const revenueEmptyDescription =
    scope.mode === 'account'
      ? t('dashboard.accountRevenueEmptyDesc', { accountName: scope.accountName })
      : t('dashboard.revenueEmptyDesc')
  const unitsEmptyTitle =
    scope.mode === 'account' ? t('dashboard.accountUnitsEmptyTitle') : t('dashboard.unitsEmptyTitle')
  const unitsEmptyDescription =
    scope.mode === 'account'
      ? t('dashboard.accountUnitsEmptyDesc', { accountName: scope.accountName })
      : t('dashboard.unitsEmptyDesc')

  return (
    <div className="space-y-6">
      <SecretRotationBanner />
      <StaleDataBanner />

      {/* Branded hero header — mirrors the login brand panel */}
      <div className="relative overflow-hidden rounded-xl bg-gradient-to-br from-slate-900 via-blue-950 to-indigo-950 px-6 py-6 text-white shadow-sm">
        <div className="pointer-events-none absolute -right-20 -top-24 h-72 w-72 rounded-full bg-white/5 blur-3xl" />
        <div className="pointer-events-none absolute -bottom-28 -left-16 h-72 w-72 rounded-full bg-indigo-400/10 blur-3xl" />
        <div className="relative space-y-4">
          {scope.mode === 'account' && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2 text-sm text-white/70">
                <span>{t('dashboard.breadcrumbOverview')}</span>
                <ChevronRight className="h-4 w-4 text-white/40" />
                <span className="font-medium text-white">{scope.accountName}</span>
                <Badge variant="outline" className="border-white/30 text-white">
                  {scope.marketplace}
                </Badge>
                <ScopeStatusBadge status={scope.status} />
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={handleExitAccountView}
                className="gap-1.5 text-white/80 hover:bg-white/10 hover:text-white"
              >
                <ArrowLeft className="h-4 w-4" />
                {t('dashboard.backToOverview')}
              </Button>
            </div>
          )}

          <div>
            {scope.mode === 'account' && (
              <p className="text-sm font-medium text-white/60">{t('dashboard.title')}</p>
            )}
            <h1 className="text-3xl font-bold tracking-tight">
              {scope.mode === 'account' ? scope.accountName : t('dashboard.title')}
            </h1>
            <p className="mt-1 text-white/70">{headerSubtitle}</p>
          </div>

          {scope.mode !== 'account' && (
            <div className="flex flex-wrap gap-2">
              <Badge className="border-white/20 bg-white/10 text-white hover:bg-white/15">
                {accountSummary?.active_accounts || 0} {t('dashboard.activeAccounts')}
              </Badge>
              {accountSummary?.syncing_accounts ? (
                <Badge className="border-white/20 bg-white/10 text-white hover:bg-white/15">
                  {accountSummary.syncing_accounts} {t('dashboard.syncing')}
                </Badge>
              ) : null}
              {accountSummary?.error_accounts ? (
                <Badge className="border-rose-300/30 bg-rose-500/20 text-rose-100 hover:bg-rose-500/25">
                  {accountSummary.error_accounts} {t('dashboard.errors')}
                </Badge>
              ) : null}
            </div>
          )}
        </div>
      </div>

      {/* Filters */}
      <div ref={filtersRef} className="flex justify-start">
        <FilterBar onReset={handleReset}>
          <DateRangeFilter />
          {scope.mode === 'account' ? (
            <LockedAccountScope
              accountName={scope.accountName}
              marketplace={scope.marketplace}
              status={scope.status}
              onExit={handleExitAccountView}
            />
          ) : (
            <AccountFilter />
          )}
          <BrandFilter value={dashboardBrand} onChange={setDashboardBrand} options={brandOptions} />
          <CategoryFilter
            value={dashboardCategory}
            onChange={setDashboardCategory}
            options={categoryOptions}
          />
          <ComparisonFilter />
        </FilterBar>
      </div>

      {productFiltered && (
        <div className="flex items-start gap-3 rounded-lg border border-border/60 bg-muted/30 px-4 py-3 text-sm">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
          <p className="text-muted-foreground">{t('dashboard.productFilterAdsNote')}</p>
        </div>
      )}

      {!productFiltered && <AdsRefresh accounts={inScopeAccounts} />}

      {/* Vendor settlement-lag note */}
      {vendorSelected && (
        <div className="flex items-start gap-3 rounded-lg border border-border/60 bg-muted/30 px-4 py-3 text-sm">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
          <div>
            <p className="font-medium text-foreground">{t('dashboard.vendorDataNoteTitle')}</p>
            <p className="mt-0.5 text-muted-foreground">{t('dashboard.vendorDataNote')}</p>
          </div>
        </div>
      )}

      {/* Today so far (near-real-time, orders-based, sellers only) */}
      {!productFiltered && today && (today.orders > 0 || today.yesterday_orders > 0) && (
        <Card>
          <CardContent className="flex flex-wrap items-center gap-x-8 gap-y-3 py-4">
            <div className="flex items-center gap-2">
              <span className="relative flex h-2 w-2">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-75" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
              </span>
              <span className="text-sm font-medium text-foreground">{t('dashboard.todayTitle')}</span>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">{t('dashboard.todayRevenue')}</p>
              <p className="text-lg font-semibold">{today.revenue != null && today.currency ? formatCurrency(today.revenue, today.currency) : '—'}</p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">{t('dashboard.todayOrders')}</p>
              <p className="text-lg font-semibold">{formatNumber(today.orders)}</p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">{t('dashboard.todayUnits')}</p>
              <p className="text-lg font-semibold">{formatNumber(today.units)}</p>
            </div>
            {today.revenue != null && today.yesterday_revenue != null && today.yesterday_revenue > 0 && (
              <div>
                <p className="text-xs text-muted-foreground">{t('dashboard.todayVsYesterday')}</p>
                <p
                  className={cn(
                    'text-lg font-semibold',
                    today.revenue >= today.yesterday_revenue ? 'text-emerald-600' : 'text-red-600'
                  )}
                >
                  {formatPercent(
                    ((today.revenue - today.yesterday_revenue) / today.yesterday_revenue) * 100
                  )}
                </p>
              </div>
            )}
            <p className="ml-auto text-xs text-muted-foreground">{t('dashboard.todayHint')}</p>
          </CardContent>
        </Card>
      )}

      {/* KPI Cards */}
      {kpisError ? (
        <QueryError message={t('dashboard.kpiLoadError')} retry={retryKpis} />
      ) : (
      <>
      {!!kpis?.missing_retail_marketplaces?.length && (
        <Alert variant="warning">
          <AlertTriangle className="h-4 w-4" />
          <AlertDescription>{t('dashboard.retailPermissions', { countries: kpis.missing_retail_marketplaces.join(', ') })}</AlertDescription>
        </Alert>
      )}
      {hasNoSalesData && (
        <div className="flex items-start gap-3 rounded-lg border border-border/60 bg-muted/30 px-4 py-3 text-sm">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
          <div>
            <p className="font-medium text-foreground">{t('dashboard.noDataTitle')}</p>
            <p className="mt-0.5 text-muted-foreground">{t('dashboard.noDataDesc')}</p>
          </div>
        </div>
      )}
      <p className="text-sm text-muted-foreground">
        {language === 'it' ? 'Variazioni degli indicatori rispetto al periodo di pari durata' : 'KPI changes against the previous equal-length period'} · <strong>{kpiBaseline}</strong>.
        {' '}{language === 'it' ? 'Il selettore di confronto si applica alla tabella Confronto periodi.' : 'The comparison selector applies to the period comparison table.'}
      </p>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
        <KPICard
          title={t('dashboard.totalRevenue')}
          value={currency && kpis?.total_revenue.is_available ? kpis.total_revenue.value : null}
          change={hasNoSalesData ? undefined : kpis?.total_revenue.change_percent}
          trend={hasNoSalesData ? undefined : kpis?.total_revenue.trend}
          icon={DollarSign}
          format="currency"
          currency={currency}
          emphasis="primary"
          className="md:col-span-2"
        />
        <KPICard
          title={t('dashboard.totalOrders')}
          value={kpis?.total_orders.is_available ? kpis.total_orders.value : null}
          change={hasNoSalesData ? undefined : kpis?.total_orders.change_percent}
          trend={hasNoSalesData ? undefined : kpis?.total_orders.trend}
          icon={ShoppingCart}
        />
        <KPICard
          title={t('dashboard.unitsSold')}
          value={kpis?.total_units.is_available ? kpis.total_units.value : null}
          change={hasNoSalesData ? undefined : kpis?.total_units.change_percent}
          trend={hasNoSalesData ? undefined : kpis?.total_units.trend}
          icon={Package}
        />
      </div>

      {/* Advertising KPIs */}
      {kpis?.total_ad_spend?.is_available === false ? (
        kpis.roas.unavailable_reason !== 'ads_not_connected' ? (
          <div className="flex items-start gap-3 rounded-lg border border-border/60 bg-muted/30 px-4 py-3 text-sm">
            <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
            <p className="text-muted-foreground">
              {kpis.roas.unavailable_reason === 'mixed_currency' ? t('comparison.unavailable.mixed_currency')
                : kpis.roas.unavailable_reason === 'no_ads_data_in_period' ? t('advertising.connectedNoData')
                : t(`comparison.unavailable.${kpis.roas.unavailable_reason || 'missing_data_source'}`)}
              {kpis.ads_data_from &&
                ` ${t('advertising.dataAvailableFrom', { date: formatLocalizedDate(kpis.ads_data_from, language) })}`}
            </p>
          </div>
        ) : (
          <Alert variant="warning">
            <AlertTriangle className="h-4 w-4" />
            <AlertDescription>
              {t('advertising.notConnected')}{' '}
              <Link to="/accounts" className="font-medium underline">
                {t('advertising.openAccounts')}
              </Link>
            </AlertDescription>
          </Alert>
        )
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <KPICard
            title={t('dashboard.adSpend')}
            value={currency ? kpis?.total_ad_spend.value ?? null : null}
            change={adsPrevPeriodCovered ? kpis?.total_ad_spend.change_percent : undefined}
            trend={adsPrevPeriodCovered ? kpis?.total_ad_spend.trend : undefined}
            icon={DollarSign}
            format="currency"
            currency={currency}
          />
          <KPICard
            title="ROAS"
            value={kpis?.roas.is_available ? kpis.roas.value : null}
            change={adsPrevPeriodCovered ? kpis?.roas.change_percent : undefined}
            trend={adsPrevPeriodCovered ? kpis?.roas.trend : undefined}
            icon={Target}
            format="ratio"
          />
          <KPICard
            title="ACoS"
            value={kpis?.acos.is_available ? kpis.acos.value : null}
            change={adsPrevPeriodCovered ? kpis?.acos.change_percent : undefined}
            trend={adsPrevPeriodCovered ? kpis?.acos.trend : undefined}
            icon={Megaphone}
            format="percent"
          />
        </div>
      )}
      </>
      )}

      {comparisonError ? (
        <QueryError message={t('dashboard.comparisonError')} retry={retryComparison} />
      ) : (
        <PeriodComparisonCard
          comparison={comparison}
          title={t('comparison.dashboardTitle')}
          description={comparisonDescription}
          adsCoverage={
            kpis ? { from: kpis.ads_data_from ?? null, until: kpis.ads_data_until ?? null } : undefined
          }
        />
      )}

      {/* Charts */}
      {chartError ? <QueryError message={t('dashboard.chartError')} retry={retryCharts} /> : (
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-start justify-between gap-2">
              <CardTitle className="text-base">{t('dashboard.revenueTrend')}</CardTitle>
              <GranularityBadge granularity={granularity} />
            </div>
            <CardDescription className="text-xs">
              {revenueTrendDescription}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <div className="h-[300px]">
              {!currency ? (
                <p className="grid h-full place-items-center text-center text-sm text-muted-foreground">
                  {t(kpis?.total_revenue.unavailable_reason === 'mixed_currency'
                    ? 'comparison.unavailable.mixed_currency' : 'comparison.unavailable.missing_data_source')}
                </p>
              ) : mixed && revenueComposed.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart data={revenueComposed}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tickFormatter={tickFormatter} />
                    <YAxis tickFormatter={(value) => compactCurrency.format(value)} />
                    <Tooltip
                      formatter={(value: number) => formatCurrency(value, currency)}
                      labelFormatter={labelFormatter}
                    />
                    <Legend />
                    <Bar
                      dataKey="vendor"
                      name={t('dashboard.seriesVendor')}
                      fill={vendorColor}
                      fillOpacity={0.85}
                      radius={[4, 4, 0, 0]}
                      maxBarSize={36}
                    />
                    <Area
                      type="monotone"
                      dataKey="seller"
                      name={t('dashboard.seriesSeller')}
                      stroke={CHART_PRIMARY}
                      strokeWidth={2}
                      fill={AREA_FILL}
                    />
                  </ComposedChart>
                </ResponsiveContainer>
              ) : hasVendor && !hasSeller && vendorRevenue && vendorRevenue.data_points.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={vendorRevenue.data_points}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tickFormatter={monthTickFormatter} />
                    <YAxis tickFormatter={(value) => compactCurrency.format(value)} />
                    <Tooltip
                      formatter={(value: number) => [formatCurrency(value, currency), t('dashboard.seriesVendor')]}
                      labelFormatter={monthLabelFormatter}
                    />
                    <Bar dataKey="value" fill={vendorColor} fillOpacity={0.85} radius={[4, 4, 0, 0]} maxBarSize={36} />
                  </BarChart>
                </ResponsiveContainer>
              ) : revenueTrend && revenueTrend.data_points.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={revenueTrend.data_points}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tickFormatter={tickFormatter} />
                    <YAxis tickFormatter={(value) => compactCurrency.format(value)} />
                    <Tooltip
                      formatter={(value: number) => [formatCurrency(value, currency), t('common.revenue')]}
                      labelFormatter={labelFormatter}
                    />
                    <Area
                      type="monotone"
                      dataKey="value"
                      stroke={CHART_PRIMARY}
                      strokeWidth={2}
                      fill={AREA_FILL}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              ) : (
                <ChartEmptyState
                  title={revenueEmptyTitle}
                  description={revenueEmptyDescription}
                />
              )}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-start justify-between gap-2">
              <CardTitle className="text-base">{t('dashboard.unitsTrend')}</CardTitle>
              <GranularityBadge granularity={granularity} />
            </div>
            <CardDescription className="text-xs">
              {unitsTrendDescription}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <div className="h-[300px]">
              {mixed && unitsComposed.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart data={unitsComposed}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tickFormatter={tickFormatter} />
                    <YAxis />
                    <Tooltip
                      formatter={(value: number) => formatNumber(value)}
                      labelFormatter={labelFormatter}
                    />
                    <Legend />
                    <Bar
                      dataKey="vendor"
                      name={t('dashboard.seriesVendor')}
                      fill={vendorColor}
                      fillOpacity={0.85}
                      radius={[4, 4, 0, 0]}
                      maxBarSize={36}
                    />
                    <Line
                      type="monotone"
                      dataKey="seller"
                      name={t('dashboard.seriesSeller')}
                      stroke={CHART_PRIMARY}
                      strokeWidth={2}
                      dot={false}
                    />
                  </ComposedChart>
                </ResponsiveContainer>
              ) : hasVendor && !hasSeller && vendorUnits && vendorUnits.data_points.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={vendorUnits.data_points}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tickFormatter={monthTickFormatter} />
                    <YAxis />
                    <Tooltip
                      formatter={(value: number) => [formatNumber(value), t('dashboard.seriesVendor')]}
                      labelFormatter={monthLabelFormatter}
                    />
                    <Bar dataKey="value" fill={vendorColor} fillOpacity={0.85} radius={[4, 4, 0, 0]} maxBarSize={36} />
                  </BarChart>
                </ResponsiveContainer>
              ) : unitsTrend && unitsTrend.data_points.length > 0 ? (
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={unitsTrend.data_points}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tickFormatter={tickFormatter} />
                    <YAxis />
                    <Tooltip
                      formatter={(value: number) => [formatNumber(value), t('common.units')]}
                      labelFormatter={labelFormatter}
                    />
                    <Line
                      type="monotone"
                      dataKey="value"
                      stroke={CHART_PRIMARY}
                      strokeWidth={2}
                      dot={false}
                    />
                  </LineChart>
                </ResponsiveContainer>
              ) : (
                <ChartEmptyState
                  title={unitsEmptyTitle}
                  description={unitsEmptyDescription}
                />
              )}
            </div>
          </CardContent>
        </Card>
      </div>
      )}

      <Card>
        <CardHeader>
          <div className="flex items-start justify-between gap-3">
            <div>
              <CardTitle>{t('dashboard.trendingProducts')}</CardTitle>
              <CardDescription>{t('dashboard.trendingProductsDesc')}</CardDescription>
              <TrendCoverage data={trendingProducts} />
            </div>
            <Badge variant="outline">
              {trendError ? '—' : formatNumber(trendingProducts?.summary?.eligible_products ?? 0)}
            </Badge>
          </div>
        </CardHeader>
        <CardContent className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {trendError ? (
            <QueryError message={t('analytics.trendError')} retry={retryTrends} />
          ) : (
            <>
              <TrendingProductsList
                title={t('dashboard.topRisingProducts')}
                products={trendingProducts?.rising_products || []}
                emptyKey="dashboard.noRisingProducts"
                accountId={scope.mode === 'account' ? scope.accountId : undefined}
              />
              <TrendingProductsList
                title={t('dashboard.topDecliningProducts')}
                products={trendingProducts?.declining_products || []}
                emptyKey="dashboard.noDecliningProducts"
                accountId={scope.mode === 'account' ? scope.accountId : undefined}
              />
            </>
          )}
        </CardContent>
      </Card>

      {/* Account Drill-Down Cards */}
      {scope.mode !== 'account' && accountSummary?.accounts && accountSummary.accounts.length > 1 && (
        <div>
          <div className="mb-3">
            <div className="flex items-center gap-2">
              <h2 className="text-lg font-semibold">{t('dashboard.accounts')}</h2>
              <Badge variant="outline">{accountSummary.accounts.length - (showGroup ? groupRows.length - 1 : 0)}</Badge>
            </div>
            <p className="mt-1 text-sm text-muted-foreground">{t('dashboard.selectAccountHint')}</p>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {showGroup && (
              <Card>
                <CardContent className="space-y-3 px-5 py-4">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
                    <span>{group.name}</span>
                    <span className="text-sm tabular-nums">{groupRevenue}</span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {groupRows.map(row => (
                      <Link key={row.id} to={{ pathname: '/', search: buildDashboardSearchParams(searchParams, row.id).toString() }}
                        title={row.account_name} className="inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs hover:bg-accent">
                        <span className={cn('h-2 w-2 rounded-full', row.sync_status === 'error' ? 'bg-red-500'
                          : row.sync_status === 'success' && !row.sync_error_message && row.sync_error_kind !== 'warning'
                            ? 'bg-emerald-500' : 'bg-amber-500')} />
                        {row.marketplace_country}
                      </Link>
                    ))}
                  </div>
                  <button className="flex w-full items-center justify-between border-t pt-3 text-sm font-medium text-primary"
                    onClick={() => {
                      filtersRef.current?.scrollIntoView({ block: 'center' })
                      filterState.setAccountIds(group.profiles.map(p => p.id))
                    }}>
                    {t('dashboard.viewAccountDashboard')} · {t('filter.allCountries')}
                    <ArrowRight className="h-4 w-4" />
                  </button>
                </CardContent>
              </Card>
            )}
            {accountSummary.accounts.map((account) => {
              if (showGroup && groupRows.includes(account)) return null
              const warning = account.sync_status === 'success' && (account.sync_error_kind === 'warning' || !!account.sync_error_message)
              const accountCurrency = marketCurrency(account.marketplace_country)
              const statusColor = warning || account.sync_status === 'syncing'
                ? 'bg-amber-500'
                : account.sync_status === 'success' ? 'bg-emerald-500'
                : account.sync_status === 'error' ? 'bg-red-500'
                : 'bg-muted-foreground'

              return (
                <Link
                  key={account.id}
                  to={{
                    pathname: '/',
                    search: `?${buildDashboardSearchParams(searchParams, account.id).toString()}`,
                  }}
                  className="block"
                >
                  <Card className="h-full cursor-pointer transition-colors hover:border-primary/50">
                    <CardContent className="py-4 px-5">
                      <div className="flex items-center justify-between mb-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <div className={cn('h-2 w-2 rounded-full shrink-0', statusColor)} />
                          <span className="font-medium truncate">{account.account_name}</span>
                        </div>
                        <Badge variant="outline" className="text-xs shrink-0">
                          {account.marketplace_country}
                        </Badge>
                      </div>
                      <div className="grid grid-cols-3 gap-2 text-sm">
                        {warning && <Badge className="col-span-3 w-fit" variant="warning">{t('accounts.status.syncedWithWarnings')}</Badge>}
                        <div>
                          <p className="text-xs text-muted-foreground">{t('common.revenue')}</p>
                          <p className="font-medium">{account.total_sales_30d != null && accountCurrency ? formatCurrency(account.total_sales_30d, accountCurrency) : t('comparison.valueNotAvailable')}</p>
                        </div>
                        <div>
                          <p className="text-xs text-muted-foreground">{t('common.units')}</p>
                          <p className="font-medium">{account.total_units_30d != null ? formatNumber(account.total_units_30d) : t('comparison.valueNotAvailable')}</p>
                        </div>
                        <div>
                          <p className="text-xs text-muted-foreground">ASINs</p>
                          <p className="font-medium">{account.active_asins}</p>
                        </div>
                      </div>
                      <div className="mt-4 flex items-center justify-between border-t border-border/60 pt-3 text-sm font-medium text-primary">
                        <span>{t('dashboard.viewAccountDashboard')}</span>
                        <div className="flex items-center gap-1">
                          <Globe className="h-3.5 w-3.5" />
                          <ArrowRight className="h-3.5 w-3.5" />
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                </Link>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}
