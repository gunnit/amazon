import { expect, test, type Page } from '@playwright/test'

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

test('daily ranges require 1 to 15 days, forecast has no dates, account and report changes isolate results', async ({ page }) => {
  const calls = await setup(page, 'admin', ({ id, params }) => {
    if (id === second) return { status: 'error', error: 'PRIVATE_EXCEPTION customer-identifier' }
    if (params.kind === 'forecast') return { status: 'ready', rows: [
      { ...day, asin: 'B0FORECAST', end_date: '2026-12-09', generated_on: '2026-12-01', mean: 45.5, p70: 52, p80: null, p90: 74 },
    ] }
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
  await page.getByRole('button', { name: 'Forecast' }).click()
  await expect(start).toHaveCount(0)
  await expect(page.getByText('Issued by Amazon · 2026-12-01')).toBeVisible()
  await expect(page.getByRole('row', { name: /B0FORECAST/ }).getByRole('cell')).toHaveText([
    '2026-12-03 – 2026-12-09', '45.5', '52', '—', '74',
  ])
  expect(calls.at(-1)?.params).toEqual({ kind: 'forecast' })
  await page.getByRole('button', { name: 'Request from Amazon' }).click()
  await expect.poll(() => calls.at(-1)).toEqual({ id: vendor, method: 'POST', params: { kind: 'forecast' } })
  await page.getByRole('combobox', { name: 'Vendor account' }).selectOption(second)
  await expect(page.getByText(/Report unavailable/)).toBeVisible()
  await expect(page.getByText('B0FORECAST')).toHaveCount(0)
  expect(await page.locator('main').innerHTML()).not.toContain('PRIVATE_EXCEPTION')
  expect(calls.at(-1)).toEqual({ id: second, method: 'GET', params: { kind: 'forecast' } })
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
