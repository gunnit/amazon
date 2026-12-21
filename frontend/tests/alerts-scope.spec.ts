import { test, expect, type Page } from '@playwright/test'

const id = '10000000-0000-4000-8000-000000000001'
const other = '10000000-0000-4000-8000-000000000002'

async function fixture(page: Page) {
  const messages: string[] = []
  const changes: Record<string, unknown>[] = []
  page.on('pageerror', error => messages.push(error.message))
  page.on('console', message => {
    if (['error', 'warning'].includes(message.type())) messages.push(message.text())
  })
  await page.addInitScript(account => {
    localStorage.setItem('access_token', 'fixture')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { accountIds: [account] }, version: 0 }))
  }, id)
  const rules = ['low_stock', 'brand_analysis_failed', 'brand_analysis_ready', 'brand_intelligence_ready', 'product_trend']
    .map((alert_type, i) => ({
      id: String(i), name: i === 0 ? 'Scorte' : 'Sistema', alert_type, conditions: { threshold: 2 },
      notification_emails: i === 0 ? ['old@example.com'] : [], is_enabled: true, alert_count: 1,
    }))
  const alerts = [id, other].map((account_id, i) => ({
    id: String(i), account_id, alert_type: rules[i].alert_type, severity: i ? 'critical' : 'warning',
    is_read: false, triggered_at: '2026-12-19T09:30:00Z', message: i ? 'Problema Alfa' : 'Scorte Beta',
    details: i ? { brand_name: 'Alfa', brand_analysis_job_id: 'job-test' } : {},
    delivery: i ? [] : [{ channel: 'email', ordinal: 1, status: 'failed' }, { channel: 'webhook', ordinal: 1, status: 'sent' }],
  }))
  await page.route('**/*', async route => {
    const req = route.request()
    const url = new URL(req.url())
    if (!['127.0.0.1', 'localhost'].includes(url.hostname)) return route.fulfill({ status: 200, body: '' })
    if (!url.pathname.startsWith('/api/v1/')) return route.continue()
    const path = url.pathname.slice('/api/v1'.length)
    const data = req.method() === 'GET' ? null : req.postDataJSON()
    if (data) changes.push(data)
    const params = url.searchParams
    const ids = data?.account_ids ?? params.getAll('account_ids')
    const severity = data?.severity ?? params.get('severity')
    const filtered = alerts.filter(row => (!ids.length || ids.includes(row.account_id))
      && (!severity || row.severity === severity))
    const unread = filtered.filter(row => !row.is_read)
    let json: unknown = []
    if (path === '/auth/me') json = { id, email: 'qa@example.test', is_active: true }
    if (path === '/auth/organization') json = { id, name: 'Test', role: 'admin' }
    if (path === '/accounts') json = [id, other].map((account, i) => ({
      id: account, account_name: i ? 'Alfa' : 'Beta', account_type: 'seller', marketplace_country: 'IT', is_active: true,
    }))
    if (path === '/alerts/unread-count') json = { count: unread.length }
    if (path === '/alerts/summary') json = {
      unread_count: unread.length, critical_count: unread.filter(row => row.severity === 'critical').length,
      active_rule_count: rules.length, total_rule_count: rules.length,
    }
    if (path.startsWith('/alerts/rules')) json = data || rules
    if (path === '/alerts') {
      json = { items: filtered, total: filtered.length, limit: 50, offset: 0, has_more: false }
      if (data) {
        filtered.forEach(row => { row.is_read = true })
        json = { unread_count: alerts.filter(row => !row.is_read).length, updated: filtered.length }
      }
    }
    return route.fulfill({ json })
  })
  await page.goto('/alerts')
  await expect(page).toHaveURL(/\/alerts$/)
  await expect(page).toHaveTitle(/Inthezon/)
  await expect(page.getByRole('heading', { name: 'Avvisi', exact: true })).toBeVisible()
  await expect(page.locator('vite-error-overlay')).toHaveCount(0)
  return { messages, changes }
}

