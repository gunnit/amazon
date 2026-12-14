import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useTranslation } from '@/i18n'
import { inkButton } from '@/lib/editorial'
import api from '@/services/api'
import { marketError } from './Helium10MarketSnapshot'

const modes = {
  reverse: ['Cerebro · Keyword per ASIN', 'Cerebro · Keywords by ASIN'],
  related: ['Magnet · Keyword correlate', 'Magnet · Related keywords'],
  volume: ['Andamento delle ricerche', 'Search volume history'],
  products: ['Black Box · Ricerca prodotti', 'Black Box · Product discovery'],
  score: ['Listing Analyzer · Qualità', 'Listing Analyzer · Quality'],
  listing: ['Dati del prodotto', 'Product details'],
  reviews: ['Storico voto e recensioni', 'Ratings and review counts'],
} as const
type Mode = keyof typeof modes
const labels = {
  keyword: ['Parola chiave', 'Keyword'], search_volume: ['Volume ricerche', 'Search volume'],
  organic_rank: ['Pos. organica', 'Organic rank'], sponsored_rank: ['Pos. sponsorizzata', 'Sponsored rank'],
  sponsored_brands_video_rank: ['Pos. video SB', 'SB video rank'], competing_products: ['Prodotti concorrenti', 'Competing products'],
  keyword_sales_weekly: ['Vendite settimanali', 'Weekly sales'], title_density: ['Presenza nei titoli', 'Title density'],
  asin: ['ASIN', 'ASIN'], title: ['Titolo', 'Title'], rating: ['Voto', 'Rating'], review_count: ['Recensioni', 'Reviews'],
  date: ['Data', 'Date'], criterion: ['Criterio Helium 10', 'Helium 10 criterion'], passed: ['Esito', 'Result'],
  price: ['Prezzo locale', 'Local price'], monthly_sales: ['Unità mensili', 'Monthly units'], sales_rank: ['BSR', 'BSR'],
  monthly_revenue: ['Ricavi mensili', 'Monthly revenue'], child_monthly_sales: ['Unità mensili ASIN figlio', 'Monthly child units'],
  number_of_sellers: ['Venditori', 'Sellers'], number_of_videos: ['Video', 'Videos'], number_of_images: ['Immagini', 'Images'],
}
type Column = keyof typeof labels
type Cell = string | number | boolean | null
type Result = {
  rows: Partial<Record<Column, Cell>>[]
  score: number | null
  partial: boolean
  total: number | null
  observed_at: string
  market: string
  query: string
}
const columns: Record<Mode, Column[]> = {
  reverse: ['keyword', 'search_volume', 'organic_rank', 'sponsored_rank', 'sponsored_brands_video_rank', 'competing_products', 'keyword_sales_weekly'],
  related: ['keyword', 'search_volume', 'competing_products', 'title_density', 'keyword_sales_weekly'],
  volume: ['date', 'search_volume'],
  score: ['criterion', 'passed'],
  reviews: ['date', 'review_count', 'rating'],
  products: ['asin', 'title', 'price', 'monthly_sales', 'monthly_revenue', 'review_count', 'rating', 'sales_rank', 'number_of_videos', 'number_of_images', 'number_of_sellers'],
  listing: ['asin', 'title', 'price', 'sales_rank', 'review_count', 'rating', 'child_monthly_sales', 'monthly_sales', 'monthly_revenue', 'number_of_sellers'],
}
const field = 'min-h-10 max-w-full rounded-sm border border-foreground/30 bg-background px-2 text-sm'
const markets = ['IT', 'FR', 'DE', 'ES', 'UK', 'NL', 'US', 'CA', 'MX', 'BR', 'JP', 'IN', 'AU', 'AE', 'SA']

