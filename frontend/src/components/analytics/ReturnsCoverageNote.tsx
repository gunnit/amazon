import { useTranslation } from '@/i18n'
import type { ReturnsSummary } from '@/types'

export function ReturnsCoverageNote({ summary }: { summary?: ReturnsSummary }) {
  const { t } = useTranslation()
  if (!summary) return null

  const sourceNames = summary.sources?.map((source) => t(`analytics.returns.source.${source}`))
  const denominatorNames = summary.denominator_sources?.map((source) => t(`analytics.returns.denominator.${source}`))
  const days = summary.seller_report_days
  const hasSellerReports = days && (days.fba > 0 || days.mfn > 0)
  return (
    <div className="space-y-1 rounded-lg border bg-muted/30 px-4 py-3 text-sm text-muted-foreground">
      {summary.coverage === 'partial' && <p>{t('analytics.returns.partial')}</p>}
      {summary.coverage === 'none' && <p>{t(hasSellerReports
        ? 'analytics.returns.unconfirmedTotal' : 'analytics.returns.noEvidence')}</p>}
      {days && days.both < days.expected && <p>{t('analytics.returns.sellerReportDays', days)}</p>}
      {!!summary.missing_marketplaces?.length && <p>{t(hasSellerReports
        ? 'analytics.returns.unconfirmedMarkets' : 'analytics.returns.missingMarkets', {
        markets: summary.missing_marketplaces.join(', '),
      })}</p>}
      {summary.sources?.some(source => source.startsWith('vendor_')) &&
        <p>{t('analytics.returns.vendorReason')}</p>}
      {!!sourceNames?.length && <p>{t('analytics.returns.sources', { sources: sourceNames.join(', ') })}</p>}
      {summary.return_rate_available && denominatorNames?.length
        ? <p>{t('analytics.returns.rateAvailable', { sources: denominatorNames.join(', ') })}</p>
        : !summary.return_rate_available && summary.coverage !== 'none' && <p>{t('analytics.returns.rateUnavailable')}</p>}
    </div>
  )
}
