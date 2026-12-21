import { expect, test, type Page } from '@playwright/test'

const asin = 'B0ABC12345'
const account = { id: 'account-it', account_name: 'Negozio IT', marketplace_country: 'IT', account_type: 'seller', is_active: true }
const item = {
  asin, title: 'Penne rigate', price: 15.39, review_count: 267, rating: 4.7,
  metric_sources: { price: 'price_snapshot', review_count: 'helium10', rating: 'helium10' },
  metric_dates: { price: '2026-11-17' },
}
const other = { asin: 'B0ABC98765', title: 'Spaghetti', price: 8, review_count: 0, rating: null }

async function setup(page: Page, results: object[], language = 'it', vendor = false) {
  const requests: Record<string, string>[] = []
  const report = {
    id: 'old', account_id: 'account-uk', title: 'Market Search: pasta', status: 'completed', marketplace: 'UK',
    product_snapshot: { ...item, metric_sources: null, helium10_fields: ['rating', 'review_count'] },
    competitor_data: [], source_asin: asin, created_at: '2026-11-18', competitor_count: 0,
  }
  await page.addInitScript(language => {
    localStorage.setItem('access_token', 'test')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language }, version: 0 }))
  }, language)
  const fixtures: Record<string, unknown> = {
    'auth/me': { id: 'user', email: 'qa@example.test' },
    'auth/organization': { id: 'org', my_role: 'admin' },
    accounts: [{ ...account, account_type: vendor ? 'vendor' : 'seller' }, { ...account, id: 'account-uk', account_name: 'Negozio UK', marketplace_country: 'UK' }],
    'catalog/products': [
      { ...other, current_price: '9.53', rating: '4.30', account_type: 'seller', is_active: true },
      { asin, title: item.title, current_price: 99, rating: null, review_count: null, account_type: 'vendor', is_active: true },
    ],
    'market-research': [report],
    'market-research/old': report,
  }
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname.split('/api/v1/')[1]
    if (path === 'market-research/market-search') {
      const body = route.request().postDataJSON()
      requests.push(body)
      return route.fulfill({ json: { ...body, results, total_found: results.length } })
    }
    return route.fulfill({ json: fixtures[path] ?? [] })
  })
  await page.goto('/market-research')
  await page.getByRole('combobox').filter({ hasText: /Seleziona account|Select account/ }).click()
  await page.getByRole('option', { name: account.account_name }).click()
  return requests
}

async function search(page: Page, query: string) {
  await page.getByRole('tab', { name: /Esplora il Mercato Simile|Explore Similar Market/ }).click()
  const input = page.getByPlaceholder(/wireless earbuds/)
  await input.fill(query)
  await input.press('Enter')
}

test('pasted ASIN selects the matching result and shows its price, reviews and rating throughout', async ({ page }) => {
  const requests = await setup(page, [other, item])
  await search(page, ' b0abc12345 ')
  const row = page.getByRole('row').filter({ hasText: asin })
  await expect(row).toBeVisible()
  expect(requests).toEqual([{ query: asin, search_type: 'asin', account_id: account.id, language: 'it', enrich_asin: true }])
  await expect(row.getByRole('radio')).toBeChecked()
  const reference = page.getByRole('region', { name: 'Riferimento selezionato' })
  await expect(reference).toContainText(item.title)
  const dialog = page.getByRole('dialog')
  for (const scope of [row, reference, dialog]) {
    if (scope === dialog) await row.getByText(item.title).click()
    for (const value of [/15,39\s*€/, '267', /4[.,]7/, 'Helium 10', /17 nov 2026/]) {
      await expect(scope).toContainText(value)
    }
  }
  await expect(dialog.getByRole('link')).toHaveAttribute('href', 'https://www.amazon.it/dp/' + asin)
  await page.keyboard.press('Escape')
  await page.getByRole('row').filter({ hasText: other.asin }).getByRole('radio').click()
  await expect(reference).toContainText(other.title)
  await expect(reference.getByText('0', { exact: true })).toBeVisible()
  await expect(reference).not.toContainText('Helium 10')
})

test('Amazon URL extracts only the ASIN and never substitutes another product for a missing match', async ({ page }) => {
  const requests = await setup(page, [other])
  await search(page, 'https://www.amazon.it/prodotto/dp/' + asin + '/ref=abc?tag=ignored')
  await expect(page.getByRole('row').filter({ hasText: other.asin })).toBeVisible()
  expect(requests[0]).toMatchObject({ query: asin, search_type: 'asin' })
  await expect(page.getByRole('radio')).not.toBeChecked()
  await expect(page.getByRole('button', { name: 'Genera Insight dal Riferimento' })).toBeDisabled()
  await expect(page.getByText(/B0ABC12345.*non compare/)).toBeVisible()
})

