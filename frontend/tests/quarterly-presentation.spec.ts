import { expect, test, type Page } from '@playwright/test'

const accountId = '10000000-0000-4000-8000-000000000001'
const ordinaryName = 'report-trimestrale-2026-Q3.pptx'
const presentationName = 'report-trimestrale-2026-Q3-presentation.pptx'
const endpoint = '**/api/v1/reports/quarterly'
const pptx = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'

async function captureDeck(page: Page, filename: string) {
  const requests: unknown[] = []
  await page.route(endpoint, route => {
    requests.push(route.request().postDataJSON())
    return route.fulfill({
      contentType: pptx,
      headers: {
        'Access-Control-Expose-Headers': 'Content-Disposition',
        'Content-Disposition': `attachment; filename="${filename}"`,
      },
      body: 'fixture report',
    })
  })
  return requests
}

test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-11-28T12:00:00Z'))
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-fixture-token'))
  await page.route('**/api/v1/**', async route => {
    switch (new URL(route.request().url()).pathname) {
      case '/api/v1/auth/me':
        return route.fulfill({ json: { id: accountId, email: 'qa@example.test', full_name: 'QA' } })
      case '/api/v1/auth/organization':
        return route.fulfill({ json: { id: accountId, name: 'QA', slug: 'qa', role: 'admin' } })
      case '/api/v1/accounts':
        return route.fulfill({ json: [{
          id: accountId, account_name: 'Vendor QA', marketplace_country: 'IT',
          account_type: 'vendor', is_active: true,
        }] })
      default:
        return route.fulfill({ json: [] })
    }
  })
})

test('the standard and presentation exports request the selected mode and download distinct files', async ({ page }) => {
  const requests: boolean[] = []
  await page.route(endpoint, async route => {
    const data = route.request().postDataJSON()
    expect(data).toMatchObject({ account_ids: [accountId], year: 2026, quarter: 3 })
    const presentation = data.presentation_mode === true
    requests.push(presentation)
    return route.fulfill({
      contentType: pptx,
      headers: {
        'Access-Control-Expose-Headers': 'Content-Disposition',
        'Content-Disposition': `attachment; filename="${presentation ? presentationName : ordinaryName}"`,
      },
      body: 'fixture report',
    })
  })
  await page.goto('/performance?tab=export')
  const mode = page.getByRole('switch', { name: 'Modalità presentazione' })
  await page.getByRole('switch', { name: 'Seleziona un trimestre' }).check()
  const generate = page.getByRole('button', { name: 'Scarica PowerPoint' })
  await expect(mode).not.toBeChecked()
  await page.getByRole('checkbox', { name: 'Vendor QA (IT)' }).check()
  const standardDownload = page.waitForEvent('download')
  await generate.click()
  expect((await standardDownload).suggestedFilename()).toBe(ordinaryName)

  await mode.check()
  const presentationDownload = page.waitForEvent('download')
  await generate.click()
  expect((await presentationDownload).suggestedFilename()).toBe(presentationName)
  expect(requests).toEqual([false, true])
})

test('campaign presentation mode carries over when opening quarterly export', async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { campaignPrivacy: true }, version: 0 }))
  })
  await page.goto('/performance?tab=export')
  await expect(page.getByRole('switch', { name: 'Modalità presentazione' })).toBeChecked()
})

