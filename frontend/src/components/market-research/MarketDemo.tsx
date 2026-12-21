import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link } from 'react-router-dom'
import { ArrowRight, Crosshair, Download, Globe, Printer, Search } from 'lucide-react'
import { eyebrow } from '@/lib/editorial'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useTranslation } from '@/i18n'
import { DEMO_ACCOUNT, DEMO_ASIN, DEMO_ID } from '@/lib/demoAccount'
import { demoBottles, type DemoBottle } from '@/lib/demoMarket'
import { ResearchMarketplace } from '@/lib/market-research'
import { downloadBlob, formatCurrency, formatNumber } from '@/lib/utils'
import BsrPositionChart from './BsrPositionChart'
import CompetitorTable from './CompetitorTable'
import CompetitorTracking from './CompetitorTracking'
import MarketPositionSummary from './MarketPositionSummary'
import MarketTracker, { type MarketTrackerState } from './MarketTracker'
import PriceDistributionChart from './PriceDistributionChart'

function exportDemoCsv(rows: DemoBottle[], it: boolean) {
  const headers = it
    ? ['Dati simulati', 'ASIN', 'Prodotto', 'Prezzo EUR', 'BSR', 'Recensioni', 'Valutazione', 'Unità', 'Fatturato EUR']
    : ['Simulated data', 'ASIN', 'Product', 'Price EUR', 'BSR', 'Reviews', 'Rating', 'Units', 'Revenue EUR']
  const decimal = (n: number) => n.toFixed(2).replace('.', it ? ',' : '.')
  const lines = [headers, ...rows.map(row => [
    'Demo 2026-11 IT', row.asin, row.title, decimal(row.price), row.bsr, row.review_count,
    decimal(row.rating), row.units, decimal(row.revenue),
  ])]
  const csv = lines.map(line => line.map(value => '"' + String(value).replace(/"/g, '""') + '"').join(it ? ';' : ',')).join('\r\n')
  downloadBlob(new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8' }), 'Inthezon-DEMO-IT-2026-11-' + rows[0].asin + '.csv')
}

function DemoReport({ product }: { product: DemoBottle }) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const peers = demoBottles.filter(row => row !== product)
  const rows = [product, ...peers]
  const ordered = [...rows].sort((a, b) => b.units - a.units)
  const total = rows.reduce((sum, row) => sum + row.units, 0)
  const share = (row: DemoBottle) => (row.units * 100 / total).toLocaleString(it ? 'it-IT' : 'en-US', { maximumFractionDigits: 1 }) + '%'
  const average = peers.reduce((s, r) => s + r.price, 0) / peers.length
  const label = it ? 'Demo · Dati simulati · Italia · Novembre 2026' : 'Demo · Simulated data · Italy · November 2026'
  const rank = ordered.indexOf(product) + 1
  const summary = it
    ? product.brand + ' è al ' + rank + 'º posto su ' + rows.length + ' prodotti per volume, con ' + share(product) + ' delle unità del campione. Il prezzo medio degli altri cinque biberon è di ' + formatCurrency(average) + '.'
    : product.brand + ' ranks ' + rank + ' of ' + rows.length + ' by volume, with ' + share(product) + ' of units in this sample. The five other bottles average ' + formatCurrency(average) + '.'
  const action = product.price < average
    ? (it ? 'Evidenziare la capacità e il prezzo nella creatività. Confrontare il tasso di conversione prima e dopo la modifica.' : 'Highlight volume and price in the creative. Compare conversion before and after the change.')
    : (it ? 'Testare una seconda immagine che mostri la valvola anticolica e misurare la conversione a prezzo invariato.' : 'Test a second image showing the vent and measure conversion while keeping the price unchanged.')
  const title = product.title
  const headers = it
    ? ['Brand', 'Prezzo', 'Valutazione', 'Recensioni', 'BSR', 'Unità', 'Quota', 'Fatturato']
    : ['Brand', 'Price', 'Rating', 'Reviews', 'BSR', 'Units', 'Share', 'Revenue']
  const table = (
    <table className="w-full whitespace-nowrap text-right text-sm tabular-nums print:text-xs">
      <thead><tr>{headers.map((header, i) => (
        <th key={header} className={'border-b p-2 font-medium text-muted-foreground ' + (!i ? 'text-left' : '')}>{header}</th>
      ))}</tr></thead>
      <tbody>{ordered.map(row => (
        <tr key={row.asin} className={row === product ? 'bg-primary/5 font-semibold' : ''}>
          <th scope="row" className="sticky left-0 border-b bg-card p-2 text-left font-medium print:static">{row.brand}</th>
          <td className="border-b p-2">{formatCurrency(row.price)}</td>
          <td className="border-b p-2">{row.rating.toLocaleString(it ? 'it-IT' : 'en-US')} / 5</td>
          <td className="border-b p-2">{formatNumber(row.review_count)}</td>
          <td className="border-b p-2">{row.bsr}</td>
          <td className="border-b p-2">{formatNumber(row.units)}</td>
          <td className="border-b p-2">
            <span className="mr-2 inline-block w-20 overflow-hidden rounded bg-muted align-middle print:hidden">
              <span className="block h-2 rounded bg-primary" style={{ width: (100 * row.units / ordered[0].units) + '%' }} />
            </span>
            {share(row)}
          </td>
          <td className="border-b p-2">{formatCurrency(row.revenue)}</td>
        </tr>
      ))}</tbody>
    </table>
  )
  return (
    <section className="space-y-4" aria-label={label}>
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0">
          <div className="space-y-2">
            <p className={eyebrow}>{product.asin} · {it ? 'Quota sul campione' : 'Share of sample'}</p>
            <CardTitle>{title}</CardTitle>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => exportDemoCsv(rows, it)}>
              <Download className="mr-2 h-4 w-4" />CSV
            </Button>
            <Button variant="outline" size="sm" onClick={() => window.print()}>
              <Printer className="mr-2 h-4 w-4" />{it ? 'Stampa / PDF' : 'Print / PDF'}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm">{summary}</p>
          <div className="overflow-auto">{table}</div>
          <p className="rounded-lg bg-muted/60 p-4 text-sm">
            <strong>{it ? 'Test consigliato' : 'Suggested test'}</strong> · {action}
          </p>
        </CardContent>
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <PriceDistributionChart results={rows} />
        <BsrPositionChart results={rows} referenceAsin={product.asin} />
      </div>
      <Card>
        <CardHeader><CardTitle>{t('marketResearch.comparison')}</CardTitle></CardHeader>
        <CardContent><CompetitorTable product={product} competitors={peers} /></CardContent>
      </Card>
      <MarketPositionSummary product={product} competitors={peers} />
      {createPortal(
        <article className="hidden space-y-5 text-black print:block" data-demo-market-print="">
          <style>{'@media print {body > :not([data-demo-market-print]) {display:none !important} @page {size:A4 landscape;margin:16mm}}'}</style>
          <p className="text-sm">Inthezon · {label}</p>
          <h1 className="text-2xl font-semibold">{title} · {product.asin}</h1>
          <p>{summary}</p>
          {table}
          <p><strong>{it ? 'Test consigliato' : 'Suggested test'}</strong> · {action}</p>
        </article>,
        document.body,
      )}
    </section>
  )
}

// This branch mounts instead of the live queries, mutations and report history.
export default function MarketDemo() {
  const { language, t } = useTranslation()
  const it = language === 'it'
  const [tracker, setTracker] = useState<MarketTrackerState>({
    enrichAsin: false, searchType: 'keyword', searchQuery: 'biberon', searchResults: demoBottles, referenceAsin: DEMO_ASIN,
  })
  const [report, setReport] = useState<DemoBottle>()
  const target = useRef<HTMLDivElement>(null)
  return (
    <ResearchMarketplace.Provider value="IT">
      <div className="space-y-5">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className={eyebrow}>{DEMO_ACCOUNT.account_name} · Vendor IT · {it ? 'Dati simulati' : 'Simulated data'}</p>
            <h1 className="mt-2 text-2xl font-semibold tracking-tight sm:text-3xl">{t('marketResearch.title')}</h1>
            <p className="mt-1 text-sm text-muted-foreground">
              {it ? 'Novembre 2026 · Biberon anticolica' : 'November 2026 · Anti-colic bottles'} · {demoBottles.length} ASIN
            </p>
          </div>
          <Button variant="outline" size="sm" asChild>
            <Link to="/brand-analysis?demo=1">{t('nav.brandAnalysis')}<ArrowRight className="ml-2 h-4 w-4" /></Link>
          </Button>
        </header>
        <Tabs defaultValue="product-analysis" className="space-y-4">
          <TabsList>
            <TabsTrigger value="product-analysis" className="gap-2"><Search className="h-4 w-4" />{t('marketResearch.productAnalysisTab')}</TabsTrigger>
            <TabsTrigger value="market-search" className="gap-2"><Globe className="h-4 w-4" />{t('marketResearch.marketTrackerTab')}</TabsTrigger>
            <TabsTrigger value="competitor-tracking" className="gap-2"><Crosshair className="h-4 w-4" />{t('competitorTracking.tab')}</TabsTrigger>
          </TabsList>
          <TabsContent value="product-analysis"><DemoReport product={demoBottles[0]} /></TabsContent>
          <TabsContent value="market-search" className="space-y-4">
            <MarketTracker
              selectedAccount={DEMO_ID}
              analysisLanguage={language}
              state={tracker}
              onStateChange={state => { setTracker(state); setReport(undefined) }}
              onGenerateReport={params => {
                setReport(demoBottles.find(row => row.asin === params.source_asin))
                requestAnimationFrame(() => target.current?.scrollIntoView({ block: 'start', behavior: 'smooth' }))
              }}
              isGenerating={false}
            />
            {report && <div ref={target} className="scroll-mt-20"><DemoReport product={report} /></div>}
          </TabsContent>
          <TabsContent value="competitor-tracking">
            <CompetitorTracking selectedAccount={DEMO_ID} products={undefined} />
          </TabsContent>
        </Tabs>
      </div>
    </ResearchMarketplace.Provider>
  )
}