test('critical alerts are visible across accounts and bulk updates use the visible filters', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { messages, changes } = await fixture(page)
  await expect(page.getByText('Problema Alfa')).toBeVisible()
  await expect(page.getByRole('link', { name: /Alfa/ })).toHaveAttribute('href', '/brand-analysis?report=job-test')
  await expect(page.getByText(/Email #1.*Non riuscito/)).toBeVisible()
  await expect(page.getByText(/Webhook.*Accettato/)).toBeVisible()
  const count = page.getByRole('tab', { name: /Cronologia/ })
  await expect(count).toContainText('2')
  await page.getByRole('button', { name: 'Tutti gli account' }).click()
  await page.getByRole('checkbox', { name: /Beta/ }).click()
  await page.keyboard.press('Escape')
  await expect(count).toContainText('1')
  await page.locator('#scope-severity').click()
  await page.getByRole('option', { name: 'Critico' }).click()
  await expect(count).toContainText('0')
  await expect(page.getByText('Nessun avviso corrisponde a questi filtri')).toBeVisible()
  await page.getByRole('button', { name: 'Cancella filtri' }).click()
  await expect(count).toContainText('2')
  await page.locator('#scope-severity').click()
  await page.getByRole('option', { name: 'Critico' }).click()
  await expect(count).toContainText('1')
  await expect(page.getByText('Problema Alfa')).toBeVisible()
  await expect(page.getByText('1 avviso corrisponde ai filtri correnti')).toBeVisible()
  await page.screenshot({ path: info.outputPath('critical.png') })
  await page.getByRole('button', { name: 'Segna come letti gli avvisi filtrati' }).click()
  await expect(count).toContainText('0')
  expect(changes).toEqual([{ read: true, scope: 'filtered', severity: 'critical' }])
  expect(messages).toEqual([])
})

for (const [width, height] of [[390, 844], [1440, 900], [720, 450]]) {
  test(`manual rule stays usable at ${width}x${height}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height })
    const { messages, changes } = await fixture(page)
    await page.getByRole('tab', { name: /Regole/ }).click()
    await expect(page.getByText(/Automatica .* Sola lettura/)).toHaveCount(4)
    await expect(page.getByText('1 attivazione', { exact: true })).toHaveCount(5)
    await expect(page.getByRole('button', { name: 'Modifica Regola' })).toHaveCount(1)
    await expect(page.getByText(/alerts\.typeHelp/)).toHaveCount(0)
    await page.getByRole('button', { name: 'Aggiungi Regola' }).click()
    const dialog = page.getByRole('dialog')
    const save = dialog.getByRole('button', { name: 'Salva' })
    await expect(dialog).toBeInViewport({ ratio: 0.99 })
    await dialog.getByLabel('Nome Regola').fill('Controllo scorte')
    await dialog.getByLabel('Soglia', { exact: true }).fill('0')
    await dialog.hover()
    await page.mouse.wheel(0, 1600)
    await expect.poll(() => dialog.evaluate(el => el.scrollTop)).toBeGreaterThan(0)
    await expect(save).toBeInViewport({ ratio: 0.99 })
    await expect(dialog.getByLabel('Email di Notifica')).toBeInViewport()
    await page.screenshot({ path: info.outputPath('rule.png') })
    await save.click()
    await expect(dialog).toHaveCount(0)
    expect(changes[0]).toMatchObject({ conditions: { threshold: 0 }, notification_emails: [] })
    await page.getByRole('button', { name: 'Modifica Regola' }).click()
    await expect(dialog.locator('#alert-type')).toBeDisabled()
    await dialog.getByLabel('Email di Notifica').fill('')
    await page.keyboard.press('Tab')
    await page.keyboard.press('Tab')
    await expect(save).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(dialog).toHaveCount(0)
    expect(changes[1]).toMatchObject({ alert_type: 'low_stock', notification_emails: [] })
    expect(messages).toEqual([])
  })
}
