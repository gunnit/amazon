import { expect, test, type Page } from '@playwright/test'
import type { BrandAnalysisJob } from '../src/types'

const formAccount = '10000000-0000-4000-8000-000000000001'
const reportAccount = '10000000-0000-4000-8000-000000000002'
const created = '2026-12-10T09:00:00Z'

async function openPage(page: Page, overrides: Partial<BrandAnalysisJob> = {}) {
  const job: BrandAnalysisJob = {
    id: '20000000-0000-4000-8000-000000000001', organization_id: 'org', created_by_id: 'user',
    account_id: reportAccount, brand_name: 'Marchio storico', language: 'it', mode: 'internal',
    market_type: 'brand', market_query: 'Marchio storico', asin_list: null,
    status: 'waiting_for_user_action', progress_step: 'Waiting for external yearly export upload',
    progress_pct: 50, error_code: 'missing_2024_data', error_message: null,
    source_files: [], download_ready: false, artifact_filename: null, metrics: null,
    narrative: null, created_at: created, updated_at: created, completed_at: null,
    ...overrides,
  }
  const report = `/brand-analysis/${job.id}`
  const posts: string[] = []
  await page.addInitScript(id => {
    localStorage.setItem('access_token', 'local-test-token')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'it' }, version: 0 }))
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { accountIds: [id] }, version: 0 }))
  }, formAccount)
  await page.route('https://fonts.googleapis.com/**', route => route.fulfill({ contentType: 'text/css', body: '' }))
  await page.route('**/api/v1/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname.slice('/api/v1'.length)
    const send = (json: unknown) => route.fulfill({ json })
    if (req.method() === 'POST') posts.push(path)
    if (path === '/auth/me') return send({ id: 'user', email: 'qa@example.test' })
    if (path === '/auth/organization') return send({ id: 'org', name: 'QA', my_role: 'admin' })
    if (path === '/accounts') return send([formAccount, reportAccount].map(id => ({
      id, account_name: id === formAccount ? 'Prima' : 'Seconda', account_type: 'seller',
      marketplace_country: 'IT', is_active: true, sync_status: 'success',
    })))
    if (path.endsWith('/sync')) return send({ sync_status: 'syncing' })
    if (path === '/brand-analysis' && req.method() === 'POST') {
      return route.fulfill({ status: 422, json: {
        detail: [{ type: 'value_error', loc: ['body', 'brand_name'], msg: 'Invalid brand' }],
      } })
    }
    if (path === '/brand-analysis') return send([{
      id: job.id, brand_name: job.brand_name, language: job.language, mode: job.mode,
      market_type: job.market_type, status: job.status, progress_pct: job.progress_pct,
      progress_step: job.progress_step, error_code: job.error_code, error_message: job.error_message,
      source_years: job.source_files.map(file => file.year),
      created_at: created, completed_at: job.completed_at, download_ready: job.download_ready,
    }])
    if (path === report) return send(job)
    if (path.startsWith(`${report}/upload/`)) {
      const year = Number(path.split('/').pop())
      const filename = `export-${year}.csv`
      expect(req.postDataBuffer()?.toString()).toContain(`filename="${filename}"`)
      job.source_files.push({
        id: String(year), year, filename, row_count: 1, created_at: created,
        content_type: 'text/csv', file_size: 29, columns: ['asin', 'revenue'],
      })
      job.status = 'pending'
      job.progress_step = 'Waiting for processing'
      job.progress_pct = 0
      job.error_code = null
      return send(job)
    }
    if (path === `${report}/start`) {
      job.status = 'pending'
      job.progress_step = 'Queued'
      return send(job)
    }
    return send([])
  })
  await page.goto('/brand-analysis')
  await expect(page.locator('#brand-account')).toContainText('Prima')
  const row = page.getByRole('row').getByText(job.brand_name, { exact: true })
  return { row, posts, report }
}

test('completed ASIN reports show selection, units and localized source limits', async ({ page }) => {
  const { row } = await openPage(page, {
    status: 'completed_with_limitations', progress_pct: 100, error_code: null,
    market_type: 'asin', asin_list: ['B0TEST0001', 'B0TEST0002'], download_ready: true,
    metrics: {
      total_units_sold_2025: 14733, market_share_2025: null,
      total_revenue_2024: 150, total_revenue_2025: 210,
      report_scope: { selection: 'asin_list', account_type: 'vendor' },
      content_health: { short_title_count: 1 },
      top_5_asins: [{ asin: 'B0TEST0001', product_name: 'Product with a long name '.repeat(6), revenue_2025: 210 }],
      data_completeness: { missing_optional_fields_2025: ['buy_box_owner', 'reviews'] },
      capability_matrix: { product_pricing_available: false },
    },
  })
  await row.click()
  await expect(page.getByText('Il confronto riguarda i 2 ASIN selezionati.')).toBeVisible()
  await expect(page.getByText('14.733', { exact: true })).toBeVisible()
  await expect(page.getByText('Unità spedite nel 2025')).toBeVisible()
  await expect(page.getByText('Titoli brevi (1)')).toBeVisible()
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 850 })
    await expect(page.getByText('B0TEST0001', { exact: true })).toBeVisible()
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  await page.getByRole('tab', { name: 'Dati', exact: true }).click()
  await expect(page.getByText('Titolare della Buy Box', { exact: true })).toBeVisible()
  await expect(page.getByText('Prezzi dei prodotti', { exact: true })).toBeVisible()
  await expect(page.getByText('buy_box_owner')).toHaveCount(0)
})

