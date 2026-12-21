import { useQuery, useQueryClient } from '@tanstack/react-query'
import { analyticsApi } from '@/services/api'
import type { PaginatedProductPerformance } from '@/types'

// Each Amazon request covers one page. Hide any collisions discovered when
// subsequent pages are checked, retaining the raw observations in the cache.
function uniqueListingCodes(codes: Record<string, string | null>) {
  const counts = new Map<string, number>()
  for (const code of Object.values(codes)) {
    if (code) counts.set(code.toUpperCase(), (counts.get(code.toUpperCase()) ?? 0) + 1)
  }
  return Object.fromEntries(Object.entries(codes).map(([asin, code]) =>
    [asin, code && counts.get(code.toUpperCase()) === 1 ? code : null] as const
  ))
}

// Share only the selected account's explicit lookups with the product view.
export function useVendorProductCodes(accountIds: string[], data?: PaginatedProductPerformance) {
  const items = data?.items ?? []
  const listingsEligible = accountIds.length === 1 && data?.vendor_listings_available
  const candidates = items.filter(item => !item.sku || item.historical_sku).map(item => item.asin)
  // Keep results across pages and searches in the same account. This disabled
  // query only runs on a click, never during automatic dashboard refreshes.
  const client = useQueryClient()
  const listingKey = ['vendor-listing-identifiers', accountIds[0]]
  const listings = useQuery({
    queryKey: listingKey,
    select: uniqueListingCodes,
    queryFn: async () => {
      const previous = client.getQueryData<Record<string, string | null>>(listingKey) ?? {}
      const asins = candidates.filter(asin => !(asin in previous))
      if (!asins.length) return previous
      const { identifiers } = await analyticsApi.getVendorListingIdentifiers(accountIds[0], asins)
      const result = { ...previous }
      for (const asin of asins) result[asin] = identifiers[asin] ?? null
      return result
    },
    enabled: false,
    retry: false,
  })
  const listingCodes = listingsEligible ? listings.data ?? {} : {}
  const pendingListings = candidates.some(asin => !(asin in listingCodes))
  const poEligible = accountIds.length === 1 && data?.vendor_po_available
  const po = useQuery({
    queryKey: ['vendor-po-identifiers', accountIds[0]],
    queryFn: () => analyticsApi.getVendorPoIdentifiers(accountIds[0]),
    enabled: false,
    retry: false,
    staleTime: Infinity,
  })
  const poData = poEligible ? po.data : undefined
  return { candidates, listingsEligible, listings, listingCodes, pendingListings, poEligible, po, poData }
}
