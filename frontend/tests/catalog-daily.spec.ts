import { expect, test } from '@playwright/test'

const account = '10000000-0000-4000-8000-000000000001'
const asin = 'B0TEST0001'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-fixture-token'))
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: account, email: 'qa@example.test' } })
    if (path.endsWith('/auth/organization')) return route.fulfill({ json: { id: account, my_role: 'admin', name: 'QA' } })
    if (path.endsWith('/accounts')) return route.fulfill({ json: [{
      id: account, account_name: 'Sample', marketplace_country: 'IT', is_active: true,
    }] })
    if (path.endsWith('/catalog/products') && url.searchParams.get('active_only') === 'false' &&
      url.searchParams.get('search') === asin) return route.fulfill({ json: [{
      id: 'product', account_id: account, asin, title: 'Archived product', current_price: 7.9, is_active: false,
    }] })
    if (path.endsWith('/quality')) return route.fulfill({ json: {
      active_products: 125, checked_today: 114, daily_utc: '05:10', summary: { green: 0, grey: 0, yellow: 0, red: 0, per_rule: {} },
      items: [], total: 0, unscanned: 11,
    } })
    if (path.endsWith('/scan')) return route.fulfill({ json: {
      running: true, summary: { scanned: 23, total: 125, failed: 1, listings_read: 20, aplus_read: 2 },
    } })
    return route.fulfill({ json: [] })
  })
})

test('new items download the selected Amazon category, never the typed Italian description', async ({ page }) => {
  await page.route('**/catalog-monitor/new-items/product-types?**', route => {
    const params = new URL(route.request().url()).searchParams
    expect(params.get('account_id')).toBe(account)
    expect(params.get('query')).toBe('pasta senza glutine')
    return route.fulfill({ json: [
      { code: 'PASTA_AND_NOODLES', label: 'Pasta e noodles' },
      { code: 'NOODLE', label: 'Noodle' },
    ] })
  })
  await page.route('**/catalog-monitor/new-items/template?**', route => {
    const params = new URL(route.request().url()).searchParams
    expect(params.get('account_id')).toBe(account)
    expect(params.get('product_type')).toBe('PASTA_AND_NOODLES')
    return route.fulfill({ body: 'fixture', contentType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' })
  })
  await page.goto('/catalog')
  await page.getByRole('tab', { name: 'Aggiornamento massivo' }).click()
  const search = page.locator('#cm-new-items-type')
  const download = page.getByRole('button', { name: 'Scarica modello', exact: true })
  await search.fill('PASTA')
  await expect(download).toBeDisabled()
  await search.fill('pasta senza glutine')
  await search.press('Enter')
  await expect(page.getByLabel('Tipo nel marketplace selezionato')).toHaveValue('PASTA_AND_NOODLES')
  const file = page.waitForEvent('download')
  await download.click()
  expect((await file).suggestedFilename()).toContain('PASTA_AND_NOODLES')
  await search.fill('altro prodotto')
  await expect(download).toBeDisabled()
})

test('a missing catalog item can only be inspected, even by an administrator', async ({ page }) => {
  await page.route('**/catalog-monitor/anomalies?**', route => route.fulfill({ json: [{
    id: 'missing', account_id: account, asin, title: 'Missing item', kind: 'catalog_missing',
    field: 'catalog_item', change: 'missing', status: 'open', detected_at: '2026-12-15T05:10:00Z',
  }] }))
  await page.goto('/catalog')
  await page.getByRole('tab', { name: 'Protezione contenuti' }).click()
  const row = page.getByRole('row').filter({ hasText: 'Scheda non trovata' })
  await expect(row.getByRole('checkbox')).toBeDisabled()
  await row.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Amazon non ha trovato questo ASIN')
  await expect(dialog.getByRole('button', { name: /Accetta come nuovo riferimento|Ripristina/ })).toHaveCount(0)
})

test('exact ASIN searches show inactive last prices and daily coverage', async ({ page }) => {
  await page.goto('/catalog')
  const input = page.getByPlaceholder('ASIN, SKU o titolo')
  await input.fill(` ${asin} `)
  const product = page.getByRole('row').filter({ hasText: 'Archived product' })
  await expect(product).toContainText('Ultimo prezzo registrato')
  await expect(product).toContainText(/7[.,]90/)
  await input.fill('Archived')
  await expect(product).toHaveCount(0)
  await page.getByRole('tab', { name: 'Qualità listing' }).click()
  await expect(page.getByText(/ASIN attivi verificati oggi.*114 \/ 125/)).toBeVisible()
  await expect(page.getByText(/Scansione giornaliera alle 05:10 UTC/)).toBeVisible()
  await expect(page.getByRole('button', { name: /24 \/ 125/ })).toBeDisabled()
})

test('bulk variation restoration prepares eligible families, reports errors and never submits', async ({ page }) => {
  const requested: unknown[] = []
  await page.route('**/catalog-monitor/variations?**', route => route.fulfill({ json: [1, 2, 3].map((n) => ({
    parent_asin: 'P' + n, status: 'partial',
    children: [{ asin: 'C' + n, state: 'detached' }, { asin: 'extra', state: 'unexpected' }],
  })) }))
  await page.route('**/catalog-monitor/changes?**', route => route.fulfill({ json: [{
    id: 'queued', kind: 'variation_restore', status: 'valid', summary: { parent_asin: 'P3' },
  }] }))
  await page.route('**/catalog-monitor/variations/restore', route => {
    requested.push(route.request().postDataJSON())
    if (requested.length === 2) return route.fulfill({ status: 422, json: { detail: 'unavailable' } })
    return route.fulfill({ json: { batch_id: 'one', requests: [], skipped: [], not_restorable: [] } })
  })
  await page.goto('/catalog')
  await page.getByRole('tab', { name: 'Variazioni' }).click()
  await page.getByRole('button', { name: /ripristino di 2 famiglie/ }).click()
  await expect(page.getByRole('alert').filter({ hasText: 'P2' })).toBeVisible()
  expect(requested).toEqual([1, 2].map(n => ({ account_id: account, parent_asin: 'P' + n, child_asins: ['C' + n] })))
})
