import { useContext, type ReactNode } from 'react'
import { useTranslation } from '@/i18n'
import { formatMarketPrice, isUsablePrice, ResearchMarketplace } from '@/lib/market-research'
import type { MarketSearchResult } from '@/types'

const fields = ['price', 'review_count', 'rating'] as const
type Field = typeof fields[number]
const labels = { price: 'marketResearch.price', review_count: 'marketResearch.reviews', rating: 'marketResearch.rating' }
const priceHints = {
  pricing_forbidden: 'marketResearch.priceUnavailablePricingForbidden',
  pricing_unsupported_account_type: 'marketResearch.priceUnavailableVendor',
  pricing_throttled: 'marketResearch.priceUnavailableThrottled',
  pricing_failed: 'marketResearch.priceUnavailablePricingFailed',
  price_unreliable: 'marketResearch.priceUnreliableHint',
  invalid_price: 'marketResearch.priceUnavailableInvalid',
  api_no_price: 'marketResearch.priceUnavailableApiNoPrice',
}

type Props = { product: MarketSearchResult; rows?: MarketSearchResult[] }

/** The same price guard and field-specific attribution in tables, detail and saved reports. */
export function MarketMetric({ product, rows = [product], field }: Props & { field: Field }) {
  const { t, language } = useTranslation()
  const market = useContext(ResearchMarketplace)
  const value = product[field]
  const unreliable = field === 'price' && (product.price_unreliable || (value != null && !isUsablePrice(value, rows)))
  if (value == null || unreliable) {
    const reason = product.price_unavailable_reason
    const hint = field === 'price' && (reason || unreliable)
      ? priceHints[reason || 'price_unreliable']
      : 'marketTracker.metricsMissing'
    return (
      <span className="text-sm font-normal text-muted-foreground" title={t(hint)}>
        {t(unreliable ? 'marketResearch.priceUnreliable' : 'marketResearch.noData')}
      </span>
    )
  }

  const locale = language === 'it' ? 'it-IT' : 'en-US'
  const source = product.metric_sources?.[field] ?? (product.helium10_fields?.includes(field) ? 'helium10' : null)
  const date = product.metric_dates?.[field]
  const sourceKey = 'marketTracker.source.' + source
  const caption = [
    source && t(sourceKey) !== sourceKey && t(sourceKey),
    date && Number.isFinite(Date.parse(date)) && new Date(date).toLocaleDateString(locale, {
      day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
    }),
  ].filter(Boolean).join(' · ')
  return (
    <span className="inline-flex flex-col gap-0.5 tabular-nums" title={caption || undefined}>
      <span className="whitespace-nowrap">
        {field === 'price' ? formatMarketPrice(value, market) : field === 'rating'
          ? value.toLocaleString(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
          : value.toLocaleString(locale)}
      </span>
      {caption && <span className="font-sans text-xs font-normal text-muted-foreground">{caption}</span>}
    </span>
  )
}

export function hasMarketEstimates(product: MarketSearchResult) {
  return (['estimated_monthly_sales', 'estimated_revenue'] as const).some(
    key => product.helium10_fields?.includes(key) && Number.isFinite(product[key]),
  )
}

export function MarketEstimates({ product }: Props) {
  const { language } = useTranslation()
  const market = useContext(ResearchMarketplace)
  const it = language === 'it'
  const values = []
  if (product.helium10_fields?.includes('estimated_monthly_sales') && product.estimated_monthly_sales != null) {
    values.push(product.estimated_monthly_sales.toLocaleString(it ? 'it-IT' : 'en-US') + (it ? ' unità/mese' : ' units/month'))
  }
  if (product.helium10_fields?.includes('estimated_revenue') && product.estimated_revenue != null) {
    values.push(formatMarketPrice(product.estimated_revenue, market) + (it ? ' di fatturato' : ' revenue'))
  }
  return <span className="text-xs tabular-nums">{values.join(' · ') || '—'}</span>
}

export default function ProductMetrics({ product, rows, priceNote, bsr }: Props & { priceNote?: ReactNode; bsr?: ReactNode }) {
  const { t, language } = useTranslation()
  const priceReason = product.price_unavailable_reason
  const status = 'marketTracker.enrichment.' + product.enrichment_status
  const missing = fields.some(field => product[field] == null)
  return (
    <div className="space-y-2">
      <dl className={bsr ? 'grid grid-cols-2 gap-3' : 'grid grid-cols-1 gap-2 sm:grid-cols-3'}>
        {fields.map(field => (
          <div key={field} className="space-y-1 rounded-lg border bg-background p-3">
            <dt className="text-xs text-muted-foreground">{t(labels[field])}</dt>
            <dd className="text-lg font-bold">
              <MarketMetric product={product} rows={rows} field={field} />
              {field === 'price' && priceNote}
            </dd>
          </div>
        ))}
        {bsr}
      </dl>
      {hasMarketEstimates(product) && (
        <p className="text-xs text-muted-foreground">
          {language === 'it' ? 'Stime Helium 10' : 'Helium 10 estimates'} · <MarketEstimates product={product} />
        </p>
      )}
      {product.price == null && priceReason && (
        <p className="text-xs text-muted-foreground">{t(priceHints[priceReason])}</p>
      )}
      {missing && (
        <p className="text-xs text-muted-foreground">
          {product.enrichment_status && t(status) !== status ? t(status) : t('marketTracker.metricsMissing')}
        </p>
      )}
    </div>
  )
}
