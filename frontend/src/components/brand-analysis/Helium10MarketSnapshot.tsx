import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { Loader2 } from 'lucide-react'
import { ReportTable, type ReportColumn } from '@/components/shared/ReportTable'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useTranslation } from '@/i18n'
import { eyebrow, inkButton } from '@/lib/editorial'
import { brandAnalysisApi, type Helium10Product, type Helium10Snapshot } from '@/services/api'

export function marketError(code: unknown, it: boolean) {
  switch (code) {
    case 'helium10_quota':
      return it ? 'Limite di richieste Helium 10 raggiunto. Controlla la quota prima di riprovare.'
        : 'Helium 10 request limit reached. Check the quota before retrying.'
    case 'helium10_auth':
      return it ? 'Aggiorna i mercati per rinnovare il collegamento a Helium 10.'
        : 'Refresh the market list to reconnect Helium 10.'
    case 'helium10_market_missing':
      return it ? 'Mercato non disponibile. Aggiorna i mercati e ripeti la selezione.'
        : 'Market unavailable. Refresh the market list and select a market again.'
    case 'helium10_incomplete':
      return it ? 'Helium 10 ha restituito dati incompleti. I totali non sono disponibili.'
        : 'Helium 10 returned incomplete data. Totals are unavailable.'
    default:
      return it ? 'Helium 10 non è disponibile al momento. Riprova tra poco.'
        : 'Helium 10 is temporarily unavailable. Try again shortly.'
  }
}

const field = 'min-h-10 max-w-full rounded-sm border border-foreground/30 bg-background px-3 text-sm'

