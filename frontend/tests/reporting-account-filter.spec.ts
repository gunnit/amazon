import { expect, test, type Page } from '@playwright/test'

const organizationId = '20000000-0000-4000-8000-000000000001'
const profile = (index: number, country: string, name = `Vendor Europe ${country}`) => ({
  id: `10000000-0000-4000-8000-00000000000${index}`, organization_id: organizationId,
  reporting_group: name === `Vendor Europe ${country}` ? 'NORTHWIND' : null,
  account_name: name, account_type: 'vendor', marketplace_country: country, is_active: true,
})
const italy = profile(1, 'IT')
const germany = profile(2, 'DE')
const spain = profile(3, 'ES')
const france = profile(4, 'FR')
const other = profile(5, 'IT', 'Vendor Europe IT Extra')
const markets = [italy, germany, spain, france]
const period = { datePreset: 'custom', customStartDate: '2026-11-01', customEndDate: '2026-11-30', reportsGroupBy: 'month' }

async function openOverview(page: Page, {
  accounts = [...markets, other], accountIds = [] as string[], query = '',
} = {}) {
  await page.addInitScript((state) => {
    localStorage.setItem('access_token', 'local-test-token')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'en' }, version: 0 }))
    if (!sessionStorage.getItem('inthezon-filters')) {
      sessionStorage.setItem('inthezon-filters', JSON.stringify({ state, version: 0 }))
    }
  }, { ...period, accountIds })
  const writes: string[] = []
  const salesRequests: string[][] = []
  const adsRequests: string[][] = []
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const ids = url.searchParams.getAll('account_ids').sort()
    if (request.method() !== 'GET' && url.pathname.startsWith('/api/v1/accounts')) writes.push(request.url())
    let json: unknown = []
    switch (url.pathname) {
      case '/api/v1/auth/me':
        json = { id: italy.id, email: 'qa@example.test', full_name: 'QA', is_active: true }
        break
      case '/api/v1/auth/organization':
        json = { id: organizationId, name: 'QA', slug: 'qa', timezone: 'Europe/Rome', role: 'admin' }
        break
      case '/api/v1/accounts':
        json = accounts
        break
      case '/api/v1/accounts/summary':
        json = { total_accounts: accounts.length, active_accounts: accounts.length,
          accounts: accounts.map(account => ({ ...account, sync_status: 'success',
            total_sales_30d: 10 * Number(account.id.slice(-1)), total_units_30d: 2, active_asins: 3 })) }
        break
      case '/api/v1/analytics/comparison':
        json = { metrics: [], period_1: { start: '2026-11-01', end: '2026-11-30' },
          period_2: { start: '2026-10-01', end: '2026-10-31' } }
        break
      case '/api/v1/reports/sales/aggregated': {
        salesRequests.push(ids)
        const selected = accounts.filter((account) => !ids.length || ids.includes(account.id))
        const revenue = selected.reduce((sum, account) => sum + 10 * Number(account.id.slice(-1)), 0)
        json = [{ date: period.customStartDate, total_units: 1, total_orders: null, total_sales: revenue,
          currency: 'EUR', shipped_account_days: selected.length * 30 }]
        break
      }
      case '/api/v1/analytics/dashboard': {
        const metric = { value: 10, is_available: true, trend: 'stable' }
        json = { currency: 'EUR', total_revenue: metric, total_units: metric, total_orders: metric,
          total_ad_spend: metric, roas: metric, acos: metric, average_order_value: metric,
          conversion_rate: metric, return_rate: metric }
        break
      }
      case '/api/v1/analytics/product-trends':
        json = { products: [], rising_products: [], declining_products: [], summary: { eligible_products: 0 },
          insights: { summary: '', key_trends: [], risks: [], opportunities: [], recommendations: [] } }
        break
      case '/api/v1/analytics/advertising':
        adsRequests.push(ids)
        json = { campaigns: [], top_campaigns: [] }
        break
    }
    await route.fulfill({ json })
  })
  await page.goto('/performance?tab=overview' + query)
  return { salesRequests, adsRequests, writes }
}

const countryButton = (page: Page) => page.getByRole('button', { name: /^NORTHWIND country/ })
const revenue = (page: Page) => page.getByText('Total Revenue', { exact: true }).locator('..')

