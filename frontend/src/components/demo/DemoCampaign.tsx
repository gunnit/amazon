import { ChevronDown } from 'lucide-react'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useTranslation } from '@/i18n'
import { totals, type DemoItem } from '@/lib/demoSales'
import { formatCurrency, formatDecimal, formatNumber } from '@/lib/utils'

// Italian search examples for the simulated IT marketplace. One targeted
// phrase per item, two customer queries behind it. All amounts are in cents.
const targeting: Record<string, [string, string, string]> = {
  'NV-B260': ['biberon anticolica', 'biberon anticolica 260 ml', 'biberon anticolica neonato'],
  'NV-B150': ['biberon in vetro', 'biberon in vetro 150 ml', 'biberon in vetro per neonati'],
  'NV-B330': ['biberon con manici', 'biberon con manici 330 ml', 'biberon con manici grandi'],
  'NV-T250': ['tazza con cannuccia', 'tazza con cannuccia 250 ml', 'tazza con cannuccia bambini'],
  'NV-T180': ['tazza antigoccia', 'tazza antigoccia 180 ml', 'tazza antigoccia primi sorsi'],
  'NV-A002': ['tettarelle in silicone', 'tettarelle in silicone 2 pezzi', 'tettarelle in silicone morbide'],
  'NV-A003': ['scovolino per biberon', 'scovolino per biberon e tettarelle', 'scovolino per biberon lungo'],
  'NV-A004': ['sterilizzatore da viaggio', 'sterilizzatore da viaggio per biberon', 'sterilizzatore da viaggio compatto'],
}

const money = (amount: number) => formatCurrency(amount / 100, 'EUR')
const roas = (paid: number, spend: number) => spend > 0 ? formatDecimal(paid / spend, 2) + '×' : '—'

function campaignRow(p: DemoItem) {
  const [keyword, first, second] = targeting[p.sku]
  const clicks = Math.round(p.spend / 52)
  const spend = Math.round(p.spend * 0.56)
  const paid = Math.round(p.paid / p.price * 0.68) * p.price
  const firstClicks = Math.round(clicks * 0.57)
  return {
    keyword, label: keyword, clicks, spend: p.spend, paid: p.paid,
    terms: [
      { keyword, label: first, clicks: firstClicks, spend, paid },
      { keyword, label: second, clicks: clicks - firstClicks, spend: p.spend - spend, paid: p.paid - paid },
    ],
  }
}

export function DemoCampaign({ products }: { products: DemoItem[] }) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const keywords = products.map(campaignRow).sort((a, b) => b.spend - a.spend)
  const terms = keywords.flatMap(row => row.terms).sort((a, b) => b.spend - a.spend)
  const { spend, paid } = totals(products)
  const clicks = keywords.reduce((n, row) => n + row.clicks, 0)
  const tabs = [
    { id: 'keywords', title: t('campaign.keywords'), items: keywords },
    { id: 'terms', title: t('analytics.searchTermsTab'), items: terms },
  ]
  return (
    <details className="group min-w-0 rounded-lg border bg-card">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-2 rounded-lg p-4 sm:px-6 [&::-webkit-details-marker]:hidden">
        <ChevronDown aria-hidden className="size-4 transition-transform group-open:rotate-180" />
        <span className="flex-1 basis-60 font-semibold">
          {it ? 'Parole chiave e termini di ricerca' : 'Keywords and search terms'}
        </span>
        <span className="text-sm text-muted-foreground">Sponsored Products · Demo</span>
        <span className="rounded-md bg-muted px-2 py-1 text-sm font-medium tabular-nums">ROAS {roas(paid, spend)}</span>
      </summary>
      <Tabs defaultValue="keywords" className="space-y-3 px-4 pb-5 sm:px-6">
        <p className="text-sm text-muted-foreground">{it
          ? 'La campagna Nuvella usa parole chiave a frase. Confronta le ricerche dei clienti per vedere quali generano più vendite a parità di spesa. I due report descrivono la stessa campagna simulata.'
          : 'The Nuvella campaign uses phrase matching. Compare customer searches to see which generate more revenue per euro spent. Both reports describe the same simulated campaign.'}</p>
        <TabsList className="h-auto max-w-full flex-wrap">
          {tabs.map(tab => <TabsTrigger key={tab.id} value={tab.id}>{tab.title}</TabsTrigger>)}
        </TabsList>
        {tabs.map(({ id, title, items }) => (
          <TabsContent key={id} value={id} className="max-h-96 overflow-auto rounded-md border">
            <table aria-label={title} className="w-full min-w-[36rem] text-right text-sm tabular-nums">
              <thead className="sticky top-0 bg-muted text-xs">
                <tr className="[&>th]:p-3">
                  <th scope="col" className="text-left">{title}</th>
                  <th scope="col">{t('reports.clicks')}</th>
                  <th scope="col">{t('reports.spend')}</th>
                  <th scope="col">{t('campaign.sales')}</th>
                  <th scope="col">ROAS</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {items.map(item => <tr key={item.label} className="[&>*]:px-3 [&>*]:py-2">
                  <th scope="row" className="text-left font-medium">
                    {item.label}
                    {id === 'terms' && <span className="block text-xs font-normal text-muted-foreground">
                      {it ? 'Parola chiave' : 'Keyword'} · {item.keyword}
                    </span>}
                  </th>
                  <td>{formatNumber(item.clicks)}</td><td>{money(item.spend)}</td>
                  <td>{money(item.paid)}</td><td>{roas(item.paid, item.spend)}</td>
                </tr>)}
              </tbody>
              <tfoot className="sticky bottom-0 border-t bg-muted font-semibold">
                <tr className="[&>*]:p-3">
                  <th scope="row" className="text-left">{it ? 'Totale selezione' : 'Selection total'}</th>
                  <td>{formatNumber(clicks)}</td><td>{money(spend)}</td><td>{money(paid)}</td><td>{roas(paid, spend)}</td>
                </tr>
              </tfoot>
            </table>
          </TabsContent>
        ))}
      </Tabs>
    </details>
  )
}
