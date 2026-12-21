import { expect, test, type Page } from '@playwright/test'

// Run this panel suite with VITE_VENDOR_ANALYTICS=true on both Vite and Playwright.
test.skip(process.env.VITE_VENDOR_ANALYTICS !== 'true', 'Vendor Analytics is hidden by default')

const vendor = '10000000-0000-4000-8000-000000000011'
const second = '10000000-0000-4000-8000-000000000012'
const seller = '10000000-0000-4000-8000-000000000013'
const inactive = '10000000-0000-4000-8000-000000000014'
const url = '/performance?tab=vendor-insights'
const day = { start_date: '2026-12-03', end_date: '2026-12-03' }
const dateRange = { start_date: day.start_date, end_date: '2026-12-09' }
const aggregate = { ...day, asin: null, glance_views: 100, ordered_units: 10, conversion_pct: 10 }
const rows = [
  aggregate,
  ...Array.from({ length: 16 }, (_, index) => ({
    ...day, asin: 'B0EXAMPLE' + index, glance_views: 0, ordered_units: null, conversion_pct: null,
  })),
]
type Call = { id: string; method: string; params: Record<string, string> }

async function setup(page: Page, role: 'member' | 'admin' | 'viewer', respond: (call: Call) => object, language = 'it') {
  const calls: Call[] = []
  // The reporting day is still the 13th in PST.
  await page.clock.setFixedTime(new Date('2026-12-14T07:30:00Z'))
  await page.addInitScript(lang => {
    localStorage.setItem('access_token', 'fixture-token')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: lang }, version: 0 }))
  }, language)
  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const { pathname, searchParams } = new URL(request.url())
    if (pathname.endsWith('/auth/me')) return route.fulfill({ json: { id: vendor, email: 'qa@example.test' } })
    if (pathname.endsWith('/auth/organization')) return route.fulfill({ json: { id: vendor, name: 'QA', my_role: role } })
    if (pathname.endsWith('/accounts')) return route.fulfill({ json: [vendor, second, seller, inactive].map((id, i) => ({
      id, account_name: ['Vendor Italy', 'Vendor France', 'Seller Italy', 'Inactive'][i],
      marketplace_country: i === 1 ? 'FR' : 'IT', account_type: id === seller ? 'seller' : 'vendor', is_active: id !== inactive,
    })) })
    if (pathname.includes('/reports/vendor-insights/')) {
      const call = { id: pathname.split('/').pop()!, method: request.method(), params: Object.fromEntries(searchParams) }
      calls.push(call)
      return route.fulfill({ json: { kind: call.params.kind, status: 'none', updated_at: null, error: null, rows: [], ...await respond(call) } })
    }
    return route.fulfill({ json: [] })
  })
  return calls
}