test('NORTHWIND totals and individual countries use real profile IDs across reports', async ({ page }) => {
  const { salesRequests, adsRequests, writes } = await openOverview(page)
  await page.getByRole('button', { name: 'All accounts', exact: true }).click()
  const group = page.getByRole('checkbox', { name: 'NORTHWIND', exact: true })
  await expect(group).toBeVisible()
  await expect(page.getByRole('checkbox', { name: /Vendor Europe/ })).toHaveCount(1)
  await expect(page.getByRole('checkbox', { name: /Vendor Europe IT Extra/ })).toBeVisible()
  await group.click()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'NORTHWIND', exact: true })).toBeVisible()
  await expect(revenue(page)).toContainText('100,00')
  await expect(page.getByRole('button', { name: 'NORTHWIND country, All countries' })).toBeVisible()
  expect(salesRequests.at(-1)).toEqual(markets.map((market) => market.id))

  await countryButton(page).click()
  await page.getByRole('button', { name: 'Only Germany', exact: true }).click()
  await page.keyboard.press('Escape')
  await expect(revenue(page)).toContainText('20,00')
  expect(salesRequests.at(-1)).toEqual([germany.id])
  await page.goto('/advertising')
  await countryButton(page).click()
  await expect(page.getByRole('checkbox', { name: 'Germany', exact: true })).toBeChecked()
  expect(adsRequests.at(-1)).toEqual([germany.id])
  await page.getByRole('button', { name: 'All countries', exact: true }).click()
  await expect.poll(() => adsRequests.at(-1)).toEqual(markets.map((market) => market.id))
  expect(writes).toEqual([])
})

test('changing countries retains a saved mixed selection and its date settings', async ({ page }) => {
  const { salesRequests } = await openOverview(page, { accountIds: [other.id, spain.id, france.id] })
  await expect(revenue(page)).toContainText('120,00')
  await countryButton(page).click()
  await expect(page.getByRole('checkbox', { name: 'France', exact: true })).toBeChecked()
  await page.getByRole('checkbox', { name: 'Spain', exact: true }).click()
  await page.keyboard.press('Escape')
  await expect(revenue(page)).toContainText('90,00')
  expect(salesRequests.at(-1)).toEqual([france.id, other.id])
  await page.getByRole('button', { name: '2 accounts', exact: true }).click()
  await page.getByRole('checkbox', { name: 'NORTHWIND', exact: true }).click()
  await page.keyboard.press('Escape')
  await expect(revenue(page)).toContainText('50,00')
  await expect(countryButton(page)).toHaveCount(0)
  const saved = await page.evaluate(() => JSON.parse(sessionStorage.getItem('inthezon-filters')!).state)
  expect(saved).toMatchObject({ ...period, accountIds: [other.id] })
})

test('a single-country link remains scoped until the country changes', async ({ page }) => {
  await openOverview(page, { query: '&account_id=' + italy.id })
  await expect(revenue(page)).toContainText('10,00')
  await countryButton(page).click()
  await expect(page.getByRole('checkbox', { name: 'Italy', exact: true })).toBeChecked()
  await page.getByRole('button', { name: 'Only France', exact: true }).click()
  await expect(page).not.toHaveURL(/account_id=/)
  await page.reload()
  await expect(revenue(page)).toContainText('40,00')
})

test('ambiguous duplicate Vendor profiles stay individually selectable', async ({ page }) => {
  await openOverview(page, { accounts: [...markets, profile(6, 'IT')] })
  await page.getByRole('button', { name: 'All accounts', exact: true }).click()
  await expect(page.getByRole('checkbox', { name: /Vendor Europe/ })).toHaveCount(5)
  await expect(page.getByRole('checkbox', { name: /NORTHWIND/ })).toHaveCount(0)
})

