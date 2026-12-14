import { useState } from 'react'
import { useTranslation } from '@/i18n'
import { formatCurrency, formatDecimal } from '@/lib/utils'
import type { CampaignMetrics } from '@/types'

function positiveNumber(text: string): number | null {
  const value = Number(text.trim().replace(',', '.'))
  return /^\d*(?:[.,]\d+)?$/.test(text.trim()) && value > 0 && Number.isFinite(value) ? value : null
}

export function CampaignPlan({ totals, currency, observedDays, periodDays }: {
  totals: CampaignMetrics
  currency: string | null
  observedDays: number
  periodDays: number
}) {
  const { language, t } = useTranslation()
  const it = language === 'it'
  const [basis, setBasis] = useState<'roas' | 'acos'>('roas')
  const [target, setTarget] = useState('')
  const [budget, setBudget] = useState('')
  const goal = positiveNumber(target)
  const limit = positiveNumber(budget)
  const spend = Number(totals.spend)
  const average = spend / observedDays
  const required = goal && spend > 0 ? spend * (basis === 'roas' ? goal : 100 / goal) : null
  const utilization = limit ? 100 * average / limit : null
  const actual = totals[basis]
  const money = (n: number) => currency ? formatCurrency(n, currency) : formatDecimal(n)
  const field = 'mt-1 block h-9 w-full rounded-md border bg-background px-2'
  const invalid = it ? 'Inserisci un valore positivo.' : 'Enter a positive value.'

  return (
    <details className="rounded-lg border bg-card p-4 text-sm">
      <summary className="cursor-pointer font-semibold">
        {it ? 'Simula obiettivi e budget' : 'Explore targets and budget'}
      </summary>
      <p className="my-3 text-xs text-muted-foreground">
        {t('campaign.rowCoverage', { n: observedDays, total: periodDays })} ·{' '}
        {it ? 'Calcolo sui soli giorni con dati. Nessuna modifica alle campagne Amazon.'
          : 'Calculated on reported days only. No changes are made to Amazon campaigns.'}
      </p>
      <div className="grid gap-4 sm:grid-cols-3">
        <label>
          {it ? 'Indicatore' : 'Metric'}
          <select className={field} value={basis} onChange={event => {
            setBasis(event.target.value === 'roas' ? 'roas' : 'acos')
            setTarget('')
          }}>
            <option value="roas">ROAS ×</option>
            <option value="acos">ACoS %</option>
          </select>
        </label>
        <label>
          {it ? 'Obiettivo' : 'Target'} {basis === 'roas' ? 'ROAS ×' : 'ACoS %'}
          <input className={field} inputMode="decimal" maxLength={14} value={target}
            onChange={event => setTarget(event.target.value)} aria-invalid={Boolean(target && !goal)} />
          {target && !goal && <span className="text-xs text-destructive">{invalid}</span>}
        </label>
        <label>
          {it ? 'Budget giornaliero' : 'Daily budget'} {currency}
          <input className={field} inputMode="decimal" maxLength={14} value={budget}
            onChange={event => setBudget(event.target.value)} aria-invalid={Boolean(budget && !limit)} />
          {budget && !limit && <span className="text-xs text-destructive">{invalid}</span>}
        </label>
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-3 border-t pt-3 tabular-nums lg:grid-cols-4" aria-live="polite">
        <div>
          <dt className="text-xs text-muted-foreground">{it ? 'Risultato attuale' : 'Actual result'}</dt>
          <dd>{actual == null ? '—' : formatDecimal(Number(actual)) + (basis === 'roas' ? '×' : '%')}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">{it ? 'Vendite attribuite necessarie a parità di spesa' : 'Attributed sales needed at current spend'}</dt>
          <dd>{required == null ? '—' : money(required)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">{it ? 'Spesa media giornaliera' : 'Average daily spend'}</dt>
          <dd>{money(average)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">{it ? 'Budget medio utilizzato' : 'Average budget used'}</dt>
          <dd>{utilization == null ? '—' : formatDecimal(utilization) + '%'}</dd>
        </div>
      </dl>
    </details>
  )
}
