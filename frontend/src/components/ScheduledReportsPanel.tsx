import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Download, History, Loader2, Mail, Pencil, Play, Plus, Trash2 } from 'lucide-react'

import { useAuthStore } from '@/store/authStore'
import { accountsApi, reportsApi } from '@/services/api'
import type {
  AmazonAccount,
  ScheduledReport,
  ScheduledReportFormat,
  ScheduledReportFrequency,
  ScheduledReportParameters,
  ScheduledReportRun,
  ScheduledReportType,
} from '@/types'
import { downloadBlob, formatDate } from '@/lib/utils'
import { translateProgressStep } from '@/lib/progressSteps'
import { useTranslation } from '@/i18n'
import { apiErrorDetail } from '@/lib/apiError'
import { useToast } from '@/components/ui/use-toast'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { ConfirmDialog } from '@/components/catalog/ConfirmDialog'
import { QueryError } from '@/components/QueryError'
import { emailIssueDescriptions } from '@/lib/emailStatus'

type ScheduleConfig = {
  weekday?: number
  day_of_month?: number
  hour: number
  minute: number
}

type DeckScope = {
  account_ids: string[]
  brand?: string
  category?: string
  asins?: string[]
  competitor_asins?: string[]
  presentation_mode?: boolean
  language: 'en' | 'it'
}

type FormState = {
  name: string
  report_types: ScheduledReportType[]
  frequency: ScheduledReportFrequency
  format: ScheduledReportFormat
  timezone: string
  account_ids: string[]
  organizationWide: boolean
  recipientsText: string
  sendDeckByEmail: boolean
  parameters: ScheduledReportParameters & Partial<Omit<DeckScope, 'account_ids'>>
  schedule_config: ScheduleConfig
  is_enabled: boolean
}

const DEFAULT_PARAMETERS: ScheduledReportParameters = {
  group_by: 'day',
  low_stock_only: false,
  language: 'en',
  include_comparison: true,
}

const WEEKDAY_VALUES = [
  { value: '0', key: 'scheduledReports.monday' },
  { value: '1', key: 'scheduledReports.tuesday' },
  { value: '2', key: 'scheduledReports.wednesday' },
  { value: '3', key: 'scheduledReports.thursday' },
  { value: '4', key: 'scheduledReports.friday' },
  { value: '5', key: 'scheduledReports.saturday' },
  { value: '6', key: 'scheduledReports.sunday' },
]

function buildDefaultForm(timezone: string, language: 'it' | 'en', accountIds: string[]): FormState {
  return {
    name: '',
    report_types: ['sales', 'inventory'],
    frequency: 'weekly',
    format: 'excel',
    timezone,
    account_ids: accountIds,
    organizationWide: false,
    recipientsText: '',
    sendDeckByEmail: false,
    parameters: { ...DEFAULT_PARAMETERS, language },
    schedule_config: { weekday: 0, day_of_month: 1, hour: 9, minute: 0 },
    is_enabled: true,
  }
}

function buildFormFromSchedule(schedule: ScheduledReport): FormState {
  const config = schedule.schedule_config || {}
  return {
    name: schedule.name,
    report_types: schedule.report_types,
    frequency: schedule.frequency,
    format: schedule.format,
    timezone: schedule.timezone,
    account_ids: schedule.account_ids,
    organizationWide: !schedule.account_ids.length,
    recipientsText: schedule.recipients.join(', '),
    sendDeckByEmail: schedule.format === 'pptx' && schedule.recipients.length > 0,
    parameters: { ...DEFAULT_PARAMETERS, ...schedule.parameters },
    schedule_config: {
      weekday: typeof config.weekday === 'number' ? config.weekday : 0,
      day_of_month: typeof config.day_of_month === 'number' ? config.day_of_month : 1,
      hour: typeof config.hour === 'number' ? config.hour : 9,
      minute: typeof config.minute === 'number' ? config.minute : 0,
    },
    is_enabled: schedule.is_enabled,
  }
}

function parseRecipients(text: string) {
  return text
    .split(',')
    .map((email) => email.trim())
    .filter(Boolean)
}

function getTimezoneOptions(currentTimezone: string) {
  const fallback = ['UTC', 'Europe/Rome', 'Europe/London', 'America/New_York', 'America/Los_Angeles']
  const intlWithSupportedValuesOf = Intl as unknown as {
    supportedValuesOf?: (key: string) => string[]
  }
  const supported =
    typeof Intl !== 'undefined' && 'supportedValuesOf' in Intl
      ? intlWithSupportedValuesOf.supportedValuesOf?.('timeZone') || fallback
      : fallback
  return Array.from(new Set([currentTimezone, ...fallback, ...supported]))
}

