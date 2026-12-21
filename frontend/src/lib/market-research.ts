import { createContext } from 'react'
import { formatCurrency, formatNumber, marketCurrency } from '@/lib/utils'
import type { Product, ProductSnapshot } from '@/types'

// The catalog API serializes Decimal fields as strings.
function catalogDecimal(value: number | string | null): number | null {
  if (value == null || String(value).trim() === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null
}

export function productToSnapshot(product: Product): ProductSnapshot {
  const sellerPrice = product.account_type === 'seller' && product.is_active && product.source !== 'manual_import'
  return {
    asin: product.asin,
    title: product.title,
    brand: product.brand,
    category: product.category,
    price: sellerPrice ? catalogDecimal(product.current_price) : null,
    bsr: product.current_bsr,
    review_count: product.review_count,
    rating: catalogDecimal(product.rating),
    metric_sources: { price: 'catalog', rating: 'catalog', review_count: 'catalog' },
  }
}

export interface PricedItem {
  asin: string
  price: number | null
  price_unreliable?: boolean | null
}

export interface MetricBearer {
  price?: number | null
  bsr?: number | null
  review_count?: number | null
  rating?: number | null
}

// Amazon SP-API occasionally returns the same placeholder amount (e.g. a
// barcode/EAN or a marketplace sentinel) on many unrelated listings. A price
// that repeats verbatim across several distinct ASINs is not a real market
// price — including it poisons the average, range and price charts. We detect
// those values and exclude them from any aggregate, while still rejecting
// non-positive prices outright.
const SENTINEL_MIN_OCCURRENCES = 3
const SENTINEL_MIN_SHARE = 0.3
const SENTINEL_MIN_VALUE = 1000

type RankedItem = { bsr: number | null; bsr_category?: string | null }

export function comparableRanks<T extends RankedItem>(items: T[], department?: string | null): T[] {
  const ranked = items.filter(item => item.bsr != null)
  if (department) return ranked.filter(item => item.bsr_category === department)
  const categories = new Set(ranked.map(item => item.bsr_category))
  return categories.size === 1 && ranked[0]?.bsr_category ? ranked : []
}

function sentinelPrices(items: PricedItem[]): Set<number> {
  const counts = new Map<number, number>()
  let priced = 0
  for (const item of items) {
    const price = item.price
    if (price == null || price <= 0) continue
    priced += 1
    counts.set(price, (counts.get(price) ?? 0) + 1)
  }

  const sentinels = new Set<number>()
  if (priced < SENTINEL_MIN_OCCURRENCES) return sentinels

  for (const [value, count] of counts) {
    if (
      value >= SENTINEL_MIN_VALUE &&
      count >= SENTINEL_MIN_OCCURRENCES &&
      count / priced >= SENTINEL_MIN_SHARE
    ) {
      sentinels.add(value)
    }
  }
  return sentinels
}

// Prices that survive sanitization: positive, finite and not a detected
// sentinel. Used to drive averages, ranges and the price distribution chart.
export function usablePrices(items: PricedItem[]): number[] {
  const sentinels = sentinelPrices(items)
  return items
    .map((item) => item.price)
    .filter((price, index): price is number => {
      const item = items[index]
      return price != null && price > 0 && Number.isFinite(price) && !item.price_unreliable
    })
    .filter((price) => !sentinels.has(price))
}

// True when a single item's price can be trusted in aggregates/charts.
export function isUsablePrice(price: number | null | undefined, items: PricedItem[]): boolean {
  if (price == null || price <= 0 || !Number.isFinite(price)) return false
  return !sentinelPrices(items).has(price)
}

export const ResearchMarketplace = createContext<string | null>(null)

export function formatMarketPrice(value: number | null | undefined, market?: string | null): string {
  if (value == null || !Number.isFinite(value)) return '—'
  const currency = marketCurrency(market)
  return currency ? formatCurrency(value, currency) : formatNumber(value)
}

export function formatBsr(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return formatNumber(Math.round(value))
}

// Competitive benchmarking (radar, position summary, "best competitor")
// only makes sense when competitors carry a metric beyond price. BSR,
// reviews and rating come from external data that is currently unavailable,
// so a price-only set must not be dressed up as a full competitive analysis.
export function hasCompetitiveMetrics(items: MetricBearer[]): boolean {
  return items.some(
    (item) =>
      item.bsr != null || item.review_count != null || item.rating != null,
  )
}
