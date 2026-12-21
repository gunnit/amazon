import { expect, test } from '@playwright/test'

test('actions fit on screen, stock rules show their age and each status has its own empty state', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-21T12:00:00Z'))
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url())
    const path = url.pathname.slice('/api/v1/'.length)
    if (path === 'auth/me') return route.fulfill({ json: { id: 'user', email: 'qa@example.test' } })
    if (path === 'auth/organization') return route.fulfill({ json: { id: 'org', name: 'Test', my_role: 'admin' } })
    if (path === 'recommendations' && url.searchParams.get('status') === 'pending') {
      return route.fulfill({ json: [{
        id: 'one', category: 'inventory', status: 'pending', priority: 'high', confidence: 'high',
        title: 'Controlla la disponibilità', rationale: 'Poche unità', generated_at: '2026-11-21T12:00:00Z',
        generated_by: 'weekly_inventory_rule',
      }] })
    }
    return route.fulfill({ json: [] })
  })
  await page.goto('/recommendations')
  await expect(page.getByText(/Regola settimanale sulle scorte/)).toBeVisible()
  await expect(page.getByText(/Generata 30 giorni fa/)).toBeVisible()
  for (const width of [1440, 1024, 375]) {
    await page.setViewportSize({ width, height: 900 })
    for (const name of ['Genera adesso', 'Esporta report']) {
      await expect(page.getByRole('button', { name })).toBeInViewport({ ratio: 1 })
    }
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  }
  await page.getByRole('tab', { name: 'Implementate' }).click()
  await expect(page.getByText('Nessuna raccomandazione implementata.')).toBeVisible()
  await page.getByRole('tab', { name: 'Scartate' }).click()
  await expect(page.getByText('Nessuna raccomandazione scartata.')).toBeVisible()
})
