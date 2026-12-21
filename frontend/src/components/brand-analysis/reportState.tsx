import { useTranslation } from '@/i18n'
import { apiErrorDetail } from '@/lib/apiError'
import type { BrandAnalysisJob, BrandAnalysisListItem, BrandAnalysisStatus } from '@/types'
import { cn } from '@/lib/utils'
import { Loader2 } from 'lucide-react'

export const inkButton = 'min-h-10 h-auto gap-2 rounded-lg bg-foreground px-4 text-background hover:bg-foreground/85'
export const ghostButton = 'min-h-10 h-auto gap-2 rounded-lg'
export const eyebrow = 'text-xs font-medium text-muted-foreground'
export const tabTrigger = 'rounded-none border-b-2 border-transparent bg-transparent px-1 pb-3 pt-2 data-[state=active]:border-primary data-[state=active]:bg-transparent data-[state=active]:text-primary data-[state=active]:shadow-none'

export type DataSource = 'internal' | 'manual' | 'helium10'

const runningStatuses: BrandAnalysisStatus[] = [
  'pending',
  'capability_checking',
  'preflight_checking',
  'internal_sync_requested',
  'syncing_internal_data',
  'internal_sync_completed',
  'internal_sync_failed',
  'collecting_source_data',
  'enriching_catalog',
  'generating_metrics',
  'generating_narrative',
  'analyzing',
  'generating_pptx',
  'configuring_market',
  'waiting_for_ready',
  'exporting_2025',
  'exporting_2024',
  'cancelling',
]

// The backend leaves a job "pending" both when nobody has started it yet
// (just created, or exports just uploaded) and once /start has queued it.
// Only the queued one is in flight: the others wait for the user to press
// Avvia, so they must not hide or disable that button.
const pendingWaitingSteps = new Set(['waiting for source data', 'waiting for processing'])

export function isJobInFlight(job: Pick<BrandAnalysisListItem, 'status' | 'progress_step'> | undefined): boolean {
  if (!job) return false
  if (job.status === 'pending' && pendingWaitingSteps.has((job.progress_step || '').trim().toLowerCase())) {
    return false
  }
  return runningStatuses.includes(job.status)
}

type StatusGroup =
  | 'preparing'
  | 'analyzing'
  | 'generatingDeck'
  | 'completed'
  | 'completed_with_limitations'
  | 'needs_upload'
  | 'failed'
  | 'cancelling'
  | 'cancelled'

const statusGroupOf: Record<BrandAnalysisStatus, StatusGroup> = {
  pending: 'preparing',
  capability_checking: 'preparing',
  preflight_checking: 'preparing',
  internal_sync_requested: 'preparing',
  syncing_internal_data: 'preparing',
  internal_sync_completed: 'preparing',
  collecting_source_data: 'preparing',
  configuring_market: 'preparing',
  waiting_for_ready: 'preparing',
  enriching_catalog: 'analyzing',
  generating_metrics: 'analyzing',
  generating_narrative: 'generatingDeck',
  analyzing: 'generatingDeck',
  generating_pptx: 'generatingDeck',
  exporting_2024: 'generatingDeck',
  exporting_2025: 'generatingDeck',
  completed: 'completed',
  completed_with_limitations: 'completed_with_limitations',
  waiting_for_user_action: 'needs_upload',
  cancelling: 'cancelling',
  cancelled: 'cancelled',
  internal_sync_failed: 'preparing',
  failed: 'failed',
}

const statusGroupLabelKey: Record<StatusGroup, string> = {
  preparing: 'brandAnalysis.statusGroup.preparing',
  analyzing: 'brandAnalysis.status.analyzing',
  generatingDeck: 'brandAnalysis.statusGroup.generatingDeck',
  completed: 'brandAnalysis.status.completed',
  completed_with_limitations: 'brandAnalysis.status.completed_with_limitations',
  needs_upload: 'brandAnalysis.status.waiting_for_user_action',
  failed: 'brandAnalysis.status.failed',
  cancelling: 'brandAnalysis.status.cancelling',
  cancelled: 'brandAnalysis.status.cancelled',
}

const statusGroupTone: Record<StatusGroup, { dot: string; text: string }> = {
  preparing: { dot: 'bg-sky-500', text: 'text-sky-700 dark:text-sky-300' },
  analyzing: { dot: 'bg-sky-500', text: 'text-sky-700 dark:text-sky-300' },
  generatingDeck: { dot: 'bg-sky-500', text: 'text-sky-700 dark:text-sky-300' },
  completed: { dot: 'bg-emerald-500', text: 'text-emerald-700 dark:text-emerald-400' },
  completed_with_limitations: { dot: 'bg-amber-500', text: 'text-amber-700 dark:text-amber-400' },
  needs_upload: { dot: 'bg-amber-500', text: 'text-amber-700 dark:text-amber-400' },
  failed: { dot: 'bg-rose-500', text: 'text-rose-700 dark:text-rose-400' },
  cancelling: { dot: 'bg-muted-foreground', text: 'text-muted-foreground' },
  cancelled: { dot: 'bg-muted-foreground/50', text: 'text-muted-foreground' },
}


export function reportSource(job: BrandAnalysisJob | BrandAnalysisListItem): DataSource {
  if (job.mode === 'helium10_mt360') return 'helium10'
  if ('source_files' in job ? job.source_files.length : job.source_years.length) return 'manual'
  return job.mode === 'internal' || job.mode === 'amazon_sp_api' ? 'internal' : 'manual'
}

export function getErrorMessage(error: unknown, t: ReturnType<typeof useTranslation>['t']): string {
  const localized = apiErrorDetail(error, t)
  if (localized) return localized
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string') {
    if (detail.startsWith('Could not read the workbook')) return t('brandAnalysis.upload.workbook')
    if (detail.startsWith('missing required ')) return t('brandAnalysis.upload.columns')
    if (detail === 'Source file is empty' || detail.includes('does not contain any valid ASIN rows')) {
      return t('brandAnalysis.upload.empty')
    }
    const revenue = detail.match(/^Missing or invalid revenue for ASIN (.+?)\. Enter/)
    if (revenue) return t('brandAnalysis.upload.revenue', { asin: revenue[1] })
    return detail
  }
  if (Array.isArray(detail)) {
    const messages = detail.map(item => item?.msg).filter(msg => typeof msg === 'string')
    if (messages.length) return messages.join(' · ')
  }
  return t('brandAnalysis.requestFailed')
}

export function StatusLabel({ job }: { job: BrandAnalysisJob | BrandAnalysisListItem }) {
  const { t } = useTranslation()
  const running = isJobInFlight(job)
  const draft = job.status === 'pending' && !running
  const group = statusGroupOf[job.status]
  const tone = statusGroupTone[group] || statusGroupTone.cancelled
  return (
    <span className={cn('inline-flex items-center gap-2 text-xs font-medium', draft ? 'text-muted-foreground' : tone.text)}>
      {running ? <Loader2 className="size-3.5 shrink-0 animate-spin" /> :
        <span aria-hidden className={cn('size-1.5 shrink-0 rounded-full', draft ? 'bg-muted-foreground' : tone.dot)} />}
      {draft ? t('brandAnalysis.draft') : group ? t(statusGroupLabelKey[group]) : job.status}
    </span>
  )
}
