import { readFile } from 'node:fs/promises'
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

test('catalogue separates barcodes from SKUs in the product view and download', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/catalog/products?**', route => route.fulfill({ json: [
    { id: 'item1', account_id: account, account_type: 'vendor', asin, sku: '0036000291452',
      title: 'Brodo vegetale', category: 'Brodi', current_bsr: 81, is_active: true },
    { id: 'item2', account_id: account, account_type: 'vendor', asin: 'B0TEST0002', sku: 'ART-01',
      title: 'Pasta', is_active: true },
    { id: 'item3', account_id: account, account_type: 'vendor', asin: 'B0TEST0003', sku: null,
      title: 'Riso', is_active: true },
  ] }))
  await page.goto('/catalog')
  await expect(page).toHaveTitle(/Inthezon/)
  const first = page.getByRole('row').filter({ hasText: asin })
  await expect(first).toContainText('EAN 0036000291452')
  await expect(page.getByRole('row').filter({ hasText: 'Pasta' })).toContainText('SKU ART-01')
  const file = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Esporta', exact: true }).click()
  const csv = await readFile(await (await file).path(), 'utf8')
  expect(csv).toContain('ASIN,SKU,EAN,')
  expect(csv).toContain(asin + ',,0036000291452,Brodo vegetale')
  expect(csv).toContain('B0TEST0002,ART-01,,Pasta')
  await page.getByRole('row').filter({ hasText: 'Riso' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText('SKU', { exact: true })).toHaveCount(0)
  await page.keyboard.press('Escape')
  await first.click()
  await expect(dialog.getByText('EAN', { exact: true })).toBeVisible()
  await expect(dialog).toContainText('0036000291452')
  await expect(dialog).toContainText('Brodi')
  await expect(dialog.getByRole('link', { name: /Apri su Amazon/ })).toHaveAttribute('href', 'https://www.amazon.it/dp/' + asin)
  await expect(page.locator('vite-error-overlay')).toHaveCount(0)
  expect(errors).toEqual([])
})

