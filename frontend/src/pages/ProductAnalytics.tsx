import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, ExternalLink, Loader2 } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { accountsApi, analyticsApi } from '@/services/api'
import { formatCurrency, formatNumber, formatTrendPercent } from '@/lib/utils'
import { productAdRatio, salesComparison } from '@/lib/adMetrics'
import { resolveProductCode } from '@/lib/productCode'
import { useVendorProductCodes } from '@/components/analytics/useVendorProductCodes'
import { formatPeriodLabel } from '@/lib/granularity'
import { AREA_FILL, CHART_PRIMARY, CHART_SERIES } from '@/lib/chart-theme'
import { FilterBar, DateRangeFilter, AccountFilter } from '@/components/filters'
import { useFilterStore, getFilterDateRange } from '@/store/filterStore'
import { useTranslation } from '@/i18n'
import { ComparableSales } from '@/components/analytics/ComparableSales'
import { returnDetails } from '@/lib/returnDetails'

import { ReturnsCoverageNote } from '@/components/analytics/ReturnsCoverageNote'
import { QueryError } from '@/components/QueryError'
import { ObservedDays, TrendCoverage } from '@/components/analytics/TrendCoverage'
import ProductTrendBadge from '@/components/analytics/ProductTrendBadge'
import { SellerReportCoverage } from '@/components/analytics/SellerReportCoverage'
import { SearchTerms } from '@/components/analytics/SearchTerms'
import ProductTrendSparkline from '@/components/analytics/ProductTrendSparkline'
import TrendInsightsCard from '@/components/analytics/TrendInsightsCard'

// Only the supported stores can be used as link destinations.
const AMAZON_STORES = {
  IT: 'amazon.it', DE: 'amazon.de', FR: 'amazon.fr', ES: 'amazon.es', UK: 'amazon.co.uk',
  NL: 'amazon.nl', SE: 'amazon.se', PL: 'amazon.pl', TR: 'amazon.com.tr', BE: 'amazon.com.be',
  US: 'amazon.com', CA: 'amazon.ca', MX: 'amazon.com.mx', BR: 'amazon.com.br',
  JP: 'amazon.co.jp', AU: 'amazon.com.au', IN: 'amazon.in', AE: 'amazon.ae', SG: 'amazon.sg',
}

function AmazonProductLinks({ asin, accountIds }: { asin: string; accountIds: string[] }) {
  const { t } = useTranslation()
  const { data: accounts = [] } = useQuery({ queryKey: ['accounts'], queryFn: accountsApi.list })
  if (!/^[a-z0-9]{10}$/i.test(asin)) return null
  const countries = new Set(accounts
    .filter(account => account.is_active && (!accountIds.length || accountIds.includes(account.id)))
    .map(account => account.marketplace_country?.toUpperCase()))
  if (countries.has('GB')) countries.add('UK')
  const stores = Object.entries(AMAZON_STORES).filter(([country]) => countries.has(country))
  if (!stores.length) return null
  const label = t('marketTracker.openOnAmazon')
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      {stores.length > 1 && <span className="text-muted-foreground">{label}</span>}
      {stores.map(([country, domain]) => (
        <a
          key={country}
          href={`https://www.${domain}/dp/${asin.toUpperCase()}`}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`${label} · ${country}`}
          className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 font-medium text-primary hover:bg-accent"
        >
          {stores.length === 1 ? `${label} · ${country}` : country}
          <ExternalLink aria-hidden="true" className="h-3.5 w-3.5" />
        </a>
      ))}
    </div>
  )
}

function getChartAxisMax(values: number[]): number {
  const maxValue = Math.max(...values, 0)
  return maxValue <= 0 ? 100 : Math.ceil(maxValue * 1.1)
}

function formatAxisCurrency(value: number, currency: string): string {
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

function formatOptionalPercent(value: number | null | undefined): string {
  return value == null ? '-' : `${value.toFixed(1)}%`
}

function KpiCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border p-4">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="mt-2 text-2xl font-bold tabular-nums">{value}</p>
    </div>
  )
}

