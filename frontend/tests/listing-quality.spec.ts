import { expect, test, type Page } from '@playwright/test'

const account = '10000000-0000-4000-8000-000000000011'
const second = '10000000-0000-4000-8000-000000000012'
const asin = 'B0TEST0001'
const title = { key: 'title', mandatory: true, state: 'green', code: 'ok', details: {} }
const aplus = { key: 'aplus', mandatory: false, state: 'grey', code: 'unavailable', details: { reason: 'rate_limited' } as Record<string, unknown> }
const sample = { asin, title: 'Sample', score: 100, state: 'green', results: [title, aplus] }
const timestamp = '2026-12-21T08:00:00Z'

async function setup(page: Page, language = 'it', savedSummary?: Record<string, unknown>) {
  await page.addInitScript(language => {
    localStorage.setItem('access_token', 'local-fixture')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language }, version: 0 }))
  }, language)
  const requests: URLSearchParams[] = []
  const summary = savedSummary ?? {
    scanned: 3, total: 3, failed: 0, listings_read: 1, aplus_read: 0, errors: [],
    listings_reasons: { missing_sku: 2 }, aplus_reasons: { access_denied: 2, rate_limited: 1 },
  }
  const state = {
    running: false, summary, detail: sample, detailReads: 0, probes: 0,
    requests,
  }
  await page.route('https://fonts.googleapis.com/**', route => route.fulfill({ contentType: 'text/css', body: '' }))
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const send = (json: unknown) => route.fulfill({ json })
    if (path.endsWith('/auth/me')) return send({ id: account, email: 'qa@example.test' })
    if (path.endsWith('/auth/organization')) return send({ id: account, my_role: 'admin', name: 'QA' })
    if (path.endsWith('/accounts')) return send([account, second].map((id, i) => ({
      id, account_name: i ? 'Second' : 'First', account_type: 'seller', marketplace_country: 'IT', is_active: true,
    })))
    if (path.endsWith('/quality')) {
      state.requests.push(url.searchParams)
      const mandatory = url.searchParams.get('mandatory_only') === 'true'
      return send({
        items: [{ ...sample, results: mandatory ? [title] : sample.results }], total: 1, unscanned: 0,
        summary: { green: 1, grey: 0, yellow: 0, red: 0, per_rule: { title: { green: 1 }, aplus: { grey: 1 } } },
        last_scan_at: timestamp, active_products: 1, checked_today: 1,
      })
    }
    if (path.endsWith('/quality/' + asin)) {
      state.detailReads++
      return send(state.detail)
    }
    if (path.endsWith('/scan')) {
      if (route.request().method() === 'POST') {
        expect(route.request().postDataJSON()).toEqual({ account_id: account })
        state.running = true
        return send({ started: true })
      }
      return send({ running: state.running, summary: url.searchParams.get('account_id') === account ? state.summary : null })
    }
    if (path.endsWith('/capabilities')) {
      state.probes++
      return send({ checked_at: timestamp, results: { aplus: { ok: true }, listings_read: { ok: true } } })
    }
    return send([])
  })
  await page.goto('/catalog')
  await page.getByRole('tab', { name: language === 'it' ? 'Qualità listing' : 'Listing quality' }).click()
  await page.getByRole('combobox').click()
  await page.getByRole('option', { name: /First/ }).click()
  await expect(page.getByRole('row').filter({ hasText: asin })).toBeVisible()
  return state
}

test('optional A+ is hidden only in mandatory mode, grey counts open the right products', async ({ page }) => {
  const state = await setup(page)
  const column = page.getByRole('columnheader', { name: /A\+/ })
  await expect(column).toBeVisible()
  const mandatory = page.getByRole('checkbox', { name: 'Solo obbligatori' })
  await mandatory.check()
  await expect(column).toHaveCount(0)
  await expect(page.getByRole('columnheader', { name: /Titolo/ })).toBeVisible()
  await expect(page.getByText(/Il punteggio.*tutte le regole/)).toBeVisible()
  const grey = page.getByRole('button', { name: /Contenuti A\+.*1/ })
  await grey.click()
  await expect(mandatory).not.toBeChecked()
  await expect(column).toBeVisible()
  await expect.poll(() => state.requests.at(-1)?.get('rule')).toBe('aplus')
  expect(state.requests.at(-1)?.get('state')).toBe('grey')
  await expect(page.getByText(/Filtro attivo.*Contenuti A\+.*Non verificabile/)).toBeVisible()
})

test('zero A+ and partial listings reads stay visible after a successful product scan, isolated by account', async ({ page }) => {
  await setup(page, 'en')
  const warning = page.getByRole('alert').filter({ hasText: 'Partial reads' })
  await expect(warning).toContainText('Listings 1/3')
  await expect(warning).toContainText('A+ 0/3')
  await expect(warning).toContainText('Missing SKU (2)')
  await expect(warning).toContainText('Amazon denied access (2)')
  await expect(warning).toContainText('Amazon request limit reached (1)')
  await page.getByRole('combobox').filter({ hasText: 'First' }).click()
  await page.getByRole('option', { name: 'Second' }).click()
  await expect(warning).toHaveCount(0)
  await expect(page.getByText('Scan finished')).toHaveCount(0)
})

test('full read counts still report incomplete listing attributes without claiming denied access', async ({ page }) => {
  await setup(page, 'it', { scanned: 2, total: 2, failed: 0, aplus_read: 2, listings_read: 2,
    listings_reasons: { incomplete: 1, access_denied: 0 } })
  const warning = page.getByRole('alert').filter({ hasText: 'Letture parziali' })
  await expect(warning).toContainText('Listings 2/2')
  await expect(warning).toContainText('Risposta Amazon incompleta (1)')
  await expect(warning).not.toContainText('Accesso negato')
})

test('an older scan with no read counters stays unclassified and a missing SKU is explained per product', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const state = await setup(page, 'it', { scanned: 1, failed: 0 })
  await expect(page.getByText('Letture parziali')).toHaveCount(0)
  await expect(page.getByText(/A\+ 0\/1/)).toHaveCount(0)
  state.detail = { ...sample, results: [title,
    { ...aplus, key: 'backend_keywords', details: { reason: 'missing_sku' } },
  ] }
  const aplusColumn = page.getByRole('columnheader', { name: /A\+/ })
  await aplusColumn.scrollIntoViewIfNeeded()
  await expect(aplusColumn).toBeInViewport()
  await page.getByRole('row').filter({ hasText: asin }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('SKU mancante')
  await expect(dialog).toContainText(/Nessun esito registrato per .*Contenuti A\+/)
})

test('completed scan refreshes an open product and access results, missing A+ differs from unread', async ({ page }) => {
  const state = await setup(page)
  await page.getByRole('button', { name: 'Avvia scansione' }).click()
  await expect(page.getByRole('button', { name: /Scansione in corso/ })).toBeDisabled()
  await page.getByRole('row').filter({ hasText: asin }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Non verificabile')
  await expect(dialog).toContainText('Limite di richieste Amazon raggiunto')
  await expect(dialog).toContainText('Nessun esito registrato per')
  state.detail = { ...sample, results: [title, { ...aplus, state: 'red', code: 'missing', details: { modules: 0, target: 4 } }] }
  state.summary = { scanned: 3, total: 3, failed: 0, listings_read: 3, aplus_read: 3 }
  state.running = false
  await expect(dialog).toContainText('Nessun contenuto A+ pubblicato', { timeout: 9000 })
  await expect(dialog).toContainText('0 / 4')
  expect(state.detailReads).toBeGreaterThan(1)
  await expect.poll(() => state.probes).toBeGreaterThan(1)
})