test('Vendor requests are manual, scoped to active Vendor accounts and polled by GET only', async ({ page }) => {
  let submitted = false
  const calls = await setup(page, 'member', call => {
    if (call.method === 'POST') {
      submitted = true
      return { status: 'pending' }
    }
    return submitted ? { status: 'ready', rows } : {}
  })
  await page.goto('/performance?tab=inventory')
  await page.getByRole('tab', { name: 'Vendor Analytics' }).click()
  const accounts = page.getByRole('combobox', { name: 'Account Vendor' })
  await expect(accounts.locator('option')).toHaveCount(3)
  await expect(accounts).toHaveValue('')
  expect(calls).toEqual([])
  await accounts.selectOption(vendor)
  await expect(page.getByText('Nessun report salvato per questa selezione.')).toBeVisible()
  const scope = { id: vendor, params: { kind: 'traffic', ...dateRange } }
  expect(calls).toEqual([{ ...scope, method: 'GET' }])
  const request = page.getByRole('button', { name: 'Richiedi ad Amazon' })
  await request.click()
  await expect(page.getByText(/Controllo automatico attivo/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Verifica su Amazon' })).toBeVisible()
  const total = page.getByRole('row', { name: /Totale Amazon/ })
  await expect(total).toContainText('10%', { timeout: 10000 })
  await expect(page.getByText('Giorni con totali · 1/7')).toBeVisible()
  expect(calls).toEqual(['GET', 'POST', 'GET'].map(method => ({ ...scope, method })))
  const first = page.getByRole('row', { name: /B0EXAMPLE0/ })
  await expect(first.getByRole('cell')).toHaveText([day.start_date, '0', '—', '—'])
  await page.getByRole('button', { name: 'Successiva' }).click()
  await expect(page.getByText('B0EXAMPLE15')).toBeVisible()
  await page.getByLabel('Filtra per ASIN').fill('b0example1')
  await expect(total).toHaveCount(0)
  await expect(page.getByRole('rowheader')).toHaveCount(7)
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Scarica CSV (7)' }).click()
  const stream = await (await download).createReadStream()
  let csv = ''
  for await (const chunk of stream) csv += chunk.toString()
  expect(csv.split('\r\n')).toHaveLength(8)
  expect(csv).toContain('B0EXAMPLE15')
  expect(csv).not.toContain('Totale Amazon')
})

test('daily ranges require 1 to 15 days, demand forecasts are hidden, account and report changes isolate results', async ({ page }) => {
  const calls = await setup(page, 'admin', ({ id }) => {
    if (id === second) return { status: 'error', error: 'PRIVATE_EXCEPTION customer-identifier' }
    return { status: 'ready', rows: [{ ...day, asin: 'B0MARGIN00', net_ppm: -1.25 }] }
  }, 'en')
  await page.goto(url + '&account_id=' + vendor)
  await page.getByRole('button', { name: 'Net PPM' }).click()
  await expect(page.getByText('-1.25%')).toBeVisible()
  const start = page.getByLabel('From (PST)', { exact: true })
  await expect(start).toHaveAttribute('max', '2026-12-12')
  const end = page.getByLabel('To (PST)', { exact: true })
  const count = calls.length
  await end.fill('2026-12-13')
  await expect(page.getByText(/Select 1–15/)).toBeVisible()
  await start.fill('2026-11-24')
  await end.fill(dateRange.end_date)
  await expect(page.getByText(/Select 1–15/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Request from Amazon' })).toHaveCount(0)
  await start.fill('2026-12-10')
  await expect(page.getByText(/Select 1–15/)).toBeVisible()
  expect(calls).toHaveLength(count)
  await start.fill('2026-11-25')
  await expect(page.getByText('-1.25%')).toBeVisible()
  expect(calls.at(-1)?.params).toEqual({ kind: 'margin', ...dateRange, start_date: '2026-11-25' })
  await start.fill(dateRange.end_date)
  await expect(page.getByText('-1.25%')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Forecast' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Request from Amazon' }).click()
  await expect.poll(() => calls.at(-1)).toEqual({ id: vendor, method: 'POST', params: { kind: 'margin', ...dateRange, start_date: dateRange.end_date } })
  await page.getByRole('combobox', { name: 'Vendor account' }).selectOption(second)
  await expect(page.getByText(/Report unavailable/)).toBeVisible()
  await expect(page.getByText('B0MARGIN00')).toHaveCount(0)
  expect(await page.locator('main').innerHTML()).not.toContain('PRIVATE_EXCEPTION')
  expect(calls.at(-1)).toEqual({ id: second, method: 'GET', params: { kind: 'margin', ...dateRange, start_date: dateRange.end_date } })
  expect(calls.filter(call => call.method === 'POST')).toHaveLength(1)
})

test('a pending report can be checked manually and a stale response cannot replace another account', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  const calls = await setup(page, 'admin', async ({ id, method }) => {
    if (method === 'POST') {
      await delayed
      return { status: 'ready', rows: [{ ...aggregate, asin: 'B0PREVIOUS' }] }
    }
    return id === vendor ? { status: 'pending' } : { status: 'ready', rows: [aggregate] }
  })
  await page.goto(url + '&account_id=' + vendor)
  await page.getByRole('button', { name: 'Verifica su Amazon' }).click()
  await expect.poll(() => calls.length).toBe(2)
  expect(calls[1]).toEqual({ id: vendor, method: 'POST', params: { kind: 'traffic', ...dateRange } })
  await page.getByRole('combobox', { name: 'Account Vendor' }).selectOption(second)
  await expect(page.getByText('Totale Amazon')).toBeVisible()
  const completed = page.waitForResponse(response => response.request().method() === 'POST')
  release()
  await completed
  await expect(page.getByText('B0PREVIOUS')).toHaveCount(0)
  await expect(page.getByText(/Controllo automatico attivo/)).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('viewers can refresh a saved report but never request it, even with a Seller link', async ({ page }) => {
  const calls = await setup(page, 'viewer', () => ({ status: 'ready', rows: [aggregate] }))
  await page.goto(url + '&account_id=' + seller)
  const accounts = page.getByRole('combobox', { name: 'Account Vendor' })
  await expect(accounts).toHaveValue('')
  expect(calls).toHaveLength(0)
  await accounts.selectOption(second)
  await expect(page.getByText('Totale Amazon')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Richiedi ad Amazon' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Ricarica' }).click()
  await expect.poll(() => calls.length).toBe(2)
  expect(calls.every(call => call.id === second && call.method === 'GET')).toBe(true)
})

test('a different period can reopen a recent report without another submission', async ({ page }) => {
  const recent = [
    { kind: 'margin', start_date: '2026-12-01', end_date: '2026-12-07', status: 'ready' },
    { kind: 'traffic', start_date: '2026-11-01', end_date: '2026-11-14', status: 'pending' },
  ]
  const calls = await setup(page, 'member', ({ id, params }) => {
    if (id !== vendor) return {}
    if (params.kind === 'margin' && params.start_date === '2026-12-01' && params.end_date === '2026-12-07') {
      return { status: 'ready', rows: [{ ...day, asin: 'B000MARGIN', net_ppm: 12.75 }], recent }
    }
    return { recent }
  })
  await page.goto(url + '&account_id=' + vendor)
  await expect(page.getByText(/Nessun report salvato/)).toBeVisible()
  const history = page.getByRole('combobox', { name: 'Report recenti' })
  await expect(history.locator('option')).toHaveCount(3)
  await expect(history).toContainText('In preparazione')
  await history.selectOption({ index: 1 })
  await expect(page.getByLabel('Dal (PST)', { exact: true })).toHaveValue('2026-12-01')
  await expect(page.getByLabel('Al (PST)', { exact: true })).toHaveValue('2026-12-07')
  await expect(page.getByText('12,75%')).toBeVisible()
  const before = calls.length
  await history.selectOption({ index: 1 })
  await expect.poll(() => calls.length).toBe(before + 1)
  await page.getByRole('combobox', { name: 'Account Vendor' }).selectOption(second)
  await expect(page.getByText(/Nessun report salvato/)).toBeVisible()
  await expect(history).toHaveCount(0)
  await expect(page.getByText('B000MARGIN')).toHaveCount(0)
  expect(calls.every(call => call.method === 'GET')).toBe(true)
})

test('a lost POST response recovers the saved report via GET without a second submission', async ({ page }) => {
  let submitted = 0
  await setup(page, 'member', () => submitted ? { status: 'ready', rows: [aggregate] } : {})
  await page.route('**/reports/vendor-insights/**', async route => {
    if (route.request().method() !== 'POST') return route.fallback()
    submitted++
    await route.fulfill({ status: 504 })
  })
  await page.goto(url + '&account_id=' + vendor)
  await page.getByRole('button', { name: 'Richiedi ad Amazon' }).click()
  await expect(page.getByRole('row', { name: /Totale Amazon/ })).toContainText('10%')
  await expect(page.getByText(/autorizzazioni Vendor/)).toHaveCount(0)
  expect(submitted).toBe(1)
})

test('a transient status failure does not stop checking a pending report', async ({ page }) => {
  let reads = 0
  await setup(page, 'viewer', () => reads >= 3 ? { status: 'ready', rows: [aggregate] } : { status: 'pending' })
  await page.route('**/reports/vendor-insights/**', async route => {
    if (++reads === 2) return route.fulfill({ status: 503 })
    await route.fallback()
  })
  await page.goto(url + '&account_id=' + vendor)
  await expect(page.getByText(/Controllo automatico attivo/)).toBeVisible()
  await expect(page.getByRole('row', { name: /Totale Amazon/ })).toBeVisible({ timeout: 14000 })
})

test('a cancelled report is not presented as an authorization failure', async ({ page }) => {
  await setup(page, 'member', () => ({ status: 'error', error: 'REPORT_CANCELLED' }), 'en')
  await page.goto(url + '&account_id=' + vendor)
  await expect(page.getByRole('alert').filter({ hasText: /cancelled/i })).toBeVisible()
  await expect(page.getByText(/Vendor permissions/)).toHaveCount(0)
})

test('opening Vendor Analytics without a selected account explains how to find reports', async ({ page }) => {
  const calls = await setup(page, 'viewer', () => ({}), 'en')
  await page.goto(url)
  await expect(page.getByText(/Choose a Vendor account to see recent reports/)).toBeVisible()
  expect(calls).toHaveLength(0)
})
