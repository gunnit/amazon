import type { Forecast } from '@/types'

export function validOptionalAsin(text: string) {
  return !text.trim() || /^[a-z0-9]{10}$/i.test(text.trim())
}

export function forecastWindow(forecast: Forecast, today: string) {
  const points = [...forecast.predictions].sort((a, b) => a.date.localeCompare(b.date))
  const monthly = forecast.model_used === 'monthly' || (points.length >= 2 &&
    Date.parse(points[1].date) - Date.parse(points[0].date) >= 20 * 86_400_000)
  const generated = forecast.generated_at.slice(0, 10)
  const cutoff = generated > today ? generated : today
  // Monthly values cover the entire named month. Daily totals begin tomorrow.
  const included = (date: string) => monthly ? date.slice(0, 7) >= cutoff.slice(0, 7) : date > cutoff
  const remaining = points.filter(p => included(p.date))
  const expired = !remaining.length
  const displayed = expired ? points : remaining
  const dateLabel = (date: string) => monthly ? date.slice(0, 7) : date
  return {
    monthly, points, included, expired,
    first: displayed.length ? dateLabel(displayed[0].date) : '',
    last: displayed.length ? dateLabel(displayed[displayed.length - 1].date) : '',
    total: displayed.length ? displayed.reduce((sum, p) => sum + p.predicted_value, 0) : null,
  }
}

export function forecastChart(forecast: Forecast) {
  const actual = new Map((forecast.historical_data ?? []).map(p => [p.date, p.value]))
  const projected = new Map(forecast.predictions.map(p => [p.date, p]))
  const dates = new Set([...actual.keys(), ...projected.keys()])
  return [...dates].sort().map(date => {
    const point = projected.get(date)
    return {
      date,
      historical_value: actual.get(date) ?? null,
      predicted_value: point?.predicted_value ?? null,
      ci_base: point?.lower_bound ?? null,
      ci_range: point ? point.upper_bound - point.lower_bound : null,
    }
  })
}
