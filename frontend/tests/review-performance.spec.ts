import { createHash } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'

const id = '10000000-0000-4000-8000-000000000022'
const start = '2026-12-01'
const end = '2026-12-16'
const asin = 'B0EXAMPLE1'
const metric = (value: number | null) => ({ value, is_available: value !== null })
const common = {
  total_sales: metric(800), ad_sales: metric(200), organic_sales: metric(600), ad_spend: metric(50),
  ad_share_pct: metric(25), organic_share_pct: metric(75), tacos: metric(6.25), acos: metric(25), roas: metric(4),
}

async function setup(page: Page, vendor = false, overrides: Record<string, unknown> = {}, masked = false) {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', item => { if (item.type() === 'error') errors.push(item.text()) })
  await page.addInitScript(({ start, end, id, masked }) => {
    localStorage.setItem('access_token', 'fixture-token')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({
      state: { accountIds: [id], campaignPrivacy: masked, datePreset: 'custom', customStartDate: start, customEndDate: end },
      version: 0,
    }))
  }, { start, end, id, masked })
  await page.route('https://fonts.googleapis.com/**', route => route.fulfill({ contentType: 'text/css', body: '' }))
  const reason = vendor ? 'Sconosciuto' : 'DAMAGED'
  const missing = metric(null)
  const fixtures: Record<string, unknown> = {
    'auth/me': { id, email: 'qa@example.test', full_name: 'QA', is_active: true },
    'auth/organization': { id, name: 'Test', my_role: 'admin', timezone: 'Europe/Rome' },
    accounts: [{ id, account_name: 'Test Italia', account_type: vendor ? 'vendor' : 'seller', marketplace_country: 'IT',
      is_active: true, ads_connection_state: 'missing_refresh_token' }],
    'analytics/dashboard': { average_order_value: missing, conversion_rate: missing, return_rate: missing, active_asins: 1 },
    'reports/sales/aggregated': [{ date: start, total_sales: 1000, total_units: 200, total_orders: 120, currency: 'EUR' }],
    'analytics/product-trends': { products: [], summary: { eligible_products: 0 },
      insights: { summary: '', key_trends: [], risks: [], opportunities: [], recommendations: [] } },
    'analytics/ads-vs-organic': {
      currency: 'EUR', currencies: ['EUR'], retail_coverage: 'full', ads_coverage: 'partial',
      summary: { ...common, total_sales: metric(1000), ad_sales: metric(230), ad_spend: metric(57) },
      comparable_summary: common, comparable_days: 10, comparable_from: start, comparable_to: '2026-12-14',
      time_series: [], ...overrides,
    },
    'analytics/orders-by-hour': Array.from({ length: 24 }, (_, hour) => ({
      hour, timezone: 'Europe/Rome', orders: vendor ? 0 : hour, vendor_purchase_orders: null,
      coverage: vendor ? 'none' : 'partial',
    })),
    'analytics/returns': {
      summary: { total_returns: 2, coverage: 'partial', return_rate_available: false, return_rate: null,
        top_reason: reason, sources: [vendor ? 'vendor_sourcing' : 'seller_returns'] },
      top_asins_by_returns: [{ asin, quantity_returned: 2, primary_reason: reason, disposition: 'Unknown' }],
      reason_breakdown: [{ reason, quantity: 2 }], return_rate_over_time: [],
    },
    forecasts: [{ id, account_id: id, asin, forecast_type: 'sales', horizon_days: 1,
      predictions: [{ date: end, predicted_value: 90, lower_bound: 75, upper_bound: 110 }],
      historical_data: [{ date: start, value: 80 }], generated_at: '2026-12-01T10:00:00Z',
      mape: 301, rmse: 249, confidence_level: 'low', confidence_interval: 0.95, model_used: 'simple',
      data_quality_notes: ['Short history — fewer than 12 months limits reliability'] }],
  }
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    const key = url.pathname.slice('/api/v1/'.length)
    if (key === 'analytics/ads-vs-organic') {
      expect(url.searchParams.get('date_from')).toBe(start)
      expect(url.searchParams.get('date_to')).toBe(end)
      expect(url.searchParams.getAll('account_ids')).toEqual([id])
    }
    await route.fulfill({ json: fixtures[key] ?? [] })
  })
  return errors
}

test('common days show their own paid share, organic estimate and spend ratios', async ({ page }) => {
  const errors = await setup(page)
  await page.goto('/performance')
  await expect(page).toHaveTitle(/Inthezon/)
  await expect(page.getByText(/Giorni confrontabili.*10 su 16/)).toBeVisible()
  await expect(page.getByText('Vendite organiche stimate').locator('..')).toContainText(/600,00.*75,0%/)
  await expect(page.getByText('TACoS', { exact: true }).locator('..')).toContainText('6,25%')
  await expect(page.getByText('ACoS', { exact: true }).locator('..')).toContainText('25,0%')
  await expect(page.getByText('ROAS', { exact: true }).locator('..')).toContainText('4,0×')
  await expect(page.getByText('Righe d’ordine', { exact: true }).first().locator('..')).toContainText('120')
  await expect(page.getByText(/Ordini Seller distinti registrati/)).toContainText('276')
  await expect(page.getByText('Ordini totali', { exact: true })).toHaveCount(0)
  await expect(page.getByText(/Copertura parziale. Il grafico/)).toBeVisible()
  await expect(page.getByText(/Distribuzione per ora del giorno.*Europe\/Rome/)).toBeVisible()
  await page.getByText('Tabella degli ordini per ora').click()
  const hourly = page.getByRole('table', { name: 'Ordini per ora' })
  await expect(hourly.getByRole('row')).toHaveCount(25)
  await expect(hourly.getByRole('row', { name: /00:00/ }).getByRole('cell')).toHaveText('0')
  await expect(hourly.getByRole('row', { name: /23:00/ }).getByRole('cell')).toHaveText('23')
  await expect(hourly).not.toContainText('Vendor')
  await page.getByRole('tab', { name: 'Ads vs Organico' }).click()
  await expect(page.getByText(/I totali sotto includono/)).toBeVisible()
  await expect(page.getByText(/Nessun account ha una connessione Amazon Ads completa/)).toHaveCount(0)
  await expect(page.getByText('Vendite totali', { exact: true }).last().locator('..')).toContainText('1.000,00')
  await expect(page.getByText('Vendite organiche stimate').locator('..')).toContainText('600,00')
  await expect(page.locator('vite-error-overlay')).toHaveCount(0)
  expect(errors).toEqual([])
})

