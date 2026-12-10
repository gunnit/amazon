import { useTranslation } from '@/i18n'
import type { PaginatedProductPerformance } from '@/types'

export function SellerReportCoverage({ data }: { data?: PaginatedProductPerformance }) {
  const { t, language } = useTranslation()
  if (!data) return null
  const exact = data.exact_seller_accounts ?? 0
  const days = data.reported_seller_days ?? 0
  const expected = data.expected_seller_days ?? 0
  if (!exact && !expected) return null

  return (
    <div className="space-y-1 text-xs text-muted-foreground">
      {exact > 0 && data.seller_snapshot_at && <p>{t('analytics.perProduct.sellerSnapshot', {
        accounts: exact,
        date: new Date(data.seller_snapshot_at).toLocaleString(language === 'it' ? 'it-IT' : 'en-GB'),
      })}</p>}
      {expected > 0 && <p>{days || exact
        ? t('analytics.perProduct.sellerDays', { days, expected })
        : t('analytics.perProduct.sellerEstimates')}</p>}
    </div>
  )
}