test('monthly report sends one closed month and excludes hidden product filters', async ({ page }) => {
  const filename = 'report-monthly-2024-02-01-2024-02-29-presentation.pptx'
  const requests = await captureDeck(page, filename)
  await page.goto('/performance?tab=export')
  await page.getByRole('checkbox', { name: 'Vendor QA (IT)' }).check()
  await page.locator('#quarterly-report-category').fill('Category QA')
  await page.locator('#quarterly-report-asins').fill('B0TEST0001')
  await page.getByLabel(/ASIN concorrenti monitorati/).fill('B0TEST0002')
  await page.getByRole('radio', { name: 'Report mensile' }).check()
  await expect(page.getByRole('radio', { name: 'Report mensile' })).toBeChecked()
  await expect(page.locator('#quarterly-report-asins')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Programma questo PowerPoint' })).toHaveCount(0)
  const month = page.getByLabel('Mese di riferimento')
  await expect(month).toHaveValue('2026-10')
  const generate = page.getByRole('button', { name: 'Scarica PowerPoint' })
  await month.fill('2026-11')
  await expect(generate).toBeDisabled()
  await month.fill('2024-02')
  await page.getByRole('switch', { name: 'Modalità presentazione' }).check()
  const download = page.waitForEvent('download')
  await generate.click()
  expect((await download).suggestedFilename()).toBe(filename)
  expect(requests).toEqual([{
    account_ids: [accountId], year: 2024, quarter: 1, language: 'it', presentation_mode: true,
    report_mode: 'monthly', start_date: '2024-02-01', end_date: '2024-02-29',
  }])
})

test('strategy reports use one account and at most 20 full months with selected ASINs', async ({ page }) => {
  const otherId = '10000000-0000-4000-8000-000000000002'
  await page.route('**/api/v1/accounts', route => route.fulfill({ json:
    [accountId, otherId].map((id, i) => ({
      id, account_name: `Account QA ${i}`, marketplace_country: 'IT', account_type: 'vendor', is_active: true,
    })),
  }))
  const filename = 'report-strategy-2025-03-01-2026-10-31.pptx'
  const requests = await captureDeck(page, filename)
  await page.goto('/performance?tab=export')
  await page.getByRole('checkbox', { name: 'Account QA 0 (IT)' }).check()
  await page.getByRole('checkbox', { name: 'Account QA 1 (IT)' }).check()
  await page.getByRole('radio', { name: 'Analisi competitiva' }).check()
  const generate = page.getByRole('button', { name: 'Scarica PowerPoint' })
  await expect(generate).toBeDisabled()
  await page.getByRole('combobox', { name: 'Account e paese' }).click()
  await page.getByRole('option', { name: 'Account QA 1 (IT)' }).click()
  const start = page.getByLabel('Mese iniziale')
  await expect(start).toHaveValue('2025-03')
  await expect(page.getByLabel('Mese finale')).toHaveValue('2026-10')
  await start.fill('2025-02')
  await expect(generate).toBeDisabled()
  await start.fill('2025-03')
  await page.locator('#report-language').click()
  await page.getByRole('option', { name: 'English' }).click()
  await page.locator('#quarterly-report-asins').fill('B0TEST0001, b0test0001')
  await page.getByLabel(/ASIN concorrenti monitorati/).fill('invalid')
  await expect(generate).toBeDisabled()
  await page.getByLabel(/ASIN concorrenti monitorati/).fill('B0TEST0002')
  const download = page.waitForEvent('download')
  await generate.click()
  expect((await download).suggestedFilename()).toBe(filename)
  expect(requests).toEqual([{
    account_ids: [otherId], year: 2026, quarter: 4, language: 'en', presentation_mode: false,
    report_mode: 'strategy', start_date: '2025-03-01', end_date: '2026-10-31',
    asins: ['B0TEST0001'], competitor_asins: ['B0TEST0002'],
  }])
  await page.getByRole('radio', { name: 'Personalizzato' }).check()
  await expect(page.getByRole('checkbox', { name: 'Account QA 0 (IT)' })).toBeChecked()
  await expect(page.getByRole('checkbox', { name: 'Account QA 1 (IT)' })).toBeChecked()
  await expect(page.locator('#quarterly-report-asins')).toHaveValue('')
})

test('mobile monthly export blocks a legacy response even with matching dates', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'en' }, version: 0 })))
  const requests = await captureDeck(page, 'report-2026-10-01-2026-10-31.pptx')
  let downloads = 0
  page.on('download', () => { downloads++ })
  await page.goto('/performance?tab=export')
  await page.getByRole('radio', { name: 'Monthly report' }).check()
  await page.getByRole('button', { name: 'Download PowerPoint' }).click()
  await expect(page.getByText('PowerPoint export failed', { exact: true }).first()).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(downloads).toBe(0)
})

