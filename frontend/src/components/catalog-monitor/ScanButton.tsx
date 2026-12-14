import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, Play } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { catalogMonitorApi } from '@/services/api'
import { apiErrorDetail } from '@/lib/apiError'
import { useTranslation } from '@/i18n'
import type { TabProps } from '@/components/catalog/types'

const POLL_MS = 5000

const scanKey = (accountId: string) => ['catalog-monitor', 'scan', accountId]
const SCAN_OUTPUTS = ['quality', 'anomalies', 'variations', 'baselines', 'history']

export function ScanButton({ accountId, t, toast }: Pick<TabProps, 'accountId' | 't' | 'toast'>) {
  const queryClient = useQueryClient()
  const { language } = useTranslation()

  // Poll the scan state every 5 s, but only while a scan is running.
  const scanQuery = useQuery({
    queryKey: scanKey(accountId),
    queryFn: () => catalogMonitorApi.getScan(accountId),
    enabled: !!accountId,
    refetchInterval: (query) => (query.state.data?.running ? POLL_MS : false),
  })
  const running = scanQuery.data?.running === true
  const progress = scanQuery.data?.summary
  const incomplete = !!progress?.errors?.length || (progress?.failed ?? 0) > 0
  const partialLabel = language === 'it' ? 'Scansione incompleta' : 'Incomplete scan'

  // When a scan that we saw running ends, reload what the scan writes: lights,
  // content anomalies, variation families and the protected-content counts.
  const wasRunning = useRef(false)
  // A scan seen on the previous account must not announce "done" for this one.
  useEffect(() => {
    wasRunning.current = false
  }, [accountId])
  useEffect(() => {
    if (wasRunning.current && !running) {
      for (const key of SCAN_OUTPUTS) {
        void queryClient.invalidateQueries({ queryKey: ['catalog-monitor', key] })
      }
      const summary = scanQuery.data?.summary
      toast({
        title: incomplete ? partialLabel : t('cm.scan.done'),
        description: t('cm.scan.doneDetail', {
          scanned: summary?.scanned ?? 0,
          failed: summary?.failed ?? 0,
        }),
        variant: incomplete ? 'destructive' : 'default',
      })
    }
    wasRunning.current = running
  }, [running, scanQuery.data, queryClient, toast, t, incomplete, partialLabel])

  const start = useMutation({
    mutationFn: () => catalogMonitorApi.startScan(accountId),
    onSuccess: (res) => {
      if (res.started) {
        void queryClient.invalidateQueries({ queryKey: ['catalog-monitor', 'quality'] })
      } else {
        toast({ title: t('cm.scan.alreadyRunning') })
      }
      void queryClient.invalidateQueries({ queryKey: scanKey(accountId) })
    },
    onError: (error) =>
      toast({
        title: t('cm.scan.startError'),
        description: apiErrorDetail(error, t),
        variant: 'destructive',
      }),
  })

  return (
    <>
      <Button onClick={() => start.mutate()} disabled={!accountId || running || start.isPending}>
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
      {progress && !running && incomplete && (
        <span role="alert" className="text-xs text-destructive">
          {partialLabel} · {progress.scanned ?? 0} / {progress.total ?? '—'} ASIN
        </span>
      )}
      {progress?.listings_read != null && progress.aplus_read != null && (
        <span className="text-xs text-muted-foreground">
          {language === 'it' ? 'Letture' : 'Reads'} · Listings {progress.listings_read} · A+ {progress.aplus_read}
        </span>
      )}
    </>
  )
}
