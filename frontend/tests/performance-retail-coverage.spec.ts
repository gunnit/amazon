import { expect, test, type Page } from '@playwright/test'

const start = '2026-01-01'
const end = '2026-03-31'
const accountId = '10000000-0000-4000-8000-000000000001'
const secondAccountId = '10000000-0000-4000-8000-000000000003'
const organizationId = '20000000-0000-4000-8000-000000000002'
const missing = { value: 0, is_available: false, trend: 'stable' }
const row = (date: string, units: number, revenue: number, currency = 'EUR') => ({
  date, total_units: units, total_sales: revenue, total_orders: null, currency, shipped_account_days: 1,
})

async function openOverview(page: Page, sales: ReturnType<typeof row>[], missingMarkets: string[], query = '') {
  await page.addInitScript(({ start, end }) => {
    localStorage.setItem('access_token', 'local-test-token')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({
      state: { datePreset: 'custom', customStartDate: start, customEndDate: end, reportsGroupBy: 'month' },
      version: 0,
    }))
  }, { start, end })
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let json: unknown = []
    if (path === '/api/v1/auth/me') {
      json = { id: accountId, email: 'qa@example.test', full_name: 'QA', is_active: true }
    } else if (path === '/api/v1/auth/organization') {
      json = { id: organizationId, name: 'QA', slug: 'qa', timezone: 'Europe/Rome', role: 'admin' }
    } else if (path === '/api/v1/accounts') {
      const markets = sales.some((item) => item.currency === 'GBP') ? ['FR', 'GB'] : ['FR']
      json = markets.map((country, index) => ({
        id: index ? secondAccountId : accountId, account_name: `Vendor ${country}`,
        account_type: 'vendor', marketplace_country: country, is_active: true,
      }))
    } else if (path === '/api/v1/reports/sales/aggregated') {
      const ids = new URL(route.request().url()).searchParams.getAll('account_ids')
      json = sales.filter((item) => !ids.length || ids.includes(item.currency === 'GBP' ? secondAccountId : accountId))
    } else if (path === '/api/v1/analytics/dashboard') {
      json = { average_order_value: missing, conversion_rate: missing, return_rate: missing,
        missing_retail_marketplaces: missingMarkets, active_asins: 0 }
    } else if (path === '/api/v1/analytics/product-trends') {
      json = { products: [], summary: { eligible_products: 0 },
        insights: { summary: '', key_trends: [], risks: [], opportunities: [], recommendations: [] } }
    }
    await route.fulfill({ json })
  })
  await page.goto('/performance?tab=overview' + query)
}

test('Vendor overview explains missing marketplace access and leaves unavailable values blank', async ({ page }) => {
  await openOverview(page, [], ['FR'])
  await expect(page.getByText('Unità vendute', { exact: true }).locator('..')).toContainText('n/d')
  const summary = page.getByRole('region', { name: 'Riepilogo prestazioni' })
  await expect(summary).toContainText('0 / 90')
  await expect(summary.getByText('Valore medio per riga d’ordine', { exact: true })).toHaveCount(0)
  await expect(summary.getByText('Ricavo medio per unità spedita')).toHaveCount(0)
  await expect(page.getByText(/Amazon ha negato.*FR/)).toBeVisible()
})

test('per-product advertising explains the advertised ASIN and attribution windows', async ({ page }) => {
  await openOverview(page, [row(start, 1, 20)], [])
  await page.getByRole('tab', { name: 'Per ASIN', exact: true }).click()
  await expect(page.getByText(/ASIN pubblicizzato.*Sponsored Products e Sponsored Display/)).toBeVisible()
  await page.getByText('Finestre di attribuzione Ads', { exact: true }).click()
  await expect(page.getByText(/7 giorni.*Seller.*14.*Vendor/)).toBeVisible()
  await expect(page.getByText(/Sponsored Display.*visualizzazione/)).toBeVisible()
})

test('a linked account can be changed and Vendor sales support weekly and daily totals', async ({ page }) => {
  await openOverview(page, [row(start, 3, 17), row(start, 4, 29, 'GBP')], [], '&account_id=' + accountId)
  const revenue = page.getByText('Fatturato nei report disponibili', { exact: true }).locator('..')
  await expect(revenue).toContainText('17,00')
  await page.getByRole('button', { name: 'Vendor FR', exact: true }).click()
  await page.getByRole('button', { name: 'Cancella', exact: true }).click()
  await page.getByRole('checkbox', { name: /Vendor GB/ }).click()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'Vendor GB', exact: true })).toBeVisible()
  await expect(revenue).toContainText('29,00')
  await expect(revenue).not.toContainText('17,00')
  for (const [label, group] of [['Settimana', 'week'], ['Giorno', 'day']]) {
    const request = page.waitForRequest((req) => {
      const url = new URL(req.url())
      return url.pathname.endsWith('/sales/aggregated') && url.searchParams.get('account_ids') === secondAccountId
        && (url.searchParams.get('group_by') ?? 'day') === group
    })
    await page.getByRole('combobox').filter({ hasText: /Mese|Settimana/ }).click()
    await page.getByRole('option', { name: label, exact: true }).click()
    await request
  }
})

test('Performance retains real zeroes and native currencies without inventing a missing month', async ({ page }) => {
  await openOverview(page, [row(start, 0, 0), row('2026-03-01', 2, 17), row('2026-03-01', 4, 29, 'GBP')], [])
  const revenue = page.getByText('Fatturato nei report disponibili', { exact: true }).locator('..')
  await expect(revenue).toContainText(/17,00/)
  await expect(revenue).toContainText(/29,00/)
  await expect(revenue).not.toContainText(/46,00/)
  await expect(page.getByText(/Il grafico mostra le unità vendute/)).toBeVisible()
  const detail = page.getByRole('table').filter({ hasText: 'Fatturato' }).first()
  await expect(detail.getByRole('row').filter({ hasText: /gen.*2026/ })).toContainText(/0,00/)
  await expect(detail.getByRole('row').filter({ hasText: /mar.*2026/ })).toHaveCount(2)
  await expect(detail.getByRole('row').filter({ hasText: /feb.*2026/ })).toHaveCount(0)
})
