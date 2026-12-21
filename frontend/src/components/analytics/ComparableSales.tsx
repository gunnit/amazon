import { useTranslation } from '@/i18n'
import { attributedExcess } from '@/lib/adMetrics'
import { formatCurrency, formatLocalizedDate } from '@/lib/utils'
import type { AdsVsOrganicMetric, AdsVsOrganicResponse } from '@/types'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'

const value = (metric?: AdsVsOrganicMetric) =>
  metric?.is_available !== false && metric?.value != null && Number.isFinite(Number(metric.value))
    ? Number(metric.value) : null

/** Never derive a ratio from independent partial totals. Comparable days can be non-contiguous. */
export function ComparableSales({ data, requestedDays, compact = false }: {
  data: AdsVsOrganicResponse
  requestedDays: number
  compact?: boolean
}) {
  const { t, language } = useTranslation()
  const full = data.retail_coverage === 'full' && data.ads_coverage === 'full'
  const mixed = (data.currencies?.length ?? 0) > 1
  const days = data.comparable_days ?? (full ? requestedDays : 0)
  const summary = days > 0 && data.currency && !mixed && data.granularity !== 'mixed'
    ? data.comparable_summary ?? (full && days === requestedDays ? data.summary : null)
    : null
  if (!summary || !data.currency) {
    if (compact) return null
    return <Card>
      <CardHeader>
        <CardTitle className="text-base">{t('analytics.commonDays.title')}</CardTitle>
        <CardDescription>{t(mixed ? 'advertising.mixedCurrency' : data.granularity === 'mixed' ? 'analytics.commonDays.mixed' : 'analytics.commonDays.none')}</CardDescription>
      </CardHeader>
    </Card>
  }
  const { currency } = data
  const total = value(summary.total_sales)
  const paid = value(summary.ad_sales)
  const spend = value(summary.ad_spend)
  const excess = attributedExcess(summary)
  const split = total != null && total > 0 && paid != null && paid >= 0 && paid <= total && value(summary.organic_sales) != null
  const share = split ? value(summary.ad_share_pct) : null
  const organicShare = split ? value(summary.organic_share_pct) : null
  const missing = t('comparison.valueNotAvailable')
  const format = new Intl.NumberFormat(language === 'it' ? 'it-IT' : 'en-US', { minimumFractionDigits: 1, maximumFractionDigits: 2 })
  const number = (amount: number | null, unit: string) => amount == null ? missing : format.format(amount) + unit
  const money = (amount: number | null) => amount == null ? missing : formatCurrency(amount, currency)
  const detail = !compact || !full || days !== requestedDays
  const dates = data.comparable_from && data.comparable_to
    ? [data.comparable_from, data.comparable_to].map(d => formatLocalizedDate(d, language)).join(' – ') : ''
  const ratios = [
    ['TACoS', number(total != null && total > 0 && spend != null ? value(summary.tacos) : null, '%'), t('analytics.commonDays.tacos')],
    ['ACoS', number(paid != null && paid > 0 && spend != null ? value(summary.acos) : null, '%'), t('analytics.commonDays.acos')],
    ['ROAS', number(spend != null && spend > 0 && paid != null ? value(summary.roas) : null, '×'), t('analytics.commonDays.roas')],
  ]
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-base">{t('analytics.commonDays.title')}</CardTitle>
        <CardDescription>
          {t('analytics.commonDays.count', { days, requestedDays })}{dates && ' · ' + dates}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {detail && <div>
          <dl className={excess != null ? 'grid gap-3 sm:grid-cols-3' : 'grid gap-3 sm:grid-cols-2 xl:grid-cols-4'}>
            {[
              [t('analytics.totalSales'), money(total), ''],
              [t('analytics.advertisingSales'), money(paid), share == null ? '' : number(share, '%'), t('analytics.shareFromAds')],
              ...(excess != null ? [] : [[t('analytics.commonDays.estimated'), money(split ? value(summary.organic_sales) : null),
                organicShare == null ? '' : number(organicShare, '%'), t('analytics.shareOrganic')]]),
              [t('analytics.adSpend'), money(spend), ''],
            ].map(([label, amount, percent, shareLabel]) => (
              <div key={label}>
                <dt className="text-sm text-muted-foreground">{label}</dt>
                <dd className="flex flex-wrap items-baseline gap-x-2 text-lg font-semibold tabular-nums">
                  {amount}
                  {percent && <span className="inline-flex items-center gap-1.5 rounded-md bg-muted px-2 py-1 text-sm">
                    <span className="font-medium text-muted-foreground">{shareLabel}</span>
                    {percent}
                  </span>}
                </dd>
              </div>
            ))}
          </dl>
          {share != null && share >= 0 && share <= 100 && (
            <div className="mt-3 h-2 overflow-hidden rounded-full bg-muted" aria-hidden="true">
              <div className="h-full bg-primary" style={{ width: String(share) + '%' }} />
            </div>
          )}
        </div>}
        <dl className="grid gap-4 border-t pt-3 sm:grid-cols-3">
          {ratios.map(([label, amount, description]) => (
            <div key={label}>
              <dt className="text-sm font-medium">{label}</dt>
              <dd className="text-xl font-semibold tabular-nums">{amount}</dd>
              <dd className="text-xs text-muted-foreground">{description}</dd>
            </div>
          ))}
        </dl>
        <p className={excess != null ? 'rounded-md bg-muted p-3 text-sm' : 'text-xs text-muted-foreground'}>
          {excess != null
            ? t(data.granularity === 'monthly' ? 'analytics.commonDays.excessVendor' : 'analytics.commonDays.excess',
              { amount: money(excess) })
            : t(split ? 'analytics.commonDays.explanation' : 'analytics.commonDays.incomparable')}
        </p>
      </CardContent>
    </Card>
  )
}
