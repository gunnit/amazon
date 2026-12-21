import { CheckCircle2, X, AlertTriangle } from 'lucide-react'
import { Alert, AlertTitle, AlertDescription } from '@/components/ui/alert'
import { TabsContent } from '@/components/ui/tabs'
import { useTranslation } from '@/i18n'
import { monoTag } from '@/lib/editorial'
import { cn, formatDate } from '@/lib/utils'
import type { AmazonAccount, BrandAnalysisJob } from '@/types'
import { BrandOverviewCharts } from './BrandOverviewCharts'
import { eyebrow, reportSource } from './reportState'

type ReadinessState = 'ready' | 'warning' | 'missing' | 'unknown'

function signTone(value: unknown): 'pos' | 'neg' | undefined {
  if (typeof value !== 'number') return undefined
  if (value > 0) return 'pos'
  if (value < 0) return 'neg'
  return undefined
}

function metric(job: BrandAnalysisJob | undefined, key: string): unknown {
  return job?.metrics?.[key]
}

interface ReadinessReport {
  years?: Partial<Record<2024 | 2025, {
    classification?: string
    annual_aggregate_only?: boolean
    asin_count?: number
    first_date?: string
    last_date?: string
    row_count?: number
    recoverable_window?: { start_date: string; end_date: string }
    limitations?: string[]
    missing_months?: string[]
    complete_year?: boolean
    account_sales_asins?: number
    first_sales_date?: string
    last_sales_date?: string
    has_sales?: boolean
    missing_periods?: string[]
  }>>
  catalog_enrichment?: { partial?: boolean; failed_asins?: string[]; attempted?: number }
}

function objectMetric<T extends object = Record<string, unknown>>(
  job: BrandAnalysisJob | undefined, key: string, primary?: Record<string, unknown> | null,
): Partial<T> {
  const value = primary ?? metric(job, key)
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Partial<T> : {}
}

const stateDot: Record<ReadinessState, string> = {
  ready: 'bg-emerald-500',
  warning: 'bg-amber-500',
  missing: 'bg-rose-500',
  unknown: 'bg-muted-foreground/40',
}

// Color encodes the value, not the label: positive=emerald, negative=rose,
// otherwise the plain foreground. Most tiles render neutral.
function valueClass(valueTone?: 'pos' | 'neg'): string {
  if (valueTone === 'pos') return 'text-emerald-600 dark:text-emerald-400'
  if (valueTone === 'neg') return 'text-rose-600 dark:text-rose-400'
  return 'text-foreground'
}

