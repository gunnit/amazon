import { expect, test, type Page } from '@playwright/test'

const id = '00000000-1111-4111-8111-000000000021'
const other = '00000000-1111-4111-8111-000000000022'
const missing = { value: 0, is_available: false }
const metric = (value: number) => ({ value, is_available: true })
const vendorKpis = {
  average_order_value: missing, conversion_rate: missing, return_rate: missing, active_asins: 5,
  average_unit_revenue: 3.75, units_per_reporting_day: 2.5, currency: 'EUR',
}
async function open(page: Page, kind: 'seller' | 'vendor' | 'mixed', kpis: object, options: {
  salesDown?: boolean
  waitForTop?: Promise<void>
} = {}) {
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'test-only')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { datePreset: 'custom',
      customStartDate: '2026-11-01', customEndDate: '2026-11-03' }, version: 0 }))
  })
  const profiles = [
    { id, account_name: 'Test Italia', account_type: 'vendor', marketplace_country: 'IT', is_active: true },
    { id: other, account_name: 'Seller Italia', account_type: 'seller', marketplace_country: 'IT', is_active: true },
  ]
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname.slice('/api/v1/'.length)
    let json: unknown = []
    if (path === 'auth/me') json = { id, email: 'admin@example.test', full_name: 'QA', is_active: true }
    if (path === 'auth/organization') json = { id, name: 'QA', my_role: 'admin', timezone: 'Europe/Rome' }
    if (path === 'accounts') json = profiles.filter(a => a.account_type === kind || kind === 'mixed')
    if (path === 'analytics/top-performers') await options.waitForTop
    if (path === 'analytics/dashboard') json = kpis
    if (path === 'analytics/product-trends') json = { products: [], summary: { eligible_products: 0 },
      insights: { summary: '', key_trends: [], risks: [], opportunities: [], recommendations: [] } }
    if (path === 'reports/sales/aggregated') {
      if (options.salesDown) return route.fulfill({ status: 502, json: {} })
      const scope = url.searchParams.get('account_ids')
      const units = kind !== 'mixed' || scope === id ? 5 : scope === other ? 7 : 12
      json = [{ date: '2026-11-01', total_units: units, total_sales: 18.75, currency: 'EUR',
        total_orders: null, shipped_account_days: 2, reported_account_days: 2 }]
    }
    if (path === 'history/coverage') json = [{ account_id: id, kind: 'vendor', name: 'Test Italia',
      market: 'IT', can_import: true, ads_connected: true, sections: [] }]
    if (path.endsWith('/archive')) json = route.request().method() === 'GET'
      ? { vendor_sourcing: ['date', 'asin'] }
      : { rows: 1, days: 1, start: '2026-11-02', end: '2026-11-02', sha256: 'test', applied: false }
    await route.fulfill({ json })
  })
  await page.goto('/performance?tab=overview')
  return page.getByRole('region', { name: 'Riepilogo prestazioni' })
}

test('Vendor shows measured shipment metrics and coverage while secondary charts are pending', async ({ page }) => {
  let release!: () => void
  const waitForTop = new Promise<void>(resolve => { release = resolve })
  try {
    const summary = await open(page, 'vendor', vendorKpis, { waitForTop })
    await expect(page.getByText('Unità vendute', { exact: true })).toBeVisible()
    await expect(summary).toContainText('3,75')
    await expect(summary).toContainText('2,50')
    await expect(summary).toContainText('2 / 3')
    await expect(summary).not.toContainText('n/d')
    await expect(summary.getByText('Valore medio per riga d’ordine', { exact: true })).toHaveCount(0)
    await expect(summary).toContainText(/resi/i)
  } finally { release() }
})

test('Seller shows average value per order line and verified zeroes, even for conversion and returns', async ({ page }) => {
  const summary = await open(page, 'seller', { ...vendorKpis, average_order_value: metric(27.54),
    conversion_rate: metric(0), return_rate: metric(0) })
  await expect(summary.getByText('Valore medio per riga d’ordine', { exact: true }).locator('..')).toContainText('27,54')
  await expect(summary.getByText('0,0%', { exact: true })).toHaveCount(2)
  await expect(summary).not.toContainText('n/d')
})

test('Seller with incomplete traffic uses reported days and explains missing rates', async ({ page }) => {
  const summary = await open(page, 'seller', { ...vendorKpis, average_order_value: metric(27.54),
    conversion_rate: { ...missing, unavailable_reason: 'incomplete_traffic_data' } })
  await expect(summary.getByText('Valore medio per riga d’ordine', { exact: true }).locator('..')).toContainText('27,54')
  await expect(summary).toContainText('2,50')
  await expect(summary).toContainText(/sessioni/i)
  await expect(summary).not.toContainText('n/d')
})

test('mixed profiles retain separate Seller and Vendor unit figures', async ({ page }) => {
  const summary = await open(page, 'mixed', { ...vendorKpis, average_unit_revenue: null, units_per_reporting_day: null })
  await expect(summary.getByText('Unità Seller', { exact: true }).locator('..')).toContainText('7')
  await expect(summary.getByText('Unità spedite Vendor', { exact: true }).locator('..')).toContainText('5')
  await expect(summary).not.toContainText('n/d')
})

test('sales failure still lets admins review the selected Vendor CSV without importing it', async ({ page }) => {
  await open(page, 'vendor', vendorKpis, { salesDown: true })
  await expect(page.getByText(/Impossibile caricare il report vendite/)).toBeVisible()
  await page.locator('summary').filter({ hasText: 'Copertura dello storico' }).click({ timeout: 3500 })
  await page.getByText('Test Italia · IT · vendor').click()
  await page.getByText('Recupera dati da export Amazon').click()
  await expect(page.getByLabel('Fonte', { exact: true })).toHaveValue('vendor_sourcing')
  await page.locator('input[type=file]').setInputFiles({ name: 'report.csv', mimeType: 'text/csv',
    buffer: Buffer.from('date,asin\n2026-11-02,__DAILY_TOTAL__\n') })
  const sent = page.waitForRequest(req => req.method() === 'POST' && req.url().includes('/history/' + id + '/archive'))
  await page.getByRole('button', { name: 'Verifica file' }).click()
  expect(new URL((await sent).url()).search).toBe('?source=vendor_sourcing')
  await expect(page.getByRole('button', { name: 'Confermo i dati completi e importo' })).toBeVisible()
  await expect(page.getByText('Unità vendute', { exact: true })).toHaveCount(0)
})
