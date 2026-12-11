import { expect, test } from '@playwright/test'

const outcomes = [
  { coverage: 'none', total_returns: null, sources: [], missing_marketplaces: ['FR'], label: 'n/d' },
  { coverage: 'partial', total_returns: 74, sources: ['unknown'], missing_marketplaces: ['DE', 'FR'], label: '74' },
  { coverage: 'full', total_returns: 0, sources: ['vendor_sourcing'], missing_marketplaces: [], label: '0' },
]

for (const outcome of outcomes) {
  test(`Returns displays a ${outcome.coverage} reporting window`, async ({ page }) => {
    const accountId = '10000000-0000-4000-8000-000000000001'
    await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
    await page.route('**/api/v1/**', async (route) => {
      const { pathname } = new URL(route.request().url())
      let json: unknown = []
      if (pathname.endsWith('/auth/me')) json = { id: accountId, email: 'qa@example.test', is_active: true }
      if (pathname.endsWith('/auth/organization')) json = { id: accountId, name: 'Test', role: 'admin' }
      if (pathname.endsWith('/accounts')) json = [{
        id: accountId, account_name: 'Vendor', account_type: 'vendor', marketplace_country: 'FR', is_active: true,
      }]
      if (pathname.endsWith('/analytics/returns')) json = {
        summary: { ...outcome, denominator_sources: ['vendor_shipped'], return_rate: null,
          return_rate_available: false, top_reason: null, unique_asins: 0 },
        return_rate_over_time: [], reason_breakdown: [], top_asins_by_returns: [], top_asins_by_return_rate: [],
      }
      await route.fulfill({ json })
    })
    await page.goto('/performance?tab=returns')
    await expect(page.getByText('Unità rese registrate', { exact: true }).locator('..')).toContainText(outcome.label)
    if (outcome.missing_marketplaces.length) {
      await expect(page.getByText(`Dati sui resi mancanti per ${outcome.missing_marketplaces.join(', ')}.`)).toBeVisible()
    }
    if (outcome.coverage === 'partial') {
      await expect(page.getByText(/Il subtotale comprende/)).toBeVisible()
      await expect(page.getByText(/vista storica non verificata/)).toBeVisible()
    }
    if (outcome.coverage === 'full') {
      await expect(page.getByText(/Vendor.*Approvvigionamento/)).toBeVisible()
    }
  })
}