function KpiTile({
  label,
  value,
  hint,
  valueTone,
}: {
  label: string
  value: string
  hint?: string
  valueTone?: 'pos' | 'neg'
}) {
  return (
    <div className="min-w-0 px-2 py-3 sm:px-4">
      <p className={eyebrow}>{label}</p>
      <p
        className={cn(
          'mt-2 break-words text-base font-semibold leading-none tracking-tight tabular-nums sm:text-xl',
          valueClass(valueTone),
        )}
      >
        {value}
      </p>
      {hint ? <p className="mt-1.5 text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  )
}

export function ReportResults({ job: selectedJob, account: selectedAccountObj }: {
  job: BrandAnalysisJob
  account?: AmazonAccount
}) {
  const { t, language } = useTranslation()
  const locale = language === 'it' ? 'it-IT' : 'en-US'
  const formatCurrency = (value: unknown, currency: string | null) => typeof value === 'number' && currency
    ? value.toLocaleString(locale, { style: 'currency', currency, maximumFractionDigits: 2 })
    : '—'
  const formatNumber = (value: unknown) => typeof value === 'number' ? value.toLocaleString(locale) : '—'
  const formatPercent = (value: unknown, signed = false) => typeof value === 'number'
    ? (value / 100).toLocaleString(locale, {
        style: 'percent', signDisplay: signed ? 'exceptZero' : 'auto',
        minimumFractionDigits: 1, maximumFractionDigits: 1,
      })
    : '—'
  const hasResults = ['completed', 'completed_with_limitations'].includes(selectedJob.status)
  const dataSource = reportSource(selectedJob)
  const fieldLabel = (name: string) => {
    const key = `brandAnalysis.field.${name}`
    const label = t(key)
    return label === key ? name.replace(/_/g, ' ') : label
  }
  const share = metric(selectedJob, 'market_share_2025')
  const units = metric(selectedJob, 'total_units_sold_2025')
  const scope = objectMetric<{ account_type: string }>(selectedJob, 'report_scope')
  const unitsLabel = dataSource !== 'internal' ? 'brandAnalysis.label.estimatedUnits2025'
    : scope.account_type === 'vendor' ? 'brandAnalysis.label.shippedUnits2025' : 'brandAnalysis.label.units2025'
  const prospect = selectedJob?.metrics?.prospect as { source?: { scope?: string; currency?: string; marketplace?: string } } | undefined
  const displayCurrency = dataSource === 'helium10' ? prospect?.source?.currency ?? null : 'EUR'
  const readiness = objectMetric<ReadinessReport>(selectedJob, 'data_readiness')
  const coverage = objectMetric<ReadinessReport>(selectedJob, 'data_coverage', selectedJob?.data_coverage)
  const capabilityMatrix = objectMetric(selectedJob, 'capability_matrix', selectedJob?.capability_matrix)
  const limitations = objectMetric(selectedJob, 'limitations', selectedJob?.limitations)
  const completeness = objectMetric(selectedJob, 'data_completeness')
  const marketAnalysis = objectMetric<{ status: string; market_size_2025: number; limitation: string }>(selectedJob, 'market_analysis')
  const contentHealth = objectMetric<{ short_title_count: number; asins_missing_description: number }>(selectedJob, 'content_health')
  const sellerSummary = objectMetric<{ buy_box_owner_available: boolean; asins_missing_buy_box_owner: number }>(selectedJob, 'seller_buy_box_summary')

  const yearState = (year: 2024 | 2025): { state: ReadinessState; label: string; detail: string } => {
    const yearReport = coverage.years?.[year] ?? readiness.years?.[year]
    if (selectedJob?.error_code === `missing_${year}_data`) {
      return {
        state: 'missing',
        label: t('brandAnalysis.readiness.missing'),
        detail: selectedJob.error_message || t(`brandAnalysis.errorCode.missing_${year}_data`),
      }
    }
    if (!yearReport) {
      return {
        state: 'unknown',
        label: t('brandAnalysis.readiness.notChecked'),
        detail: t('brandAnalysis.readiness.runToCheck'),
      }
    }
    if (yearReport.classification === 'complete') {
      return {
        state: 'ready',
        label: t('brandAnalysis.readiness.ready'),
        detail: yearReport.annual_aggregate_only
          ? t('brandAnalysis.annualReport', { count: yearReport.asin_count ?? 0 })
          : `${yearReport.asin_count || 0} ASIN · ${yearReport.first_date || 'N/A'} → ${yearReport.last_date || 'N/A'}`,
      }
    }
    if (yearReport.classification === 'recoverable_gap') {
      const window = yearReport.recoverable_window
      return {
        state: 'warning',
        label: t('brandAnalysis.readiness.recoverable'),
        detail: window ? `${window.start_date} → ${window.end_date}` : t('brandAnalysis.readiness.partialDetail'),
      }
    }
    if (yearReport.classification === 'unrecoverable_gap' || yearReport.classification === 'unavailable') {
      return {
        state: yearReport.row_count ? 'warning' : 'missing',
        label: t('brandAnalysis.readiness.unrecoverable'),
        detail: (yearReport.limitations || []).join(' ') || t(`brandAnalysis.errorCode.missing_${year}_data`),
      }
    }
    if (yearReport.classification === 'partial_but_usable') {
      return {
        state: 'warning',
        label: t('brandAnalysis.readiness.partial'),
        detail: (yearReport.missing_months || []).length
          ? `${(yearReport.missing_months || []).slice(0, 4).join(', ')}`
          : (yearReport.limitations || []).join(' '),
      }
    }
    if (yearReport.complete_year) {
      return {
        state: 'ready',
        label: t('brandAnalysis.readiness.ready'),
        detail: `${yearReport.account_sales_asins || 0} ASINs · ${yearReport.first_sales_date || 'N/A'} → ${yearReport.last_sales_date || 'N/A'}`,
      }
    }
    if (yearReport.has_sales) {
      return {
        state: 'warning',
        label: t('brandAnalysis.readiness.partial'),
        detail: (yearReport.missing_periods || []).join(', ') || t('brandAnalysis.readiness.partialDetail'),
      }
    }
    return {
      state: 'missing',
      label: t('brandAnalysis.readiness.missing'),
      detail: t(`brandAnalysis.errorCode.missing_${year}_data`),
    }
  }

  const accountState: { state: ReadinessState; label: string; detail: string } = selectedAccountObj
    ? {
        state:
          selectedAccountObj.sync_status === 'error'
            ? 'missing'
            : selectedAccountObj.sync_status === 'success' ? 'ready' : 'warning',
        label:
          selectedAccountObj.sync_status === 'success'
            ? t('accounts.status.synced')
            : selectedAccountObj.sync_status === 'syncing'
              ? t('accounts.status.syncing')
              : selectedAccountObj.sync_status === 'error'
                ? t('accounts.status.error')
                : t('accounts.status.pending'),
        detail: selectedAccountObj.last_sync_at
          ? `${t('brandAnalysis.readiness.lastSync')} ${formatDate(selectedAccountObj.last_sync_at)}`
          : t('brandAnalysis.readiness.neverSynced'),
      }
    : {
        state: 'missing',
        label: t('brandAnalysis.readiness.noAccount'),
        detail: t('brandAnalysis.error.connectedAccountRequired'),
      }

  const catalogState: { state: ReadinessState; label: string; detail: string } = (() => {
    const catalog = readiness.catalog_enrichment
    if (!catalog) {
      return {
        state: 'unknown',
        label: t('brandAnalysis.readiness.notChecked'),
        detail: t('brandAnalysis.readiness.runToCheck'),
      }
    }
    if (catalog.partial) {
      return {
        state: 'warning',
        label: t('brandAnalysis.readiness.partial'),
        detail: `${catalog.failed_asins?.length || 0} ${t('brandAnalysis.readiness.failedCatalogAsins')}`,
      }
    }
    return {
      state: 'ready',
      label: t('brandAnalysis.readiness.ready'),
      detail: `${catalog.attempted || 0} ${t('brandAnalysis.readiness.catalogLookups')}`,
    }
  })()

  const missingOptional = (completeness.missing_optional_fields_2025 || []) as string[]
  const capabilityKeys = [
    'sales_and_traffic_available',
    'data_kiosk_available',
    'brand_analytics_available',
    'brand_registry_available_or_inferred',
    'product_pricing_available',
    'product_fees_available',
    'aplus_available',
    'finance_reports_available',
    'settlement_reports_available',
    'catalog_items_available',
    'listings_available',
  ]
  const missingPermissions = (capabilityMatrix.missing_roles || []) as string[]
  const limitationItems = (limitations.items || []) as Array<{ area?: string; message?: string }>
  const hasCapabilityData = capabilityKeys.some((key) => capabilityMatrix[key] !== undefined)

  const readinessItems = dataSource === 'internal' ? [
    { key: 'account', title: t('brandAnalysis.readiness.account'), ...accountState },
    { key: '2024', title: '2024', ...yearState(2024) },
    { key: '2025', title: '2025', ...yearState(2025) },
    { key: 'catalog', title: t('brandAnalysis.readiness.catalog'), ...catalogState },
  ] : []

  return (
    <>
      <TabsContent value="overview" className="mt-6 space-y-6">
        {prospect?.source?.scope === 'market' && (
          <p>{t('brandAnalysis.helium10.allBrands')} {prospect.source.marketplace}</p>
        )}
        {dataSource === 'internal' && selectedJob.asin_list?.length ? (
          <p>{t('brandAnalysis.label.selection', { count: new Set(selectedJob.asin_list).size })}</p>
        ) : null}
        {selectedJob.metrics && hasResults ? (
          <section className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border md:grid-cols-3 2xl:grid-cols-6 [&>div]:bg-card">
            <KpiTile
              label={t('brandAnalysis.label.revenue2025')}
              value={formatCurrency(metric(selectedJob, 'total_revenue_2025'), displayCurrency)}
            />
            <KpiTile
              label={t('brandAnalysis.label.revenue2024')}
              value={formatCurrency(metric(selectedJob, 'total_revenue_2024'), displayCurrency)}
            />
            <KpiTile
              label={t('brandAnalysis.label.yoy')}
              value={formatPercent(metric(selectedJob, 'yoy_percent'), true)}
              valueTone={signTone(metric(selectedJob, 'yoy_percent'))}
            />
            {typeof share !== 'number' && typeof units === 'number' ? (
              <KpiTile
                label={t(unitsLabel)}
                value={formatNumber(units)}
              />
            ) : (
              <KpiTile label={t('brandAnalysis.label.marketShare')} value={formatPercent(share)} />
            )}
            <KpiTile
              label={t('brandAnalysis.label.activeAsins')}
              value={formatNumber(metric(selectedJob, 'active_asins_2025'))}
            />
            <KpiTile
              label={t('brandAnalysis.label.inactiveAsins')}
              value={formatNumber(metric(selectedJob, 'inactive_asins_2025'))}
              valueTone={
                typeof metric(selectedJob, 'inactive_asins_2025') === 'number' &&
                (metric(selectedJob, 'inactive_asins_2025') as number) > 0
                  ? 'neg'
                  : undefined
              }
            />
          </section>
        ) : (
          <EmptyHint
            title={t('brandAnalysis.label.metricsPreview')}
            body={t('brandAnalysis.readiness.runToCheck')}
          />
        )}

        {selectedJob.metrics && hasResults ? (
          <BrandOverviewCharts metrics={selectedJob.metrics} currency={displayCurrency} />
        ) : null}

        {selectedJob.metrics && hasResults ? (
          <section className="grid gap-x-10 gap-y-6 lg:grid-cols-3">
            <InsightTile
              label={t(prospect?.source?.scope === 'market' ? 'brandAnalysis.label.marketSize' : 'brandAnalysis.result.market')}
              body={
                prospect?.source?.scope === 'market'
                  ? t('brandAnalysis.result.wholeMarket')
                  : marketAnalysis.status === 'calculated_from_external_market_export'
                  ? `${t('brandAnalysis.label.marketSize')}: ${formatCurrency(
                      marketAnalysis.market_size_2025, displayCurrency,
                    )}`
                  : dataSource === 'helium10' ? t('brandAnalysis.result.marketNa')
                    : marketAnalysis.limitation || t('brandAnalysis.result.marketNa')
              }
            />
            <InsightTile
              label={t('brandAnalysis.result.content')}
              body={[
                contentHealth.short_title_count != null && t('brandAnalysis.result.shortTitles', { n: formatNumber(contentHealth.short_title_count) }),
                contentHealth.asins_missing_description != null && t('brandAnalysis.result.missingDescriptions', { n: formatNumber(contentHealth.asins_missing_description) }),
              ].filter(Boolean).join(' · ') || t('brandAnalysis.result.contentNa')}
            />
            <InsightTile
              label={t('brandAnalysis.result.buyBox')}
              body={
                sellerSummary.buy_box_owner_available
                  ? t('brandAnalysis.result.buyBoxAvailable', {
                      n: sellerSummary.asins_missing_buy_box_owner ?? 0,
                    })
                  : t('brandAnalysis.result.buyBoxNa')
              }
            />
          </section>
        ) : null}
      </TabsContent>
      <TabsContent value="data" className="mt-6 space-y-8">
        {dataSource !== 'internal' ? (
          <p className="text-sm text-muted-foreground">{t(`brandAnalysis.mode.${dataSource}.help`)}</p>
        ) : (
          <section>
            <p className={eyebrow}>{t('brandAnalysis.readiness.title')}</p>
            <div className="mt-2 grid gap-x-12 md:grid-cols-2">
              {readinessItems.map((item) => (
                <ReadinessRow key={item.key} item={item} />
              ))}
            </div>
          </section>
        )}

        {dataSource === 'internal' && hasCapabilityData ? (
          <section>
            <p className={eyebrow}>{t('brandAnalysis.readiness.capabilities')}</p>
            <div className="mt-2 grid gap-x-10 sm:grid-cols-2 lg:grid-cols-3">
              {capabilityKeys.map((key) => {
                const value = capabilityMatrix[key]
                if (value === undefined) return null
                const available = !!value
                return (
                  <div
                    key={key}
                    className="flex items-center gap-2.5 border-b border-foreground/10 py-2.5"
                  >
                    {available ? (
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                    ) : (
                      <X className="h-3.5 w-3.5 shrink-0 text-rose-600 dark:text-rose-400" />
                    )}
                    <span
                      className={cn(
                        'min-w-0 flex-1 truncate font-mono text-xs',
                        available ? 'text-foreground' : 'text-muted-foreground',
                      )}
                    >
                      {fieldLabel(key)}
                    </span>
                  </div>
                )
              })}
            </div>
          </section>
        ) : null}

        {dataSource === 'internal' && missingPermissions.length ? (
          <Alert variant="warning">
            <AlertTriangle className="h-4 w-4" />
            <AlertTitle>{t('brandAnalysis.readiness.missingPermissions')}</AlertTitle>
            <AlertDescription>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {missingPermissions.map((role) => (
                  <span key={role} className={monoTag}>
                    {role}
                  </span>
                ))}
              </div>
            </AlertDescription>
          </Alert>
        ) : null}

        {limitationItems.length ? (
          <section>
            <p className={eyebrow}>{t('brandAnalysis.readiness.limitations')}</p>
            <div className="mt-3 space-y-4">
              {limitationItems.map((item, index) => (
                <div key={`${item.area}-${index}`} className="border-l-2 border-amber-500 pl-4">
                  {item.area ? (
                    <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-amber-700 dark:text-amber-400">
                      {fieldLabel(item.area)}
                    </p>
                  ) : null}
                  <p className="mt-1 text-sm leading-6 text-foreground/90">{item.message}</p>
                </div>
              ))}
            </div>
          </section>
        ) : null}

        {missingOptional.length ? (
          <section>
            <p className={eyebrow}>{t('brandAnalysis.readiness.optionalMissing')}</p>
            <div className="mt-2.5 flex flex-wrap gap-1.5">
              {missingOptional.map((field) => (
                <span key={field} className={monoTag}>
                  {fieldLabel(field)}
                </span>
              ))}
            </div>
          </section>
        ) : null}
      </TabsContent>

    </>
  )
}

function ReadinessRow({
  item,
}: {
  item: {
    title: string
    state: ReadinessState
    label: string
    detail: string
  }
}) {
  return (
    <div className="py-3">
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="text-sm font-medium text-foreground">
          {item.title}
        </span>
        <span
          aria-hidden="true"
          className="flex-1 self-center border-b border-dotted border-foreground/30"
        />
        <span
          aria-hidden="true"
          className={cn('h-1.5 w-1.5 shrink-0 self-center rounded-full', stateDot[item.state])}
        />
        <span className="text-xs font-medium text-muted-foreground">
          {item.label}
        </span>
      </div>
      <p className="mt-1 text-xs leading-5 text-muted-foreground">{item.detail}</p>
    </div>
  )
}

function InsightTile({ label, body }: { label: string; body: string }) {
  return (
    <div className="border-l-2 border-foreground/70 pl-4">
      <p className="text-sm font-semibold text-foreground">
        {label}
      </p>
      <p className="mt-1.5 text-sm leading-6 text-muted-foreground">{body}</p>
    </div>
  )
}

function EmptyHint({ title, body }: { title: string; body: string }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-sm border border-dashed border-foreground/25 px-6 py-12 text-center">
      <p className="text-sm font-semibold text-muted-foreground">
        {title}
      </p>
      <p className="max-w-xs text-sm leading-6 text-muted-foreground">{body}</p>
    </div>
  )
}
