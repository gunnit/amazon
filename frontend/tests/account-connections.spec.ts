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
      '/api/v1/accounts': [account],
      '/api/v1/accounts/summary': { total_accounts: 1, error_accounts: 0 },
      '/api/v1/auth/me': { id: account.id, email: 'qa@example.test', full_name: 'QA', is_active: true },
      '/api/v1/auth/organization': { id: account.id, name: 'QA', role: 'admin', timezone: 'Europe/Rome' },
    }
    await route.fulfill({ json: responses[path] ?? [] })
  })
  await page.goto('/accounts')
  await expect(page.getByText('Sincronizzato con avvisi', { exact: true })).toBeVisible()
  await expect(page.getByText('Collegato completo', { exact: true }).locator('..')).toContainText('1')
})
