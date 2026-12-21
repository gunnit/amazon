import { expect, test, type Page } from '@playwright/test'

const id = '10000000-0000-4000-8000-000000000001'
const account = {
  id, account_name: 'Vendor Test', marketplace_country: 'IT', account_type: 'vendor',
  is_active: true, sync_status: 'success', sync_error_kind: 'warning',
  total_sales_30d: null, total_units_30d: null, active_asins: 0,
}
const zeroSales = {
  ...account, id: '10000000-0000-4000-8000-000000000002', account_name: 'Vendor Zero',
  sync_error_kind: null, total_sales_30d: 0, total_units_30d: 0,
}
const metric = { value: 10, is_available: true, trend: 'stable' }
const loginEmail = 'qa@example.test'

async function localData(page: Page) {
  await page.clock.setFixedTime(new Date('2026-12-12T12:00:00Z'))
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'fixture')
    localStorage.setItem('refresh_token', 'fixture-refresh')
  })
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    const days = url.searchParams.get('start_date') === '2026-12-06' ? 3 : 182
    const product = {
      asin: 'TEST000001', title: days === 3 ? 'Weekly item' : 'Annual item',
      trend_class: 'rising', recent_sales: [], observed_window_days: days - 1,
    }
    const data: Record<string, unknown> = {
      '/api/v1/auth/me': { id, email: loginEmail },
      '/api/v1/auth/organization': { id, my_role: 'admin', name: 'QA' },
      '/api/v1/accounts': [account, zeroSales],
      '/api/v1/accounts/summary': { total_accounts: 2, active_accounts: 2, accounts: [account, zeroSales] },
      '/api/v1/analytics/dashboard': {
        currency: 'EUR', total_revenue: metric, total_orders: metric, total_units: metric,
        total_ad_spend: metric, roas: metric, acos: metric, average_order_value: metric,
        conversion_rate: metric, return_rate: metric,
      },
      '/api/v1/analytics/product-trends': {
        summary: { eligible_products: 0, incomplete_products: 1, mixed_currency_products: 2 },
        comparison_window_days: days, rising_products: [product], declining_products: [], products: [],
      },
      '/api/v1/analytics/comparison': {
        metrics: [], period_1: { start: '2026-12-06', end: '2026-12-12' },
        period_2: { start: '2026-11-29', end: '2026-12-05' },
      },
    }
    await route.fulfill({ json: data[url.pathname] ?? [] })
  })
}

async function fits(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
}