test('internal recovery requires both annual exports before processing the same report', async ({ page }) => {
  const { row, posts, report } = await openPage(page)
  await row.click()
  await page.getByRole('tab', { name: /Carica export annuali/ }).click()
  const files = page.locator('input[type=file]')
  await expect(files).toHaveCount(2)
  const start = page.getByRole('button', { name: 'Avvia elaborazione', exact: true }).first()
  for (const year of [2024, 2025]) {
    const input = files.nth(year - 2024)
    await expect(input).toBeEnabled()
    await input.setInputFiles({
      name: `export-${year}.csv`, mimeType: 'text/csv', buffer: Buffer.from('asin,revenue\nB0TEST0001,100\n'),
    })
    await page.getByRole('button', { name: `Carica export ${year}` }).click()
    if (year === 2024) {
      await expect(page.getByText(/1 di 2 file caricati|export-2024\.csv/).first()).toBeVisible()
      await expect(start).toBeDisabled()
    }
  }
  await expect(start).toBeEnabled()
  await start.click()
  await expect(page.getByRole('button', { name: 'Annulla esecuzione' })).toBeVisible()
  expect(posts).toEqual([`${report}/upload/2024`, `${report}/upload/2025`, `${report}/start`])
})

test('sync from history targets the account that owns the report', async ({ page }) => {
  const { row, posts } = await openPage(page, { status: 'failed', error_code: 'internal_data_missing', progress_step: 'Failed' })
  await row.click()
  await page.getByRole('button', { name: /Sincronizza account Amazon/ }).click()
  await expect.poll(() => posts).toEqual([`/accounts/${reportAccount}/sync`])
})

