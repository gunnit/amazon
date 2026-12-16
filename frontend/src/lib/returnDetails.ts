import type { ReturnsAnalyticsResponse } from '@/types'

export function knownReturnDetail(text: string | null | undefined) {
  const label = text?.trim()
  return label && !/^(?:unknown|sconosciut[oa]|n\/a|n\/d|—|-)$/i.test(label) ? label : null
}

/** Vendor quantities can be valid even when no customer reasons were provided. */
export function returnDetails(data?: ReturnsAnalyticsResponse) {
  const reasons = (data?.reason_breakdown ?? []).filter(entry => entry.quantity > 0 && knownReturnDetail(entry.reason))
  const rows = data?.top_asins_by_returns ?? []
  return {
    reasons: reasons.slice(0, 6),
    topReason: knownReturnDetail(data?.summary.top_reason) ?? reasons[0]?.reason,
    showReason: rows.some(row => knownReturnDetail(row.primary_reason)),
    showDisposition: rows.some(row => knownReturnDetail(row.disposition)),
    showRate: rows.some(row => row.return_rate != null),
  }
}