test.describe('report scope', () => {
  test.beforeEach(async ({ page }) => { await localData(page) })

  test('exports inherit the displayed account and custom dates without rewriting page filters', async ({ page }) => {
    await page.addInitScript(() => sessionStorage.setItem('inthezon-filters', JSON.stringify({
      version: 0, state: { datePreset: 'custom', customStartDate: '2026-10-01', customEndDate: '2026-10-24' },
    })))
    await page.goto('/performance?tab=export&account_id=' + id)
    const open = page.getByRole('tabpanel').getByRole('button', { name: 'Esporta', exact: true })
    const dialog = page.getByRole('dialog', { name: 'Esporta Report' })
    await open.click()
    const download = page.waitForRequest(req => req.url().includes('/exports/excel-bundle?'))
    await dialog.getByRole('button', { name: 'Esporta', exact: true }).click()
    const params = new URL((await download).url()).searchParams
    expect(params.getAll('account_ids')).toEqual([id])
    expect(params.get('start_date')).toBe('2026-10-01')
    expect(params.get('end_date')).toBe('2026-10-24')

    await open.click()
    await dialog.getByRole('button', { name: 'Vendor Test', exact: true }).click()
    await page.getByRole('button', { name: 'Cancella', exact: true }).click()
    await page.keyboard.press('Escape')
    await dialog.getByRole('button', { name: 'Annulla', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Vendor Test', exact: true })).toBeVisible()
    // Reopen without changing the page filters. A cancelled "all accounts"
    // override must never broaden the next file or Google Sheets export.
    await open.click()
    await expect(dialog.getByRole('button', { name: 'Vendor Test', exact: true })).toBeVisible()
    const reopened = page.waitForRequest(req => req.url().includes('/exports/excel-bundle?'))
    await dialog.getByRole('button', { name: 'Esporta', exact: true }).click()
    expect(new URL((await reopened).url()).searchParams.getAll('account_ids')).toEqual([id])
    await page.getByRole('combobox').filter({ hasText: /Intervallo/ }).first().click()
    await page.getByRole('option', { name: 'Ultimi 7 giorni' }).click()
    await open.click()
    await expect(dialog.getByRole('button', { name: 'Vendor Test', exact: true })).toBeVisible()
    await expect(dialog.getByText('Ultimi 7 giorni')).toBeVisible()
  })

  test('inventory uses only the linked account and makes latest snapshot dates explicit', async ({ page }) => {
    const scopes: string[][] = []
    await page.route('**/reports/inventory*', route => {
      scopes.push(new URL(route.request().url()).searchParams.getAll('account_ids'))
      return route.fulfill({ json: [{
        id: 1, account_id: id, title: 'Snapshot item', snapshot_date: '2026-11-18', asin: 'TEST000001',
        afn_fulfillable_quantity: 7, afn_inbound_working_quantity: null,
      }] })
    })
    await page.goto('/performance?tab=inventory&account_id=' + id)
    await expect(page.getByRole('row', { name: /Snapshot item/ })).toContainText(/18 nov.*2026/)
    expect(scopes).toEqual([[id]])
    await expect(page.getByText(/Ultima rilevazione disponibile/)).toBeVisible()
    await expect(page.getByRole('combobox').filter({ hasText: /Ultimi/ })).toHaveCount(0)
  })

  test('large inventories disclose the row limit and find products beyond page one', async ({ page }) => {
    await page.route('**/api/v1/accounts', route => route.fulfill({ json: [
      { ...account, sync_error_code: 'VENDOR_INVENTORY_PENDING' },
    ] }))
    await page.route('**/reports/inventory*', route => {
      const limit = Number(new URL(route.request().url()).searchParams.get('limit') ?? 1000)
      return route.fulfill({ json: Array.from({ length: limit }, (_, index) => ({
        id: index + 1, account_id: id, snapshot_date: '2026-12-01', asin: 'ASIN-' + (index + 1),
      })) })
    })
    await page.goto('/performance?tab=inventory')
    await expect(page.getByText(/ultimo report settimanale delle scorte/)).toBeVisible()
    await expect(page.getByText(/limite di 10.000 righe/)).toBeVisible()
    await expect(page.locator('tbody tr')).toHaveCount(100)
    await page.getByRole('button', { name: 'Successiva' }).click()
    await expect(page.getByText('ASIN-101', { exact: true })).toBeVisible()
    await page.getByRole('searchbox').fill('asin-10000')
    await expect(page.locator('tbody tr')).toHaveCount(1)
    await expect(page.getByText('ASIN-10000')).toBeVisible()
  })

  test('a tab switch keeps its account and survives reset and reload', async ({ page }) => {
    await page.goto('/performance?tab=inventory&account_id=' + id)
    const tab = page.getByRole('tab', { name: 'Esportazione' })
    await tab.click()
    await expect(page).toHaveURL(/tab=export/)
    await expect(page).toHaveURL(new RegExp('account_id=' + id))
    await page.reload()
    await expect(tab).toHaveAttribute('aria-selected', 'true')
    await page.getByRole('button', { name: 'Reimposta' }).click()
    await expect(page).not.toHaveURL(/account_id=/)
    await page.reload()
    await expect(tab).toHaveAttribute('aria-selected', 'true')
  })

  test('legacy report links preserve the requested account and tab', async ({ page }) => {
    for (const path of ['/reports', '/analytics']) {
      await page.goto(path + '?tab=inventario&account_id=' + id)
      await expect(page.getByRole('tab', { name: 'Inventario' })).toHaveAttribute('aria-selected', 'true')
      await expect(page.getByRole('button', { name: 'Vendor Test', exact: true })).toBeVisible()
      await expect(page).toHaveURL(new RegExp('/performance\\?tab=inventario&account_id=' + id))
    }
  })

  test('product revenue labels the first day of a month using the API grouping', async ({ page }) => {
    let grouping = 'day'
    await page.route('**/analytics/per-product-performance*', route => route.fulfill({ json: {
      items: [{ asin: 'TEST000001', total_units: 1, total_revenue: 17 }], currency: 'EUR',
    } }))
    await page.route('**/analytics/returns*', route => route.fulfill({ json: { summary: {} } }))
    await page.route('**/analytics/ads-vs-organic*', route => route.fulfill({ json: {
      group_by: grouping, currency: 'EUR', retail_coverage: 'full', ads_coverage: 'none',
      summary: {}, time_series: [
        { date: '2026-11-01', total_sales: 10 }, { date: '2026-12-01', total_sales: 7 },
      ],
    } }))
    await page.goto('/analytics/product/TEST000001')
    const axis = page.locator('.recharts-xAxis').first()
    await expect(axis).toContainText('1 nov')
    grouping = 'month'
    await page.reload()
    await expect(axis).toContainText('nov 2026')
    await expect(axis).not.toContainText('1 nov')
  })

  test('comparison and chart failures are retryable without losing a valid dashboard', async ({ page }) => {
    let down = true
    await page.route(/\/analytics\/(trends|comparison)\?/, route =>
      down ? route.fulfill({ status: 503, json: {} }) : route.fallback())
    await page.goto('/')
    await expect(page.getByText('Annual item')).toBeVisible()
    await expect(page.getByText(/Impossibile caricare il confronto/)).toBeVisible()
    await expect(page.getByText(/Impossibile caricare i grafici/)).toBeVisible()
    down = false
    await page.getByRole('button', { name: 'Riprova' }).first().click()
    await expect(page.getByText(/Impossibile caricare il confronto/)).toHaveCount(0)
    await page.getByRole('button', { name: 'Riprova' }).click()
    await expect(page.getByText(/Impossibile caricare i grafici/)).toHaveCount(0)
    await expect(page.getByText('Annual item')).toBeVisible()
  })

  test('a failed single-ASIN sales or returns request never reads as no sales', async ({ page }) => {
    let down = true
    await page.route('**/analytics/per-product-performance*', route => route.fulfill({
      status: down ? 503 : 200, json: { items: [
        { asin: 'TEST000001', title: 'Sample product', total_units: 1, total_revenue: 17, ad_spend: 0 },
      ], currency: 'EUR' },
    }))
    await page.route('**/analytics/returns*', route => route.fulfill({ status: 503, json: {} }))
    await page.goto('/analytics/product/TEST000001')
    await expect(page.getByText(/Impossibile caricare il report vendite/)).toBeVisible()
    await expect(page.getByText(/Nessuna vendita registrata/)).toHaveCount(0)
    await expect(page.getByText(/Impossibile caricare il report resi/)).toBeVisible()
    down = false
    await page.getByRole('alert').filter({ hasText: 'report vendite' }).getByRole('button').click()
    await expect(page.getByRole('heading', { name: 'Sample product' })).toBeVisible()
    await expect(page.getByText('Spesa Ads', { exact: true }).locator('..')).toContainText('0,00')
    await expect(page.getByText(/Impossibile caricare il report resi/)).toBeVisible()
  })

  test('editing a manual comparison starts a new range on the first click', async ({ page }) => {
    await page.goto('/')
    await page.getByRole('tab', { name: 'Manuale' }).click()
    const periodA = page.getByRole('button', { name: /Periodo A/ })
    const day = (n: string) => page.getByRole('grid').first().getByRole('gridcell', { name: n, exact: true })
    await periodA.click()
    await day('13').click()
    await day('15').click()
    await periodA.click()
    await day('18').click()
    await expect(page.getByText('Ora scegli una data di fine')).toBeVisible()
    await day('19').click()
    await expect(periodA).toContainText(/18 novembre.*19 novembre/)
  })

  test('unavailable account choices cannot silently broaden an export', async ({ page }) => {
    let down = true
    await page.route('**/api/v1/accounts', route => down ? route.fulfill({ status: 503, json: {} }) : route.fallback())
    await page.goto('/performance?tab=export&account_id=' + id)
    await page.getByRole('tabpanel').getByRole('button', { name: 'Esporta', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Esporta Report' })
    await expect(dialog.getByText('Impossibile caricare gli account')).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Esporta', exact: true })).toBeDisabled()
    down = false
    await dialog.getByRole('button', { name: 'Riprova' }).click()
    await expect(dialog.getByRole('button', { name: 'Vendor Test', exact: true })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Esporta', exact: true })).toBeEnabled()
  })

  test('separate Seller and Vendor chart requests do not combine pounds and euros', async ({ page }) => {
    await page.route('**/api/v1/accounts', route => route.fulfill({ json: [
      account, { ...zeroSales, account_type: 'seller', marketplace_country: 'GB' },
    ] }))
    const mixed = { is_available: false, value: null, unavailable_reason: 'mixed_currency' }
    await page.route('**/analytics/dashboard*', route => route.fulfill({ json: {
      currency: null, total_revenue: mixed, total_orders: metric, total_units: metric,
      total_ad_spend: mixed, roas: mixed, acos: mixed,
    } }))
    await page.route('**/analytics/trends*', route => route.fulfill({ json:
      ['revenue', 'units'].map(metric_name => ({ metric_name, data_points: [
        { date: '2026-11-01', value: 10 }, { date: '2026-12-01', value: 15 },
      ] })),
    }))
    await page.goto('/')
    await expect(page.getByText('Annual item')).toBeVisible()
    const revenueChart = page.getByText('Trend fatturato', { exact: true }).locator('../../..')
    await expect(revenueChart.getByText(/Seleziona account con la stessa valuta/)).toBeVisible()
    await expect(revenueChart.locator('.recharts-wrapper')).toHaveCount(0)
    await expect(page.locator('.recharts-wrapper').first()).toBeVisible()
  })
})

test('date presets update the trend, keep real zeroes and distinguish missing account values', async ({ page }) => {
  await localData(page)
  await page.goto('/')
  await expect(page.getByText('Annual item')).toBeVisible()
  const unverified = page.getByRole('link', { name: /Vendor Test/ })
  await expect(unverified).toContainText('Sincronizzato con avvisi')
  await expect(unverified.getByText('n/d', { exact: true })).toHaveCount(2)
  await expect(page.getByRole('link', { name: /Vendor Zero/ })).toContainText('0,00')
  for (const [days, start] of [[7, '2026-12-06'], [14, '2026-11-29'], [30, '2026-11-13'], [60, '2026-10-14'], [90, '2026-09-14']] as const) {
    const request = page.waitForRequest(req => req.url().includes('/analytics/product-trends?'))
    await page.getByRole('combobox').filter({ hasText: /Ultimi/ }).first().click()
    await page.getByRole('option', { name: 'Ultimi ' + days + ' giorni' }).click()
    const url = new URL((await request).url())
    expect(url.searchParams.get('start_date')).toEqual(start)
    expect(url.searchParams.get('end_date')).toEqual('2026-12-12')
    if (days === 7) {
      await expect(page.getByText('Weekly item')).toBeVisible()
      await expect(page.getByText(/Giorni confrontabili per periodo.*2/)).toBeVisible()
      await expect(page.getByText(/Prodotti con report incompleti/)).toBeVisible()
    }
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await fits(page)
})

test('a custom range applies only once both dates are chosen', async ({ page }) => {
  await localData(page)
  await page.goto('/')
  await expect(page.getByText('Annual item')).toBeVisible()
  const starts: string[] = []
  page.on('request', req => {
    if (req.url().includes('/analytics/product-trends?')) starts.push(new URL(req.url()).searchParams.get('start_date')!)
  })
  await page.getByRole('combobox').filter({ hasText: /Ultimi/ }).first().click()
  await page.getByRole('option', { name: 'Intervallo personalizzato' }).click()
  const grids = page.getByRole('grid')
  await grids.first().getByRole('gridcell', { name: '12', exact: true }).click()
  await grids.last().getByRole('gridcell', { name: '11', exact: true }).click()
  await expect.poll(() => starts).toEqual(['2026-11-12'])
})

test('dashboard product filters include categories beyond the first 500 ASINs', async ({ page }) => {
  await localData(page)
  const offsets: number[] = []
  await page.route('**/catalog/products*', route => {
    const offset = Number(new URL(route.request().url()).searchParams.get('offset'))
    offsets.push(offset)
    return route.fulfill({ json: Array.from({ length: offset ? 1 : 500 }, (_, i) => ({
      asin: 'ASIN' + (i + offset), category: offset ? 'Final category' : 'First category',
    })) })
  })
  await page.goto('/')
  await expect.poll(() => offsets).toEqual([0, 500])
  await page.getByRole('combobox').filter({ hasText: /categorie/i }).click()
  await expect(page.getByRole('option', { name: 'Final category' })).toBeVisible()
})

test('per-ASIN pagination starts over when the reporting range changes', async ({ page }) => {
  await localData(page)
  const offsets: number[] = []
  await page.route('**/analytics/per-product-performance*', route => {
    const offset = Number(new URL(route.request().url()).searchParams.get('offset'))
    offsets.push(offset)
    return route.fulfill({ json: { total: 51, currency: 'EUR', items: [
      { asin: offset ? 'SECONDASIN' : 'FIRSTASIN', total_units: 1, total_revenue: 10 },
    ] } })
  })
  await page.goto('/performance?tab=per-product')
  await expect(page.getByText('FIRSTASIN').first()).toBeVisible()
  await page.getByRole('button', { name: 'Successiva' }).click()
  await expect(page.getByText('SECONDASIN').first()).toBeVisible()
  await page.getByRole('combobox').filter({ hasText: /Ultimi/ }).first().click()
  await page.getByRole('option', { name: 'Ultimi 7 giorni' }).click()
  await expect(page.getByText('FIRSTASIN').first()).toBeVisible()
  expect(offsets).toEqual([0, 50, 0])
})

test('invalid login and recovery forms show field errors before contacting the API', async ({ page }) => {
  const submissions: string[] = []
  await page.route('**/api/v1/auth/**', route => {
    if (route.request().method() === 'POST') submissions.push(route.request().url())
    return route.fulfill({ status: 400, json: {} })
  })
  const submit = page.locator('button[type=submit]')
  await page.goto('/login')
  await submit.click()
  await expect(page.getByText('Indirizzo email non valido')).toBeVisible()
  await expect(page.getByText('La password è obbligatoria')).toBeVisible()

  await page.locator('a[href="/forgot-password"]').click()
  await expect(page).toHaveURL(/\/forgot-password$/)
  await submit.click()
  await expect(page.getByText('Indirizzo email non valido')).toBeVisible()

  await page.goto('/reset-password?token=fixture')
  await page.locator('#new_password').fill('short')
  await page.locator('#confirm_password').fill('different')
  await submit.click()
  await expect(page.getByText('La password deve avere almeno 8 caratteri')).toBeVisible()
  await expect(page.getByText('Le password non corrispondono')).toBeVisible()
  expect(submissions).toEqual([])
})

test('login errors remain visible, preserve the email and distinguish a service issue', async ({ page }) => {
  let status = 401
  await page.route('**/api/v1/auth/login', route => route.fulfill({ status, json: {} }))
  await page.goto('/login')
  await page.locator('#email').fill(loginEmail)
  await page.locator('#password').fill('mock')
  for (const [code, message] of [[401, /non validi/], [403, /disattivato/], [429, /Troppi tentativi/], [503, /non disponibile/]] as const) {
    status = code
    await page.locator('button[type=submit]').click()
    await expect(page.getByRole('alert')).toContainText(message)
    await expect(page.locator('#email')).toHaveValue(loginEmail)
  }
})

test('a rolling restart retries only the unavailable check and preserves the report URL', async ({ page }) => {
  await localData(page)
  const calls = { user: 0, org: 0 }
  page.on('request', req => {
    if (req.url().endsWith('/auth/me')) calls.user++
    if (req.url().endsWith('/auth/organization')) calls.org++
  })
  await page.route('**/auth/organization', route => route.fulfill({ status: 503, json: {} }), { times: 1 })
  await page.goto('/performance?tab=inventory&account_id=' + id)
  await expect(page.getByRole('tab', { name: 'Esportazione' })).toBeVisible()
  await expect(page).toHaveURL(new RegExp('tab=inventory&account_id=' + id))
  expect(calls.org).toBe(calls.user + 1)
  expect(await page.evaluate(() => localStorage.getItem('refresh_token'))).toBe('fixture-refresh')
})

test('ongoing auth failure hides data until both checks succeed', async ({ page }) => {
  await localData(page)
  let recovering = false
  await page.route('**/auth/organization', route => recovering
    ? route.fallback() : route.fulfill({ status: 503, json: {} }))
  await page.goto('/accounts')
  await expect(page.getByRole('alert')).toContainText(/verificare la sessione/)
  recovering = true
  await expect(page.locator('main')).not.toContainText('Vendor Test')
  expect(await page.evaluate(() => !!localStorage.getItem('refresh_token'))).toBe(true)
  await page.getByRole('button', { name: 'Riprova' }).click()
  await expect(page.getByRole('row').filter({ hasText: 'Vendor Test' })).toBeVisible()
})

test('a temporarily rate-limited token refresh does not end the session', async ({ page }) => {
  await localData(page)
  await page.route('**/auth/me', route => route.fulfill({ status: 401, json: {} }), { times: 1 })
  await page.route('**/auth/refresh', route => route.fulfill({ status: 429, json: {} }))
  await page.goto('/accounts')
  await expect(page.getByRole('alert')).toContainText(/verificare la sessione/)
  expect(await page.evaluate(() => localStorage.getItem('refresh_token'))).toBe('fixture-refresh')
  await page.getByRole('button', { name: 'Riprova' }).click()
  await expect(page.getByRole('row').filter({ hasText: 'Vendor Test' })).toBeVisible()
})

test('two tabs with expired access share one refresh and both recover', async ({ page, context }) => {
  const second = await context.newPage()
  let release!: () => void
  const ready = new Promise<void>(resolve => { release = resolve })
  let arrivals = 0
  const refreshes: string[] = []
  for (const tab of [page, second]) {
    await localData(tab)
    await tab.route('**/auth/me', async route => {
      if (++arrivals === 2) release()
      await ready
      await route.fulfill({ status: 401, json: {} })
    }, { times: 1 })
    await tab.route('**/auth/refresh', route => {
      refreshes.push(route.request().postDataJSON().refresh_token)
      return route.fulfill({ json: { access_token: 'fresh', refresh_token: 'rotated' } })
    })
  }
  await Promise.all([page, second].map(async tab => {
    await tab.goto('/accounts')
    await expect(tab.getByRole('row').filter({ hasText: 'Vendor Test' })).toBeVisible()
  }))
  expect(refreshes).toEqual(['fixture-refresh'])
  expect(await second.evaluate(() => localStorage.getItem('refresh_token'))).toBe('rotated')
})

test('logout after access expiry revokes the rotated pair and clears this browser', async ({ page }) => {
  await localData(page)
  const calls: unknown[] = []
  await page.route('**/auth/logout', route => {
    const request = route.request()
    calls.push([request.headers().authorization, request.postDataJSON().refresh_token])
    return route.fulfill({ status: calls.length === 1 ? 401 : 200, json: {} })
  })
  await page.route('**/auth/refresh', route => route.fulfill({
    json: { access_token: 'fresh', refresh_token: 'rotated' },
  }))
  await page.goto('/accounts')
  await page.getByRole('button', { name: 'Esci', exact: true }).click()
  await expect(page).toHaveURL(/\/login$/)
  expect(calls).toEqual([['Bearer fixture', 'fixture-refresh'], ['Bearer fresh', 'rotated']])
  expect(await page.evaluate(() => localStorage.getItem('refresh_token'))).toBeNull()
})

test('small screens can reach the last navigation link and sign out exactly once', async ({ page }) => {
  await localData(page)
  const calls: unknown[] = []
  await page.route('**/auth/logout', route => {
    calls.push(route.request().postDataJSON())
    return route.fulfill({ json: {} })
  })
  await page.setViewportSize({ width: 320, height: 568 })
  await page.goto('/performance?tab=inventory')
  await expect(page.locator('html')).toHaveAttribute('lang', 'it')
  await expect(page.getByRole('tab', { name: 'Esportazione' })).toBeVisible()
  await fits(page)
  await expect(page.getByRole('navigation')).toHaveCount(0)
  const open = page.getByRole('button', { name: 'Apri menu' })
  await open.click()
  await page.getByRole('link', { name: 'Documentazione' }).click()
  await expect(page).toHaveURL(/\/docs\//)
  await open.click()
  await page.getByRole('button', { name: 'Esci', exact: true }).click()
  await expect(page).toHaveURL(/\/login$/)
  expect(calls).toEqual([{ refresh_token: 'fixture-refresh' }])
  expect(await page.evaluate(() => !!localStorage.getItem('access_token'))).toBe(false)
})

test('inventory outage is distinguishable from stock availability and recovers on retry', async ({ page }) => {
  await localData(page)
  let down = true
  await page.route('**/reports/inventory*', route => route.fulfill({ status: down ? 503 : 200, json: [] }))
  await page.goto('/performance?tab=inventory')
  await expect(page.getByText(/Impossibile caricare i dati di inventario/)).toBeVisible()
  await expect(page.getByText(/Nessun dato di inventario/)).toHaveCount(0)
  down = false
  await page.getByRole('button', { name: 'Riprova' }).click()
  await expect(page.getByText(/Nessun dato di inventario/)).toBeVisible()
})

test('an account summary outage does not leave a scoped dashboard spinning or broaden the query', async ({ page }) => {
  await localData(page)
  let down = true
  await page.route('**/accounts/summary*', route => route.fulfill({
    status: down ? 503 : 200, json: { accounts: [account], total_accounts: 1 },
  }))
  await page.goto('/?account=' + id)
  await expect(page.getByText(/Impossibile caricare il riepilogo/)).toBeVisible()
  down = false
  await page.getByRole('button', { name: 'Riprova' }).click()
  await expect(page.getByRole('heading', { name: 'Vendor Test' })).toBeVisible()
})

test('notification settings distinguish email problems, missing credentials and a verified sender', async ({ page }) => {
  await localData(page)
  let status = 'error'
  let confirmed = false
  let issue: string | null = 'credits_exhausted'
  await page.route('**/auth/me/email-status', route => route.fulfill({
    json: {
      status, email_issue: issue, detail: 'Provider detail',
      sender_verified: issue === 'credits_exhausted' ? false : status === 'configured' ? (confirmed || undefined) : null,
    },
  }))
  await page.goto('/settings?tab=notifications')
  await expect(page.getByText(/ci sono crediti disponibili per l’invio delle email/)).toBeVisible()
  await expect(page.getByText(/non ha verificato l’indirizzo del mittente/)).toBeVisible()
  await expect(page.getByText('Invio email non configurato')).toHaveCount(0)
  await expect(page.getByText('Provider detail')).toHaveCount(0)
  issue = null
  await page.reload()
  await expect(page.getByText('Provider detail')).toBeVisible()
  status = 'missing_credentials'
  issue = 'missing_credentials'
  await page.reload()
  await expect(page.getByText(/Mancano le credenziali email/)).toBeVisible()
  status = 'configured'
  issue = null
  await page.reload()
  await expect(page.getByText(/Impossibile verificare il mittente email/)).toBeVisible()
  await expect(page.getByText('Mittente email verificato')).toHaveCount(0)
  confirmed = true
  await page.reload()
  await expect(page.getByText('Mittente email verificato')).toBeVisible()
  await expect(page.getByText(/non garantisce la consegna/)).toBeVisible()
})

test('scheduled reports show unknown sender status independently of scheduler availability', async ({ page }) => {
  await localData(page)
  await page.addInitScript(() => {
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'en' }, version: 0 }))
  })
  const status = {
    email_configured: true, worker_available: true, sender_verified: null as boolean | null,
    email_status_message: 'Provider detail', email_issue: 'check_unavailable' as string | null,
  }
  await page.route('**/reports/email-status', route => route.fulfill({ json: status }))
  await page.route('**/reports/schedules', route => route.fulfill({ json: [{
    id, name: 'Weekly', format: 'excel', frequency: 'weekly', report_types: ['sales'],
    recipients: [], account_ids: [], is_enabled: true, next_run_at: '2026-12-17T09:00:00Z',
  }] }))
  await page.goto('/performance?tab=export')
  await expect(page.getByText(/Could not check the email sender\. Try again later/)).toBeVisible()
  await expect(page.getByText(/Next run: .*2026/)).toBeVisible()
  status.email_issue = 'access_denied'
  status.worker_available = false
  await page.reload()
  await expect(page.getByText(/email provider denied access/)).toBeVisible()
  await expect(page.getByText(/Scheduled runs are inactive/)).toBeVisible()
  await expect(page.getByText('Next run: Not scheduled')).toBeVisible()
  status.email_issue = null
  await page.reload()
  await expect(page.getByText('Provider detail')).toBeVisible()
  status.sender_verified = false
  status.email_issue = 'credits_exhausted'
  await page.reload()
  await expect(page.getByText(/no available sending credits/)).toBeVisible()
  await expect(page.getByText(/has not verified the sender address/)).toBeVisible()
  status.email_issue = 'sender_unverified'
  await page.reload()
  await expect(page.getByText(/has not verified the sender address/)).toBeVisible()
  await expect(page.getByText(/no available sending credits/)).toHaveCount(0)
})

test('mobile PowerPoint export submits only the selected sections and the inclusive dates', async ({ page }) => {
  await localData(page)
  await page.setViewportSize({ width: 390, height: 650 })
  await page.goto('/performance?tab=export')
  await page.getByRole('tabpanel').getByRole('button', { name: 'Esporta', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Esporta Report' })
  await expect(dialog).toBeInViewport({ ratio: 0.99 })
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await dialog.getByRole('button', { name: /PowerPoint/ }).click()
  await dialog.getByRole('checkbox').nth(1).click()
  await dialog.getByRole('combobox').filter({ hasText: 'Ultimi 12 mesi' }).click()
  await page.getByRole('option', { name: 'Ultimi 7 giorni' }).click()
  const capture = page.waitForRequest(r => r.url().includes('/exports/powerpoint'))
  await dialog.getByRole('button', { name: 'Esporta', exact: true }).click()
  const url = new URL((await capture).url())
  expect(url.searchParams.getAll('report_types')).toEqual(['sales'])
  expect(url.searchParams.get('start_date')).toBe('2026-12-06')
  expect(url.searchParams.get('end_date')).toBe('2026-12-12')
})
