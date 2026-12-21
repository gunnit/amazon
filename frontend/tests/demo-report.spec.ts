import { expect, test, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { demoProducts, hourlySales, totals } from '../src/lib/demoSales'

async function setup(page: Page, signedIn = true) {
  if (signedIn) await page.addInitScript(() => localStorage.setItem('access_token', 'test'))
  const calls: string[] = []
  await page.route('https://fonts.googleapis.com/**', route => route.fulfill({ contentType: 'text/css', body: '' }))
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url())
    const path = url.pathname.slice(8)
    const data: Record<string, unknown> = {
      'auth/login': { access_token: 'qa', refresh_token: 'qa-refresh' },
      'auth/me': { id: 'user', email: 'user@example.com' },
      'auth/organization': { id: 'org', name: 'Private company', my_role: 'admin' },
      accounts: [{ id: 'active', account_name: 'Real account', is_active: true, marketplace_country: 'IT', account_type: 'vendor' }],
    }
    if (!path.startsWith('auth/')) calls.push(path + url.search)
    return route.fulfill({ json: data[path] ?? [] })
  })
  return calls
}

test('demo entry survives login and keeps live account names and queries out of the walkthrough', async ({ page }) => {
  const calls = await setup(page, false)
  await page.goto('/performance?demo=1')
  await page.locator('#email').fill('user@example.com')
  await page.locator('#password').fill('test-password')
  await page.locator('button[type=submit]').click()
  const main = page.getByRole('main')
  await expect(main).toContainText('Dati simulati', { ignoreCase: true })
  await expect(main).toContainText('71,38%')
  await expect(main).toContainText('28,62%')
  await expect(main).toContainText(/84\.878,50/)
  await main.getByRole('button', { name: 'Biberon', exact: true }).click()
  await expect(main.locator('tbody tr:visible')).toHaveCount(3)
  await expect(main).toContainText(/43\.096,00/)
  const csv = page.waitForEvent('download')
  await main.getByRole('button', { name: 'CSV', exact: true }).click()
  const contents = await readFile(await (await csv).path(), 'utf8')
  expect(contents).toContain('Dati simulati')
  expect(contents.split('\n')).toHaveLength(4)
  expect(contents).not.toContain('NV-T250')
  for (const path of ['catalog', 'brand-analysis', 'market-research']) {
    await main.locator('a[href="/' + path + '?demo=1"]').click()
    await expect(page.getByRole('heading', { level: 1 })).toBeInViewport()
    await expect(page.locator('body')).not.toContainText(/Real account|Private company|user@example/)
    await expect(main).toContainText('Nuvella', { ignoreCase: true })
  }
  expect(calls).toEqual([])
})

test('catalog checks the selected demo SKUs locally and never submits to Amazon', async ({ page }) => {
  const calls = await setup(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/catalog?demo=1')
  const main = page.getByRole('main')
  const upload = (text: string) => main.locator('input[type=file]').setInputFiles({
    name: 'demo.csv', mimeType: 'text/csv', buffer: Buffer.from('SKU;ASIN;EUR\r\n' + text),
  })
  await upload('NV-B260;B0DEMO0101;13,90')
  await expect(main).toContainText('13,90')
  await main.getByRole('button', { name: 'Simula approvazione' }).click()
  await expect(main).toContainText('Nessun prezzo pubblicato')
  await upload('NV-B260;B0DEMO0101;13,90\nNV-B260;B0DEMO0101;14,90')
  await expect(main.getByRole('alert')).toBeVisible()
  await main.getByRole('button', { name: 'Accessori', exact: true }).click()
  await upload('NV-B260;B0DEMO0101;13,90')
  await expect(main.getByRole('alert')).toBeVisible()
  await expect(main).not.toContainText('13,90')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(calls).toEqual([])
})

test('brand account selector opens demo and exits without replacing the real selection', async ({ page }) => {
  const calls = await setup(page)
  await page.goto('/brand-analysis')
  await expect(page.locator('#brand-account')).toContainText('Real account')
  await page.locator('#brand-account').click()
  await page.getByRole('option', { name: /Demo Test/ }).click()
  await expect(page).toHaveURL(/brand-analysis\?demo=1/)
  await expect(page.getByRole('main')).toContainText('788.310,00')
  await page.emulateMedia({ media: 'print' })
  await expect(page.locator('[data-demo-print]')).toContainText('Dati simulati')
  await expect(page.getByRole('main')).toBeHidden()
  await page.emulateMedia({ media: 'screen' })
  await page.getByRole('link', { name: 'Esci dalla demo' }).click()
  await expect(page.locator('#brand-account')).toContainText('Real account')
  expect(calls.some(s => /demo-test|B0DEMO/.test(s))).toBe(false)
})

test('all hourly buckets reconcile to the selected catalog totals', () => {
  for (const rows of [demoProducts, ...demoProducts.map(p => [p])]) {
    const sum = totals(rows)
    const hours = hourlySales(sum)
    expect(hours).toHaveLength(24)
    expect(hours.reduce((n, h) => n + h.units, 0)).toEqual(sum.units)
    expect(hours.reduce((n, h) => n + Math.round(h.spend * 100), 0)).toEqual(sum.spend)
    expect(rows.reduce((n, p) => n + p.organic, 0) + sum.paid).toEqual(sum.sales)
  }
})

test('Italian revenue labels fit inside the brand chart at desktop and mobile widths', async ({ page }) => {
  await setup(page)
  await page.goto('/brand-analysis?demo=1')
  const labels = page.getByRole('main').locator('.recharts-yAxis .recharts-cartesian-axis-tick-value')
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 880 })
    await expect(labels.first()).toBeVisible()
    await expect.poll(() => labels.evaluateAll(ticks => ticks.length > 1 && ticks.every(tick => {
      const plot = tick.closest('svg')!.getBoundingClientRect()
      const label = tick.getBoundingClientRect()
      return plot.width <= innerWidth && label.width > 0 && label.left >= plot.left && label.right <= plot.right
    }))).toBe(true)
  }
})
