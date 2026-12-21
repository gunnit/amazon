import { useEffect, useMemo, useState } from 'react'
import axios from 'axios'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  CloudOff,
  Download,
  Lightbulb,
  Loader2,
  Megaphone,
  Package,
  Pencil,
  ShieldAlert,
  Sparkles,
  Tag,
  Trash2,
  X,
} from 'lucide-react'
import { QueryError } from '@/components/QueryError'
import { EmptyState } from '@/components/EmptyState'
import { downloadBlob, formatDate } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { accountsApi, catalogApi, recommendationsApi, type StrategicRecommendation } from '@/services/api'
import { useTranslation } from '@/i18n'
import { apiErrorDetail } from '@/lib/apiError'
import type { AmazonAccount, Product } from '@/types'

const CATEGORIES: StrategicRecommendation['category'][] = [
  'pricing',
  'advertising',
  'inventory',
  'content',
]
const ALL_GENERATE_ACCOUNTS_VALUE = '__all_generate_accounts__'
const ALL_GENERATE_PRODUCTS_VALUE = '__all_generate_products__'

function ageInDays(timestamp: string) {
  const utc = /^\d{4}-\d{2}-\d{2}T[\d:.]+$/.test(timestamp) ? timestamp + 'Z' : timestamp
  return Math.floor((Date.now() - Date.parse(utc)) / 86_400_000)
}

const LOOKBACK_AUTO = 'auto'
type LookbackOption = typeof LOOKBACK_AUTO | '28' | '90' | '365'

function getContextRecord(
  context: StrategicRecommendation['context']
): Record<string, unknown> | null {
  if (!context || typeof context !== 'object' || Array.isArray(context)) {
    return null
  }
  return context
}

function getGenerationFilters(context: StrategicRecommendation['context']) {
  const contextRecord = getContextRecord(context)
  const rawFilters = contextRecord?.generation_filters
  if (!rawFilters || typeof rawFilters !== 'object' || Array.isArray(rawFilters)) {
    return null
  }
  return rawFilters as Record<string, unknown>
}

function getScopedAsins(context: StrategicRecommendation['context']): string[] {
  const contextRecord = getContextRecord(context)
  const rawAsins = contextRecord?.asins
  if (Array.isArray(rawAsins)) {
    return rawAsins.filter((value): value is string => typeof value === 'string' && value.length > 0)
  }

  const filters = getGenerationFilters(context)
  return typeof filters?.asin === 'string' && filters.asin.length > 0 ? [filters.asin] : []
}

function getScopedAccountId(rec: StrategicRecommendation): string | null {
  if (rec.account_id) return rec.account_id

  const contextRecord = getContextRecord(rec.context)
  if (typeof contextRecord?.account_id === 'string' && contextRecord.account_id.length > 0) {
    return contextRecord.account_id
  }

  const filters = getGenerationFilters(rec.context)
  return typeof filters?.account_id === 'string' && filters.account_id.length > 0
    ? filters.account_id
    : null
}

function categoryIcon(category: StrategicRecommendation['category']) {
  switch (category) {
    case 'pricing':
      return <Tag className="h-4 w-4" />
    case 'advertising':
      return <Megaphone className="h-4 w-4" />
    case 'inventory':
      return <Package className="h-4 w-4" />
    case 'content':
      return <Pencil className="h-4 w-4" />
  }
}

function priorityBadge(priority: StrategicRecommendation['priority'], label: string) {
  if (priority === 'high') return <Badge variant="destructive">{label}</Badge>
  if (priority === 'medium') return <Badge variant="outline">{label}</Badge>
  return <Badge variant="secondary">{label}</Badge>
}