test('strategy export explains how to fix an out-of-scope competitor selection', async ({ page }) => {
  await page.route(endpoint, route => route.fulfill({
    status: 422, json: { detail: 'Competitor ASINs cannot include own products' },
  }))
  await page.goto('/performance?tab=export')
  await page.getByRole('radio', { name: 'Analisi competitiva' }).check()
  await page.getByLabel(/ASIN concorrenti monitorati/).fill('B0TEST0002')
  await page.getByRole('button', { name: 'Scarica PowerPoint' }).click()
  await expect(page.getByText('Rimuovi i tuoi prodotti dagli ASIN concorrenti.', { exact: true }).first()).toBeVisible()
})

test('quarterly schedules default to a downloadable per-account deck without email', async ({ page }) => {
  await page.route('**/reports/email-status', route => route.fulfill({ json: {
    email_configured: false, sender_verified: false, worker_available: true,
  } }))
  const saved: Record<string, unknown>[] = []
  await page.route('**/reports/schedules', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: saved })
    const schedule = { id: 'schedule', ...route.request().postDataJSON() }
    saved.push(schedule)
    return route.fulfill({ json: schedule })
  })
  await page.goto('/performance?tab=export')
  await page.getByRole('button', { name: 'Nuova schedulazione' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Nome schedulazione').fill('Review QA')
  await dialog.getByRole('combobox').first().click()
  await page.getByRole('option', { name: 'Trimestrale' }).click()
  await dialog.getByRole('checkbox', { name: 'Vendor QA' }).check()
  const send = dialog.getByRole('switch', { name: 'Invia la presentazione anche via email' })
  await expect(send).not.toBeChecked()
  const create = dialog.getByRole('button', { name: 'Crea schedulazione' })
  await send.check()
  await expect(create).toBeDisabled()
  await dialog.getByLabel('Destinatari').fill('qa@example.org')
  await expect(create).toBeEnabled()
  await send.uncheck()
  await create.click()
  await expect(page.getByText(/Solo download/)).toBeVisible()
  expect(saved).toHaveLength(1)
  expect(saved[0]).toMatchObject({
    name: 'Review QA', frequency: 'quarterly', format: 'pptx', recipients: [],
    account_ids: [accountId], report_types: ['quarterly_review'],
  })
  await page.route('**/reports/schedules/schedule/runs?**', route => route.fulfill({ json: [{
    id: 'run', scheduled_report_id: 'schedule', status: 'generated', delivery_status: 'download_only',
    triggered_at: '2026-10-01T10:00:00Z', period_start: '2026-07-01', period_end: '2026-09-30',
    download_ready: true, artifact_filename: ordinaryName, recipients: [],
  }] }))
  await page.route('**/reports/schedules/runs/run/download', route =>
    route.fulfill({ contentType: pptx, body: 'fixture report' }))
  await page.getByRole('button', { name: 'Storico', exact: true }).click()
  await expect(dialog.getByText(/Solo download/)).toBeVisible()
  const download = page.waitForEvent('download')
  await dialog.getByRole('button', { name: 'Scarica', exact: true }).click()
  expect((await download).suggestedFilename()).toBe(ordinaryName)
})

for (const [scenario, headers] of [
  ['ordinary report', { 'Content-Disposition': `attachment; filename="${ordinaryName}"` }],
  ['missing filename', {}],
] as const) {
  test(`presentation mode blocks a download when the server returns ${scenario}`, async ({ page }) => {
    let downloads = 0
    page.on('download', () => { downloads++ })
    await page.route(endpoint, route => {
      expect(route.request().postDataJSON().presentation_mode).toBe(true)
      return route.fulfill({ contentType: pptx, headers: { 'Access-Control-Expose-Headers': 'Content-Disposition', ...headers }, body: 'unmasked fixture report' })
    })
    await page.goto('/performance?tab=export')
    await page.getByRole('checkbox', { name: 'Vendor QA (IT)' }).check()
    await page.getByRole('switch', { name: 'Modalità presentazione' }).check()
    await page.getByRole('button', { name: 'Scarica PowerPoint' }).click()
    await expect(page.getByText('PowerPoint non generato', { exact: true }).first()).toBeVisible()
    expect(downloads).toBe(0)
  })
}

