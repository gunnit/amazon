import { expect, test, type Page } from '@playwright/test'

const account = '10000000-0000-4000-8000-000000000011'
const otherAccount = '10000000-0000-4000-8000-000000000012'
const start = '2026-11-02'
const end = '2026-11-10'
const campaignId = '1201'
const name = 'Private brand campaign'
const asin = 'B0PRIVATE01'
const keyword = 'private brand keyword'
const brandKeyword = 'travel stroller'
const displayAsin = 'B0DEMO0004'
const metrics = {
  spend: '25', sales: '100', clicks: 50, impressions: 2000, ctr: '2.5', cpc: '0.5',
  roas: '4', acos: '25', orders: null, units: 8, conversion_rate: null,
}
const campaign = { ...metrics, account_id: account, campaign_id: campaignId, campaign_name: name, campaign_type: 'sponsoredProducts', state: 'enabled', currency: 'EUR' }
const brandKeywordRow = {
  keyword: brandKeyword, match_type: 'PHRASE', observed_days: 3,
  impressions: 1800, clicks: 40, spend: '20', sales: '110', units: 3, orders: 2,
  ctr: '2.2222', cpc: '0.5', roas: '5.5', acos: '18.1818', conversion_rate: '5',
}
const displayProductRow = {
  asin: displayAsin, observed_days: 2,
  impressions: 2500, clicks: 20, spend: '40', sales: '160', units: 3, orders: 2,
  ctr: '0.8', cpc: '2', roas: '4', acos: '25', conversion_rate: '10',
}
const browserErrors = new WeakMap<Page, string[]>()

test.beforeEach(async ({ page }) => {
  const errors: string[] = []
  browserErrors.set(page, errors)
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', item => {
    if (item.type() === 'error') errors.push(item.text())
  })
  await page.addInitScript(({ start, end }) => {
    localStorage.setItem('access_token', 'fixture-token')
    if (!sessionStorage.getItem('inthezon-filters')) {
      sessionStorage.setItem('inthezon-filters', JSON.stringify({
        state: { datePreset: 'custom', customStartDate: start, customEndDate: end }, version: 0,
      }))
    }
  }, { start, end })
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    switch (url.pathname) {
      case '/api/v1/auth/me':
        return route.fulfill({ json: { id: account, email: 'qa@example.test', full_name: 'QA' } })
      case '/api/v1/auth/organization':
        return route.fulfill({ json: { id: account, name: 'QA', slug: 'qa', role: 'admin' } })
      case '/api/v1/accounts':
        return route.fulfill({ json: [account, otherAccount].map(id => ({
          id, account_name: 'Demo vendor', marketplace_country: 'IT', account_type: 'vendor',
          is_active: true, ads_connection_state: 'ok',
        })) })
      case '/api/v1/analytics/advertising':
        return route.fulfill({ json: {
          currency: 'EUR', currencies: ['EUR'], coverage: 'full', total_impressions: 2000, total_spend: 25, total_sales: 100,
          top_campaigns: [campaign], underperforming_campaigns: [], recommendations: [],
          campaigns: [campaign, ...Array.from({ length: 24 }, (_, i) => ({
            ...campaign, campaign_id: String(i + 10), campaign_name: `Campaign ${i + 1}`,
          })), { ...campaign, account_id: otherAccount, campaign_name: 'Other campaign' }],
        } })
      case '/api/v1/analytics/ads-vs-organic':
        return route.fulfill({ json: {
          summary: { total_sales: { value: 100, previous_value: 0, change_percent: 0, trend: 'flat' } },
          time_series: [], asin_breakdown: [], attribution_notes: [], ads_coverage: 'none',
        } })
      case `/api/v1/analytics/advertising/campaigns/${campaignId}`: {
        const id = url.searchParams.get('account_id')
        expect([account, otherAccount]).toContain(id)
        expect(url.searchParams.get('start_date')).toBe(start)
        expect(url.searchParams.get('end_date')).toBe(end)
        const isSP = id === account
        return route.fulfill({ json: {
          ...campaign, account_id: id, campaign_type: isSP ? 'sponsoredProducts' : 'sponsoredBrands',
          campaign_name: isSP ? name : 'Other campaign', marketplace_country: 'IT', currency: 'EUR',
          start_date: start, end_date: end, totals: metrics, daily: [{ ...metrics, date: start }],
          attribution_window_days: isSP ? 14 : null,
          supported_breakdowns: isSP ? ['products', 'keywords'] : ['keywords'],
          products: isSP ? [{ ...metrics, asin }] : [],
          keywords: isSP ? [{ ...metrics, keyword, match_type: 'EXACT' }] : [brandKeywordRow],
        } })
      }
      case '/api/v1/analytics/advertising/campaigns/2401':
        return route.fulfill({ json: {
          ...campaign, campaign_id: '2401', campaign_name: 'Display retargeting', campaign_type: 'sponsoredDisplay',
          marketplace_country: 'IT', currency: 'EUR', start_date: start, end_date: end,
          totals: displayProductRow, daily: [{ ...displayProductRow, date: start }],
          supported_breakdowns: ['products'], products: [displayProductRow], keywords: [],
        } })
      default:
        return route.fulfill({ json: [] })
    }
  })
})

