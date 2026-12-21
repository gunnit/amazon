import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'
import { isUsablePrice } from '@/lib/market-research'
import { marketResearchApi } from '@/services/api'
import type { MarketSearchResult } from '@/types'
import CompetitorTable from './CompetitorTable'

const metrics = ['price', 'rating', 'review_count'] as const
const stopped = ['quota_exceeded', 'not_connected', 'unavailable']

function missing(row: MarketSearchResult, rows: MarketSearchResult[]) {
  return metrics.filter(field => field === 'price'
    ? row.price_unreliable || !isUsablePrice(row.price, rows)
    : row[field] == null)
}

/** Retain measured values (including zero) and attach provenance only to newly supplied fields. */
export function fillMetricGaps(row: MarketSearchResult, result: MarketSearchResult, rows: MarketSearchResult[]) {
  const updated = { ...row, enrichment_status: result.enrichment_status }
  for (const field of [...missing(row, rows), 'estimated_monthly_sales', 'estimated_revenue'] as const) {
    if (result[field] == null || (field !== 'price' && updated[field] != null)) continue
    if (field === 'price') {
      if (result.price_unreliable || !isUsablePrice(result.price, [result]) ||
        (row.price_unreliable && result.price === row.price)) continue
      updated.price_unavailable_reason = null
      updated.price_unreliable = false
    }
    updated[field] = result[field]
    const sources = { ...updated.metric_sources }
    const dates = { ...updated.metric_dates }
    delete sources[field]
    delete dates[field]
    const source = result.metric_sources?.[field]
    const date = result.metric_dates?.[field]
    if (source) sources[field] = source
    if (date) dates[field] = date
    updated.metric_sources = sources
    updated.metric_dates = dates
    const providerFields = new Set(updated.helium10_fields)
    providerFields.delete(field)
    if (result.helium10_fields?.includes(field)) providerFields.add(field)
    updated.helium10_fields = Array.from(providerFields)
  }
  updated.missing_data = [...missing(updated, [updated]), ...(updated.bsr == null ? ['bsr'] : [])]
  return updated
}

function comparableSample(reference: MarketSearchResult, rows: MarketSearchResult[]) {
  const category = reference.category?.trim().toLowerCase()
  return [reference, ...rows.filter(row => row.asin !== reference.asin &&
    (!category || !row.category || row.category.trim().toLowerCase() === category))]
    .filter((row, index, all) => /^[A-Z0-9]{10}$/.test(row.asin) &&
      index === all.findIndex(other => other.asin === row.asin))
}

interface Props {
  accountId: string
  rows: MarketSearchResult[]
  reference: MarketSearchResult
  reportId?: string
  disabled?: boolean
  onBusy?: (pending: boolean) => void
  onChange: (rows: MarketSearchResult[]) => void
}

