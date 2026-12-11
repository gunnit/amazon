import { expect, test, type Page } from '@playwright/test'
import type { ComparisonMetric, ReturnsSummary } from '../src/types'

const account = {
  id: '40000000-0000-4000-8000-000000000001',
  account_name: 'Sample Vendor', account_type: 'vendor', marketplace_country: 'FR', is_active: true,
}
const organizationId = '40000000-0000-4000-8000-000000000002'
const asin = 'B00EXAMPLE1'
const start = '2026-03-01'
const end = '2026-03-07'

async function openPage(page: Page, target: string, responses: {
  comparison?: ComparisonMetric
  product?: ReturnsSummary
  hasRetailSale?: boolean
}) {
  await page.addInitScript(({ start, end, accountId }) => {
    localStorage.setItem('access_token', 'local-test-token')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({
      version: 0, state: { accountIds: [accountId], datePreset: 'custom', customStartDate: start, customEndDate: end },
    }))
  }, { start, end, accountId: account.id })
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url())
    let json: unknown = []
    switch (url.pathname.slice('/api/v1/'.length)) {
      case 'auth/me': json = { id: account.id, email: 'qa@example.test', is_active: true }; break
      case 'auth/organization': json = { id: organizationId, name: 'Sample', role: 'admin' }; break
      case 'accounts': json = [account]; break
      case 'accounts/summary': json = { accounts: [account], total_accounts: 1, active_accounts: 1 }; break
      case 'analytics/dashboard': {
        const missing = { value: null, is_available: false, change_percent: null, trend: 'stable' }
        json = { total_revenue: missing, total_orders: missing, total_units: missing, total_ad_spend: missing,
          roas: missing, acos: missing, active_asins: 0, period_start: start, period_end: end }
        break
      }
      case 'analytics/product-trends':
        json = { products: [], rising_products: [], declining_products: [], summary: { eligible_products: 0 } }
        break
      case 'analytics/per-product-performance': {
        const items = responses.hasRetailSale === false ? [] : [{
          asin, title: 'Sample product', total_units: 12, total_revenue: 144,
          current_bsr: null, total_orders: null, avg_price: 12,
        }]
        json = { items, total: items.length, currency: 'EUR' }
        break
      }
      case 'analytics/ads-vs-organic': json = { summary: {}, time_series: [], retail_coverage: 'none', ads_coverage: 'none' }; break
      case 'analytics/comparison':
        json = { period_1: { start, end }, period_2: { start: '2026-02-22', end: '2026-02-28' },
          metrics: [responses.comparison], daily_series: [] }
        break
      case 'analytics/returns':
        if (url.searchParams.get('asin') !== asin || url.searchParams.get('date_from') !== start
          || url.searchParams.get('date_to') !== end || !url.searchParams.getAll('account_ids').includes(account.id)) {
          await route.fulfill({ status: 422, json: { detail: 'Unexpected product scope' } })
          return
        }
        json = { summary: responses.product, return_rate_over_time: [], reason_breakdown: [],
          top_asins_by_returns: [], top_asins_by_return_rate: [] }
        break
    }
    await route.fulfill({ json })
  })
  await page.goto(target)
}

const previousOnly: ComparisonMetric = {
  metric_name: 'returns', label: 'Returns', format: 'number', current_value: null, previous_value: 7,
  current_coverage: 'none', previous_coverage: 'full', current_missing_marketplaces: ['FR'],
  previous_missing_marketplaces: [], is_available: false, unavailable_reason: 'missing_data_source',
  change_percent: null, trend: 'stable',
}

test('Dashboard keeps a verified prior return count when the current period is unavailable', async ({ page }) => {
  await openPage(page, '/', { comparison: previousOnly })
  const metric = page.getByText('Unità rese registrate', { exact: true }).locator('..')
  await expect(metric.getByText('n/d', { exact: true })).toBeVisible()
  await expect(metric.getByText('vs 7', { exact: true })).toBeVisible()
  await expect(metric.getByText('Corrente · dati mancanti per FR', { exact: true })).toBeVisible()
  await expect(metric).not.toContainText('%')
})

test('Dashboard labels a partial current return count and retains a prior reported zero', async ({ page }) => {
  await openPage(page, '/', { comparison: { ...previousOnly, current_value: 3, previous_value: 0,
    current_coverage: 'partial', current_missing_marketplaces: [], is_available: true, unavailable_reason: null } })
  const metric = page.getByText('Unità rese registrate', { exact: true }).locator('..')
  await expect(metric.getByText('3', { exact: true })).toBeVisible()
  await expect(metric.getByText('vs 0', { exact: true })).toBeVisible()
  await expect(metric.getByText('Corrente · copertura parziale', { exact: true })).toBeVisible()
  await expect(metric).not.toContainText('%')
})

const partial: ReturnsSummary = {
  coverage: 'partial', total_returns: 4, missing_marketplaces: ['FR'], sources: ['unknown'],
  denominator_sources: ['vendor_shipped'], return_rate: null, return_rate_available: false,
  top_reason: null, unique_asins: 1, total_ordered_units: 12,
}

test('single-ASIN returns describe a partial subtotal with an unknown historical source', async ({ page }) => {
  await openPage(page, '/analytics/product/' + asin, { product: partial })
  const count = page.getByText('Unità rese registrate', { exact: true }).locator('..')
  await expect(count.getByText('4', { exact: true })).toBeVisible()
  await expect(page.getByText(/Il subtotale comprende solo i resi documentati/)).toBeVisible()
  await expect(page.getByText(/Fonti dei resi registrati.*vista storica non verificata/)).toBeVisible()
  await expect(page.getByText('Dati sui resi mancanti per FR.')).toBeVisible()
  await expect(page.getByText('Tasso di reso', { exact: true }).locator('..')).not.toContainText('%')
})

test('single-ASIN returns leave the count unavailable when there is no source evidence', async ({ page }) => {
  await openPage(page, '/analytics/product/' + asin, { product: {
    coverage: 'none', total_returns: null, missing_marketplaces: ['FR'], sources: [],
    denominator_sources: [], return_rate: null, return_rate_available: false,
    top_reason: null, unique_asins: 0, total_ordered_units: 0,
  } })
  const count = page.getByText('Unità rese registrate', { exact: true }).locator('..')
  await expect(count.getByText('n/d', { exact: true })).toBeVisible()
  await expect(page.getByText('Nessun dato verificato sui resi per questa selezione.')).toBeVisible()
})

test('single-ASIN returns remain visible when the original sale falls outside the selected period', async ({ page }) => {
  await openPage(page, '/analytics/product/' + asin, {
    hasRetailSale: false,
    product: { ...partial, denominator_sources: [], total_ordered_units: null },
  })
  await expect(page.getByText('Nessuna vendita registrata per questo prodotto nel periodo selezionato.')).toBeVisible()
  const count = page.getByText('Unità rese registrate', { exact: true }).locator('..')
  await expect(count.getByText('4', { exact: true })).toBeVisible()
  await expect(page.getByText(/Fonti dei resi registrati.*vista storica non verificata/)).toBeVisible()
})
