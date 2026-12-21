import { expect, test, type Page } from '@playwright/test'

async function setup(page: Page) {
  const calls: string[] = []
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => {
    if (['warning', 'error'].includes(message.type())) errors.push(message.text())
  })
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'test')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'it' }, version: 0 }))
  })
  const account = { id: 'it', account_name: 'Real account', marketplace_country: 'IT', account_type: 'vendor', is_active: true }
  const fixtures: Record<string, unknown> = {
    'auth/me': { id: 'user', email: 'qa@example.test' },
    'auth/organization': { id: 'org', my_role: 'admin', name: 'Live Company' },
    accounts: [account, { ...account, id: 'de', account_name: 'Other account', marketplace_country: 'DE' }],
    'catalog/products': [
      { asin: 'B012345678', category: 'Brodo', title: 'Brodo vegetale', account_type: 'vendor', is_active: true },
    ],
    competitors: [
      { id: '1', asin: 'B012345671', marketplace: 'IT', title: 'Brodo vegetale', rating: 4.5, current_price: 8, review_count: 10 },
      { id: '2', asin: 'B012345672', marketplace: 'IT', title: 'Caricabatterie', rating: 4.1, current_price: 40, review_count: 38 },
      { id: '3', asin: 'B012345673', marketplace: 'DE', title: 'Gemüsebrühe', rating: 4.8, current_price: 6, review_count: 80 },
    ],
  }
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url())
    const path = url.pathname.split('/api/v1/')[1]
    if (!path.startsWith('auth/')) calls.push(path + url.search)
    return route.fulfill({ json: fixtures[path] ?? [] })
  })
  return { calls, errors }
}

