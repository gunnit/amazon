import type { ReactNode } from 'react'
import {
  Bar,
  BarChart,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  CHART_PRIMARY,
  BAR_V_FILL,
  CHART_NEUTRAL,
  CHART_POSITIVE,
} from '@/lib/chart-theme'
import { cn } from '@/lib/utils'
import { useTranslation } from '@/i18n'

const tooltipStyle = {
  fontSize: 12,
  borderRadius: 8,
  border: '1px solid hsl(var(--border))',
  background: 'hsl(var(--popover))',
  color: 'hsl(var(--popover-foreground))',
} as const

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function money(value: number, currency: string | null, language: string, compact = false): string {
  if (!currency) return '—'
  return value.toLocaleString(language === 'it' ? 'it-IT' : 'en-US', {
    style: 'currency', currency, currencyDisplay: currency === 'EUR' ? 'symbol' : 'code',
    notation: compact ? 'compact' : 'standard', maximumFractionDigits: compact ? 1 : 0,
  })
}

// Shared chart shell so every card reads the same (title + framed plot area).
function ChartCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Card className="min-w-0 shadow-none">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm font-medium">{title}</CardTitle>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  )
}

function EmptyChartCard({ title, note }: { title: string; note: string }) {
  return (
    <ChartCard title={title}>
      <div className="flex h-[200px] items-center justify-center rounded-lg border border-dashed text-center text-xs leading-5 text-muted-foreground">
        <span className="max-w-[200px]">{note}</span>
      </div>
    </ChartCard>
  )
}

/* ── Revenue YoY (2024 vs 2025) ──────────────────────────────────────── */

export function RevenueYoYChart({
  revenue2024,
  revenue2025,
  currency = 'EUR',
}: {
  revenue2024: unknown
  revenue2025: unknown
  currency?: string | null
}) {
  const { t, language } = useTranslation()
  const title = t('brandAnalysis.chart.revenueYoY')
  const prev = asNumber(revenue2024)
  const curr = asNumber(revenue2025)

  // Need both years with at least one non-zero bar, else the comparison is hollow.
  const points = [
    { label: '2024', value: prev },
    { label: '2025', value: curr },
  ].filter((p): p is { label: string; value: number } => p.value != null)

  if (!currency || points.length < 2 || points.every((p) => p.value === 0)) {
    return <EmptyChartCard title={title} note={t('brandAnalysis.chart.empty.revenue')} />
  }

  return (
    <ChartCard title={title}>
      <ResponsiveContainer width="100%" height={200}>
        <BarChart data={points} margin={{ top: 8, right: 12, left: 4, bottom: 4 }}>
          <XAxis dataKey="label" tick={{ fontSize: 11 }} tickLine={false} axisLine={false} />
          <YAxis
            tick={{ fontSize: 11 }}
            tickLine={false}
            axisLine={false}
            width={88}
            tickFormatter={(v: number) => money(v, currency, language, true)}
          />
          <Tooltip
            cursor={{ fill: 'hsl(var(--muted) / 0.4)' }}
            contentStyle={tooltipStyle}
            formatter={(value: number) => [money(value, currency, language), t('brandAnalysis.label.revenue')]}
          />
          <Bar dataKey="value" radius={[4, 4, 0, 0]} maxBarSize={72} fill={BAR_V_FILL} />
        </BarChart>
      </ResponsiveContainer>
    </ChartCard>
  )
}

/* ── Active vs inactive ASINs donut ──────────────────────────────────── */

