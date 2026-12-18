import { expect, test } from '@playwright/test'

test('connected accounts keep their status when a data import has a warning', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
  const account = {
    id: '00000000-0000-4000-8000-000000000001', account_name: 'Seller IT',
    account_type: 'seller', marketplace_country: 'IT', is_active: true,
    has_refresh_token: true, has_advertising_refresh_token: true,
    advertising_profile_id: '1234', ads_connection_state: 'ok',
    sync_status: 'success', sync_error_kind: 'warning', sync_error_message: 'Inventory unavailable',
  }
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const responses: Record<string, unknown> = {
      '/api/v1/accounts': [account, {
        ...account, id: '00000000-0000-4000-8000-000000000002', account_name: 'Vendor Demo',
        account_type: 'vendor', sync_error_code: 'VENDOR_MARKETPLACE_MISMATCH',
      }],
      '/api/v1/accounts/summary': { total_accounts: 2, error_accounts: 0 },
      '/api/v1/auth/me': { id: account.id, email: 'qa@example.test', full_name: 'QA', is_active: true },
      '/api/v1/auth/organization': { id: account.id, name: 'QA', role: 'admin', timezone: 'Europe/Rome' },
    }
    await route.fulfill({ json: responses[path] ?? [] })
  })
  await page.goto('/accounts')
  await expect(page.getByRole('row').filter({ hasText: 'Seller IT' })).toContainText('Sincronizzato con avvisi')
  await expect(page.getByText('Collegato completo', { exact: true }).locator('..')).toContainText('1')
  await expect(page.getByRole('row').filter({ hasText: 'Vendor Demo' })).toContainText('Marketplace da ricollegare')
})

test('Ads requires an explicit advertiser and preserves only a compatible saved profile', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
  const base = {
    account_type: 'seller', marketplace_country: 'IT', marketplace_id: 'APJ6JRA9NG5V4',
    is_active: true, has_refresh_token: true, has_advertising_refresh_token: true, sync_status: 'success',
  }
  const account = { ...base, id: 'qa1', account_name: 'Demo Italia', advertising_profile_id: null }
  const saved = { ...base, id: 'qa2', account_name: 'Demo Nord', advertising_profile_id: '222' }
  const profile = { country_code: 'IT', marketplace_id: base.marketplace_id, account_type: 'seller' }
  const updates: unknown[] = []
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const responses: Record<string, unknown> = {
      '/api/v1/accounts': [account, saved],
      '/api/v1/accounts/summary': { total_accounts: 2, error_accounts: 0 },
      '/api/v1/auth/me': { id: account.id, email: 'qa@example.test', full_name: 'QA', is_active: true },
      '/api/v1/auth/organization': { id: account.id, name: 'QA', role: 'admin', timezone: 'Europe/Rome' },
      '/api/v1/accounts/advertising/profiles': [
        { ...profile, profile_id: '111', account_name: 'Demo Italia' },
        { ...profile, profile_id: '222', account_name: 'Demo Nord' },
        { ...profile, profile_id: '333', account_name: 'Demo Vendor', account_type: 'vendor' },
        { ...profile, profile_id: '444', account_name: 'Demo Francia', country_code: 'FR', marketplace_id: 'A13V1IB3VIYZZH' },
      ],
    }
    if (route.request().method() === 'PUT') updates.push({ path, body: route.request().postDataJSON() })
    await route.fulfill({ json: responses[path] ?? [] })
  })

  await page.goto('/accounts')
  const reconnect = (name: string) => page.getByRole('row').filter({ hasText: name })
    .getByRole('button', { name: 'Ricollega Ads' }).click()
  const dialog = page.getByRole('dialog')
  const list = dialog.getByRole('button', { name: 'Lista profili Ads' })
  const select = dialog.getByRole('combobox', { name: 'ID profilo pubblicitario' })
  const save = dialog.getByRole('button', { name: 'Salva' })
  await reconnect(account.account_name)
  await list.click()
  await expect(select).toHaveText('Seleziona un profilo pubblicitario')
  await expect(save).toBeDisabled()
  await select.click()
  await expect(page.getByRole('option', { name: /333/ })).toBeDisabled()
  await expect(page.getByRole('option', { name: /444/ })).toBeDisabled()
  await page.getByRole('option', { name: /111/ }).click()
  await expect(save).toBeEnabled()
  await dialog.locator('input[type=password]').first().fill('updated-token')
  await expect(select).toHaveCount(0)
  await expect(save).toBeDisabled()
  await list.click()
  await select.click()
  await page.getByRole('option', { name: /111/ }).click()
  await save.click()
  await expect(dialog).toHaveCount(0)
  expect(updates).toEqual([{ path: '/api/v1/accounts/qa1', body: {
    advertising_profile_id: '111', advertising_refresh_token: 'updated-token',
  } }])

  await reconnect(saved.account_name)
  await list.click()
  await expect(select).toContainText('222')
  await expect(dialog.getByRole('combobox', { name: 'Associa ad account' })).toBeDisabled()
  await save.click()
  await expect(dialog).toHaveCount(0)
  expect(updates[1]).toEqual({ path: '/api/v1/accounts/qa2', body: { advertising_profile_id: '222' } })

  await reconnect(saved.account_name)
  await dialog.locator('input[type=password]').first().fill('rotated-token')
  await save.click()
  await expect(dialog).toHaveCount(0)
  expect(updates[2]).toEqual({ path: '/api/v1/accounts/qa2', body: { advertising_refresh_token: 'rotated-token' } })

  await page.getByRole('button', { name: 'Collega Amazon Ads' }).click()
  await dialog.locator('input[type=password]').first().fill('new-token')
  await list.click()
  await expect(save).toBeDisabled()
  await select.click()
  await page.getByRole('option', { name: /333/ }).click()
  await expect(save).toBeEnabled()
  await dialog.getByRole('combobox', { name: 'Associa ad account' }).click()
  await page.getByRole('option', { name: /Demo Italia/ }).click()
  await expect(save).toBeDisabled()
  await expect(select).toHaveText('Seleziona un profilo pubblicitario')
})