export default function Recommendations() {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const { toast } = useToast()
  const queryClient = useQueryClient()

  const [status, setStatus] = useState<StrategicRecommendation['status']>('pending')
  const [category, setCategory] = useState<string>('')
  const [selectedGenerateAccountId, setSelectedGenerateAccountId] = useState(
    ALL_GENERATE_ACCOUNTS_VALUE
  )
  const [selectedGenerateAsin, setSelectedGenerateAsin] = useState(ALL_GENERATE_PRODUCTS_VALUE)
  const [lookback, setLookback] = useState<LookbackOption>(LOOKBACK_AUTO)
  const [aiUnavailable, setAiUnavailable] = useState(false)

  const accountsQuery = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  const generateProductsQuery = useQuery<Product[]>({
    queryKey: ['recommendation-products', selectedGenerateAccountId],
    queryFn: ({ signal }) =>
      catalogApi.getProducts({
        active_only: true,
        account_ids:
          selectedGenerateAccountId === ALL_GENERATE_ACCOUNTS_VALUE
            ? undefined
            : [selectedGenerateAccountId],
      }, signal),
  })

  const generateProducts = useMemo(() => {
    const deduped = new Map<string, Product>()
    for (const product of generateProductsQuery.data ?? []) {
      if (!deduped.has(product.asin)) {
        deduped.set(product.asin, product)
      }
    }
    return Array.from(deduped.values()).sort((a, b) =>
      (a.title || a.asin).localeCompare(b.title || b.asin)
    )
  }, [generateProductsQuery.data])

  const accountsById = useMemo(
    () => new Map((accountsQuery.data ?? []).map((account) => [account.id, account.account_name])),
    [accountsQuery.data]
  )

  useEffect(() => {
    if (
      selectedGenerateAsin !== ALL_GENERATE_PRODUCTS_VALUE &&
      !generateProducts.some((product) => product.asin === selectedGenerateAsin)
    ) {
      setSelectedGenerateAsin(ALL_GENERATE_PRODUCTS_VALUE)
    }
  }, [generateProducts, selectedGenerateAsin])

  const listAccountId =
    selectedGenerateAccountId === ALL_GENERATE_ACCOUNTS_VALUE
      ? undefined
      : selectedGenerateAccountId

  const listQuery = useQuery({
    queryKey: ['recommendations', status, category, listAccountId ?? 'all'],
    queryFn: () =>
      recommendationsApi.list({
        status,
        category: (category as StrategicRecommendation['category']) || undefined,
        account_id: listAccountId,
      }),
  })

  const generateMutation = useMutation({
    mutationFn: () =>
      recommendationsApi.generate({
        language,
        lookback_days: lookback === LOOKBACK_AUTO ? null : Number(lookback),
        account_id:
          selectedGenerateAccountId === ALL_GENERATE_ACCOUNTS_VALUE
            ? undefined
            : selectedGenerateAccountId,
        asin:
          selectedGenerateAsin === ALL_GENERATE_PRODUCTS_VALUE
            ? undefined
            : selectedGenerateAsin,
      }),
    onSuccess: (data) => {
      setAiUnavailable(false)
      toast({
        title: t('recommendations.generated'),
        description: t('recommendations.generatedDesc', { n: data.created_count }),
      })
      queryClient.invalidateQueries({ queryKey: ['recommendations'] })
    },
    onError: (err: unknown) => {
      const status = axios.isAxiosError(err) ? err.response?.status : undefined
      if (status === 502 || status === 503) {
        setAiUnavailable(true)
        return
      }
      toast({
        variant: 'destructive',
        title: t('common.error'),
        description: apiErrorDetail(err, t),
      })
    },
  })

  const statusMutation = useMutation({
    mutationFn: ({ id, nextStatus }: { id: string; nextStatus: StrategicRecommendation['status'] }) =>
      recommendationsApi.updateStatus(id, { status: nextStatus }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['recommendations'] }),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: string) => recommendationsApi.remove(id),
    onSuccess: () => {
      toast({ title: t('recommendations.deleted') })
      queryClient.invalidateQueries({ queryKey: ['recommendations'] })
    },
    onError: () => {
      toast({
        variant: 'destructive',
        title: 'Error',
        description: t('recommendations.deleteFailed'),
      })
    },
  })

  const exportMutation = useMutation({
    mutationFn: async () => {
      const accountId =
        selectedGenerateAccountId === ALL_GENERATE_ACCOUNTS_VALUE
          ? undefined
          : selectedGenerateAccountId
      const asin =
        selectedGenerateAsin === ALL_GENERATE_PRODUCTS_VALUE
          ? undefined
          : selectedGenerateAsin
      const blob = await recommendationsApi.exportXlsx({
        status,
        category: (category as StrategicRecommendation['category']) || undefined,
        account_id: accountId,
        asin,
        language,
      })
      const today = new Date().toISOString().slice(0, 10)
      const suffix = asin || (accountId ? accountId.slice(0, 8) : 'all')
      downloadBlob(blob, `inthezon_recommendations_${suffix}_${today}_${language}.xlsx`)
    },
    onSuccess: () => {
      toast({ title: t('recommendations.exportSuccess') })
    },
    onError: (err: unknown) => {
      const message =
        err && typeof err === 'object' && 'response' in err
          ? ((err as { response?: { data?: { detail?: string } } }).response?.data?.detail ??
            t('recommendations.exportFailedDesc'))
          : t('recommendations.exportFailedDesc')
      toast({
        variant: 'destructive',
        title: t('recommendations.exportFailed'),
        description: String(message),
      })
    },
  })

  const items = listQuery.data ?? []

  return (
    <div className="space-y-6">
      <div className="flex min-w-0 flex-col gap-4">
        <div className="flex items-center gap-3">
          <Lightbulb className="h-6 w-6 shrink-0 text-primary" />
          <div className="min-w-0 [overflow-wrap:anywhere]">
            <h1 className="text-2xl font-bold">{t('recommendations.title')}</h1>
            <p className="text-muted-foreground text-sm">{t('recommendations.subtitle')}</p>
          </div>
        </div>
        <div className="flex min-w-0 flex-col flex-wrap gap-3 sm:flex-row sm:items-end [&>div]:min-w-0 [&>div]:max-w-full [&>button]:h-auto [&>button]:whitespace-normal">
          <div className="space-y-1">
            <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {t('recommendations.generateAccount')}
            </p>
            <Select
              value={selectedGenerateAccountId}
              onValueChange={setSelectedGenerateAccountId}
              disabled={generateMutation.isPending || accountsQuery.isLoading}
            >
              <SelectTrigger className="w-full sm:w-[220px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent className="max-w-[calc(100vw-2rem)] [overflow-wrap:anywhere]">
                <SelectItem value={ALL_GENERATE_ACCOUNTS_VALUE}>
                  {t('filter.allAccounts')}
                </SelectItem>
                {(accountsQuery.data ?? []).map((account) => (
                  <SelectItem key={account.id} value={account.id}>
                    {account.account_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1">
            <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {t('recommendations.generateProduct')}
            </p>
            <Select
              value={selectedGenerateAsin}
              onValueChange={setSelectedGenerateAsin}
              disabled={generateMutation.isPending || generateProductsQuery.isLoading}
            >
              <SelectTrigger className="w-full sm:w-[320px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent className="max-w-[calc(100vw-2rem)] [overflow-wrap:anywhere]">
                <SelectItem value={ALL_GENERATE_PRODUCTS_VALUE}>
                  {selectedGenerateAccountId === ALL_GENERATE_ACCOUNTS_VALUE
                    ? t('recommendations.generateAllAccountsAndProducts')
                    : t('recommendations.generateAllProducts')}
                </SelectItem>
                {generateProducts.map((product) => (
                  <SelectItem key={product.asin} value={product.asin}>
                    {product.title ? `${product.title} (${product.asin})` : product.asin}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1">
            <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {t('recommendations.lookback')}
            </p>
            <Select
              value={lookback}
              onValueChange={(v) => setLookback(v as LookbackOption)}
              disabled={generateMutation.isPending}
            >
              <SelectTrigger className="w-full sm:w-[220px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent className="max-w-[calc(100vw-2rem)] [overflow-wrap:anywhere]">
                <SelectItem value={LOOKBACK_AUTO}>{t('recommendations.lookbackAuto')}</SelectItem>
                <SelectItem value="28">{t('recommendations.lookback28')}</SelectItem>
                <SelectItem value="90">{t('recommendations.lookback90')}</SelectItem>
                <SelectItem value="365">{t('recommendations.lookback365')}</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <Button onClick={() => generateMutation.mutate()} disabled={generateMutation.isPending}>
            {generateMutation.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Sparkles className="mr-2 h-4 w-4" />
            )}
            {t('recommendations.generate')}
          </Button>

          <Button
            variant="outline"
            onClick={() => exportMutation.mutate()}
            disabled={exportMutation.isPending || items.length === 0}
            title={
              items.length === 0
                ? t('recommendations.exportEmpty')
                : t('recommendations.exportTooltip')
            }
          >
            {exportMutation.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Download className="mr-2 h-4 w-4" />
            )}
            {t('recommendations.export')}
          </Button>
        </div>
      </div>

      <p className="text-xs text-muted-foreground">{t('recommendations.lookbackHint')}</p>

      <div className="flex flex-wrap gap-3">
        <Tabs
          value={status}
          onValueChange={(v) => setStatus(v as StrategicRecommendation['status'])}
        >
          <TabsList className="h-auto max-w-full flex-wrap justify-start">
            <TabsTrigger value="pending">{t('recommendations.status.pending')}</TabsTrigger>
            <TabsTrigger value="implemented">
              {t('recommendations.status.implemented')}
            </TabsTrigger>
            <TabsTrigger value="dismissed">{t('recommendations.status.dismissed')}</TabsTrigger>
          </TabsList>
        </Tabs>

        <div className="w-full sm:w-[220px]">
          <Select
            value={category || '__all__'}
            onValueChange={(v) => setCategory(v === '__all__' ? '' : v)}
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent className="max-w-[calc(100vw-2rem)] [overflow-wrap:anywhere]">
              <SelectItem value="__all__">{t('recommendations.allCategories')}</SelectItem>
              {CATEGORIES.map((c) => (
                <SelectItem key={c} value={c}>
                  {t(`recommendations.category.${c}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      {listQuery.isLoading && (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      )}

      {aiUnavailable && !listQuery.isLoading && (
        <EmptyState
          icon={CloudOff}
          title={t('recommendations.aiUnavailableTitle')}
          description={t('recommendations.aiUnavailableDesc')}
          nextStep={t('recommendations.aiUnavailableNextStep')}
        />
      )}

      {listQuery.isError && <QueryError message={t('common.error')} retry={listQuery.refetch} />}
      {!aiUnavailable && items.length === 0 && listQuery.isSuccess && (
        <Card>
          <CardContent className="py-12 text-center text-muted-foreground">
            {t(`recommendations.empty.${status}`)}
            {(category || listAccountId) && <p>{t('recommendations.emptyFilters')}</p>}
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {items.map((rec) => (
          (() => {
            const age = ageInDays(rec.generated_at)
            const scopedAccountId = getScopedAccountId(rec)
            const scopedAsins = getScopedAsins(rec.context)
            const accountLabel = scopedAccountId
              ? accountsById.get(scopedAccountId) ?? scopedAccountId
              : t('filter.allAccounts')
            const isGlobalScope = !scopedAccountId && scopedAsins.length === 0

            return (
              <Card key={rec.id} className="min-w-0 [overflow-wrap:anywhere]">
                <CardHeader className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <Badge variant="outline" className="gap-1">
                      {categoryIcon(rec.category)}
                      {t(`recommendations.category.${rec.category}`)}
                    </Badge>
                    <div className="flex items-center gap-2">
                      <Badge
                        variant={rec.confidence === 'low' ? 'destructive' : 'secondary'}
                        className="gap-1"
                        title={t(`recommendations.confidence.${rec.confidence}`)}
                      >
                        {rec.confidence === 'low' && <ShieldAlert className="h-3 w-3" />}
                        {t(`recommendations.confidence.${rec.confidence}`)}
                      </Badge>
                      {priorityBadge(rec.priority, t(`marketResearch.priority.${rec.priority}`))}
                    </div>
                  </div>
                  <CardTitle className="text-base leading-snug">{rec.title}</CardTitle>
                  <div className="space-y-2 text-xs text-muted-foreground">
                    <div>{formatDate(rec.generated_at)}
                      {rec.generated_by === 'weekly_inventory_rule' && (it ? ' · Regola settimanale sulle scorte' : ' · Weekly inventory rule')}
                      {rec.generated_by === 'ai_analysis' && (it ? ' · Analisi AI' : ' · AI analysis')}
                    </div>
                    {rec.status === 'pending' && age >= 30 && <p className="font-medium text-amber-800 dark:text-amber-300">
                      {it ? 'Generata ' + age + ' giorni fa. Verifica i dati attuali prima di applicarla.'
                        : 'Generated ' + age + ' days ago. Check current data before acting.'}
                    </p>}
                    <div className="flex flex-wrap gap-2">
                      {isGlobalScope ? (
                        <Badge variant="secondary">
                          {t('recommendations.generateAllAccountsAndProducts')}
                        </Badge>
                      ) : (
                        <>
                          <Badge variant="secondary">
                            {t('recommendations.scopeAccount')}: {accountLabel}
                          </Badge>
                          <Badge variant="secondary">
                            {t('recommendations.scopeProduct')}:{' '}
                            {scopedAsins.length > 0
                              ? scopedAsins.join(', ')
                              : t('recommendations.generateAllProducts')}
                          </Badge>
                        </>
                      )}
                    </div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-3">
                  {rec.confidence === 'low' && (
                    <p className="flex items-start gap-2 rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">
                      <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      {t('recommendations.lowConfidenceNote')}
                    </p>
                  )}
                  <div>
                    <p className="text-xs font-semibold text-muted-foreground uppercase mb-1">
                      {t('recommendations.rationale')}
                    </p>
                    <p className="text-sm whitespace-pre-wrap">{rec.rationale}</p>
                  </div>
                  {rec.expected_impact && (
                    <div>
                      <p className="text-xs font-semibold text-muted-foreground uppercase mb-1">
                        {t('recommendations.expectedImpact')}
                      </p>
                      <p className="text-sm whitespace-pre-wrap">{rec.expected_impact}</p>
                    </div>
                  )}
                  {rec.status === 'pending' && (
                    <div className="flex flex-wrap gap-2 pt-2 [&>button]:h-auto [&>button]:min-h-9 [&>button]:max-w-full [&>button]:whitespace-normal">
                      <Button
                        size="sm"
                        onClick={() =>
                          statusMutation.mutate({ id: rec.id, nextStatus: 'implemented' })
                        }
                        disabled={statusMutation.isPending}
                      >
                        <CheckCircle2 className="mr-2 h-4 w-4" />
                        {t('recommendations.markImplemented')}
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() =>
                          statusMutation.mutate({ id: rec.id, nextStatus: 'dismissed' })
                        }
                        disabled={statusMutation.isPending}
                      >
                        <X className="mr-2 h-4 w-4" />
                        {t('recommendations.dismiss')}
                      </Button>
                    </div>
                  )}
                  <div className="flex items-center justify-between pt-1">
                    {rec.status !== 'pending' ? (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() =>
                          statusMutation.mutate({ id: rec.id, nextStatus: 'pending' })
                        }
                      >
                        {t('recommendations.reopen')}
                      </Button>
                    ) : (
                      <span />
                    )}
                    <Button
                      size="sm"
                      variant="ghost"
                      className="text-destructive hover:text-destructive"
                      onClick={() => deleteMutation.mutate(rec.id)}
                      disabled={deleteMutation.isPending}
                    >
                      <Trash2 className="mr-2 h-4 w-4" />
                      {t('recommendations.delete')}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            )
          })()
        ))}
      </div>
    </div>
  )
}
