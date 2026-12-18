import { useState } from 'react'
import { useTranslation } from '@/i18n'
import { useFilterStore } from '@/store/filterStore'
import { campaignAlias } from '@/components/CampaignLink'

export interface CampaignBatch {
  start: string
  end: string
  currency: string
  spend: string | number
  daily_overlap: boolean
  in_range: boolean
  campaigns: { start: string; end: string; campaign_id: string; kind: string; spend: string; clicks: number; impressions: number; purchases: number; sales: string }[]
}

export function CampaignPeriods({ accountId, periods, spend, currency }: {
  accountId: string
  periods: CampaignBatch[]; spend: number | null; currency: string
}) {
  const { language, t } = useTranslation()
  const masked = useFilterStore(s => s.campaignPrivacy)
  const it = language === 'it'
  const [reference, setReference] = useState('')
  const format = new Intl.NumberFormat(language, { style: 'currency', currency })
  const usable = periods.filter(p => p.in_range && !p.daily_overlap && p.currency === currency)
  const subtotal = usable.reduce((sum, p) => sum + Number(p.spend), 0)
  const provisional = Number(spend ?? 0) + subtotal
  const benchmark = /^\d{1,12}([.,]\d{1,2})?$/.test(reference) ? Number(reference.replace(',', '.')) : null
  const day = (value: string) => new Date(value + 'T12:00:00Z').toLocaleDateString(language, { timeZone: 'UTC' })
  return <section className="space-y-3 rounded-lg border bg-muted/20 p-3">
    <h4 className="font-semibold">{it ? 'Spesa Ads per periodo' : 'Ad spend by period'}</h4>
    <p className="text-muted-foreground">{it
      ? 'Gli export senza dettaglio giornaliero restano separati. La somma provvisoria include solo periodi interi senza sovrapposizioni e può escludere alcuni formati pubblicitari.'
      : 'Exports without daily figures stay separate. The provisional sum includes only whole periods without overlap and may be missing ad formats.'}</p>
    {periods.map(p => <details key={p.start} className="rounded border bg-background p-2">
      <summary className="cursor-pointer font-medium">
        {day(p.start)} – {day(p.end)} · {format.format(Number(p.spend))}
        {p.daily_overlap && (it ? ' · Escluso per sovrapposizione con dati giornalieri' : ' · Excluded due to daily overlap')}
        {!p.in_range && (it ? ' · Escluso perché il periodo è parziale' : ' · Excluded due to partial selection')}
      </summary>
      <div className="mt-2 overflow-auto">
        <table className="w-full whitespace-nowrap text-right text-xs">
          <thead><tr>{[it ? 'Campagna' : 'Campaign', it ? 'Periodo' : 'Period', it ? 'Spesa' : 'Spend',
            it ? 'Impressioni' : 'Impressions', it ? 'Clic' : 'Clicks', it ? 'Acquisti' : 'Purchases',
            it ? 'Vendite' : 'Sales'].map(label => <th scope="col" key={label} className="p-2 first:text-left">{label}</th>)}</tr></thead>
          <tbody>{p.campaigns.map(c => <tr key={c.campaign_id} className="border-t">
            <th scope="row" className="p-2 text-left font-medium">{c.kind.toUpperCase()} · {masked
              ? t('campaign.alias', { code: campaignAlias(accountId, c.campaign_id) }) : c.campaign_id}</th>
            <td className="p-2">{day(c.start)} – {day(c.end)}</td>
            <td className="p-2">{format.format(Number(c.spend))}</td>
            <td className="p-2">{c.impressions.toLocaleString(language)}</td>
            <td className="p-2">{c.clicks.toLocaleString(language)}</td>
            <td className="p-2">{c.purchases.toLocaleString(language)}</td>
            <td className="p-2">{format.format(Number(c.sales))}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">{it
        ? 'Acquisti e vendite come da export. Finestra di attribuzione non indicata.'
        : 'Purchases and sales as exported. Attribution window unspecified.'}</p>
    </details>)}
    {usable.length > 0 && <div className="space-y-2">
      <p>{it ? 'Totale export inclusi' : 'Included exports'} · {format.format(subtotal)}</p>
      <p className="font-semibold">{it ? 'Somma provvisoria con i dati giornalieri' : 'Provisional sum including daily data'} · {format.format(provisional)}</p>
      <label className="flex flex-wrap items-center gap-2">{it ? 'Spesa Amazon per le stesse date e filtri' : 'Amazon spend with the same dates and filters'}
        <input className="w-36 rounded border bg-background px-2 py-1" inputMode="decimal" value={reference}
          onChange={e => setReference(e.target.value.trim())} placeholder={currency} />
      </label>
      {reference && <p role="status">{benchmark == null ? (it ? 'Inserisci il valore senza separatori delle migliaia.' : 'Enter an amount without thousands separators.')
        : (it ? 'Scostamento rispetto ad Amazon' : 'Difference from Amazon') + ' · ' +
          format.format((Math.round(provisional * 100) - Math.round(benchmark * 100)) / 100)}</p>}
    </div>}
  </section>
}