test('a staged export cannot be silently skipped or carried into another report', async ({ page }) => {
  const { row, posts } = await openPage(page)
  await row.click()
  const start = page.getByRole('button', { name: 'Avvia elaborazione', exact: true })
  const input = page.locator('input[type=file]').first()
  const file = { name: 'annual.csv', mimeType: 'text/csv', buffer: Buffer.from('asin,revenue\nB0TEST0001,100\n') }
  await input.setInputFiles(file)
  await expect(start).toBeDisabled()
  await page.getByRole('button', { name: 'Rimuovi il file selezionato per il 2024' }).click()
  await expect(start).toBeEnabled()
  await input.setInputFiles(file)
  await page.getByRole('button', { name: 'Nuova analisi' }).click()
  await row.click()
  await expect(input).toBeVisible()
  await expect(page.getByText('annual.csv')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Carica export 2024' })).toBeDisabled()
  expect(posts).toEqual([])
})

test('structured validation errors keep the draft usable and do not throw', async ({ page }) => {
  const errors: Error[] = []
  page.on('pageerror', error => errors.push(error))
  const { posts } = await openPage(page)
  await page.locator('#brand-name').fill('Nuovo')
  const analyze = page.getByRole('button', { name: 'Analizza brand', exact: true })
  await analyze.click()
  await expect(page.getByText(/Impossibile creare l.analisi/).first()).toBeVisible()
  await expect(page.locator('#brand-name')).toHaveValue('Nuovo')
  await expect(analyze).toBeEnabled()
  await expect(page.getByText('[object Object]')).toHaveCount(0)
  expect(posts).toEqual(['/brand-analysis'])
  expect(errors).toEqual([])
})

test('in-flight reports cannot accept replacement files', async ({ page }) => {
  const { row } = await openPage(page, { status: 'generating_metrics', progress_step: 'Calculating deterministic metrics', error_code: null })
  await row.click()
  await expect(page.getByRole('button', { name: 'Annulla esecuzione' })).toBeVisible()
  const files = page.getByRole('tab', { name: /Carica export annuali/ })
  if (await files.isVisible() && await files.isEnabled()) await files.click()
  await expect(page.locator('input[type=file]:enabled')).toHaveCount(0)
})

test('a finished Market Tracker 360 report has no annual upload path', async ({ page }) => {
  const { row } = await openPage(page, {
    mode: 'helium10_mt360', account_id: null, status: 'completed', progress_pct: 100,
    progress_step: 'Complete', error_code: null, download_ready: true, completed_at: created,
    metrics: {
      prospect: { source: { scope: 'market', marketplace: 'IT', currency: 'EUR' } },
      market_analysis: { status: 'not_available', limitation: 'Internal Amazon SP-API' },
    },
  })
  await row.click()
  await expect(page.getByText(/Il fatturato stimato comprende tutti i marchi/)).toBeVisible()
  await expect(page.getByText(/SP-API/)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Riesegui', exact: true })).toBeVisible()
  await expect(page.getByRole('tab', { name: /Carica export annuali/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /Carica export annuali/ })).toHaveCount(0)
})

test('Amazon ASIN scope is validated, starts once and follows the run through missing history', async ({ page }) => {
  const { posts } = await openPage(page)
  const id = 'internal-check'
  const path = '/api/v1/brand-analysis'
  let started = false
  const job = {
    id, organization_id: 'org', account_id: formAccount, brand_name: 'Test', language: 'it',
    mode: 'internal', market_type: 'asin', status: 'pending', progress_step: 'Waiting for source data',
    progress_pct: 0, source_files: [], created_at: created, download_ready: false,
  }
  const payloads: unknown[] = []
  await page.route('**/api/v1/brand-analysis**', async route => {
    const request = route.request()
    const endpoint = new URL(request.url()).pathname
    const send = (json: unknown) => route.fulfill({ json })
    if (endpoint === path) {
      if (request.method() === 'POST') {
        payloads.push(request.postDataJSON())
        return send(job)
      }
      return send([{ ...job, source_years: [] }])
    }
    if (endpoint === path + '/' + id + '/start') {
      posts.push(endpoint)
      started = true
      job.progress_step = 'Queued'
      return send(job)
    }
    if (endpoint === path + '/' + id && started) {
      Object.assign(job, { status: 'waiting_for_user_action', error_code: 'missing_2024_data',
        progress_step: 'Waiting for external yearly export upload' })
    }
    return send(job)
  })
  await page.getByRole('button', { name: 'Elenco ASIN' }).click()
  await page.locator('#brand-name').fill('Test')
  await page.locator('#asin-list').fill('bad-asin')
  const analyze = page.getByRole('button', { name: 'Analizza brand' })
  await analyze.click()
  await expect(page.getByRole('alert')).toContainText('500 ASIN')
  expect(payloads).toEqual([])
  await page.locator('#asin-list').fill('b0test0001; B0TEST0001, B0TEST0002')
  await analyze.dblclick()
  await expect(page.getByRole('heading', { name: 'Test', exact: true })).toBeVisible()
  await expect(page.locator('input[type=file]').first()).toBeVisible({ timeout: 12000 })
  await expect(page.getByRole('row').filter({ hasText: 'Test' })).toContainText('Richiede upload')
  expect(payloads).toEqual([{
    account_id: formAccount, brand_name: 'Test', market_query: 'Test', mode: 'internal',
    market_type: 'asin', language: 'it', asin_list: ['B0TEST0001', 'B0TEST0002'],
  }])
  expect(posts).toEqual([path + '/' + id + '/start'])
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Test', exact: true })).toBeVisible()
  await expect(page.locator('input[type=file]').first()).toBeVisible()
  expect(posts).toHaveLength(1)
})

test('failed history and report requests show a retry action and never masquerade as empty', async ({ page }) => {
  const { row, report } = await openPage(page)
  const fail = { status: 503, json: { detail: 'Temporarily unavailable' } }
  await page.route('**/api/v1/brand-analysis', route => route.fulfill(fail))
  await page.reload()
  await expect(page.getByText('Impossibile caricare lo storico.')).toBeVisible({ timeout: 10000 })
  await expect(page.getByText(/Le analisi che avvii/)).toHaveCount(0)
  await page.unroute('**/api/v1/brand-analysis')
  await page.getByRole('button', { name: 'Riprova' }).click()
  await page.route('**/api/v1' + report, route => route.fulfill(fail))
  await row.click()
  await expect(page.getByText('Impossibile aggiornare l’analisi.')).toBeVisible({ timeout: 10000 })
  await page.unroute('**/api/v1' + report)
  await page.getByRole('button', { name: 'Riprova' }).click()
  await expect(page.getByRole('heading', { name: 'Marchio storico', exact: true })).toBeVisible()
})

test('a stalled manual job explains the missing years without restarting', async ({ page }) => {
  const { row, posts } = await openPage(page, {
    mode: 'manual', status: 'failed', error_code: null, progress_step: 'Stalled',
    error_message: 'Run stalled before completion and was failed by the monitor',
  })
  await row.click()
  await expect(page.getByText(/interrotta prima di completare/)).toBeVisible()
  await expect(page.getByText(/Carica gli export annuali mancanti.*2024, 2025/)).toBeVisible()
  await expect(page.getByText(/failed by the monitor/)).toHaveCount(0)
  expect(posts).toEqual([])
})

test('a limited download names missing data and links to its details', async ({ page }) => {
  const { row } = await openPage(page, {
    status: 'completed_with_limitations', error_code: null, progress_step: null, download_ready: true,
    metrics: { data_completeness: { missing_optional_fields_2025: ['fba_fees', 'search_share_proxy'] } },
  })
  await row.click()
  await expect(page.getByText(/Dati mancanti o parziali/)).toBeVisible()
  await expect(page.getByText(/Commissioni FBA, Quota nelle ricerche/)).toBeVisible()
  await page.getByRole('button', { name: 'Vedi limiti dei dati' }).click()
  await expect(page.getByRole('tab', { name: 'Dati', exact: true })).toHaveAttribute('aria-selected', 'true')
})
