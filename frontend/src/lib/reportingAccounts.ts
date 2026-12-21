import type { AmazonAccount } from '@/types'

// These groups are display options only. Queries, links, and persisted filters
// must always contain the original account IDs, including for a single country.
export interface ReportingAccount {
  name: string
  profiles: AmazonAccount[]
}

export function reportingAccounts(accounts: AmazonAccount[]): ReportingAccount[] {
  const separate = (account: AmazonAccount) => ({ name: account.account_name, profiles: [account] })
  // The server marks one verified group for this organization. Identical
  // profile names in a different organization never opt it in.
  const profiles = accounts.filter(account => account.reporting_group)
  const name = profiles[0]?.reporting_group
  if (!name || profiles.length < 2 ||
    profiles.some(p => p.reporting_group !== name || p.organization_id !== profiles[0].organization_id ||
      !p.is_active || p.account_type !== 'vendor') ||
    new Set(profiles.map(p => p.marketplace_country)).size !== profiles.length ||
    new Set(profiles.map(p => p.id)).size !== profiles.length
  ) return accounts.map(separate)

  const first = profiles[0]
  return accounts.filter(account => !account.reporting_group || account === first)
    .map(account => account === first ? { name, profiles } : separate(account))
}

export function selectedProfiles(option: ReportingAccount, ids: string[]) {
  return option.profiles.filter(profile => ids.includes(profile.id))
}

/** Replace just this customer's selection, preserving other checked accounts. */
export function withProfiles(option: ReportingAccount, ids: string[], next: AmazonAccount[]) {
  const others = ids.filter(id => !option.profiles.some(profile => profile.id === id))
  return [...others, ...next.map(profile => profile.id)]
}