test('approvals hold file-only updates out of submissions and count only successful changes', async ({ page }) => {
  const requests: unknown[] = []
  const common = { account_id: account, batch_id: 'batch', status: 'approved', kind: 'content_restore',
    created_at: '2026-12-15T05:10:00Z', validation_issues: [] }
  const manual = { ...common, id: 'manual', asin, sku: 'ART-01', product_type: 'FOOD', file_only: true }
  const excluded = { ...manual, id: 'excluded', batch_id: 'another', asin: 'B0TEST0003', sku: null }
  const api = { ...common, id: 'api', asin: 'B0TEST0002', file_only: false }
  await page.route('**/catalog-monitor/changes?**', route => route.fulfill({ json: [manual, api, excluded] }))
  await page.route('**/catalog-monitor/changes/submit', route => {
    requests.push(route.request().postDataJSON())
    return route.fulfill({ json: { requests: [{ ...api, status: 'failed' }], skipped: {} } })
  })
  await page.goto('/catalog')
  await page.getByRole('tab', { name: /Approvazioni/ }).click()
  const submit = page.getByRole('button', { name: 'Invia ad Amazon', exact: true })
  const fileRow = page.getByRole('row').filter({ hasText: asin })
  await fileRow.getByRole('checkbox').check()
  await expect(fileRow).not.toContainText('Nessun problema')
  const missing = page.getByRole('region').filter({ hasText: excluded.asin })
  await expect(missing).toContainText('esclusa dal file')
  await expect(missing.getByRole('button', { name: /Scarica file|Segna come caricato/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Scarica file per Vendor Central' })).toBeEnabled()
  await expect(submit).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Approva', exact: true })).toBeDisabled()
  await page.getByRole('row').filter({ hasText: api.asin }).getByRole('checkbox').check()
  await submit.click()
  const dialog = page.getByRole('alertdialog')
  await expect(dialog).toContainText('Le altre richieste selezionate (1)')
  expect(requests).toEqual([])
  await dialog.getByRole('button', { name: 'Invia ad Amazon' }).click()
  const alert = page.getByRole('alert').filter({ hasText: 'Richieste inviate ad Amazon' })
  await expect(alert).toContainText('Richieste inviate ad Amazon: 0')
  await expect(alert).toContainText('Non riuscite: 1')
  expect(requests).toEqual([{ ids: ['api'] }])
})


test('Vendor approval check downloads only approved weights and gives a separate manual variation checklist', async ({ page }) => {
  const requests: string[] = []
  const base = { account_id: account, batch_id: 'vendor-batch', kind: 'content_restore',
    status: 'file_only', operation: 'PATCH', sku: null, product_type: 'NOODLE', file_only: true,
    created_at: '2026-12-15T05:10:00Z' }
  const cuisine = { ...base, id: 'cuisine', asin, summary: { changes: [
    { field: 'attribute:cuisine', from: [], to: [{ value: 'Italian' }] },
  ] } }
  const weight = { ...base, id: 'weight', asin: 'B0TEST0002', product_type: 'PACKAGED_SOUP_AND_STEW', status: 'approved',
    summary: { changes: [{ field: 'attribute:item_package_weight', from: [], to: [{ value: 400, unit: 'grams' }] }] } }
  const family = { ...base, id: 'variant', asin: 'B0TEST0003', kind: 'variation_restore',
    summary: { parent_sku_missing: true, parent_asin: 'B0TEST0004', variation_theme: 'SIZE_NAME' } }
  const rows = [cuisine, weight, family]
  const messages = [{ messageId: 1, sku: 'SKU-weight', operationType: 'PATCH', productType: weight.product_type,
    patches: [{ op: 'replace', path: '/attributes/item_package_weight', value: [{ value: 400, unit: 'grams' }] }] }]
  await page.route('**/api/v1/accounts', route => route.fulfill({ json: [
    { id: account, account_name: 'Sample', account_type: 'vendor', marketplace_country: 'IT', is_active: true },
  ] }))
  await page.route('**/catalog-monitor/changes**', route => {
    const url = new URL(route.request().url())
    requests.push(route.request().method() + ' ' + url.pathname.split('/').pop())
    if (url.pathname.endsWith('/changes')) return route.fulfill({ json: rows })
    expect(url.searchParams.get('batch_id')).toBe('vendor-batch')
    expect(url.searchParams.get('account_id')).toBe(account)
    return route.fulfill({ json: {
      checks: rows.map((r, i) => ({ id: r.id, sku: 'SKU-' + r.id, product_type: r.product_type, reason: ['approval', null, 'parent'][i] })),
      feed: { header: { sellerId: 'TEST', version: '2.0' }, messages },
    } })
  })
  await page.goto('/catalog')
  await page.getByRole('tab', { name: /Approvazioni/ }).click()
  const file = page.getByRole('button', { name: /Scarica file per Vendor Central/ })
  const checklist = page.getByRole('button', { name: 'Scarica lista di verifica' })
  const check = page.getByRole('button', { name: 'Verifica SKU su Amazon' })
  await expect(check).toBeVisible()
  await expect(file).toHaveCount(0)
  const offline = page.waitForEvent('download')
  await checklist.click()
  const text = await readFile(await (await offline).path(), 'utf8')
  for (const token of ['NON caricare', 'cuisine', 'item_package_weight', '400', 'grams', 'B0TEST0004', 'SIZE_NAME', 'BOZZA']) {
    expect(text).toContain(token)
  }
  expect(requests.filter(v => v !== 'GET changes')).toEqual([])
  await check.click()
  await expect(page.getByRole('row').filter({ hasText: cuisine.asin })).toContainText('approvazione di un amministratore')
  await expect(page.getByRole('row').filter({ hasText: weight.asin })).toContainText('Inclusa nel file')
  await expect(page.getByRole('row').filter({ hasText: family.asin })).toContainText('Verifica il parent')
  await expect(page.getByText(/esclusa dal file/)).toHaveCount(0)
  const download = page.waitForEvent('download')
  await file.click()
  expect(JSON.parse(await readFile(await (await download).path(), 'utf8')).messages).toEqual(messages)
  await expect(page.getByRole('button', { name: /Segna come caricato/ })).toHaveCount(0)
  expect(requests.filter(v => v !== 'GET changes')).toEqual(['GET file-preflight'])
})

test('a multi-account approval queue only loads after an explicit marketplace selection', async ({ page }) => {
  const second = '10000000-0000-4000-8000-000000000002'
  const queues: (string | null)[] = []
  await page.route('**/api/v1/accounts', route => route.fulfill({ json: [
    { id: account, account_name: 'Sample', marketplace_country: 'ES', is_active: true },
    { id: second, account_name: 'Other', marketplace_country: 'IT', is_active: true },
  ] }))
  await page.route('**/catalog-monitor/changes?**', route => {
    queues.push(new URL(route.request().url()).searchParams.get('account_id'))
    return route.fulfill({ json: [] })
  })
  await page.goto('/catalog')
  await page.getByRole('tab', { name: 'Approvazioni' }).click()
  await expect(page.getByText(/Questa sezione riguarda un solo account/)).toBeVisible()
  expect(queues).toEqual([])
  await page.getByRole('combobox', { name: 'Account' }).click()
  await page.getByRole('option', { name: /Other.*IT/ }).click()
  await expect.poll(() => queues).toContain(second)
  expect(queues.every(id => id === second)).toBe(true)
  await page.getByRole('tab', { name: 'Prodotti' }).click()
  await expect(page.getByRole('combobox', { name: 'Account' })).toContainText('Other')
})