export function Helium10MarketSnapshot({ marketId }: { marketId: number }) {
  const { language } = useTranslation()
  const it = language === 'it'
  const [days, setDays] = useState<28 | 91>(28)
  const snapshot = useMutation({
    mutationFn: () => brandAnalysisApi.helium10Snapshot(marketId, days),
    retry: false,
  })
  const error = isAxiosError(snapshot.error) ? snapshot.error.response?.data?.detail : null

  return (
    <section className="mt-2 w-full min-w-0 space-y-4 border-t pt-4">
      <div className="flex flex-wrap items-center gap-3">
        <select className={field} aria-label={it ? 'Periodo Helium 10' : 'Helium 10 period'}
          value={days} disabled={snapshot.isPending}
          onChange={event => {
            snapshot.reset()
            setDays(event.target.value === '91' ? 91 : 28)
          }}>
          <option value="28">{it ? 'Ultimi 28 giorni disponibili' : 'Latest 28 available days'}</option>
          <option value="91">{it ? 'Ultimi 91 giorni disponibili' : 'Latest 91 available days'}</option>
        </select>
        <Button className={inkButton} disabled={snapshot.isPending} onClick={() => snapshot.mutate()}>
          {snapshot.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {it ? 'Analizza mercato' : 'Analyze market'}
        </Button>
        <span className="text-xs text-muted-foreground">
          {it ? 'La richiesta utilizza la quota Helium 10.' : 'This request uses your Helium 10 quota.'}
        </span>
      </div>
      {snapshot.isError && <p role="alert" className="text-sm text-destructive">{marketError(error, it)}</p>}
      {snapshot.data && <MarketResults data={snapshot.data} it={it} />}
    </section>
  )
}

const PAGE_SIZE = 10

function MarketResults({ data, it }: { data: Helium10Snapshot; it: boolean }) {
  const [brand, setBrand] = useState('')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const [sort, setSort] = useState<'revenue' | 'units' | 'reviews'>('revenue')
  const locale = it ? 'it-IT' : 'en-GB'
  const money = new Intl.NumberFormat(locale, data.currency
    ? { style: 'currency', currency: data.currency }
    : { maximumFractionDigits: 2 })
  const num = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })
  const date = (value: string) => new Date(value + 'T00:00:00').toLocaleDateString(locale)
  const brands = [...new Set(data.products.flatMap(p => p.brand ? [p.brand] : []))].sort((a, b) => a.localeCompare(b))
  const term = query.toLowerCase().trim()
  const rows = data.products.filter(row => (!brand || row.brand === brand)
    && [row.asin, row.product_name, row.brand].some(value => value?.toLowerCase().includes(term)))
    .sort((a, b) => (b[sort] ?? -1) - (a[sort] ?? -1))
  const sales = rows.reduce((sum, p) => sum + p.revenue, 0)
  const share = data.total_revenue ? sales / data.total_revenue : null
  const metrics = [
    ['ASIN', rows.length + ' / ' + data.products.length],
    [it ? 'Unità stimate' : 'Estimated units', num.format(rows.reduce((sum, p) => sum + p.units, 0))],
    [it ? 'Vendite stimate' : 'Estimated revenue', money.format(sales)],
    [it ? 'Quota vendite' : 'Revenue share', share == null ? '—' : num.format(100 * share) + '%'],
    [it ? 'ASIN con dato recensioni' : 'ASINs with review counts', rows.filter(p => p.reviews != null).length + ' / ' + rows.length],
  ]
  const columns: ReportColumn<Helium10Product>[] = [
    { id: 'asin', header: it ? 'Prodotto' : 'Product', cell: p => (
      <div className="min-w-0">
        <p className="line-clamp-2 text-sm" title={p.product_name}>{p.product_name}</p>
        <p className="text-xs text-muted-foreground">{[p.asin, p.brand].filter(Boolean).join(' · ')}</p>
      </div>
    ) },
    { id: 'price', header: it ? 'Prezzo' : 'Price', cell: p => p.price != null ? money.format(p.price) : '—' },
    { id: 'units', header: it ? 'Unità' : 'Units', cell: p => num.format(p.units) },
    { id: 'revenue', header: it ? 'Vendite' : 'Revenue', cell: p => money.format(p.revenue) },
    { id: 'sellers', header: it ? 'Venditori' : 'Sellers', cell: p => p.sellers ?? '—' },
    { id: 'rating', header: it ? 'Voto' : 'Rating', cell: p => p.rating != null ? num.format(p.rating) : '—' },
    { id: 'reviews', header: it ? 'Recensioni' : 'Reviews', cell: p => p.reviews != null ? num.format(p.reviews) : '—' },
  ]
  const controls = columns.map((col, i) => i ? { ...col, hideOnMobile: true, align: 'right' as const } : col)
  return (
    <div className="space-y-4">
      <div>
        <p className="font-medium">{data.market_name} · {data.marketplace} · {date(data.start_date)} – {date(data.end_date)}</p>
        <p className="mt-1 text-sm text-muted-foreground">
          {it ? 'Stime Market Tracker 360. La quota confronta le vendite dei prodotti filtrati con tutto il mercato selezionato. Il numero di recensioni è cumulativo.'
            : 'Market Tracker 360 estimates. Share compares filtered revenue with the whole selected market. Review counts are cumulative.'}
        </p>
      </div>
      {!data.products.length ? <p>{it ? 'Nessun prodotto nel periodo.' : 'No products in this period.'}</p> : (
        <>
          <div className="flex flex-wrap gap-2">
            <select className={field} aria-label={it ? 'Filtra per marchio' : 'Filter by brand'}
              value={brand} onChange={e => { setBrand(e.target.value); setPage(0) }}>
              <option value="">{it ? 'Tutti i marchi' : 'All brands'}</option>
              {brands.map(name => <option key={name}>{name}</option>)}
            </select>
            <Input className="w-full max-w-xs" value={query} aria-label={it ? 'Cerca prodotto' : 'Find product'}
              placeholder={it ? 'Cerca per ASIN, nome o marchio' : 'Search ASIN, title or brand'}
              onChange={e => { setQuery(e.target.value); setPage(0) }} />
            <select className={field} value={sort} aria-label={it ? 'Ordina per' : 'Sort by'}
              onChange={e => { setSort(e.target.value as typeof sort); setPage(0) }}>
              <option value="revenue">{it ? 'Più vendite' : 'Highest revenue'}</option>
              <option value="units">{it ? 'Più unità' : 'Most units'}</option>
              <option value="reviews">{it ? 'Più recensioni' : 'Most reviews'}</option>
            </select>
          </div>
          {rows.length ? (
            <>
              <dl className="grid grid-cols-2 gap-3 border-y py-4 xl:grid-cols-5">
                {metrics.map(([label, value]) => (
                  <div key={label}>
                    <dt className={eyebrow}>{label}</dt>
                    <dd className="mt-2 break-words text-lg font-medium tabular-nums">{value}</dd>
                  </div>
                ))}
              </dl>
              <ReportTable columns={controls} rows={rows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)}
                rowKey={p => p.asin} />
              {rows.length > PAGE_SIZE && (
                <div className="flex flex-wrap items-center justify-end gap-3 text-sm">
                  <Button variant="outline" size="sm" disabled={page === 0} onClick={() => setPage(page - 1)}>
                    {it ? 'Indietro' : 'Back'}
                  </Button>
                  {page + 1} / {Math.ceil(rows.length / PAGE_SIZE)}
                  <Button variant="outline" size="sm" disabled={(page + 1) * PAGE_SIZE >= rows.length} onClick={() => setPage(page + 1)}>
                    {it ? 'Avanti' : 'Next'}
                  </Button>
                </div>
              )}
            </>
          ) : <p>{it ? 'Nessun prodotto corrisponde ai filtri.' : 'No products match your filters.'}</p>}
        </>
      )}
    </div>
  )
}