test('Vendor overview skips PO hours and both tabs derive shares on verified dates only', async ({ page }) => {
  const missingSplit = { ...common, organic_sales: metric(null), ad_share_pct: metric(null), organic_share_pct: metric(null) }
  const errors = await setup(page, true, {
    granularity: 'monthly', group_by: 'month', ads_coverage: 'full', comparable_days: 16,
    comparable_to: end, comparable_summary: missingSplit, summary: missingSplit,
    time_series: [{ date: start, total_sales: 800, ad_sales: 200, organic_sales: null }],
  })
  const calls: string[] = []
  page.on('request', request => { if (request.url().includes('/orders-by-hour')) calls.push(request.url()) })
  await page.goto('/performance')
  await expect(page.getByText('Vendite organiche stimate').locator('..')).toContainText(/600,00.*75,0%/)
  await expect(page.getByText('Ordini per ora', { exact: true })).toHaveCount(0)
  await expect(page.locator('div[style*="width: 25%"]')).toHaveCount(0)
  expect(calls).toEqual([])
  await page.getByRole('tab', { name: 'Ads vs Organico' }).click()
  await expect(page.getByText('% Organico', { exact: true }).locator('..')).toContainText('75.0%')
  await expect(page.getByText('% da Ads', { exact: true }).locator('..')).toContainText('25.0%')
  await expect(page.getByText('Vendite organiche', { exact: true }).first().locator('..')).toContainText('600,00')
  await expect(page.locator('.recharts-bar-rectangle')).toHaveCount(2)
  expect(errors).toEqual([])
})

test('a measured zero Ads amount remains different from unknown attribution', async ({ page }) => {
  const summary = { ...common, ad_sales: metric(0), organic_sales: metric(null),
    ad_share_pct: metric(null), organic_share_pct: metric(null) }
  await setup(page, false, { ads_coverage: 'full', comparable_days: 16, comparable_summary: summary, summary })
  await page.goto('/performance?tab=ads-vs-organic')
  await expect(page.getByText('% Organico', { exact: true }).locator('..')).toContainText('100.0%')
  await expect(page.getByText('% da Ads', { exact: true }).locator('..')).toContainText('0.0%')
  await page.route('**/analytics/ads-vs-organic?**', route => route.fulfill({ json: {
    currency: 'EUR', currencies: ['EUR'], retail_coverage: 'full', ads_coverage: 'full',
    summary: { ...summary, ad_sales: metric(null) }, time_series: [],
  } }))
  await page.reload()
  await expect(page.getByText(/non consentono di calcolare/)).toBeVisible()
  await expect(page.getByText('% Organico', { exact: true })).toHaveCount(0)
  await expect(page.getByText('% da Ads', { exact: true })).toHaveCount(0)
})

test('Vendor attribution above shipped revenue compares the two sources without negative organic sales', async ({ page }) => {
  const summary = {
    ...common, ad_sales: metric(950), total_sales: metric(800), organic_sales: metric(null),
    organic_share_pct: metric(null), ad_share_pct: metric(null), acos: metric(5.26), roas: metric(19),
  }
  const errors = await setup(page, true, {
    granularity: 'monthly', group_by: 'month', ads_coverage: 'full', comparable_days: 16,
    comparable_to: end, comparable_summary: summary, summary,
    time_series: [{ date: start, total_sales: 800, ad_sales: 950, organic_sales: null }],
  })
  await page.goto('/performance')
  await expect(page.getByText(/superano i ricavi da spedizioni di 150,00/)).toBeVisible()
  await expect(page.getByText('Vendite organiche stimate')).toHaveCount(0)
  await page.getByRole('tab', { name: 'Ads vs Organico' }).click()
  await expect(page.getByRole('heading', { name: 'Vendite Retail e vendite attribuite alle Ads' })).toBeVisible()
  await expect(page.getByText(/superano i ricavi da spedizioni di 150,00/)).toBeVisible()
  await expect(page.getByText('% Organico', { exact: true })).toHaveCount(0)
  await expect(page.getByText('Vendite organiche', { exact: true })).toHaveCount(0)
  await expect(page.getByText('ROAS', { exact: true }).locator('..')).toContainText('19,0×')
  await expect(page.locator('.recharts-legend-item-text')).toHaveText(['Vendite advertising', 'Vendite totali'])
  expect(errors).toEqual([])
})

test('a day above Retail stays visible even when the period has a valid split', async ({ page }) => {
  const errors = await setup(page, false, {
    granularity: 'daily', group_by: 'day', ads_coverage: 'full', comparable_days: 16,
    comparable_to: end, comparable_summary: common, summary: common,
    time_series: [
      { date: start, total_sales: 50, ad_sales: 70, organic_sales: null },
      { date: end, total_sales: 750, ad_sales: 130, organic_sales: 620 },
    ],
  })
  await page.goto('/performance?tab=ads-vs-organic')
  await expect(page.getByText('% Organico', { exact: true }).locator('..')).toContainText('75.0%')
  await expect(page.locator('.recharts-legend-item-text')).toHaveText(['Vendite advertising', 'Vendite totali'])
  await expect(page.locator('.recharts-bar-rectangle')).toHaveCount(4)
  await expect(page.getByText(/superano le vendite Retail di/)).toHaveCount(0)
  expect(errors).toEqual([])
})

test('no common dates and mixed currencies withhold unsupported ratios', async ({ page }) => {
  await setup(page, false, { comparable_summary: null, comparable_days: 0 })
  await page.goto('/performance')
  await expect(page.getByText(/Non ci sono giorni/)).toBeVisible()
  await expect(page.getByText('TACoS', { exact: true })).toHaveCount(0)
  await page.route('**/analytics/ads-vs-organic?**', route => route.fulfill({ json: {
    currency: null, currencies: ['EUR', 'GBP'], comparable_summary: common, comparable_days: 10,
  } }))
  await page.reload()
  await expect(page.getByText(/stessa valuta/)).toBeVisible()
  await expect(page.getByText('TACoS', { exact: true })).toHaveCount(0)
})