export default function ProductAnalytics() {
  const { asin = '' } = useParams()
  const { t, language } = useTranslation()
  const { datePreset, customStartDate, customEndDate, accountIds, resetDashboard } = useFilterStore()
  const dateRange = getFilterDateRange({ datePreset, customStartDate, customEndDate })
  const accountParam = accountIds.length > 0 ? accountIds : undefined

  const { data: kpiData, isLoading: kpiLoading, isError: salesError, refetch: retrySales } = useQuery({
    queryKey: ['product-kpi', asin, dateRange, accountIds],
    queryFn: () =>
      analyticsApi.getPerProductPerformance({
        asin,
        start_date: dateRange.start,
        end_date: dateRange.end,
        account_ids: accountParam,
        limit: 1,
      }),
    enabled: !!asin,
  })

  const { data: trendsData, isLoading: trendsLoading, isError: trendsError, refetch: retryTrends } = useQuery({
    queryKey: ['product-trends-single', asin, dateRange, accountIds, language],
    queryFn: () =>
      analyticsApi.getProductTrends({
        asin,
        start_date: dateRange.start,
        end_date: dateRange.end,
        account_ids: accountParam,
        language,
        limit: 1,
      }),
    enabled: !!asin,
  })

  const trendProduct = trendsData?.products?.find(item => item.asin === asin.trim().toUpperCase()) ?? null
  const trendWindowDays = trendsData?.comparison_window_days ?? 0

  const { data: insightsData, isFetching: insightsFetching } = useQuery({
    queryKey: ['product-trend-insights-single', asin, dateRange, accountIds, language],
    queryFn: () =>
      analyticsApi.getProductTrendInsights({
        asin,
        start_date: dateRange.start,
        end_date: dateRange.end,
        account_ids: accountParam,
        language,
        limit: 1,
      }),
    enabled: !!asin && !!trendProduct,
  })

  const { data: adsData, isLoading: adsLoading, isError: adsError, refetch: retryAds } = useQuery({
    queryKey: ['product-ads-vs-organic', asin, dateRange, accountIds, language],
    queryFn: () =>
      analyticsApi.getAdsVsOrganic({
        asin,
        date_from: dateRange.start,
        date_to: dateRange.end,
        group_by: 'day',
        account_ids: accountParam,
        language,
      }),
    enabled: !!asin,
  })

  const { data: returnsData, isLoading: returnsLoading, isError: returnsError, refetch: retryReturns } = useQuery({
    queryKey: ['product-returns', asin, dateRange, accountIds, language],
    queryFn: () =>
      analyticsApi.getReturnsAnalysis({
        asin,
        language,
        date_from: dateRange.start,
        date_to: dateRange.end,
        account_ids: accountParam,
        limit: 10,
      }),
    enabled: !!asin,
  })

  const currency = adsData?.currency
  const formatAmount = (value: number) => currency ? formatCurrency(value, currency) : '—'
  const kpiRow = kpiData?.items.find(item => item.asin === asin.trim().toUpperCase()) ?? null
  const { listingCodes, poData } = useVendorProductCodes(accountIds, kpiData)
  const code = kpiRow && resolveProductCode(kpiRow, listingCodes, poData?.identifiers)
  const productTitle = kpiRow?.title ?? trendProduct?.title ?? asin
  const formatRetailAmount = (value: string | number | null | undefined) =>
    value != null && kpiData?.currency ? formatCurrency(Number(value), kpiData.currency) : '—'
  const avgPrice = kpiRow?.avg_price

  const retailReported = adsData?.retail_coverage === 'full' || adsData?.retail_coverage === 'partial'
  const { full: fullSplit, split, separate } = salesComparison(adsData)
  const revenueChartData = (adsData?.time_series || []).map((point) => ({
    ...point,
    displayDate: formatPeriodLabel(point.date.slice(0, 10), adsData?.group_by ?? 'day', language),
  }))
  const retailAmounts = revenueChartData.flatMap(point => point.total_sales == null ? [] : [point.total_sales])
  const revenueAxisMax = getChartAxisMax(retailAmounts)
  const adsAxisMax = getChartAxisMax(revenueChartData.flatMap(point =>
    point.ad_sales == null ? [] : [Math.max(point.ad_sales + (separate ? 0 : point.organic_sales ?? 0), point.total_sales ?? 0)]
  ))

  const { reasons: reasonChartData, topReason } = returnDetails(returnsData)
  const returnTrendData = (returnsData?.return_rate_over_time || []).map((point) => ({
    ...point,
    displayDate: formatPeriodLabel(point.date.slice(0, 10), 'day', language),
  }))
  const returnTrendAxisMax = getChartAxisMax(returnTrendData.map((point) => point.returned_units || 0))

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div className="space-y-2">
          <Link
            to="/performance?tab=per-asin"
            className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="h-4 w-4" />
            {t('analytics.productPage.back')}
          </Link>
          <h1 className="text-3xl font-bold tracking-tight">{productTitle}</h1>
          <p className="font-mono text-sm text-muted-foreground">
            {asin}{code && ` · ${code.type} ${code.value}`}
            {code?.source && ' · ' + t(code.source)}
          </p>
          <AmazonProductLinks asin={asin} accountIds={accountIds} />
        </div>
        <FilterBar onReset={resetDashboard}>
          <DateRangeFilter />
          <AccountFilter />
        </FilterBar>
      </div>

      {salesError ? (
        <QueryError message={t('reports.salesError')} retry={retrySales} />
      ) : kpiLoading ? (
        <Card>
          <CardContent className="flex min-h-[320px] items-center justify-center">
            <div className="flex items-center gap-3 text-sm text-muted-foreground">
              <Loader2 className="h-5 w-5 animate-spin" />
              <span>{t('common.loading')}</span>
            </div>
          </CardContent>
        </Card>
      ) : !kpiRow ? (
        <Card>
          <CardContent className="flex min-h-[320px] items-center justify-center text-sm text-muted-foreground">
            {t('analytics.productPage.noSales')}
          </CardContent>
        </Card>
      ) : (
        <>
          <Card>
            <CardHeader>
              <CardTitle>{t('analytics.performanceSummary')}</CardTitle>
              <CardDescription>{t('common.selectedPeriod')}</CardDescription>
              <SellerReportCoverage data={kpiData} />
              {kpiData?.vendor_only && !code && <p className="text-xs text-muted-foreground">{t('analytics.perProduct.vendorSku')}</p>}
              {(kpiRow.ad_sales == null || kpiRow.ad_orders == null) && <p className="text-xs text-muted-foreground">{t('analytics.incompleteAttribution')}</p>}
              {kpiData?.ads_coverage === 'partial' && <p className="text-sm text-muted-foreground">{t('analytics.adsCoverage.partial')}</p>}
              {Boolean(kpiData?.reported_seller_days || kpiData?.exact_seller_accounts) && Boolean(kpiRow.estimated_units) &&
                <p className="text-xs text-muted-foreground">{t('analytics.perProduct.productEstimate', {
                  units: kpiRow.estimated_units ?? 0, amount: formatRetailAmount(kpiRow.estimated_revenue),
                })}</p>}
            </CardHeader>
            <CardContent className="space-y-6">
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
                <KpiCell label={t('common.revenue')} value={formatRetailAmount(kpiRow.total_revenue)} />
                <KpiCell label={t('common.units')} value={formatNumber(kpiRow.total_units)} />
                {kpiRow.total_orders != null && <KpiCell label={t('common.orders')} value={formatNumber(kpiRow.total_orders)} />}
                <KpiCell
                  label={t('analytics.productPage.avgPrice')}
                  value={avgPrice != null ? formatRetailAmount(avgPrice) : '—'}
                />
                <KpiCell
                  label="BSR"
                  value={kpiRow.current_bsr != null ? kpiRow.current_bsr.toLocaleString() : '—'}
                />
                <KpiCell
                  label={t('analytics.tableAdSpend')}
                  value={formatRetailAmount(kpiRow.ad_spend)}
                />
                <KpiCell label={t('campaign.sales')} value={formatRetailAmount(kpiRow.ad_sales)} />
                <KpiCell label={t('campaign.orders')} value={kpiRow.ad_orders == null ? '—' : formatNumber(kpiRow.ad_orders)} />
                <KpiCell label="ACoS" value={productAdRatio(kpiRow, 'acos', t)} />
                <KpiCell label="ROAS" value={productAdRatio(kpiRow, 'roas', t)} />
              </div>

              <div className="rounded-lg border p-4">
                <div className="mb-3 flex items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium">{t('analytics.productPage.momentum')}</p>
                    <p className="text-xs text-muted-foreground">
                      {t('analytics.productPage.momentumDesc')}
                    </p>
                  </div>
                  {trendProduct && <ProductTrendBadge trendClass={trendProduct.trend_class} />}
                </div>

                <TrendCoverage data={trendsData} />
                {trendProduct && <ObservedDays product={trendProduct} />}
                {trendsError ? (
                  <QueryError message={t('analytics.trendError')} retry={retryTrends} />
                ) : trendsLoading ? (
                  <div className="flex min-h-[140px] items-center justify-center">
                    <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                  </div>
                ) : trendProduct ? (
                  <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
                    <div className="grid gap-3 sm:grid-cols-2">
                      <div className="rounded-lg border p-3">
                        <p className="text-xs text-muted-foreground">{t('analytics.tableSalesDelta', { n: trendWindowDays })}</p>
                        <p className="mt-2 text-xl font-semibold tabular-nums">
                          {formatTrendPercent(trendProduct.sales_delta_percent) || '—'}
                        </p>
                      </div>
                      <div className="rounded-lg border p-3">
                        <p className="text-xs text-muted-foreground">{t('analytics.tableScore')}</p>
                        <p className="mt-2 text-xl font-semibold tabular-nums">
                          {trendProduct.trend_score > 0 ? '+' : ''}
                          {trendProduct.trend_score.toFixed(1)}
                        </p>
                      </div>
                      <div className="rounded-lg border p-3">
                        <p className="text-xs text-muted-foreground">{t('analytics.current7DaySales', { n: trendWindowDays })}</p>
                        <p className="mt-2 text-xl font-semibold tabular-nums">
                          {trendProduct.currency ? formatCurrency(trendProduct.current_revenue, trendProduct.currency) : '—'}
                        </p>
                      </div>
                      <div className="rounded-lg border p-3">
                        <p className="text-xs text-muted-foreground">{t('analytics.previous7DaySales', { n: trendWindowDays })}</p>
                        <p className="mt-2 text-xl font-semibold tabular-nums">
                          {trendProduct.currency ? formatCurrency(trendProduct.previous_revenue, trendProduct.currency) : '—'}
                        </p>
                      </div>
                    </div>
                    <div className="space-y-3">
                      {trendProduct.recent_sales.length >= 2 && (
                        <div className="h-32 rounded-lg border p-3">
                          <ProductTrendSparkline
                            data={trendProduct.recent_sales}
                            currency={trendProduct.currency}
                            trendClass={trendProduct.trend_class}
                            metric="revenue"
                            height={104}
                            showTooltip
                          />
                        </div>
                      )}
                      {trendProduct.supporting_signals.length > 0 && (
                        <div className="space-y-2">
                          {trendProduct.supporting_signals.map((signal) => (
                            <div
                              key={signal}
                              className="rounded-lg border p-3 text-sm text-muted-foreground"
                            >
                              {signal}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground">
                    {t('analytics.productPage.noMomentum')}
                  </p>
                )}
              </div>
            </CardContent>
          </Card>

          {adsError ? (
            <QueryError message={t('analytics.revenueSplitError')} retry={retryAds} />
          ) : <>
          {adsData && <ComparableSales data={adsData}
            requestedDays={1 + Math.round((Date.parse(dateRange.end) - Date.parse(dateRange.start)) / 86400000)} />}
          <Card>
            <CardHeader>
              <CardTitle>{t('analytics.productPage.revenueOverTime')}</CardTitle>
              <CardDescription>{t('analytics.productPage.revenueOverTimeDesc')}</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="h-[320px]">
                {adsLoading ? (
                  <div className="flex h-full items-center justify-center">
                    <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                  </div>
                ) : retailReported && retailAmounts.length > 0 ? (
                  <ResponsiveContainer width="100%" height="100%">
                    <AreaChart data={revenueChartData} margin={{ top: 8, right: 16, bottom: 8, left: 8 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                      <XAxis dataKey="displayDate" axisLine={false} tickLine={false} />
                      <YAxis
                        domain={[0, revenueAxisMax]}
                        tickCount={6}
                        axisLine={false}
                        tickLine={false}
                        tickFormatter={(value) => currency ? formatAxisCurrency(Number(value), currency) : "—"}
                      />
                      <Tooltip
                        labelFormatter={(_label, payload) => payload?.[0]?.payload?.displayDate || ''}
                        formatter={(value: number) => [formatAmount(Number(value)), t('common.revenue')]}
                      />
                      <Area
                        type="monotone"
                        dataKey="total_sales"
                        stroke={CHART_PRIMARY}
                        strokeWidth={2.5}
                        fill={AREA_FILL}
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
                    {t('analytics.productPage.noData')}
                  </div>
                )}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>{t(separate ? 'analytics.commonDays.sources' : 'analytics.adsVsOrganic')}</CardTitle>
              <CardDescription>{t(separate ? 'analytics.commonDays.sourcesDesc' : 'analytics.adsVsOrganicDesc')}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                <p className="font-medium">{t('analytics.productAttribution')}</p>
                {(adsData?.attribution_notes || []).length > 0 && (
                  <ul className="mt-2 list-disc pl-5 text-xs">
                    {adsData?.attribution_notes.map((note, idx) => (
                      <li key={idx}>{note}</li>
                    ))}
                  </ul>
                )}
              </div>
              <div className="h-[360px]">
                {adsLoading ? (
                  <div className="flex h-full items-center justify-center">
                    <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                  </div>
                ) : adsData && !split && !separate ? (
                  <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
                    {t(adsData.comparable_summary && !fullSplit ? 'analytics.commonDays.partial'
                      : fullSplit ? 'analytics.splitIncomparable' : 'analytics.splitRequiresReports')}
                  </div>
                ) : revenueChartData.length > 0 ? (
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={revenueChartData} margin={{ top: 8, right: 12, left: 8, bottom: 12 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                      <XAxis dataKey="displayDate" axisLine={false} tickLine={false} />
                      <YAxis
                        domain={[0, adsAxisMax]}
                        tickCount={6}
                        axisLine={false}
                        tickLine={false}
                        tickFormatter={(value) => currency ? formatAxisCurrency(Number(value), currency) : "—"}
                      />
                      <Tooltip
                        labelFormatter={(_label, payload) => payload?.[0]?.payload?.displayDate || ''}
                        formatter={(value: number, name: string) => [formatAmount(Number(value)), name]}
                      />
                      <Legend />
                      <Bar
                        dataKey="ad_sales"
                        name={t('analytics.advertisingSales')}
                        stackId={separate ? undefined : 'sales'}
                        fill={CHART_SERIES[2]}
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
          </>}
        </>
      )}

      <SearchTerms accountIds={accountIds} dateRange={dateRange} asin={asin.trim().toUpperCase()} />

      <Card>
        <CardHeader>
          <CardTitle>{t('analytics.productPage.returnsTitle')}</CardTitle>
          <CardDescription>{t('analytics.productPage.returnsDesc')}</CardDescription>
        </CardHeader>
        <CardContent>
          {returnsError ? (
            <QueryError message={t('reports.returnsError')} retry={retryReturns} />
          ) : returnsLoading ? (
            <div className="flex min-h-[280px] items-center justify-center">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            </div>
          ) : (
            <div className="space-y-6">
              <div className="grid gap-4 sm:grid-cols-[repeat(auto-fit,minmax(210px,1fr))]">
                <div className="rounded-lg border p-4">
                  <p className="text-sm text-muted-foreground">{t('analytics.returns.totalReturns')}</p>
                  <p className="mt-2 text-2xl font-bold tabular-nums">
                    {returnsData?.summary.total_returns == null
                      ? t('comparison.valueNotAvailable') : formatNumber(returnsData.summary.total_returns)}
                  </p>
                </div>
                {returnsData?.summary.return_rate != null && <div className="rounded-lg border p-4">
                  <p className="text-sm text-muted-foreground">{t('analytics.returns.overallRate')}</p>
                  <p className="mt-2 text-2xl font-bold tabular-nums">
                    {formatOptionalPercent(returnsData.summary.return_rate)}
                  </p>
                </div>}
                {topReason && <div className="rounded-lg border p-4">
                  <p className="text-sm text-muted-foreground">{t('analytics.returns.topReason')}</p>
                  <p className="mt-2 text-2xl font-bold">{topReason}</p>
                </div>}
              </div>

              <ReturnsCoverageNote summary={returnsData?.summary} />
              {(reasonChartData.length > 0 || returnTrendData.length > 0) && (
                <div className="grid gap-4 xl:grid-flow-col xl:auto-cols-fr">
                {reasonChartData.length > 0 && <div className="rounded-lg border p-4">
                  <p className="mb-3 text-sm font-medium">{t('analytics.returns.reasonBreakdown')}</p>
                  <div className="h-[280px]">
                      <ResponsiveContainer width="100%" height="100%">
                        <PieChart>
                          <Pie
                            data={reasonChartData}
                            dataKey="quantity"
                            nameKey="reason"
                            innerRadius={60}
                            outerRadius={96}
                            paddingAngle={3}
                            stroke="hsl(var(--card))"
                            strokeWidth={2}
                          >
                            {reasonChartData.map((entry, index) => (
                              <Cell key={entry.reason} fill={CHART_SERIES[index % CHART_SERIES.length]} />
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
                </div>}

                {returnTrendData.length > 0 && <div className="rounded-lg border p-4">
                  <p className="mb-3 text-sm font-medium">{t('analytics.returns.trend')}</p>
                  <div className="h-[280px]">
                      <ResponsiveContainer width="100%" height="100%">
                        <LineChart data={returnTrendData} margin={{ top: 8, right: 16, bottom: 8, left: 8 }}>
                          <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                          <XAxis dataKey="displayDate" axisLine={false} tickLine={false} />
                          <YAxis
                            domain={[0, returnTrendAxisMax]}
                            tickCount={6}
                            axisLine={false}
                            tickLine={false}
                          />
                          <Tooltip
                            labelFormatter={(_label, payload) => payload?.[0]?.payload?.displayDate || ''}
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
                            dot={returnTrendData.length === 1}
                            activeDot={{ r: 4 }}
                          />
                        </LineChart>
                      </ResponsiveContainer>
                  </div>
                </div>}
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {kpiRow && trendProduct && trendsData && (
        <TrendInsightsCard
          insights={insightsData?.insights ?? trendsData.insights}
          generatedWithAi={insightsData?.generated_with_ai ?? false}
          aiAvailable={insightsData?.ai_available ?? trendsData.ai_available}
          loading={!insightsData && insightsFetching}
        />
      )}
    </div>
  )
}