test.afterEach(async ({ page }) => {
  expect(browserErrors.get(page)).toEqual([])
  await expect(page.locator('vite-error-overlay')).toHaveCount(0)
})

test('mixed-currency campaign rows keep their native amounts and withhold the combined spend', async ({ page }) => {
  const campaigns = [campaign, { ...campaign, account_id: otherAccount, campaign_name: 'British campaign', currency: 'GBP' }]
  await page.route('**/api/v1/analytics/advertising?*', route => route.fulfill({ json: {
    currency: null, currencies: ['EUR', 'GBP'], coverage: 'partial',
    total_spend: null, total_sales: null, overall_acos: null, overall_roas: null,
    total_impressions: 4000, total_clicks: 100, overall_ctr: 2.5,
    campaigns, top_campaigns: [], underperforming_campaigns: campaigns,
    recommendations: [{ code: 'mixed_currency', message: 'Select one currency.' }],
  } }))
  await page.goto('/advertising')
  await expect(page.getByText('Spesa Totale', { exact: true }).locator('..')).toContainText('—')
  await expect(page.getByRole('row', { name: /British campaign/ })).toContainText('£')
  await expect(page.getByRole('row', { name: /Private brand campaign/ })).toContainText('€')
  await expect(page.getByRole('row', { name: /SP · GBP/ })).toContainText('£')
  await expect(page.getByRole('row', { name: /SP · EUR/ })).toContainText('4,00×')
  await expect(page.getByText(/I report Amazon Ads coprono solo parte/)).toBeVisible()
})

test('Advertising opens campaign details without the duplicate Brand Pulse pane', async ({ page }) => {
  await page.goto('/advertising')
  await expect(page.getByRole('link', { name })).toBeVisible()
  await expect(page.getByRole('button', { name: /Retail × Ads/ })).toHaveCount(0)
})

test('masked campaign drill-down preserves dates, metrics and keyword match types across navigation and refresh', async ({ page }) => {
  await page.goto('/advertising')
  await expect(page.getByRole('link', { name })).toBeVisible()
  await page.getByRole('switch', { name: 'Maschera identificativi campagna' }).click()
  await expect(page.getByText(name)).toHaveCount(0)
  const alias = page.getByRole('link', { name: /^Campagna [A-Z\d]+$/ })
  const aliasText = await alias.innerText()
  await alias.click()
  await expect(page.getByRole('heading', { name: aliasText })).toBeVisible()
  await expect(page.getByText(/entro 14 giorni dal clic/)).toBeVisible()
  await expect(page.getByText('Prodotto 1')).toBeVisible()
  await expect(page.getByText(asin)).toHaveCount(0)
  await expect(page.locator('dt').filter({ hasText: 'Ordini attribuiti' }).locator('..')).toContainText('n/d')
  await page.reload()
  await page.getByRole('tab', { name: 'Parole chiave' }).click()
  await expect(page.getByText('Parola chiave 1')).toBeVisible()
  await expect(page.getByText('EXACT')).toBeVisible()
  const html = await page.locator('main').innerHTML()
  for (const privateText of [name, asin, keyword]) expect(html).not.toContain(privateText)
  await page.getByRole('switch', { name: 'Maschera identificativi campagna' }).click()
  await expect(page.getByText(keyword)).toBeVisible()
  await expect(page.getByRole('heading', { name })).toBeVisible()
  await page.getByRole('tab', { name: 'Per giorno' }).click()
  await expect(page.getByRole('rowheader', { name: '2 novembre 2026' })).toBeVisible()
  await page.getByRole('switch', { name: 'Maschera identificativi campagna' }).click()
  await page.getByRole('tab', { name: 'Prodotti pubblicizzati' }).click()
  await expect(page.getByText('Prodotto 1')).toBeVisible()
})

