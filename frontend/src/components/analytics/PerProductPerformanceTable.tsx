import { useEffect, useState } from 'react'
import { QueryError } from '@/components/QueryError'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Loader2, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { analyticsApi } from '@/services/api'
import { SellerReportCoverage } from './SellerReportCoverage'
import { formatCurrency } from '@/lib/utils'
import { productAdRatio } from '@/lib/adMetrics'
import { useTranslation } from '@/i18n'
import type { PerProductSortKey } from '@/types'

interface Props {
  dateRange: { start: string; end: string }
  accountIds: string[]
  enabled: boolean
}

const PAGE_SIZES = [25, 50, 100, 200]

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

export function PerProductPerformanceTable({ dateRange, accountIds, enabled }: Props) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [offset, setOffset] = useState(0)
  const [limit, setLimit] = useState(50)
  const [sortBy, setSortBy] = useState<PerProductSortKey>('revenue')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const [searchInput, setSearchInput] = useState('')
  const [search, setSearch] = useState('')

  const query = useQuery({
    queryKey: [
      'per-product-performance',
      dateRange,
      accountIds,
      offset,
      limit,
      sortBy,
      sortDir,
      search,
    ],
    queryFn: () =>
      analyticsApi.getPerProductPerformance({
        start_date: dateRange.start,
        end_date: dateRange.end,
        account_ids: accountIds.length > 0 ? accountIds : undefined,
        offset,
        limit,
        sort_by: sortBy,
        sort_dir: sortDir,
        search: search || undefined,
      }),
    enabled,
  })

  const items = query.data?.items ?? []
  const listingsEligible = accountIds.length === 1 && query.data?.vendor_listings_available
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
  const missingSku = items.some(item => !item.sku && !listingCodes[item.asin])
  const poEligible = accountIds.length === 1 && query.data?.vendor_po_available
  const po = useQuery({
    queryKey: ['vendor-po-identifiers', accountIds[0]],
    queryFn: () => analyticsApi.getVendorPoIdentifiers(accountIds[0]),
    enabled: false,
    retry: false,
    staleTime: Infinity,
  })
  const poData = poEligible ? po.data : undefined
  const applySearch = () => {
    const term = searchInput.trim()
    const live = Object.entries(listingCodes).filter(([, sku]) => sku?.toUpperCase() === term.toUpperCase())
    const historical = Object.entries(poData?.identifiers ?? {}).find(([, sku]) => sku.toUpperCase() === term.toUpperCase())
    setSearch(live.length === 1 ? live[0][0] : historical?.[0] ?? term)
    setOffset(0)
  }
  const currency = query.data?.currency
  const money = (value: string | number | null | undefined) =>
    value != null && currency ? formatCurrency(Number(value), currency) : '—'
  const total = query.data?.total ?? 0
  const catalogTotal = query.data?.catalog_total ?? 0
  const showEstimates = Boolean(query.data?.exact_seller_accounts || query.data?.reported_seller_days)
  const showOrders = items.some((item) => item.total_orders != null)
  const showBsr = items.some((item) => item.current_bsr != null)
  const showRating = items.some((item) => item.rating != null)
  const showBuyBox = items.some((item) => item.buy_box_owned != null)
  const showMargin = items.some((item) => item.net_margin_pct != null || item.estimated_fees != null)
  const columnCount = 10 + [showOrders, showBsr, showRating, showBuyBox, showMargin].filter(Boolean).length
  const page = Math.floor(offset / limit) + 1
  const lastPage = total === 0 ? 1 : Math.ceil(total / limit)

  useEffect(() => {
    if (query.isSuccess && page > lastPage) setOffset((lastPage - 1) * limit)
  }, [query.isSuccess, page, lastPage, limit])

  const toggleSort = (key: PerProductSortKey) => {
    if (sortBy === key) {
      setSortDir((d) => (d === 'desc' ? 'asc' : 'desc'))
    } else {
      setSortBy(key)
      setSortDir(key === 'acos' ? 'asc' : 'desc')
    }
    setOffset(0)
  }

  const sortIcon = (key: PerProductSortKey) =>
    sortBy === key ? (
      sortDir === 'desc' ? (
        <ArrowDown className="ml-1 inline h-3 w-3" />
      ) : (
        <ArrowUp className="ml-1 inline h-3 w-3" />
      )
    ) : null

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t('analytics.perProduct.title')}</CardTitle>
        <CardDescription>{t('analytics.perProduct.desc')}</CardDescription>
        <details className="text-sm text-muted-foreground">
          <summary className="cursor-pointer">{t('analytics.perProduct.attributionWindows')}</summary>
          <p className="mt-1">{t('analytics.perProduct.spAttribution')}</p>
          <p>{t('analytics.perProduct.sdAttribution')}</p>
        </details>
        <SellerReportCoverage data={query.data} />
        {query.data?.ads_coverage === 'partial' && <p className="text-sm text-muted-foreground">{t('analytics.adsCoverage.partial')}</p>}
        {listingsEligible && candidates.length > 0 && (pendingListings ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="outline" disabled={listings.isFetching} onClick={() => void listings.refetch({ cancelRefetch: false })}>
              {listings.isFetching && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {t('analytics.perProduct.checkListings')}
            </Button>
            {listings.isError && <span role="alert" className="text-xs">{t('analytics.perProduct.listingError')}</span>}
          </div>
        ) : (
          <p role="status" className="text-xs text-muted-foreground">
            {t('analytics.perProduct.listingResult', {
              count: candidates.filter(asin => listingCodes[asin]).length, total: candidates.length,
            })}
          </p>
        ))}
        {query.data?.vendor_only && missingSku && (!listingsEligible || !pendingListings || listings.isError) &&
          <p className="text-xs text-muted-foreground">{t('analytics.perProduct.vendorSku')}</p>}
        {poEligible && !poData && missingSku && (!listingsEligible || !pendingListings || listings.isError) && (
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="outline" disabled={po.isFetching} onClick={() => void po.refetch({ cancelRefetch: false })}>
              {po.isFetching && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {t('analytics.perProduct.lookupPo')}
            </Button>
            {po.isError && <span role="alert" className="text-xs">{t('analytics.perProduct.poError')}</span>}
          </div>
        )}
        {poData && (
          <p role="status" className="text-xs text-muted-foreground">
            {t('analytics.perProduct.poResult', { start: poData.start_date, end: poData.end_date })}
            {!Object.keys(poData.identifiers).length && ' ' + t('analytics.perProduct.poEmpty')}
          </p>
        )}
        {items.some(item => item.ad_sales == null || item.ad_spend == null || item.ad_orders == null) &&
          <p className="text-xs text-muted-foreground">{t('analytics.incompleteAttribution')}</p>}
        {items.length > 0 && !currency && (
          <p className="text-xs text-muted-foreground">{t('comparison.unavailable.mixed_currency')}</p>
        )}
        {!search && catalogTotal > 0 && (
          <p className="text-xs text-muted-foreground">
            {t('analytics.perProduct.periodScope', { sold: total, catalog: catalogTotal })}
          </p>
        )}
      </CardHeader>
      <CardContent className="space-y-4">
        {query.isError && <QueryError message={t('analytics.productsError')} retry={query.refetch} />}
        <div className="flex flex-wrap items-end gap-3">
          <div className="min-w-0 flex-auto basis-60 relative">
            <Search className="absolute left-2 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              className="pl-8"
              placeholder={t('analytics.perProduct.searchPlaceholder')}
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') applySearch()
              }}
            />
          </div>
          <Button
            variant="outline"
            onClick={applySearch}
          >
            {t('analytics.perProduct.applySearch')}
          </Button>
          <div className="min-w-[120px]">
            <Select
              value={String(limit)}
              onValueChange={(val) => {
                setLimit(Number(val))
                setOffset(0)
              }}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PAGE_SIZES.map((n) => (
                  <SelectItem key={n} value={String(n)}>
                    {t('analytics.perProduct.pageSize', { n })}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>

        <div className="rounded-md border overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>ASIN</TableHead>
                <TableHead>{t('analytics.perProduct.col.title')}</TableHead>
                <TableHead>SKU</TableHead>
                <TableHead
                  className="text-right cursor-pointer select-none"
                  onClick={() => toggleSort('units')}
                >
                  {t('analytics.perProduct.col.units')}
                  {sortIcon('units')}
                </TableHead>
                <TableHead
                  className="text-right cursor-pointer select-none"
                  onClick={() => toggleSort('revenue')}
                >
                  {t('analytics.perProduct.col.revenue')}
                  {sortIcon('revenue')}
                </TableHead>
                {showOrders && <TableHead
                  className="text-right cursor-pointer select-none"
                  onClick={() => toggleSort('orders')}
                >
                  {t('analytics.perProduct.col.orders')}
                  {sortIcon('orders')}
                </TableHead>}
                <TableHead
                  className="text-right cursor-pointer select-none"
                  onClick={() => toggleSort('ad_spend')}
                >
                  {t('analytics.perProduct.col.adSpend')}
                  {sortIcon('ad_spend')}
                </TableHead>
                <TableHead className="text-right">{t('campaign.sales')}</TableHead>
                <TableHead className="text-right">{t('campaign.orders')}</TableHead>
                <TableHead
                  className="text-right cursor-pointer select-none"
                  onClick={() => toggleSort('acos')}
                >
                  ACoS
                  {sortIcon('acos')}
                </TableHead>
                <TableHead
                  className="text-right cursor-pointer select-none"
                  onClick={() => toggleSort('roas')}
                >
                  ROAS
                  {sortIcon('roas')}
                </TableHead>
                {showBsr && <TableHead className="text-right">BSR</TableHead>}
                {showRating && <TableHead className="text-right">
                  {t('analytics.perProduct.col.rating')}
                </TableHead>}
                {showBuyBox && <TableHead className="text-center">
                  {t('analytics.perProduct.col.buyBox')}
                </TableHead>}
                {showMargin && <TableHead className="text-right">
                  {t('analytics.perProduct.col.margin')}
                </TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.isLoading && (
                <TableRow>
                  <TableCell colSpan={columnCount} className="text-center py-8">
                    <Loader2 className="mx-auto h-5 w-5 animate-spin" />
                  </TableCell>
                </TableRow>
              )}
              {query.isSuccess && items.length === 0 && page <= lastPage && (
                <TableRow>
                  <TableCell colSpan={columnCount} className="text-center py-8 text-muted-foreground">
                    {search
                      ? t('analytics.perProduct.emptySearch')
                      : t('analytics.perProduct.empty')}
                  </TableCell>
                </TableRow>
              )}
              {items.map((item) => (
                <TableRow
                  key={item.asin}
                  className="cursor-pointer hover:bg-muted/40"
                  onClick={() => navigate(`/analytics/product/${item.asin}`)}
                >
                  <TableCell className="font-mono text-xs">{item.asin}</TableCell>
                  <TableCell className="max-w-[280px] truncate" title={item.title ?? item.asin}>
                    {item.title ? (
                      item.title
                    ) : (
                      <span className="text-muted-foreground italic">
                        {t('analytics.perProduct.titleMissing', { asin: item.asin })}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    {item.sku && !item.historical_sku ? item.sku : listingCodes[item.asin] ?? item.sku ?? poData?.identifiers[item.asin] ?? '—'}
                    {(!item.sku || item.historical_sku) && listingCodes[item.asin] && (
                      <span className="block font-sans text-muted-foreground">{t('analytics.perProduct.listingSource')}</span>
                    )}
                    {!item.sku && !listingCodes[item.asin] && poData?.identifiers[item.asin] && (
                      <span className="block font-sans text-muted-foreground">{t('analytics.perProduct.poSource')}</span>
                    )}
                    {item.historical_sku && !listingCodes[item.asin] && <span className="block font-sans text-muted-foreground">{t('analytics.perProduct.historicalSku')}</span>}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {item.total_units.toLocaleString()}
                    {showEstimates && item.estimated_units != null && item.estimated_units > 0 &&
                      <div className="text-xs text-muted-foreground">{t('analytics.perProduct.orderEstimate', {
                        amount: item.estimated_units.toLocaleString(),
                      })}</div>}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {money(item.total_revenue)}
                    {showEstimates && Boolean(Number(item.estimated_revenue)) &&
                      <div className="text-xs text-muted-foreground">{t('analytics.perProduct.orderEstimate', {
                        amount: money(item.estimated_revenue),
                      })}</div>}
                  </TableCell>
                  {showOrders && <TableCell className="text-right tabular-nums">
                    {item.total_orders?.toLocaleString() ?? '-'}
                  </TableCell>}
                  <TableCell className="text-right tabular-nums">
                    {money(item.ad_spend)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {money(item.ad_sales)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {item.ad_orders?.toLocaleString() ?? '—'}
                  </TableCell>
                  <TableCell className={item.ad_sales === 0 ? 'text-right text-xs text-muted-foreground' : 'text-right tabular-nums'}>
                    {productAdRatio(item, 'acos', t)}
                  </TableCell>
                  <TableCell className={item.ad_spend === 0 ? 'text-right text-xs text-muted-foreground' : 'text-right tabular-nums'}>
                    {productAdRatio(item, 'roas', t)}
                  </TableCell>
                  {showBsr && <TableCell className="text-right tabular-nums">
                    {item.current_bsr != null ? item.current_bsr.toLocaleString() : '—'}
                  </TableCell>}
                  {showRating && <TableCell className="text-right tabular-nums whitespace-nowrap">
                    {item.rating != null
                      ? `${item.rating.toFixed(1)} ★${item.review_count != null ? ` (${item.review_count.toLocaleString()})` : ''}`
                      : '—'}
                  </TableCell>}
                  {showBuyBox && <TableCell className="text-center">
                    {item.buy_box_owned === true && (
                      <span className="inline-block rounded px-1.5 py-0.5 text-xs bg-emerald-500/15 text-emerald-600">✓</span>
                    )}
                    {item.buy_box_owned === false && (
                      <span
                        className="inline-block rounded px-1.5 py-0.5 text-xs bg-red-500/15 text-red-600"
                        title={item.buy_box_price != null ? money(item.buy_box_price) : undefined}
                      >
                        ✗
                      </span>
                    )}
                    {item.buy_box_owned == null && '—'}
                  </TableCell>}
                  {showMargin && <TableCell className="text-right tabular-nums whitespace-nowrap">
                    {item.net_margin_pct != null ? (
                      <span title={t('analytics.perProduct.marginActual')}>
                        {item.net_margin_pct.toFixed(1)}%
                      </span>
                    ) : item.estimated_fees != null ? (
                      <span className="text-muted-foreground">
                        {t('analytics.perProduct.marginEstimated', {
                          fees: money(item.estimated_fees),
                        })}
                      </span>
                    ) : (
                      '—'
                    )}
                  </TableCell>}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>

        {query.isSuccess && page <= lastPage && <div className="flex flex-wrap gap-2 items-center justify-between text-sm">
          <span className="text-muted-foreground">
            {t('analytics.perProduct.showing', {
              from: total === 0 ? 0 : offset + 1,
              to: Math.min(offset + limit, total),
              total,
            })}
          </span>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              aria-label={t('alerts.previousPage')}
              disabled={offset === 0 || query.isFetching}
              onClick={() => setOffset(Math.max(0, offset - limit))}
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <span className="tabular-nums">
              {page} / {lastPage}
            </span>
            <Button
              variant="outline"
              size="sm"
              aria-label={t('alerts.nextPage')}
              disabled={offset + limit >= total || query.isFetching}
              onClick={() => setOffset(offset + limit)}
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>}
      </CardContent>
    </Card>
  )
}