for (const vendor of [false, true]) {
  test((vendor ? 'Vendor' : 'Seller') + ' keeps measured returns and only supported details', async ({ page }) => {
    const errors = await setup(page, vendor)
    await page.goto('/performance')
    if (vendor) await expect(page.getByRole('heading', { name: 'Ordini per ora' })).toHaveCount(0)
    await page.getByRole('tab', { name: 'Analisi Resi' }).click()
    await expect(page.getByRole('cell', { name: asin })).toBeVisible()
    await expect(page.getByRole('columnheader', { name: /disposition/i })).toHaveCount(0)
    await expect(page.getByText(/Sconosciuto|Unknown/)).toHaveCount(0)
    if (vendor) {
      await expect(page.getByText(/Amazon fornisce le quantità rese Vendor/)).toBeVisible()
      await expect(page.getByText('Motivi di reso', { exact: true })).toHaveCount(0)
    } else {
      await expect(page.getByRole('cell', { name: 'DAMAGED' })).toBeVisible()
      await expect(page.getByText('Motivi di reso', { exact: true })).toBeVisible()
    }
    expect(errors).toEqual([])
  })
}

test('returns link only to stores reporting that ASIN and keep internal analytics navigation', async ({ page }) => {
  const errors = await setup(page, true)
  await page.route('**/analytics/returns?*', route => route.fulfill({ json: {
    summary: { total_returns: 5, coverage: 'full', sources: ['vendor_sourcing'] },
    top_asins_by_returns: [
      { asin, title: 'Brodo vegetale', marketplace_countries: ['IT'], quantity_returned: 2, sku: '4006381333931' },
      { asin: 'B0EXAMPLE2', marketplace_countries: ['GB', 'UK', 'DE', 'invalid.example'], quantity_returned: 2 },
      { asin: '../invalid', title: 'Invalid ASIN', marketplace_countries: ['IT'], quantity_returned: 1 },
    ],
    reason_breakdown: [], return_rate_over_time: [],
  } }))
  await page.goto('/performance?tab=returns')
  const links = page.getByRole('link', { name: /Apri su Amazon/ })
  await expect(links).toHaveCount(3)
  const product = links.filter({ hasText: 'Brodo vegetale' })
  await expect(product).toHaveAttribute('href', 'https://www.amazon.it/dp/' + asin)
  await expect(product).toHaveAttribute('target', '_blank')
  await expect(product).toHaveAttribute('rel', 'noopener noreferrer')
  await expect(page.getByRole('link', { name: /Apri su Amazon.*UK/ })).toHaveAttribute('href', 'https://www.amazon.co.uk/dp/B0EXAMPLE2')
  await expect(page.getByRole('link', { name: /Apri su Amazon.*DE/ })).toHaveAttribute('href', 'https://www.amazon.de/dp/B0EXAMPLE2')
  await expect(page.getByRole('link', { name: asin, exact: true })).toHaveAttribute('href', '/analytics/product/' + asin)
  await expect(page.getByText('EAN 4006381333931')).toBeVisible()
  await expect(page.getByText('Invalid ASIN')).toBeVisible()
  expect(errors).toEqual([])
})

test('weekly reader and local import stay hidden while sales forecasts, inventory and bulk remain', async ({ page }) => {
  const errors = await setup(page)
  for (const route of ['/brand-intelligence', '/brand-pulse']) {
    await page.goto(route)
    await expect(page).toHaveURL(/\/performance/)
    await expect(page.getByRole('tab', { name: 'Inventario', exact: true })).toBeVisible()
    await expect(page.locator('a[href="/brand-intelligence"]')).toHaveCount(0)
  }
  await page.goto('/catalog?tab=import')
  await expect(page.getByRole('tab', { name: 'Aggiornamento massivo' })).toBeVisible()
  await expect(page.getByRole('tab', { name: 'Importa', exact: true })).toHaveCount(0)
  await page.goto('/forecasts')
  await expect(page.getByRole('heading', { name: 'Previsione vendite ' + asin, exact: true })).toBeVisible()
  await expect(page.getByText(/Previsione a 1 giorno con/)).toBeVisible()
  await expect(page.getByText('Previsioni per ASIN', { exact: true })).toBeVisible()
  await expect(page.getByText(/Storico limitato o irregolare/)).toBeVisible()
  await expect(page.locator('main')).not.toContainText(/MAPE|RMSE|affidabilità/i)
  expect(errors).toEqual([])
})

test('advertised ASIN filters both the split and campaign table, clearing it restores the period', async ({ page }) => {
  const errors = await setup(page)
  await page.route('**/catalog/products?*', route => route.fulfill({ json: [{ asin, title: 'Filtro' }] }))
  await page.route('**/analytics/advertising?*', route => {
    const filtered = new URL(route.request().url()).searchParams.get('asin') === asin
    return route.fulfill({ json: {
      coverage: 'partial', currency: 'EUR', currencies: ['EUR'],
      campaigns: [{
        account_id: id, campaign_id: '001', campaign_name: 'Promozione', campaign_type: 'sp',
        currency: 'EUR', spend: 10, impressions: 120, clicks: 4, ctr: 3.33, sales: filtered ? 40 : 110,
        orders: filtered ? 3 : 7, acos: filtered ? 25 : 9.09, roas: filtered ? 4 : 11,
      }],
    } })
  })
  await page.goto('/performance?tab=ads-vs-organic')
  const campaign = page.getByRole('row', { name: /Promozione/ })
  await expect(campaign).toContainText('110,00 €')
  await page.getByRole('combobox').filter({ hasText: 'Tutti gli ASIN' }).click()
  await page.getByRole('option', { name: /Filtro/ }).click()
  await expect(page.getByText(/La tabella include solo l’ASIN/)).toBeVisible()
  await expect(campaign).toContainText('40,00 €')
  await expect(campaign.getByRole('cell', { name: '3', exact: true })).toBeVisible()
  await expect(campaign).toContainText('4,00×')
  await page.getByRole('combobox').filter({ hasText: 'Filtro' }).click()
  await page.getByRole('option', { name: 'Tutti gli ASIN' }).click()
  await expect(campaign).toContainText('110,00 €')
  expect(errors).toEqual([])
})

