import { expect, test } from '@playwright/test'

test('Inventory preserves unknown on-hand quantities, known inbound stock and explicit zeroes', async ({ page }) => {
  const accountId = '10000000-0000-4000-8000-000000000001'
  const secondId = '10000000-0000-4000-8000-000000000002'
  const sellerId = '10000000-0000-4000-8000-000000000003'
  const base = { snapshot_date: '2026-12-05', asin: 'B000TEST01', sku: null, fnsku: null,
    afn_reserved_quantity: 0, afn_total_quantity: null, mfn_fulfillable_quantity: null, afn_inbound_shipped_quantity: null }
  const rows = [
    { ...base, id: 1, account_id: accountId, title: 'Unknown stock', afn_fulfillable_quantity: null, afn_inbound_working_quantity: 12 },
    { ...base, id: 2, account_id: secondId, title: 'Reported zero', afn_fulfillable_quantity: 0, afn_inbound_working_quantity: null },
    { ...base, id: 3, account_id: sellerId, title: 'Seller inventory', afn_fulfillable_quantity: 8, mfn_fulfillable_quantity: 5,
      afn_inbound_working_quantity: 2, afn_inbound_shipped_quantity: 4 },
    { ...base, asin: 'B000TEST02', id: 4, account_id: accountId, title: 'Legacy inventory',
      afn_fulfillable_quantity: null, afn_inbound_working_quantity: 8, unverified_fields: ['afn_fulfillable_quantity'] },
  ]
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url())
    let json: unknown = []
    if (url.pathname.endsWith('/auth/me')) json = { id: accountId, email: 'qa@example.test', is_active: true }
    if (url.pathname.endsWith('/auth/organization')) json = { id: secondId, role: 'admin', name: 'Test' }
    if (url.pathname.endsWith('/accounts')) json = [accountId, secondId, sellerId].map((id, i) => ({
      id, account_name: ['Vendor ES', 'Vendor IT', 'Seller IT'][i], marketplace_country: i ? 'IT' : 'ES',
      account_type: id === sellerId ? 'seller' : 'vendor', is_active: true,
    }))
    if (url.pathname.endsWith('/reports/inventory')) json = url.searchParams.get('low_stock_only') ? [rows[1]] : rows
    await route.fulfill({ json })
  })
  await page.goto('/performance?tab=inventory')
  const unknown = page.getByRole('row', { name: /Unknown stock/ })
  const zero = page.getByRole('row', { name: /Reported zero/ })
  await expect(unknown).toContainText('n/d')
  await expect(unknown).toContainText('12')
  await expect(zero.getByRole('cell').nth(-2)).toHaveText('0')
  await expect(zero.getByRole('cell').last()).toHaveText('n/d')
  await expect(unknown).toContainText('Vendor ES')
  await expect(zero).toContainText('Vendor IT')
  const seller = page.getByRole('row', { name: /Seller inventory/ })
  await expect(seller.getByRole('cell').nth(-2)).toHaveText('13')
  await expect(seller.getByRole('cell').last()).toHaveText('6')
  const legacy = page.getByRole('row', { name: /Legacy inventory/ })
  await expect(legacy.getByRole('cell').nth(-2)).toHaveText('Non verificato')
  await expect(legacy.getByRole('cell').last()).toHaveText('8')
  await page.getByRole('switch', { name: 'Solo scorte basse' }).click()
  await expect(unknown).toHaveCount(0)
  await expect(seller).toHaveCount(0)
  await expect(zero.getByRole('cell').nth(-2)).toHaveText('0')
})
