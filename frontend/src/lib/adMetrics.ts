import type { AdsVsOrganicResponse, AdsVsOrganicSummary, PerProductPerformanceItem } from '@/types'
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

/** Do not drop days from a stacked chart when even one residual would be negative. */
export function salesComparison(data?: AdsVsOrganicResponse) {
  const full = !!data?.currency && (data.currencies?.length ?? 0) <= 1 &&
    data.granularity !== 'mixed' && data.ads_coverage === 'full' && data.retail_coverage === 'full'
  const excess = full && attributedExcess(data.summary) != null
  const split = full && !excess && data.summary.organic_sales?.value != null
  const separate = excess || (split && (data.time_series ?? []).some(point =>
    point.total_sales != null && point.ad_sales != null && point.ad_sales > point.total_sales
  ))
  return { full, excess, split, separate }
}