test('Performance keeps separate accounts with the same campaign ID and opens the matching campaign type', async ({ page }) => {
  await page.goto('/performance?tab=ads-vs-organic')
  await expect(page.getByRole('link', { name })).toBeVisible()
  await page.getByRole('button', { name: 'Successiva' }).click()
  await page.getByRole('link', { name: 'Other campaign' }).click()
  await expect(page).toHaveURL(new RegExp(`/campaigns/${otherAccount}/${campaignId}`))
  await expect(page.getByRole('tab', { name: 'Parole chiave' })).toHaveAttribute('aria-selected', 'true')
  const keywordRow = page.getByRole('row', { name: /travel stroller/ })
  await expect(keywordRow).toContainText('PHRASE')
  await expect(keywordRow).toContainText('Giorni con dati · 3/9')
  await expect(keywordRow).toContainText('5,50×')
  await expect(page.getByText(/report sul targeting di Sponsored Brands/)).toBeVisible()
  await page.getByRole('tab', { name: 'Prodotti pubblicizzati' }).click()
  await expect(page.getByText('Il dettaglio dei prodotti pubblicizzati non è disponibile per questo formato di campagna.')).toBeVisible()
  await page.getByRole('switch', { name: 'Maschera identificativi campagna' }).click()
  await page.locator('main').getByRole('link', { name: /ads|pubblicit/i }).click()
  await expect(page).toHaveURL(/performance\?tab=ads-vs-organic#campaigns$/)
  await expect(page.getByRole('link', { name: /^Campagna [A-Z\d]+$/ })).toHaveCount(25)
  await expect(page.getByText('Other campaign')).toHaveCount(0)
})

test('Display opens its advertised products, masks ASINs and explains attributed orders', async ({ page }) => {
  await page.goto(`/advertising/campaigns/${account}/2401?start_date=${start}&end_date=${end}&presentation=1`)
  await expect(page.getByRole('tab', { name: 'Prodotti pubblicizzati' })).toHaveAttribute('aria-selected', 'true')
  const row = page.getByRole('row', { name: /Prodotto 1/ })
  await expect(row).toContainText('Giorni con dati · 2/9')
  await expect(row).toContainText('4,00×')
  await expect(page.getByText(/acquisti dopo la visualizzazione/)).toBeVisible()
  expect(await page.locator('main').innerHTML()).not.toContain(displayAsin)
  await page.getByRole('switch').click()
  await expect(page.getByRole('rowheader', { name: new RegExp(displayAsin) })).toBeVisible()
  await page.getByRole('tab', { name: 'Parole chiave' }).click()
  await expect(page.getByText('Il dettaglio per parola chiave non è disponibile per questo formato di campagna.')).toBeVisible()
})

test('Brands protects keyword text and distinguishes missing report rows from unsupported products', async ({ page }) => {
  const url = `/advertising/campaigns/${otherAccount}/${campaignId}?start_date=${start}&end_date=${end}&presentation=1`
  await page.goto(url)
  await expect(page.getByRole('row', { name: /Parola chiave 1/ })).toContainText('PHRASE')
  expect(await page.locator('main').innerHTML()).not.toContain(brandKeyword)
  await page.route(`**/api/v1/analytics/advertising/campaigns/${campaignId}?**`, route =>
    route.fulfill({ json: { ...campaign, account_id: otherAccount, campaign_type: 'sponsoredBrands',
      marketplace_country: 'IT', currency: 'EUR', start_date: start, end_date: end, totals: null,
      daily: [], supported_breakdowns: ['keywords'], products: [], keywords: [] } }))
  await page.reload()
  await expect(page.getByText(/Nessuna parola chiave importata per queste date/)).toBeVisible()
})

test('daily series stay scoped to the selected product or keyword while masked', async ({ page }) => {
  const selections: unknown[] = []
  await page.route('**/api/v1/analytics/advertising/campaigns/*/history?**', route => {
    const request = route.request()
    expect(request.method()).toBe('POST')
    expect(Object.fromEntries(new URL(request.url()).searchParams)).toEqual({
      account_id: account, start_date: start, end_date: end,
    })
    selections.push(request.postDataJSON())
    return route.fulfill({ json: [{ ...metrics, date: start }] })
  })
  await page.goto(`/advertising/campaigns/${account}/${campaignId}?start_date=${start}&end_date=${end}&presentation=1`)
  for (const [tab, title] of [['Prodotti pubblicizzati', 'Prodotto 1'], ['Parole chiave', 'Parola chiave 1 · EXACT']]) {
    await page.getByRole('tab', { name: tab }).click()
    await page.getByRole('button', { name: 'Storico' }).click()
    const dialog = page.getByRole('dialog', { name: title })
    await expect(dialog.getByRole('rowheader', { name: '2 novembre 2026' })).toBeVisible()
    await expect(dialog.getByRole('rowheader')).toHaveCount(1)
    for (const privateText of [name, asin, keyword]) expect(await dialog.innerHTML()).not.toContain(privateText)
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
  }
  expect(selections).toEqual([{ asin }, { keyword, match_type: 'EXACT' }])
})

test('campaign details keep the budget simulator hidden without campaign writes', async ({ page }) => {
  const writes: string[] = []
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/advertising/')) writes.push(request.url())
  })
  await page.goto(`/advertising/campaigns/${account}/${campaignId}?start_date=${start}&end_date=${end}`)
  await expect(page.getByRole('heading', { name })).toBeVisible()
  await expect(page.getByText('Simula obiettivi e budget')).toHaveCount(0)
  await expect(page.getByLabel('Budget giornaliero EUR')).toHaveCount(0)
  expect(writes).toEqual([])
})

