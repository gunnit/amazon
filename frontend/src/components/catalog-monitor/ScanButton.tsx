import { useEffect, useRef } from 'react'
import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, Play } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { catalogMonitorApi } from '@/services/api'
import { apiErrorDetail } from '@/lib/apiError'
import type { TabProps } from '@/components/catalog/types'
import type { ScanState } from '@/types'
import { readReason } from './describe'

const POLL_MS = 5000

const scanKey = (accountId: string) => ['catalog-monitor', 'scan', accountId]
const SCAN_OUTPUTS = ['quality', 'quality-detail', 'capabilities', 'anomalies', 'variations', 'baselines', 'history']

function refreshScanOutputs(client: QueryClient, accountId: string) {
  for (const key of SCAN_OUTPUTS) {
    void client.invalidateQueries({ queryKey: ['catalog-monitor', key, accountId] })
  }
}

function readCoverage(summary: ScanState['summary'], t: TabProps['t']) {
  const scanned = summary?.scanned
  const sources = [
    { name: 'Listings', read: summary?.listings_read, reasons: summary?.listings_reasons },
    { name: 'A+', read: summary?.aplus_read, reasons: summary?.aplus_reasons },
  ]
  const counts = sources.flatMap(({ name, read }) =>
    read == null ? [] : [`${name} ${read}${scanned ? '/' + scanned : ''}`],
  ).join(' · ')
  const reasons = sources.flatMap(({ name, reasons }) =>
    Object.entries(reasons ?? {}).filter(([, count]) => count > 0)
      .map(([reason, count]) => `${name} · ${readReason(t, reason)} (${count})`),
  )
  // Listings can return a readable summary with no attributes.
  const partial = reasons.length > 0 || (scanned != null && sources.some(({ read }) => read != null && read < scanned))
  return { partial, counts, reasons }
}

export function ScanButton({ accountId, t, toast }: Pick<TabProps, 'accountId' | 't' | 'toast'>) {
  const queryClient = useQueryClient()

  // Poll the scan state every 5 s, but only while a scan is running.
  const scanQuery = useQuery({
    queryKey: scanKey(accountId),
    queryFn: () => catalogMonitorApi.getScan(accountId),
    enabled: !!accountId,
    staleTime: 0,
    refetchInterval: (query) => (query.state.data?.running ? POLL_MS : false),
  })
  const running = scanQuery.data?.running === true
  const progress = scanQuery.data?.summary ?? null
  const incomplete = !!progress?.errors?.length || (progress?.failed ?? 0) > 0
  const { partial, counts, reasons } = readCoverage(progress, t)
  const outcome = incomplete ? t('cm.scan.incomplete') : partial ? t('cm.scan.partialReads') : t('cm.scan.done')

  // When a scan that we saw running ends, reload what the scan writes: lights,
  // content anomalies, variation families and the protected-content counts.
  const wasRunning = useRef(false)
  // A scan seen on the previous account must not announce "done" for this one.
  useEffect(() => {
    wasRunning.current = false
  }, [accountId])
  useEffect(() => {
    if (wasRunning.current && !running && scanQuery.isSuccess) {
      refreshScanOutputs(queryClient, accountId)
      if (progress) toast({
        title: outcome,
        description: t('cm.scan.doneDetail', { scanned: progress.scanned ?? '—', failed: progress.failed ?? '—' }),
        variant: incomplete ? 'destructive' : 'default',
      })
    }
    wasRunning.current = running
  }, [accountId, running, scanQuery.isSuccess, progress, queryClient, toast, t, incomplete, outcome])

  const start = useMutation({
    mutationFn: catalogMonitorApi.startScan,
    onSuccess: async (res, target) => {
      if (!res.started && target === accountId) {
        toast({ title: t('cm.scan.alreadyRunning') })
      }
      await queryClient.invalidateQueries({ queryKey: scanKey(target) })
      // Short scans may finish before the first poll.
      if (res.started && !queryClient.getQueryData<ScanState>(scanKey(target))?.running) {
        refreshScanOutputs(queryClient, target)
      }
    },
    onError: (error) =>
      toast({
        title: t('cm.scan.startError'),
        description: apiErrorDetail(error, t),
        variant: 'destructive',
      }),
  })

  return (
    <div className="flex max-w-sm flex-col items-end gap-1 text-right">
      <Button onClick={() => start.mutate(accountId)} disabled={!accountId || running || start.isPending}>
        {running || start.isPending ? (
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        ) : (
          <Play className="mr-2 h-4 w-4" />
        )}
        {running ? t('cm.scan.running') : t('cm.scan.start')}
        {running && progress?.total != null && (
          <> {(progress.scanned ?? 0) + (progress.failed ?? 0)} / {progress.total}</>
        )}
      </Button>
      {progress && !running && (incomplete || partial) ? (
        <div role="alert" className={incomplete ? 'text-xs text-destructive' : 'text-xs text-amber-800 dark:text-amber-300'}>
          <span className="font-medium">{outcome}</span>
          {incomplete && <> · {progress.scanned ?? '—'} / {progress.total ?? '—'} ASIN</>}
          {counts && <div>{counts}</div>}
          {reasons.map(reason => <div key={reason}>{reason}</div>)}
        </div>
      ) : counts && (
        <span className="text-xs text-muted-foreground">{t('cm.scan.reads')} · {counts}</span>
      )}
    </div>
  )
}
