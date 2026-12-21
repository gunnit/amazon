import type { PerProductPerformanceItem } from '@/types'

/** Recognise an EAN-shaped identifier without changing the SKU used by Amazon. */
export function getProductCodeType(code: string): 'EAN' | 'SKU' {
  if (!/^(?:\d{8}|\d{13})$/.test(code) || /^0+$/.test(code)) return 'SKU'
  // The rightmost digit is the check digit. Preserve leading zeros.
  let sum = 0
  for (let i = code.length - 1, weight = 1; i >= 0; i--, weight = 4 - weight) {
    sum += Number(code[i]) * weight
  }
  return sum % 10 === 0 ? 'EAN' : 'SKU'
}

export function resolveProductCode(
  item: PerProductPerformanceItem,
  listings: Record<string, string | null>,
  orders?: Record<string, string>,
) {
  const { asin, sku, historical_sku } = item
  const listing = listings[asin]
  const order = orders?.[asin]
  const code = (value: string, source?: string) => ({ value, type: getProductCodeType(value), source })
  if (sku && !historical_sku) return code(sku)
  if (listing) return code(listing, 'analytics.perProduct.listingSource')
  if (sku) return code(sku, 'analytics.perProduct.historicalSku')
  if (order) return code(order, 'analytics.perProduct.poSource')
  return null
}