test('missing conversions stay unknown in campaign rows, format totals and ASINs, measured zeroes stay zero', async ({ page }) => {
  const errors = await setup(page)
  const campaign = {
    account_id: id, campaign_id: '001', campaign_name: 'Incomplete', campaign_type: 'sp',
    currency: 'EUR', spend: 10, impressions: 120, clicks: 4, ctr: null, sales: null, orders: null, acos: null, roas: null,
  }
  const zero = { ...campaign, campaign_id: '002', campaign_name: 'Zero', sales: 0, orders: 0, roas: 0 }
  await page.route('**/analytics/advertising?*', route => route.fulfill({ json: {
    coverage: 'partial', currency: 'EUR', currencies: ['EUR'], total_sales: null, total_spend: 20,
    campaigns: [campaign, zero], top_campaigns: [campaign, zero], underperforming_campaigns: [],
    total_impressions: 240, total_clicks: 8, recommendations: [], overall_acos: null, overall_roas: null,
  } }))
  await page.route('**/analytics/per-product-performance?*', route => route.fulfill({ json: {
    currency: 'EUR', total: 4, catalog_total: 4, vendor_only: true, items: [
      { asin, total_units: 1, total_revenue: 125, ad_spend: null, ad_sales: null, ad_orders: null, acos: 0, roas: 0 },
      { asin: 'B0EXAMPLE2', total_units: 2, total_revenue: 225, ad_spend: 12, ad_sales: 0, ad_orders: 0, acos: null, roas: 0 },
      { asin: 'B0EXAMPLE3', title: 'Filtro', sku: 'MT-42', total_units: 8, total_revenue: 300, ad_spend: 10, ad_sales: 40, ad_orders: 3, acos: 25, roas: 4 },
      { asin: 'B0EXAMPLE4', title: 'Storico', sku: 'ORD-1', historical_sku: true, total_units: 1, total_revenue: 10, ad_spend: 0, ad_sales: 0, ad_orders: 0, acos: null, roas: null },
    ],
  } }))
  await page.goto('/advertising')
  await expect(page.getByRole('row', { name: /SP · EUR/ }).getByRole('cell')).toHaveText(['20,00 €', '—', '—', '240', '8', '—', '—'])
  await expect(page.getByRole('row', { name: /Incomplete/ }).getByText('—', { exact: true })).toHaveCount(5)
  await expect(page.getByRole('row', { name: /Zero/ }).getByRole('cell', { name: '0', exact: true })).toHaveCount(1)
  await expect(page.getByRole('row', { name: /Zero/ })).toContainText('0,00 €')
  await page.goto('/performance?tab=ads-vs-organic')
  await expect(page.getByRole('row', { name: /Incomplete/ }).getByText('—', { exact: true })).toHaveCount(5)
  await expect(page.getByRole('row', { name: /Zero/ })).toContainText('0,00×')
  await page.getByRole('tab', { name: 'Per ASIN', exact: true }).click()
  await expect(page.getByRole('row', { name: new RegExp(asin) }).getByRole('cell')).toHaveText(
    [asin, /.+/, '—', '1', '125,00 €', '—', '—', '—', '—', '—'])
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toContainText('0,00×')
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toContainText('Nessuna vendita Ads')
  await expect(page.getByRole('row', { name: /B0EXAMPLE4/ })).toContainText('Nessuna spesa')
  await expect(page.getByRole('row', { name: /B0EXAMPLE4/ })).toContainText('Codice storico')
  await expect(page.getByText(/Se manca il codice/)).toBeVisible()
  await expect(page.getByRole('row', { name: /B0EXAMPLE3/ }).getByRole('cell')).toHaveText(
    ['B0EXAMPLE3', 'Filtro', 'MT-42', '8', '300,00 €', '10,00 €', '40,00 €', '3', '25,0%', '4,00×'])
  await expect(page.locator('main')).not.toContainText('NaN')
  expect(errors).toEqual([])
})

test('Per ASIN separates reported rows from ASINs with sales and keeps zero-unit rows', async ({ page }) => {
  await setup(page)
  await page.route('**/analytics/per-product-performance?*', route => route.fulfill({ json: {
    currency: 'EUR', total: 53, sold_asin_count: 49, catalog_total: 92, reported_seller_days: 2,
    items: [{ asin, total_units: 0, total_revenue: 0, total_orders: 0, estimated_units: 1 }],
  } }))
  await page.goto('/performance?tab=per-asin')
  await expect(page.getByText(/53 ASIN nel report del periodo/)).toContainText('49 con almeno un’unità venduta')
  await expect(page.getByText(/53 ASIN nel report del periodo/)).toContainText('92 ASIN a catalogo')
  await expect(page.getByText('Stima 1', { exact: true })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: 'Righe d’ordine' })).toBeVisible()
  await expect(page.getByRole('row', { name: new RegExp(asin) })).toContainText('0,00 €')
})

test('Per ASIN keeps EAN-13 and EAN-8 apart from SKUs and preserves historical codes on drilldown', async ({ page }) => {
  const errors = await setup(page)
  const rows = [
    { asin, sku: '0036000291452', historical_sku: true },
    { asin: 'B0EXAMPLE2', sku: '96385074' },
    { asin: 'B0EXAMPLE3', sku: '0036000291453' }, // invalid check digit
    { asin: 'B0EXAMPLE4', sku: 'ART-01' },
    { asin: 'B0EXAMPLE5', sku: '0000000000000' },
  ].map(row => ({ ...row, total_units: 1, total_revenue: 10 }))
  await page.route('**/analytics/per-product-performance?*', route => {
    const search = new URL(route.request().url()).searchParams.get('search')
    const items = search ? rows.filter(r => r.sku === search) : rows
    return route.fulfill({ json: { currency: 'EUR', items, total: items.length } })
  })
  await page.goto('/performance?tab=per-asin')
  const row = (id: string) => page.getByRole('row').filter({ hasText: id })
  await expect(page.getByRole('columnheader', { name: 'EAN', exact: true })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: 'SKU', exact: true })).toBeVisible()
  await expect(row(asin).getByRole('cell').nth(2)).toContainText(/0036000291452.*Codice storico/)
  await expect(row('B0EXAMPLE2').getByRole('cell').nth(2)).toHaveText('96385074')
  for (const item of rows.slice(2)) {
    await expect(row(item.asin).getByRole('cell').nth(2)).toHaveText('—')
    await expect(row(item.asin).getByRole('cell').nth(3)).toHaveText(item.sku)
  }
  const search = page.getByPlaceholder(/Cerca.*EAN/)
  await search.fill(rows[0].sku)
  await search.press('Enter')
  await expect(page.getByRole('columnheader', { name: 'SKU', exact: true })).toHaveCount(0)
  await row(asin).click()
  await expect(page.getByText(asin + ' · EAN 0036000291452 · Codice storico')).toBeVisible()
  expect(errors).toEqual([])
})

