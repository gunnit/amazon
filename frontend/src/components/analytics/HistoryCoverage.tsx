import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from '@/i18n'
import api from '@/services/api'
import { HistoryImport } from './HistoryImport'
import { useAuthStore } from '@/store/authStore'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'

import { SpendReconciliation, type SpendMonth } from './SpendReconciliation'
import { CampaignPeriods, type CampaignBatch } from './CampaignPeriods'

interface Report {
  source: string
  earliest: string
  settled: string
  error?: string
  observed: number
  expected: number
  pending: number
  recent: number
  next_window?: [string, string]
  missing_conversions: number
  recoverable: [string, string][]
  archive: [string, string][]
}

interface Account {
  account_id: string
  name: string
  market: string
  kind: string
  missing_sku: number
  spend: number | null
  campaign_periods?: CampaignBatch[]
  spend_months?: SpendMonth[]
  spend_days: number
  expected: number
  currency: string
  can_import: boolean
  ads_connected: boolean
  sync_error?: string
  sections: Report[]
}

function intervals(periods: [string, string][], lang: string) {
  function day(d: string) {
    return new Date(d + 'T12:00:00Z').toLocaleDateString(lang, { timeZone: 'UTC' })
  }
  return periods.map(([a, b]) => a === b ? day(a) : day(a) + ' – ' + day(b)).join(', ')
}

