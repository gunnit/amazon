import { useState } from 'react'
import { useTranslation } from '@/i18n'

export interface SpendMonth {
  start: string
  end: string
  verified: number
  amounts: Partial<Record<'sp' | 'sb' | 'sd' | 'other', string | number>>
}

function parseCents(raw: string, italian: boolean) {
  const value = raw.trim()
  const grouped = italian ? /^\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?$/ : /^\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?$/
  const clean = grouped.test(value) ? value.replace(italian ? /\./g : /,/g, '') : value
  if (!/^\d{1,12}(?:[.,]\d{1,2})?$/.test(clean)) return null
  return Math.round(Number(clean.replace(',', '.')) * 100)
}

export function SpendReconciliation({ months, currency, spend }: {
  months: SpendMonth[]
  currency: string
  spend: number
}) {
  const { language } = useTranslation()
  const it = language === 'it'
  const [reference, setReference] = useState('')
  const amount = parseCents(reference, it)
  const format = new Intl.NumberFormat(language, { style: 'currency', currency })
  const date = (d: string) => new Date(d + 'T00:00:00Z').toLocaleDateString(language, { timeZone: 'UTC' })
  const days = (m: SpendMonth) => 1 + (Date.parse(m.end) - Date.parse(m.start)) / 86400000
  const complete = months.every(m => m.verified === days(m))
  const columns: (keyof SpendMonth['amounts'])[] = ['sp', 'sb', 'sd']
  if (months.some(m => m.amounts.other != null)) columns.push('other')
  const labels = { sp: 'Sponsored Products', sb: 'Sponsored Brands', sd: 'Sponsored Display', other: it ? 'Altro' : 'Other' }
  const observed = it ? 'Spesa osservata' : 'Observed spend'
  return <details className="rounded-lg border p-3">
    <summary className="cursor-pointer font-semibold">{it ? 'Confronta la spesa con Amazon Ads' : 'Check spend against Amazon Ads'}</summary>
    <p className="mt-2 text-muted-foreground">{date(months[0].start)} – {date(months[months.length - 1].end)} · {it
      ? 'Tutte le campagne del profilo, incluse quelle in pausa. Verifica le stesse date, la valuta e i filtri nella console Amazon Ads.'
      : 'All campaigns in this profile, including paused campaigns. Match dates, currency and filters in the Amazon Ads console.'}</p>
    {!complete && <p className="mt-2 text-amber-800 dark:text-amber-300">{it
      ? 'Copertura parziale. I giorni verificati hanno report per tutti e tre i formati. Il trattino indica dati mancanti.'
      : 'Partial coverage. Verified days have reports for all three formats. A dash means data is missing.'}</p>}
    <div className="my-3 overflow-x-auto">
      <table className="w-full whitespace-nowrap text-right text-xs tabular-nums">
        <thead><tr>{[it ? 'Periodo' : 'Period', it ? 'Giorni verificati' : 'Verified days', ...columns.map(k => labels[k]), observed].map(label =>
          <th className="p-2 first:text-left" key={label} scope="col">{label}</th>)}</tr></thead>
        <tbody>{months.map(m => {
          const values = Object.values(m.amounts)
          return <tr className="border-t" key={m.start}>
            <th className="p-2 text-left font-medium" scope="row">{date(m.start)} – {date(m.end)}</th>
            <td className="p-2">{m.verified}/{days(m)}</td>
            {columns.map(k => <td key={k} className="p-2">{m.amounts[k] == null ? '—' : format.format(Number(m.amounts[k]))}</td>)}
            <td className="p-2 font-semibold">{values.length ? format.format(values.reduce<number>((sum, v) => sum + Number(v), 0)) : '—'}</td>
          </tr>
        })}</tbody>
        <tfoot><tr className="border-t font-semibold">
          <th colSpan={2} className="p-2 text-left" scope="row">{observed}</th>
          {columns.map(k => <td key={k} className="p-2">{months.some(m => m.amounts[k] != null)
            ? format.format(months.reduce((sum, m) => sum + Number(m.amounts[k] ?? 0), 0)) : '—'}</td>)}
          <td className="p-2">{format.format(Number(spend))}</td>
        </tr></tfoot>
      </table>
    </div>
    {complete && <div className="flex flex-wrap items-center gap-3">
      <label>{it ? 'Totale in console Amazon Ads' : 'Amazon Ads console total'}
        <input className="ms-2 w-36 rounded border bg-background px-2 py-1" inputMode="decimal" value={reference}
          placeholder={currency} onChange={event => setReference(event.target.value)} />
      </label>
      {reference.trim() && <span role="status">{amount == null
        ? (it ? 'Inserisci un importo valido.' : 'Enter a valid amount.')
        : (it ? 'Spesa osservata meno totale in console' : 'Observed spend minus console total') + ' · ' +
          format.format((Math.round(Number(spend) * 100) - amount) / 100)}</span>}
    </div>}
  </details>
}