test('English product detail keeps an ordinary SKU distinct from an EAN', async ({ page }) => {
  const errors = await setup(page)
  await page.addInitScript(() => {
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'en' }, version: 0 }))
  })
  await page.route('**/analytics/per-product-performance?*', route => route.fulfill({ json: {
    currency: 'EUR', total: 1, items: [{ asin, sku: 'ART-01', total_units: 1, total_revenue: 10 }],
  } }))
  await page.goto('/performance?tab=per-asin')
  await expect(page.getByPlaceholder('Search by ASIN, SKU, EAN or title')).toBeVisible()
  await expect(page.getByRole('columnheader', { name: 'SKU', exact: true })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: 'EAN', exact: true })).toHaveCount(0)
  await page.getByRole('row', { name: /ART-01/ }).click()
  await expect(page.getByText(asin + ' · SKU ART-01')).toBeVisible()
  const link = page.getByRole('link', { name: /Open on Amazon.*IT/ })
  await expect(link).toHaveAttribute('href', 'https://www.amazon.it/dp/' + asin)
  await expect(link).toHaveAttribute('target', '_blank')
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  expect(errors).toEqual([])
})

test('product links follow the account scope and offer each supported Amazon store once', async ({ page }) => {
  const errors = await setup(page)
  const profiles = ['IT', 'GB', 'UK', 'BE', 'FR', 'untrusted.test'].map((country, i) => ({
    id: i ? '20000000-0000-4000-8000-00000000000' + i : id,
    account_name: 'Test ' + country, marketplace_country: country, account_type: 'seller', is_active: country !== 'FR',
  }))
  await page.route('**/api/v1/accounts', route => route.fulfill({ json: profiles }))
  await page.route('**/analytics/ads-vs-organic?*', route =>
    route.fulfill({ json: { summary: {}, time_series: [] } }))
  await page.route('**/analytics/per-product-performance?*', route => route.fulfill({ json: {
    currency: 'EUR', total: 1, items: [{ asin, title: 'Test product', total_units: 1, total_revenue: 10 }],
  } }))
  await page.goto('/analytics/product/' + asin.toLowerCase())
  const links = page.getByRole('link', { name: /Apri su Amazon/ })
  await expect(links).toHaveCount(1)
  await expect(links).toHaveAttribute('href', 'https://www.amazon.it/dp/' + asin)
  await page.getByRole('button', { name: 'Test IT', exact: true }).click()
  await page.locator('label').filter({ hasText: 'Test IT' }).click()
  await page.keyboard.press('Escape')
  await expect(links).toHaveCount(3)
  await expect(page.getByRole('link', { name: /Apri su Amazon.*UK/ })).toHaveAttribute('href', 'https://www.amazon.co.uk/dp/' + asin)
  await expect(page.getByRole('link', { name: /Apri su Amazon.*BE/ })).toHaveAttribute('href', 'https://www.amazon.com.be/dp/' + asin)
  await page.goto('/analytics/product/INVALID')
  await expect(page.getByRole('heading', { name: 'INVALID' })).toBeVisible()
  await expect(links).toHaveCount(0)
  expect(errors).toEqual([])
})

test('Vendor EAN from Listings and orders stays searchable and keeps its source on drilldown', async ({ page }) => {
  const errors = await setup(page, true)
  const rows = [
    { asin, sku: 'OLD-1', historical_sku: true, total_units: 1, total_revenue: 125 },
    { asin: 'B0EXAMPLE2', total_units: 1, total_revenue: 90 },
  ]
  await page.route('**/analytics/per-product-performance?*', route => {
    const params = new URL(route.request().url()).searchParams
    const query = params.get('asin') ?? params.get('search')
    const items = query ? rows.filter(row => row.asin === query) : rows
    return route.fulfill({ json: {
      currency: 'EUR', total: items.length, vendor_only: true, vendor_po_available: true,
      vendor_listings_available: true, items,
    } })
  })
  await page.route('**/analytics/vendor-listing-identifiers', route =>
    route.fulfill({ json: { identifiers: { [asin]: '4006381333931' } } }))
  await page.route('**/analytics/vendor-po-identifiers?*', route =>
    route.fulfill({ json: { start_date: start, end_date: end, identifiers: { B0EXAMPLE2: '0036000291452' } } }))
  await page.goto('/performance?tab=per-product')
  await page.getByRole('button', { name: /Verifica.*Amazon/ }).click()
  await expect(page.getByRole('columnheader', { name: 'EAN', exact: true })).toBeVisible()
  await expect(page.getByRole('row', { name: /B0EXAMPLE1/ })).toContainText(/4006381333931.*Amazon Listings/)
  await page.getByRole('button', { name: /Controlla gli ordini di acquisto/ }).click()
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toContainText(/0036000291452.*ordine Vendor/)
  const search = page.getByPlaceholder(/Cerca.*EAN/)
  await search.fill('4006381333931')
  await search.press('Enter')
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toHaveCount(0)
  await page.getByRole('row', { name: /B0EXAMPLE1/ }).click()
  await expect(page.getByText(/B0EXAMPLE1 · EAN 4006381333931 · .*Amazon Listings/)).toBeVisible()
  await page.goBack()
  await expect(search).toHaveValue('4006381333931')
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toHaveCount(0)
  await search.fill('')
  await search.press('Enter')
  await page.getByRole('row', { name: /B0EXAMPLE2/ }).click()
  await expect(page.getByText(/B0EXAMPLE2 · EAN 0036000291452 · Codice storico da ordine Vendor/)).toBeVisible()
  expect(errors).toEqual([])
})

test('Vendor order identifiers require a click and never replace catalog SKUs', async ({ page }) => {
  const errors = await setup(page, true)
  let requests = 0
  await page.route('**/analytics/per-product-performance?*', route => route.fulfill({ json: {
    currency: 'EUR', total: 2, vendor_only: true, vendor_po_available: true, items: [
      { asin, total_units: 1, total_revenue: 125 },
      { asin: 'B0EXAMPLE2', sku: 'CAT-2', total_units: 1, total_revenue: 90 },
    ],
  } }))
  await page.route('**/analytics/vendor-po-identifiers?*', async route => {
    expect(new URL(route.request().url()).searchParams.get('account_id')).toBe(id)
    requests++
    await route.fulfill({ json: { start_date: start, end_date: end, identifiers: { [asin]: 'PO-1', B0EXAMPLE2: 'PO-2' } } })
  })
  await page.goto('/performance?tab=per-product')
  const lookup = page.getByRole('button', { name: /Controlla gli ordini di acquisto/ })
  await expect(lookup).toBeVisible()
  expect(requests).toBe(0)
  await lookup.click()
  await expect(page.getByRole('row', { name: new RegExp(asin) })).toContainText('PO-1')
  await expect(page.getByText('Codice storico da ordine Vendor')).toBeVisible()
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toContainText('CAT-2')
  await expect(lookup).toHaveCount(0)
  await page.getByRole('tab', { name: 'Ads vs Organico' }).click()
  await page.getByRole('tab', { name: 'Per ASIN', exact: true }).click()
  await expect(page.getByText('Codice storico da ordine Vendor')).toBeVisible()
  expect(requests).toBe(1)
  expect(errors).toEqual([])
})

