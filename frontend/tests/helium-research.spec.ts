import { expect, test } from '@playwright/test'

test('Helium research is manual, independent of an Amazon account and resets results when filters change', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('access_token', 'local-test-token'))
  const requests: Record<string, unknown>[] = []
  const id = '10000000-0000-4000-8000-000000000001'
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { id, email: 'qa@example.test' } })
    if (path.endsWith('/auth/organization')) return route.fulfill({ json: { id, my_role: 'admin', name: 'QA' } })
    if (path.endsWith('/helium10/markets')) return route.fulfill({ json: { markets: [], connected: true, error: null } })
    if (path.endsWith('/helium10/research')) {
      const body = route.request().postDataJSON()
      requests.push(body)
      return route.fulfill({ json: {
        ...body, observed_at: '2026-12-14T12:00:00Z', partial: true, total: 14, score: null,
        rows: [{ keyword: '=testing', search_volume: 0, organic_rank: 2 }],
      } })
    }
    return route.fulfill({ json: [] })
  })
  await page.goto('/brand-analysis')
  await page.getByRole('button', { name: 'Crea da Helium 10' }).click()
  const run = page.getByRole('button', { name: 'Cerca su Helium 10' })
  await expect(run).toBeDisabled()
  await page.getByPlaceholder('10 caratteri').fill('B07DYJJ3TK')
  expect(requests.length).toBe(0)
  await run.click()
  await expect(page.getByText('=testing')).toBeVisible()
  expect(requests).toEqual([{ mode: 'reverse', market: 'IT', query: 'B07DYJJ3TK' }])
  await expect(page.getByText(/campione parziale/)).toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Scarica CSV' }).click()
  const stream = await (await download).createReadStream()
  let content = ''
  for await (const chunk of stream) content += chunk.toString()
  expect(content).toContain("'=testing")
  await page.getByRole('combobox', { name: 'Funzione' }).selectOption('products')
  await expect(page.getByText('=testing')).toHaveCount(0)
  await page.getByPlaceholder('Es. riso').fill('riso')
  await page.getByLabel('Recensioni max.').fill('0')
  await run.click()
  await expect.poll(() => requests.length).toBe(2)
  expect(requests[1]).toEqual({ mode: 'products', market: 'IT', query: 'riso', max_reviews: 0 })
})
