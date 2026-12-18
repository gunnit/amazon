import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { ChevronLeft, ChevronRight, Download, Loader2, RefreshCw } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { useTranslation } from '@/i18n'
import { downloadBlob } from '@/lib/utils'
import api from '@/services/api'
import { useAuthStore } from '@/store/authStore'
import type { AmazonAccount } from '@/types'

const metrics = {
  traffic: ['glance_views', 'ordered_units', 'conversion_pct'],
  margin: ['net_ppm'],
  forecast: ['mean', 'p70', 'p80', 'p90'],
} as const
type Kind = keyof typeof metrics
type Metric = typeof metrics[Kind][number]
type ReportRow = {
  asin: string | null
  start_date: string
  end_date: string
  generated_on?: string | null
} & Partial<Record<Metric, number | null>>
type Report = {
  kind: Kind
  status: 'none' | 'pending' | 'ready' | 'error'
  updated_at: string | null
  error: string | null
  rows: ReportRow[]
  recent?: RecentReport[]
}
type Period = { start_date: string; end_date: string }
type RecentReport = Period & { kind: 'traffic' | 'margin'; status: 'ready' | 'pending' | 'error' }
const dayMs = 86_400_000
const pageSize = 15

// Amazon report days use PST, independent of the browser's local day.
function reportDate(daysAgo: number) {
  return new Date(Date.now() - 8 * 3_600_000 - daysAgo * dayMs).toISOString().slice(0, 10)
}

