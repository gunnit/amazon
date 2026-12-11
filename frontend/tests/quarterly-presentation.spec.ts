import { expect, test } from '@playwright/test'

const accountId = '10000000-0000-4000-8000-000000000001'
const ordinaryName = 'report-trimestrale-2026-Q3.pptx'
const presentationName = 'report-trimestrale-2026-Q3-presentation.pptx'
const endpoint = '**/api/v1/reports/quarterly'
const pptx = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'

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
  const generate = page.getByRole('button', { name: 'Genera report trimestrale' })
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
    await page.getByRole('button', { name: 'Genera report trimestrale' }).click()
    await expect(page.getByText('Report trimestrale non generato', { exact: true }).first()).toBeVisible()
    expect(downloads).toBe(0)
  })
}