export default function HeliumResearch() {
  const { language } = useTranslation()
  const it = language === 'it'
  const idx = it ? 0 : 1
  const [mode, setMode] = useState<Mode>('reverse')
  const [market, setMarket] = useState('IT')
  const [term, setTerm] = useState('')
  const [minSales, setMinSales] = useState('')
  const [maxReviews, setMaxReviews] = useState('')
  const asin = ['score', 'reviews', 'reverse', 'listing'].includes(mode)
  const query = term.trim()
  const invalid = (value: string) => value !== '' && (!/^\d+$/.test(value) || Number(value) > 10000000)
  const valid = (asin ? /^[a-z0-9]{10}$/i.test(query) : !!query) &&
    (mode !== 'products' || (!invalid(minSales) && !invalid(maxReviews)))
  const search = useMutation({
    mutationFn: async () => (await api.post<Result>('/brand-analysis/helium10/research', {
      mode, market, query,
      ...(mode === 'products' && minSales !== '' ? { min_sales: Number(minSales) } : {}),
      ...(mode === 'products' && maxReviews !== '' ? { max_reviews: Number(maxReviews) } : {}),
    }, { timeout: 90000 })).data,
    retry: false,
  })
  const results = search.data
  const choose = (next: Mode) => {
    search.reset()
    setMode(next)
    if (asin !== ['score', 'reviews', 'reverse', 'listing'].includes(next)) setTerm('')
  }
  const header = (key: Column) => labels[key][idx]
  const display = (cell: Cell | undefined) => {
    if (cell == null) return '—'
    if (typeof cell === 'boolean') return cell ? (it ? 'Superato' : 'Passed') : (it ? 'Da rivedere' : 'Review')
    if (typeof cell === 'number') return cell.toLocaleString(it ? 'it-IT' : 'en-GB')
    return cell
  }
  const exportCsv = () => {
    if (!results) return
    const quote = (s: string) => '"' + (/^[=+@-]/.test(s.trimStart()) ? "'" : '') + s.replace(/"/g, '""') + '"'
    const records = [
      ['Helium 10', 'Marketplace', 'Query', ...columns[mode].map(header)],
      ...results.rows.map(row => [results.observed_at, results.market, results.query, ...columns[mode].map(key => display(row[key]))]),
    ]
    const csv = records.map(row => row.map(quote).join(';')).join('\r\n')
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8' }))
    link.download = `helium10-${market}-${mode}.csv`
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1500)
  }
  return (
    <section className="mt-5 min-w-0 space-y-3 border-t border-foreground/15 pt-5">
      <h3 className="font-semibold">{it ? 'Ricerca prodotti e parole chiave' : 'Product and keyword research'}</h3>
      <p className="text-xs leading-5 text-muted-foreground">
        {it ? 'Dati e stime Helium 10. Ogni nuova ricerca utilizza la quota. Fino a 50 risultati per ricerca, importi nella valuta del mercato.' :
          'Helium 10 data and estimates. New searches use quota. Up to 50 results per search, with amounts in local currency.'}
      </p>
      <fieldset disabled={search.isPending} className="flex min-w-0 flex-wrap items-end gap-3">
        <label className="grid min-w-0 gap-1 text-xs">{it ? 'Funzione' : 'Research tool'}
          <select className={field} value={mode} onChange={e => choose(e.target.value as Mode)}>
            {(Object.keys(modes) as Mode[]).map(k => <option key={k} value={k}>{modes[k][idx]}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs">Marketplace
          <select className={field} value={market} onChange={e => { search.reset(); setMarket(e.target.value) }}>
            {markets.map(m => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        <label className="grid min-w-[135px] flex-1 gap-1 text-xs">
          {asin ? 'ASIN' : mode === 'products' ? (it ? 'Testo nel titolo' : 'Title contains') : (it ? 'Parola chiave' : 'Keyword')}
          <Input className="h-10" value={term} maxLength={asin ? 10 : 100} autoComplete="off"
            placeholder={asin ? (it ? '10 caratteri' : '10 characters') : (it ? 'Es. riso' : 'e.g. rice')}
            onChange={e => { search.reset(); setTerm(e.target.value) }}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); if (valid && !search.isPending) search.mutate() } }} />
        </label>
        {mode === 'products' && <>
          <label className="grid gap-1 text-xs">{it ? 'Unità mensili min.' : 'Min monthly units'}
            <Input className="h-10 w-32" type="number" min={0} value={minSales} onChange={e => { search.reset(); setMinSales(e.target.value) }} />
          </label>
          <label className="grid gap-1 text-xs">{it ? 'Recensioni max.' : 'Max reviews'}
            <Input className="h-10 w-32" type="number" min={0} value={maxReviews} onChange={e => { search.reset(); setMaxReviews(e.target.value) }} />
          </label>
        </>}
        <Button type="button" className={inkButton} disabled={!valid || search.isPending} onClick={() => search.mutate()}>
          {search.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {it ? 'Cerca su Helium 10' : 'Search Helium 10'}
        </Button>
      </fieldset>
      {search.isError && <p role="alert" className="text-sm text-destructive">
        {marketError(isAxiosError(search.error) ? search.error.response?.data?.detail : null, it)}
      </p>}
      {results && <>
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm" role="status">
          <strong>{results.query} · {results.market} · {results.rows.length}{results.total != null && ' / ' + results.total} {it ? 'risultati' : 'results'}
            {results.partial && (it ? ' (campione parziale)' : ' (partial sample)')}
            {results.score != null && ' · LQS ' + display(results.score) + '/10'}
          </strong>
          {results.rows.length > 0 && <Button type="button" variant="outline" size="sm" onClick={exportCsv}>{it ? 'Scarica CSV' : 'Download CSV'}</Button>}
        </div>
        {mode === 'volume' && <p className="text-xs">{it ? 'Ogni settimana misura le ricerche dei 30 giorni precedenti.' : 'Weekly observations reflect the preceding 30 days.'}</p>}
        {mode === 'score' && <p className="text-xs">{it ? 'I criteri Helium 10 possono differire dalle regole del catalogo.' : 'Helium 10 criteria may differ from your catalog rules.'}</p>}
        {results.rows.length > 0 && <div className="max-h-96 max-w-full overflow-auto rounded-sm border" tabIndex={0}>
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 bg-muted"><tr>
              {columns[mode].map(k => <th scope="col" className="whitespace-nowrap px-3 py-2" key={k}>{header(k)}</th>)}
            </tr></thead>
            <tbody>{results.rows.map((row, i) => <tr key={i} className="border-t">
              {columns[mode].map(k => <td key={k} className={['title', 'criterion', 'keyword'].includes(k) ? 'min-w-[13rem] break-words px-3 py-2' : 'whitespace-nowrap px-3 py-2 tabular-nums'}>{display(row[k])}</td>)}
            </tr>)}</tbody>
          </table>
        </div>}
      </>}
    </section>
  )
}
