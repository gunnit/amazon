import { useContext, useState } from 'react'
import { DEMO_ID } from '@/lib/demoAccount'
import { demoBottles, demoHistory, demoWatchlist } from '@/lib/demoMarket'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from 'recharts'
import { Crosshair, Info, LineChart as LineChartIcon, Loader2, Plus, Trash2 } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { competitorsApi } from '@/services/api'
import { CHART_PRIMARY } from '@/lib/chart-theme'
import { ResearchMarketplace, formatMarketPrice, productToSnapshot } from '@/lib/market-research'
import { formatDate, formatNumber } from '@/lib/utils'
import { useTranslation } from '@/i18n'
import { apiErrorDetail } from '@/lib/apiError'
import CompetitorTable from './CompetitorTable'
import type {
  CompetitorHistoryResponse,
  Product,
  ProductSnapshot,
  TrackedCompetitor,
} from '@/types'

const ASIN_RE = /^[A-Z0-9]{10}$/

// Historic watchlists are shared by organization and have no category or
// account field. Suggest matches from titles, never assume that a shared
// store or a previous search means two products should be compared.
const noise = new Set('with from pack size pieces pezzi confezione pezzo senza confezioni prodotto prodotti formato confezionato made italy italia nero bianco grigio rosa blu colore black white'.split(' '))

function terms(text: string | null) {
  return (text || '').normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase()
    .split(/[^a-z]+/).filter(term => term.length >= 4 && !noise.has(term))
}

function suggestPeers(product: Product, competitors: TrackedCompetitor[]) {
  const excluded = new Set(terms(product.brand))
  const tokens = new Set(terms(product.title).filter(term => !excluded.has(term)))
  const category = terms(product.category)
  return competitors.filter(row => {
    const words = new Set(terms(row.title))
    return (category.length > 0 && category.every(token => words.has(token))) ||
      (tokens.size > 0 && [...tokens].filter(token => words.has(token)).length >= Math.min(2, tokens.size))
  }).map(row => row.id)
}

interface CompetitorTrackingProps {
  selectedAccount: string
  products: Product[] | undefined
}

function toSnapshot(competitor: TrackedCompetitor): ProductSnapshot {
  return {
    asin: competitor.asin,
    title: competitor.title,
    brand: competitor.brand,
    category: null,
    price: competitor.current_price,
    bsr: competitor.current_bsr,
    review_count: competitor.review_count,
    rating: competitor.rating,
  }
}

