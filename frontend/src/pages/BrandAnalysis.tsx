import { useEffect, useRef, useState } from 'react'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { DEMO_ACCOUNT, DEMO_ID } from '@/lib/demoAccount'
import { useSearchParams } from 'react-router-dom'
import {
  AlertCircle, AlertTriangle, ArrowRight, BarChart3, ChevronRight, Download, FileSpreadsheet,
  History, Loader2, Plus, RefreshCw, Store, Trash2, X,
} from 'lucide-react'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useToast } from '@/components/ui/use-toast'
import { cn, downloadBlob } from '@/lib/utils'
import { useTranslation } from '@/i18n'
import { translateProgressStep } from '@/lib/progressSteps'
import { useFilterStore } from '@/store/filterStore'
import { useAuthStore } from '@/store/authStore'
import { ReportTable, type ReportColumn } from '@/components/shared/ReportTable'
import { QueryError } from '@/components/QueryError'
import { AnnualExports, type AnnualFiles } from '@/components/brand-analysis/AnnualExports'
import { CoverPreview } from '@/components/brand-analysis/CoverPreview'
import { ReportResults } from '@/components/brand-analysis/ReportResults'
import {
  getErrorMessage, ghostButton, inkButton, isJobInFlight, reportSource, StatusLabel, tabTrigger, type DataSource,
} from '@/components/brand-analysis/reportState'
import HeliumResearch from '@/components/brand-analysis/HeliumResearch'
import { Helium10MarketSnapshot, marketError } from '@/components/brand-analysis/Helium10MarketSnapshot'
import { accountsApi, brandAnalysisApi } from '@/services/api'
import type { AmazonAccount, BrandAnalysisJob, BrandAnalysisListItem } from '@/types'

const helium10ApprovalKey = 'inthezon-helium10-approval'

