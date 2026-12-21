import { useNavigate, useSearchParams } from 'react-router-dom'
import { DEMO_ACCOUNT, DEMO_ID } from '@/lib/demoAccount'
import MarketDemo from '@/components/market-research/MarketDemo'
import { comparableRanks } from '@/lib/market-research'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Search,
  Loader2,
  Trash2,
  Eye,
  AlertCircle,
  ChevronDown,
  ChevronUp,
  Crosshair,
  Globe,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Progress } from '@/components/ui/progress'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { marketResearchApi, accountsApi, catalogApi } from '@/services/api'
import { cn, formatNumber, formatPercent } from '@/lib/utils'
import { ResearchMarketplace, formatMarketPrice, hasCompetitiveMetrics, productToSnapshot, usablePrices } from '@/lib/market-research'
import { useTranslation } from '@/i18n'
import { translateProgressStep } from '@/lib/progressSteps'
import { useLanguageStore } from '@/store/languageStore'
import AsinInput from '@/components/market-research/AsinInput'
import CompetitorTable from '@/components/market-research/CompetitorTable'
import { RecentComparison } from '@/components/market-research/MetricCompletion'
import AIInsights from '@/components/market-research/AIInsights'
import MarketTracker, { type MarketTrackerState } from '@/components/market-research/MarketTracker'
import CompetitorTracking from '@/components/market-research/CompetitorTracking'
import MarketPositionSummary from '@/components/market-research/MarketPositionSummary'
import MarketOverviewStats from '@/components/market-research/MarketOverviewStats'
import PriceDistributionChart from '@/components/market-research/PriceDistributionChart'
import BsrPositionChart from '@/components/market-research/BsrPositionChart'
import MarketSearchResultsTable from '@/components/market-research/MarketSearchResultsTable'
import ProductDetailDialog from '@/components/market-research/ProductDetailDialog'
import ProductMetrics from '@/components/market-research/ProductMetrics'
import PdfExportButton from '@/components/market-research/PdfExportButton'
import type {
  AmazonAccount,
  MarketSearchResult,
  Product,
  MarketResearchReport,
  MarketResearchListItem,
  ComparisonMatrixResponse,
  ComparisonDimension,
} from '@/types'

const statusVariant: Record<string, 'default' | 'secondary' | 'destructive' | 'outline'> = {
  pending: 'outline',
  processing: 'secondary',
  completed: 'default',
  failed: 'destructive',
}

function isMarketSearchReport(report: Pick<MarketResearchReport, 'title'> | null | undefined): boolean {
  return report?.title?.startsWith('Market Search:') ?? false
}

// Titles are stored with English prefixes that both pdf_service and the
// search-vs-research check above branch on, so localize on render only.
function localizeReportTitle(
  title: string | null | undefined,
  t: (key: string, vars?: Record<string, string | number>) => string,
): string {
  if (!title) return ''
  const search = title.match(/^Market Search:\s*(.*)$/)
  if (search) {
    const body = search[1].replace(/\((\d+) products\)/, (_, n) =>
      t('marketResearch.productsCount', { n }),
    )
    return `${t('marketResearch.titlePrefix.search')}: ${body}`
  }
  const research = title.match(/^Market Research:\s*(.*)$/)
  if (research) return `${t('marketResearch.titlePrefix.research')}: ${research[1]}`
  return title
}

// A job stuck in pending/processing for days will never finish; showing it as
// "in queue" forever misleads. One day is far past any real run time.
const STALE_JOB_HOURS = 24

function isStaleJob(report: { status: string; created_at: string }): boolean {
  if (report.status !== 'pending' && report.status !== 'processing') return false
  return Date.now() - new Date(report.created_at).getTime() > STALE_JOB_HOURS * 3_600_000
}

function reportTypeLabelKey(report: { title?: string | null } | null | undefined): string {
  return isMarketSearchReport(report as Pick<MarketResearchReport, 'title'> | null | undefined)
    ? 'marketResearch.marketTrackerTab'
    : 'marketResearch.productAnalysisTab'
}

type ComparisonResult = 'better' | 'worse' | 'neutral'

function isLowerBetterDimension(name: ComparisonDimension['name']): boolean {
  return name === 'price' || name === 'bsr'
}

function dimensionLabel(name: ComparisonDimension['name'], t: (key: string) => string): string {
  switch (name) {
    case 'price':
      return t('marketResearch.price')
    case 'bsr':
      return t('marketResearch.bsr')
    case 'reviews':
      return t('marketResearch.reviews')
    case 'rating':
      return t('marketResearch.rating')
  }
}

function formatDimensionValue(
  name: ComparisonDimension['name'],
  value: number | null,
  market: string | null | undefined,
  t: (key: string) => string,
): string {
  if (value == null) return t('marketResearch.noData')

  switch (name) {
    case 'price':
      return formatMarketPrice(value, market)
    case 'rating':
      return value.toFixed(1)
    case 'bsr':
    case 'reviews':
      return formatNumber(Math.round(value))
  }
}

function getDimensionResult(dimension: ComparisonDimension): ComparisonResult {
  if (dimension.client_value == null || dimension.competitor_avg == null) return 'neutral'
  if (dimension.client_value === dimension.competitor_avg) return 'neutral'

  const clientIsBetter = isLowerBetterDimension(dimension.name)
    ? dimension.client_value < dimension.competitor_avg
    : dimension.client_value > dimension.competitor_avg

  return clientIsBetter ? 'better' : 'worse'
}

function formatDimensionRank(
  dimension: ComparisonDimension,
  t: (key: string) => string,
): string {
  if (dimension.client_rank == null || dimension.total_competitors === 0) {
    return t('marketResearch.noData')
  }
  return `${dimension.client_rank}/${dimension.total_competitors}`
}

