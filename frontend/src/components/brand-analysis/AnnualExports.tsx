import { useMutation } from '@tanstack/react-query'
import { CheckCircle2, FileSpreadsheet, Loader2, Upload, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'
import { cn } from '@/lib/utils'
import { brandAnalysisApi } from '@/services/api'
import type { BrandAnalysisJob } from '@/types'
import { getErrorMessage } from './reportState'

type Year = 2024 | 2025
export type AnnualFiles = Partial<Record<Year, File>>

export function AnnualExports({ job, disabled, onUploaded, files, onSelect }: {
  job: BrandAnalysisJob
  disabled: boolean
  files: AnnualFiles
  onSelect: (files: AnnualFiles) => void
  onUploaded: (job: BrandAnalysisJob, remaining: AnnualFiles) => void
}) {
  const { t } = useTranslation()
  const upload = useMutation({
    mutationKey: ['brand-upload'],
    mutationFn: ({ year, file }: { year: Year; file: File }) => brandAnalysisApi.upload(job.id, year, file),
    onSuccess: (updated, { year }) => {
      onUploaded(updated, { ...files, [year]: undefined })
    },
  })
  const years = [2024, 2025] as const
  const count = years.filter(year => job.source_files.some(source => source.year === year)).length
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        {t(job.download_ready ? 'brandAnalysis.upload.replaceNote' : 'brandAnalysis.upload.description')}
      </p>
      <div className="grid gap-4 lg:grid-cols-2">
        {years.map(year => {
          const existing = job.source_files.find(source => source.year === year)
          const file = files[year]
          const uploading = upload.isPending && upload.variables.year === year
          return (
            <div key={year} className={cn('min-w-0 space-y-3 rounded-xl border p-4', existing && 'border-emerald-500/50')}>
              <div className="flex items-center gap-2">
                <FileSpreadsheet className="size-4 text-muted-foreground" />
                <span className="text-sm font-semibold">{t('brandAnalysis.upload.yearExport', { year })}</span>
                {existing && <CheckCircle2 className="ml-auto size-4 text-emerald-600" />}
                {file && (
                  <Button type="button" size="icon" variant="ghost" className="ml-auto size-8"
                    aria-label={t('brandAnalysis.removeFile', { year })} disabled={disabled}
                    onClick={() => { onSelect({ ...files, [year]: undefined }); upload.reset() }}>
                    <X className="size-4" />
                  </Button>
                )}
              </div>
              {existing && <p className="break-all text-xs text-muted-foreground">
                {existing.filename} · {t('brandAnalysis.upload.fileReady', { rows: existing.row_count ?? 0 })}
              </p>}
              <label className="relative flex min-h-16 cursor-pointer items-center justify-center gap-2 rounded-lg border border-dashed border-muted-foreground/40 bg-muted/25 p-3 text-center text-sm text-muted-foreground hover:bg-muted/60 focus-within:ring-2 focus-within:ring-ring">
                <Upload className="size-4 shrink-0" />
                <span className="break-words [overflow-wrap:anywhere]">
                  {file?.name ?? t(existing ? 'brandAnalysis.upload.replace' : 'brandAnalysis.upload.dropHere')}
                </span>
                <input
                  type="file"
                  accept=".csv,.xlsx"
                  aria-label={t('brandAnalysis.upload.yearExport', { year })}
                  disabled={disabled || upload.isPending}
                  className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                  onChange={event => {
                    const next = event.target.files?.[0]
                    onSelect({ ...files, [year]: next })
                    event.target.value = ''
                    upload.reset()
                  }}
                />
              </label>
              <Button type="button" className="w-full gap-2" variant="outline"
                disabled={disabled || !file || upload.isPending}
                onClick={() => file && upload.mutate({ year, file })}>
                {uploading && <Loader2 className="size-4 animate-spin" />}
                {t('brandAnalysis.cta.upload', { year })}
              </Button>
              {upload.isError && upload.variables.year === year && (
                <p role="alert" className="break-words text-sm text-destructive">
                  {t('brandAnalysis.error.uploadFailed', { detail: getErrorMessage(upload.error, t) })}
                </p>
              )}
            </div>
          )
        })}
      </div>
      {!job.download_ready && !files[2024] && !files[2025] && <p role="status" className="text-sm font-medium">
        {count === 2 ? t('brandAnalysis.upload.allFilesReady') : t('brandAnalysis.upload.filesProgress', { count })}
      </p>}
    </div>
  )
}