test('Vendor Listings checks the visible page on request and keeps current, historical and missing codes distinct', async ({ page }) => {
  const errors = await setup(page, true)
  const requests: string[][] = []
  const rows = [
    { asin, total_units: 2, total_revenue: 125 },
    { asin: 'B0EXAMPLE2', sku: 'CAT-2', total_units: 1, total_revenue: 90 },
    { asin: 'B0EXAMPLE3', sku: 'OLD-3', historical_sku: true, total_units: 1, total_revenue: 70 },
    { asin: 'B0EXAMPLE4', sku: 'OLD-4', historical_sku: true, total_units: 1, total_revenue: 50 },
    { asin: 'B0EXAMPLE5', total_units: 1, total_revenue: 20 },
  ]
  await page.route('**/analytics/per-product-performance?*', route => {
    const search = new URL(route.request().url()).searchParams.get('search')
    const items = search === 'B0EXAMPLE6' ? [{ asin: search, total_units: 1, total_revenue: 10 }]
      : search ? rows.filter(row => row.asin === search) : rows
    return route.fulfill({ json: {
      currency: 'EUR', total: items.length, vendor_only: true, vendor_po_available: true,
      vendor_listings_available: true, items,
    } })
  })
  await page.route('**/analytics/vendor-listing-identifiers', async route => {
    const request = route.request()
    expect(request.method()).toBe('POST')
    const { account_id, asins } = request.postDataJSON()
    expect(account_id).toBe(id)
    requests.push(asins)
    await route.fulfill({ json: { identifiers: { [asin]: 'L-1', B0EXAMPLE2: 'L-2', B0EXAMPLE3: 'L-3', B0EXAMPLE6: 'l-3' } } })
  })
  await page.goto('/performance?tab=per-product')
  const lookup = page.getByRole('button', { name: 'Verifica i codici su Amazon' })
  const orders = page.getByRole('button', { name: /Controlla gli ordini di acquisto/ })
  await expect(lookup).toBeVisible()
  await expect(orders).toHaveCount(0)
  expect(requests).toHaveLength(0)
  await lookup.click()
  await expect(page.getByText(/Codici Amazon verificati.*2\/4/)).toBeVisible()
  await expect(page.getByRole('row', { name: /B0EXAMPLE1/ })).toContainText('L-1')
  await expect(page.getByRole('row', { name: /B0EXAMPLE2/ })).toContainText('CAT-2')
  await expect(page.getByRole('row', { name: /B0EXAMPLE3/ })).toContainText('L-3')
  await expect(page.getByRole('row', { name: /B0EXAMPLE4/ })).toContainText('OLD-4')
  await expect(page.getByText('Amazon Listings', { exact: true })).toHaveCount(2)
  await expect(page.getByText('Codice storico', { exact: true })).toHaveCount(1)
  await expect(orders).toBeVisible()
  const search = page.getByPlaceholder(/Cerca ASIN, SKU/)
  await search.fill('l-3')
  await search.press('Enter')
  await expect(page.getByRole('row', { name: /B0EXAMPLE1/ })).toHaveCount(0)
  await expect(page.getByRole('row', { name: /B0EXAMPLE3/ })).toContainText('L-3')
  await search.fill('B0EXAMPLE6')
  await search.press('Enter')
  await expect(lookup).toBeVisible()
  await lookup.click()
  await expect(page.getByText(/Codici Amazon verificati.*0\/1/)).toBeVisible()
  await search.fill('B0EXAMPLE3')
  await search.press('Enter')
  await expect(page.getByRole('row', { name: /B0EXAMPLE3/ })).toContainText('OLD-3')
  expect(requests).toEqual([[asin, 'B0EXAMPLE3', 'B0EXAMPLE4', 'B0EXAMPLE5'], ['B0EXAMPLE6']])
  expect(errors).toEqual([])
})

const source = 'sp_campaigns'
const windowStart = '2026-12-03'
const windowEnd = '2026-12-05'

async function openHistory(page: Page, role: 'admin' | 'member' = 'admin', masked = false) {
  const errors = await setup(page, false, {}, masked)
  const queries: Record<string, string>[] = []
  const actions: string[] = []
  await page.route('**/api/v1/auth/organization', route => route.fulfill({
    json: { id, name: 'Test', my_role: role, timezone: 'Europe/Rome' },
  }))
  await page.route('**/api/v1/history/**', async route => {
    const req = route.request()
    const { pathname, searchParams } = new URL(req.url())
    if (pathname !== '/api/v1/history/coverage' || req.method() !== 'GET') {
      actions.push(req.method() + ' ' + pathname)
      if (pathname.endsWith('/recover')) {
        expect(Object.fromEntries(searchParams)).toEqual({ source, start: windowStart, end: windowEnd })
        return route.fulfill({ json: [{ start: windowStart, end: windowEnd, processed: 0 }] })
      }
      return route.fallback()
    }
    queries.push(Object.fromEntries(searchParams))
    const pending = actions.includes('POST /api/v1/history/' + id + '/recover')
    const expected = searchParams.has('start') ? 16 : 1081
    return route.fulfill({ json: [{
      account_id: id, name: 'Test Italia', market: 'IT', kind: 'seller', can_import: true,
      ads_connected: true, missing_sku: 0, spend: 125, spend_days: 10, expected, currency: 'EUR',
      spend_months: searchParams.has('start') ? [{ start, end, verified: 16, amounts: { sp: 100.25, sb: 24.75, sd: 0 } }]
        : [{ start: '2024-01-01', end: '2024-01-31', verified: 0, amounts: { sp: 125 } }],
      campaign_periods: searchParams.has('start') ? [] : [
        { start: '2024-02-01', end: '2024-02-29', spend: 10.25, currency: 'EUR', in_range: true,
          daily_overlap: false, campaigns: [{ campaign_id: '111', kind: 'sp', start: '2024-02-03', end: '2024-02-29',
            spend: '10.25', clicks: 3, impressions: 8, sales: '20.00', purchases: 2 }] },
        { start: '2024-03-01', end: '2024-03-31', spend: 17, currency: 'EUR', in_range: true,
          daily_overlap: true, campaigns: [] },
        { start: '2023-12-12', end: '2024-01-15', spend: 42, currency: 'EUR', in_range: false,
          daily_overlap: false, campaigns: [] },
      ],
      sections: [{
        source, expected, observed: expected - 5, pending: pending ? 3 : 0, recent: 0,
        missing_conversions: 2, next_window: pending ? null : [windowStart, windowEnd],
        recoverable: pending ? [] : [[windowStart, windowEnd]],
        archive: searchParams.has('start') ? [] : [['2024-01-03', '2024-01-04']],
      }],
    }] })
  })
  await page.goto('/performance')
  const history = page.locator('summary').filter({ hasText: 'Copertura dello storico' })
  await expect(history).toBeVisible()
  expect(queries).toEqual([])
  await history.click()
  const account = page.locator('summary').filter({ hasText: 'Test Italia · IT · seller' })
  await expect(account).toBeVisible()
  expect(queries).toEqual([{ account_ids: id }])
  return { errors, actions, queries, account }
}