export default function BrandAnalysis() {
  const { t, language: uiLanguage } = useTranslation()
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const { accountIds } = useFilterStore()
  const organization = useAuthStore((state) => state.organization)

  const [brandName, setBrandName] = useState('')
  const [accountChoice, setAccountChoice] = useState<string | null>(null)
  const [language, setLanguage] = useState<'en' | 'it'>(uiLanguage)
  const [marketType, setMarketType] = useState<'brand' | 'asin'>('brand')
  const [asinText, setAsinText] = useState('')

  const [search, setSearch] = useSearchParams()
  const reportId = search.get('report')
  const selectedJobId = reportId && /^[\w-]+$/.test(reportId) ? reportId : null
  const [tab, setTab] = useState<'overview' | 'data' | 'files' | null>(null)
  const [formError, setFormError] = useState('')
  const [historyLimit, setHistoryLimit] = useState(50)
  const dateTime = new Intl.DateTimeFormat(uiLanguage === 'it' ? 'it-IT' : 'en-US', {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  })
  const formatDate = (value: string) => {
    const date = new Date(/^\d{4}-\d{2}-\d{2}T[\d:.]+$/.test(value) ? value + 'Z' : value)
    return Number.isNaN(date.valueOf()) ? '—' : dateTime.format(date)
  }
  const [reruns, setReruns] = useState<Record<string, string>>({})
  const top = useRef<HTMLDivElement>(null)
  const [showHelium10, setShowHelium10] = useState(false)
  const [helium10MarketId, setHelium10MarketId] = useState('')
  const [completingApproval, setCompletingApproval] = useState(false)
  const fileBusy = useIsMutating({ mutationKey: ['brand-upload'] }) > 0
  const [selection, setSelection] = useState<{ id: string; files: AnnualFiles } | null>(null)
  const files = selection && selection.id === selectedJobId ? selection.files : {}
  const pendingUpload = !!(files[2024] || files[2025])

  useEffect(() => {
    setTab(null)
    top.current?.scrollIntoView({ block: 'start' })
  }, [selectedJobId])

  const openReport = (id: string | null, remaining?: AnnualFiles) => {
    if (id !== selectedJobId) setSelection(id && remaining ? { id, files: remaining } : null)
    setFormError('')
    setTab(null)
    setSearch(id ? { report: id } : {})
    top.current?.scrollIntoView({ block: 'start' })
  }
  const historyKey = ['brand-analysis', 'history', organization?.id]
  const jobKey = (id: string | null) => ['brand-analysis', 'report', organization?.id, id]
  const refreshHistory = () => queryClient.invalidateQueries({ queryKey: historyKey })
  const remember = (job: BrandAnalysisJob) => {
    // An older GET must not put a newly queued run back into the draft state.
    void queryClient.cancelQueries({ queryKey: jobKey(job.id) })
    queryClient.setQueryData(jobKey(job.id), job)
    void refreshHistory()
  }

  const marketListKey = ['brand-analysis', 'helium10-markets', organization?.id]
  const helium10MarketsQuery = useQuery({
    queryKey: marketListKey,
    queryFn: () => brandAnalysisApi.helium10Markets(),
    enabled: !selectedJobId && showHelium10 && !completingApproval && !!organization?.id,
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 10 * 60 * 1000,
  })
  const refreshMarkets = useMutation({
    mutationFn: async () => ({ key: marketListKey, data: await brandAnalysisApi.helium10Markets(true) }),
    onSuccess: ({ key, data }) => {
      queryClient.setQueryData(key, data)
      setHelium10MarketId('')
    },
    onError: () => toast({ variant: 'destructive', title: marketError(null, uiLanguage === 'it') }),
  })
  const helium10Markets = helium10MarketsQuery.data?.markets ?? []
  const selectedMarket = helium10Markets.find((item) => String(item.id) === helium10MarketId)

  const accountsQuery = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })
  const accounts = accountsQuery.data?.filter(account => account.is_active !== false)
  const globalAccountId = accountIds[0]
  const selectedAccountObj = accounts?.find(account => account.id === accountChoice) ??
    accounts?.find(account => account.id === globalAccountId) ?? accounts?.[0]
  const dataSource: DataSource = showHelium10 ? 'helium10'
    : accountChoice === 'none' || accounts?.length === 0 ? 'manual' : 'internal'
  const selectSource = (source: DataSource) => {
    setFormError('')
    setShowHelium10(source === 'helium10')
    if (source === 'manual') setAccountChoice('none')
    if (source === 'internal' && accountChoice === 'none') setAccountChoice(null)
  }

  const beginApproval = useMutation({
    mutationFn: async () => {
      const { url } = await brandAnalysisApi.beginHelium10Connection()
      sessionStorage.setItem(helium10ApprovalKey, JSON.stringify({
        state: new URL(url).searchParams.get('state'), brandName, accountChoice, marketType, asinText, language,
      }))
      window.location.assign(url)
    },
    onError: () => toast({ variant: 'destructive', title: t('brandAnalysis.helium10.approvalFailed') }),
  })

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    if (!params.has('state') || (!params.has('code') && !params.has('error'))) return
    const code = params.get('code')
    const state = params.get('state')
    setSearch({}, { replace: true })
    const saved = sessionStorage.getItem(helium10ApprovalKey)
    sessionStorage.removeItem(helium10ApprovalKey)
    setShowHelium10(true)
    const failed = () => toast({ variant: 'destructive', title: t('brandAnalysis.helium10.approvalFailed') })
    try {
      const draft = saved ? JSON.parse(saved) : null
      if (!draft || !state || draft.state !== state) {
        failed()
        return
      }
      setBrandName(draft.brandName)
      setAccountChoice(draft.accountChoice)
      setMarketType(draft.marketType)
      setAsinText(draft.asinText)
      setLanguage(draft.language)
      if (!code) {
        failed()
        return
      }
      setCompletingApproval(true)
      brandAnalysisApi.completeHelium10Connection(code, state)
        .then(() => queryClient.invalidateQueries({ queryKey: ['brand-analysis', 'helium10-markets'] }))
        .catch(failed)
        .finally(() => setCompletingApproval(false))
    } catch {
      failed()
    }
  }, [queryClient, t, toast, setSearch])

  const jobsQuery = useQuery({
    queryKey: [...historyKey, historyLimit],
    queryFn: () => brandAnalysisApi.list(historyLimit === 50 ? undefined : { limit: historyLimit }),
    refetchInterval: query => query.state.data?.some(job =>
      job.id !== selectedJobId && isJobInFlight(job)) ? 5000 : false,
    retry: 1,
  })
  const selectedJobQuery = useQuery({
    queryKey: jobKey(selectedJobId),
    queryFn: () => brandAnalysisApi.get(selectedJobId!),
    enabled: !!selectedJobId,
    staleTime: 1000,
    refetchInterval: query => isJobInFlight(query.state.data) ? 3000 : false,
    retry: 1,
  })
  const selectedJob = selectedJobQuery.data
  const history = (jobsQuery.data ?? []).map(job => selectedJob?.id === job.id
    ? { ...job, status: selectedJob.status, progress_step: selectedJob.progress_step,
        progress_pct: selectedJob.progress_pct, download_ready: selectedJob.download_ready,
        source_years: selectedJob.source_files.map(file => file.year) }
    : job)
  const reportAccount = accounts?.find(account => account.id === selectedJob?.account_id)
  const isRunning = isJobInFlight(selectedJob)
  const rerunPending = !!selectedJobId && history.some(job => job.id === reruns[selectedJobId] && isJobInFlight(job))
  const source = selectedJob ? reportSource(selectedJob) : null
  const uploaded = selectedJob?.source_files ?? []
  const missingYears = [2024, 2025].filter(year => !uploaded.some(file => file.year === year))
  const hasPair = missingYears.length === 0
  const needsFiles = source === 'manual' && !hasPair
  const activeTab = tab ?? (needsFiles || (source === 'manual' && selectedJob?.status === 'pending') ||
    (selectedJob?.status === 'waiting_for_user_action' && source !== 'helium10') ? 'files' : 'overview')

  // Only announce transitions observed while following this run. Opening a saved
  // report should never trigger a "just finished" notification.
  const followed = useRef<string | null>(null)
  useEffect(() => {
    if (!selectedJob) return
    if (isRunning) {
      followed.current = selectedJob.id
      return
    }
    if (followed.current !== selectedJob.id) return
    followed.current = null
    void queryClient.invalidateQueries({ queryKey: ['brand-analysis', 'history', organization?.id] })
    const titles: Record<string, string> = {
      completed: 'brandAnalysis.toast.completed',
      completed_with_limitations: 'brandAnalysis.toast.completedWithLimitations',
      failed: 'brandAnalysis.toast.failed',
      cancelled: 'brandAnalysis.toast.cancelled',
    }
    if (titles[selectedJob.status]) toast({
      title: t(titles[selectedJob.status]),
      description: selectedJob.brand_name,
      variant: selectedJob.status === 'failed' ? 'destructive' : 'default',
    })
  }, [isRunning, selectedJob, organization?.id, queryClient, t, toast])

  const notifyError = (error: unknown) => toast({ variant: 'destructive', description: getErrorMessage(error, t) })

  // A quick repeat activation can arrive before React disables the button.
  // A rerun creates a *new* report, so the original remains startable server-side.
  const starts = useRef(new Map<string, Promise<BrandAnalysisJob>>())
  const startMutation = useMutation({
    mutationFn: (id: string) => {
      const pending = starts.current.get(id)
      if (pending) return pending
      const request = brandAnalysisApi.start(id).finally(() => starts.current.delete(id))
      starts.current.set(id, request)
      return request
    },
    onSuccess: (job, id) => {
      if (job.id !== id) setReruns(previous => ({ ...previous, [id]: job.id }))
      remember(job)
      if (job.id !== id) openReport(job.id)
      setTab(null)
    },
    onError: (error, id) => {
      void queryClient.invalidateQueries({ queryKey: jobKey(id) })
      void refreshHistory()
      toast({ variant: 'destructive', title: t('brandAnalysis.error.startFailed', { detail: getErrorMessage(error, t) }) })
    },
  })
  const createMutation = useMutation({
    mutationFn: brandAnalysisApi.create,
    onSuccess: job => {
      remember(job)
      openReport(job.id)
      if (reportSource(job) !== 'manual') startMutation.mutate(job.id)
    },
    onError: error => setFormError([t('brandAnalysis.error.createFailed'), getErrorMessage(error, t)].join(' ')),
  })

  const busy = createMutation.isPending || startMutation.isPending || fileBusy
  const asins = [...new Set(asinText.toUpperCase().split(/[\s,;]+/).filter(Boolean))]
  const createReport = (mode: DataSource) => {
    if (busy) return
    setFormError('')
    const brand = brandName.trim() || (mode === 'helium10' ? selectedMarket?.name : '')
    if (!brand) {
      setFormError(t('brandAnalysis.brandRequired'))
      document.getElementById('brand-name')?.focus()
      return
    }
    if (mode === 'helium10' && !selectedMarket) return
    if (mode === 'internal' && !selectedAccountObj) {
      setFormError(t('brandAnalysis.error.connectedAccountRequired'))
      return
    }
    const scoped = mode === 'internal' && marketType === 'asin'
    if (scoped && (!asins.length || asins.length > 500 || asins.some(asin => !/^[A-Z0-9]{10}$/.test(asin)))) {
      setFormError(t('brandAnalysis.invalidAsins'))
      document.getElementById('asin-list')?.focus()
      return
    }
    createMutation.mutate({
      brand_name: brand,
      language,
      mode: mode === 'helium10' ? 'helium10_mt360' : mode,
      market_type: scoped ? 'asin' : 'brand',
      market_query: mode === 'helium10' ? undefined : brand,
      account_id: mode === 'internal' ? selectedAccountObj?.id : undefined,
      asin_list: scoped ? asins : undefined,
      helium10_market_id: mode === 'helium10' ? selectedMarket?.id : undefined,
    })
  }

  const downloadMutation = useMutation({
    mutationFn: ({ id }: { id: string; filename: string }) => brandAnalysisApi.download(id),
    onSuccess: (blob, { filename }) => downloadBlob(blob, filename),
    onError: notifyError,
  })
  const deleteMutation = useMutation({
    mutationFn: brandAnalysisApi.delete,
    onSuccess: (_data, id) => {
      if (selectedJobId === id) openReport(null)
      queryClient.removeQueries({ queryKey: jobKey(id) })
      void refreshHistory()
      toast({ description: t('brandAnalysis.action.deleted') })
    },
    onError: notifyError,
  })
  const cancelMutation = useMutation({
    mutationFn: brandAnalysisApi.cancel,
    onSuccess: remember,
    onError: notifyError,
  })
  const syncMutation = useMutation({
    mutationFn: (accountId: string) => accountsApi.triggerSync(accountId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['accounts'] })
      toast({ description: t('brandAnalysis.action.syncStarted') })
    },
    onError: notifyError,
  })

  const partialMarket = selectedJob?.metrics?.partial_market as Record<string, { received: number; expected: number; matched: number }> | undefined
  const prospect = selectedJob?.metrics?.prospect as { source?: { scope?: string } } | undefined
  const errorKey = selectedJob?.error_code ? `brandAnalysis.errorCode.${selectedJob.error_code}` : null
  const interrupted = selectedJob?.status === 'failed' && (
    selectedJob.progress_step === 'Stalled' || selectedJob.error_message?.includes('stalled before completion'))
  const errorText = interrupted ? (uiLanguage === 'it'
    ? 'L’elaborazione si è interrotta prima di completare il report.'
    : 'Processing stopped before the report was complete.')
    : errorKey && t(errorKey) !== errorKey ? t(errorKey)
    : selectedJob?.error_message === 'No products in the uploaded exports match the requested brand.'
      ? t('brandAnalysis.mismatch') : selectedJob?.error_message
  const limitations = (selectedJob?.limitations ?? selectedJob?.metrics?.limitations) as { items?: { area?: string }[] } | undefined
  const completeness = selectedJob?.metrics?.data_completeness as { missing_optional_fields_2025?: string[] } | undefined
  const areas = Array.isArray(limitations?.items) ? limitations.items.map(item => item?.area) : []
  const optional = Array.isArray(completeness?.missing_optional_fields_2025) ? completeness.missing_optional_fields_2025 : []
  const limitedFields = [...new Set([...areas, ...optional])].filter((area): area is string => !!area)
    .map(area => {
      const key = 'brandAnalysis.field.' + area
      return t(key) === key ? area.replace(/_/g, ' ') : t(key)
    })
  const checkpoint = selectedJob?.progress_step?.match(/^Catalog (\d+) \((\d+)\/(\d+) ASIN\)$/)
  const waiting = selectedJob?.status === 'waiting_for_user_action'
  const historyColumns: ReportColumn<BrandAnalysisListItem>[] = [
    {
      id: 'brand', header: t('brandAnalysis.field.brandName'), width: '30%',
      cell: job => (
        <span className="flex min-w-0 items-center gap-2 text-sm font-medium">
          <span className="break-words text-left [overflow-wrap:anywhere]">{job.brand_name}</span>
          <span className="font-mono text-xs text-muted-foreground">#{job.id.slice(0, 8)}</span>
          <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
        </span>
      ),
    },
    {
      id: 'status', header: t('brandAnalysis.state'), hideOnMobile: true,
      cell: job => (
        <span className="flex flex-wrap items-center gap-2">
          <StatusLabel job={job} />
          {isJobInFlight(job) && <span className="font-mono text-xs text-muted-foreground">{job.progress_pct}%</span>}
        </span>
      ),
    },
    {
      id: 'source', header: t('brandAnalysis.label.dataSource'), hideOnMobile: true,
      cell: job => <span className="text-sm text-muted-foreground">{t(`brandAnalysis.source.${reportSource(job)}`)}</span>,
    },
    {
      id: 'date', header: t('brandAnalysis.created'), hideOnMobile: true,
      cell: job => <span className="text-xs tabular-nums text-muted-foreground">{formatDate(job.created_at)}</span>,
    },
  ]
  const sources = [
    { id: 'internal', icon: Store },
    { id: 'manual', icon: FileSpreadsheet },
    { id: 'helium10', icon: BarChart3 },
  ] as const

  return (
    <div ref={top} className="min-w-0 scroll-mt-24 space-y-7 pb-6">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">{t('brandAnalysis.title')}</h1>
          <p className="mt-1.5 text-sm text-muted-foreground">{t('brandAnalysis.subtitle')}</p>
        </div>
        {!selectedJobId && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => setSearch({ demo: '1' })}>
            <Store className="mr-2 size-4" /> {DEMO_ACCOUNT.account_name}
          </Button>
        )}
        {selectedJobId && (
          <Button type="button" variant="outline" className={ghostButton} disabled={busy} onClick={() => openReport(null)}>
            <Plus className="size-4" /> {t('brandAnalysis.newAnalysis')}
          </Button>
        )}
      </header>

      {!selectedJobId ? (
        <section className="min-w-0 rounded-xl border bg-card">
          <div className={cn('grid min-w-0', !showHelium10 && 'xl:grid-cols-[minmax(0,1.65fr)_minmax(320px,1fr)]')}>
            <div className="min-w-0 px-4 pb-5 sm:px-6 sm:pb-6">
              <div role="group" aria-label={t('brandAnalysis.label.dataSource')}
                className="mb-5 flex items-stretch gap-3 border-b sm:gap-6">
                {sources.map(({ id, icon: Icon }) => (
                  <button key={id} type="button"
                    aria-label={id === 'helium10' ? t('brandAnalysis.cta.helium10') : t(`brandAnalysis.source.${id}`)}
                    aria-pressed={id === dataSource}
                    disabled={busy || (id === 'internal' && accounts?.length === 0)}
                    onClick={() => selectSource(id)}
                    className="flex min-w-0 items-center justify-center gap-2 border-b-2 border-transparent py-4 text-[13px] font-medium text-muted-foreground outline-offset-2 transition-colors hover:text-foreground disabled:opacity-50 aria-pressed:border-primary aria-pressed:text-primary sm:text-sm">
                    <Icon className="hidden size-4 shrink-0 sm:block" />
                    {t(`brandAnalysis.source.${id}`)}
                  </button>
                ))}
              </div>
              <div className="space-y-5">
                <div className="grid min-w-0 gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(160px,0.65fr)]">
                  <div className="min-w-0 space-y-2">
                    <Label htmlFor="brand-name">
                      {t('brandAnalysis.field.brandName')}
                      {showHelium10 && <span className="ml-1 text-muted-foreground">({t('brandAnalysis.optional')})</span>}
                    </Label>
                    <Input id="brand-name" value={brandName} maxLength={255} disabled={busy}
                      placeholder={showHelium10 ? t('brandAnalysis.marketDefault') : t('brandAnalysis.field.brandNamePlaceholder')}
                      onChange={event => { setBrandName(event.target.value); setFormError('') }}
                      onKeyDown={event => {
                        if (event.key === 'Enter' && !event.nativeEvent.isComposing && !showHelium10) createReport(dataSource)
                      }} />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="brand-language">{t('brandAnalysis.field.language')}</Label>
                    <Select value={language} onValueChange={value => setLanguage(value as 'en' | 'it')} disabled={busy}>
                      <SelectTrigger id="brand-language"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="it">Italiano</SelectItem>
                        <SelectItem value="en">English</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>
                {accountsQuery.isError && !showHelium10 && (
                  <QueryError message={t('brandAnalysis.accountsError')} retry={() => void accountsQuery.refetch()} />
                )}
                <div hidden={showHelium10 || (dataSource === 'manual' && !accounts?.length)} className="min-w-0 space-y-2">
                  <Label htmlFor="brand-account">{t('brandAnalysis.field.account')}</Label>
                  <Select value={dataSource === 'internal' ? selectedAccountObj?.id || 'none' : 'none'}
                    disabled={busy || !accounts?.length}
                    onValueChange={id => { if (id === DEMO_ID) return setSearch({ demo: '1' }); setAccountChoice(id); setFormError('') }}>
                    <SelectTrigger id="brand-account" className="text-left [&>svg]:shrink-0">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent className="max-w-[min(90vw,600px)]">
                      <SelectItem value="none">{t('brandAnalysis.field.accountPlaceholder')}</SelectItem>
                      <SelectItem value={DEMO_ID}>{DEMO_ACCOUNT.account_name} · Vendor IT</SelectItem>
                      {accounts?.map(account => (
                        <SelectItem key={account.id} value={account.id}>
                          {account.account_name}
                          {account.marketplace_country && (
                            <span className="ml-2 text-xs text-muted-foreground">
                              {account.account_type === 'vendor' ? 'Vendor' : 'Seller'} · {account.marketplace_country}
                            </span>
                          )}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                {dataSource === 'internal' && (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-medium">{t('brandAnalysis.scope.label')}</span>
                      <div role="group" aria-label={t('brandAnalysis.scope.label')} className="flex rounded-lg bg-muted p-1">
                        {(['brand', 'asin'] as const).map(scope => (
                          <button key={scope} type="button" aria-pressed={marketType === scope}
                            className="rounded-md px-3 py-1.5 text-sm font-medium text-muted-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-sm"
                            onClick={() => { setMarketType(scope); setFormError('') }}>{t(`brandAnalysis.scope.${scope}`)}</button>
                        ))}
                      </div>
                    </div>
                    {marketType === 'asin' && (
                      <div className="space-y-2">
                        <Label htmlFor="asin-list">{t('brandAnalysis.field.asinList')} · {asins.length}/500</Label>
                        <textarea id="asin-list" value={asinText}
                          className="min-h-24 w-full rounded-md border bg-background p-3 font-mono text-sm placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
                          placeholder={t('brandAnalysis.field.asinListPlaceholder')}
                          onChange={e => { setAsinText(e.target.value); setFormError('') }} />
                      </div>
                    )}
                  </div>
                )}
                {dataSource === 'manual' && <p className="text-sm leading-6 text-muted-foreground">{t('brandAnalysis.upload.description')}</p>}
                {formError && <Alert variant="destructive"><AlertCircle className="size-4" /><AlertDescription>{formError}</AlertDescription></Alert>}

                {dataSource !== 'helium10' ? (
                  <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-5">
                    <div className="text-xs text-muted-foreground">
                      {dataSource === 'internal' && selectedAccountObj ? (
                        <span className="flex items-center gap-2">
                          <span aria-hidden className={cn('size-2 rounded-full',
                            selectedAccountObj.sync_status === 'success' ? 'bg-emerald-500' :
                            selectedAccountObj.sync_status === 'error' ? 'bg-rose-500' : 'bg-muted-foreground/60')} />
                          {selectedAccountObj.sync_status === 'error' ? t('accounts.status.error') :
                            selectedAccountObj.sync_status === 'syncing' ? t('accounts.status.syncing') :
                            selectedAccountObj.last_sync_at ?
                              `${t('brandAnalysis.readiness.lastSync')} ${formatDate(selectedAccountObj.last_sync_at)}` :
                              t('brandAnalysis.readiness.neverSynced')}
                        </span>
                      ) : dataSource === 'manual' ? 'CSV / XLSX · 2024 + 2025' : accountsQuery.isLoading && t('brandAnalysis.loading')}
                    </div>
                    <Button type="button" onClick={event => { if (event.detail <= 1) createReport(dataSource) }}
                      disabled={busy || (dataSource === 'internal' && (!selectedAccountObj || accountsQuery.isError))}
                      className={cn(inkButton, 'w-full sm:w-auto')}>
                      {t(dataSource === 'manual' ? 'brandAnalysis.action.uploadExternal' : 'brandAnalysis.cta.analyze')}
                      {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowRight className="size-4" />}
                    </Button>
                  </div>
                ) : (
                  <div className="min-w-0 border-t pt-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-sm font-medium">{t('brandAnalysis.helium10.title')}</p>
                      {helium10MarketsQuery.data?.connected && !helium10MarketsQuery.data.error && (
                        <Button size="sm" variant="ghost" onClick={() => refreshMarkets.mutate()}
                          disabled={helium10MarketsQuery.isFetching || refreshMarkets.isPending}>
                          <RefreshCw className={cn('mr-2 h-4 w-4', refreshMarkets.isPending && 'animate-spin')} />
                          {uiLanguage === 'it' ? 'Aggiorna mercati' : 'Refresh markets'}
                        </Button>
                      )}
                    </div>
                    <p className="mt-1.5 max-w-2xl text-sm leading-6 text-muted-foreground">
                      {t('brandAnalysis.helium10.hint')}
                    </p>
                    {completingApproval || helium10MarketsQuery.isLoading ? (
                      <p className="mt-4 flex items-center gap-2 text-sm text-muted-foreground">
                        <Loader2 className="h-4 w-4 animate-spin" />
                        {t('brandAnalysis.helium10.loading')}
                      </p>
                    ) : helium10MarketsQuery.isError || helium10MarketsQuery.data?.error ? (
                      <div className="mt-4 space-y-2">
                        <p className="text-sm text-destructive">{helium10MarketsQuery.data?.error === 'helium10_auth'
                          ? t('brandAnalysis.helium10.reconnect')
                          : marketError(helium10MarketsQuery.data?.error, uiLanguage === 'it')}</p>
                        <Button variant="outline" disabled={helium10MarketsQuery.isFetching} onClick={() => helium10MarketsQuery.refetch()}>{t('brandIntelligence.action.retry')}</Button>
                      </div>
                    ) : helium10MarketsQuery.data && !helium10MarketsQuery.data.connected ? (
                      <p className="mt-4 text-sm text-muted-foreground">{t('brandAnalysis.helium10.notConnected')}</p>
                    ) : helium10Markets.length === 0 ? (
                      <p className="mt-4 text-sm text-muted-foreground">{t('brandAnalysis.helium10.empty')}</p>
                    ) : (
                      <div className="mt-4 flex flex-wrap items-end gap-3">
                        <div className="w-full max-w-sm">
                          <Label className="text-sm font-medium">{t('brandAnalysis.helium10.market')}</Label>
                          <Select value={helium10MarketId} onValueChange={setHelium10MarketId}>
                            <SelectTrigger className="mt-2 text-left" aria-label={t('brandAnalysis.helium10.market')}>
                              <SelectValue placeholder={t('brandAnalysis.helium10.marketPlaceholder')} />
                            </SelectTrigger>
                            <SelectContent>
                              {helium10Markets.map((market) => (
                                <SelectItem key={market.id} value={String(market.id)}>
                                  {market.name}
                                  <span className="ml-2 text-xs text-muted-foreground">
                                    {[
                                      t(`brandAnalysis.helium10.type.${market.type}`),
                                      market.marketplace,
                                      market.products != null
                                        ? t('brandAnalysis.helium10.products', { count: market.products })
                                        : null,
                                    ]
                                      .filter(Boolean)
                                      .join(' · ')}
                                  </span>
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                        <Button
                          onClick={event => { if (event.detail <= 1) createReport('helium10') }}
                          disabled={!selectedMarket || busy}
                          size="lg"
                          className={cn(inkButton, 'whitespace-normal')}
                        >
                          {busy ? (
                            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                          ) : (
                            <BarChart3 className="mr-2 h-4 w-4" />
                          )}
                          {t('brandAnalysis.helium10.create')} 2024–2025
                        </Button>
                        {selectedMarket && (
                          <Helium10MarketSnapshot
                            key={`${organization?.id}-${selectedMarket.id}`}
                            marketId={selectedMarket.id}
                          />
                        )}
                      </div>
                    )}
                    {(helium10MarketsQuery.isError || helium10MarketsQuery.data?.error || helium10MarketsQuery.data?.connected === false || helium10MarketsQuery.data?.markets.length === 0) && (
                      <Button type="button" variant="link" disabled={busy} className="mt-2 h-auto whitespace-normal px-0 text-left"
                        onClick={() => brandName.trim() ? createReport('manual') : selectSource('manual')}>
                        {t('brandAnalysis.cta.uploadExternal')}
                      </Button>
                    )}
                    {organization?.my_role === 'admin' && !completingApproval &&
                      (helium10MarketsQuery.data?.error === 'helium10_auth' || helium10MarketsQuery.data?.connected === false) ? (
                        <Button className="mt-3 block" variant="outline" onClick={() => beginApproval.mutate()} disabled={beginApproval.isPending}>
                          {t('brandAnalysis.helium10.authorize')}
                        </Button>
                      ) : null}
                    {helium10MarketsQuery.data?.connected && !helium10MarketsQuery.data.error &&
                      <HeliumResearch key={organization?.id} />}
                  </div>

                )}
              </div>
            </div>
            {!showHelium10 && <CoverPreview brand={brandName} language={language} prospect={dataSource === 'manual'} />}
          </div>
        </section>
      ) : (
        <section className="min-w-0 space-y-5 rounded-xl border bg-card p-4 sm:p-6">
          {selectedJobQuery.isLoading && (
            <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />{t('brandAnalysis.loading')}
            </div>
          )}
          {selectedJobQuery.isError && (
            <QueryError message={t('brandAnalysis.jobError')} retry={() => void selectedJobQuery.refetch()} />
          )}
          {selectedJob && (
            <>
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                    <h2 className="break-words text-2xl font-semibold tracking-tight [overflow-wrap:anywhere]">{selectedJob.brand_name}</h2>
                    <StatusLabel job={selectedJob} />
                  </div>
                  <p className="mt-1.5 text-sm text-muted-foreground">
                    {[t(`brandAnalysis.source.${source}`), source === 'internal' && reportAccount?.account_name,
                      source !== 'internal' && selectedJob.download_ready && t('brandAnalysis.estimates'),
                      source === 'internal' && selectedJob.market_type === 'asin' && t('brandAnalysis.scope.asin'),
                      selectedJob.language?.toUpperCase(), formatDate(selectedJob.created_at), '#' + selectedJob.id.slice(0, 8)].filter(Boolean).join(' · ')}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {isRunning && selectedJob.status !== 'cancelling' && (
                    <CancelRunButton brand={selectedJob.brand_name} pending={cancelMutation.isPending}
                      onConfirm={() => cancelMutation.mutate(selectedJob.id)} />
                  )}
                  <Button type="button" onClick={event => { if (event.detail <= 1) startMutation.mutate(selectedJob.id) }}
                    disabled={needsFiles || pendingUpload || isRunning || rerunPending || busy || selectedJobQuery.isError}
                    variant={selectedJob.download_ready ? 'outline' : 'default'}
                    className={selectedJob.download_ready ? ghostButton : inkButton}>
                    {startMutation.isPending ? <Loader2 className="size-4 animate-spin" /> : <RefreshCw className="size-4" />}
                    {t(selectedJob.download_ready ? 'brandAnalysis.cta.rerun' : 'brandAnalysis.cta.start')}
                  </Button>
                  {selectedJob.download_ready && (
                    <Button type="button" className={inkButton} disabled={downloadMutation.isPending}
                      onClick={() => downloadMutation.mutate({
                        id: selectedJob.id, filename: selectedJob.artifact_filename || 'brand_analysis.pptx',
                      })}>
                      <Download className="size-4" /> {t('brandAnalysis.cta.download')}
                    </Button>
                  )}
                </div>
              </div>
              {selectedJob.download_ready && (limitedFields.length > 0 || selectedJob.status === 'completed_with_limitations') &&
                <div className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/50 p-3 text-sm">
                  <p className="min-w-0 flex-1 basis-60 break-words">
                    <strong>{uiLanguage === 'it' ? 'Dati mancanti o parziali' : 'Missing or partial data'}</strong>
                    {limitedFields.length > 0 && ' · ' + limitedFields.join(', ')}
                  </p>
                  {!partialMarket && <Button variant="outline" size="sm" onClick={() => setTab('data')}>
                    {uiLanguage === 'it' ? 'Vedi limiti dei dati' : 'Review data limitations'}
                  </Button>}
                </div>}
              {needsFiles && !isRunning && <p role="status" className="text-sm">
                {uiLanguage === 'it'
                  ? 'Carica gli export annuali mancanti (' + missingYears.join(', ') + ') in CSV o XLSX. Quando entrambi i file sono pronti, avvia l’elaborazione.'
                  : 'Upload the missing annual exports (' + missingYears.join(', ') + ') as CSV or XLSX. Start processing once both files are ready.'}
              </p>}
              {interrupted && !needsFiles && <p className="text-sm">{uiLanguage === 'it'
                ? 'Premi Avvia elaborazione per riprovare con gli stessi dati.'
                : 'Start processing again to retry with the same inputs.'}</p>}
              {selectedJob.download_ready && <p className="text-xs text-muted-foreground">{t('brandAnalysis.cta.rerunHint')}</p>}
              {pendingUpload && <p role="status" className="text-sm text-muted-foreground">{t('brandAnalysis.pendingUpload')}</p>}
              {isRunning && (
                <div role="status" className="space-y-3 border-t pt-5">
                  <div className="flex items-center justify-between gap-4 text-sm">
                    <span>{checkpoint ? t('brandAnalysis.processingAsins', { year: checkpoint[1], done: checkpoint[2], total: checkpoint[3] })
                      : selectedJob.status === 'pending' ? translateProgressStep(selectedJob.progress_step, t, t('progress.queued'))
                      : t(`brandAnalysis.status.${selectedJob.status}`)}</span>
                    <span className="font-mono tabular-nums">{selectedJob.progress_pct}%</span>
                  </div>
                  <Progress aria-label={t('brandAnalysis.progress.title')} value={selectedJob.progress_pct} className="h-1.5" />
                </div>
              )}
              {!isRunning && (waiting || errorText) && (
                <Alert variant={selectedJob.status === 'failed' ? 'destructive' : 'warning'}>
                  <AlertTriangle className="size-4" />
                  <AlertDescription className="break-words">
                    {errorText || t('brandAnalysis.upload.fallbackBanner')}
                  </AlertDescription>
                </Alert>
              )}
              {!isRunning && source === 'internal' && (waiting || selectedJob.status === 'failed') && (
                <div className="flex flex-wrap gap-3">
                  {reportAccount && (
                    <Button type="button" variant="outline" disabled={syncMutation.isPending || reportAccount.sync_status === 'syncing'}
                      className="h-auto whitespace-normal" onClick={() => syncMutation.mutate(reportAccount.id)}>
                      {t('brandAnalysis.action.syncAmazon')} · {reportAccount.account_name}
                    </Button>
                  )}
                  <Button type="button" variant="outline" onClick={() => {
                    setBrandName(selectedJob.brand_name)
                    setLanguage(selectedJob.language)
                    setMarketType('asin')
                    setAsinText(selectedJob.asin_list?.join('\n') ?? '')
                    setAccountChoice(selectedJob.account_id ?? 'none')
                    setShowHelium10(false)
                    openReport(null)
                  }}>{t('brandAnalysis.action.provideAsins')}</Button>
                  <Button variant="link" asChild><a href="/accounts">{t('brandAnalysis.action.checkConnection')}</a></Button>
                </div>
              )}
              {!isRunning && (partialMarket && Object.keys(partialMarket).length > 0 ? (
                <Alert variant="warning">
                  <AlertTriangle className="h-4 w-4" />
                  <AlertTitle>{t('brandAnalysis.helium10.partialTitle')}</AlertTitle>
                  <AlertDescription>
                    <p>{t('brandAnalysis.helium10.partialDetail')}</p>
                    <ul className="mt-3 space-y-1 tabular-nums">
                      {Object.entries(partialMarket).map(([year, counts]) => counts && (
                        <li key={year}>
                          <strong>{year}</strong>
                          {' · '}{t('brandAnalysis.helium10.marketCoverage', {
                            received: counts.received, expected: counts.expected,
                          })}
                          {prospect?.source?.scope === 'brand' && (
                            <> · {t('brandAnalysis.helium10.brandMatches', { matched: counts.matched })}</>
                          )}
                        </li>
                      ))}
                    </ul>
                  </AlertDescription>
                </Alert>

              ) : (
                <Tabs value={activeTab} onValueChange={value => setTab(value as typeof activeTab)} className="space-y-5">
                  <TabsList className="w-full gap-x-4 gap-y-1 rounded-none border-b bg-transparent p-0">
                    <TabsTrigger value="overview" className={tabTrigger}>{t('brandAnalysis.summary')}</TabsTrigger>
                    <TabsTrigger value="data" className={tabTrigger}>{t('brandAnalysis.data')}</TabsTrigger>
                    {source !== 'helium10' && <TabsTrigger value="files" className={tabTrigger}>{t('brandAnalysis.upload.title')}</TabsTrigger>}
                  </TabsList>
                  <ReportResults job={selectedJob} account={reportAccount} />
                  {source !== 'helium10' && (
                    <TabsContent value="files" forceMount hidden={activeTab !== 'files'} className="data-[state=inactive]:hidden">
                      <AnnualExports key={selectedJob.id} job={selectedJob} disabled={busy || selectedJobQuery.isError} files={files}
                        onSelect={files => setSelection({ id: selectedJob.id, files })}
                        onUploaded={(updated, remaining) => {
                          remember(updated)
                          if (updated.id !== selectedJob.id) openReport(updated.id, remaining)
                          else setSelection({ id: updated.id, files: remaining })
                        }} />
                    </TabsContent>
                  )}
                </Tabs>
              ))}
            </>
          )}
        </section>
      )}

      <section className="min-w-0 space-y-3">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <History className="size-4 text-muted-foreground" />
            <h2 className="font-semibold tracking-tight">{t('brandAnalysis.previousAnalyses')}</h2>
          </div>
          <Button type="button" variant="ghost" size="sm" className="gap-2 text-muted-foreground" disabled={jobsQuery.isFetching}
            aria-label={t('brandAnalysis.refreshHistory')} onClick={() => void jobsQuery.refetch()}>
            <RefreshCw className={cn('size-4', jobsQuery.isFetching && 'animate-spin')} />
            <span className="hidden sm:inline">{t('brandAnalysis.refreshHistory')}</span>
          </Button>
        </div>
        {jobsQuery.isError && <QueryError message={t('brandAnalysis.historyError')} retry={() => void jobsQuery.refetch()} />}
        {jobsQuery.isLoading ? (
          <Loader2 className="mx-auto size-5 animate-spin text-muted-foreground" />
        ) : history.length ? (
          <div className="overflow-hidden rounded-xl border bg-card [&_thead]:bg-muted/45 [&_td:first-child]:pl-4 [&_th:first-child]:pl-4 [&_td:last-child]:pr-4 [&_li>button]:min-w-0">
            <ReportTable rows={history} columns={historyColumns}
              rowKey={job => job.id}
              onRowOpen={job => { if (!busy) openReport(job.id) }}
              rowOpenLabel={job => t('brandAnalysis.history.openRow', { brand: job.brand_name })}
              isRowSelected={job => selectedJobId === job.id}
              actions={job => (
                <>
                  {job.download_ready && (
                    <Button variant="ghost" size="sm" className="h-9 gap-1.5 px-2"
                      disabled={downloadMutation.isPending}
                      onClick={() => downloadMutation.mutate({ id: job.id, filename: `${job.brand_name}_brand_analysis.pptx` })}
                      aria-label={t('brandAnalysis.history.downloadRow', { brand: job.brand_name })}>
                      <Download className="size-4" /> PPTX
                    </Button>
                  )}
                  {(job.status === 'failed' || job.status === 'cancelled') && (
                    <Button variant="ghost" size="icon" className="size-9"
                      disabled={busy || (selectedJobId === job.id && pendingUpload)}
                      onClick={() => {
                        openReport(job.id)
                        if (reportSource(job) !== 'manual' || job.source_years.length === 2) startMutation.mutate(job.id)
                      }}
                      aria-label={reportSource(job) === 'manual' && job.source_years.length < 2
                        ? t('brandAnalysis.upload.title') : t('brandAnalysis.history.restart')}>
                      <RefreshCw className="size-4" />
                    </Button>
                  )}
                  {!isJobInFlight(job) && <DeleteAnalysisButton
                    brand={job.brand_name}
                    pending={deleteMutation.isPending && deleteMutation.variables === job.id}
                    disabled={busy}
                    onConfirm={() => deleteMutation.mutate(job.id)}
                  />}
                </>
              )}
            />
          </div>
        ) : !jobsQuery.isError && (
          <p className="rounded-xl border py-9 text-center text-sm text-muted-foreground">{t('brandAnalysis.noJobsYet')}</p>
        )}
        {history.length === historyLimit && (
          <Button type="button" variant="outline" disabled={jobsQuery.isFetching}
            onClick={() => setHistoryLimit(limit => limit + 50)}>{t('brandAnalysis.more')}</Button>
        )}
      </section>
    </div>
  )
}

function DeleteAnalysisButton({
  brand,
  onConfirm,
  pending,
  disabled,
}: {
  brand: string
  onConfirm: () => void
  pending?: boolean
  disabled: boolean
}) {
  const { t } = useTranslation()
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button
          disabled={disabled || pending}
          variant="ghost"
          size="icon"
          className="h-8 w-8 text-muted-foreground hover:text-destructive"
          onClick={(event) => event.stopPropagation()}
          aria-label={t('brandAnalysis.action.delete')}
        >
          {pending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent onClick={(event) => event.stopPropagation()}>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('brandAnalysis.action.deleteConfirmTitle')}</AlertDialogTitle>
          <AlertDialogDescription>
            {t('brandAnalysis.action.deleteConfirmBody', { brand })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t('common.cancel')}</AlertDialogCancel>
          <AlertDialogAction
            onClick={onConfirm}
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
          >
            {t('brandAnalysis.action.delete')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

function CancelRunButton({
  brand,
  onConfirm,
  pending,
}: {
  brand: string
  onConfirm: () => void
  pending?: boolean
}) {
  const { t } = useTranslation()
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button type="button" variant="outline" className={ghostButton} disabled={pending}>
          {pending ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          ) : (
            <X className="mr-2 h-4 w-4" />
          )}
          {t('brandAnalysis.cta.cancel')}
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('brandAnalysis.action.cancelConfirmTitle')}</AlertDialogTitle>
          <AlertDialogDescription>
            {t('brandAnalysis.action.cancelConfirmBody', { brand })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t('brandAnalysis.action.cancelKeep')}</AlertDialogCancel>
          <AlertDialogAction
            onClick={onConfirm}
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
          >
            {t('brandAnalysis.action.cancel')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
