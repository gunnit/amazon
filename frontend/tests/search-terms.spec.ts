import { expect, test, type Page } from '@playwright/test'

const seller = '30000000-0000-4000-8000-000000000001'
const vendor = '30000000-0000-4000-8000-000000000002'
const asin = 'B0EXAMPLE1'
const term = {
  account_id: seller, is_active: true, marketplace_country: 'IT', asin, department: 'Casa', search_term: 'caffè filtro',
  week_start: '2026-12-06', week_end: '2026-12-12', search_frequency_rank: 42, rank: 2,
  click_share: 12.34, conversion_share: 0,
}

async function setup(page: Page, accountIds: string[], language = 'it') {
  await page.addInitScript(({ accountIds, language }) => {
    localStorage.setItem('access_token', 'fixture-token')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language }, version: 0 }))
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: {
      accountIds, datePreset: 'custom', customStartDate: '2026-12-01', customEndDate: '2026-12-15',
    }, version: 0 }))
  }, { accountIds, language })
  const data: Record<string, unknown> = {
    'auth/me': { id: seller, email: 'qa@example.test', full_name: 'QA', is_active: true },
    'auth/organization': { id: seller, name: 'QA', my_role: 'admin' },
    accounts: [
      { id: seller, account_name: 'Test Seller', account_type: 'seller', marketplace_country: 'IT', is_active: true },
      { id: vendor, account_name: 'Test Vendor', account_type: 'vendor', marketplace_country: 'DE', is_active: true },
    ],
    'analytics/per-product-performance': { items: [], total: 0 },
    'analytics/product-trends': { products: [], summary: { eligible_products: 0 } },
    'analytics/returns': { summary: {}, return_rate_over_time: [] },
    'analytics/ads-vs-organic': { summary: {}, time_series: [] },
  }
  await page.route('https://fonts.googleapis.com/**', route => route.fulfill({ contentType: 'text/css', body: '' }))
  await page.route('**/api/v1/**', route => route.fulfill({ json: data[new URL(route.request().url()).pathname.slice(8)] ?? [] }))
}

test('weekly terms respect the selected accounts, search and page on the server, then link to ASIN detail', async ({ page }) => {
  await setup(page, [seller, vendor])
  const requests: URLSearchParams[] = []
  await page.route('**/analytics/search-terms?*', route => {
    expect(route.request().method()).toBe('GET')
    const params = new URL(route.request().url()).searchParams
    requests.push(params)
    const filtered = !!params.get('q') || !!params.get('asin')
    const items = filtered ? [term] : params.get('offset') === '0'
      ? Array.from({ length: 15 }, (_, i) => ({ ...term, search_term: i ? 'altri termini ' + i : term.search_term }))
      : [{ ...term, search_term: 'teiera', rank: null, search_frequency_rank: null, click_share: null, conversion_share: null }]
    return route.fulfill({ json: { items, total: filtered ? 1 : 16 } })
  })
  await page.goto('/performance?tab=search-terms')
  await expect(page.getByRole('tab', { name: 'Termini di ricerca' })).toHaveAttribute('aria-selected', 'true')
  const panel = page.getByRole('region', { name: 'Termini di ricerca' })
  await expect(panel).toContainText('Amazon Brand Analytics')
  const row = panel.getByRole('row').filter({ hasText: term.search_term })
  await expect(row).toContainText('Casa')
  await expect(row).toContainText('Test Seller')
  await expect(row).toContainText('IT')
  await expect(row.locator('time')).toHaveCount(2)
  await expect(row.locator('time').first()).toHaveAttribute('datetime', term.week_start)
  await expect(row.locator('time').last()).toHaveAttribute('datetime', term.week_end)
  await expect(row.getByRole('cell', { name: '12,34%' })).toBeVisible()
  await expect(row.getByRole('cell', { name: '0%' })).toBeVisible()
  expect(requests[0].getAll('account_ids')).toEqual([seller, vendor])
  expect(Object.fromEntries(requests[0])).toMatchObject({
    start_date: '2026-12-01', end_date: '2026-12-15', limit: '15', offset: '0',
  })
  expect(requests[0].has('asin')).toBeFalsy()
  await panel.getByRole('button', { name: 'Successiva' }).click()
  await expect(panel.getByRole('row').filter({ hasText: 'teiera' }).getByText('—', { exact: true })).toHaveCount(4)
  expect(requests.at(-1)?.get('offset')).toBe('15')
  const query = panel.getByRole('searchbox')
  await query.fill('  caffè  ')
  await query.press('Enter')
  await expect(row).toBeVisible()
  expect(requests.at(-1)?.get('q')).toBe('caffè')
  expect(requests.at(-1)?.get('offset')).toBe('0')
  await row.getByRole('link', { name: asin }).click()
  await expect(page).toHaveURL(new RegExp('/analytics/product/' + asin))
  await expect(page.getByRole('heading', { name: asin, exact: true })).toBeVisible()
  await expect(panel.getByText(term.search_term)).toBeVisible()
  await expect(panel.getByRole('columnheader', { name: 'ASIN' })).toHaveCount(0)
  expect(requests.at(-1)?.get('asin')).toBe(asin)
  expect(requests.at(-1)?.has('q')).toBeFalsy()
  expect(requests.at(-1)?.getAll('account_ids')).toEqual([seller, vendor])
})