export default function MetricCompletion({
  accountId, rows, reference, reportId, disabled, onBusy, onChange,
}: Props) {
  const { language, t } = useTranslation()
  const it = language === 'it'
  const [checked, setChecked] = useState<string[]>([])
  const lookup = useMutation({ mutationFn: marketResearchApi.completeMetrics, retry: false })
  const sample = comparableSample(reference, rows)
  const incomplete = sample.filter(row => missing(row, rows).length)
  const pending = incomplete.filter(row => !checked.includes(row.asin))
  const next = (pending.length ? pending : incomplete).slice(0, 5)
  const error = lookup.data?.find(row => stopped.includes(row.enrichment_status ?? ''))?.enrichment_status
  if (!incomplete.length && !lookup.data) return null

  function load() {
    if (disabled || lookup.isPending || !next.length) return
    onBusy?.(true)
    lookup.mutate({
      account_id: accountId,
      ...(reportId ? { report_id: reportId } : {}),
      targets: next.map(row => ({ asin: row.asin, fields: missing(row, rows) })),
    }, {
      onSuccess: results => {
        const received = results.filter(result => next.some(row => row.asin === result.asin))
        const done = received.filter(row => !stopped.includes(row.enrichment_status ?? ''))
        setChecked([...new Set([...(pending.length ? checked : []), ...done.map(row => row.asin)])])
        onChange(rows.map(row => {
          const result = received.find(item => item.asin === row.asin)
          return result ? fillMetricGaps(row, result, rows) : row
        }))
      },
      onSettled: () => onBusy?.(false),
    })
  }

  return (
    <div className="space-y-2 rounded-lg border bg-background p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium" aria-live="polite">
          {it ? 'Prezzo, valutazione e recensioni' : 'Price, rating and reviews'}
          {' · '}{sample.length - incomplete.length}/{sample.length} {it ? 'ASIN completi' : 'ASINs complete'}
        </span>
        {next.length > 0 && (
          <Button size="sm" disabled={disabled || lookup.isPending} onClick={load}>
            {lookup.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {!pending.length ? (it ? 'Riprova' : 'Try again') : reportId
              ? (it ? 'Verifica dati recenti' : 'Check recent data')
              : (it ? 'Completa dati del campione' : 'Complete sample data')}
            {' · '}{next.length} ASIN
          </Button>
        )}
      </div>
      {next.length > 0 && (
        <p className="text-xs text-muted-foreground">
          {next.length === 1
            ? (it ? 'Al massimo una richiesta Helium 10 per i dati mancanti.' : 'At most one Helium 10 request for missing data.')
            : (it ? 'Fino a ' + next.length + ' richieste Helium 10 per i dati mancanti di questi ASIN.'
              : 'Up to ' + next.length + ' Helium 10 requests for missing data on these ASINs.')}
          {' '}<span className="font-mono">{next.map(row => row.asin).join(' · ')}</span>
        </p>
      )}
      {lookup.isError && (
        <p role="alert" className="text-destructive">{it
          ? 'Verifica non riuscita. I dati visualizzati restano invariati.'
          : 'Could not check these listings. Displayed data is unchanged.'}</p>
      )}
      {error && <p role="alert" className="text-amber-700 dark:text-amber-400">{t('marketTracker.enrichment.' + error)}</p>}
      {lookup.data?.some(row => row.enrichment_status === 'no_data' || row.price_unreliable) && (
        <p role="status" className="text-xs text-muted-foreground">{it
          ? 'Alcuni dati non sono disponibili presso le fonti consultate.'
          : 'The sources checked did not provide all requested data.'}</p>
      )}
    </div>
  )
}

/** Keep current observations entirely outside the saved tables, scores, AI, and PDF. */
export function RecentComparison({ accountId, reportId, snapshots }: {
  accountId: string; reportId: string; snapshots: MarketSearchResult[]
}) {
  const { language } = useTranslation()
  const it = language === 'it'
  const [rows, setRows] = useState<MarketSearchResult[] | null>(null)
  const source = snapshots[0]
  if (!source || !/^[A-Z0-9]{10}$/.test(source.asin)) return null
  const sample = rows ?? comparableSample(source, snapshots)
    .map(({ asin, title, brand, category }) => ({
      asin, title, brand, category, price: null, rating: null, review_count: null, bsr: null,
    }))

  return (
    <section aria-label={it ? 'Confronto recente' : 'Recent comparison'} className="space-y-3 rounded-lg border bg-primary/5 p-4">
      <h3 className="text-base font-semibold">{it ? 'Confronto recente' : 'Recent comparison'}</h3>
      <p className="text-sm text-muted-foreground">{it
        ? 'Verifica il riferimento e i prodotti comparabili. I dati recenti restano separati dal report salvato e dal PDF. Usiamo prezzi registrati negli ultimi 7 giorni e recensioni e valutazioni degli ultimi 30 giorni. Possiamo riutilizzare le risposte di Helium 10 per 24 ore.'
        : 'Check the reference and comparable products. Recent data stays separate from the saved report and PDF. We use prices recorded in the last 7 days and reviews and ratings recorded in the last 30 days. We may reuse Helium 10 responses for 24 hours.'}</p>
      <MetricCompletion accountId={accountId} reportId={reportId} rows={sample} reference={sample[0]} onChange={setRows} />
      {rows && <CompetitorTable product={rows[0]} competitors={rows.slice(1)} metricsOnly />}
    </section>
  )
}
