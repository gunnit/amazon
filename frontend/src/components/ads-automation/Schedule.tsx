import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { cn, formatCurrency, formatDecimal, formatNumber } from '@/lib/utils'
import type { AdsDetail, AdsHour, AdsProposal, AdsRule } from '@/services/adsAutomation'
import { selectStyle } from './fields'

const weekdays = ['Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab', 'Dom']
const times = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, '0') + ':00')
const labels = { pause: 'Metti in pausa', resume: 'Riattiva', bid: 'Modifica offerta' }

function Hourly({ hours, currency }: { hours: AdsHour[]; currency: string }) {
  const [selected, select] = useState(0)
  const max = Math.max(0.01, ...hours.map(h => h.spend))
  const row = hours[selected]
  return (
    <>
      <div className="my-4 grid grid-cols-12 gap-x-1 gap-y-3 sm:flex" role="group" aria-label="Spesa per ora">
        {hours.map(({ hour, spend }, index) => (
          <button type="button" className="group min-w-0 flex-1 text-xs tabular-nums" key={hour}
            aria-label={`Ore ${times[hour]}, spesa ${formatCurrency(spend, currency)}`}
            aria-pressed={selected === index} onClick={() => select(index)} onFocus={() => select(index)}>
            <span className="mb-1 flex h-16 items-end rounded-t-sm bg-muted sm:h-24">
              <span className={cn('w-full rounded-t-sm bg-primary/40 group-hover:bg-primary/80', selected === index && 'bg-primary')}
                style={{ height: `${100 * spend / max}%` }} />
            </span>
            <span className={selected === index ? 'font-bold text-primary' : 'text-muted-foreground'}>{times[hour].slice(0, 2)}</span>
          </button>
        ))}
      </div>
      <div aria-live="polite" className="flex flex-wrap gap-x-6 gap-y-1 rounded-md bg-muted/50 p-3 text-sm tabular-nums">
        <strong>{times[row.hour]} – {times[(row.hour + 1) % 24]}</strong>
        <span>{formatNumber(row.clicks)} clic</span>
        <span>Spesa {formatCurrency(row.spend, currency)}</span>
        <span>Vendite Ads {formatCurrency(row.sales, currency)}</span>
        <span>ROAS {row.spend > 0 ? formatDecimal(row.sales / row.spend) + '×' : 'n/d'}</span>
      </div>
    </>
  )
}

