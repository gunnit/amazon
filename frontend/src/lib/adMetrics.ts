import type { AdsVsOrganicMetric, AdsVsOrganicResponse, AdsVsOrganicSummary, PerProductPerformanceItem } from '@/types'
import { formatDecimal } from '@/lib/utils'

/** A measured zero denominator is distinct from missing attribution. */
export function productAdRatio(
  item: PerProductPerformanceItem,
  key: 'acos' | 'roas',
  t: (key: string) => string,
): string {
  const { ad_sales: sales, ad_spend: spend } = item
  if (sales == null || spend == null) return '—'
  const denominator = key === 'acos' ? sales : spend
  if (denominator === 0) {
    return t(key === 'acos' ? 'analytics.perProduct.noAdSales' : 'analytics.perProduct.noSpend')
  }
  const ratio = item[key]
  if (denominator < 0 || ratio == null || !Number.isFinite(ratio)) return '—'
  return key === 'acos' ? formatDecimal(ratio, 1) + '%' : formatDecimal(ratio) + '×'
}

/** Only compare amounts for a period already validated for coverage and currency. */
export function attributedExcess(summary: AdsVsOrganicSummary): number | null {
  const { total_sales: total, ad_sales: paid } = summary
  if (total?.is_available === false || paid?.is_available === false ||
      total?.value == null || paid?.value == null) return null
  const excess = Number(paid.value) - Number(total.value)
  return total.value >= 0 && Number.isFinite(excess) && excess > 0 ? excess : null
}

/**
 * Both amounts must come from the same covered dates, scope and currency.
 * Older cached reports may omit the derived fields even with measured inputs.
 * Keep a real zero, but never infer zero attributed sales from a missing report.
 */
export function comparableSplit(summary: AdsVsOrganicSummary) {
  const { total_sales: total, ad_sales: paid } = summary
  if (total?.is_available === false || paid?.is_available === false ||
      total?.value == null || paid?.value == null ||
      !Number.isFinite(total.value) || !Number.isFinite(paid.value) ||
      total.value <= 0 || paid.value < 0 || paid.value > total.value) return null
  const retailCents = Math.round(total.value * 100)
  const paidCents = Math.round(paid.value * 100)
  if (retailCents <= 0) return null
  const paidShare = Math.round(10000 * paidCents / retailCents)
  // Only carry comparison deltas from a corresponding, available metric.
  function derived(metric: AdsVsOrganicMetric | undefined, value: number): AdsVsOrganicMetric {
    if (metric?.is_available !== false && metric?.value === value) return metric
    return { value, previous_value: null, change_percent: null, trend: 'stable', is_available: true }
  }
  return {
    organic: derived(summary.organic_sales, (retailCents - paidCents) / 100),
    adShare: derived(summary.ad_share_pct, paidShare / 100),
    organicShare: derived(summary.organic_share_pct, (10000 - paidShare) / 100),
  }
}

/** Do not drop days from a stacked chart when even one residual would be negative. */
export function salesComparison(data?: AdsVsOrganicResponse) {
  const full = !!data?.currency && (data.currencies?.length ?? 0) <= 1 &&
    data.granularity !== 'mixed' && data.ads_coverage === 'full' && data.retail_coverage === 'full'
  const excess = full && attributedExcess(data.summary) != null
  const split = full ? comparableSplit(data.summary) : null
  const separate = excess || (!!split && (data?.time_series ?? []).some(point =>
    point.total_sales != null && point.ad_sales != null && point.ad_sales > point.total_sales
  ))
  return { full, excess, split, separate }
}
