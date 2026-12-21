import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, Search } from 'lucide-react'
import { QueryError } from '@/components/QueryError'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { useTranslation } from '@/i18n'
import api, { accountsApi } from '@/services/api'

interface Props {
  accountIds: string[]
  dateRange: { start: string; end: string }
  asin?: string
}

interface SearchTerm {
  account_id: string
  is_active: boolean
  marketplace_country: string
  week_start: string
  week_end: string
  department: string
  search_term: string
  search_frequency_rank: number | null
  asin: string
  rank: number | null
  click_share: number | null
  conversion_share: number | null
}

const limit = 15

export function SearchTerms(props: Props) {
  const { accountIds, dateRange, asin } = props
  // Start at the first page before making a request for a new selection.
  return <WeeklyTerms key={[dateRange.start, dateRange.end, asin, ...accountIds].join('/')} {...props} />
}

function WeeklyTerms({ accountIds, dateRange, asin }: Props) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const title = t('analytics.searchTermsTab')
  const filter = it ? 'Filtra per termine di ricerca' : 'Filter by search term'
  const [draft, setDraft] = useState('')
  const [q, setQuery] = useState('')
  const [includeInactive, setIncludeInactive] = useState(Boolean(asin))
  const [offset, setOffset] = useState(0)
  const { data: accounts = [] } = useQuery({ queryKey: ['accounts'], queryFn: accountsApi.list })
  const names = new Map(accounts.map(account => [account.id, account.account_name]))
  const params = {
    start_date: dateRange.start, end_date: dateRange.end,
    include_inactive: includeInactive,
    account_ids: accountIds.length ? accountIds : undefined, asin, q: q || undefined, offset, limit,
  }
  const query = useQuery({
    queryKey: ['search-terms', params],
    queryFn: async ({ signal }) =>
      (await api.get<{ items: SearchTerm[]; total: number }>('/analytics/search-terms', { params, signal })).data,
    retry: false,
  })
  const rows = query.data?.items ?? []
  const total = query.data?.total ?? 0
  const date = new Intl.DateTimeFormat(language, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
  const number = new Intl.NumberFormat(language, { maximumSignificantDigits: 6 })
  const share = (value: number | null) => value == null ? '—' : number.format(value) + '%'
  const empty = q
    ? (it ? 'Nessun termine corrisponde al filtro.' : 'No search terms match this filter.')
    : (it ? 'Nessun termine disponibile per questa selezione. Prova ad ampliare il periodo o a selezionare un account Seller.'
      : 'No search terms are available for this selection. Try a longer period or select a Seller account.')

  return (
    <Card role="region" aria-label={title}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{it
          ? 'Amazon Brand Analytics mostra le ricerche per cui un ASIN del catalogo è tra i tre prodotti più cliccati. Il report copre le settimane intere da domenica a sabato. Al momento l’importazione automatica è disponibile solo per gli account Seller.'
          : 'Amazon Brand Analytics shows searches where a catalog ASIN was among the three most clicked products. The report covers full weeks from Sunday to Saturday. Automatic imports are currently available for Seller accounts only.'}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={includeInactive} onChange={event => {
            setIncludeInactive(event.target.checked)
            setOffset(0)
          }} />
          {it ? 'Includi i prodotti oggi inattivi' : 'Include currently inactive products'}
        </label>
        <form className="flex flex-wrap items-center gap-2" onSubmit={event => {
          event.preventDefault()
          setQuery(draft.trim())
          setOffset(0)
        }}>
          <Input type="search" aria-label={filter} placeholder={filter} maxLength={500}
            className="h-9 min-w-0 max-w-sm flex-auto basis-56" value={draft} onChange={e => setDraft(e.target.value)} />
          <Button size="sm" type="submit" variant="outline">
            <Search aria-hidden className="mr-2 h-4 w-4" />{t('analytics.perProduct.applySearch')}
          </Button>
          {q && <Button size="sm" type="button" variant="ghost" onClick={() => {
            setDraft('')
            setQuery('')
            setOffset(0)
          }}>{t('common.clear')}</Button>}
        </form>
        {query.isError ? (
          <QueryError message={it ? 'Impossibile caricare i termini di ricerca.' : 'Could not load search terms.'} retry={query.refetch} />
        ) : query.isLoading ? (
          <p role="status" className="text-sm text-muted-foreground">{t('common.loading')}</p>
        ) : !rows.length ? (
          <p role="status" className="text-sm text-muted-foreground">{empty}</p>
        ) : (
          <>
            <div className="overflow-x-auto rounded-md border">
              <table className="w-full min-w-[54rem] text-right text-sm tabular-nums" aria-label={title}>
                <thead className="bg-muted/50 text-xs text-muted-foreground">
                  <tr className="[&>th]:px-3 [&>th]:py-3 [&>th]:font-medium">
                    <th scope="col" className="text-left">{it ? 'Termine di ricerca' : 'Search term'}</th>
                    <th scope="col" className="text-left">Account</th>
                    <th scope="col" className="text-left">{it ? 'Stato attuale' : 'Current listing'}</th>
                    <th scope="col" className="text-left">{it ? 'Settimana' : 'Week'}</th>
                    {!asin && <th scope="col" className="text-left">ASIN</th>}
                    <th scope="col">{it ? 'Posizione per frequenza' : 'Search frequency rank'}</th>
                    <th scope="col">{it ? 'Posizione per clic' : 'Click rank'}</th>
                    <th scope="col">{it ? 'Quota clic' : 'Click share'}</th>
                    <th scope="col">{it ? 'Quota conversioni' : 'Conversion share'}</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, i) => (
                    <tr key={offset + i} className="border-t hover:bg-muted/40 [&>*]:px-3 [&>*]:py-2.5">
                      <th scope="row" className="min-w-36 max-w-xs break-words text-left font-medium">
                        <span>{row.search_term}</span>
                        {row.department && <span className="block text-xs font-normal text-muted-foreground">{row.department}</span>}
                      </th>
                      <td className="max-w-40 break-words text-left">
                        {names.get(row.account_id)}
                        <span className="block text-xs text-muted-foreground">{row.marketplace_country}</span>
                      </td>
                      <td className="text-left">
                        {row.is_active == null ? t('comparison.valueNotAvailable') :
                          t(row.is_active ? 'catalog.products.active' : 'catalog.products.inactive')}
                      </td>
                      <td className="whitespace-nowrap text-left text-xs">
                        <time dateTime={row.week_start}>{date.format(new Date(row.week_start))}</time>
                        <time className="block" dateTime={row.week_end}>{date.format(new Date(row.week_end))}</time>
                      </td>
                      {!asin && <td className="text-left">
                        <Link className="font-mono text-xs text-primary underline underline-offset-2"
                          to={'/analytics/product/' + encodeURIComponent(row.asin)}>{row.asin}</Link>
                      </td>}
                      <td>{row.search_frequency_rank?.toLocaleString(language) ?? '—'}</td>
                      <td>{row.rank ?? '—'}</td>
                      <td>{share(row.click_share)}</td>
                      <td>{share(row.conversion_share)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
              <span role="status">{t('reports.salesRowsShowing', { from: offset + 1, to: offset + rows.length, total })}</span>
              {total > limit && <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={!offset} onClick={() => setOffset(offset - limit)}>
                  <ChevronLeft className="h-4 w-4" aria-hidden />{t('alerts.previousPage')}
                </Button>
                <Button size="sm" variant="outline" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}>
                  {t('alerts.nextPage')}<ChevronRight className="h-4 w-4" aria-hidden />
                </Button>
              </div>}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
