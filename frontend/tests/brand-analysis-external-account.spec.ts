import { expect, test } from '@playwright/test'

test('a prospect can be analyzed after clearing the preselected Amazon account', async ({ page }) => {
  const accountId = '10000000-0000-4000-8000-000000000001'
  const job = {
    id: '20000000-0000-4000-8000-000000000002', brand_name: 'Prospect Brand',
    mode: 'manual', status: 'pending', progress_step: 'waiting for source data',
    market_type: 'brand', progress_pct: 0, source_files: [], created_at: '2026-12-10T09:00:00Z',
  }
  await page.addInitScript((id) => {
    localStorage.setItem('access_token', 'local-test-token')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { accountIds: [id] }, version: 0 }))
  }, accountId)
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: accountId, email: 'qa@example.test' } })
    if (path.endsWith('/auth/organization')) return route.fulfill({ json: { id: accountId, my_role: 'admin', name: 'QA' } })
    if (path.endsWith('/accounts')) return route.fulfill({ json: [{ id: accountId, account_name: 'CONNECTED BRAND', is_active: true }] })
    if (path.endsWith('/helium10/markets')) return route.fulfill({ json: { markets: [], connected: true, error: 'helium10_auth' } })
    if (path.endsWith('/brand-analysis') && route.request().method() === 'POST') return route.fulfill({ json: job })
    if (path.endsWith('/' + job.id)) return route.fulfill({ json: job })
    return route.fulfill({ json: [] })
  })

  await page.goto('/brand-analysis')
  await page.locator('#brand-name').fill(job.brand_name)
  const account = page.locator('section').getByRole('combobox').filter({ hasText: /CONNECTED BRAND|Seleziona account|Nessun account/ })
  await expect(account).toHaveText('CONNECTED BRAND')
  await account.click()
  await page.getByRole('option', { name: /Seleziona account|Nessun account/ }).click()
  await expect(account).not.toContainText('CONNECTED BRAND')

  await page.getByRole('button', { name: 'Crea da Helium 10' }).click()
  await expect(page.getByText(/rinnovare l.autorizzazione Helium 10/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Ricollega Helium 10' })).toBeVisible()
  const created = page.waitForRequest(request => request.url().endsWith('/brand-analysis') && request.method() === 'POST')
  await page.getByRole('button', { name: /Analizza un brand non collegato/ }).click()
  const payload = (await created).postDataJSON()
  expect(payload).toMatchObject({ brand_name: job.brand_name, mode: 'manual' })
  expect(payload).not.toHaveProperty('account_id')
  await expect(page.locator('input[type=file]')).toHaveCount(2)
})

test('administrator returns from provider consent to the same prospect and its available markets', async ({ page }) => {
  let approved = false
  await page.addInitScript(() => { localStorage.setItem('access_token', 'local-test-token') })
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: 'admin', email: 'qa@example.test' } })
    if (path.endsWith('/auth/organization')) return route.fulfill({ json: { id: 'org', my_role: 'admin' } })
    if (path.endsWith('/helium10/connect')) return route.fulfill({ json: { url: 'https://members.helium10.com/approval?state=local-test-state' } })
    if (path.endsWith('/helium10/connect/complete')) {
      expect(route.request().postDataJSON()).toEqual({ code: 'approved', state: 'local-test-state' })
      approved = true
      return route.fulfill({ json: { connected: true } })
    }
    if (path.endsWith('/helium10/markets')) return route.fulfill({ json: {
      connected: true, error: approved ? null : 'helium10_auth',
      markets: approved ? [{ id: 8, name: 'Prospect Brand', type: 'brands' }] : [],
    } })
    return route.fulfill({ json: [] })
  })
  await page.goto('/brand-analysis')
  const callback = new URL('/brand-analysis?state=local-test-state&code=approved', page.url()).href
  await page.route('https://members.helium10.com/approval**', route =>
    route.fulfill({ status: 302, headers: { Location: callback } }))
  await page.locator('#brand-name').fill('Prospect Brand')
  await page.getByRole('button', { name: 'Crea da Helium 10' }).click()
  await page.getByRole('button', { name: 'Ricollega Helium 10' }).click({ timeout: 5000 })
  await expect(page.locator('#brand-name')).toHaveValue('Prospect Brand')
  const market = page.getByRole('combobox').filter({ hasText: /Scegli.*mercato/i })
  await market.click()
  await expect(page.getByRole('option', { name: /Prospect Brand/ })).toBeVisible()
  await expect(page).toHaveURL(/\/brand-analysis$/)
})
