import { DEMO_ID, DEMO_BRAND, DEMO_ASIN } from '@/lib/demoAccount'
import { demoMarketSearch } from '@/lib/demoMarket'
import { comparableRanks } from '@/lib/market-research'
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Search, Loader2, Globe, Info } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { asinFromAmazonUrl } from '@/lib/amazonStores'
import { marketResearchApi } from '@/services/api'
import { useTranslation } from '@/i18n'
import { usablePrices } from '@/lib/market-research'
import MarketSearchEmptyState from './MarketSearchEmptyState'
import MarketOverviewStats from './MarketOverviewStats'
import MarketSearchResultsTable from './MarketSearchResultsTable'
import PriceDistributionChart from './PriceDistributionChart'
import BsrPositionChart from './BsrPositionChart'
import ProductDetailDialog from './ProductDetailDialog'
import ProductMetrics from './ProductMetrics'
import type { MarketSearchResult } from '@/types'

export interface MarketTrackerState {
  searchType: 'keyword' | 'brand' | 'asin'
  searchQuery: string
  enrichAsin: boolean
  searchResults: MarketSearchResult[] | null
  referenceAsin: string | null
}

interface MarketTrackerProps {
  selectedAccount: string
  analysisLanguage: 'en' | 'it'
  state: MarketTrackerState
  onStateChange: (state: MarketTrackerState) => void
  onGenerateReport: (params: {
    search_query: string
    search_type: string
    source_asin?: string
    market_competitor_asins?: string[]
    market_search_results?: MarketSearchResult[]
  }) => void
  isGenerating: boolean
}

