import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useTranslation } from '@/i18n'
import { formatCurrency, formatDecimal, formatNumber } from '@/lib/utils'
import type { DashboardKPIs, MetricValue, SalesAggregated } from '@/types'

interface SummaryProps {
  kpis: DashboardKPIs
  vendor: boolean
  mixed: boolean
  accounts: number
  reportedDays?: number
  expectedDays: number
  sellerSales?: SalesAggregated[]
  vendorSales?: SalesAggregated[]
}

function units(rows?: SalesAggregated[]) {
  if (!rows?.length || rows.some(row => row.total_units == null)) return null
  return rows.reduce((sum, row) => sum + Number(row.total_units), 0)
}

function measured(metric?: MetricValue) {
  return metric?.is_available && metric.value != null ? metric.value : null
}

export function PerformanceSummary({
  kpis, vendor, mixed, accounts, reportedDays, expectedDays, sellerSales, vendorSales,
}: SummaryProps) {
  const { t } = useTranslation()
  const entries: [string, string][] = []
  const notes: string[] = []
  const lineValue = measured(kpis.average_order_value)
  const conversion = measured(kpis.conversion_rate)
  const returns = measured(kpis.return_rate)
  if (mixed) {
    const sold = units(sellerSales)
    const shipped = units(vendorSales)
    if (sold != null) entries.push([t('analytics.summary.seller'), formatNumber(sold)])
    if (shipped != null) entries.push([t('analytics.summary.vendor'), formatNumber(shipped)])
    notes.push(t('analytics.summary.mixedNote'))
  } else {
    if (!vendor && lineValue != null && kpis.currency) {
      entries.push([t('analytics.avgOrderValue'), formatCurrency(lineValue, kpis.currency)])
    } else if (kpis.average_unit_revenue != null && kpis.currency) {
      entries.push([t(vendor ? 'analytics.summary.shippedPrice' : 'analytics.summary.unitPrice'),
        formatCurrency(kpis.average_unit_revenue, kpis.currency)])
    }
    if (!vendor && conversion != null) {
      entries.push([t('analytics.conversionRate'), formatDecimal(conversion, 1) + '%'])
    } else if (kpis.units_per_reporting_day != null) {
      entries.push([t(accounts > 1 ? 'analytics.summary.accountAverage' : 'analytics.summary.dailyAverage'),
        formatDecimal(kpis.units_per_reporting_day)])
    }
    if (vendor) notes.push(t('analytics.summary.vendorNote'))
    else if (conversion == null) notes.push(t('analytics.summary.trafficNote'))
  }
  if (returns != null) {
    entries.push([t('analytics.returnRate'), formatDecimal(returns, 1) + '%'])
  } else {
    if (reportedDays != null && expectedDays > 0) {
      entries.push([t(accounts > 1 ? 'analytics.summary.accountDays' : 'analytics.summary.reportDays'),
        formatNumber(reportedDays) + ' / ' + formatNumber(expectedDays)])
    }
    notes.push(t('analytics.summary.returnsNote'))
  }
  if (kpis.active_asins != null) entries.push([t('analytics.activeProducts'), formatNumber(kpis.active_asins)])

  return (
    <Card role="region" aria-label={t('analytics.performanceSummary')}>
      <CardHeader>
        <CardTitle>{t('analytics.performanceSummary')}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {entries.map(([label, value]) => (
            <div key={label} className="space-y-2">
              <dt className="text-sm text-muted-foreground">{label}</dt>
              <dd className="text-2xl font-bold tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
        {notes.length > 0 && <p className="text-sm text-muted-foreground">{notes.join(' ')}</p>}
      </CardContent>
    </Card>
  )
}
