import { expect, test, type Page } from '@playwright/test'

const id = '00000000-0000-4000-8000-000000000001'
const sellerId = '00000000-0000-4000-8000-000000000002'
const orgId = '00000000-0000-4000-8000-000000000003'
const base = {
  id, account_name: 'Esempio Vendor', account_type: 'vendor', marketplace_country: 'IT',
  marketplace_id: 'TEST-IT', is_active: true, has_refresh_token: true,
  sync_status: 'success', ads_connection_state: 'missing_refresh_token',
}
const initial = {
  id: '00000000-0000-4000-8000-000000000004', account_id: id,
  prior_partner_id: 'VENDOR-ORIGINALE', returned_partner_id: 'VENDOR-NUOVO',
  marketplace_country: 'IT', marketplace_id: 'TEST-IT', status: 'pending',
  report_date: '2026-01-02', created_at: '2026-01-04T00:00:00Z',
  expires_at: '2099-01-04T00:00:00Z', sales_verified_at: '2026-01-04T00:01:00Z' as string | null,
  inventory_verified_at: null as string | null, verified_at: null as string | null,
  activated_at: null as string | null, failure_code: null as string | null,
}

async function setup(page: Page, role = 'admin', candidate = { ...initial }, active = true, vendor = base) {
  const calls = { read: 0, activate: 0, accounts: 0, consent: 0 }
  await page.addInitScript(() => localStorage.setItem('access_token', 'test-token'))
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let response: unknown = []
    if (path === '/api/v1/accounts') {
      calls.accounts++
      response = [{ ...vendor, is_active: active }, { ...base, id: sellerId, account_name: 'Esempio Seller', account_type: 'seller' }]
    } else if (path === '/api/v1/auth/me') {
      response = { id, email: 'example@test.invalid', full_name: 'Esempio', is_active: true }
    } else if (path === '/api/v1/auth/organization') {
      response = { id: orgId, name: 'Esempio', my_role: role }
    } else if (path === '/api/v1/accounts/summary') {
      response = { total_accounts: 2, error_accounts: 0 }
    } else if (path === '/api/v1/accounts/oauth/start') {
      calls.consent++
    } else if (path === '/api/v1/accounts/' + id + '/vendor-reconnect') {
      calls.read++
      response = candidate
    } else if (path === '/api/v1/accounts/' + id + '/vendor-reconnect/' + candidate.id + '/activate') {
      expect(route.request().method()).toBe('POST')
      calls.activate++
      candidate.status = 'activated'
      candidate.activated_at = '2026-01-04T00:02:00Z'
      response = candidate
    }
    await route.fulfill({ json: response })
  })
  return calls
}

test('admin resumes pending Vendor verification after reload and confirms both groups before activation', async ({ page }) => {
  const candidate = { ...initial }
  const calls = await setup(page, 'admin', candidate)
  await page.goto('/accounts?amazon_status=vendor_verification_pending&account=Esempio%20Vendor')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(row).toContainText('Verifica Vendor in corso')
  await expect(row).toContainText('Vendite verificate')
  await expect(row).toContainText('Inventario in attesa')
  await expect(row.getByRole('button', { name: 'Ricollega SP-API' })).toHaveCount(0)
  await expect(page).toHaveURL(/\/accounts$/)
  await page.reload()
  await expect(row).toContainText('Verifica Vendor in corso')
  Object.assign(candidate, { status: 'verified', verified_at: initial.sales_verified_at, inventory_verified_at: initial.sales_verified_at })
  await page.reload()
  await expect(row).toContainText('Inventario verificato')
  await row.getByRole('button', { name: 'Esamina e attiva' }).click()
  const confirm = page.getByRole('dialog')
  await expect(confirm).toContainText('Gruppo Vendor attuale')
  await expect(confirm).toContainText('VENDOR-ORIGINALE')
  await expect(confirm).toContainText('Gruppo Vendor autorizzato')
  await expect(confirm).toContainText('VENDOR-NUOVO')
  await expect(confirm.getByText('IT · TEST-IT', { exact: true })).toHaveCount(2)
  expect(calls.activate).toBe(0)
  await confirm.getByRole('button', { name: 'Annulla' }).click()
  await expect(confirm).toHaveCount(0)
  expect(calls.activate).toBe(0)
  await row.getByRole('button', { name: 'Esamina e attiva' }).click()
  const oldReads = calls.accounts
  await page.getByRole('dialog').getByRole('button', { name: 'Attiva collegamento' }).click()
  await expect(row).toContainText('Collegamento Vendor attivato')
  await expect.poll(() => calls.accounts).toBeGreaterThan(oldReads)
  expect(calls.activate).toBe(1)
  expect(calls.consent).toBe(0)
})

