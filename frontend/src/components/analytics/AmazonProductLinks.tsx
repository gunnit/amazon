import { ExternalLink } from 'lucide-react'
import { useTranslation } from '@/i18n'
import { AMAZON_STORES } from '@/lib/amazonStores'

type Props = {
  asin: string
  countries: string[]
  title?: string | null
}

export function AmazonProductLinks({ asin, countries, title }: Props) {
  const { t } = useTranslation()
  const markets = new Set(countries.map(country => country?.toUpperCase()))
  if (markets.has('GB')) markets.add('UK')
  const stores = Object.entries(AMAZON_STORES).filter(([country]) => markets.has(country))
  if (!/^[a-z0-9]{10}$/i.test(asin) || !stores.length) return title || null
  const label = t('marketTracker.openOnAmazon')
  const single = stores.length === 1
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      {!single && <span className="text-muted-foreground">{title || label}</span>}
      {stores.map(([country, domain]) => (
        <a
          key={country}
          href={`https://www.${domain}/dp/${asin.toUpperCase()}`}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`${label} · ${country} · ${title || asin}`}
          className={single && title
            ? 'inline-flex items-center gap-1.5 text-primary hover:underline'
            : 'inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 font-medium text-primary hover:bg-accent'}
        >
          {single ? (title || `${label} · ${country}`) : country}
          <ExternalLink aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
        </a>
      ))}
    </div>
  )
}