test('history recheck uses the selected period and recovery requires confirmation of one exact window', async ({ page }) => {
  const { errors, actions, queries, account } = await openHistory(page)
  const selected = { account_ids: id, start, end }
  await page.getByRole('checkbox', { name: /Limita al periodo selezionato/ }).check()
  await expect(account).toBeVisible()
  await page.getByRole('button', { name: 'Aggiorna copertura' }).click()
  await expect.poll(() => queries).toEqual([{ account_ids: id }, selected, selected])
  await account.click()
  await expect(page.getByText(/Spesa Ads osservata.*125,00.*10\/16/)).toBeVisible()
  await page.getByText('SP · Campagne · 11/16 giorni').click()
  await expect(page.getByText('2 giorni con attribuzione incompleta')).toBeVisible()
  const recover = page.getByRole('button', { name: /^Recupera ·/ })
  for (const accept of [false, true]) {
    const prompts: string[] = []
    page.once('dialog', async dialog => {
      prompts.push(dialog.type() + ' ' + dialog.message())
      if (accept) await dialog.accept()
      else await dialog.dismiss()
    })
    await recover.click()
    expect(prompts).toEqual([
      'confirm Richiedere ad Amazon questo report? Test Italia · SP · Campagne · ' + windowStart + ' – ' + windowEnd,
    ])
    if (!accept) expect(actions).toEqual([])
  }
  await expect(page.getByText(/Richiesta eseguita/)).toBeVisible()
  await expect(page.getByText(/In elaborazione 3/)).toBeVisible()
  await expect(recover).toHaveCount(0)
  expect(actions).toEqual(['POST /api/v1/history/' + id + '/recover'])
  expect(queries).toEqual([{ account_ids: id }, selected, selected, selected])
  expect(errors).toEqual([])
})

test('history archive previews a CSV and only imports the reviewed file after confirmation', async ({ page }) => {
  const { errors, account, queries } = await openHistory(page)
  const headers = ['account_id', 'marketplace', 'date', 'currency', 'profile_id', 'campaign_id', 'campaign_name',
    'window', 'impressions', 'clicks', 'cost', 'sales', 'units', 'orders']
  const rows = [
    headers.join(','),
    id + ',IT,2024-01-03,EUR,1234,987,Test,7d,50,5,10,20,1,1',
    id + ',IT,2024-01-04,EUR,1234,__EMPTY_REPORT__,,7d,,,,,,',
  ].join('\r\n')
  const updated = rows.replace(',Test,', ',Revised,')
  const digest = (csv: string) => createHash('sha256').update(csv).digest('hex')
  const uploads: Record<string, string>[] = []
  await page.route('**/api/v1/history/' + id + '/archive*', async route => {
    const req = route.request()
    if (req.method() === 'GET') {
      return route.fulfill({ json: {
        seller: ['account_id', 'marketplace', 'date', 'currency', 'asin', 'sales', 'units', 'order_items'],
        [source]: headers,
      } })
    }
    expect(req.method()).toBe('POST')
    expect(req.headers()['content-type']).toMatch(/^multipart\/form-data; boundary=/)
    const csv = uploads.length === 0 ? rows : updated
    expect(req.postDataBuffer()?.toString()).toContain(csv)
    const sha256 = digest(csv)
    const params = new URL(req.url()).searchParams
    uploads.push(Object.fromEntries(params))
    return route.fulfill({ json: {
      sha256, source, applied: params.get('confirm') === sha256, duplicate: false,
      rows: 1, days: 2, empty_days: 1, start: '2024-01-03', end: '2024-01-04',
    } })
  })
  await account.click()
  await page.getByText('Recupera dati da export Amazon').click()
  await page.getByRole('combobox', { name: 'Fonte' }).selectOption(source)
  await expect(page.getByText('window = 7d', { exact: true })).toBeVisible()
  await expect(page.getByText(/__EMPTY_REPORT__.*Non usarlo per i giorni mancanti/)).toBeVisible()
  const template = page.getByRole('link', { name: 'Scarica intestazioni CSV' })
  await expect(template).toHaveAttribute('download', 'sp_campaigns.csv')
  expect(decodeURIComponent(await template.getAttribute('href') ?? '')).toContain(headers.join(','))
  const check = page.getByRole('button', { name: 'Verifica file' })
  const confirm = page.getByRole('button', { name: 'Confermo i dati completi e importo' })
  await expect(check).toBeDisabled()
  for (const csv of [rows, updated]) {
    await page.locator('input[type=file][accept=".csv"]').setInputFiles({
      name: 'campaigns.csv', mimeType: 'text/csv', buffer: Buffer.from(csv),
    })
    await expect(confirm).toHaveCount(0)
    await check.click()
    await expect(page.getByText(/giorno dichiarato senza attività/)).toBeVisible()
    await expect(page.getByText('1 riga · 2024-01-03 – 2024-01-04')).toBeVisible()
    await expect(confirm).toBeEnabled()
  }
  expect(uploads).toEqual([{ source }, { source }])
  await confirm.click()
  await expect(page.getByText('File già acquisito')).toBeVisible()
  await expect(confirm).toHaveCount(0)
  expect(uploads).toEqual([{ source }, { source }, { source, confirm: digest(updated) }])
  await expect.poll(() => queries.length).toBe(2)
  expect(errors).toEqual([])
})