test('mobile search terms page restarts pagination when dates change and keeps long terms within the table', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await setup(page, [seller])
  const offsets: string[] = []
  await page.route('**/analytics/search-terms?*', route => {
    const params = new URL(route.request().url()).searchParams
    const offset = params.get('offset')!
    offsets.push(offset)
    const row = { ...term, search_term: offset === '0' ? 'filtro'.repeat(70) : 'teiera' }
    return route.fulfill({ json: { items: [row], total: 16 } })
  })
  await page.goto('/performance?tab=search-terms')
  const panel = page.getByRole('region', { name: 'Termini di ricerca' })
  await expect(panel.getByText('filtro'.repeat(70))).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await panel.getByRole('button', { name: 'Successiva' }).click()
  await expect(panel.getByText('teiera')).toBeVisible()
  await page.getByRole('combobox').first().click()
  await page.getByRole('option', { name: 'Ultimi 30 giorni' }).click()
  await expect(panel.getByText('filtro'.repeat(70))).toBeVisible()
  expect(offsets).toEqual(['0', '15', '0'])
})

test('product page shows weekly terms even without sales and distinguishes a failed request from an empty result', async ({ page }) => {
  await setup(page, [], 'en')
  let down = true
  await page.route('**/analytics/search-terms?*', route => {
    const params = new URL(route.request().url()).searchParams
    expect(params.get('asin')).toBe(asin)
    expect(params.has('account_ids')).toBeFalsy()
    return route.fulfill({ status: down ? 503 : 200, json: down ? {} : { items: [], total: 0 } })
  })
  await page.goto('/analytics/product/' + asin)
  const panel = page.getByRole('region', { name: 'Search terms' })
  await expect(panel.getByRole('alert')).toContainText('search terms')
  await expect(panel.getByText(/No search terms/)).toHaveCount(0)
  down = false
  await panel.getByRole('button', { name: 'Try again' }).click()
  await expect(panel).toContainText('No search terms')
  await expect(panel).toContainText('Sunday')
  await expect(panel).toContainText('Seller')
  await expect(panel.getByRole('table')).toHaveCount(0)
})

test('Vendor empty state explains Seller coverage without inventing metrics', async ({ page }) => {
  await setup(page, [vendor])
  await page.route('**/analytics/search-terms?*', route => route.fulfill({ json: { items: [], total: 0 } }))
  await page.goto('/performance?tab=search-terms')
  const panel = page.getByRole('region', { name: 'Termini di ricerca' })
  await expect(panel).toContainText('Nessun termine')
  await expect(panel).toContainText('Seller')
  await expect(panel).not.toContainText('0%')
})

test('inactive search results require an opt-in and display catalog status', async ({ page }) => {
  await setup(page, [seller])
  const scopes: (string | null)[] = []
  await page.route('**/analytics/search-terms?*', route => {
    const scope = new URL(route.request().url()).searchParams.get('include_inactive')
    scopes.push(scope)
    const items = scope === 'true' ? [{ ...term, is_active: false }] : []
    return route.fulfill({ json: { items, total: items.length } })
  })
  await page.goto('/performance?tab=search-terms')
  const panel = page.getByRole('region', { name: 'Termini di ricerca' })
  await expect.poll(() => scopes).toEqual(['false'])
  await panel.getByRole('checkbox', { name: /Includi i prodotti/ }).check()
  await expect(panel.getByRole('row').filter({ hasText: term.search_term })).toContainText('Inattivo')
  expect(scopes.at(-1)).toBe('true')
})

test('keyboard navigation to product detail and back preserves the exact SKU and page', async ({ page }) => {
  await setup(page, [seller])
  const queries: URLSearchParams[] = []
  await page.route('**/analytics/per-product-performance?*', route => {
    const params = new URL(route.request().url()).searchParams
    queries.push(params)
    const item = { asin, sku: 'SKU-42', title: 'SKU result', total_units: 1, total_revenue: 5 }
    return route.fulfill({ json: { items: [{ ...item, title: item.title + ' ' + params.get('offset') }], total: 51, currency: 'EUR' } })
  })
  await page.goto('/performance?tab=per-asin')
  const search = page.getByPlaceholder('Cerca ASIN, SKU, EAN o titolo')
  await search.fill('SKU-42')
  await search.press('Enter')
  await expect.poll(() => queries.at(-1)?.get('search')).toBe('SKU-42')
  await page.getByRole('button', { name: /Successiva/i }).press('Enter')
  await expect(page.getByText('SKU result 50', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: asin, exact: true }).press('Enter')
  await page.getByRole('link', { name: 'Torna ad Analisi' }).press('Enter')
  await expect(search).toHaveValue('SKU-42')
  await expect(page.getByText('SKU result 50', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: asin, exact: true }).press('Enter')
  await expect(page).toHaveURL(new RegExp('/analytics/product/' + asin))
  await page.goBack()
  await expect(search).toHaveValue('SKU-42')
  await expect(page.getByText('SKU result 50', { exact: true })).toBeVisible()
})