function Table({ report, market }: { report: Report; market: string }) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const [filter, setFilter] = useState('')
  const [page, setPage] = useState(0)
  const term = filter.trim().toUpperCase()
  const rows = term ? report.rows.filter(row => row.asin?.toUpperCase().includes(term)) : report.rows
  const first = Math.max(0, Math.min(page, Math.ceil(rows.length / pageSize) - 1)) * pageSize
  const last = Math.min(first + pageSize, rows.length)
  const labels: Record<Metric, string> = {
    glance_views: 'Glance Views', ordered_units: it ? 'Unità ordinate' : 'Ordered units',
    conversion_pct: it ? 'Conversione %' : 'Conversion %', net_ppm: 'Net PPM %',
    mean: it ? 'Media' : 'Mean', p70: 'P70', p80: 'P80', p90: 'P90',
  }
  const columns = metrics[report.kind]
  const aggregate = it ? 'Totale Amazon' : 'Amazon total'
  const numbers = new Intl.NumberFormat(it ? 'it-IT' : 'en-US', { maximumFractionDigits: 2 })

  const exportRows = () => {
    function cell(value: string | number | null | undefined) {
      if (value == null) return ''
      if (typeof value === 'number') return it ? String(value).replace('.', ',') : String(value)
      const safe = /^[=+@-]/.test(value.trimStart()) ? "'" + value : value
      return '"' + safe.replace(/"/g, '""') + '"'
    }
    const forecast = report.kind === 'forecast'
    const records = [
      ['Marketplace', 'ASIN', it ? 'Dal (PST)' : 'From (PST)', it ? 'Al (PST)' : 'To (PST)',
        ...(forecast ? [it ? 'Data di emissione' : 'Issued on'] : []), ...columns.map(key => labels[key])],
      ...rows.map(row => [market, row.asin ?? aggregate, row.start_date, row.end_date,
        ...(forecast ? [row.generated_on] : []), ...columns.map(key => row[key])]),
    ]
    const csv = records.map(record => record.map(cell).join(it ? ';' : ',')).join('\r\n')
    downloadBlob(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8' }), 'vendor-' + report.kind + '-' + market + '.csv')
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Input type="search" className="h-9 max-w-xs" maxLength={20} value={filter}
          aria-label={it ? 'Filtra per ASIN' : 'Filter by ASIN'} placeholder={it ? 'Filtra per ASIN' : 'Filter by ASIN'}
          onChange={event => { setFilter(event.target.value); setPage(0) }} />
        <Button size="sm" variant="outline" disabled={!rows.length} onClick={exportRows}>
          <Download className="mr-2 h-4 w-4" aria-hidden />{it ? 'Scarica CSV' : 'Download CSV'} ({rows.length})
        </Button>
      </div>
      {rows.length ? <>
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
            <thead className="bg-muted/50 text-xs text-muted-foreground">
              <tr className="[&>th]:px-4 [&>th]:py-3 [&>th]:font-medium">
                <th scope="col" className="text-left">ASIN</th>
                <th scope="col" className="text-left">{it ? 'Periodo (PST)' : 'Period (PST)'}</th>
                {columns.map(key => <th key={key} scope="col">{labels[key]}</th>)}
              </tr>
            </thead>
            <tbody>
              {rows.slice(first, last).map((row, i) => (
                <tr key={first + i} className="border-t hover:bg-muted/40 data-[total=true]:bg-muted/50 data-[total=true]:font-semibold [&>*]:px-4 [&>*]:py-2.5"
                  data-total={row.asin == null}>
                  <th scope="row" className="text-left font-medium">{row.asin ?? aggregate}</th>
                  <td className="text-left">{row.start_date}{row.end_date !== row.start_date && ' – ' + row.end_date}</td>
                  {columns.map(key => {
                    const value = row[key]
                    const percent = key === 'conversion_pct' || key === 'net_ppm'
                    return <td key={key}>{value == null ? '—' : numbers.format(value) + (percent ? '%' : '')}</td>
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>{t('reports.salesRowsShowing', { from: first + 1, to: last, total: rows.length })}</span>
          {rows.length > pageSize && <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={!first} onClick={() => setPage(first / pageSize - 1)}>
              <ChevronLeft className="h-4 w-4" aria-hidden />{t('alerts.previousPage')}
            </Button>
            <Button size="sm" variant="outline" disabled={last === rows.length} onClick={() => setPage(first / pageSize + 1)}>
              {t('alerts.nextPage')}<ChevronRight className="h-4 w-4" aria-hidden />
            </Button>
          </div>}
        </div>
      </> : <p className="text-sm text-muted-foreground">{it ? 'Nessun ASIN corrispondente.' : 'No matching ASINs.'}</p>}
    </div>
  )
}

function temporaryFailure(error: unknown) {
  if (!isAxiosError(error)) return false
  const status = error.response?.status
  return status == null || status === 408 || status === 429 || status >= 500
}

function reportError(code: string | null | undefined, it: boolean) {
  switch (code) {
    case 'MISSING_CREDENTIALS':
    case 'AUTH_FAILED':
      return it ? 'Verifica le autorizzazioni Vendor per questo account.' : 'Check Vendor permissions for this account.'
    case 'VENDOR_MARKETPLACE_MISMATCH':
    case 'INVALID_MARKETPLACE':
      return it ? 'Verifica il collegamento Vendor per questo paese nella pagina Account.' :
        'Check the Vendor connection for this country on the Accounts page.'
    case 'REPORT_CANCELLED':
      return it ? 'Amazon ha annullato il report. Prova un altro periodo.' :
        'Amazon cancelled the report. Try a different period.'
    case 'REPORT_FATAL':
      return it ? 'Amazon non ha generato il report. Prova un periodo meno recente.' :
        'Amazon could not generate the report. Try an earlier period.'
    case 'REPORT_SCOPE_MISMATCH':
    case 'REPORT_DOCUMENT_INVALID':
      return it ? 'I dati ricevuti da Amazon non hanno superato i controlli. Contatta l’assistenza.' :
        'The data from Amazon failed validation. Contact support.'
    default:
      return it ? 'Report non disponibile. Riprova più tardi.' : 'Report unavailable. Try again later.'
  }
}

function ReportResults({ account, kind, period, onOpen }: {
  account: AmazonAccount
  kind: Kind
  period?: Period
  onOpen: (report: RecentReport) => void
}) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const organization = useAuthStore(state => state.organization)
  const canRequest = organization?.my_role === 'admin' || organization?.my_role === 'member'
  const client = useQueryClient()
  const path = '/reports/vendor-insights/' + encodeURIComponent(account.id)
  const params = { kind, ...period }
  const queryKey = ['vendor-insights', organization?.id, account.id, params]
  const request = useMutation({
    mutationKey: queryKey,
    mutationFn: async () => (await api.post<Report>(path, null, { params, timeout: 90000 })).data,
    onMutate: () => client.cancelQueries({ queryKey }),
    onSuccess: data => {
      if (client.getQueryState(queryKey)) client.setQueryData<Report>(queryKey, previous => ({
        ...data, recent: data.recent ?? (data.status === 'error' ? [] : previous?.recent),
      }))
    },
    onError: error => {
      // A timeout can follow an accepted request. Read the receipt when the
      // query is enabled again, without ever automatically repeating the POST.
      if (temporaryFailure(error)) return client.invalidateQueries({ queryKey, exact: true, refetchType: 'none' })
    },
    retry: false,
  })
  const stored = useQuery({
    queryKey,
    queryFn: async ({ signal }) => (await api.get<Report>(path, { params, signal })).data,
    enabled: !request.isPending,
    gcTime: 0,
    retry: (failures, error) => failures < 1 && temporaryFailure(error),
    refetchOnWindowFocus: query => query.state.data?.status === 'pending' ? 'always' : false,
    refetchInterval: query => {
      if (query.state.data?.status !== 'pending') return false
      if (!query.state.error) return 5000
      return temporaryFailure(query.state.error) ? 15000 : false
    },
  })
  const data = stored.data
  const busy = stored.isFetching || request.isPending
  const pending = data?.status === 'pending'
  const checkingAgain = pending && stored.isError && temporaryFailure(stored.error)
  const requestFailed = request.isError && (!temporaryFailure(request.error) || data?.status === 'none')
  const failed = (stored.isError && !checkingAgain) || requestFailed || data?.status === 'error' || (data && data.kind !== kind)
  const recent = data?.kind === kind && !stored.isError ? data.recent ?? [] : []
  const statusNames = it
    ? { ready: 'Disponibile', pending: 'In preparazione', error: 'Errore' }
    : { ready: 'Ready', pending: 'Preparing', error: 'Error' }
  const matchesSelection = (item: RecentReport) =>
    item.kind === kind && item.start_date === period?.start_date && item.end_date === period?.end_date
  const currentStatus = data?.status === 'none' ? undefined : data?.status
  const refresh = () => {
    request.reset()
    void stored.refetch()
  }
  const timestamp = data?.updated_at ? new Date(data.updated_at) : null
  const generated = kind === 'forecast' && data?.rows[0]?.generated_on
  const days = period ? 1 + (Date.parse(period.end_date) - Date.parse(period.start_date)) / dayMs : 0
  const observed = data?.status === 'ready' && period
    ? new Set(data.rows.filter(row => row.asin == null).map(row => row.start_date)).size
    : null
  return (
    <div className="space-y-4 border-t pt-4">
      {recent.length > 0 && <label className="grid max-w-full gap-1 text-xs font-medium sm:w-fit">
        {it ? 'Report recenti' : 'Recent reports'}
        <select className="h-10 min-w-0 max-w-full rounded-md border bg-background px-3 text-sm"
          value="" disabled={request.isPending} onChange={event => {
            const item = recent[Number(event.target.value)]
            if (matchesSelection(item)) refresh()
            else onOpen(item)
          }}>
          <option value="" disabled>{it ? 'Apri un report' : 'Open a report'} ({recent.length})</option>
          {recent.map((item, index) => (
            <option key={[item.kind, item.start_date, item.end_date].join('/')} value={index}>
              {item.kind === 'margin' ? 'Net PPM' : it ? 'Traffico' : 'Traffic'} · {item.start_date} – {item.end_date}
              {' · '}{statusNames[matchesSelection(item) && currentStatus ? currentStatus : item.status]}
            </option>
          ))}
        </select>
      </label>}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div role="status" className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
          {request.isPending ? (it ? 'Richiesta in corso…' : 'Requesting report…') :
            stored.isLoading ? t('common.loading') :
              checkingAgain ? (it ? 'Verifica interrotta. Nuovo tentativo automatico in corso.' : 'Status check interrupted. Retrying automatically.') :
              !failed && pending ? (it ? 'Amazon sta preparando il report. Controllo automatico attivo. Puoi tornare tra qualche minuto e aprire Report recenti.' :
                'Amazon is preparing the report. Checking automatically. You can return in a few minutes and open Recent reports.') :
                !failed && data?.status === 'ready' ? <Badge variant="secondary">{it ? 'Disponibile' : 'Ready'}</Badge> : null}
          {!failed && timestamp && Number.isFinite(timestamp.getTime()) &&
            <span>{it ? 'Aggiornato' : 'Updated'} {timestamp.toLocaleString(it ? 'it-IT' : 'en-GB', { timeZone: 'UTC' })} UTC</span>}
          {!failed && generated && <span>{it ? 'Emissione Amazon' : 'Issued by Amazon'} · {generated}</span>}
          {!failed && observed != null && <span>{it ? 'Giorni con totali' : 'Days with totals'} · {observed}/{days}</span>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={refresh}>
            <RefreshCw className="mr-2 h-4 w-4" aria-hidden />{it ? 'Ricarica' : 'Refresh'}
          </Button>
          {canRequest && <Button size="sm" disabled={busy} onClick={() => request.mutate()}>
            {pending ? (it ? 'Verifica su Amazon' : 'Check with Amazon') : (it ? 'Richiedi ad Amazon' : 'Request from Amazon')}
          </Button>}
        </div>
      </div>
      {failed ? (
        <Alert variant="destructive"><AlertDescription>
          {stored.isError || requestFailed
            ? it ? 'Impossibile verificare lo stato. Usa Ricarica prima di inviare una nuova richiesta.' :
              'Could not confirm the report status. Use Refresh before making a new request.'
            : reportError(data?.error, it)}
        </AlertDescription></Alert>
      ) : !request.isPending && data?.status === 'none' ? (
        <p className="text-sm text-muted-foreground">
          <span>{it ? 'Nessun report salvato per questa selezione.' : 'No stored report for this selection.'}</span>
          {canRequest
            ? it ? ' Usa “Richiedi ad Amazon” per questo periodo. “Ricarica” controlla solo le richieste già inviate.' :
              ' Choose “Request from Amazon” for this period. “Refresh” only checks existing requests.'
            : it ? ' Chiedi a un membro o amministratore di richiederlo.' : ' Ask a member or admin to request one.'}
        </p>
      ) : data?.status === 'ready' && (
        data.rows.length ? <Table report={data} market={account.marketplace_country} /> :
          <p className="text-sm text-muted-foreground">{it ? 'Amazon non ha restituito righe.' : 'Amazon returned no rows.'}</p>
      )}
    </div>
  )
}

export function VendorReportPanel({ accounts, selectedIds }: { accounts: AmazonAccount[]; selectedIds: string[] }) {
  const { language } = useTranslation()
  const it = language === 'it'
  const vendors = accounts.filter(account => account.is_active && account.account_type === 'vendor')
  const [choice, setChoice] = useState<string>()
  const [kind, setKind] = useState<Kind>('traffic')
  const [start, setStart] = useState(() => reportDate(10))
  const [end, setEnd] = useState(() => reportDate(4))
  const initial = selectedIds.length === 1 ? selectedIds[0] : !selectedIds.length && vendors.length === 1 ? vendors[0].id : ''
  const account = vendors.find(vendor => vendor.id === (choice ?? initial))
  const days = 1 + (Date.parse(end) - Date.parse(start)) / dayMs
  const earliest = reportDate(1460)
  const latest = reportDate(1)
  const forecast = kind === 'forecast'
  const valid = forecast || (days >= 1 && days <= 15 && start >= earliest && end <= latest)
  const period = forecast ? undefined : { start_date: start, end_date: end }
  const names: Record<Kind, string> = {
    traffic: it ? 'Traffico' : 'Traffic', margin: 'Net PPM', forecast: it ? 'Previsioni' : 'Forecast',
  }
  const notes: Record<Kind, string> = {
    traffic: it
      ? 'Conversione = unità ordinate ÷ Glance Views. Il trattino indica che mancano ordini confrontabili per lo stesso giorno e ASIN o che le visualizzazioni sono zero.'
      : 'Conversion = ordered units ÷ Glance Views. A dash means no matching order data for that day and ASIN or zero views.',
    margin: it ? 'Margine netto percentuale del prodotto dichiarato da Amazon.' : 'Net pure product margin reported by Amazon.',
    forecast: it
      ? 'Ultima previsione di domanda Amazon in unità. P70, P80 e P90 indicano i percentili della domanda prevista.'
      : 'Latest Amazon demand forecast in units. P70, P80 and P90 are percentiles of forecast demand.',
  }
  return (
    <Card>
      <CardHeader className="pb-4">
        <CardTitle className="text-lg">Amazon Vendor Retail Analytics</CardTitle>
        <CardDescription>{it ? 'Un account Vendor alla volta. Questi filtri valgono solo per i report Vendor.' :
          'One Vendor account at a time. These filters apply only to Vendor reports.'}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {!vendors.length ? <p className="text-sm">{it ? 'Nessun account Vendor attivo.' : 'No active Vendor account.'}</p> : <>
          <div className="flex flex-wrap items-end gap-3">
            <label className="grid min-w-0 max-w-full gap-1 text-xs font-medium">
              {it ? 'Account Vendor' : 'Vendor account'}
              <select className="h-10 min-w-0 max-w-full rounded-md border bg-background px-3 text-sm sm:w-72"
                value={account?.id ?? ''} onChange={event => setChoice(event.target.value)}>
                <option value="" disabled>{it ? 'Seleziona un account' : 'Select an account'}</option>
                {vendors.map(vendor => <option value={vendor.id} key={vendor.id}>
                  {vendor.account_name} · {vendor.marketplace_country}
                </option>)}
              </select>
            </label>
            <div className="flex flex-wrap gap-1 rounded-md bg-muted p-1" role="group" aria-label="Report">
              {(['traffic', 'margin'] as const).map(item =>
                <Button key={item} size="sm" className="h-8 px-3" aria-pressed={kind === item}
                  variant={kind === item ? 'default' : 'ghost'} onClick={() => setKind(item)}>{names[item]}</Button>)}
            </div>
          </div>
          <p className="text-sm text-muted-foreground">{account ? notes[kind] :
            it ? 'Seleziona un account Vendor per vedere i report recenti e i dati del periodo scelto.' :
              'Choose a Vendor account to see recent reports and results for the selected dates.'}</p>
          {!forecast && <div className="flex flex-wrap items-end gap-3">
            <label className="grid gap-1 text-xs font-medium">{it ? 'Dal (PST)' : 'From (PST)'}
              <Input type="date" min={earliest} max={latest} value={start} onChange={event => setStart(event.target.value)} />
            </label>
            <label className="grid gap-1 text-xs font-medium">{it ? 'Al (PST)' : 'To (PST)'}
              <Input type="date" min={earliest} max={latest} value={end} onChange={event => setEnd(event.target.value)} />
            </label>
            <span className="pb-3 text-xs text-muted-foreground">{it ? '1–15 giorni · date Amazon (PST)' : '1–15 days · Amazon dates (PST)'}</span>
          </div>}
          {!valid && <p role="alert" className="text-sm text-destructive">{it
            ? 'Seleziona da 1 a 15 giorni consecutivi tra il ' + earliest + ' e il ' + latest + ' (PST).'
            : 'Select 1–15 consecutive days from ' + earliest + ' to ' + latest + ' (PST).'}</p>}
          {account && valid && <ReportResults key={JSON.stringify([account.id, kind, period])}
            account={account} kind={kind} period={period} onOpen={report => {
              setKind(report.kind)
              setStart(report.start_date)
              setEnd(report.end_date)
            }} />}
        </>}
      </CardContent>
    </Card>
  )
}