function RuleEditor({ data, blocked, preview }: {
  data: AdsDetail; blocked: boolean; preview: (proposal: AdsProposal) => void
}) {
  const paused = data.campaign_state?.toLowerCase() === 'paused'
  const [action, setAction] = useState<AdsRule['action']>(paused ? 'resume' : 'pause')
  const [days, setDays] = useState(weekdays.map((_, i) => i))
  const [start, setStart] = useState(0)
  const [end, setEnd] = useState(2)
  const [percent, setPercent] = useState('-10')
  const valid = days.length > 0 && start !== end && (action !== 'bid' || Number(percent) !== 0)
  return (
    <form className="space-y-4 text-sm" onSubmit={event => {
      event.preventDefault()
      if (blocked || !valid) return
      const input = new FormData(event.currentTarget)
      preview({ kind: 'rule', rule: {
        weekdays: days, start_hour: start, end_hour: end, action, percent: action === 'bid' ? Number(percent) : 0,
        ...(action === 'bid' && { keyword_id: String(input.get('keyword_id')) }),
      } })
    }}>
      <fieldset disabled={blocked} className="min-w-0 space-y-3 font-medium">
        <legend>Giorni di inizio</legend>
        <div className="grid grid-cols-7 gap-1 sm:flex sm:gap-2">
          {weekdays.map((day, i) => (
            <Button className="px-1 text-xs sm:px-4 sm:text-sm" size="sm" type="button" key={day}
              variant={days.includes(i) ? 'default' : 'outline'} aria-pressed={days.includes(i)}
              onClick={() => setDays(days.includes(i) ? days.filter(d => d !== i) : [...days, i].sort())}>{day}</Button>
          ))}
        </div>
        <div className="grid min-w-0 grid-cols-2 gap-3 md:grid-cols-[1fr_1fr_2fr]">
          <label>Inizio
            <select className={selectStyle} value={start} onChange={event => setStart(Number(event.target.value))}>
              {times.map((label, i) => <option key={i} value={i}>{label}</option>)}
            </select>
          </label>
          <label>Fine
            <select className={selectStyle} value={end} onChange={event => setEnd(Number(event.target.value))}>
              {times.map((label, i) => <option key={i} value={i}>{label}</option>)}
            </select>
          </label>
          <label className="col-span-2 md:col-span-1">Azione
            <select className={selectStyle} value={action} onChange={event => setAction(event.target.value as AdsRule['action'])}>
              <option value="pause" disabled={paused}>{labels.pause}</option>
              <option value="resume" disabled={!paused}>{labels.resume}</option>
              <option value="bid" disabled={paused || !data.targets.length}>{labels.bid}</option>
            </select>
          </label>
        </div>
        {action === 'bid' && <div className="grid gap-3 sm:grid-cols-[2fr_1fr]">
          <label className="min-w-0">Parola chiave
            <select name="keyword_id" required className={selectStyle}>
              {data.targets.map(target => (
                <option key={target.keyword_id} value={target.keyword_id}>{target.keyword} · {target.asin} · {target.keyword_id}</option>
              ))}
            </select>
          </label>
          <label>Variazione (±15%)
            <Input required type="number" step={1} min={-15} max={15} className="mt-1"
              value={percent} onChange={event => setPercent(event.target.value)} />
          </label>
        </div>}
      </fieldset>
      {end < start && <p>La fascia termina il giorno successivo.</p>}
      {!valid && <p role="alert" className="text-destructive">
        {!days.length ? 'Seleziona almeno un giorno.' : start === end ? 'Seleziona due ore diverse.' : 'La variazione deve essere diversa da zero.'}
      </p>}
      <Button disabled={blocked || !valid} type="submit">Verifica regola</Button>
    </form>
  )
}

export function Schedule({ data, blocked, readOnly, preview }: {
  data: AdsDetail; blocked: boolean; readOnly: boolean; preview: (proposal: AdsProposal) => void
}) {
  const { rule } = data
  const hours = [...data.hours].sort((a, b) => a.hour - b.hour)
  const complete = hours.length === 24 && hours.every((row, i) => row.hour === i)
  return (
    <Card className="divide-y">
      <section className="space-y-2 p-4">
        <h2 className="text-lg font-semibold">Spesa per ora · {data.timezone}</h2>
        {complete ? <>
          <p className="text-sm text-muted-foreground">Ultime 168 ore complete. Seleziona un’ora per vedere i totali. Le vendite Ads possono ancora variare per effetto dell’attribuzione.</p>
          <Hourly hours={hours} currency={data.currency} />
        </> : <p className="text-sm text-muted-foreground">{data.hour_error || 'Per creare una regola servono 168 ore consecutive di dati Ads completi.'}</p>}
      </section>
      <section className="space-y-3 p-4">
        <h2 className="text-lg font-semibold">{rule ? 'Regola configurata' : 'Nuova regola'} · {data.timezone}</h2>
        <p className="text-sm text-muted-foreground">
          {data.scheduler_enabled
            ? 'La regola vale al massimo 7 giorni. A fine fascia il sistema verifica se può ripristinare lo stato o l’offerta iniziale.'
            : 'Pianificazione disattivata. La prova verifica la regola solo all’approvazione, senza ripristino automatico.'}
        </p>
        {rule ? <>
          <p className="text-sm font-medium">{labels[rule.action]}
            {rule.action === 'bid' && ` ${rule.percent > 0 ? '+' : ''}${rule.percent}% · ID ${rule.keyword_id}`}
            {' · '}{rule.weekdays.map(day => weekdays[day]).join(', ')} · {times[rule.start_hour]} – {times[rule.end_hour]}
            {rule.end_hour < rule.start_hour && ' del giorno successivo'}
          </p>
          <Button variant="outline" disabled={readOnly} onClick={() => preview({ kind: 'disable' })}>Disattiva regola</Button>
        </> : <RuleEditor data={data} blocked={blocked || !complete} preview={preview} />}
      </section>
    </Card>
  )
}