const priorMismatch = {
  ...base, sync_error_code: 'VENDOR_MARKETPLACE_MISMATCH', sync_error_kind: 'warning',
  sync_error_message: 'Previous sync used another marketplace.',
}

for (const status of ['pending', 'verified']) {
  test('a previous mismatch does not prompt another consent when the new grant is ' + status, async ({ page }) => {
    const candidate = { ...initial, status, sales_verified_at: status === 'verified' ? initial.sales_verified_at : null,
      inventory_verified_at: initial.sales_verified_at, verified_at: status === 'verified' ? initial.sales_verified_at : null }
    await setup(page, 'admin', candidate, true, priorMismatch)
    await page.goto('/accounts')
    const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
    for (const surface of [row, page.getByRole('dialog')]) {
      if (surface !== row) await row.getByText('Esempio Vendor').click()
      await expect(surface).toContainText(status === 'verified' ? 'Vendite e inventario verificati' : 'Verifica Vendor in corso')
      await expect(surface).not.toContainText(/Marketplace da ricollegare|Ricollega SP-API/)
      await expect(surface.getByRole('button', { name: 'Esamina e attiva' })).toHaveCount(status === 'verified' ? 1 : 0)
    }
  })
}

test('a rejected sales report after inventory verification asks for consent on this row only', async ({ page }) => {
  const candidate = { ...initial, status: 'failed', failure_code: 'REPORT_DOCUMENT_INVALID',
    sales_verified_at: null, inventory_verified_at: initial.sales_verified_at }
  await setup(page, 'admin', candidate, true, priorMismatch)
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(row).toContainText('Inventario verificato')
  await expect(row).toContainText(/report delle vendite.*solo questo account/i)
  await expect(row.getByRole('button', { name: 'Esamina e attiva' })).toHaveCount(0)
  await row.getByRole('button', { name: 'Ricollega SP-API' }).click()
  await expect(page.getByRole('dialog')).toContainText('Esempio Vendor · IT')
})