test('market demo is local, interactive and printable with no live queries', async ({ page }) => {
  const { calls, errors } = await setup(page)
  await page.goto('/market-research?demo=1')
  await expect(page).toHaveURL(/market-research\?demo=1/)
  await expect(page.locator('vite-error-overlay')).toHaveCount(0)
  const main = page.getByRole('main')
  await expect(main.getByRole('heading', { name: /Nuvella/ })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  // The chart ResizeObserver runs on the next frame after a viewport change.
  await expect.poll(() => page.evaluate(() => document.body.scrollWidth <= window.innerWidth)).toBe(true)
  await expect(main.getByRole('tab')).toHaveCount(3)
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(page.locator('body')).not.toContainText('Live Company')
  await expect(main.getByRole('link', { name: 'Analisi Brand' })).toHaveAttribute('href', '/brand-analysis?demo=1')
  await expect(main).toContainText(/14,90\s*€/)
  await expect(main).toContainText('824')
  const csv = page.waitForEvent('download')
  await main.getByRole('button', { name: 'CSV' }).click()
  const file = await csv
  expect(file.suggestedFilename()).toContain('DEMO-IT-2026-11')
  await page.emulateMedia({ media: 'print' })
  await expect(page.locator('[data-demo-market-print]')).toBeVisible()
  await expect(page.locator('[data-demo-market-print]')).toContainText('Dati simulati')
  await expect(main).toBeHidden()
  await page.emulateMedia({ media: 'screen' })
  await main.getByRole('tab', { name: /Esplora/ }).click()
  const input = main.getByRole('textbox')
  await input.fill('inexistent')
  await input.press('Enter')
  await expect(main.getByRole('radio')).toHaveCount(0)
  await input.fill('B0DEMO0401')
  await input.press('Enter')
  const row = main.getByRole('row').filter({ hasText: 'B0DEMO0401' })
  await expect(row.getByRole('radio')).toBeChecked()
  await row.getByText(/Biberon anticolica/).click()
  await expect(page.getByRole('dialog')).toContainText('Infinido')
  await expect(page.getByRole('dialog').getByRole('link')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await main.getByRole('button', { name: /Genera Insight/ }).click()
  await expect(main.getByRole('heading', { name: /Infinido/ })).toBeVisible()
  await main.getByRole('tab', { name: /Monitoraggio/ }).click()
  await expect(main.getByRole('textbox')).toHaveCount(0)
  await main.getByRole('button', { name: /B0DEMO0201/ }).click()
  await expect(main.locator('.recharts-line-curve')).toHaveCount(2)
  await expect(main).not.toContainText('Real account')
  expect(calls).toEqual([])
  expect(errors).toEqual([])
})

test('watchlist respects selected store and comparison is scoped to the product', async ({ page }) => {
  const { calls } = await setup(page)
  await page.goto('/market-research')
  const main = page.getByRole('main')
  await main.getByRole('combobox').filter({ hasText: 'Seleziona account' }).click()
  await page.getByRole('option', { name: 'Real account' }).click()
  await main.getByRole('tab', { name: /Monitoraggio/ }).click()
  const tab = main.getByRole('tabpanel')
  await expect(tab).toContainText('B012345671')
  await expect(tab).not.toContainText('B012345673')
  await tab.getByRole('combobox').click()
  await page.getByRole('option', { name: /Brodo/ }).click()
  const comparison = tab.getByRole('table').last()
  await expect(comparison).toContainText('B012345671')
  await expect(comparison).not.toContainText('Caricabatterie')
  await tab.getByRole('checkbox', { name: /Caricabatterie/ }).check()
  await expect(comparison).toContainText('Caricabatterie')
  expect(calls).toContain('market-research?account_id=it')
  await main.getByRole('combobox').filter({ hasText: 'Real account' }).click()
  await page.getByRole('option', { name: 'Other account' }).click()
  await expect(tab).toContainText('B012345673')
  await expect(tab).not.toContainText('Caricabatterie')
  await main.getByRole('combobox').filter({ hasText: 'Other account' }).click()
  await page.getByRole('option', { name: /Nuvella/ }).click()
  await expect(page).toHaveURL(/market-research\?demo=1/)
  await expect(main).not.toContainText('Gemüsebrühe')
})

test('long comparison titles wrap and filters retain the selected peers', async ({ page }) => {
  await setup(page)
  await page.setViewportSize({ width: 375, height: 844 })
  const title = 'Brodo vegetale ' + 'Confezione'.repeat(30)
  await page.route('**/api/v1/competitors**', route => route.fulfill({ json: [
    { id: '1', asin: 'B012345671', marketplace: 'IT', title, brand: 'Verde', rating: 4.5, current_price: 8, review_count: 10 },
    { id: '2', asin: 'B012345672', marketplace: 'IT', title: 'Caricabatterie', brand: 'Nero', rating: 4.1, current_price: 40, review_count: 38 },
  ] }))
  await page.goto('/market-research')
  const main = page.getByRole('main')
  await main.getByRole('combobox').filter({ hasText: 'Seleziona account' }).click()
  await page.getByRole('option', { name: 'Real account' }).click()
  await main.getByRole('tab', { name: /Monitoraggio/ }).click()
  const tab = main.getByRole('tabpanel')
  await tab.getByRole('combobox').click()
  await page.getByRole('option', { name: /Brodo/ }).click()
  const peer = tab.getByRole('checkbox', { name: /Brodo vegetale/ })
  await peer.check()
  for (const width of [375, 1440]) {
    await page.setViewportSize({ width, height: 844 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  }
  await tab.getByRole('searchbox', { name: 'Marca' }).fill('verde')
  await expect(tab.getByRole('checkbox', { name: /Caricabatterie/ })).toHaveCount(0)
  await tab.getByRole('searchbox', { name: /Categoria/ }).fill('auto')
  await expect(peer).toHaveCount(0)
  await tab.getByRole('searchbox', { name: /Categoria/ }).clear()
  await expect(peer).toBeChecked()
})

test('saved analyses expose different run references and warn if there is no comparison', async ({ page }) => {
  await setup(page)
  await page.route('**/api/v1/market-research', route => route.fulfill({ json: [0, 7].map((count, i) => ({
    id: 'report-' + i, title: 'Brodo vegetale', source_asin: 'B012345678', account_id: 'it', status: 'completed',
    competitor_count: count, created_at: '2026-11-28T12:00:00Z',
  })) }))
  await page.goto('/market-research')
  await expect(page.getByText(/Nessun confronto disponibile/)).toHaveCount(1)
  for (const id of ['report-0', 'report-1']) {
    await expect(page.getByRole('button', { name: new RegExp('Apri report B012345678.*' + id) })).toBeVisible()
    await expect(page.getByRole('button', { name: new RegExp('Elimina report B012345678.*' + id) })).toBeVisible()
  }
})