function opportunityMessage(
  dimension: ComparisonDimension,
  t: (key: string, vars?: Record<string, string | number>) => string,
): string {
  const gap = Math.abs(dimension.gap_percent ?? 0).toFixed(1)
  const key = isLowerBetterDimension(dimension.name)
    ? 'marketResearch.opportunityAboveAvg'
    : 'marketResearch.opportunityBelowAvg'

  return t(key, {
    dimension: dimensionLabel(dimension.name, t),
    gap,
  })
}

export default function MarketResearch() {
  const [params] = useSearchParams()
  return params.get('demo') === '1' ? <MarketDemo /> : <LiveMarketResearch />
}

function LiveMarketResearch() {
  const navigate = useNavigate()
  // ── Shared state ──
  const { language } = useLanguageStore()
  const [selectedAccount, setSelectedAccount] = useState('')
  const it = language === 'it'
  const [includeInactive, setIncludeInactive] = useState(false)
  const [analysisLanguage, setAnalysisLanguage] = useState<'en' | 'it'>(language)
  const [activeTab, setActiveTab] = useState<'product-analysis' | 'market-search' | 'competitor-tracking'>('product-analysis')
  const [selectedReportId, setSelectedReportId] = useState<string | null>(null)
  const [marketTrackerState, setMarketTrackerState] = useState<MarketTrackerState>({
    enrichAsin: true,
    searchType: 'keyword',
    searchQuery: '',
    searchResults: null,
    referenceAsin: null,
  })

  // ── Product Analysis state ──
  const [selectedProductAsin, setSelectedProductAsin] = useState('')
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [extraAsins, setExtraAsins] = useState<string[]>([])
  const [historicalMarketProduct, setHistoricalMarketProduct] = useState<MarketSearchResult | null>(null)
  const [historicalMarketDialogOpen, setHistoricalMarketDialogOpen] = useState(false)
  const [pollTimedOut, setPollTimedOut] = useState(false)

  const queryClient = useQueryClient()
  const { toast } = useToast()
  const { t } = useTranslation()
  const reportSectionRef = useRef<HTMLDivElement | null>(null)
  const searchSectionRef = useRef<HTMLDivElement | null>(null)
  const priceDistChartRef = useRef<HTMLDivElement>(null)
  const bsrChartRef = useRef<HTMLDivElement>(null)

  const pdfChartRefs = {
    price_distribution: priceDistChartRef,
    bsr_position: bsrChartRef,
  }

  // ── Data queries ──

  const { data: accounts } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  const { data: products, isLoading: productsLoading, isError: productsError } = useQuery<Product[]>({
    queryKey: ['catalog-products', selectedAccount, includeInactive],
    queryFn: ({ signal }) => catalogApi.getProducts({ active_only: !includeInactive, account_ids: [selectedAccount] }, signal),
    enabled: !!selectedAccount,
  })

  const { data: reports, isLoading: reportsLoading } = useQuery<MarketResearchListItem[]>({
    queryKey: ['market-research', 'list', selectedAccount],
    queryFn: () => marketResearchApi.list({ account_id: selectedAccount || undefined }),
  })

  // ~15 minutes at one poll every 3s. A job that is still "processing" after
  // that is hung; polling forever would just hide it from the user.
  const MAX_REPORT_POLLS = 300

  const selectedReportQuery = useQuery<MarketResearchReport>({
    queryKey: ['market-research', selectedReportId],
    queryFn: () => marketResearchApi.get(selectedReportId!),
    enabled: !!selectedReportId,
    refetchInterval: (query) => {
      const status = query.state.data?.status
      if (status !== 'pending' && status !== 'processing') return false
      if (query.state.dataUpdateCount > MAX_REPORT_POLLS) {
        setPollTimedOut(true)
        return false
      }
      return 3000
    },
  })
  const selectedReport = selectedReportQuery.data

  const comparisonMatrixQuery = useQuery<ComparisonMatrixResponse>({
    queryKey: ['market-research', selectedReportId, 'comparison-matrix'],
    queryFn: () => marketResearchApi.getComparisonMatrix(selectedReportId!),
    enabled:
      !!selectedReportId &&
      selectedReport?.id === selectedReportId &&
      selectedReport?.status === 'completed' &&
      !!selectedReport?.product_snapshot &&
      !!selectedReport?.competitor_data?.length,
  })
  const comparisonMatrix = comparisonMatrixQuery.data

  // ── Mutations ──

  const productLookup = useMutation({ mutationFn: marketResearchApi.marketSearch, retry: false })
  const productSnapshot = productLookup.variables?.account_id === selectedAccount &&
    productLookup.variables.query === selectedProductAsin
    ? productLookup.data?.results.find(row => row.asin.toUpperCase() === selectedProductAsin.toUpperCase())
    : undefined

  const generateMutation = useMutation({
    mutationFn: (params: {
      source_asin?: string
      account_id: string
      language: string
      extra_competitor_asins?: string[]
      market_competitor_asins?: string[]
      market_search_results?: MarketSearchResult[]
      search_query?: string
      search_type?: string
    }) => marketResearchApi.generate(params),
    onSuccess: (data, params) => {
      queryClient.invalidateQueries({ queryKey: ['market-research'] })
      if (params.account_id !== selectedAccount) return
      setPollTimedOut(false)
      setSelectedReportId(data.id)
      toast({ title: t('marketResearch.generateSuccess') })
    },
    onError: () => {
      toast({ variant: 'destructive', title: t('marketResearch.generateFailed') })
    },
  })

  const deleteMutation = useMutation({
    mutationFn: (id: string) => marketResearchApi.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['market-research'] })
      if (selectedReportId) setSelectedReportId(null)
      toast({ title: t('marketResearch.deleted') })
    },
    onError: () => {
      toast({ variant: 'destructive', title: t('marketResearch.deleteFailed') })
    },
  })

  // ── Handlers ──

  const selectProduct = (asin: string) => {
    // Detach any pending lookup so a late response cannot attach to a new selection.
    productLookup.reset()
    setSelectedProductAsin(asin)
    setExtraAsins([])
    setShowAdvanced(false)
  }

  const handleGenerate = () => {
    if (!selectedAccount) {
      toast({ variant: 'destructive', title: t('marketResearch.selectAccountError') })
      return
    }
    if (!selectedProductAsin) return

    generateMutation.mutate({
      source_asin: selectedProductAsin,
      account_id: selectedAccount,
      language: analysisLanguage,
      ...(productSnapshot ? { market_search_results: [productSnapshot] } : {}),
      ...(extraAsins.length > 0 ? { extra_competitor_asins: extraAsins } : {}),
    })
  }

  const handleAccountChange = (accountId: string) => {
    if (accountId === DEMO_ID) {
      navigate('/market-research?demo=1')
      return
    }
    setSelectedReportId(null)
    setHistoricalMarketDialogOpen(false)
    setSelectedAccount(accountId)
    setIncludeInactive(false)
    selectProduct('')
    setMarketTrackerState({
      enrichAsin: marketTrackerState.enrichAsin,
      searchType: 'keyword',
      searchQuery: '',
      searchResults: null,
      referenceAsin: null,
    })
  }

  const scrollToReport = () => {
    window.requestAnimationFrame(() => {
      reportSectionRef.current?.scrollIntoView({
        behavior: 'smooth',
        block: 'start',
      })
    })
  }

  const handleSelectReport = (reportId: string, reportTitle?: string | null) => {
    setPollTimedOut(false)
    setSelectedReportId(reportId)
    if (reportTitle) {
      setActiveTab(isMarketSearchReport({ title: reportTitle }) ? 'market-search' : 'product-analysis')
    }
    scrollToReport()
  }

  const selectedReportListItem = reports?.find((report) => report.id === selectedReportId)
  const selectedReportMatches = selectedReport?.id === selectedReportId
  const selectedReportStatus = selectedReportMatches
    ? selectedReport?.status
    : selectedReportListItem?.status
  const isProcessing =
    selectedReportStatus === 'pending' || selectedReportStatus === 'processing'
  const reportIsMarketSearch = isMarketSearchReport(selectedReport)

  const selectedProduct = products?.find((p) => p.asin === selectedProductAsin)
  const catalogPreview = selectedProduct && (productSnapshot ?? productToSnapshot(selectedProduct))
  const searchAgain = () => {
    if (!selectedReport?.product_snapshot) return
    handleAccountChange(selectedReport.account_id)
    setSelectedReportId(null)
    setMarketTrackerState({
      enrichAsin: marketTrackerState.enrichAsin,
      searchType: 'asin',
      searchQuery: selectedReport.product_snapshot.asin,
      searchResults: null,
      referenceAsin: null,
    })
    setActiveTab('market-search')
    window.requestAnimationFrame(() => searchSectionRef.current?.scrollIntoView({ block: 'start' }))
  }
  const historicalMarketResults: MarketSearchResult[] = reportIsMarketSearch && selectedReport?.product_snapshot
    ? [selectedReport.product_snapshot, ...(selectedReport.competitor_data || [])]
    : []
  const historicalPrices = usablePrices(historicalMarketResults)
  const historicalBsrs = comparableRanks(historicalMarketResults).map((item) => item.bsr!)
  const historicalAvgPrice = historicalPrices.length > 0
    ? historicalPrices.reduce((sum, price) => sum + price, 0) / historicalPrices.length
    : null
  const historicalAvgBsr = historicalBsrs.length > 0
    ? historicalBsrs.reduce((sum, bsr) => sum + bsr, 0) / historicalBsrs.length
    : null
  const opportunityDimensions = comparisonMatrix?.dimensions.filter((dimension) =>
    comparisonMatrix.opportunities.includes(dimension.name)
  ) || []

  // Honest data-quality counters for the completed report: how many
  // competitors had fetch problems, and how many prices were flagged as
  // placeholder values and therefore excluded from averages and charts.
  const reportSnapshots = [
    ...(selectedReport?.product_snapshot ? [selectedReport.product_snapshot] : []),
    ...(selectedReport?.competitor_data || []),
  ]
  const competitorIssueCount = (selectedReport?.competitor_data || []).filter(
    (competitor) => (competitor.fetch_errors?.length ?? 0) > 0,
  ).length
  const unreliablePriceCount = reportSnapshots.filter(
    (snapshot) => snapshot.price_unreliable,
  ).length

  // The AI narrative leans on price/BSR/reviews/rating. Only trust it when at least one
  // competitor actually carries a comparable metric — otherwise the analysis is baseless.
  const hasUsableMarketData = (selectedReport?.competitor_data || []).some(
    (competitor) =>
      competitor.price != null ||
      competitor.bsr != null ||
      competitor.review_count != null ||
      competitor.rating != null,
  )

  // Radar and position benchmarks need a non-price metric (BSR/reviews/rating).
  // With price alone the radar collapses to one axis and looks fabricated, so
  // we hide it and say so instead of charting a meaningless shape.
  const competitiveMetricsAvailable = hasCompetitiveMetrics([
    ...(selectedReport?.product_snapshot ? [selectedReport.product_snapshot] : []),
    ...(selectedReport?.competitor_data || []),
  ])

  // When a report finishes (completed/failed), refresh the list so the badge updates
  useEffect(() => {
    if (selectedReport?.status === 'completed' || selectedReport?.status === 'failed') {
      queryClient.invalidateQueries({ queryKey: ['market-research'] })
    }
  }, [selectedReport?.status, queryClient])

  useEffect(() => {
    if (!selectedReportId) return
    scrollToReport()
  }, [selectedReportId])

  return (
    <ResearchMarketplace.Provider value={selectedReport?.marketplace ?? null}>
    <div className="space-y-6">
      {/* Header */}
      <div>
        <h1 className="text-3xl font-bold tracking-tight">{t('marketResearch.title')}</h1>
        <p className="text-muted-foreground">{t('marketResearch.subtitle')}</p>
      </div>

      {/* Account + Language selectors (shared across tabs) */}
      <Card>
        <CardContent className="pt-6">
          <div className="flex flex-wrap items-end gap-4">
            <div className="space-y-2">
              <label className="text-sm font-medium">{t('forecasts.account')}</label>
              <Select value={selectedAccount} onValueChange={handleAccountChange}>
                <SelectTrigger className="w-[220px]">
                  <SelectValue placeholder={t('marketResearch.selectAccount')} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={DEMO_ID}>{DEMO_ACCOUNT.account_name}</SelectItem>
                  {accounts?.map((account) => (
                    <SelectItem key={account.id} value={account.id}>
                      {account.account_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground mt-1">{t('marketResearch.accountSelectorHint')}</p>
            </div>
            <div className="space-y-2">
              <label className="text-sm font-medium">{t('marketResearch.analysisLanguage')}</label>
              <Select
                value={analysisLanguage}
                onValueChange={(v) => setAnalysisLanguage(v as 'en' | 'it')}
              >
                <SelectTrigger className="w-[130px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="en">English</SelectItem>
                  <SelectItem value="it">Italiano</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          {selectedAccount && activeTab !== 'market-search' && (
            <label className="mt-3 flex items-center gap-2 text-sm">
              <input type="checkbox" checked={includeInactive} onChange={event => {
                if (!event.target.checked && selectedProduct?.is_active === false) selectProduct('')
                setIncludeInactive(event.target.checked)
              }} />
              {it ? 'Includi prodotti inattivi nel catalogo e nei confronti' : 'Include inactive products in product and comparison pickers'}
            </label>
          )}
          {productsError && <p role="alert" className="text-sm text-destructive">{t('analytics.productsError')}</p>}
        </CardContent>
      </Card>

      {/* Tabs: Product Analysis + Market Search */}
      <ResearchMarketplace.Provider value={accounts?.find(account => account.id === selectedAccount)?.marketplace_country ?? null}>
      <Tabs value={activeTab} onValueChange={(value) => setActiveTab(value as 'product-analysis' | 'market-search' | 'competitor-tracking')} className="space-y-4">
        <TabsList className="h-auto max-w-full flex-wrap justify-start">
          <TabsTrigger value="product-analysis" className="gap-2">
            <Search className="h-4 w-4" />
            {t('marketResearch.productAnalysisTab')}
          </TabsTrigger>
          <TabsTrigger value="market-search" className="gap-2">
            <Globe className="h-4 w-4" />
            {t('marketResearch.marketTrackerTab')}
          </TabsTrigger>
          <TabsTrigger value="competitor-tracking" className="gap-2">
            <Crosshair className="h-4 w-4" />
            {t('competitorTracking.tab')}
          </TabsTrigger>
        </TabsList>

        {/* ── Tab 1: Product Analysis (existing) ── */}
        <TabsContent value="product-analysis">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Search className="h-5 w-5" />
                {t('marketResearch.generateTitle')}
              </CardTitle>
              <CardDescription>{t('marketResearch.generateDesc')}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-muted-foreground">
                {t('marketResearch.productAnalysisHelper')}
              </p>

              {/* Product selector */}
              <div className="space-y-2">
                <label className="text-sm font-medium">{t('marketResearch.selectProduct')}</label>
                <Select
                  value={selectedProductAsin}
                  onValueChange={selectProduct}
                  disabled={!selectedAccount || productsLoading}
                >
                  <SelectTrigger aria-label={t('marketResearch.selectProduct')} className="w-full max-w-[400px]">
                    {productsLoading ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-2" />
                    ) : null}
                    <SelectValue placeholder={t('marketResearch.selectProduct')} />
                  </SelectTrigger>
                  <SelectContent className="max-w-[calc(100vw-2rem)]">
                    {products?.map((product) => (
                      <SelectItem key={product.asin} value={product.asin}>
                        <span className="font-mono text-xs mr-2">{product.asin}</span>
                        {product.is_active === false && <span>({t('catalog.products.inactive')}) </span>}
                        <span className="truncate">
                          {product.title
                            ? product.title.length > 50
                              ? product.title.slice(0, 50) + '\u2026'
                              : product.title
                            : product.asin}
                        </span>
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              {/* Selected product preview */}
              {selectedProduct && (
                <div className="flex items-center gap-4 px-3 py-2 bg-muted/50 rounded-lg text-sm">
                  <span className="font-mono">{selectedProduct.asin}</span>
                  {selectedProduct.is_active === false && <Badge variant="secondary">{t('catalog.products.inactive')}</Badge>}
                  {selectedProduct.title && (
                    <span className="text-muted-foreground truncate">{selectedProduct.title}</span>
                  )}
                  {selectedProduct.brand && (
                    <Badge variant="outline" className="shrink-0">{selectedProduct.brand}</Badge>
                  )}
                </div>
              )}

              {catalogPreview && (
                <div className="space-y-3">
                  <ProductMetrics product={catalogPreview} />
                  <div className="flex flex-wrap items-center gap-3">
                    <Button
                      type="button"
                      variant="outline"
                      disabled={productLookup.isPending || generateMutation.isPending}
                      onClick={() => productLookup.mutate({
                        account_id: selectedAccount,
                        search_type: 'asin',
                        query: selectedProductAsin,
                        language: analysisLanguage,
                        enrich_asin: true,
                        reference_only: true,
                      })}
                    >
                      {productLookup.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                      {t('marketResearch.completeAsin')}
                    </Button>
                    <p className="max-w-lg text-xs text-muted-foreground">{t('marketResearch.completeAsinHelp')}</p>
                  </div>
                  {(productLookup.isError || (productLookup.isSuccess && !productSnapshot)) && (
                    <p role="alert" className="text-sm text-destructive">{t('marketResearch.completeAsinFailed')}</p>
                  )}
                </div>
              )}

              {/* Advanced: extra ASINs */}
              <button
                type="button"
                className="flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground transition-colors"
                onClick={() => setShowAdvanced(!showAdvanced)}
              >
                {showAdvanced ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                {t('marketResearch.addExtraCompetitors')}
              </button>

              {showAdvanced && (
                <div className="space-y-2 pl-5 border-l-2 border-muted">
                  <p className="text-xs text-muted-foreground">{t('marketResearch.extraCompetitorsDesc')}</p>
                  <AsinInput asins={extraAsins} onChange={setExtraAsins} max={5} />
                </div>
              )}

              <Button
                onClick={handleGenerate}
                disabled={generateMutation.isPending || productLookup.isPending || !selectedAccount || !selectedProduct}
                className="mt-2"
              >
                {generateMutation.isPending ? (
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                ) : (
                  <Search className="mr-2 h-4 w-4" />
                )}
                {generateMutation.isPending
                  ? t('marketResearch.generating')
                  : t('marketResearch.generate')}
              </Button>
            </CardContent>
          </Card>
        </TabsContent>

        {/* ── Tab 2: Market Tracker 360 ── */}
        <TabsContent value="market-search" ref={searchSectionRef}>
          <MarketTracker
            key={selectedAccount}
            selectedAccount={selectedAccount}
            analysisLanguage={analysisLanguage}
            state={marketTrackerState}
            onStateChange={setMarketTrackerState}
            onGenerateReport={(params) => {
              generateMutation.mutate({
                account_id: selectedAccount,
                language: analysisLanguage,
                search_query: params.search_query,
                search_type: params.search_type,
                ...(params.source_asin ? { source_asin: params.source_asin } : {}),
                ...(params.market_competitor_asins
                  ? { market_competitor_asins: params.market_competitor_asins }
                  : {}),
                ...(params.market_search_results
                  ? { market_search_results: params.market_search_results }
                  : {}),
              })
            }}
            isGenerating={generateMutation.isPending}
          />
        </TabsContent>

        {/* ── Tab 3: Competitor Tracking ── */}
        <TabsContent value="competitor-tracking">
          <CompetitorTracking key={selectedAccount + String(includeInactive)} selectedAccount={selectedAccount} products={products} />
        </TabsContent>
      </Tabs>
      </ResearchMarketplace.Provider>

      {/* Selected Report Display */}
      {selectedReportId && (
        <div ref={reportSectionRef}>
          {!selectedReportMatches && selectedReportQuery.isFetching ? (
            <Card>
              <CardContent className="py-8 flex items-center gap-3">
                <Loader2 className="h-5 w-5 animate-spin text-primary shrink-0" />
                <div>
                  <p className="text-sm font-medium">{t('marketResearch.loadingReport')}</p>
                  <p className="text-xs text-muted-foreground">
                    {localizeReportTitle(selectedReportListItem?.title, t) || selectedReportId}
                  </p>
                </div>
              </CardContent>
            </Card>
          ) : isProcessing ? (
            <Card>
              <CardContent className="py-8 space-y-4">
                {pollTimedOut ? (
                  <div className="flex items-start gap-3">
                    <AlertCircle className="h-5 w-5 text-amber-500 shrink-0 mt-0.5" />
                    <div className="min-w-0 flex-1 space-y-2">
                      <p className="text-sm font-medium">
                        {t('marketResearch.pollTimeoutTitle')}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {t('marketResearch.pollTimeoutBody')}
                      </p>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => selectedReportQuery.refetch()}
                      >
                        {t('marketResearch.pollTimeoutRetry')}
                      </Button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="flex items-center gap-3">
                      <Loader2 className="h-5 w-5 animate-spin text-primary shrink-0" />
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium">
                          {translateProgressStep(
                            selectedReport?.progress_step,
                            t,
                            t(`marketResearch.status.${selectedReportStatus || 'processing'}`),
                          )}
                        </p>
                        <p className="text-xs text-muted-foreground mt-0.5">
                          {t(
                            reportIsMarketSearch
                              ? 'marketResearch.marketSearchProgress'
                              : 'marketResearch.productResearchProgress'
                          )}
                        </p>
                      </div>
                      <span className="text-sm font-mono text-muted-foreground tabular-nums shrink-0">
                        {selectedReport?.progress_pct || 0}%
                      </span>
                    </div>
                    <Progress value={selectedReport?.progress_pct || 0} className="h-2" />
                  </>
                )}
              </CardContent>
            </Card>
          ) : selectedReport?.status === 'failed' ? (
            <Card>
              <CardContent className="py-10 flex flex-col items-center gap-3">
                <AlertCircle className="h-8 w-8 text-destructive" />
                <p className="text-destructive font-medium">
                  {t('marketResearch.status.failed')}
                </p>
                <p className="text-sm text-muted-foreground">
                  {selectedReport.error_message}
                </p>
              </CardContent>
            </Card>
          ) : selectedReport?.status === 'completed' ? (
            <div className="space-y-4">
              {selectedReport.product_snapshot && accounts?.some(account =>
                account.id === selectedReport.account_id && account.is_active &&
                account.marketplace_country.toUpperCase() === selectedReport.marketplace?.toUpperCase(),
              ) && (
                <RecentComparison
                  key={selectedReport.id}
                  accountId={selectedReport.account_id}
                  reportId={selectedReport.id}
                  snapshots={reportSnapshots}
                />
              )}
              {/* PDF Export Button */}
              <div className="flex justify-end">
                <PdfExportButton report={selectedReport} chartRefs={pdfChartRefs} />
              </div>

              {reportIsMarketSearch && historicalMarketResults.length > 0 && (
                <Card>
                  <CardHeader>
                    <CardTitle>{t('marketResearch.marketSnapshotTitle')}</CardTitle>
                    <CardDescription>{t('marketResearch.marketSnapshotDesc')}</CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    <MarketOverviewStats results={historicalMarketResults} />
                    <div className="grid gap-3 md:grid-cols-2">
                      <div ref={priceDistChartRef}>
                        <PriceDistributionChart results={historicalMarketResults} />
                      </div>
                      <div ref={bsrChartRef}>
                        <BsrPositionChart
                          results={historicalMarketResults}
                          referenceAsin={selectedReport.product_snapshot?.asin || null}
                        />
                      </div>
                    </div>
                    <MarketSearchResultsTable
                      results={historicalMarketResults}
                      referenceAsin={selectedReport.product_snapshot?.asin || null}
                      onProductClick={(product) => {
                        setHistoricalMarketProduct(product)
                        setHistoricalMarketDialogOpen(true)
                      }}
                    />
                  </CardContent>
                </Card>
              )}

              {selectedReport.product_snapshot && (
                <Card>
                  <CardHeader>
                    <CardTitle>{t('marketResearch.reportContextTitle')}</CardTitle>
                    <CardDescription>
                      {reportIsMarketSearch
                        ? t('marketResearch.marketTrackerHelper')
                        : t('marketResearch.productAnalysisHelper')}
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="grid gap-3 md:grid-cols-2">
                    <div className="rounded-lg border p-4">
                      <p className="text-xs font-medium text-muted-foreground">
                        {t('marketResearch.referenceProduct')}
                      </p>
                      <p className="mt-1 font-mono text-sm">{selectedReport.product_snapshot.asin}</p>
                      <p className="mt-2 text-sm">
                        {selectedReport.product_snapshot.title || selectedReport.title || '—'}
                      </p>
                      <div className="mt-3">
                        <ProductMetrics product={selectedReport.product_snapshot} rows={reportSnapshots} />
                      </div>
                      {accounts?.some(account => account.id === selectedReport.account_id && account.is_active) && (
                        <Button size="sm" variant="outline" className="mt-3" onClick={searchAgain}>
                          <Search className="mr-2 h-4 w-4" />
                          {t('marketTracker.searchAgain')}
                        </Button>
                      )}
                    </div>
                    <div className="rounded-lg border p-4">
                      <p className="text-xs font-medium text-muted-foreground">
                        {t('marketResearch.marketSample')}
                      </p>
                      <p className="mt-1 text-2xl font-semibold">
                        {selectedReport.competitor_data?.length || 0}
                      </p>
                      <p className="mt-2 text-sm text-muted-foreground">
                        {t(
                          reportIsMarketSearch
                            ? 'marketResearch.marketSampleFound'
                            : 'marketResearch.competitorsFound'
                        )}
                      </p>
                      {(competitorIssueCount > 0 || unreliablePriceCount > 0) && (
                        <div className="mt-2 space-y-1">
                          {competitorIssueCount > 0 && (
                            <p className="flex items-center gap-1.5 text-xs text-amber-600">
                              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                              {t('marketResearch.dataQualityIncomplete', {
                                count: competitorIssueCount,
                                total: selectedReport.competitor_data?.length || 0,
                              })}
                            </p>
                          )}
                          {unreliablePriceCount > 0 && (
                            <p className="flex items-center gap-1.5 text-xs text-amber-600">
                              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                              {t('marketResearch.dataQualityUnreliablePrices', {
                                count: unreliablePriceCount,
                              })}
                            </p>
                          )}
                        </div>
                      )}
                    </div>
                  </CardContent>
                </Card>
              )}

              {/* Empty-state when discovery returned no competitors */}
              {selectedReport.product_snapshot && (!selectedReport.competitor_data || selectedReport.competitor_data.length === 0) && (
                <Card>
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2">
                      <AlertCircle className="h-5 w-5 text-amber-500" />
                      {t('marketResearch.noResults.title')}
                    </CardTitle>
                    <CardDescription>
                      {t('marketResearch.noResults.help')}
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <p className="text-sm text-muted-foreground">
                      {t('marketResearch.noResults.body')}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <Button
                        variant="default"
                        size="sm"
                        onClick={() => {
                          setShowAdvanced(true)
                          window.scrollTo({ top: 0, behavior: 'smooth' })
                        }}
                      >
                        {t('marketResearch.noResults.cta')}
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={generateMutation.isPending || !selectedAccount || !selectedReport.source_asin}
                        onClick={() => {
                          if (!selectedReport.source_asin) return
                          generateMutation.mutate({
                            source_asin: selectedReport.source_asin,
                            account_id: selectedAccount,
                            language: analysisLanguage,
                            ...(extraAsins.length > 0 ? { extra_competitor_asins: extraAsins } : {}),
                          })
                        }}
                      >
                        {t('marketResearch.noResults.retry')}
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              )}

              {/* Comparison Table */}
              {selectedReport.product_snapshot && selectedReport.competitor_data && (
                <Card>
                  <CardHeader>
                    <CardTitle>{t('marketResearch.comparison')}</CardTitle>
                    <CardDescription>
                      {selectedReport.competitor_data.length}{' '}
                      {t(
                        reportIsMarketSearch
                          ? 'marketResearch.marketSampleFound'
                          : 'marketResearch.competitorsFound'
                      )}
                    </CardDescription>
                  </CardHeader>
                  <CardContent>
                    <CompetitorTable
                      product={selectedReport.product_snapshot}
                      competitors={selectedReport.competitor_data}
                    />
                  </CardContent>
                </Card>
              )}

              {selectedReport.product_snapshot && selectedReport.competitor_data && !competitiveMetricsAvailable && (
                <Card>
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2">
                      <AlertCircle className="h-5 w-5 text-amber-500" />
                      {t('marketResearch.competitiveMetricsUnavailable')}
                    </CardTitle>
                    <CardDescription>
                      {t('marketResearch.competitiveMetricsUnavailableDesc')}
                    </CardDescription>
                  </CardHeader>
                </Card>
              )}

              {competitiveMetricsAvailable && selectedReport.product_snapshot && selectedReport.competitor_data && (
                <MarketPositionSummary
                  product={selectedReport.product_snapshot}
                  competitors={selectedReport.competitor_data}
                />
              )}

              {selectedReport.product_snapshot && selectedReport.competitor_data?.length ? (
                comparisonMatrixQuery.isLoading ? (
                  <Card>
                    <CardContent className="py-8 flex items-center gap-3">
                      <Loader2 className="h-5 w-5 animate-spin text-primary shrink-0" />
                      <div>
                        <p className="text-sm font-medium">
                          {t('marketResearch.detailedComparisonTitle')}
                        </p>
                        <p className="text-xs text-muted-foreground">
                          {t('marketResearch.comparisonMatrixLoading')}
                        </p>
                      </div>
                    </CardContent>
                  </Card>
                ) : comparisonMatrix ? (
                  <Card>
                    <CardHeader className="gap-4 md:flex-row md:items-start md:justify-between">
                      <div>
                        <CardTitle>{t('marketResearch.detailedComparisonTitle')}</CardTitle>
                        <CardDescription>{t('marketResearch.detailedComparisonDesc')}</CardDescription>
                      </div>
                      <div className="rounded-lg border px-4 py-3 md:w-[240px]">
                        <div className="flex items-center justify-between gap-3">
                          <p className="text-xs font-medium text-muted-foreground">
                            {competitiveMetricsAvailable
                              ? t('marketResearch.overallScore')
                              : t('marketResearch.pricePositionScore')}
                          </p>
                          <Badge variant="secondary">
                            {comparisonMatrix.overall_score != null
                              ? `${comparisonMatrix.overall_score.toFixed(1)}/100`
                              : t('marketResearch.noData')}
                          </Badge>
                        </div>
                        <Progress value={comparisonMatrix.overall_score ?? 0} className="mt-3 h-2" />
                        <p className="mt-2 text-xs text-muted-foreground">
                          {competitiveMetricsAvailable
                            ? t('marketResearch.overallScoreHelper')
                            : t('marketResearch.pricePositionScoreHelper')}
                        </p>
                      </div>
                    </CardHeader>
                    <CardContent className="space-y-5">
                      <div className="overflow-x-auto rounded-lg border">
                        <table className="w-full text-sm">
                          <thead>
                            <tr className="border-b bg-muted/50">
                              <th className="px-3 py-2 text-left font-medium">
                                {t('marketResearch.dimension')}
                              </th>
                              <th className="px-3 py-2 text-right font-medium">
                                {t('marketResearch.yourProduct')}
                              </th>
                              <th className="px-3 py-2 text-right font-medium">
                                {t('marketResearch.competitorAvg')}
                              </th>
                              <th className="px-3 py-2 text-left font-medium">
                                {t('marketResearch.bestCompetitor')}
                              </th>
                              <th className="px-3 py-2 text-right font-medium">
                                {t('marketResearch.yourRank')}
                              </th>
                              <th className="px-3 py-2 text-right font-medium">
                                {t('marketResearch.gap')}
                              </th>
                            </tr>
                          </thead>
                          <tbody>
                            {comparisonMatrix.dimensions.map((dimension) => {
                              const dimensionResult = getDimensionResult(dimension)

                              return (
                                <tr
                                  key={dimension.name}
                                  className={cn(
                                    'border-b last:border-0',
                                    dimensionResult === 'better' && 'bg-emerald-50/60',
                                    dimensionResult === 'worse' && 'bg-red-50/60',
                                  )}
                                >
                                  <td className="px-3 py-3 font-medium">
                                    {dimensionLabel(dimension.name, t)}
                                  </td>
                                  <td className="px-3 py-3 text-right font-mono text-xs">
                                    {formatDimensionValue(dimension.name, dimension.client_value, selectedReport?.marketplace, t)}
                                  </td>
                                  <td className="px-3 py-3 text-right font-mono text-xs">
                                    {formatDimensionValue(dimension.name, dimension.competitor_avg, selectedReport?.marketplace, t)}
                                  </td>
                                  <td className="px-3 py-3">
                                    {dimension.competitor_best_name ? (
                                      <div>
                                        <p className="text-sm">{dimension.competitor_best_name}</p>
                                        <p className="text-xs text-muted-foreground font-mono">
                                          {formatDimensionValue(dimension.name, dimension.competitor_best, selectedReport?.marketplace, t)}
                                        </p>
                                      </div>
                                    ) : (
                                      <span className="text-muted-foreground">
                                        {t('marketResearch.noData')}
                                      </span>
                                    )}
                                  </td>
                                  <td className="px-3 py-3 text-right font-mono text-xs">
                                    {formatDimensionRank(dimension, t)}
                                  </td>
                                  <td
                                    className={cn(
                                      'px-3 py-3 text-right font-mono text-xs',
                                      dimensionResult === 'better' && 'text-emerald-700',
                                      dimensionResult === 'worse' && 'text-red-700',
                                    )}
                                  >
                                    {dimension.gap_percent == null
                                      ? t('marketResearch.noData')
                                      : formatPercent(dimension.gap_percent)}
                                  </td>
                                </tr>
                              )
                            })}
                          </tbody>
                        </table>
                      </div>

                      <div className="space-y-3">
                        <div>
                          <p className="text-sm font-medium">
                            {t('marketResearch.opportunitiesTitle')}
                          </p>
                          <p className="text-sm text-muted-foreground">
                            {t('marketResearch.opportunitiesDesc')}
                          </p>
                        </div>

                        {opportunityDimensions.length > 0 ? (
                          <div className="grid gap-3 md:grid-cols-2">
                            {opportunityDimensions.map((dimension) => (
                              <div
                                key={dimension.name}
                                className="rounded-lg border border-red-200 bg-red-50/60 p-4"
                              >
                                <div className="flex items-start gap-3">
                                  <AlertCircle className="h-4 w-4 text-red-600 shrink-0 mt-0.5" />
                                  <div className="space-y-1">
                                    <p className="text-sm font-medium text-red-900">
                                      {dimensionLabel(dimension.name, t)}
                                    </p>
                                    <p className="text-sm text-red-800">
                                      {opportunityMessage(dimension, t)}
                                    </p>
                                    {dimension.competitor_best_name ? (
                                      <p className="text-xs text-red-700">
                                        {t('marketResearch.bestCompetitorLabel', {
                                          competitor: dimension.competitor_best_name,
                                        })}
                                      </p>
                                    ) : null}
                                  </div>
                                </div>
                              </div>
                            ))}
                          </div>
                        ) : (
                          <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 px-4 py-3 text-sm text-emerald-800">
                            {t('marketResearch.noOpportunities')}
                          </div>
                        )}
                      </div>
                    </CardContent>
                  </Card>
                ) : comparisonMatrixQuery.isError ? (
                  <Card>
                    <CardContent className="py-6">
                      <p className="text-sm text-muted-foreground">
                        {t('marketResearch.comparisonMatrixFailed')}
                      </p>
                    </CardContent>
                  </Card>
                ) : null
              ) : null}

              {selectedReport.ai_analysis && !hasUsableMarketData ? (
                <Card>
                  <CardContent className="py-6 text-center">
                    <p className="text-sm text-muted-foreground">
                      {t('marketResearch.insufficientData')}
                    </p>
                  </CardContent>
                </Card>
              ) : (
                <>
                  <div className="grid gap-4 md:grid-cols-2">
                    {/* Summary card */}
                    {selectedReport.ai_analysis && (
                      <Card>
                        <CardHeader>
                          <CardTitle>{t('marketResearch.summary')}</CardTitle>
                        </CardHeader>
                        <CardContent>
                          <p className="text-sm text-muted-foreground">
                            {selectedReport.ai_analysis.summary}
                          </p>
                        </CardContent>
                      </Card>
                    )}
                  </div>

                  {/* AI Insights */}
                  {selectedReport.ai_analysis ? (
                    <Card>
                      <CardHeader>
                        <CardTitle>{t('marketResearch.aiInsights')}</CardTitle>
                      </CardHeader>
                      <CardContent>
                        <AIInsights analysis={selectedReport.ai_analysis} />
                      </CardContent>
                    </Card>
                  ) : (
                    <Card>
                      <CardContent className="py-6">
                        <div className="flex items-start justify-center gap-2 text-center">
                          <AlertCircle className="h-4 w-4 text-amber-500 shrink-0 mt-0.5" />
                          <p className="text-sm text-muted-foreground">
                            {selectedReport.ai_status === 'unavailable'
                              ? t('marketResearch.aiUnavailable')
                              : t('marketResearch.noAiAnalysis')}
                          </p>
                        </div>
                      </CardContent>
                    </Card>
                  )}
                </>
              )}
            </div>
          ) : null}
        </div>
      )}

      {/* Previous Reports */}
      <Card>
        <CardHeader>
          <CardTitle>{t('marketResearch.previousReports')}</CardTitle>
        </CardHeader>
        <CardContent>
          {reportsLoading ? (
            <div className="flex justify-center py-6">
              <Loader2 className="h-6 w-6 animate-spin text-primary" />
            </div>
          ) : !reports || reports.length === 0 ? (
            <p className="text-sm text-muted-foreground text-center py-6">
              {t('marketResearch.noReports')}
            </p>
          ) : (
            <div className="space-y-2">
              {reports.map((report) => {
                const created = new Date(/^\d{4}-\d{2}-\d{2}T[\d:.]+$/.test(report.created_at)
                  ? report.created_at + 'Z' : report.created_at)
                const timestamp = Number.isNaN(created.getTime()) ? '—' : created.toLocaleString(it ? 'it-IT' : 'en-GB')
                const reference = [report.source_asin, timestamp, '#' + report.id.slice(0, 8)].filter(Boolean).join(' · ')
                const limited = report.status === 'completed' && !report.competitor_count
                return (
                  <div
                    key={report.id}
                    className={`flex flex-wrap items-center justify-between gap-2 py-2 px-3 rounded-lg border cursor-pointer transition-colors ${
                      selectedReportId === report.id
                        ? 'bg-primary/5 border-primary/30'
                        : 'hover:bg-muted'
                    }`}
                    onClick={() => handleSelectReport(report.id, report.title)}
                  >
                    <div className="flex flex-1 basis-64 flex-wrap items-center gap-2 min-w-0">
                      <Badge
                        variant={isStaleJob(report) ? 'destructive' : statusVariant[report.status] || 'outline'}
                      >
                        {isStaleJob(report)
                          ? t('marketResearch.status.stale')
                          : t(`marketResearch.status.${report.status}`)}
                      </Badge>
                      <Badge variant="secondary">
                        {t(reportTypeLabelKey(report))}
                      </Badge>
                      <div className="min-w-0">
                        <p className="text-sm font-medium [overflow-wrap:anywhere]">
                          {localizeReportTitle(report.title, t) || report.source_asin}
                        </p>
                        <p className="text-xs text-muted-foreground">
                          {accounts?.find(account => account.id === report.account_id)?.account_name} {reference}
                        </p>
                        <p className={limited ? 'text-xs text-amber-800 dark:text-amber-300' : 'text-xs text-muted-foreground'}>
                          {report.competitor_count} {t('marketResearch.competitors')}
                          {limited && (it ? ' · Nessun confronto disponibile' : ' · No comparison available')}
                        </p>
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <Button
                        variant="ghost"
                        size="icon"
                        className="h-9 w-9"
                        aria-label={(it ? 'Apri report ' : 'View report ') + reference}
                        onClick={(e) => {
                          e.stopPropagation()
                          handleSelectReport(report.id, report.title)
                        }}
                      >
                        <Eye className="h-4 w-4" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        className="h-9 w-9 text-destructive"
                        aria-label={(it ? 'Elimina report ' : 'Delete report ') + reference}
                        onClick={(e) => {
                          e.stopPropagation()
                          if (confirm(t('marketResearch.deleteConfirm') + ' ' + reference)) {
                            deleteMutation.mutate(report.id)
                          }
                        }}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>

      <ProductDetailDialog
        product={historicalMarketProduct}
        rows={historicalMarketResults}
        open={historicalMarketDialogOpen}
        onClose={() => setHistoricalMarketDialogOpen(false)}
        averagePrice={historicalAvgPrice}
        averageBsr={historicalAvgBsr}
      />
    </div>
    </ResearchMarketplace.Provider>
  )
}
