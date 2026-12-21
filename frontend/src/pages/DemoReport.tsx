import { createPortal } from 'react-dom'
import { useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ArrowRight, Download, Printer } from 'lucide-react'
import { Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { ComparableSales } from '@/components/analytics/ComparableSales'
import { BrandOverviewCharts } from '@/components/brand-analysis/BrandOverviewCharts'
import { DemoCampaign } from '@/components/demo/DemoCampaign'
import { CatalogPreview } from '@/components/demo/CatalogPreview'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'
import { DEMO_ACCOUNT } from '@/lib/demoAccount'
import { categories, demoProducts, demoSplit, hourlySales, totals } from '@/lib/demoSales'
import { CHART_PRIMARY, CHART_POSITIVE } from '@/lib/chart-theme'
import { eyebrow } from '@/lib/editorial'
import { cn, downloadBlob, formatCurrency, formatNumber } from '@/lib/utils'

const money = (cents: number) => formatCurrency(cents / 100)
const growth = (before: number, after: number, it: boolean) => (after / before - 1).toLocaleString(
  it ? 'it-IT' : 'en-US', { style: 'percent', signDisplay: 'exceptZero', maximumFractionDigits: 1 },
)

function Tiles({ items }: { items: string[][] }) {
  return <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border md:grid-cols-4">
    {items.map(([name, value]) => <div key={name} className="bg-card p-4">
      <dt className={eyebrow}>{name}</dt>
      <dd className="mt-2 break-words text-lg font-semibold tabular-nums sm:text-xl">{value}</dd>
    </div>)}
  </dl>
}

// Only the demo routes mount this report. It has no query client, Amazon
// connection, account store or live report history.
export default function DemoReport() {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const { pathname } = useLocation()
  const brand = pathname === '/brand-analysis'
  const catalog = pathname === '/catalog'
  const [filter, setFilter] = useState('')
  const category = (key: string) => it ? key : ({ Biberon: 'Bottles', Tazze: 'Cups', Accessori: 'Accessories' }[key] ?? key)
  const products = demoProducts.filter(row => !filter || row.category === filter)
  const sum = totals(products)
  const period = brand ? '2024 → 2025' : it ? 'Novembre 2026' : 'November 2026'
  const title = brand ? t('brandAnalysis.title') : catalog ? t('nav.catalog') : t('nav.performance')
  const dataLabel = it ? 'Dati simulati' : 'Simulated data'
  const sections = brand
    ? ['2024', '2025', it ? 'Variazione' : 'Change']
    : catalog ? [it ? 'Prezzo' : 'Price', 'A+', 'Bullet point']
    : [it ? 'Unità' : 'Units', it ? 'Vendite' : 'Sales', it ? 'Organico' : 'Organic', 'Ads']
  const rows = products.map(p => [
    p.title, p.asin, p.sku, category(p.category),
    ...(brand ? [money(p.prior * 100), money(p.current * 100), growth(p.prior, p.current, it)]
      : catalog ? [money(p.price), p.aplus ? (it ? 'Presente' : 'Present') : (it ? 'Da creare' : 'Missing'), p.bullets + ' / 5']
      : [formatNumber(p.units), money(p.sales), money(p.organic), money(p.paid)]),
  ])
  const headers = [it ? 'Prodotto' : 'Product', 'ASIN', 'SKU', it ? 'Categoria' : 'Category', ...sections]
  const download = () => {
    const csv = [[dataLabel, it ? 'Paese' : 'Country', it ? 'Periodo' : 'Period', ...headers], ...rows.map(row => ['DEMO', 'IT', period, ...row])]
      .map(cols => cols.map(v => '"' + v.replace(/"/g, '""') + '"').join(';')).join('\r\n')
    downloadBlob(new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8' }), 'Nuvella-DEMO-' + pathname.slice(1) + '.csv')
  }
  const bySales = [...products].sort((a, b) => b.current - a.current)
  const leader = bySales[0]
  const leaderShare = (leader.current / sum.current).toLocaleString(it ? 'it-IT' : 'en-US', { style: 'percent', maximumFractionDigits: 1 })
  const hours = hourlySales(sum)
  const peak = hours.reduce((best, h) => h.units > best.units ? h : best)
  const hasAplus = products.filter(p => p.aplus).length
  const issues = products.filter(p => p.bullets < 5 || !p.aplus).length
  const label = filter ? category(filter) : it ? 'Tutte le categorie' : 'All categories'
  const summary = brand ? [
    [it ? 'Vendite 2025' : '2025 sales', money(sum.current * 100)],
    [it ? 'Vendite 2024' : '2024 sales', money(sum.prior * 100)],
    [it ? 'Crescita annua' : 'Annual growth', growth(sum.prior, sum.current, it)],
    [it ? 'Quota primo ASIN' : 'Top ASIN share', leaderShare],
  ] : catalog ? [
    [it ? 'Prodotti' : 'Products', String(products.length)],
    [it ? 'Con contenuti A+' : 'With A+ content', String(hasAplus)],
    [it ? 'Con 5 punti elenco' : 'With 5 bullets', String(products.filter(p => p.bullets === 5).length)],
    [it ? 'Schede da rivedere' : 'Listings to review', String(issues)],
  ] : [
    [it ? 'Vendite' : 'Sales', money(sum.sales)],
    [it ? 'Organico stimato' : 'Estimated organic', money(sum.sales - sum.paid)],
    [it ? 'Attribuite alle Ads' : 'Ad-attributed sales', money(sum.paid)],
    ['ROAS', (sum.paid / sum.spend).toLocaleString(it ? 'it-IT' : 'en-US', { maximumFractionDigits: 2 }) + '×'],
  ]
  return (
    <div className="min-w-0 space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className={eyebrow}>{DEMO_ACCOUNT.account_name} · Vendor IT · {dataLabel}</p>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight sm:text-3xl">{title}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{period} · {label} · {products.length} ASIN</p>
        </div>
        <div className="flex gap-2 print:hidden">
          <Button size="sm" variant="outline" onClick={download}><Download className="mr-2 size-4" />CSV</Button>
          <Button size="sm" variant="outline" onClick={() => window.print()}><Printer className="mr-2 size-4" />{it ? 'Stampa / PDF' : 'Print / PDF'}</Button>
        </div>
      </header>

      <div role="group" aria-label={it ? 'Categoria' : 'Category'} className="flex flex-wrap gap-1 border-b print:hidden">
        {['', ...categories].map(key => (
          <button key={key} type="button" aria-pressed={key === filter} onClick={() => setFilter(key)}
            className="border-b-2 border-transparent px-3 py-2 text-sm text-muted-foreground hover:text-foreground aria-pressed:border-primary aria-pressed:font-medium aria-pressed:text-foreground">
            {key ? category(key) : it ? 'Tutte' : 'All'}
          </button>
        ))}
      </div>
      {brand ? <>
        <Tiles items={summary} />
        <p className="text-sm leading-relaxed">
          <strong>{leader.title}</strong> {it
            ? 'genera il ' + leaderShare + ' delle vendite selezionate nel 2025. Il fatturato del prodotto cresce del ' + growth(leader.prior, leader.current, it).replace('+', '') + ' sul 2024.'
            : 'accounts for ' + leaderShare + ' of selected sales in 2025. Product revenue grew by ' + growth(leader.prior, leader.current, it).replace('+', '') + ' year over year.'}
        </p>
        <BrandOverviewCharts currency="EUR" metrics={{
          total_revenue_2024: sum.prior, total_revenue_2025: sum.current, active_asins_2025: products.length, inactive_asins_2025: 0,
          top_5_asins: bySales.map(p => ({ asin: p.asin, product_name: p.title, revenue_2025: p.current })),
        }} />
      </> : catalog ? <>
        <Tiles items={summary} />
        <CatalogPreview key={filter} products={products} />
      </> : <>
        <ComparableSales data={demoSplit(sum)} requestedDays={30} />
        <section className="space-y-3 rounded-lg border bg-card p-4 sm:p-6">
          <h2 className="font-semibold">{it ? 'Acquisti dei clienti e spesa Ads per ora' : 'Customer purchases and hourly ad spend'}</h2>
          <p className="text-sm text-muted-foreground">
            {it ? 'Picco di vendita alle ' : 'Peak sales at '}{peak.hour}:00 CET · {formatNumber(peak.units)} {it ? 'unità su' : 'units of'} {formatNumber(sum.units)} · {dataLabel}
          </p>
          <ResponsiveContainer width="100%" height={240}>
            <ComposedChart data={hours} margin={{ left: -16, right: -6 }}>
              <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="hsl(var(--border))" />
              <XAxis dataKey="hour" tickLine={false} axisLine={false} fontSize={11} />
              <YAxis yAxisId="units" tickLine={false} axisLine={false} fontSize={11} />
              <YAxis yAxisId="spend" orientation="right" tickLine={false} axisLine={false} fontSize={11} unit=" €" />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Tooltip contentStyle={{ background: 'hsl(var(--card))', borderRadius: 8, fontSize: 12 }} labelFormatter={v => v + ':00 CET'} />
              <Bar dataKey="units" name={it ? 'Unità vendute' : 'Units sold'} yAxisId="units" fill={CHART_PRIMARY} radius={[3, 3, 0, 0]} />
              <Line dataKey="spend" name={it ? 'Spesa Ads (€)' : 'Ad spend (€)'} yAxisId="spend" stroke={CHART_POSITIVE} strokeWidth={3} dot={false} />
            </ComposedChart>
          </ResponsiveContainer>
          <p className="text-sm">{it
            ? 'La spesa pubblicitaria si concentra a mezzogiorno, mentre gli acquisti aumentano la sera. Prova a spostare parte del budget tra le 19 e le 22 e confronta il ROAS a parità di spesa.'
            : 'Spend peaks at noon, while purchases rise in the evening. Test shifting some budget to 19:00–22:00 and compare ROAS at the same total spend.'}</p>
        </section>
        <DemoCampaign products={products} />
      </>}
      <section className="min-w-0 overflow-hidden rounded-lg border bg-card">
        <h2 className="p-4 font-semibold">{it ? 'Dettaglio prodotti' : 'Product details'}</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm tabular-nums print:text-[10px]">
            <thead className="bg-muted/50 text-xs text-muted-foreground">
              <tr>{headers.map((h, index) => <th key={h} className={cn('px-3 py-3 font-medium print:px-1', index >= 4 && 'text-right')}>{h}</th>)}</tr>
            </thead>
            <tbody>{rows.map(row => <tr key={row[1]} className="border-t">
              {row.map((cell, i) => <td key={i} className={cn('px-3 py-3 print:px-1', i === 0 ? 'min-w-44 font-medium print:min-w-0' : 'whitespace-nowrap',
                i === 1 && 'font-mono text-xs print:text-[9px]', i >= 4 && 'text-right')}>{cell}</td>)}
            </tr>)}</tbody>
          </table>
        </div>
      </section>
      {createPortal(
        <article className="hidden space-y-5 bg-white text-slate-900 print:block" data-demo-print="">
          <style>{'@media print {body > :not([data-demo-print]) {display:none !important} @page {size:A4 landscape;margin:16mm}}'}</style>
          <p className="text-sm">Inthezon · Demo · {dataLabel} · IT · {period}</p>
          <h1 className="text-2xl font-semibold">Nuvella · {title} · {label}</h1>
          <dl className="grid grid-cols-4 border-y border-slate-300 py-3">
            {summary.map(([key, value]) => <div key={key}>
              <dt className="text-xs text-slate-600">{key}</dt><dd className="text-lg font-semibold">{value}</dd>
            </div>)}
          </dl>
          <table className="w-full text-left text-xs tabular-nums">
            <thead className="text-slate-600"><tr>{headers.map((h, i) =>
              <th key={h} className={cn('p-2 font-medium', i >= 4 && 'text-right')}>{h}</th>)}</tr></thead>
            <tbody>{rows.map(row => <tr key={row[1]} className="border-t border-slate-200">
              {row.map((v, i) => <td key={i} className={cn('p-2', i >= 4 && 'text-right')}>{v}</td>)}
            </tr>)}</tbody>
          </table>
          <p className="border-l-4 border-indigo-400 pl-3 text-sm">
            {brand ? leader.title + (it ? ' genera il ' : ' accounts for ') + leaderShare + (it ? ' delle vendite selezionate nel 2025.' : ' of selected 2025 sales.')
              : catalog ? (it ? 'Verifica dei contenuti A+ e dei cinque punti elenco per ogni scheda. I prezzi sono simulati.' : 'A+ and five-bullet check for each listing. Prices are simulated.')
              : (it ? 'Picco degli acquisti alle ' : 'Purchases peak at ') + peak.hour + ':00 CET · ' +
                formatNumber(sum.units) + (it ? ' unità nel mese · Spesa Ads ' : ' units this month · Ad spend ') + money(sum.spend)}
          </p>
        </article>, document.body,
      )}
      <Button asChild className="print:hidden">
        <Link to={(brand ? '/market-research' : catalog ? '/brand-analysis' : '/catalog') + '?demo=1'}>
          {t(brand ? 'nav.marketResearch' : catalog ? 'nav.brandAnalysis' : 'nav.catalog')}<ArrowRight className="ml-2 size-4" />
        </Link>
      </Button>
    </div>
  )
}