export default function MarketTracker({
  selectedAccount,
  analysisLanguage,
  state,
  onStateChange,
  onGenerateReport,
  isGenerating,
}: MarketTrackerProps) {
  const { t, language } = useTranslation()
  const demo = selectedAccount === DEMO_ID
  const { toast } = useToast()

  const [detailProduct, setDetailProduct] = useState<MarketSearchResult | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const { searchType, searchQuery, searchResults, referenceAsin, enrichAsin } = state
  const input = searchQuery.trim()
  const asin = searchType === 'brand' ? undefined : asinFromAmazonUrl(input) ?? (
    (searchType === 'asin' && /^[A-Z0-9]{10}$/i.test(input)) ||
    (searchType === 'keyword' && /^B0[A-Z0-9]{8}$/i.test(input))
      ? input.toUpperCase() : undefined
  )
  const query = asin || input
  const type = asin ? 'asin' : searchType
  const reference = searchResults?.find(result => result.asin === referenceAsin)

  const patchState = (patch: Partial<MarketTrackerState>) => {
    onStateChange({
      ...state,
      ...patch,
    })
  }

  const searchMutation = useMutation({
    mutationFn: marketResearchApi.marketSearch,
    onError: (error: unknown) => {
      console.error('Market search error:', error)
      // Extract detail from various possible error shapes
      const err = error as { response?: { data?: { detail?: string } | string; status?: number }; message?: string }
      let detail: string | undefined
      if (err?.response?.data) {
        if (typeof err.response.data === 'string') {
          detail = err.response.data
        } else {
          detail = err.response.data.detail
        }
      }
      if (!detail && err?.message) {
        detail = err.message
      }
      toast({
        variant: 'destructive',
        title: t('marketTracker.searchFailed'),
        description: detail || t('marketTracker.searchFailedDesc'),
      })
    },
  })

  // Only the chosen row can spend a Helium 10 lookup. Never fan out to
  // the full results table, and retain the source of any earlier observation.
  const complete = useMutation({ mutationFn: marketResearchApi.marketSearch, retry: false })
  const completeReference = () => {
    if (demo || !reference || !searchResults || complete.isPending) return
    complete.mutate({
      account_id: selectedAccount, query: reference.asin, search_type: 'asin',
      language: analysisLanguage, reference_only: true, enrich_asin: true,
    }, {
      onSuccess: ({ results }) => {
        const result = results.find(row => row.asin === reference.asin)
        if (!result) {
          toast({ variant: 'destructive', title: t('marketResearch.completeAsinFailed') })
          return
        }
        const updated = { ...reference, enrichment_status: result.enrichment_status }
        for (const field of ['price', 'rating', 'review_count', 'estimated_monthly_sales', 'estimated_revenue'] as const) {
          if (updated[field] != null || result[field] == null) continue
          if (field === 'price') {
            if (result.price_unreliable) continue
            updated.price_unavailable_reason = null
          }
          updated[field] = result[field]
          const source = result.metric_sources?.[field]
          const date = result.metric_dates?.[field]
          if (source) updated.metric_sources = { ...updated.metric_sources, [field]: source }
          if (date) updated.metric_dates = { ...updated.metric_dates, [field]: date }
          if (result.helium10_fields?.includes(field)) {
            updated.helium10_fields = [...(updated.helium10_fields || []), field]
          }
        }
        updated.missing_data = ['price', 'rating', 'review_count', 'bsr'].filter(
          key => updated[key as keyof MarketSearchResult] == null,
        )
        patchState({ searchResults: searchResults.map(row => row.asin === reference.asin ? updated : row) })
      },
      onError: () => toast({ variant: 'destructive', title: t('marketResearch.completeAsinFailed') }),
    })
  }

  const handleSearch = () => {
    if (!selectedAccount) {
      toast({ variant: 'destructive', title: t('marketResearch.selectAccountError') })
      return
    }
    if (!query || searchMutation.isPending || complete.isPending) return
    if (type === 'asin' && !asin) {
      toast({ variant: 'destructive', title: t('marketTracker.asinInvalid') })
      return
    }

    if (demo) {
      const results = demoMarketSearch(query, type)
      patchState({ searchResults: results, referenceAsin: results[0]?.asin ?? null })
      return
    }
    patchState({
      searchResults: null,
      referenceAsin: null,
    })

    searchMutation.mutate({
      account_id: selectedAccount,
      search_type: type,
      query,
      language: analysisLanguage,
      ...(asin ? { enrich_asin: enrichAsin } : {}),
    }, {
      // The per-search callback is discarded when this account's panel unmounts.
      onSuccess: ({ results }) => {
        const match = asin ? results.find(row => row.asin.toUpperCase() === asin) : results[0]
        patchState({ searchResults: results, referenceAsin: match?.asin ?? null })
      },
    })
  }

  const handleGenerateFromSearch = () => {
    if (!query || !reference) return
    const category = reference.category?.trim().toLowerCase()
    const competitorAsins = (searchResults || [])
      .filter((product) => product.asin !== referenceAsin &&
        (!category || !product.category || product.category.trim().toLowerCase() === category))
      .map((product) => product.asin)
      .slice(0, 10)
    const selectedSnapshots = (searchResults || [])
      .filter(
        (product) =>
          product.asin === referenceAsin || competitorAsins.includes(product.asin),
      )
      .slice(0, 11)

    onGenerateReport({
      search_query: query,
      search_type: type,
      source_asin: reference.asin,
      ...(competitorAsins.length > 0 ? { market_competitor_asins: competitorAsins } : {}),
      ...(selectedSnapshots.length > 0 ? { market_search_results: selectedSnapshots } : {}),
    })
  }

  const handleProductClick = (product: MarketSearchResult) => {
    setDetailProduct(product)
    setDetailOpen(true)
  }

  const handleSelectReference = (product: MarketSearchResult) => {
    patchState({ referenceAsin: product.asin })
  }

  // Compute averages for the detail dialog
  const prices = searchResults ? usablePrices(searchResults) : []
  const bsrs = comparableRanks(searchResults ?? []).map((r) => r.bsr!)
  const avgPrice = prices.length > 0 ? prices.reduce((a, b) => a + b, 0) / prices.length : null
  const avgBsr = bsrs.length > 0 ? bsrs.reduce((a, b) => a + b, 0) / bsrs.length : null

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Globe className="h-5 w-5" />
            {t('marketTracker.title')}
          </CardTitle>
          <CardDescription>
            {demo ? (language === 'it'
              ? 'Cerca “biberon”, il brand Nuvella o un ASIN della tabella. Il report confronta il riferimento con gli altri cinque prodotti simulati.'
              : 'Search for “biberon”, the Nuvella brand or an ASIN from the table. The report compares your selection with the five other simulated products.')
              : t('marketTracker.emptyDesc')}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          {/* Search Bar */}
          <div className="flex flex-wrap items-end gap-3">
            <div className="space-y-1.5">
              <label className="text-sm font-medium">{t('marketTracker.searchType')}</label>
              <Select
                value={searchType}
                disabled={searchMutation.isPending || complete.isPending}
                onValueChange={(v) => patchState({ searchType: v as MarketTrackerState['searchType'], searchResults: null, referenceAsin: null })}
              >
                <SelectTrigger className="w-[150px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="keyword">{t('marketTracker.keyword')}</SelectItem>
                  <SelectItem value="brand">{t('marketTracker.brand')}</SelectItem>
                  <SelectItem value="asin">ASIN</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1.5 flex-1 min-w-[min(250px,100%)]">
              <label htmlFor="market-query" className="text-sm font-medium">
                {searchType === 'keyword'
                  ? t('marketTracker.enterKeyword')
                  : searchType === 'brand'
                    ? t('marketTracker.enterBrand')
                    : t('marketTracker.enterAsin')}
              </label>
              <Input
                id="market-query"
                value={searchQuery}
                disabled={searchMutation.isPending || complete.isPending}
                onChange={(e) => patchState({ searchQuery: e.target.value, searchResults: null, referenceAsin: null })}
                placeholder={
                  demo ? ({ keyword: 'biberon', brand: DEMO_BRAND, asin: DEMO_ASIN })[searchType]
                  : searchType === 'keyword'
                    ? 'e.g. wireless earbuds'
                    : searchType === 'brand'
                      ? 'e.g. Sony'
                      : 'e.g. B0GPDSF6CN'
                }
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleSearch()
                }}
              />
            </div>

            <Button
              onClick={handleSearch}
              disabled={searchMutation.isPending || complete.isPending || !selectedAccount || !searchQuery.trim()}
              className="shrink-0"
            >
              {searchMutation.isPending ? (
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              ) : (
                <Search className="mr-2 h-4 w-4" />
              )}
              {searchMutation.isPending ? t('marketTracker.searching') : t('marketTracker.searchMarket')}
            </Button>
          </div>

          {asin && !demo && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1 accent-primary"
                checked={enrichAsin}
                onChange={event => patchState({ enrichAsin: event.target.checked })}
                disabled={searchMutation.isPending || complete.isPending}
              />
              <span>
                {t('marketTracker.fillAsin', { asin })}
                <span className="block text-xs text-muted-foreground">{t('marketTracker.fillAsinHint')}</span>
              </span>
            </label>
          )}

          {/* Loading skeleton */}
          {searchMutation.isPending && (
            <div className="space-y-4 animate-pulse">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                {Array.from({ length: 4 }).map((_, i) => (
                  <div key={i} className="h-24 rounded-lg bg-muted" />
                ))}
              </div>
              <div className="grid md:grid-cols-2 gap-3">
                <div className="h-56 rounded-lg bg-muted" />
                <div className="h-56 rounded-lg bg-muted" />
              </div>
              <div className="h-40 rounded-lg bg-muted" />
            </div>
          )}

          {/* Empty state */}
          {!searchMutation.isPending && searchResults === null && (
            <MarketSearchEmptyState />
          )}

          {/* No results */}
          {!searchMutation.isPending && searchResults !== null && searchResults.length === 0 && (
            <div className="flex flex-col items-center py-12">
              <Search className="h-10 w-10 text-muted-foreground/40 mb-3" />
              <p className="text-sm font-medium mb-1">{t('marketTracker.noResults')}</p>
              <p className="text-xs text-muted-foreground text-center max-w-sm">
                {t('marketTracker.noResultsDesc')}
              </p>
            </div>
          )}

          {/* Results */}
          {!searchMutation.isPending && searchResults && searchResults.length > 0 && (
            <div className="space-y-4">
              {/* Header + Generate button */}
              <div className="flex items-center justify-between flex-wrap gap-2">
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-semibold">
                    {searchResults.length} {t('marketTracker.totalProducts').toLowerCase()}
                  </h3>
                  <Badge variant="outline" className="text-xs">
                    {type}: {query}
                  </Badge>
                </div>
                <Button
                  onClick={handleGenerateFromSearch}
                  disabled={isGenerating || complete.isPending || !reference}
                  size="sm"
                >
                  {isGenerating ? (
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  ) : (
                    <Globe className="mr-2 h-4 w-4" />
                  )}
                  {isGenerating ? t('marketTracker.generating') : t('marketTracker.generateFromReference')}
                </Button>
              </div>

              {reference ? (
                <section aria-label={t('marketTracker.referenceTitle')} className="space-y-3 rounded-lg border bg-primary/5 p-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1">
                      <p className="text-sm font-semibold">{t('marketTracker.referenceTitle')}</p>
                      <p className="text-sm text-muted-foreground">
                        {reference.title || t('marketTracker.referenceDesc')}
                      </p>
                    </div>
                    <Badge variant="default">{referenceAsin}</Badge>
                  </div>
                  <ProductMetrics product={reference} rows={searchResults} />
                  {!demo && <p className="text-xs text-muted-foreground">
                    {reference.category
                      ? (language === 'it'
                        ? 'Il report esclude gli ASIN che Amazon classifica in una categoria diversa dal riferimento.'
                        : 'The report excludes ASINs Amazon classifies in a different category from the reference.')
                      : t('marketTracker.referenceHelp')}
                  </p>}
                </section>
              ) : asin && (
                <Alert>
                  <Info className="h-4 w-4" />
                  <AlertDescription>{t('marketTracker.asinMissing', { asin })}</AlertDescription>
                </Alert>
              )}

              {reference && !demo && (!asin || reference.asin !== asin || !enrichAsin) &&
                (reference.price == null || reference.rating == null || reference.review_count == null) && (
                  <div className="flex flex-wrap items-center gap-2">
                    <Button size="sm" variant="outline" disabled={complete.isPending || isGenerating} onClick={completeReference}>
                      {complete.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                      {t('marketResearch.completeAsin')}
                    </Button>
                    <p className="max-w-lg text-xs text-muted-foreground">{t('marketResearch.completeAsinHelp')}</p>
                  </div>
                )}

              <MarketOverviewStats results={searchResults} />
              {prices.length > 0 && !searchResults.some(
                (r) => r.bsr != null || r.review_count != null || r.rating != null
              ) && (
                <Alert>
                  <Info className="h-4 w-4" />
                  <AlertDescription>{t('marketTracker.priceOnlyNote')}</AlertDescription>
                </Alert>
              )}

              {/* Charts */}
              <div className="grid md:grid-cols-2 gap-3">
                <PriceDistributionChart results={searchResults} />
                <BsrPositionChart results={searchResults} referenceAsin={referenceAsin} />
              </div>

              {/* Results table */}
              <MarketSearchResultsTable
                results={searchResults}
                referenceAsin={referenceAsin}
                onSelectReference={complete.isPending ? undefined : handleSelectReference}
                onProductClick={handleProductClick}
              />
            </div>
          )}
        </CardContent>
      </Card>

      {/* Product detail dialog */}
      <ProductDetailDialog
        demo={demo}
        product={detailProduct}
        rows={searchResults ?? []}
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        onSelectAsReference={complete.isPending ? undefined : handleSelectReference}
        averagePrice={avgPrice}
        averageBsr={avgBsr}
      />
    </>
  )
}