for (const state of ['expired','failed']) {
  test('Vendor ' + state + ' exposes a retry without activation', async ({ page }) => {
    const candidate = { ...initial, status: state === 'expired' ? 'verified' : 'failed' }
    if (state === 'expired') candidate.expires_at = '2021-01-02T00:00:00Z'
    const calls = await setup(page, 'admin', candidate)
    await page.goto('/accounts')
    const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
    await expect(row).toContainText(state === 'expired' ? 'Verifica Vendor scaduta' : 'Verifica Vendor non riuscita')
    await expect(row.getByRole('button', { name: 'Esamina e attiva' })).toHaveCount(0)
    await row.getByRole('button', { name: 'Ricollega SP-API' }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    expect(calls.activate).toBe(0)
    expect(calls.consent).toBe(0)
  })
}

test('viewer cannot read or activate a Vendor candidate and seller flow remains available', async ({ page }) => {
  const calls = await setup(page, 'viewer')
  await page.goto('/accounts')
  const vendor = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(vendor).toBeVisible()
  await expect(vendor.getByRole('button', { name: 'Ricollega SP-API' })).toHaveCount(0)
  await vendor.click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('dialog').getByRole('button', { name: 'Ricollega SP-API' })).toHaveCount(0)
  await page.keyboard.press('Escape')
  const seller = page.getByRole('row').filter({ hasText: 'Esempio Seller' })
  await seller.getByRole('button', { name: 'Ricollega SP-API' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  expect(calls.read).toBe(0)
  expect(calls.activate).toBe(0)
})


test('pending reports progress in place and the review closes when its grant expires', async ({ page }) => {
  const started = Date.now()
  await page.clock.install({ time: new Date(started) })
  const candidate = { ...initial, expires_at: new Date(started + 65000).toISOString() }
  await setup(page, 'admin', candidate)
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(row).toContainText('Verifica Vendor in corso')
  Object.assign(candidate, { status: 'verified', verified_at: initial.sales_verified_at, inventory_verified_at: initial.sales_verified_at })
  await page.clock.fastForward(11000)
  await row.getByRole('button', { name: 'Esamina e attiva' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.clock.fastForward(65000)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(row).toContainText('Verifica Vendor scaduta')
})

test('activation conflict reloads the latest grant and keeps sales and inventory checks visible', async ({ page }) => {
  const candidate = { ...initial, status: 'verified', verified_at: initial.sales_verified_at, inventory_verified_at: initial.sales_verified_at }
  await setup(page, 'admin', candidate)
  await page.route('**/vendor-reconnect/*/activate', async route => {
    Object.assign(candidate, { status: 'pending', id: '00000000-0000-4000-8000-000000000099', inventory_verified_at: null })
    await route.fulfill({ status: 409, json: { detail: 'VENDOR_RECONNECT_STALE_BINDING' } })
  })
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await row.getByRole('button', { name: 'Esamina e attiva' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Attiva collegamento' }).click()
  await expect(row).toContainText('Inventario in attesa')
  await expect(row.getByRole('button', { name: 'Esamina e attiva' })).toHaveCount(0)
  await expect(page.getByText('Il collegamento attuale è cambiato. Controlla il gruppo Amazon prima di riprovare.', { exact: true })).toBeVisible()
})

test('Vendor group review fits a mobile viewport and returns to Accounts', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const candidate = { ...initial, status: 'verified', verified_at: initial.sales_verified_at, inventory_verified_at: initial.sales_verified_at }
  await setup(page, 'admin', candidate)
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await row.getByRole('button', { name: 'Esamina e attiva' }).click()
  const modal = page.getByRole('dialog')
  const bounds = await modal.boundingBox()
  expect(bounds).not.toBeNull()
  expect(bounds!.x).toBeGreaterThanOrEqual(-1)
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(391)
  await modal.getByRole('button', { name: 'Annulla' }).click()
  await expect(modal).toHaveCount(0)
})

test('pending Vendor cannot replace its verified binding in the manual edit dialog', async ({ page }) => {
  await setup(page)
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(row).toContainText('Verifica Vendor in corso')
  await row.getByRole('button', { name: 'Modifica' }).click()
  const modal = page.getByRole('dialog')
  await expect(modal).toContainText('Per cambiare le credenziali Vendor')
  await expect(modal.locator('input[type=password]')).toHaveCount(0)
})

test('inactive Vendor account offers no activation or consent even for a verified candidate', async ({ page }) => {
  const candidate = { ...initial, status: 'verified', verified_at: initial.sales_verified_at, inventory_verified_at: initial.sales_verified_at }
  const calls = await setup(page, 'admin', candidate, false)
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(row).toContainText('Account Vendor inattivo')
  await expect(row.getByRole('button', { name: /Esamina e attiva|Ricollega SP-API/ })).toHaveCount(0)
  await row.click()
  await expect(page.getByRole('dialog')).toContainText('Account Vendor inattivo')
  await expect(page.getByRole('dialog').getByRole('button', { name: /Esamina e attiva|Ricollega SP-API/ })).toHaveCount(0)
  expect(calls.read).toBe(0)
  expect(calls.activate).toBe(0)
})

test('a request invalidated by a changed Vendor binding stays closed after reload', async ({ page }) => {
  const candidate = { ...initial, status: 'failed', failure_code: 'VENDOR_RECONNECT_STALE_BINDING' }
  const calls = await setup(page, 'admin', candidate)
  await page.goto('/accounts')
  const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
  await expect(row).toContainText('Richiesta chiusa per cambio di collegamento')
  await page.reload()
  await expect(row.getByRole('button', { name: /Esamina e attiva|Ricollega SP-API/ })).toHaveCount(0)
  expect(calls.activate).toBe(0)
  expect(calls.consent).toBe(0)
})

for (const [reason, message] of [
  ['vendor_reconnect_inactive', 'La richiesta di collegamento è stata sostituita o chiusa.'],
  ['vendor_reconnect_expired', 'Il consenso Vendor è scaduto.'],
  ['missing_partner_id', 'Amazon non ha restituito l’ID del partner.'],
]) {
  test('Vendor callback explains ' + reason + ' and preserves the latest pending check', async ({ page }) => {
    const calls = await setup(page)
    await page.goto('/accounts?amazon_status=error&reason=' + reason)
    await expect(page.getByText(message, { exact: false }).first()).toBeVisible()
    await expect(page).toHaveURL(/\/accounts$/)
    const row = page.getByRole('row').filter({ hasText: 'Esempio Vendor' })
    await expect(row).toContainText('Verifica Vendor in corso')
    await expect(row.getByRole('button', { name: /Ricollega SP-API|Esamina e attiva/ })).toHaveCount(0)
    expect(calls.consent).toBe(0)
  })
}