test('Advertising opens campaigns outside the two rankings', async ({ page }) => {
  await page.goto('/advertising')
  await page.getByRole('combobox', { name: 'Tutte le campagne' }).selectOption({ label: 'Other campaign' })
  await expect(page).toHaveURL(new RegExp(`/campaigns/${otherAccount}/${campaignId}`))
  await expect(page.getByRole('heading', { name: 'Other campaign' })).toBeVisible()
})

test('a direct presentation link masks campaign identifiers on the first render and after refresh', async ({ page }) => {
  await page.addInitScript(({ name, asin, keyword }) => {
    // Watch every inserted node, including those removed before the first assertion.
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (!(node instanceof HTMLElement) || !node.closest('main')) continue
          if ([name, asin, keyword].some(value => node.textContent?.includes(value))) {
            document.documentElement.dataset.privateLabelRendered = 'true'
          }
        }
      }
    }).observe(document, { childList: true, subtree: true })
  }, { name, asin, keyword })
  await page.goto(`/advertising/campaigns/${account}/${campaignId}?start_date=${start}&end_date=${end}&presentation=1`)
  for (const refresh of [false, true]) {
    if (refresh) await page.reload()
    await expect(page.getByRole('heading', { name: /^Campagna [A-Z\d]+$/ })).toBeVisible()
    await expect(page.getByText('Prodotto 1')).toBeVisible()
    await page.getByRole('tab', { name: 'Parole chiave' }).click()
    await expect(page.getByText('Parola chiave 1')).toBeVisible()
    await expect(page.getByRole('switch')).toBeChecked()
    await expect(page.locator('html')).not.toHaveAttribute('data-private-label-rendered', 'true')
  }
  await page.getByRole('switch').click()
  await expect(page.getByRole('heading', { name })).toBeVisible()
  await expect(page).not.toHaveURL(/presentation=1/)
})

test('search terms request one scoped Ads report on click and mask customer searches in presentation mode', async ({ page }) => {
  const submits: string[] = []
  await page.route('**/advertising/campaigns/*/search-terms?*', route => {
    const url = new URL(route.request().url())
    expect(route.request().method()).toBe('POST')
    expect(url.searchParams.get('account_id')).toBe(account)
    expect(url.searchParams.get('start_date')).toBe(start)
    expect(url.searchParams.get('end_date')).toBe(end)
    submits.push(url.searchParams.get('submit') || 'missing')
    return route.fulfill({ json: submits.length === 1 ? { status: 'pending' } : {
      status: 'ready', total: 1, currency: 'EUR',
      items: [{ term: 'private customer search', clicks: 21, spend: '10.25', sales: '43.80', orders: 4 }],
    } })
  })
  await page.goto(`/advertising/campaigns/${account}/${campaignId}?start_date=${start}&end_date=${end}&presentation=1`)
  await page.getByRole('tab', { name: 'Termini di ricerca' }).click()
  expect(submits).toEqual([])
  await page.getByRole('button', { name: 'Richiedi report Amazon Ads' }).click()
  await expect(page.getByRole('row', { name: /Ricerca 1/ })).toContainText('10,25 €', { timeout: 15000 })
  expect(submits).toEqual(['true', 'false'])
  expect(await page.locator('main').innerHTML()).not.toContain('private customer search')
  await page.getByRole('switch', { name: 'Maschera identificativi campagna' }).click()
  await expect(page.getByRole('row', { name: /private customer search/ })).toContainText('43,80 €')
  expect(submits).toEqual(['true', 'false'])
})

test('unavailable Ads searches do not fall back to keywords or Brand Analytics', async ({ page }) => {
  await page.route('**/advertising/campaigns/*/search-terms?*', route => route.fulfill({ json: { status: 'unavailable' } }))
  await page.goto(`/advertising/campaigns/${account}/${campaignId}?start_date=${start}&end_date=${end}`)
  await page.getByRole('tab', { name: 'Termini di ricerca' }).click()
  await page.getByRole('button', { name: 'Richiedi report Amazon Ads' }).click()
  await expect(page.getByText(/Report Amazon Ads non disponibile/)).toBeVisible()
  await expect(page.getByText(keyword)).toHaveCount(0)
  await page.goto(`/advertising/campaigns/${account}/2401?start_date=${start}&end_date=${end}`)
  await expect(page.getByRole('tab', { name: 'Per giorno' })).toBeVisible()
  await expect(page.getByRole('tab', { name: 'Termini di ricerca' })).toHaveCount(0)
})
