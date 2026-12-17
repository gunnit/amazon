import { useState } from 'react'
import { ArrowRight, RefreshCw, Undo2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { formatCurrency, formatNumber } from '@/lib/utils'
import type { AdsDetail, AdsEvent, AdsPolicy, AdsProposal } from '@/services/adsAutomation'
import { localDate, selectStyle } from './fields'

const states: Record<string, string> = { enabled: 'Attiva', paused: 'In pausa', archived: 'Archiviata' }
const matches: Record<string, string> = { exact: 'Esatta', phrase: 'A frase', broad: 'Generica' }
const dateLabel = (iso: string) => iso.split('-').reverse().join('/')

export function CampaignStatus({ data, busy, refresh }: { data: AdsDetail; busy: boolean; refresh: () => void }) {
  const state = data.campaign_state?.toLowerCase()
  return (
    <div className="flex flex-wrap gap-x-5 gap-y-1 rounded-lg border bg-muted/40 px-4 py-2 text-sm text-muted-foreground">
      <span className={state === 'enabled' ? 'font-semibold text-green-700 dark:text-green-400' : 'font-medium'}>
        {state ? states[state] ?? data.campaign_state : 'Stato non disponibile'}
      </span>
      <span>Spesa di oggi <strong>{data.daily_spend == null ? 'n/d' : formatCurrency(data.daily_spend, data.currency)}</strong></span>
      <span>{data.as_of ? `Dati al ${localDate(data.as_of, data.timezone)}` : 'Dati non disponibili'}</span>
      <span>{data.timezone}</span>
      <button type="button" className="ml-auto flex items-center gap-1 font-medium text-primary disabled:opacity-50"
        disabled={busy} onClick={refresh}>
        <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />Aggiorna
      </button>
    </div>
  )
}

export function PolicyForm({ data, disabled, dirty, onDirty, onSave }: {
  data: AdsDetail
  disabled: boolean
  dirty: boolean
  onDirty: (changed: boolean) => void
  onSave: (policy: AdsPolicy) => void
}) {
  const { policy, currency } = data
  const [metric, setMetric] = useState(policy.metric)
  const unit = currency === 'EUR' ? '€' : currency
  const fields = [
    { field: 'goal', label: metric === 'roas' ? 'Obiettivo (×)' : 'Obiettivo (%)', min: 0.01, max: 1000 },
    { field: 'max_bid', label: `Offerta max (${unit})`, min: 0.02, max: 100 },
    { field: 'max_daily_spend', label: `Spesa max/giorno (${unit})`, min: 0.02, max: 100000 },
  ] as const
  return (
    <Card className="p-4 sm:p-5">
      <h2 className="mb-3 text-lg font-bold">Obiettivo e limiti</h2>
      <form onChange={() => onDirty(true)}
        onReset={() => { setMetric(policy.metric); onDirty(false) }}
        onSubmit={event => {
          event.preventDefault()
          const input = new FormData(event.currentTarget)
          if (dirty && !disabled) onSave({
            metric, goal: Number(input.get('goal')),
            max_bid: Number(input.get('max_bid')), max_daily_spend: Number(input.get('max_daily_spend')),
          })
        }}>
        <fieldset disabled={disabled} className="grid min-w-0 grid-cols-2 items-end gap-3 text-sm font-medium min-[1160px]:grid-cols-[1fr_1fr_1fr_1fr_auto]">
          <label>Metrica
            <select className={selectStyle} name="metric" value={metric}
              onChange={event => setMetric(event.target.value as AdsPolicy['metric'])}>
              <option value="roas">ROAS</option><option value="acos">ACoS</option>
            </select>
          </label>
          {fields.map(({ field, label, min, max }) => (
            <label key={field} className="min-w-0">{label}
              <Input className="mt-1 font-normal" required name={field} type="number" step="0.01"
                min={min} max={max} defaultValue={policy[field]} />
            </label>
          ))}
          <Button type="submit" variant="outline" className="col-span-2 border-primary px-6 text-primary min-[1160px]:col-span-1" disabled={!dirty}>Salva</Button>
        </fieldset>
        {dirty && <div className="mt-3 flex flex-wrap items-baseline gap-2 text-sm">
          Salva le modifiche per ricalcolare le proposte.
          <button type="reset" className="text-primary underline" disabled={disabled}>Ripristina valori</button>
        </div>}
      </form>
    </Card>
  )
}

export function Offers({ data, blocked, preview }: {
  data: AdsDetail; blocked: boolean; preview: (proposal: AdsProposal) => void
}) {
  return (
    <Card className="divide-y">
      <div className="flex flex-wrap items-baseline justify-between gap-1 px-4 py-3">
        <h2 className="text-lg font-bold">Offerte per parola chiave</h2>
        {data.period && <p className="text-sm text-muted-foreground">
          {dateLabel(data.period.start)} – {dateLabel(data.period.end)} · Vendite Ads a {data.period.attribution_days} giorni
        </p>}
      </div>
      {!data.targets.length && <p className="p-4 text-sm text-muted-foreground">Nessuna parola chiave con dati Ads verificabili.</p>}
      {data.targets.map(target => (
        <article className="space-y-2 p-4 text-sm" key={target.keyword_id}>
          <div className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-3 tabular-nums sm:grid-cols-2 xl:grid-cols-[1.25fr_1.2fr_0.85fr_6rem]">
            <div className="col-span-2 min-w-0 break-words sm:col-span-1">
              <h3 className="text-base font-semibold">{target.keyword}</h3>
              <p className="text-xs text-muted-foreground">ASIN {target.asin} · {matches[target.match_type.toLowerCase()] ?? target.match_type}</p>
              <p className="text-xs text-muted-foreground">ID parola chiave {target.keyword_id} · Gruppo {target.ad_group_id}</p>
            </div>
            <dl className="col-span-2 flex flex-wrap justify-between gap-2 sm:col-span-1 xl:border-x xl:px-4">
              {[
                ['Clic', target.clicks == null ? 'n/d' : formatNumber(target.clicks)],
                ['Spesa', target.spend == null ? 'n/d' : formatCurrency(target.spend, data.currency)],
                ['Vendite Ads', target.sales == null ? 'n/d' : formatCurrency(target.sales, data.currency)],
              ].map(([label, amount]) => (
                <div key={label} className="flex flex-col-reverse">
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd className="font-semibold">{amount}</dd>
                </div>
              ))}
            </dl>
            <div>
              <p className="flex flex-wrap items-center gap-1 font-semibold">
                {formatCurrency(target.bid, data.currency)}
                {target.proposed_bid != null && <>
                  <ArrowRight className="h-4 w-4" aria-label="a" />
                  <span className="text-primary">{formatCurrency(target.proposed_bid, data.currency)}</span>
                </>}
              </p>
              <span className="text-xs text-muted-foreground">{target.proposed_bid == null ? 'Offerta invariata' : 'Offerta attuale e proposta'}</span>
            </div>
            {target.proposed_bid != null &&
              <Button variant="outline" size="sm" disabled={blocked}
                aria-label={`Valuta offerta per ${target.keyword}`}
                onClick={() => preview({ kind: 'bid', keyword_id: target.keyword_id })}
                className="w-fit border-primary px-5 text-primary sm:justify-self-end">Valuta</Button>}
          </div>
          <p className="text-sm text-muted-foreground">{target.reason}</p>
        </article>
      ))}
    </Card>
  )
}

export function Register({ data, disabled, onUndo }: {
  data: AdsDetail; disabled: boolean; onUndo: (event: AdsEvent) => void
}) {
  return (
    <Card className="divide-y">
      <h2 className="px-4 py-3 text-lg font-semibold">Registro della campagna</h2>
      {!data.history.length && <p className="p-4 text-sm text-muted-foreground">Nessuna operazione registrata.</p>}
      {data.history.map(event => (
        <article key={event.id} className="flex flex-wrap items-center justify-between gap-3 p-4 text-sm">
          <div className="min-w-0 break-words">
            <p className="font-medium">{event.description}</p>
            <p className="mt-1 text-xs text-muted-foreground">{localDate(event.at, data.timezone)} · {event.actor}</p>
          </div>
          {event.can_undo && <Button variant="outline" size="sm" disabled={disabled} onClick={() => onUndo(event)}>
            <Undo2 aria-hidden="true" className="mr-2 h-4 w-4" />Annulla operazione
          </Button>}
        </article>
      ))}
    </Card>
  )
}
