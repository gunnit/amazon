import type { AccountType } from '@/types'

// Vendor Central reports monthly, Seller Central daily. A view that mixes both
// has to plot each series on its own cadence, so the UI resolves the natural
// granularity of the in-scope accounts and adapts charts and the group-by.
export type Granularity = 'daily' | 'monthly' | 'mixed' | 'unknown'

export function granularityForAccountTypes(
  accountTypes: Iterable<AccountType>
): Granularity {
  let hasSeller = false
  let hasVendor = false
  for (const type of accountTypes) {
    if (type === 'vendor') hasVendor = true
    else if (type === 'seller') hasSeller = true
  }

  if (hasSeller && hasVendor) return 'mixed'
  if (hasVendor) return 'monthly'
  if (hasSeller) return 'daily'
  return 'unknown'
}

interface AccountLike {
  id: string
  account_type: AccountType
}

// Format a period bucket for tables/axes. Monthly buckets (vendor cadence) show
// month/year so a row dated the 1st isn't misread as a single day's sales.
export function formatPeriodLabel(
  value: string,
  groupBy: 'day' | 'week' | 'month',
  language: 'en' | 'it'
): string {
  const locale = language === 'it' ? 'it-IT' : 'en-US'
  const date = new Date(`${value}T00:00:00`)
  if (groupBy === 'month') {
    return date.toLocaleDateString(locale, { month: 'short', year: 'numeric' })
  }
  const label = date.toLocaleDateString(locale, { day: 'numeric', month: 'short', year: 'numeric' })
  if (groupBy === 'week') return language === 'it' ? `Settimana del ${label}` : `Week of ${label}`
  return label
}

// The API returns one bucket start per period. Preserve spacing and gaps on the chart.
export function fillPeriodGaps<T extends { date: string }>(
  rows: T[],
  period: 'day' | 'week' | 'month',
  makeMissing: (date: string) => T
): T[] {
  if (rows.length === 0) return rows
  const byDate = new Map(rows.map((row) => [row.date, row]))
  const dates = [...byDate.keys()].sort()
  const cursor = new Date(dates[0] + 'T00:00:00Z')
  const end = new Date(dates[dates.length - 1] + 'T00:00:00Z')
  const out: T[] = []
  while (cursor <= end) {
    const key = cursor.toISOString().slice(0, 10)
    out.push(byDate.get(key) ?? makeMissing(key))
    if (period === 'month') cursor.setUTCMonth(cursor.getUTCMonth() + 1)
    else cursor.setUTCDate(cursor.getUTCDate() + (period === 'week' ? 7 : 1))
  }
  return out
}

// Resolve granularity from the full account list and the selected ids. An empty
// selection means "all accounts", matching how the analytics filters behave.
export function granularityForSelection(
  accounts: AccountLike[] | undefined,
  selectedAccountIds: string[]
): Granularity {
  if (!accounts || accounts.length === 0) return 'unknown'
  const inScope =
    selectedAccountIds.length === 0
      ? accounts
      : accounts.filter((account) => selectedAccountIds.includes(account.id))
  return granularityForAccountTypes(inScope.map((account) => account.account_type))
}
