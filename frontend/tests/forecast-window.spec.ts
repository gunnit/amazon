import { expect, test } from '@playwright/test'
import type { Forecast } from '../src/types'
import { forecastChart, forecastWindow } from '../src/lib/forecastWindow'

const account = '10000000-0000-4000-8000-000000000001'
const asin = 'B0DEMO1234'
const prediction = (date: string, value: number) => ({
  date, predicted_value: value, lower_bound: value - 10, upper_bound: value + 10,
})
const daily: Forecast = {
  id: 'daily', account_id: account, asin: null, forecast_type: 'sales', model_used: 'simple',
  generated_at: '2026-12-20T11:00:00Z', horizon_days: 4, confidence_interval: 0.95,
  predictions: [
    prediction('2026-12-23', 27), prediction('2026-12-19', 2625),
    prediction('2026-12-21', 1050), prediction('2026-12-22', 33),
  ],
  historical_data: [{ date: '2026-12-19', value: 1700 }], mape: null, rmse: null,
}
const monthly: Forecast = {
  ...daily, id: 'monthly', asin, model_used: 'monthly',
  generated_at: '2026-06-19T11:00:00Z', horizon_days: 60,
  predictions: [prediction('2026-07-01', 120), prediction('2026-08-01', 150)],
  historical_data: [{ date: '2026-06-01', value: 147 }, { date: '2026-12-01', value: 125 }],
}

test('forecast dates stay in order and exclude elapsed days from totals', () => {
  expect(forecastWindow(daily, '2026-12-21')).toMatchObject({
    total: 60, first: '2026-12-22', last: '2026-12-23', expired: false,
  })
  expect(forecastWindow(monthly, '2026-12-21')).toMatchObject({
    monthly: true, total: 270, first: '2026-07', last: '2026-08', expired: true,
  })
  expect(forecastChart(monthly).map(p => p.date)).toEqual([
    '2026-06-01', '2026-07-01', '2026-08-01', '2026-12-01',
  ])
  const points = forecastChart(daily)
  expect(points[0]).toMatchObject({ historical_value: 1700, predicted_value: 2625 })
  expect(points[1].historical_value).toBeNull()
})

test('forecast page validates pasted ASINs and opens expired seller forecasts by keyboard', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-21T12:00:00Z'))
  await page.addInitScript(id => {
    localStorage.setItem('access_token', 'fixture-token')
    localStorage.setItem('language-storage', JSON.stringify({ state: { language: 'it' }, version: 0 }))
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { accountIds: [id] }, version: 0 }))
  }, account)
  const writes: string[] = []
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (!['127.0.0.1', 'localhost'].includes(url.hostname)) return route.abort()
    if (!url.pathname.startsWith('/api/')) return route.continue()
    if (route.request().method() !== 'GET') writes.push(url.pathname)
    switch (url.pathname) {
      case '/api/v1/auth/me':
        return route.fulfill({ json: { id: account, email: 'qa@example.test', full_name: 'QA', is_active: true } })
      case '/api/v1/auth/organization':
        return route.fulfill({ json: { id: account, name: 'QA', timezone: 'Europe/Rome', role: 'admin' } })
      case '/api/v1/accounts':
        return route.fulfill({ json: [{
          id: account, account_name: 'Demo', account_type: 'seller', marketplace_country: 'IT', is_active: true,
        }] })
      case '/api/v1/forecasts':
        return route.fulfill({ json: [daily, monthly] })
      case '/api/v1/forecasts/available-products':
        return route.fulfill({ json: [{ asin, title: 'Demo product', history_days: 22, last_sale_date: '2026-12-19' }] })
      default:
        return route.fulfill({ json: [] })
    }
  })
  await page.goto('/forecasts')
  const input = page.locator('#forecast-asin-paste')
  const generate = page.getByRole('button', { name: 'Genera previsione', exact: true })
  await expect(input).toBeEnabled()
  await input.fill('ABC')
  await expect(input).toHaveAttribute('aria-invalid', 'true')
  await expect(page.locator('#forecast-asin-help')).toContainText('10 caratteri')
  await expect(generate).toBeDisabled()
  await input.fill(asin)
  await expect(generate).toBeEnabled()
  await expect(page.getByText(/2026-12-22 – 2026-12-23/).first()).toBeVisible()
  const ticks = page.locator('.recharts-yAxis .recharts-cartesian-axis-tick-value')
  await expect(ticks.first()).toBeVisible()
  const values = await ticks.allTextContents()
  expect(values.length).toBeGreaterThan(1)
  expect(new Set(values).size).toEqual(values.length)
  const row = page.getByRole('button', { name: /B0DEMO1234/ })
  await row.focus()
  await row.press('Enter')
  await expect(page.locator('#forecast-detail')).toBeFocused()
  await expect(page.locator('#forecast-detail')).toContainText(asin)
  await expect(page.getByText('Demo · Seller')).toBeVisible()
  await expect(page.getByText('Cadenza mensile')).toBeVisible()
  await expect(page.getByText('Totale originale (scaduto)')).toBeVisible()
  await expect(page.getByText('Periodo originale 2026-07-01 – 2026-08-01')).toBeVisible()
  await page.getByRole('button', { name: 'Mostra previsioni' }).click()
  await expect(page.getByText('Trascorso', { exact: true })).toHaveCount(2)
  expect(writes).toEqual([])
})