function HistoryCharts({ history }: { history: CompetitorHistoryResponse }) {
  const marketplace = useContext(ResearchMarketplace)
  const { t } = useTranslation()

  const pricePoints = history.points.filter((p) => p.price != null)
  const bsrPoints = history.points.filter((p) => p.bsr != null)

  if (pricePoints.length < 2 && bsrPoints.length < 2) {
    return (
      <p className="text-sm text-muted-foreground py-3">
        {t('competitorTracking.historyEmpty')}
      </p>
    )
  }

  return (
    <div className="grid gap-3 md:grid-cols-2 py-3">
      {pricePoints.length >= 2 && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-2">
            {t('competitorTracking.priceHistory')}
          </p>
          <ResponsiveContainer width="100%" height={160}>
            <LineChart data={pricePoints} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" opacity={0.3} />
              <XAxis dataKey="date" tick={{ fontSize: 10 }} tickFormatter={(d) => formatDate(d)} />
              <YAxis tick={{ fontSize: 10 }} domain={['auto', 'auto']} width={48} />
              <Tooltip
                labelFormatter={(d) => formatDate(String(d))}
                formatter={(value: number) => [formatMarketPrice(value, marketplace), t('marketResearch.price')]}
              />
              <Line type="monotone" dataKey="price" stroke={CHART_PRIMARY} strokeWidth={2} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
      {bsrPoints.length >= 2 && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-2">
            {t('competitorTracking.bsrHistory')}
          </p>
          <ResponsiveContainer width="100%" height={160}>
            <LineChart data={bsrPoints} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" opacity={0.3} />
              <XAxis dataKey="date" tick={{ fontSize: 10 }} tickFormatter={(d) => formatDate(d)} />
              <YAxis tick={{ fontSize: 10 }} reversed domain={['auto', 'auto']} width={48} />
              <Tooltip
                labelFormatter={(d) => formatDate(String(d))}
                formatter={(value: number) => [formatNumber(value), 'BSR']}
              />
              <Line type="monotone" dataKey="bsr" stroke={CHART_PRIMARY} strokeWidth={2} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  )
}

export default function CompetitorTracking({ selectedAccount, products }: CompetitorTrackingProps) {
  const marketplace = useContext(ResearchMarketplace)
  const { t, language } = useTranslation()
  const it = language === 'it'
  const { toast } = useToast()
  const queryClient = useQueryClient()

  const [newAsin, setNewAsin] = useState('')
  const [historyCompetitorId, setHistoryCompetitorId] = useState<string | null>(null)
  const [comparisonAsin, setComparisonAsin] = useState('')

  const [brandFilter, setBrandFilter] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('')
  const [peerIds, setPeerIds] = useState<string[] | null>(null)
  const demo = selectedAccount === DEMO_ID
  const { data: tracked, isLoading } = useQuery<TrackedCompetitor[]>({
    queryKey: demo ? ['demo-watchlist'] : ['competitors'],
    queryFn: () => competitorsApi.list(),
    enabled: !demo,
  })
  const competitors = demo ? demoWatchlist : (tracked || []).filter(item =>
    !selectedAccount || (!!marketplace && item.marketplace === marketplace),
  )

  const historyQuery = useQuery<CompetitorHistoryResponse>({
    queryKey: [demo ? 'demo-watchlist' : 'competitors', historyCompetitorId, 'history'],
    queryFn: () => competitorsApi.history(historyCompetitorId!),
    enabled: !demo && !!historyCompetitorId,
  })
  const history = demo && historyCompetitorId ? demoHistory(historyCompetitorId) : historyQuery.data

  const fillReviews = useMutation({
    mutationFn: competitorsApi.fillReviews,
    retry: false,
    onSuccess: ({ checked, updated, error }) => {
      if (updated) queryClient.invalidateQueries({ queryKey: ['competitors'] })
      const progress = it
        ? `${updated} prodotti aggiornati su ${checked} verificati.`
        : `${updated} of ${checked} checked products updated.`
      const detail = error === 'helium10_auth'
        ? (it ? 'Collega Helium 10 da Analisi Brand.' : 'Connect Helium 10 in Brand Analysis.')
        : error === 'helium10_quota'
          ? (it ? 'Quota Helium 10 esaurita.' : 'Helium 10 request limit reached.')
          : error ? (it ? 'Servizio non disponibile.' : 'Service unavailable.') : ''
      toast({
        variant: error ? 'destructive' : 'default',
        title: 'Helium 10',
        description: [progress, detail].filter(Boolean).join(' '),
      })
    },
    onError: () => toast({ variant: 'destructive', title: it ? 'Aggiornamento non riuscito' : 'Review update failed' }),
  })

  const addMutation = useMutation({
    mutationFn: (asin: string) => competitorsApi.add({ asin, account_id: selectedAccount }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['competitors'] })
      setNewAsin('')
      toast({ title: t('competitorTracking.added') })
    },
    onError: (error: unknown) => {
      const err = error as { response?: { status?: number; data?: { detail?: string } } }
      const isConflict = err?.response?.status === 409
      toast({
        variant: 'destructive',
        title: isConflict
          ? t('competitorTracking.alreadyTracked')
          : t('competitorTracking.addFailed'),
        description: isConflict ? undefined : apiErrorDetail(err, t),
      })
    },
  })

  const removeMutation = useMutation({
    mutationFn: (id: string) => competitorsApi.remove(id),
    onSuccess: (_data, id) => {
      queryClient.invalidateQueries({ queryKey: ['competitors'] })
      if (historyCompetitorId === id) setHistoryCompetitorId(null)
      toast({ title: t('competitorTracking.removed') })
    },
    onError: () => {
      toast({ variant: 'destructive', title: t('competitorTracking.removeFailed') })
    },
  })

  const handleAdd = () => {
    const asin = newAsin.trim().toUpperCase()
    if (!ASIN_RE.test(asin)) {
      toast({ variant: 'destructive', title: t('competitorTracking.invalidAsin') })
      return
    }
    addMutation.mutate(asin)
  }

  const comparisonProduct = products?.find((p) => p.asin === comparisonAsin)
  const available = competitors.filter(row => row.asin !== comparisonAsin)
  const suggested = comparisonProduct ? suggestPeers(comparisonProduct, available) : []
  const selectedIds = peerIds ?? suggested
  // The watchlist does not store a category. Expose title matching explicitly.
  const visiblePeers = available.filter(row =>
    (row.brand ?? '').toLowerCase().includes(brandFilter.trim().toLowerCase()) &&
    (row.title ?? '').toLowerCase().includes(categoryFilter.trim().toLowerCase())
  ).sort((a, b) => Number(suggested.includes(b.id)) - Number(suggested.includes(a.id)))
  const peers = available.filter(row => selectedIds.includes(row.id))
  const hasCompetitors = competitors.length > 0

  return (
    <div className="min-w-0 max-w-full space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Crosshair className="h-5 w-5" />
            {t('competitorTracking.title')}
          </CardTitle>
          <CardDescription>{demo
            ? (it ? 'Prezzi e posizioni dei cinque biberon monitorati. Apri il grafico di una riga per vedere il mese.' : 'Prices and ranks of five tracked bottles. Open a row’s chart to see the month.')
            : !selectedAccount
              ? (it ? 'Lista condivisa di tutti i marketplace. Seleziona un account per filtrare per Paese e confrontare un prodotto.' : 'Shared watchlist across all stores. Choose an account to filter by country and compare a product.')
              : (it ? 'Lista condivisa per il marketplace selezionato. Scegli un prodotto in basso per confrontarlo solo con i concorrenti pertinenti.' : 'Shared watchlist for the selected marketplace. Choose a product below to compare it with relevant competitors.')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {!demo && <>
            {/* Add competitor */}
            <div className="flex flex-wrap items-center gap-2">
              <Input
                value={newAsin}
                onChange={(e) => setNewAsin(e.target.value)}
                placeholder={t('competitorTracking.addPlaceholder')}
                className="w-[280px] font-mono"
                disabled={!selectedAccount || addMutation.isPending}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleAdd()
                }}
              />
              <Button
                onClick={handleAdd}
                disabled={!selectedAccount || !newAsin.trim() || addMutation.isPending}
              >
                {addMutation.isPending ? (
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                ) : (
                  <Plus className="mr-2 h-4 w-4" />
                )}
                {addMutation.isPending
                  ? t('competitorTracking.adding')
                  : t('competitorTracking.add')}
              </Button>
            </div>
            {!selectedAccount && (
              <p className="text-xs text-muted-foreground">
                {t('competitorTracking.selectAccountFirst')}
              </p>
            )}

            {/* Honest data-source note */}
            <Alert>
              <Info className="h-4 w-4" />
              <AlertDescription>
                {it
                  ? 'Il monitoraggio usa i dati Amazon. Helium 10 può integrare voti e conteggi delle recensioni mancanti per i prodotti monitorati in tutta l’organizzazione. I valori esistenti restano invariati.'
                  : 'Tracking uses Amazon data. Helium 10 can fill missing ratings and review counts for products tracked across the organization. Existing values are preserved.'}
              </AlertDescription>
            </Alert>
            {competitors?.some(row => row.rating == null || row.review_count == null) && (
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="outline" disabled={fillReviews.isPending} onClick={() => fillReviews.mutate()}>
                  {fillReviews.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  {it ? 'Integra recensioni da Helium 10' : 'Fill reviews from Helium 10'}
                </Button>
                <span className="text-xs text-muted-foreground">
                  {it ? 'Usa fino a 10 richieste della quota Helium 10.' : 'Uses up to 10 Helium 10 requests.'}
                </span>
              </div>
            )}

          </>}

          {/* Tracked list */}
          {isLoading ? (
            <div className="flex justify-center py-6">
              <Loader2 className="h-6 w-6 animate-spin text-primary" />
            </div>
          ) : !hasCompetitors ? (
            <div className="flex flex-col items-center py-10">
              <Crosshair className="h-10 w-10 text-muted-foreground/40 mb-3" />
              <p className="text-sm font-medium mb-1">{t('competitorTracking.empty')}</p>
              <p className="text-xs text-muted-foreground text-center max-w-sm">
                {t('competitorTracking.emptyDesc')}
              </p>
            </div>
          ) : (
            <div className="max-w-full overflow-x-auto rounded-lg border">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b bg-muted/50">
                    <th className="px-3 py-2 text-left font-medium">{t('marketResearch.asin')}</th>
                    <th className="px-3 py-2 text-left font-medium">{t('marketResearch.title2')}</th>
                    <th className="px-3 py-2 text-right font-medium">{t('marketResearch.price')}</th>
                    <th className="px-3 py-2 text-right font-medium">{t('marketResearch.bsr')}</th>
                    <th className="px-3 py-2 text-right font-medium">{t('marketResearch.reviews')}</th>
                    <th className="px-3 py-2 text-right font-medium">{t('marketResearch.rating')}</th>
                    <th className="px-3 py-2 text-right font-medium">{t('competitorTracking.lastUpdate')}</th>
                    <th className="px-3 py-2" />
                  </tr>
                </thead>
                <tbody>
                  {competitors.map((competitor) => (
                    <tr key={competitor.id} className="border-b last:border-0">
                      <td className="px-3 py-2 font-mono text-xs">
                        {competitor.asin}
                        {!selectedAccount && <span className="ml-2 text-muted-foreground">{competitor.marketplace}</span>}
                      </td>
                      <td className="px-3 py-2 max-w-[240px] truncate" title={competitor.title || ''}>
                        {competitor.title || '—'}
                        {competitor.brand && !competitor.title?.includes(competitor.brand) && (
                          <span className="ml-2 text-xs text-muted-foreground">{competitor.brand}</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-xs">
                        {competitor.current_price != null
                          ? formatMarketPrice(competitor.current_price, competitor.marketplace)
                          : t('marketResearch.noData')}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-xs">
                        {competitor.current_bsr != null
                          ? formatNumber(competitor.current_bsr)
                          : t('marketResearch.noData')}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-xs">
                        {competitor.review_count != null
                          ? formatNumber(competitor.review_count)
                          : t('marketResearch.noData')}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-xs">
                        {competitor.rating != null
                          ? competitor.rating.toLocaleString(it ? 'it-IT' : 'en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })
                          : t('marketResearch.noData')}
                      </td>
                      <td className="px-3 py-2 text-right text-xs text-muted-foreground">
                        {competitor.last_snapshot_date
                          ? formatDate(competitor.last_snapshot_date)
                          : t('marketResearch.noData')}
                      </td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <Button
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8"
                          title={t('competitorTracking.showHistory')}
                          aria-label={t('competitorTracking.showHistory') + ' ' + competitor.asin}
                          aria-expanded={historyCompetitorId === competitor.id}
                          onClick={() =>
                            setHistoryCompetitorId(
                              historyCompetitorId === competitor.id ? null : competitor.id,
                            )
                          }
                        >
                          <LineChartIcon className="h-4 w-4" />
                        </Button>
                        {!demo && <Button
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8 text-destructive"
                          aria-label={(it ? 'Rimuovi ' : 'Remove ') + competitor.asin}
                          onClick={() => {
                            if (confirm(t('competitorTracking.removeConfirm'))) {
                              removeMutation.mutate(competitor.id)
                            }
                          }}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* History for the selected competitor */}
          {historyCompetitorId && (
            <div className="rounded-lg border px-4 py-2">
              <p className="text-sm font-medium pt-2">
                {t('competitorTracking.historyTitle', {
                  asin:
                    competitors?.find((c) => c.id === historyCompetitorId)?.asin || '',
                })}
              </p>
              {historyQuery.isLoading ? (
                <div className="flex justify-center py-6">
                  <Loader2 className="h-5 w-5 animate-spin text-primary" />
                </div>
              ) : history ? (
                <ResearchMarketplace.Provider value={competitors?.find(item => item.id === historyCompetitorId)?.marketplace ?? null}>
                  <HistoryCharts history={history} />
                </ResearchMarketplace.Provider>
              ) : null}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Client vs competitor comparison */}
      <Card>
        <CardHeader>
          <CardTitle>{t('competitorTracking.comparisonTitle')}</CardTitle>
          <CardDescription>{t('competitorTracking.comparisonDesc')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {demo ? (
            <CompetitorTable product={demoBottles[0]} competitors={demoBottles.slice(1)} />
          ) : <>
            <div className="space-y-2">
              <label className="text-sm font-medium">
                {t('competitorTracking.selectYourProduct')}
              </label>
              <Select
                value={comparisonAsin}
                onValueChange={asin => {
                  setComparisonAsin(asin)
                  setBrandFilter('')
                  setCategoryFilter('')
                  setPeerIds(null)
                }}
                disabled={!selectedAccount || !products?.length}
              >
                <SelectTrigger aria-label={t('competitorTracking.selectYourProduct')} className="w-full max-w-[400px]">
                  <SelectValue placeholder={t('competitorTracking.selectYourProduct')} />
                </SelectTrigger>
                <SelectContent className="max-w-[calc(100vw-2rem)]">
                  {products?.map((product) => (
                    <SelectItem key={product.asin} value={product.asin}>
                      <span className="font-mono text-xs mr-2">{product.asin}</span>
                      {product.is_active === false && <span>({t('catalog.products.inactive')}) </span>}
                      <span className="truncate">
                        {product.title
                          ? product.title.length > 50
                            ? product.title.slice(0, 50) + '…'
                            : product.title
                          : product.asin}
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {comparisonProduct && available.length > 0 && (
              <fieldset className="min-w-0 max-w-full space-y-2 rounded-lg border p-3">
                <legend className="px-1 text-sm font-medium">{it ? 'Prodotti da confrontare' : 'Products to compare'}</legend>
                <p className="text-xs text-muted-foreground">{it
                  ? 'Controlla i suggerimenti basati sul titolo e sulla categoria. Le modifiche valgono solo per questo confronto.'
                  : 'Check suggestions based on title and category. Changes apply only to this comparison.'}</p>
                <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                  <label className="min-w-0 text-sm">{it ? 'Marca' : 'Brand'}
                    <Input type="search" value={brandFilter} onChange={e => setBrandFilter(e.target.value)} />
                  </label>
                  <label className="min-w-0 text-sm">{it ? 'Categoria o parola nel titolo' : 'Category or word in title'}
                    <Input type="search" value={categoryFilter} onChange={e => setCategoryFilter(e.target.value)} />
                  </label>
                </div>
                <p className="text-xs text-muted-foreground" role="status">
                  {it ? 'Visibili' : 'Visible'} {visiblePeers.length} / {available.length} · {it ? 'Selezionati' : 'Selected'} {peers.length}
                  {(categoryFilter || brandFilter) && <button type="button" className="ml-2 underline"
                    onClick={() => { setBrandFilter(''); setCategoryFilter('') }}>{t('common.clear')}</button>}
                </p>
                {visiblePeers.map(row => (
                  <label key={row.id} className="flex min-w-0 items-start gap-2 text-sm">
                    <input type="checkbox" className="accent-primary" checked={selectedIds.includes(row.id)}
                      onChange={event => setPeerIds(event.target.checked
                        ? [...selectedIds, row.id] : selectedIds.filter(id => id !== row.id))} />
                    <span className="font-mono text-xs">{row.asin}</span>
                    <span className="min-w-0 [overflow-wrap:anywhere]">
                      {row.title || row.brand}
                      {suggested.includes(row.id) && <span className="ml-2 text-xs text-muted-foreground">{it ? 'Suggerito' : 'Suggested'}</span>}
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
            {comparisonProduct && peers.length ? (
              <CompetitorTable
                product={productToSnapshot(comparisonProduct)}
                competitors={peers.map(toSnapshot)}
              />
            ) : (
              <p className="text-sm text-muted-foreground py-4">
                {comparisonProduct
                  ? (it ? 'Seleziona i competitor pertinenti per questo prodotto.' : 'Select relevant competitors for this product.')
                  : t('competitorTracking.comparisonEmpty')}
              </p>
            )}
          </>}
        </CardContent>
      </Card>
    </div>
  )
}
