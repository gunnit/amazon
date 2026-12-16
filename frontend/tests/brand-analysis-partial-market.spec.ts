import { expect, test } from '@playwright/test'

for (const scope of ['market', 'brand']) {
  test(`partial MT360 ${scope} reports show market coverage and a downloadable deck without aggregate KPIs`, async ({ page }) => {
    const english = scope === 'brand'
    const job = {
      id: 'report', brand_name: 'Sample Market', mode: 'helium10_mt360', market_type: 'brand',
      status: 'completed_with_limitations', progress_pct: 100, source_files: [], source_years: [],
      created_at: '2026-12-10T09:00:00Z', completed_at: '2026-12-10T09:05:00Z',
      download_ready: true, artifact_filename: 'partial.pptx',
      metrics: {
        prospect: { source: { scope, marketplace: 'IT' } },
        partial_market: {
          2024: { received: 24, expected: 24, matched: scope === 'brand' ? 2 : 24, products: [] },
          2025: { received: 26, expected: 27, matched: scope === 'brand' ? 3 : 26, products: [] },
        },
      },
    }
    await page.addInitScript(language => {
      localStorage.setItem('access_token', 'local-test-token')
      localStorage.setItem('language-storage', JSON.stringify({ state: { language }, version: 0 }))
    }, english ? 'en' : 'it')
    await page.route('**/api/v1/**', async route => {
      const path = new URL(route.request().url()).pathname
      if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: 'admin', email: 'qa@example.test' } })
      if (path.endsWith('/auth/organization')) return route.fulfill({ json: { id: 'org', my_role: 'admin' } })
      if (path.endsWith('/brand-analysis')) return route.fulfill({ json: [job] })
      if (path.endsWith('/report')) return route.fulfill({ json: job })
      if (path.endsWith('/report/download')) return route.fulfill({ body: 'partial deck' })
      return route.fulfill({ json: [] })
    })
    await page.goto('/brand-analysis')
    await page.getByRole('row').getByText(job.brand_name, { exact: true }).click()
    const warning = page.getByRole('alert').filter({ hasText: /Partial Helium 10 report|Report parziale di Helium 10/ })
    await expect(warning).toContainText(english ? 'market shares' : 'quote di mercato')
    const rows = warning.getByRole('listitem')
    await expect(rows.first()).toContainText(english ? /2024.*24 of 24/ : /2024.*24 su 24/)
    await expect(rows.last()).toContainText(english ? /2025.*26 of 27.*including 3/ : /2025.*26 su 27 prodotti del mercato$/)
    await expect(page.getByText(/Fatturato 2025|Revenue 2025|Anteprima metriche|Metrics preview/)).toHaveCount(0)
    const download = page.waitForEvent('download')
    await page.getByRole('button', { name: english ? 'Download PPTX' : 'Scarica PPTX', exact: true }).last().click()
    expect((await download).suggestedFilename()).toBe(job.artifact_filename)
  })
}