test('missing and unreliable values show specific explanations, with no invented numbers', async ({ page }) => {
  const requests = await setup(page, [{
    asin, price: null, price_unavailable_reason: 'pricing_forbidden', review_count: null,
    rating: null, enrichment_status: 'quota_exceeded',
  }, { ...other, price: 12345, price_unreliable: true }], 'en')
  await search(page, 'pasta ' + asin)
  const reference = page.getByRole('region', { name: 'Selected reference' })
  await expect(reference).toBeVisible()
  expect(requests[0].search_type).toBe('keyword')
  expect(requests[0]).not.toHaveProperty('enrich_asin')
  await expect(reference).toContainText(/Product Pricing/)
  await expect(reference).toContainText(/Helium 10.*(limit|quota)/i)
  await expect(page.getByText(/only price is available/i)).toHaveCount(0)
  await page.getByRole('row').filter({ hasText: other.asin }).getByRole('radio').click()
  await expect(reference).toContainText('Price not reliable')
  await expect(reference).not.toContainText('345')
})

test('catalog preview and saved report render the available metrics in their respective currencies', async ({ page }) => {
  const requests = await setup(page, [item])
  await page.getByRole('combobox').filter({ hasText: 'Seleziona prodotto' }).click()
  await page.getByRole('option', { name: /Spaghetti/ }).click()
  const preview = page.getByRole('tabpanel')
  await expect(preview).toContainText(/9,53\s*€/)
  await expect(preview).toContainText(/4[.,]3/)
  await page.getByText(/Ricerca di mercato.*pasta/i).click()
  const row = page.getByRole('row').filter({ hasText: asin }).first()
  await expect(row).toContainText('£')
  await expect(row).toContainText('Helium 10')
  await row.getByText(item.title).click()
  await expect(page.getByRole('dialog')).toContainText('267')
  await expect(page.getByRole('dialog')).toContainText(/4[.,]7/)
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'Cerca di nuovo questo ASIN' }).click()
  await expect(page.getByPlaceholder('e.g. B0GPDSF6CN')).toHaveValue(asin)
  const checkbox = page.getByRole('checkbox', { name: /Completa i dati.*Helium 10/ })
  await expect(checkbox).toBeChecked()
  await checkbox.uncheck()
  expect(requests).toHaveLength(0)
  await page.getByRole('button', { name: 'Cerca nel Mercato' }).click()
  await expect(page.getByRole('region', { name: 'Riferimento selezionato' })).toContainText(item.title)
  expect(requests).toEqual([{ account_id: 'account-uk', search_type: 'asin', query: asin, language: 'it', enrich_asin: false }])
})

test('empty reference metrics stay unavailable and never claim a price is available', async ({ page }) => {
  await setup(page, [{ asin, title: item.title, price: null, rating: null, review_count: null, enrichment_status: 'not_connected' }])
  await search(page, asin)
  const reference = page.getByRole('region', { name: 'Riferimento selezionato' })
  await expect(reference.getByText('N/D', { exact: true })).toHaveCount(3)
  await expect(reference).toContainText('Helium 10 non è collegato')
  await expect(page.getByText(/solo (il prezzo|dati di prezzo)/)).toHaveCount(0)
  await page.getByRole('row').filter({ hasText: asin }).getByText(item.title).click()
  await expect(page.getByRole('dialog')).toContainText('Helium 10 non è collegato')
})

test('generating a report preserves the source ASIN, values, dates and provenance without a second lookup', async ({ page }) => {
  const requests = await setup(page, [other, item])
  await page.route('**/api/v1/market-research/generate', route => route.fulfill({ json: { id: 'old' } }))
  await search(page, 'amazon.it/gp/product/' + asin)
  const generate = page.waitForRequest('**/api/v1/market-research/generate')
  await page.getByRole('button', { name: 'Genera Insight dal Riferimento' }).click()
  expect((await generate).postDataJSON()).toMatchObject({
    account_id: account.id, search_query: asin, search_type: 'asin', source_asin: asin,
    market_competitor_asins: [other.asin], market_search_results: [other, item],
  })
  expect(requests).toHaveLength(1)
})

