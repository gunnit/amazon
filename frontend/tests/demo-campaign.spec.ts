import { expect, test } from '@playwright/test'

test('demo campaign terms and targets reconcile for every category without Amazon requests', async ({ page }) => {
  const calls: string[] = []
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'demo-test')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'it' }, version: 0 }))
  })
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/auth/me') return route.fulfill({ json: { id: 'tester', email: 'qa@example.test' } })
    if (path === '/api/v1/auth/organization') return route.fulfill({ json: { id: 'org', my_role: 'admin' } })
    calls.push(path)
    return route.fulfill({ json: [] })
  })
  await page.goto('/performance?demo=1')
  await page.getByText('Parole chiave e termini di ricerca', { exact: true }).click()
  const campaign = page.locator('details').filter({ hasText: 'Sponsored Products' })
  for (const [category, size, spend, sales] of [
    ['Tutte', 8, 504545, 2429360], ['Biberon', 3, 286980, 1404750],
    ['Tazze', 2, 107150, 489450], ['Accessori', 3, 110415, 535160],
  ] as const) {
    await page.getByRole('button', { name: category, exact: true }).click()
    for (const [name, count] of [['Parole chiave', size], ['Termini di ricerca', size * 2]] as const) {
      await campaign.getByRole('tab', { name }).click()
      const table = campaign.getByRole('table', { name })
      await expect(table.locator('tbody tr')).toHaveCount(count)
      for (const [index, value] of [[3, spend], [4, sales]]) {
        const parse = (text: string) => Number(text.replace(/\D/g, ''))
        const cells = await table.locator('tbody td:nth-child(' + index + ')').allTextContents()
        expect(cells.reduce((sum, cell) => sum + parse(cell), 0)).toBe(value)
        expect(parse(await table.locator('tfoot td:nth-child(' + index + ')').innerText())).toBe(value)
      }
    }
  }
  await expect(campaign.getByRole('rowheader', { name: /sterilizzatore da viaggio compatto/ })).toBeVisible()
  expect(calls).toEqual([])
})