test('members can recheck history but cannot request recovery or access CSV imports', async ({ page }) => {
  const { errors, account, actions, queries } = await openHistory(page, 'member')
  await account.click()
  await page.getByText(/SP · Campagne ·/).click()
  await expect(page.getByText(/Serve un export storico/)).toBeVisible()
  await expect(page.getByText('Recupera dati da export Amazon')).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^Recupera ·/ })).toHaveCount(0)
  await page.getByRole('button', { name: 'Aggiorna copertura' }).click()
  await expect.poll(() => queries.length).toBe(2)
  expect(actions).toEqual([])
  expect(errors).toEqual([])
})

test('period export preview, confirmation, separation and benchmark reconciliation', async ({ page }) => {
  const { errors, account } = await openHistory(page)
  const uploads: string[] = []
  await page.route('**/api/v1/history/' + id + '/archive*', async route => {
    const req = route.request()
    if (req.method() === 'GET') return route.fulfill({ json: { seller: [], campaign_period: [] } })
    const params = new URL(req.url()).searchParams
    expect(params.get('source')).toBe('campaign_period')
    uploads.push(params.get('confirm') ?? '')
    return route.fulfill({ json: { sha256: 'verified', rows: 1, days: 0, empty_days: 0, currency: 'EUR',
      start: '2024-05-01', end: '2024-05-31', spend: '23.80', applied: params.has('confirm'), duplicate: false } })
  })
  await account.click()
  await expect(page.getByText(/Somma provvisoria con i dati giornalieri.*135,25/)).toBeVisible()
  await expect(page.getByText(/Escluso per sovrapposizione/)).toBeVisible()
  await expect(page.getByText(/Escluso perché il periodo è parziale/)).toBeVisible()
  await page.getByLabel(/Spesa Amazon per le stesse date/).fill('134,10')
  await expect(page.getByText(/Scostamento rispetto ad Amazon.*1,15/)).toBeVisible()
  await page.locator('summary').filter({ hasText: /10,25/ }).click()
  await expect(page.getByRole('rowheader', { name: 'SP · 111' })).toBeVisible()
  await page.getByText('Recupera dati da export Amazon').click()
  await page.getByRole('combobox', { name: 'Fonte' }).selectOption('campaign_period')
  await expect(page.getByText(/CSV Campagne originale/)).toBeVisible()
  await page.locator('input[type=file][accept=".csv"]').setInputFiles({
    name: 'period.csv', mimeType: 'text/csv', buffer: Buffer.from('fixture'),
  })
  await page.getByRole('button', { name: 'Verifica file' }).click()
  await expect(page.getByText(/Spesa del periodo.*23,80/)).toBeVisible()
  expect(uploads).toEqual([''])
  await page.getByRole('button', { name: 'Confermo e importo il periodo' }).click()
  await expect(page.getByText('File già acquisito')).toBeVisible()
  expect(uploads).toEqual(['', 'verified'])
  expect(errors).toEqual([])
})

test('period exports respect campaign privacy', async ({ page }) => {
  const { account } = await openHistory(page, 'member', true)
  await account.click()
  await page.locator('summary').filter({ hasText: /10,25/ }).click()
  await expect(page.getByRole('rowheader', { name: /SP · Campagna [A-Z0-9]+/ })).toBeVisible()
  await expect(page.getByText('SP · 111')).toHaveCount(0)
})

test('observed spend comparison only enables console checks for documented periods', async ({ page }) => {
  const { errors, actions, account } = await openHistory(page, 'member')
  await account.click()
  const compare = page.getByText('Confronta la spesa con Amazon Ads')
  await compare.click()
  await expect(page.getByText(/Copertura parziale. I giorni verificati/)).toBeVisible()
  const benchmark = page.getByLabel('Totale in console Amazon Ads')
  await expect(benchmark).toHaveCount(0)
  await page.getByRole('checkbox', { name: /Limita al periodo selezionato/ }).check()
  await expect(account).toBeVisible()
  if (!await compare.isVisible()) await account.click()
  await compare.click()
  await expect(page.getByRole('row', { name: /16\/16/ })).toContainText('100,25')
  await benchmark.fill('1.251,18')
  await expect(page.getByText(/Spesa osservata meno totale in console.*-1\.?126,18/)).toBeVisible()
  await benchmark.fill('125,00')
  await expect(page.getByText(/Spesa osservata meno totale in console.*0,00/)).toBeVisible()
  await benchmark.fill('10,4,0')
  await expect(page.getByText('Inserisci un importo valido.')).toBeVisible()
  expect(actions).toEqual([])
  expect(errors).toEqual([])
})

test('partial reports show Ads and organic shares for the common dates without conflicting empty KPIs', async ({ page }) => {
  await setup(page, true, {
    granularity: 'monthly', retail_coverage: 'partial', ads_coverage: 'full',
    summary: { ...common, total_sales: metric(800), ad_sales: metric(310), organic_sales: metric(null),
      ad_share_pct: metric(null), organic_share_pct: metric(null) },
  })
  await page.goto('/performance?tab=ads-vs-organic')
  await expect(page.getByText(/Giorni confrontabili.*10 su 16/)).toBeVisible()
  await expect(page.getByText('% da Ads', { exact: true }).locator('..')).toContainText('25,0%')
  await expect(page.getByText('% Organico', { exact: true }).locator('..')).toContainText('75,0%')
  await expect(page.getByText('Vendite organiche stimate').locator('..')).toContainText('600,00')
  await expect(page.getByText('Vendite advertising', { exact: true }).last().locator('..')).toContainText('310,00')
  await expect(page.getByText('n/d', { exact: true })).toHaveCount(0)
})

test('hidden Vendor Analytics bookmarks show the overview and never request a Vendor report', async ({ page }) => {
  test.skip(process.env.VITE_VENDOR_ANALYTICS === 'true', 'Only runs when the Vendor tab is hidden')
  await setup(page, true)
  const requests: string[] = []
  page.on('request', req => { if (req.url().includes('/reports/vendor-insights/')) requests.push(req.url()) })
  await page.goto('/performance?tab=vendor-insights&account_id=' + id)
  await expect(page.getByRole('tab', { name: 'Panoramica' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('tab', { name: 'Vendor Analytics' })).toHaveCount(0)
  await expect(page.getByText('Unità vendute', { exact: true })).toBeVisible()
  expect(requests).toEqual([])
})

test('performance navigation has a tab for search terms', async ({ page }) => {
  await setup(page)
  await page.goto('/performance')
  const tab = page.getByRole('tab', { name: 'Termini di ricerca' })
  await expect(tab).toBeVisible()
  await tab.click()
  await expect(page).toHaveURL(/tab=search-terms/)
})
