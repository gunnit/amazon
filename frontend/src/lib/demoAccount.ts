import type { AmazonAccount } from '@/types'

// This virtual account is available only through the presentation routes.
// Never add it to the shared account cache or to a request to the API.
export const DEMO_ID = 'demo-test'
export const DEMO_BRAND = 'Nuvella'
export const DEMO_ASIN = 'B0DEMO0101'
export const DEMO_PRODUCT = 'Nuvella · Biberon anticolica 260 ml'
export const DEMO_ACCOUNT: AmazonAccount = {
  id: DEMO_ID, organization_id: DEMO_ID, account_name: 'Demo Test · Nuvella',
  account_type: 'vendor', marketplace_country: 'IT', marketplace_id: 'APJ6JRA9NG5V4',
  is_active: true, advertising_profile_id: null, has_refresh_token: false,
  has_advertising_refresh_token: false, sync_status: 'pending', sync_error_message: null,
  last_sync_at: null, created_at: '2026-11-01T00:00:00Z', updated_at: '2026-11-30T23:59:59Z',
}

export const demoPaths = ['/performance', '/catalog', '/brand-analysis', '/market-research']
export function demoDestination(state: unknown) {
  const path = (state as { demo?: unknown } | null)?.demo
  return typeof path === 'string' && demoPaths.includes(path) ? path + '?demo=1' : '/'
}

export function isDemoRoute({ pathname, search }: { pathname: string; search: string }) {
  return demoPaths.includes(pathname) && new URLSearchParams(search).get('demo') === '1'
}
