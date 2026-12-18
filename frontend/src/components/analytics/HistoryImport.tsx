import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { useTranslation } from '@/i18n'
import { useAuthStore } from '@/store/authStore'
import { Button } from '@/components/ui/button'
import api from '@/services/api'

type Review = { spend?: number | string; currency?: string; sha256: string; applied: boolean; rows: number; days: number; empty_days: number; start: string; end: string; duplicate: boolean }

export function HistoryImport({ account, market, vendor }: { account: string; market: string; vendor: boolean }) {
  const { language } = useTranslation()
  const it = language === 'it'
  const [open, setOpen] = useState(false)
  const [source, setSource] = useState(vendor ? 'vendor_sourcing' : 'seller')
  const [file, setFile] = useState<File>()
  const [result, setResult] = useState<Review>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const admin = useAuthStore(s => s.organization?.my_role === 'admin')
  const client = useQueryClient()
  const path = '/history/' + account + '/archive'
  const { data: formats, isError } = useQuery({
    queryKey: ['history-formats', account],
    queryFn: async () => (await api.get<Record<string, string[]>>(path)).data,
    enabled: admin && open,
  })
  const aggregate = source === 'campaign_period'
  if (!admin) return null
  const send = async (confirm?: string) => {
    if (!file) return
    setBusy(true)
    setError('')
    const form = new FormData()
    form.append('file', file)
    try {
      const { data } = await api.post<Review>(path, form, {
        params: { source, confirm }, headers: { 'Content-Type': 'multipart/form-data' }, timeout: 120000,
      })
      setResult(data)
      if (data.applied) await client.invalidateQueries()
    } catch (e) {
      setResult(undefined)
      const message = isAxiosError(e) ? e.response?.data?.detail : undefined
      setError(typeof message === 'string' ? message : it ? 'Importazione non riuscita' : 'Import failed')
    } finally { setBusy(false) }
  }
  return <details onToggle={e => setOpen(e.currentTarget.open)} className="rounded border p-3">
    <summary className="cursor-pointer font-medium">{it ? 'Recupera dati da export Amazon' : 'Recover from Amazon exports'}</summary>
    {isError && <p role="alert">{it ? 'Formati non disponibili' : 'Formats unavailable'}</p>}
    {formats && <fieldset disabled={busy} className="mt-3 space-y-3">
      <select className="w-full rounded border bg-background p-2" aria-label={it ? 'Fonte' : 'Source'} value={source}
        onChange={e => { setSource(e.target.value); setFile(undefined); setResult(undefined); setError('') }}>
        {Object.keys(formats).map(key => <option value={key} key={key}>{key === 'campaign_period'
          ? (it ? 'Amazon Ads · Campagne per periodo' : 'Amazon Ads · Campaigns by period')
          : key.replace(/_/g, ' ')}</option>)}
      </select>
      {aggregate ? <p className="text-muted-foreground">{it
        ? 'Carica il CSV Campagne originale in italiano. Ogni campagna deve appartenere a questo account. Gli importi per periodo restano separati dai dati giornalieri.'
        : 'Upload the original Italian Campaign CSV. All campaigns must belong to this account. Period totals remain separate from daily data.'}</p>
        : <p className="text-muted-foreground">{it
        ? 'CSV normalizzato UTF-8 con virgole. Usa solo giornate complete, date AAAA-MM-GG e importi con il punto decimale. I valori già presenti non vengono sovrascritti.'
        : 'Normalized UTF-8 comma-separated CSV. Use complete days only, YYYY-MM-DD dates and decimal points. Existing values are protected.'}</p>}
      {source.startsWith('sp_') && <p>window = {vendor ? '14d' : '7d'}</p>}
      {/^s[bd]_/.test(source) && <p>window = native</p>}
      {/^[a-z]{2}_/.test(source) && <p className="text-muted-foreground">{it
        ? 'Solo se Amazon conferma un report vuoto, indica __EMPTY_REPORT__ in campaign_id e lascia vuoti nome, dimensioni e metriche. Non usarlo per i giorni mancanti.'
        : 'Only for a confirmed empty report, enter __EMPTY_REPORT__ as campaign_id and leave the name, dimensions and metrics blank. Never use it for missing days.'}</p>}
      {['seller', 'vendor_sourcing'].includes(source) && <p>{it ? 'Riga totale giornaliera obbligatoria' : 'Required daily total row'} · asin = __DAILY_TOTAL__</p>}
      {!aggregate && <><p className="break-all font-mono text-xs">account_id = {account} · marketplace = {market}</p>
      <a className="block underline" download={source + '.csv'}
        href={'data:text/csv;charset=utf-8,' + encodeURIComponent(formats[source].join(',') + '\r\n')}>
        {it ? 'Scarica intestazioni CSV' : 'Download CSV headers'}
      </a></>}
      <input key={source} type="file" accept=".csv" className="block max-w-full" onChange={e => {
        setFile(e.target.files?.[0]); setResult(undefined); setError('')
      }} />
      <Button type="button" size="sm" disabled={!file || busy} variant="outline" onClick={() => send()}>
        {it ? 'Verifica file' : 'Validate file'}
      </Button>
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {result && <div role="status" className="space-y-2">
        {result.empty_days > 0 && <p className="font-medium">{result.empty_days} {it
          ? (result.empty_days === 1 ? 'giorno dichiarato' : 'giorni dichiarati') + ' senza attività. Verifica gli originali prima di confermare.'
          : (result.empty_days === 1 ? 'day' : 'days') + ' declared empty. Verify the source reports before confirming.'}</p>}
        <p>{result.rows} {it ? (result.rows === 1 ? 'riga' : 'righe') : (result.rows === 1 ? 'row' : 'rows')} · {result.start} – {result.end}</p>
        {aggregate && result.spend != null && result.currency && <p className="font-medium">
          {it ? 'Spesa del periodo' : 'Period spend'} · {new Intl.NumberFormat(language, { style: 'currency', currency: result.currency }).format(Number(result.spend))}
        </p>}
        {result.duplicate || result.applied ? <p>{it ? 'File già acquisito' : 'File imported'}</p>
          : <Button type="button" size="sm" disabled={busy} onClick={() => send(result.sha256)}>
            {aggregate ? (it ? 'Confermo e importo il periodo' : 'Confirm and import period')
              : (it ? 'Confermo i dati completi e importo' : 'Confirm full data and import')}
          </Button>}
      </div>}
    </fieldset>}
  </details>
}
