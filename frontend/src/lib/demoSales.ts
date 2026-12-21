import { DEMO_ASIN, DEMO_PRODUCT } from './demoAccount'
import type { AdsVsOrganicMetric, AdsVsOrganicResponse } from '@/types'

// All sales calculations use integer cents. Each product belongs to one category.
// Monthly units are end-customer purchases, not Vendor purchase orders.
function item(asin: string, sku: string, title: string, category: string, price: number,
  units: number, adsUnits: number, spend: number, prior: number, current: number,
  aplus: boolean, bullets: number) {
  return {
    asin, sku, title, category, units, price, spend, prior, current, aplus, bullets,
    sales: price * units, paid: price * adsUnits, organic: price * (units - adsUnits),
  }
}

export const demoProducts = [
  item(DEMO_ASIN, 'NV-B260', DEMO_PRODUCT, 'Biberon', 1490, 1280, 396, 121560, 126540, 173240, true, 5),
  item('B0DEMO0102', 'NV-B150', 'Nuvella · Biberon in vetro 150 ml', 'Biberon', 1690, 840, 264, 97440, 94600, 137180, true, 4),
  item('B0DEMO0103', 'NV-B330', 'Nuvella · Biberon con manici 330 ml', 'Biberon', 1890, 520, 195, 67980, 84500, 98460, true, 5),
  item('B0DEMO0104', 'NV-T250', 'Nuvella · Tazza con cannuccia 250 ml', 'Tazze', 1290, 940, 240, 68400, 61250, 104930, true, 5),
  item('B0DEMO0105', 'NV-T180', 'Nuvella · Tazza antigoccia 180 ml', 'Tazze', 1090, 610, 165, 38750, 42500, 63890, false, 4),
  item('B0DEMO0106', 'NV-A002', 'Nuvella · Tettarelle in silicone, 2 pezzi', 'Accessori', 790, 1140, 180, 25200, 33800, 81680, true, 5),
  item('B0DEMO0107', 'NV-A003', 'Nuvella · Scovolino per biberon', 'Accessori', 890, 580, 103, 21140, 19200, 47520, false, 3),
  item('B0DEMO0108', 'NV-A004', 'Nuvella · Sterilizzatore da viaggio', 'Accessori', 2490, 355, 121, 64075, 72300, 81410, true, 5),
]

export type DemoItem = (typeof demoProducts)[number]
export const categories = [...new Set(demoProducts.map(p => p.category))]

export function totals(rows: DemoItem[]) {
  const sum = (field: 'units' | 'sales' | 'paid' | 'spend' | 'prior' | 'current') =>
    rows.reduce((total, row) => total + row[field], 0)
  return { units: sum('units'), sales: sum('sales'), paid: sum('paid'), spend: sum('spend'),
    prior: sum('prior'), current: sum('current') }
}

export function demoSplit({ sales, paid, spend }: ReturnType<typeof totals>): AdsVsOrganicResponse {
  const metric = (value: number): AdsVsOrganicMetric =>
    ({ value, previous_value: null, trend: 'stable', change_percent: null, is_available: true })
  return {
    currency: 'EUR', currencies: ['EUR'], attribution_notes: [], breakdown_notes: [],
    time_series: [], asin_breakdown: null, asin: null, group_by: 'month', granularity: 'monthly',
    ads_coverage: 'full', retail_coverage: 'full', comparable_days: 30,
    comparable_from: '2026-11-01', comparable_to: '2026-11-30',
    summary: {
      period_start: '2026-11-01', period_end: '2026-11-30', previous_period_start: null, previous_period_end: null,
      total_sales: metric(sales / 100), ad_sales: metric(paid / 100), ad_spend: metric(spend / 100),
      organic_sales: metric((sales - paid) / 100), ad_share_pct: metric(100 * paid / sales),
      organic_share_pct: metric(100 * (sales - paid) / sales),
      tacos: metric(100 * spend / sales), acos: metric(100 * spend / paid), roas: metric(paid / spend),
    },
  }
}

// Apportion all units and all ad spend across the day without rounding drift.
function distribute(total: number, weights: number[]) {
  const sum = weights.reduce((a, b) => a + b)
  let cumulative = 0
  return weights.map(weight => {
    const prev = Math.round(total * cumulative / sum)
    cumulative += weight
    return Math.round(total * cumulative / sum) - prev
  })
}
export function hourlySales({ units, spend }: ReturnType<typeof totals>) {
  const volume = distribute(units, [8, 6, 3, 2, 2, 5, 8, 12, 16, 18, 17, 19, 22, 24, 18, 14, 16, 22, 26, 31, 36, 42, 37, 19])
  const ads = distribute(spend, [3, 1, 1, 1, 1, 2, 8, 17, 25, 31, 35, 36, 40, 36, 29, 28, 25, 23, 20, 18, 18, 16, 10, 7])
  return volume.map((value, index) => ({ hour: String(index).padStart(2, '0'), units: value, spend: ads[index] / 100 }))
}
