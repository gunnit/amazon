import { DEMO_ASIN, DEMO_BRAND } from '@/lib/demoAccount'
import { demoProducts } from '@/lib/demoSales'
import type { CompetitorHistoryResponse, MarketSearchResult, TrackedCompetitor } from '@/types'

// A closed sample. No ASIN typed into the demo is ever looked up externally.
function bottle(asin: string, brand: string, title: string, price: number, rating: number,
  reviewCount: number, bsr: number, units: number) {
  return {
    asin, brand, title, price, rating, review_count: reviewCount, bsr, units,
    category: 'Biberon', bsr_category: 'Biberon',
    revenue: Math.round(price * units * 100) / 100,
  }
}

const flagship = demoProducts.find(item => item.asin === DEMO_ASIN)!
export const demoBottles = [
  bottle(DEMO_ASIN, DEMO_BRAND, flagship.title, flagship.price / 100, 4.6, 824, 6, flagship.units),
  bottle('B0DEMO0201', 'Lulivo', 'Lulivo · Biberon anticolica 250 ml', 15.90, 4.7, 1120, 4, 1440),
  bottle('B0DEMO0301', 'Mimorè', 'Mimorè · Biberon anticolica 250 ml', 12.90, 4.2, 568, 17, 760),
  bottle('B0DEMO0401', 'Infinido', 'Infinido · Biberon anticolica 260 ml', 16.50, 4.5, 937, 9, 1050),
  bottle('B0DEMO0501', 'Nenovo', 'Nenovo · Biberon anticolica 240 ml', 13.90, 4.3, 392, 21, 640),
  bottle('B0DEMO0601', 'Cullanì', 'Cullanì · Biberon anticolica 260 ml', 17.90, 4.8, 1405, 2, 1650),
]
export type DemoBottle = typeof demoBottles[number]

function normalize(text: string) {
  return text.normalize('NFD').replace(/\p{Diacritic}/gu, '').trim().toLowerCase()
}

export function demoMarketSearch(query: string, type: string): MarketSearchResult[] {
  const term = normalize(query)
  if (!term) return []
  if (type === 'asin') {
    const item = demoBottles.find(row => normalize(row.asin) === term)
    return item ? [item, ...demoBottles.filter(row => row !== item)] : []
  }
  return demoBottles.filter(row => {
    const haystack = type === 'brand' ? row.brand : row.title + ' baby bottle anti colic anti-colic'
    return term.split(/\s+/).every(word => normalize(haystack).includes(word))
  })
}

export const demoWatchlist: TrackedCompetitor[] = demoBottles.slice(1).map(row => ({
  id: row.asin, asin: row.asin, marketplace: 'IT', title: row.title, brand: row.brand,
  current_price: row.price, current_bsr: row.bsr, review_count: row.review_count, rating: row.rating,
  is_tracking: true, created_at: '2026-11-01T00:00:00Z', last_snapshot_date: '2026-11-30',
}))

export function demoHistory(asin: string): CompetitorHistoryResponse {
  const item = demoBottles.find(row => row.asin === asin)
  const points = item ? Array.from({ length: 30 }, (_, index) => {
    const daysAgo = 29 - index
    return {
      date: '2026-11-' + String(index + 1).padStart(2, '0'),
      price: Number((item.price + (index < 10 ? 0.50 : index >= 21 && index < 28 ? -1.50 : 0)).toFixed(2)),
      bsr: Math.max(1, item.bsr + Math.round(2 * Math.sin(daysAgo * item.bsr / 15) + daysAgo / 6)),
      review_count: item.review_count - daysAgo,
      rating: item.rating,
    }
  }) : []
  return { competitor_id: asin, asin, points }
}