export function AsinStatusDonut({
  activeAsins,
  inactiveAsins,
}: {
  activeAsins: unknown
  inactiveAsins: unknown
}) {
  const { t } = useTranslation()
  const title = t('brandAnalysis.chart.asinStatus')
  const active = asNumber(activeAsins)
  const inactive = asNumber(inactiveAsins)

  const segments = [
    { key: 'active', label: t('brandAnalysis.label.activeAsins'), value: active, color: CHART_POSITIVE },
    { key: 'inactive', label: t('brandAnalysis.label.inactiveAsins'), value: inactive, color: CHART_NEUTRAL },
  ].filter((s): s is { key: string; label: string; value: number; color: string } => s.value != null)

  const total = segments.reduce((sum, s) => sum + s.value, 0)

  // A donut needs both slices present and a non-zero total to mean anything.
  if (segments.length < 2 || total === 0) {
    return <EmptyChartCard title={title} note={t('brandAnalysis.chart.empty.asinStatus')} />
  }

  return (
    <ChartCard title={title}>
      <div className="flex flex-wrap items-center justify-center gap-4">
        <div className="min-w-0 flex-[1_0_150px]">
          <ResponsiveContainer width="100%" height={200}>
            <PieChart>
              <Pie
                data={segments}
                dataKey="value"
                nameKey="label"
                innerRadius="56%"
                outerRadius="84%"
                paddingAngle={segments.every(segment => segment.value > 0) ? 2 : 0}
                stroke="none"
              >
                {segments.map((segment) => (
                  <Cell key={segment.key} fill={segment.color} />
                ))}
              </Pie>
              <Tooltip
                contentStyle={tooltipStyle}
                formatter={(value: number, name: string) => [value.toLocaleString(), name]}
              />
            </PieChart>
          </ResponsiveContainer>
        </div>
        <ul className="min-w-0 flex-[1_0_145px] space-y-2.5">
          {segments.map((segment) => (
            <li key={segment.key} className="flex items-center gap-2.5">
              <span
                aria-hidden="true"
                className="h-2.5 w-2.5 shrink-0 rounded-sm"
                style={{ backgroundColor: segment.color }}
              />
              <span className="flex-1 text-xs text-muted-foreground">{segment.label}</span>
              <span className="font-mono text-sm font-semibold tabular-nums">
                {segment.value.toLocaleString()}
              </span>
            </li>
          ))}
          <li className="flex items-center gap-2.5 border-t pt-2.5">
            <span className="flex-1 text-xs font-medium">{t('brandAnalysis.chart.total')}</span>
            <span className="font-mono text-sm font-semibold tabular-nums">
              {total.toLocaleString()}
            </span>
          </li>
        </ul>
      </div>
    </ChartCard>
  )
}

/* ── Top ASINs by 2025 revenue (horizontal bar) ──────────────────────── */

interface TopAsin {
  asin?: string
  product_name?: string | null
  revenue_2025?: number | null
}

export function TopAsinsChart({ topAsins, currency = 'EUR' }: { topAsins: unknown; currency?: string | null }) {
  const { t, language } = useTranslation()
  const title = t('brandAnalysis.chart.topAsins')

  const data = (Array.isArray(topAsins) ? (topAsins as TopAsin[]) : [])
    .map((item) => ({
      asin: item.asin || '',
      name: item.product_name || item.asin || '',
      revenue: asNumber(item.revenue_2025),
    }))
    .filter((item): item is { asin: string; name: string; revenue: number } =>
      item.revenue != null && item.revenue > 0 && !!item.asin,
    )
    .slice(0, 5)

  if (!currency || !data.length) {
    return <EmptyChartCard title={title} note={t('brandAnalysis.chart.empty.topAsins')} />
  }

  // Keep both the amount and the ASIN visible without hovering, even on a phone.
  const maximum = Math.max(...data.map(item => item.revenue))
  return (
    <ChartCard title={title}>
      <ol className="mt-3 space-y-4">
        {data.map(item => (
          <li key={item.asin} className="space-y-2">
            <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-sm">
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium" title={item.name}>{item.name}</p>
                {item.asin !== item.name && <p className="font-mono text-xs text-muted-foreground">{item.asin}</p>}
              </div>
              <span className="font-semibold tabular-nums">{money(item.revenue, currency, language)}</span>
            </div>
            <div aria-hidden className="h-2 overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full" style={{ width: `${item.revenue / maximum * 100}%`, background: CHART_PRIMARY }} />
            </div>
          </li>
        ))}
      </ol>
    </ChartCard>
  )
}

/* ── Grid that lays the three charts out, only rendering the ones with data ─ */

export function BrandOverviewCharts({
  metrics,
  currency = 'EUR',
  className,
}: {
  metrics: Record<string, unknown>
  currency?: string | null
  className?: string
}) {
  return (
    <div className={cn('grid min-w-0 grid-cols-1 gap-3 lg:grid-cols-2', className)}>
      <RevenueYoYChart
        currency={currency}
        revenue2024={metrics.total_revenue_2024}
        revenue2025={metrics.total_revenue_2025}
      />
      <AsinStatusDonut
        activeAsins={metrics.active_asins_2025}
        inactiveAsins={metrics.inactive_asins_2025}
      />
      <div className="min-w-0 lg:col-span-2">
        <TopAsinsChart topAsins={metrics.top_5_asins} currency={currency} />
      </div>
    </div>
  )
}