const DISPLAY_TIMEZONE = 'Europe/Rome'

function formatTimestamp(value: string | null, locale: string) {
  if (!value) return '—'
  return new Date(value).toLocaleString(locale, { timeZone: DISPLAY_TIMEZONE })
}

type BadgeVariant = 'default' | 'secondary' | 'destructive' | 'outline'

// Generation/last-run status: only a real generation failure is destructive.
// A generated-but-undelivered run stays neutral/positive, never red.
function runBadgeVariant(status: string | null): BadgeVariant {
  if (status === 'delivered' || status === 'generated') return 'default'
  if (status === 'failed') return 'destructive'
  return 'secondary'
}

// Delivery status: "not configured" is an actionable amber-style note (outline),
// not a hard failure. Only a genuine send failure is destructive.
function deliveryBadgeVariant(status: string | null): BadgeVariant {
  if (status === 'sent' || status === 'delivered') return 'default'
  if (status === 'failed') return 'destructive'
  if (status === 'not_configured') return 'outline'
  return 'secondary'
}

export function ScheduledReportsPanel({ deck, accountIds, reportLanguage }: { deck?: DeckScope; accountIds: string[]; reportLanguage: 'it' | 'en' }) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const locale = language === 'it' ? 'it-IT' : 'en-US'
  const { toast } = useToast()
  const queryClient = useQueryClient()
  const organization = useAuthStore((state) => state.organization)
  const defaultTimezone = organization?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

  const [dialogOpen, setDialogOpen] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [editingSchedule, setEditingSchedule] = useState<ScheduledReport | null>(null)
  const [historySchedule, setHistorySchedule] = useState<ScheduledReport | null>(null)
  const [scheduleToDelete, setScheduleToDelete] = useState<ScheduledReport | null>(null)
  const [formState, setFormState] = useState<FormState>(() => buildDefaultForm(defaultTimezone, reportLanguage, accountIds))
  const isDeck = formState.format === 'pptx'
  const downloadOnly = isDeck && !formState.sendDeckByEmail

  const timezoneOptions = useMemo(() => getTimezoneOptions(formState.timezone), [formState.timezone])

  const { data: schedules = [], isLoading } = useQuery<ScheduledReport[]>({
    queryKey: ['scheduled-reports'],
    queryFn: () => reportsApi.listSchedules(),
  })

  const { data: emailStatus, isError: emailStatusError, refetch: retryEmailStatus } = useQuery({
    queryKey: ['reports-email-status'],
    queryFn: () => reportsApi.getEmailStatus(),
  })
  const schedulerActive = emailStatusError ? undefined : emailStatus?.worker_available
  const warnings: string[] = []
  const usesEmail = dialogOpen ? !downloadOnly : schedules.length === 0 ||
    schedules.some((schedule) => schedule.format !== 'pptx' || schedule.recipients.length > 0)
  if (usesEmail && emailStatus && (!emailStatus.email_configured || emailStatus.sender_verified !== true || emailStatus.email_issue)) {
    warnings.push(...emailIssueDescriptions(t, emailStatus, emailStatus.email_status_message, !emailStatus.email_configured))
  }
  if (schedulerActive === false) warnings.push(t('scheduledReports.workerNotAvailable'))

  const { data: accounts = [] } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  const selectedAccounts = formState.account_ids.map(id => accounts.find(account => account.id === id))
  const allAccounts = !isDeck && formState.organizationWide
  const scopeReady = accounts.length > 0 && (allAccounts ||
    (selectedAccounts.length > 0 && selectedAccounts.every(Boolean)))
  const accountSummary = allAccounts
    ? (it ? 'Tutti gli account, inclusi quelli futuri' : 'All accounts, including future accounts')
    : selectedAccounts.map(account => account
      ? account.account_name + ' (' + account.marketplace_country + ')'
      : t('comparison.valueNotAvailable')).join(', ')
  const { data: runs = [], isLoading: runsLoading } = useQuery<ScheduledReportRun[]>({
    queryKey: ['scheduled-report-runs', historySchedule?.id],
    queryFn: () => reportsApi.listScheduleRuns(historySchedule!.id),
    enabled: historyOpen && !!historySchedule?.id,
    refetchInterval: (query) => query.state.data?.some((run) =>
      run.status === 'pending' || run.status === 'processing' ||
      (run.status === 'generated' && ['pending', 'processing'].includes(run.delivery_status)),
    ) ? 5000 : false,
  })

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ['scheduled-reports'] })
    await queryClient.invalidateQueries({ queryKey: ['scheduled-report-runs'] })
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      if (!scopeReady) throw new Error(t('quarterlyReport.accountsHint'))
      const recipients = downloadOnly ? [] : parseRecipients(formState.recipientsText)
      const payload = {
        name: formState.name.trim(),
        report_types: formState.report_types,
        frequency: formState.frequency,
        format: formState.format,
        timezone: formState.timezone,
        account_ids: allAccounts ? [] : formState.account_ids,
        recipients,
        parameters: isDeck ? {
          ...formState.parameters,
          brand: formState.parameters.brand?.trim() || undefined,
          category: formState.parameters.category?.trim() || undefined,
          asins: formState.parameters.asins?.filter(Boolean),
          competitor_asins: formState.parameters.competitor_asins?.filter(Boolean),
        } : formState.parameters,
        schedule_config:
          formState.frequency === 'weekly'
            ? {
                weekday: formState.schedule_config.weekday ?? 0,
                hour: formState.schedule_config.hour,
                minute: formState.schedule_config.minute,
              }
            : formState.frequency === 'quarterly'
              ? {
                  hour: formState.schedule_config.hour,
                  minute: formState.schedule_config.minute,
                }
              : {
                  day_of_month: formState.schedule_config.day_of_month ?? 1,
                  hour: formState.schedule_config.hour,
                  minute: formState.schedule_config.minute,
                },
        is_enabled: formState.is_enabled,
      }
      if (editingSchedule) {
        return reportsApi.updateSchedule(editingSchedule.id, payload)
      }
      return reportsApi.createSchedule(payload)
    },
    onSuccess: async () => {
      await invalidate()
      setDialogOpen(false)
      toast({ title: t('scheduledReports.saved') })
    },
    onError: (error) => {
      toast({
        variant: 'destructive',
        title: t('scheduledReports.saveFailed'),
        description: apiErrorDetail(error, t) ?? t('scheduledReports.saveFailedDesc'),
      })
    },
  })

  const toggleMutation = useMutation({
    mutationFn: ({ scheduleId, enabled }: { scheduleId: string; enabled: boolean }) =>
      reportsApi.toggleSchedule(scheduleId, enabled),
    onSuccess: invalidate,
    onError: () => toast({ variant: 'destructive', title: t('scheduledReports.toggleFailed') }),
  })

  const runNowMutation = useMutation({
    mutationFn: (scheduleId: string) => reportsApi.runScheduleNow(scheduleId),
    onSuccess: async () => {
      await invalidate()
      toast({ title: t('scheduledReports.runQueued') })
    },
    onError: () => toast({ variant: 'destructive', title: t('scheduledReports.runFailed') }),
  })

  const deleteMutation = useMutation({
    mutationFn: (scheduleId: string) => reportsApi.deleteSchedule(scheduleId),
    onSuccess: async () => {
      await invalidate()
      setScheduleToDelete(null)
      toast({ title: t('scheduledReports.deleted') })
    },
    onError: () => toast({ variant: 'destructive', title: t('scheduledReports.deleteFailed') }),
  })

  const downloadMutation = useMutation({
    mutationFn: async (run: ScheduledReportRun) => {
      const blob = await reportsApi.downloadScheduleRun(run.id)
      return { blob, filename: run.artifact_filename || `scheduled-report-${run.id}` }
    },
    onSuccess: ({ blob, filename }) => downloadBlob(blob, filename),
    onError: () => toast({ variant: 'destructive', title: t('scheduledReports.downloadFailed') }),
  })

  const openCreateDialog = () => {
    setEditingSchedule(null)
    setFormState(buildDefaultForm(defaultTimezone, reportLanguage, accountIds))
    setDialogOpen(true)
  }

  const createDeck = () => {
    if (!deck) return
    const { account_ids, ...params } = deck
    setEditingSchedule(null)
    setFormState({
      ...buildDefaultForm(defaultTimezone, reportLanguage, accountIds), account_ids, frequency: 'monthly', format: 'pptx',
      report_types: ['quarterly_review'], parameters: { ...DEFAULT_PARAMETERS, ...params },
    })
    setDialogOpen(true)
  }

  const openEditDialog = (schedule: ScheduledReport) => {
    setEditingSchedule(schedule)
    setFormState(buildFormFromSchedule(schedule))
    setDialogOpen(true)
  }

  const setFrequency = (frequency: ScheduledReportFrequency) => {
    setFormState((current) => {
      if (frequency !== 'quarterly' || current.format === 'pptx') return { ...current, frequency }
      return { ...current, frequency, format: 'pptx', organizationWide: false, report_types: ['quarterly_review'],
        parameters: { ...DEFAULT_PARAMETERS, language: current.parameters.language }, sendDeckByEmail: false }
    })
  }

  const toggleReportType = (reportType: ScheduledReportType) => {
    setFormState((current) => {
      const exists = current.report_types.includes(reportType)
      return {
        ...current,
        report_types: exists
          ? current.report_types.filter((value) => value !== reportType)
          : [...current.report_types, reportType],
      }
    })
  }

  return (
    <>
      <Card>
        <CardHeader className="flex flex-col flex-wrap gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>{t('scheduledReports.title')}</CardTitle>
            <CardDescription>{t('scheduledReports.subtitle')}</CardDescription>
          </div>
          {deck && <Button onClick={createDeck} disabled={!deck.account_ids.length}>
            {it ? 'Programma questo PowerPoint' : 'Schedule this PowerPoint'}
          </Button>}
          <Button variant="outline" onClick={openCreateDialog}>
            <Plus className="mr-2 h-4 w-4" />
            {t('scheduledReports.new')}
          </Button>
        </CardHeader>
        <CardContent>
          {emailStatusError ? (
            <QueryError message={t('scheduledReports.statusUnavailable')} retry={retryEmailStatus} />
          ) : warnings.length > 0 ? (
            <div className="mb-4 space-y-2">
              {warnings.map(message => (
                <div key={message} role="status" className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>{message}</span>
                </div>
              ))}
            </div>
          ) : null}
          {isLoading ? (
            <div className="flex h-28 items-center justify-center">
              <Loader2 className="h-7 w-7 animate-spin text-primary" />
            </div>
          ) : schedules.length === 0 ? (
            <div className="rounded-lg border border-dashed p-6 text-sm text-muted-foreground">
              {t('scheduledReports.empty')}
            </div>
          ) : (
            <div className="space-y-3">
              {schedules.map((schedule) => (
                <div key={schedule.id} className="rounded-lg border p-4">
                  <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
                    <div className="space-y-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="font-semibold">{schedule.name}</h3>
                        <Badge variant={runBadgeVariant(schedule.last_run_status)}>
                          {schedule.last_run_status
                            ? t(`scheduledReports.lastStatus.${schedule.last_run_status}`)
                            : t('scheduledReports.notRunYet')}
                        </Badge>
                        <Badge variant="secondary">
                          {schedule.format.toUpperCase()}
                        </Badge>
                        <Badge variant="secondary">{t(`scheduledReports.${schedule.frequency}`)}</Badge>
                      </div>
                      <p className="text-sm text-muted-foreground">
                        {schedule.report_types
                          .map((rt) => rt === 'quarterly_review'
                            ? (it ? 'Report cliente' : 'Client report')
                            : t(`googleSheets.dataType.${rt}`))
                          .join(', ')}{' '}
                        · {schedule.format === 'pptx' && schedule.recipients.length === 0
                          ? t('scheduledReports.delivery.download_only')
                          : `${schedule.recipients.length} ${t('scheduledReports.recipients')}`}
                      </p>
                      <div className="grid gap-1 text-sm text-muted-foreground sm:grid-cols-2">
                        <span>
                          {t('scheduledReports.nextRun')}:{' '}
                          {!schedule.is_enabled || schedulerActive === false
                            ? t('scheduledReports.notScheduled')
                            : schedulerActive === true
                              ? formatTimestamp(schedule.next_run_at, locale)
                              : t('comparison.valueNotAvailable')}
                        </span>
                        <span>{t('scheduledReports.lastRun')}: {formatTimestamp(schedule.last_run_at, locale)}</span>
                        <span>{t('scheduledReports.accountsCount', { n: schedule.account_ids.length || accounts.length })}</span>
                      </div>
                      <p className="text-xs text-muted-foreground">
                        {t('scheduledReports.timesNote', { tz: DISPLAY_TIMEZONE })}
                      </p>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <div className="flex items-center gap-2 rounded-md border px-3 py-2">
                        <Switch
                          checked={schedule.is_enabled}
                          onCheckedChange={(checked) =>
                            toggleMutation.mutate({ scheduleId: schedule.id, enabled: checked })
                          }
                        />
                        <span className="text-sm">
                          {schedule.is_enabled ? t('scheduledReports.enabled') : t('scheduledReports.disabled')}
                        </span>
                      </div>
                      <Button variant="outline" size="sm" onClick={() => runNowMutation.mutate(schedule.id)}>
                        <Play className="mr-2 h-4 w-4" />
                        {t('scheduledReports.runNow')}
                      </Button>
                      <Button variant="outline" size="sm" onClick={() => openEditDialog(schedule)}>
                        <Pencil className="mr-2 h-4 w-4" />
                        {t('common.edit')}
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => {
                          setHistorySchedule(schedule)
                          setHistoryOpen(true)
                        }}
                      >
                        <History className="mr-2 h-4 w-4" />
                        {t('scheduledReports.history')}
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        className="text-destructive hover:text-destructive"
                        onClick={() => setScheduleToDelete(schedule)}
                      >
                        <Trash2 className="mr-2 h-4 w-4" />
                        {t('scheduledReports.delete')}
                      </Button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-[760px]">
          <DialogHeader>
            <DialogTitle>
              {editingSchedule ? t('scheduledReports.editTitle') : t('scheduledReports.createTitle')}
            </DialogTitle>
            <DialogDescription>{t('scheduledReports.formSubtitle')}</DialogDescription>
          </DialogHeader>

          <div className="grid gap-5 py-1">
            <div className="grid gap-2">
              <Label htmlFor="scheduled-report-name">{t('scheduledReports.name')}</Label>
              <Input
                id="scheduled-report-name"
                value={formState.name}
                onChange={(event) => setFormState((current) => ({ ...current, name: event.target.value }))}
                placeholder={t('scheduledReports.namePlaceholder')}
              />
            </div>

            <div className="grid gap-3 md:grid-cols-2">
              <div className="grid gap-2">
                <Label>{t('scheduledReports.frequency')}</Label>
                <Select
                  value={formState.frequency}
                  onValueChange={(value: ScheduledReportFrequency) => setFrequency(value)}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="weekly">{t('scheduledReports.weekly')}</SelectItem>
                    <SelectItem value="monthly">{t('scheduledReports.monthly')}</SelectItem>
                    <SelectItem value="quarterly">{t('scheduledReports.quarterly')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              {formState.frequency === 'quarterly' ? (
                <div className="grid gap-2">
                  <Label>{t('scheduledReports.format')}</Label>
                  <div className="flex h-10 items-center rounded-md border px-3 text-sm text-muted-foreground">
                    PPTX
                  </div>
                </div>
              ) : (
              <div className="grid gap-2">
                <Label>{t('scheduledReports.format')}</Label>
                <Select
                  value={formState.format}
                  onValueChange={(value: ScheduledReportFormat) =>
                    setFormState((current) => ({
                      ...current, format: value, organizationWide: value === 'pptx' ? false : current.organizationWide,
                      report_types: value === 'pptx' ? ['quarterly_review'] : current.format === 'pptx' ? ['sales', 'inventory'] : current.report_types,
                      parameters: value === 'pptx' || current.format === 'pptx'
                        ? { ...DEFAULT_PARAMETERS, language: current.parameters.language } : current.parameters,
                      sendDeckByEmail: false,
                    }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="excel">Excel</SelectItem>
                    <SelectItem value="pdf">PDF</SelectItem>
                    <SelectItem value="pptx">PowerPoint</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              )}
            </div>

            {isDeck ? (
              <div className="grid gap-2">
                <Label>{t('scheduledReports.reportTypes')}</Label>
                <div className="rounded-lg border p-3 text-sm">
                  <div className="font-medium">PowerPoint · {formState.frequency === 'quarterly'
                    ? (it ? 'Trimestre precedente' : 'Previous quarter') : formState.frequency === 'monthly'
                    ? (it ? 'Mese precedente' : 'Previous month') : (it ? 'Ultimi 7 giorni conclusi' : 'Last 7 complete days')}</div>
                  <div className="grid gap-3 pt-3 sm:grid-cols-2">
                    {(['brand', 'category'] as const).map(key => (
                      <label key={key}>{t(`quarterlyReport.${key}`)}
                        <Input value={formState.parameters[key] ?? ''} onChange={(e) => setFormState({
                          ...formState, parameters: { ...formState.parameters, [key]: e.target.value || undefined }
                        })} />
                      </label>
                    ))}
                    {(['asins', 'competitor_asins'] as const).map(key => (
                      <label key={key}>{key === 'asins' ? 'ASIN' : it ? 'ASIN concorrenti' : 'Competitor ASINs'}
                        <Input value={formState.parameters[key]?.join(',') ?? ''} onChange={(e) => setFormState({
                          ...formState, parameters: { ...formState.parameters, [key]: e.target.value.toUpperCase().split(/[\s,;]+/) }
                        })} />
                      </label>
                    ))}
                    <label className="flex items-center gap-2">
                      <Switch checked={Boolean(formState.parameters.presentation_mode)} onCheckedChange={(checked) => setFormState({
                        ...formState, parameters: { ...formState.parameters, presentation_mode: checked }
                      })} />
                      {t('quarterlyReport.presentationMode')}
                    </label>
                  </div>
                </div>
              </div>
            ) : (
            <div className="grid gap-2">
              <Label>{t('scheduledReports.reportTypes')}</Label>
              <div className="grid gap-2 rounded-lg border p-3 sm:grid-cols-3">
                {(['sales', 'inventory', 'advertising'] as ScheduledReportType[]).map((reportType) => (
                  <label key={reportType} className="flex items-center gap-2 text-sm">
                    <Checkbox
                      checked={formState.report_types.includes(reportType)}
                      onCheckedChange={() => toggleReportType(reportType)}
                    />
                    <span>{t(`reports.${reportType}`)}</span>
                  </label>
                ))}
              </div>
            </div>
            )}

            <div className="grid gap-3 md:grid-cols-2">
              {formState.frequency === 'quarterly' ? (
                <div className="grid gap-2">
                  <Label>{t('scheduledReports.runsOn')}</Label>
                  <div className="flex h-10 items-center rounded-md border px-3 text-sm text-muted-foreground">
                    {t('scheduledReports.firstDayOfQuarter')}
                  </div>
                </div>
              ) : formState.frequency === 'weekly' ? (
                <div className="grid gap-2">
                  <Label>{t('scheduledReports.weekday')}</Label>
                  <Select
                    value={String(formState.schedule_config.weekday ?? 0)}
                    onValueChange={(value) =>
                      setFormState((current) => ({
                        ...current,
                        schedule_config: { ...current.schedule_config, weekday: Number(value) },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {WEEKDAY_VALUES.map((option) => (
                        <SelectItem key={option.value} value={option.value}>
                          {t(option.key)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              ) : (
                <div className="grid gap-2">
                  <Label>{t('scheduledReports.dayOfMonth')}</Label>
                  <Input
                    type="number"
                    min={1}
                    max={31}
                    value={formState.schedule_config.day_of_month ?? 1}
                    onChange={(event) =>
                      setFormState((current) => ({
                        ...current,
                        schedule_config: {
                          ...current.schedule_config,
                          day_of_month: Math.max(1, Math.min(31, Number(event.target.value) || 1)),
                        },
                      }))
                    }
                  />
                </div>
              )}

              <div className="grid gap-2">
                <Label htmlFor="scheduled-report-time">{t('scheduledReports.time')}</Label>
                <Input
                  id="scheduled-report-time"
                  type="time"
                  value={`${String(formState.schedule_config.hour).padStart(2, '0')}:${String(formState.schedule_config.minute).padStart(2, '0')}`}
                  onChange={(event) => {
                    if (!event.target.value) return
                    const [hour, minute] = event.target.value.split(':').map(Number)
                    setFormState((current) => ({
                      ...current,
                      schedule_config: { ...current.schedule_config, hour, minute },
                    }))
                  }}
                />
              </div>
            </div>

            <div className="grid gap-2">
              <Label htmlFor="scheduled-report-timezone">{t('scheduledReports.timezone')}</Label>
              <Select
                value={formState.timezone}
                onValueChange={(value) => setFormState((current) => ({ ...current, timezone: value }))}
              >
                <SelectTrigger id="scheduled-report-timezone">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {timezoneOptions.map((timezone) => (
                    <SelectItem key={timezone} value={timezone}>
                      {timezone}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="grid gap-2">
              <Label>{t('scheduledReports.accounts')}</Label>
              {!isDeck && <label className="flex items-center gap-2 text-sm font-medium">
                <Checkbox checked={allAccounts} onCheckedChange={checked => setFormState(current => ({
                  ...current, organizationWide: checked === true,
                }))} />
                {it ? 'Includi tutti gli account dell’organizzazione, anche quelli futuri' : 'Include all organization accounts, including future accounts'}
              </label>}
              <div className="grid max-h-44 gap-2 overflow-y-auto rounded-lg border p-3 sm:grid-cols-2">
                {accounts.map((account) => (
                  <label key={account.id} className="flex items-center gap-2 text-sm">
                    <Checkbox
                      checked={allAccounts || formState.account_ids.includes(account.id)}
                      disabled={allAccounts}
                      onCheckedChange={() =>
                        setFormState((current) => ({
                          ...current,
                          account_ids: current.account_ids.includes(account.id)
                            ? current.account_ids.filter((id) => id !== account.id)
                            : [...current.account_ids, account.id],
                        }))
                      }
                    />
                    <span>{account.account_name} ({account.marketplace_country})</span>
                  </label>
                ))}
              </div>
              {!scopeReady && <p role="status" className="text-xs text-muted-foreground">{t(isDeck ? 'quarterlyReport.accountsHint' : 'scheduledReports.accountsHint')}</p>}
            </div>

            <div className="grid gap-2">
              {isDeck && (
                <div className="flex items-center justify-between gap-3 rounded-md border p-3">
                  <div className="space-y-1">
                    <Label htmlFor="send-quarterly-email">{t('scheduledReports.emailDeck')}</Label>
                    <p className="text-sm text-muted-foreground">{t('scheduledReports.downloadHint')}</p>
                  </div>
                  <Switch
                    id="send-quarterly-email"
                    checked={formState.sendDeckByEmail}
                    onCheckedChange={(checked) => setFormState((current) => ({ ...current, sendDeckByEmail: checked }))}
                  />
                </div>
              )}
              {!downloadOnly && (
                <>
                  <Label htmlFor="scheduled-report-recipients">{t('scheduledReports.recipientsLabel')}</Label>
                  <Input
                    id="scheduled-report-recipients"
                    value={formState.recipientsText}
                    onChange={(event) => setFormState((current) => ({ ...current, recipientsText: event.target.value }))}
                    placeholder="alice@example.com, bob@example.com"
                  />
                </>
              )}
            </div>

            <div className="grid gap-3 rounded-lg border p-4">
              <div className="grid gap-3 md:grid-cols-2">
                <div className="grid gap-2">
                  <Label>{t('scheduledReports.language')}</Label>
                  <Select
                    value={formState.parameters.language}
                    onValueChange={(value: 'en' | 'it') =>
                      setFormState((current) => ({
                        ...current,
                        parameters: { ...current.parameters, language: value },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="en">English</SelectItem>
                      <SelectItem value="it">Italiano</SelectItem>
                    </SelectContent>
                  </Select>
                </div>

                {!isDeck ? (
                <div className="grid gap-2">
                  <Label>{t('scheduledReports.groupBy')}</Label>
                  <Select
                    value={formState.parameters.group_by}
                    onValueChange={(value: 'day' | 'week' | 'month') =>
                      setFormState((current) => ({
                        ...current,
                        parameters: { ...current.parameters, group_by: value },
                      }))
                    }
                    disabled={!formState.report_types.includes('sales')}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="day">{t('scheduledReports.groupByDay')}</SelectItem>
                      <SelectItem value="week">{t('scheduledReports.groupByWeek')}</SelectItem>
                      <SelectItem value="month">{t('scheduledReports.groupByMonth')}</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                ) : null}
              </div>

              {!isDeck ? (
              <>
              <label className="flex items-center justify-between gap-3 rounded-md border p-3 text-sm">
                <div>
                  <div className="font-medium">{t('scheduledReports.includeComparison')}</div>
                  <div className="text-muted-foreground">{t('scheduledReports.includeComparisonDesc')}</div>
                </div>
                <Switch
                  checked={formState.parameters.include_comparison}
                  onCheckedChange={(checked) =>
                    setFormState((current) => ({
                      ...current,
                      parameters: { ...current.parameters, include_comparison: checked },
                    }))
                  }
                />
              </label>

              <label className="flex items-center justify-between gap-3 rounded-md border p-3 text-sm">
                <div>
                  <div className="font-medium">{t('scheduledReports.lowStockOnly')}</div>
                  <div className="text-muted-foreground">{t('scheduledReports.lowStockOnlyDesc')}</div>
                </div>
                <Switch
                  checked={formState.parameters.low_stock_only}
                  disabled={!formState.report_types.includes('inventory')}
                  onCheckedChange={(checked) =>
                    setFormState((current) => ({
                      ...current,
                      parameters: { ...current.parameters, low_stock_only: checked },
                    }))
                  }
                />
              </label>
              </>
              ) : null}
            </div>
          </div>

          <div role="status" className="space-y-1 break-words rounded-md bg-muted p-3 text-sm">
            {accountSummary && <p className="font-medium">{accountSummary}</p>}
            <p>{formState.parameters.language === 'it' ? 'Italiano' : 'English'} · {String(formState.schedule_config.hour).padStart(2, '0')}:{String(formState.schedule_config.minute).padStart(2, '0')} · {formState.timezone}</p>
            {!downloadOnly && (emailStatusError || warnings.length > 0) &&
              <p className="text-amber-800 dark:text-amber-300">{emailStatusError ? t('scheduledReports.statusUnavailable') : warnings.join(' ')}</p>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)}>
              {t('common.cancel')}
            </Button>
            <Button
              onClick={() => saveMutation.mutate()}
              disabled={saveMutation.isPending || !formState.name.trim() || formState.report_types.length === 0 ||
                !scopeReady ||
                (!downloadOnly && parseRecipients(formState.recipientsText).length === 0)}
            >
              {saveMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
              {editingSchedule ? t('common.save') : t('scheduledReports.create')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-[760px]">
          <DialogHeader>
            <DialogTitle>{historySchedule?.name}</DialogTitle>
            <DialogDescription>
              {t('scheduledReports.historySubtitle')} · {t('scheduledReports.timesNote', { tz: DISPLAY_TIMEZONE })}
            </DialogDescription>
          </DialogHeader>
          {runsLoading ? (
            <div className="flex h-24 items-center justify-center">
              <Loader2 className="h-7 w-7 animate-spin text-primary" />
            </div>
          ) : runs.length === 0 ? (
            <div className="rounded-lg border border-dashed p-5 text-sm text-muted-foreground">
              {t('scheduledReports.noHistory')}
            </div>
          ) : (
            <div className="space-y-3">
              {runs.map((run) => (
                <div key={run.id} className="rounded-lg border p-4">
                  <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={runBadgeVariant(run.status)}>
                          {t(`scheduledReports.status.${run.status}`)}
                        </Badge>
                        <Badge variant={deliveryBadgeVariant(run.delivery_status)}>
                          {t('scheduledReports.delivery.label')}: {t(`scheduledReports.delivery.${run.delivery_status}`)}
                        </Badge>
                        <span className="text-sm text-muted-foreground">{formatTimestamp(run.triggered_at, locale)}</span>
                      </div>
                      <p className="text-sm text-muted-foreground">
                        {formatDate(run.period_start)} - {formatDate(run.period_end)}
                      </p>
                      {run.recipients.length > 0 && (
                        <p className="text-sm text-muted-foreground">
                          <Mail className="mr-1 inline h-4 w-4" />
                          {run.recipients.join(', ')}
                        </p>
                      )}
                      {run.error_message ? (
                        <p
                          className={
                            run.status === 'failed'
                              ? 'text-sm text-destructive'
                              : 'text-sm text-amber-600 dark:text-amber-500'
                          }
                        >
                          {run.error_message}
                        </p>
                      ) : (
                        <p className="text-sm text-muted-foreground">{translateProgressStep(run.progress_step, t)}</p>
                      )}
                    </div>
                    {run.download_ready ? (
                      <Button variant="outline" size="sm" onClick={() => downloadMutation.mutate(run)}>
                        <Download className="mr-2 h-4 w-4" />
                        {t('scheduledReports.download')}
                      </Button>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={!!scheduleToDelete}
        onOpenChange={(open) => {
          if (!open) setScheduleToDelete(null)
        }}
        title={t('scheduledReports.deleteTitle')}
        description={t('scheduledReports.deleteConfirm', { name: scheduleToDelete?.name ?? '' })}
        confirmLabel={t('scheduledReports.delete')}
        cancelLabel={t('common.cancel')}
        destructive
        onConfirm={() => {
          if (scheduleToDelete) deleteMutation.mutate(scheduleToDelete.id)
        }}
      />
    </>
  )
}
