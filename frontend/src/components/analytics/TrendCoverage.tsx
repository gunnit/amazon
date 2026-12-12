import { useTranslation } from '@/i18n'
import type { ProductTrendItem, ProductTrendsResponse } from '@/types'

export function TrendCoverage({ data }: { data?: ProductTrendsResponse }) {
  const { t } = useTranslation()
  if (!data?.summary) return null
  const { incomplete_products: incomplete, mixed_currency_products: mixed } = data.summary
  return (
    <div className="space-y-1 text-xs text-muted-foreground">
      <p>{data.comparison_window_days
        ? t('analytics.trendWindow', { n: data.comparison_window_days })
        : t('analytics.trendTooShort')}</p>
      {!!incomplete && <p className="font-medium">{t('analytics.trendIncomplete', { n: incomplete })}</p>}
      {!!mixed && <p className="font-medium">{t('analytics.trendMixedCurrency', { n: mixed })}</p>}
    </div>
  )
}

export function ObservedDays({ product }: { product: ProductTrendItem }) {
  const { t } = useTranslation()
  if (product.observed_window_days == null) return null
  return (
    <p className="text-xs font-normal text-muted-foreground">
      {t('analytics.observedDays', { n: product.observed_window_days })}
    </p>
  )
}