test('custom date download and recurring PowerPoint use the same selected products and competitors', async ({ page }) => {
  const filename = 'report-2026-10-01-2026-11-27.pptx'
  const saved: Record<string, unknown>[] = []
  await page.route('**/reports/schedules', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: saved })
    const schedule = { id: 'snapshot', ...route.request().postDataJSON() }
    saved.push(schedule)
    return route.fulfill({ json: schedule })
  })
  const filters = { category: 'Pasta', asins: ['B0TEST0001'], competitor_asins: ['B0TEST0002'], language: 'it' }
  await page.route(endpoint, route => {
    expect(route.request().postDataJSON()).toMatchObject({
      ...filters, account_ids: [accountId], start_date: '2026-10-01', end_date: '2026-11-27',
    })
    return route.fulfill({ contentType: pptx, headers: {
      'Content-Disposition': `attachment; filename="${filename}"`,
      'Access-Control-Expose-Headers': 'Content-Disposition',
    }, body: 'fixture' })
  })
  await page.goto('/performance?tab=export')
  await page.getByRole('checkbox', { name: 'Vendor QA (IT)' }).check()
  await page.getByLabel('Dal', { exact: true }).fill('2026-10-01')
  await page.getByLabel('Al', { exact: true }).fill('2026-11-27')
  await page.locator('#quarterly-report-category').fill('Pasta')
  await page.locator('#quarterly-report-asins').fill('B0TEST0001')
  await page.getByLabel(/ASIN concorrenti monitorati/).fill('B0TEST0002')
  const result = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Scarica PowerPoint' }).click()
  expect((await result).suggestedFilename()).toBe(filename)
  await page.getByRole('button', { name: 'Programma questo PowerPoint' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Nome schedulazione').fill('Review')
  await dialog.getByRole('button', { name: 'Crea schedulazione' }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByText(/Report cliente · Solo download/)).toBeVisible()
  expect(saved[0]).toMatchObject({ format: 'pptx', recipients: [], account_ids: [accountId],
    parameters: filters, frequency: 'monthly' })
})

test('a new schedule inherits the current report and only broadens scope explicitly', async ({ page }) => {
  await page.addInitScript(id => {
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { accountIds: [id] }, version: 0 }))
  }, accountId)
  await page.route('**/api/v1/auth/organization', route => route.fulfill({ json: {
    id: accountId, name: 'QA', role: 'admin', timezone: 'Europe/Rome',
  } }))
  await page.goto('/performance?tab=export')
  await expect(page.getByRole('checkbox', { name: 'Vendor QA (IT)' })).toBeChecked()
  await page.getByRole('button', { name: 'Nuova schedulazione' }).click()
  const dialog = page.getByRole('dialog')
  const customer = dialog.getByRole('checkbox', { name: 'Vendor QA (IT)' })
  const all = dialog.getByRole('checkbox', { name: /Includi tutti gli account/ })
  const create = dialog.getByRole('button', { name: 'Crea schedulazione' })
  await expect(customer).toBeChecked()
  await expect(all).not.toBeChecked()
  await expect(dialog.getByRole('status')).toContainText('Italiano · 09:00 · Europe/Rome')
  await dialog.getByLabel('Nome schedulazione').fill('Scope test')
  await dialog.getByLabel('Destinatari').fill('qa@example.com')
  await expect(create).toBeEnabled()
  await customer.uncheck()
  await expect(create).toBeDisabled()
  await all.check()
  await expect(create).toBeEnabled()
  await expect(customer).toBeDisabled()
})
