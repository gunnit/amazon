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
    await expect(page.getByText('Tasso di reso', { exact: true })).toHaveCount(0)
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

for (const verified of [false, true]) {
  test(`Seller return reports show ${verified ? 'a verified zero rate' : 'one verified channel without an overall rate'}`, async ({ page }) => {
    const id = '10000000-0000-4000-8000-000000000002'
    await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
    await page.route('**/api/v1/**', async route => {
      const { pathname } = new URL(route.request().url())
      let json: unknown = []
      if (pathname.endsWith('/auth/me')) json = { id, email: 'qa@example.test', is_active: true }
      if (pathname.endsWith('/auth/organization')) json = { id, name: 'Test', role: 'admin' }
      if (pathname.endsWith('/accounts')) json = [{
        id, account_name: 'Seller', account_type: 'seller', marketplace_country: 'IT', is_active: true,
      }]
      if (pathname.endsWith('/analytics/returns')) json = {
        summary: {
          coverage: verified ? 'full' : 'none',
          total_returns: verified ? 0 : null, total_ordered_units: 50,
          missing_marketplaces: verified ? [] : ['IT'], sources: verified ? ['seller_returns'] : [],
          seller_report_days: { expected: 30, mfn: 30, fba: verified ? 30 : 0, both: verified ? 30 : 0 },
          denominator_sources: ['seller_sales'], return_rate: verified ? 0 : null,
          return_rate_available: verified, top_reason: null, unique_asins: 0,
        },
        return_rate_over_time: [], reason_breakdown: [], top_asins_by_returns: [], top_asins_by_return_rate: [],
      }
      await route.fulfill({ json })
    })
    await page.goto('/performance?tab=returns')
    const total = page.getByText('Unità rese registrate', { exact: true }).locator('..')
    const rate = page.getByText('Tasso di reso', { exact: true })
    if (verified) {
      await expect(total.getByText('0', { exact: true })).toBeVisible()
      await expect(rate.locator('..')).toContainText(/0.*%/)
      await expect(page.getByText(/Mancano alcuni report/)).toHaveCount(0)
    } else {
      await expect(total.getByText('n/d', { exact: true })).toBeVisible()
      await expect(page.getByText(/Mancano alcuni report/)).toBeVisible()
      await expect(page.getByText(/\(FBA\) 0\/30.*\(MFN\) 30\/30.*Entrambi i canali 0\/30/)).toBeVisible()
      await expect(page.getByText('Totale resi da verificare per IT.')).toBeVisible()
      await expect(rate).toHaveCount(0)
    }
  })
}
