import { expect, test } from '@playwright/test'

for (const status of ['completed', 'completed_with_limitations']) {
  test(`a ${status} deck stays downloadable during its separate rerun`, async ({ page }) => {
    const original = {
      id: 'previous', brand_name: 'Previous Brand', mode: 'internal', status,
      progress_step: 'Completed', market_type: 'brand', progress_pct: 100,
      source_files: [], source_years: [], created_at: '2026-12-10T09:00:00Z',
      completed_at: '2026-12-10T09:05:00Z', download_ready: true,
    }
    const queued = {
      ...original, id: 'next', status: 'pending', progress_step: 'Queued', progress_pct: 0,
      download_ready: false, completed_at: null, created_at: '2026-12-11T09:00:00Z',
    }
    const starts: string[] = []
    await page.addInitScript(() => { localStorage.setItem('access_token', 'local-test-token') })
    await page.route('**/api/v1/**', async route => {
      const path = new URL(route.request().url()).pathname
      if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: 'admin', email: 'qa@example.test' } })
      if (path.endsWith('/auth/organization')) return route.fulfill({ json: { id: 'org', my_role: 'admin' } })
      if (path.endsWith('/brand-analysis')) return route.fulfill({ json: starts.length ? [queued, original] : [original] })
      if (path.endsWith('/previous')) return route.fulfill({ json: original })
      if (path.endsWith('/next')) return route.fulfill({ json: queued })
      if (path.endsWith('/start')) {
        starts.push(path)
        return route.fulfill({ json: queued })
      }
      if (path.endsWith('/previous/download')) return route.fulfill({ body: 'previous deck' })
      return route.fulfill({ json: [] })
    })
    await page.goto('/brand-analysis')
    const historyDownload = page.getByRole('button', { name: 'Scarica il deck di Previous Brand' })
    await expect(historyDownload).toContainText('PPTX')
    const originalRow = page.getByRole('row').filter({ has: historyDownload })
    await originalRow.getByText('Previous Brand', { exact: true }).click({ timeout: 5000 })
    const rerun = page.getByRole('button', { name: 'Riesegui', exact: true })
    await expect(page.getByText(/crea un report separato/)).toBeVisible()
    await rerun.dblclick()
    const start = page.getByRole('button', { name: 'Avvia elaborazione', exact: true })
    await expect(start).toBeDisabled()
    const downloading = page.waitForEvent('download')
    await historyDownload.click()
    expect((await downloading).suggestedFilename()).toBe('Previous Brand_brand_analysis.pptx')
    await expect(start).toBeDisabled()
    await originalRow.getByText('Previous Brand', { exact: true }).click({ timeout: 5000 })
    await expect(rerun).toBeDisabled()
    expect(starts).toEqual(['/api/v1/brand-analysis/previous/start'])
  })
}