test('Vendor product analysis fills exactly one ASIN on demand and reuses only its snapshot', async ({ page }) => {
  const requests = await setup(page, [other, item], 'it', true)
  await page.route('**/api/v1/market-research/generate', route => route.fulfill({ json: { id: 'old' } }))
  const preview = page.getByRole('tabpanel')
  await preview.getByRole('combobox').click()
  await page.getByRole('option', { name: /Penne rigate/ }).click()
  const fill = preview.getByRole('button', { name: 'Completa dati ASIN' })
  await expect(fill).toBeVisible()
  await expect(preview).toContainText(/massimo una richiesta Helium 10/)
  await expect(preview).not.toContainText('99,00')
  expect(requests).toHaveLength(0)
  await fill.click()
  await expect(preview).toContainText(/15,39\s*€/)
  await expect(preview).toContainText('267')
  await expect(preview).toContainText('4,7')
  await expect(preview).toContainText('17 nov 2026')
  expect(requests).toEqual([{
    search_type: 'asin', query: asin, account_id: account.id, language: 'it', enrich_asin: true, reference_only: true,
  }])
  const generate = page.waitForRequest('**/api/v1/market-research/generate')
  await preview.getByRole('button', { name: 'Genera Analisi' }).click()
  expect((await generate).postDataJSON()).toEqual({
    source_asin: asin, account_id: account.id, language: 'it', market_search_results: [item],
  })
  expect(requests).toHaveLength(1)
})

test('product lookups are discarded on ASIN and account changes, including a late response', async ({ page }) => {
  await setup(page, [item], 'it', true)
  let release!: () => void
  const delay = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/v1/market-research/market-search', async route => {
    await delay
    await route.fallback()
  }, { times: 1 })
  const preview = page.getByRole('tabpanel')
  const selectProduct = async (name: string) => {
    await preview.getByRole('combobox').click()
    await page.getByRole('option', { name, exact: false }).click()
  }
  await selectProduct(item.title)
  const lookup = preview.getByRole('button', { name: 'Completa dati ASIN' })
  const pending = page.waitForRequest('**/api/v1/market-research/market-search')
  await lookup.click()
  await pending
  await expect(preview.getByRole('button', { name: 'Genera Analisi' })).toBeDisabled()
  await selectProduct(other.title)
  const response = page.waitForResponse('**/api/v1/market-research/market-search')
  release()
  await response
  await expect(preview).toContainText(/9,53\s*€/)
  await selectProduct(item.title)
  await expect(preview).not.toContainText('15,39')
  await lookup.click()
  await expect(preview).toContainText('15,39')
  await page.getByRole('combobox').filter({ hasText: account.account_name }).click()
  await page.getByRole('option', { name: 'Negozio UK' }).click()
  await selectProduct(item.title)
  await expect(preview).not.toContainText('15,39')
  await page.route('**/api/v1/market-research/generate', route => route.fulfill({ json: { id: 'old' } }))
  const generate = page.waitForRequest('**/api/v1/market-research/generate')
  await preview.getByRole('button', { name: 'Genera Analisi' }).click()
  expect((await generate).postDataJSON()).toEqual({ source_asin: asin, account_id: 'account-uk', language: 'it' })
})


test('fills a selected competitor on demand without changing the sample or replacing measured values', async ({ page }) => {
  const requests = await setup(page, [item, other], 'it', true)
  await search(page, asin)
  const second = page.getByRole('row').filter({ hasText: other.asin })
  await second.getByRole('radio').click()
  await page.route('**/api/v1/market-research/market-search', route => {
    const body = route.request().postDataJSON()
    requests.push(body)
    return route.fulfill({ json: { results: [
      item, { ...other, price: 17.90, review_count: 339, rating: 4.3, metric_sources: { rating: 'helium10' },
        estimated_monthly_sales: 364, helium10_fields: ['rating', 'estimated_monthly_sales'] },
    ] } })
  })
  const panel = page.getByRole('region', { name: 'Riferimento selezionato' })
  await page.getByRole('button', { name: 'Completa dati ASIN' }).click()
  await expect(second).toContainText(/4,3/)
  await expect(second).toContainText('364 unità/mese')
  await expect(panel).toContainText(/8,00\s*€/)
  await expect(panel).toContainText('Helium 10')
  await expect(panel.getByText('0', { exact: true })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: asin })).toContainText(/15,39\s*€/)
  expect(requests).toHaveLength(2)
  expect(requests[1]).toMatchObject({ query: other.asin, reference_only: true, enrich_asin: true })
})