test('export country edits are local to the dialog, and cancel restores the four markets', async ({ page }) => {
  const accountIds = markets.map(market => market.id)
  await openOverview(page, { accountIds })
  const exports: string[][] = []
  await page.route('**/api/v1/exports/excel-bundle*', route => {
    exports.push(new URL(route.request().url()).searchParams.getAll('account_ids').sort())
    return route.fulfill({ contentType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', body: 'test workbook' })
  })
  await page.getByRole('tab', { name: 'Export', exact: true }).click()
  const open = page.getByRole('tabpanel', { name: 'Export' }).getByRole('button', { name: 'Export', exact: true })
  const dialog = page.getByRole('dialog', { name: 'Export Report' })
  const country = dialog.getByRole('button', { name: /^NORTHWIND country/ })
  await open.click()
  await expect(dialog.getByRole('button', { name: 'NORTHWIND', exact: true })).toBeVisible()
  await country.click()
  await page.getByRole('button', { name: 'Only Germany' }).click()
  await expect(country).toHaveText('Germany')
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toBeHidden()
  expect(exports).toEqual([])

  for (const narrow of [false, true]) {
    await open.click()
    await expect(country).toHaveText('All countries')
    if (narrow) {
      await country.click()
      await page.getByRole('button', { name: 'Only Spain' }).click()
    }
    const download = page.waitForEvent('download')
    await dialog.getByRole('button', { name: 'Export', exact: true }).click()
    await download
    await expect(dialog).toBeHidden()
  }
  expect(exports).toEqual([accountIds, [spain.id]])
  await page.getByRole('tab', { name: 'Overview', exact: true }).click()
  await expect(revenue(page)).toContainText('100,00')
})

test('single-profile PowerPoints require a country before submitting NORTHWIND', async ({ page }) => {
  const accountIds = markets.map(market => market.id)
  await openOverview(page, { accountIds })
  const requests: unknown[] = []
  await page.route('**/api/v1/reports/quarterly', route => {
    const data = route.request().postDataJSON()
    requests.push(data)
    const filename = `report-${data.report_mode}-${data.start_date}-${data.end_date}.pptx`
    return route.fulfill({
      contentType: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
      headers: { 'Access-Control-Expose-Headers': 'Content-Disposition', 'Content-Disposition': `attachment; filename="${filename}"` },
      body: 'fixture report',
    })
  })
  for (const [title, mode, label, id] of [
    ['Monthly report', 'monthly', 'Germany', germany.id],
    ['Competitor analysis', 'strategy', 'France', france.id],
  ]) {
    await page.goto('/performance?tab=export')
    await page.getByRole('radio', { name: title }).check()
    const country = page.getByRole('combobox', { name: 'NORTHWIND country', exact: true })
    const generate = page.getByRole('button', { name: 'Download PowerPoint' })
    await expect(country).toHaveValue('')
    await expect(generate).toBeDisabled()
    await country.selectOption({ label })
    await expect(generate).toBeEnabled()
    const download = page.waitForEvent('download')
    await generate.click()
    await download
    expect(requests.at(-1)).toMatchObject({ report_mode: mode, account_ids: [id] })
  }
  expect(requests).toHaveLength(2)
  const saved = await page.evaluate(() => JSON.parse(sessionStorage.getItem('inthezon-filters')!).state)
  expect(saved).toMatchObject({ ...period, accountIds })
})

test('matching names without an organization group retain separate account checkboxes', async ({ page }) => {
  await openOverview(page, { accounts: markets.map(account => ({ ...account, reporting_group: null })) })
  await page.getByRole('button', { name: 'All accounts', exact: true }).click()
  await expect(page.getByRole('checkbox', { name: /Vendor Europe/ })).toHaveCount(4)
  await expect(countryButton(page)).toHaveCount(0)
})

test('last country cannot widen a selection and a second country can be added', async ({ page }) => {
  const { salesRequests } = await openOverview(page, { accountIds: [france.id] })
  await countryButton(page).click()
  await expect(page.getByRole('checkbox', { name: 'France', exact: true })).toBeDisabled()
  await page.getByRole('checkbox', { name: 'Italy', exact: true }).click()
  await expect(revenue(page)).toContainText('50,00')
  expect(salesRequests.at(-1)).toEqual([italy.id, france.id])
})

test('dashboard group opens the combined view and keeps the original country links', async ({ page }) => {
  await openOverview(page)
  await page.goto('/')
  const card = page.getByText('NORTHWIND', { exact: true }).locator('../..')
  await expect(card).toContainText('100,00')
  await expect(card.getByRole('link', { name: 'ES' })).toHaveAttribute('href', '/?account=' + spain.id)
  await card.getByRole('button', { name: /All countries/ }).click()
  await expect(countryButton(page)).toHaveText('All countries')
  const saved = await page.evaluate(() => JSON.parse(sessionStorage.getItem('inthezon-filters')!).state)
  expect(saved).toMatchObject({ ...period, accountIds: markets.map(market => market.id) })
})