export function HistoryCoverage({ accountIds, dateRange }: { accountIds: string[]; dateRange: {start: string; end: string} }) {
  const [selected, setSelected] = useState(false)
  const period = selected ? dateRange : undefined
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const client = useQueryClient()
  const admin = useAuthStore(s => s.organization?.my_role === 'admin')
  const { language } = useTranslation()
  const it = language === 'it'
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ['history-coverage', accountIds, period],
    queryFn: async () => (await api.get<Account[]>('/history/coverage', {
      params: { ...period, account_ids: accountIds.length ? accountIds : undefined }, timeout: 60000,
    })).data,
    enabled: open,
    staleTime: 60000,
  })
  async function recover(a: Account, r: Report) {
    if (!r.next_window || busy) return
    const [start, end] = r.next_window
    const detail = [a.name, sources(r.source), start + ' – ' + end].join(' · ')
    if (!window.confirm((it ? 'Richiedere ad Amazon questo report?' : 'Request this report from Amazon?') + ' ' + detail)) return
    setBusy(true)
    setMessage(it ? 'Richiesta in corso…' : 'Request in progress…')
    try {
      await api.post('/history/' + a.account_id + '/recover', null, { params: { source: r.source, start, end }, timeout: 180000 })
      setMessage(it ? 'Richiesta eseguita. Verifica la copertura e i report ancora in elaborazione.' : 'Request processed. Check coverage and any reports still pending.')
    } catch {
      setMessage(it ? 'Esito non confermato. Controlla copertura e autorizzazioni prima di riprovare.' : 'Unconfirmed result. Check coverage and permissions before retrying.')
    } finally {
      await client.invalidateQueries()
      setBusy(false)
    }
  }
  const names: Record<string, string> = {
    retail: it ? 'Vendite giornaliere' : 'Daily sales',
    asin: it ? 'Vendite per ASIN' : 'ASIN sales',
    orders: it ? 'Ordini Seller per ora' : 'Hourly Seller orders',
    returns: it ? 'Resi Seller · FBA e MFN' : 'Seller returns · FBA and MFN',
    campaigns: it ? 'Campagne' : 'Campaigns',
    advertised_product: 'ASIN',
    keyword_targeting: it ? 'Parole chiave' : 'Keywords',
  }
  const sources = (kind: string) => names[kind] ?? kind.slice(0, 2).toUpperCase() + ' · ' + (names[kind.slice(3)] ?? kind)
  return <Card className="p-5">
    <details open={open} onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-semibold">
        {it ? 'Copertura dello storico dal 1° gennaio 2024' : 'History coverage since 1 January 2024'}
        {admin && <span className="ml-3 inline-block text-sm font-medium text-primary">
          {it ? 'Importa report vendite CSV' : 'Import sales report CSV'}
        </span>}
      </summary>
      <p className="my-3 text-sm text-muted-foreground">
        {it ? 'Giorni documentati fino a oggi per gli account selezionati. Un giorno senza report non equivale a zero vendite. Le finestre di recupero dipendono dai permessi e dalla disponibilità su Amazon.'
          : 'Documented days through today for the selected accounts. Missing reports do not mean zero sales. Recovery depends on Amazon access and availability.'}
      </p>
      <label className="mb-3 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={selected} onChange={e => setSelected(e.target.checked)} />
        {it ? 'Limita al periodo selezionato' : 'Use selected period'} · {intervals([[dateRange.start, dateRange.end]], language)}
      </label>
      <Button type="button" className="mb-2" size="sm" variant="outline" disabled={busy || isFetching} onClick={() => refetch()}>
        {it ? 'Aggiorna copertura' : 'Refresh coverage'}
      </Button>
      {!!message && <p role="status">{message}</p>}
      {isFetching && <p role="status">{it ? 'Verifica in corso…' : 'Checking…'}</p>}
      {isError && <button className="underline" onClick={() => refetch()}>{it ? 'Verifica non riuscita. Riprova' : 'Check failed. Retry'}</button>}
      {data?.map(a => <details className="border-t py-3" key={a.account_id}>
        <summary className="cursor-pointer text-sm font-medium">{a.name} · {a.market} · {a.kind}</summary>
        <div className="space-y-2 py-2 text-sm">
          {a.spend != null && a.currency && <p className="font-medium">
            {it ? 'Spesa Ads osservata' : 'Observed ad spend'} · {new Intl.NumberFormat(language, {style: 'currency', currency: a.currency}).format(Number(a.spend))} · {a.spend_days}/{a.expected} {it ? 'giorni con righe di campagna' : 'days with campaign rows'}
          </p>}
          {a.spend != null && a.currency && !!a.spend_months?.length && <SpendReconciliation
            key={[a.account_id, a.spend_months[0].start, a.spend_months[a.spend_months.length - 1].end, a.currency].join('/')}
            months={a.spend_months} spend={a.spend} currency={a.currency} />}
          {!!a.campaign_periods?.length && a.currency && <CampaignPeriods
            key={a.account_id + (period?.start ?? '') + (period?.end ?? '')}
            accountId={a.account_id} periods={a.campaign_periods} spend={a.spend} currency={a.currency} />}
          {!a.ads_connected && <p>{it ? 'Verifica il collegamento al profilo Ads.' : 'Check the Ads profile connection.'}</p>}
          {a.sync_error && <p>{it ? 'Ultimo problema di sincronizzazione' : 'Last sync issue'} · {a.sync_error}</p>}
          {!!a.missing_sku && <p>{a.missing_sku} {it ? 'prodotti senza SKU. Verifica la corrispondenza ASIN e SKU del catalogo.' : 'products missing SKU. Verify catalogue ASIN and SKU mappings.'}</p>}
          {a.can_import && <HistoryImport account={a.account_id} market={a.market} vendor={a.kind === 'vendor'} />}
          {a.sections.map(r => <details key={r.source} className="rounded border p-2">
            <summary className="cursor-pointer">{sources(r.source)} · {r.observed}/{r.expected} {it ? 'giorni' : 'days'}</summary>
            <div className="mt-2 space-y-1 break-words text-muted-foreground">
              {r.error && <p>{it ? 'Ultimo errore registrato' : 'Last error'} · {r.error}</p>}
              {!!r.missing_conversions && <p>{r.missing_conversions} {it ? 'giorni con attribuzione incompleta' : 'days with incomplete attribution'}</p>}
              {!!r.recoverable.length && <p>{it ? 'Da verificare su Amazon' : 'Check on Amazon'} · {intervals(r.recoverable, language)}</p>}
              {['orders', 'returns'].includes(r.source) && !!r.recoverable.length &&
                <p>{it ? 'Per questa fonte chiedi all’operatore il recupero dello storico Seller.' : 'Ask the operator to recover this Seller history.'}</p>}
              {admin && r.next_window && <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => recover(a, r)}>
                {it ? 'Recupera' : 'Recover'} · {intervals([r.next_window], language)}
              </Button>}
              {!!r.archive.length && <p>{it ? 'Serve un export storico' : 'Historical export required'} · {intervals(r.archive, language)}</p>}
              <p>{it ? 'In elaborazione' : 'Processing'} {r.pending} · {it ? 'In attesa di pubblicazione' : 'Awaiting publication'} {r.recent}</p>
            </div>
          </details>)}
        </div>
      </details>)}
    </details>
  </Card>
}