test('sample completion fills only gaps and advances in explicit, relevant batches of five', async ({ page }) => {
  const peers = Array.from({ length: 7 }, (_, i) => ({
    asin: 'B0TARGET0' + i, category: 'Pasta', title: 'Pasta ' + i,
    price: i ? null : 8, review_count: i ? null : 0, rating: null,
  }))
  await setup(page, [
    { ...item, category: 'Pasta' }, { ...other, category: 'Accessori' }, ...peers,
  ], 'it', true)
  const calls: { targets: { asin: string; fields: string[] }[] }[] = []
  await page.route('**/api/v1/market-research/complete-metrics', route => {
    const body = route.request().postDataJSON()
    calls.push(body)
    return route.fulfill({ json: body.targets.map(({ asin }: { asin: string }) => ({
      asin, price: 13.11, rating: 4.3, review_count: 77,
      metric_sources: { price: 'helium10', rating: 'helium10', review_count: 'helium10' },
    })) })
  })
  await search(page, asin)
  const first = page.getByRole('button', { name: 'Completa dati del campione · 5 ASIN' })
  await expect(first).toBeVisible()
  expect(calls).toHaveLength(0)
  await first.click()
  const second = page.getByRole('button', { name: 'Completa dati del campione · 2 ASIN' })
  await expect(second).toBeVisible()
  expect(calls).toHaveLength(1)
  expect(calls[0].targets.map(t => t.asin)).toEqual(peers.slice(0, 5).map(p => p.asin))
  expect(calls[0].targets[0].fields).toEqual(['rating'])
  const row = page.getByRole('row').filter({ hasText: peers[0].asin })
  await expect(row).toContainText(/8,00\s*€/)
  await expect(row.getByText('0', { exact: true })).toBeVisible()
  await expect(row).toContainText('4,3')
  await expect(page.getByRole('row').filter({ hasText: other.asin })).not.toContainText('Helium 10')
  await second.click()
  await expect(page.getByText('8/8 ASIN completi', { exact: false })).toBeVisible()
  expect(calls).toHaveLength(2)
  expect(calls[1].targets.map(t => t.asin)).toEqual(peers.slice(5).map(p => p.asin))
  await page.route('**/api/v1/market-research/generate', route => route.fulfill({ json: { id: 'old' } }))
  const generated = page.waitForRequest('**/api/v1/market-research/generate')
  await page.getByRole('button', { name: 'Genera Insight dal Riferimento' }).click()
  const body = (await generated).postDataJSON()
  expect(body.market_search_results[1]).toMatchObject({ asin: peers[0].asin, price: 8, review_count: 0, rating: 4.3 })
  expect(body.market_search_results[7]).toMatchObject({ asin: peers[6].asin, price: 13.11, review_count: 77 })
})

test('a saved comparison uses its own account, keeps historical evidence intact and stops at quota', async ({ page }) => {
  await setup(page, [])
  const peers = Array.from({ length: 7 }, (_, i) => ({
    asin: 'B0TARGET0' + i, category: 'Pasta', title: 'Pasta ' + i, price: null, rating: null, review_count: null,
  }))
  await page.route('**/api/v1/market-research/old', route => route.fulfill({ json: {
    id: 'old', account_id: 'account-uk', title: 'Market Search: pasta', status: 'completed', marketplace: 'UK',
    product_snapshot: { ...item, category: 'Pasta' }, competitor_data: peers,
    source_asin: asin, created_at: '2026-11-18', competitor_count: 7,
  } }))
  await page.route('**/api/v1/market-research/old/comparison-matrix', route => route.fulfill({ json: {
    dimensions: [], overall_score: null, opportunities: [],
  } }))
  const calls: string[] = []
  await page.route('**/api/v1/market-research/complete-metrics', route => {
    const body = route.request().postDataJSON()
    calls.push(body)
    return route.fulfill({ json: body.targets.map(({ asin: id }: { asin: string }, index: number) => index > 1
      ? { asin: id, enrichment_status: 'quota_exceeded' }
      : { asin: id, price: 9.11, rating: 4.1, review_count: 123, metric_sources: { price: 'helium10' } }) })
  })
  await page.getByText(/Ricerca di mercato.*pasta/i).click()
  const recent = page.getByRole('region', { name: 'Confronto recente' })
  const check = recent.getByRole('button', { name: 'Verifica dati recenti · 5 ASIN' })
  await expect(check).toBeVisible()
  expect(calls).toHaveLength(0)
  await check.click()
  await expect(recent).toContainText(/Helium 10 ha raggiunto il limite/)
  await expect(recent).toContainText('2/8 ASIN completi')
  await expect(recent.getByRole('row').filter({ hasText: asin })).toContainText(/9,11/)
  await expect(recent.getByRole('row').filter({ hasText: peers[0].asin })).toContainText('£')
  await expect(recent).not.toContainText('267')
  await expect(page.getByRole('row').filter({ hasText: asin }).last()).toContainText('267')
  await expect(page.getByRole('row').filter({ hasText: peers[0].asin }).last()).toContainText('N/D')
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatchObject({ account_id: 'account-uk', report_id: 'old',
    targets: [asin, ...peers.slice(0, 4).map(p => p.asin)].map(asin => ({ asin, fields: ['price', 'rating', 'review_count'] })),
  })
})
