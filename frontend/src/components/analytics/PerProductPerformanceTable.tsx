import { useCallback, useEffect, useMemo, useState } from 'react'
import { QueryError } from '@/components/QueryError'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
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
import { formatCurrency, formatDecimal, formatNumber } from '@/lib/utils'
import { resolveProductCode } from '@/lib/productCode'
import { useVendorProductCodes } from './useVendorProductCodes'
import { productAdRatio } from '@/lib/adMetrics'
import { useTranslation } from '@/i18n'
import type { PerProductSortKey } from '@/types'

interface Props {
  dateRange: { start: string; end: string }
  accountIds: string[]
  enabled: boolean
}

type ProductTableView = {
  scope: string
  offset: number
  limit: number
  sortBy: PerProductSortKey
  sortDir: 'asc' | 'desc'
  search: string
  term: string
}

const PAGE_SIZES = [25, 50, 100, 200]

export function PerProductPerformanceTable({ dateRange, accountIds, enabled }: Props) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const location = useLocation()
  // Store the applied filters on this history entry, so both browser Back
  // and the detail page's return link restore the same SKU, sort and page.
  const scope = JSON.stringify([dateRange.start, dateRange.end, accountIds])
  const saved = location.state?.productTable as ProductTableView | undefined
  const view = useMemo<ProductTableView>(() => saved?.scope === scope ? saved : {
    scope, offset: 0, limit: 50, sortBy: 'revenue', sortDir: 'desc', search: '', term: '',
  }, [scope, saved])
  const { offset, limit, sortBy, sortDir, search } = view
  const [searchInput, setSearchInput] = useState(view.term)
  const updateView = useCallback((changes: Partial<ProductTableView>) => {
    navigate({ search: location.search }, {
      replace: true, state: { ...location.state, productTable: { ...view, ...changes } },
    })
  }, [navigate, location.search, location.state, view])
  const detailState = { productTable: view }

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
  const { candidates, listingsEligible, listings, listingCodes, pendingListings, poEligible, po, poData } =
    useVendorProductCodes(accountIds, query.data)
  const rows = items.map(item => ({ item, code: resolveProductCode(item, listingCodes, poData?.identifiers) }))
  const missingCode = rows.some(row => !row.code)
  const codeColumns = (['EAN', 'SKU'] as const).filter(type => rows.some(row => row.code?.type === type))
  const applySearch = () => {
    const term = searchInput.trim()
    const live = Object.entries(listingCodes).filter(([, sku]) => sku?.toUpperCase() === term.toUpperCase())
    const historical = Object.entries(poData?.identifiers ?? {}).find(([, sku]) => sku.toUpperCase() === term.toUpperCase())
    updateView({ term, search: live.length === 1 ? live[0][0] : historical?.[0] ?? term, offset: 0 })
  }
  const currency = query.data?.currency
  const money = (value: string | number | null | undefined) =>
    value != null && currency ? formatCurrency(Number(value), currency) : '—'
  const total = query.data?.total ?? 0
  const catalogTotal = query.data?.catalog_total ?? 0
  const soldCount = query.data?.sold_asin_count
  const showEstimates = Boolean(query.data?.exact_seller_accounts || query.data?.reported_seller_days)
  const showOrders = items.some((item) => item.total_orders != null)
  const showBsr = items.some((item) => item.current_bsr != null)
  const showRating = items.some((item) => item.rating != null)
  const showBuyBox = items.some((item) => item.buy_box_owned != null)
  const showMargin = items.some((item) => item.net_margin_pct != null || item.estimated_fees != null)
  const columnCount = 9 + codeColumns.length + [showOrders, showBsr, showRating, showBuyBox, showMargin].filter(Boolean).length
  const page = Math.floor(offset / limit) + 1
  const lastPage = total === 0 ? 1 : Math.ceil(total / limit)

  useEffect(() => {
    if (query.isSuccess && page > lastPage) updateView({ offset: (lastPage - 1) * limit })
  }, [query.isSuccess, page, lastPage, limit, updateView])

  const toggleSort = (key: PerProductSortKey) => {
    updateView({
      sortBy: key,
      sortDir: sortBy === key ? (sortDir === 'desc' ? 'asc' : 'desc') : (key === 'acos' ? 'asc' : 'desc'),
      offset: 0,
    })
  }

  const sortableHeader = (key: PerProductSortKey, label: string) => (
    <TableHead className="text-right" aria-sort={sortBy === key ? (sortDir === 'desc' ? 'descending' : 'ascending') : undefined}>
      <button type="button" className="w-full select-none text-right" onClick={() => toggleSort(key)}>
        {label}
        {sortBy === key && (sortDir === 'desc'
          ? <ArrowDown aria-hidden className="ml-1 inline h-3 w-3" />
          : <ArrowUp aria-hidden className="ml-1 inline h-3 w-3" />)}
      </button>
    </TableHead>
  )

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
        {query.data?.vendor_only && missingCode && (!listingsEligible || !pendingListings || listings.isError) &&
          <p className="text-xs text-muted-foreground">{t('analytics.perProduct.vendorSku')}</p>}
        {poEligible && !poData && missingCode && (!listingsEligible || !pendingListings || listings.isError) && (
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
        {query.isSuccess && (
          <p className="text-xs text-muted-foreground">
            {t('analytics.perProduct.periodScope', { total: formatNumber(total) })}
            {soldCount != null && ' ' + t('analytics.perProduct.soldCount', { sold: formatNumber(soldCount) })}
            {!search && catalogTotal > 0 && ' ' + t('analytics.perProduct.catalogCount', { catalog: formatNumber(catalogTotal) })}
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
                updateView({ limit: Number(val), offset: 0 })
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
                {codeColumns.map(type => <TableHead key={type}>{type}</TableHead>)}
                {sortableHeader('units', t('analytics.perProduct.col.units'))}
                {sortableHeader('revenue', t('analytics.perProduct.col.revenue'))}
                {showOrders && sortableHeader('orders', t('analytics.perProduct.col.orders'))}
                {sortableHeader('ad_spend', t('analytics.perProduct.col.adSpend'))}
                <TableHead className="text-right">{t('campaign.sales')}</TableHead>
                <TableHead className="text-right">{t('campaign.orders')}</TableHead>
                {sortableHeader('acos', 'ACoS')}
                {sortableHeader('roas', 'ROAS')}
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
              {rows.map(({ item, code }) => (
                <TableRow
                  key={item.asin}
                  className="cursor-pointer hover:bg-muted/40"
                  onClick={() => navigate('/analytics/product/' + encodeURIComponent(item.asin), { state: detailState })}
                >
                  <TableCell className="font-mono text-xs">
                    <Link to={'/analytics/product/' + encodeURIComponent(item.asin)} state={detailState}
                      className="underline underline-offset-2" onClick={event => event.stopPropagation()}>{item.asin}</Link>
                  </TableCell>
                  <TableCell className="max-w-[280px] truncate" title={item.title ?? item.asin}>
                    {item.title ? (
                      item.title
                    ) : (
                      <span className="text-muted-foreground italic">
                        {t('analytics.perProduct.titleMissing', { asin: item.asin })}
                      </span>
                    )}
                  </TableCell>
                  {codeColumns.map(type => (
                    <TableCell key={type} className="font-mono text-xs">
                      {code?.type === type ? (
                        <>
                          {code.value}
                          {code.source && <span className="block font-sans text-muted-foreground">{t(code.source)}</span>}
                        </>
                      ) : '—'}
                    </TableCell>
                  ))}
                  <TableCell className="text-right tabular-nums">
                    {formatNumber(item.total_units)}
                    {showEstimates && item.estimated_units != null && item.estimated_units > 0 &&
                      <div className="text-xs text-muted-foreground">{t('analytics.perProduct.orderEstimate', {
                        amount: formatNumber(item.estimated_units),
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
                    {item.total_orders != null ? formatNumber(item.total_orders) : '-'}
                  </TableCell>}
                  <TableCell className="text-right tabular-nums">
                    {money(item.ad_spend)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {money(item.ad_sales)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {item.ad_orders != null ? formatNumber(item.ad_orders) : '—'}
                  </TableCell>
                  <TableCell className={item.ad_sales === 0 ? 'text-right text-xs text-muted-foreground' : 'text-right tabular-nums'}>
                    {productAdRatio(item, 'acos', t)}
                  </TableCell>
                  <TableCell className={item.ad_spend === 0 ? 'text-right text-xs text-muted-foreground' : 'text-right tabular-nums'}>
                    {productAdRatio(item, 'roas', t)}
                  </TableCell>
                  {showBsr && <TableCell className="text-right tabular-nums">
                    {item.current_bsr != null ? formatNumber(item.current_bsr) : '—'}
                  </TableCell>}
                  {showRating && <TableCell className="text-right tabular-nums whitespace-nowrap">
                    {item.rating != null
                      ? `${formatDecimal(item.rating, 1)} ★${item.review_count != null ? ` (${formatNumber(item.review_count)})` : ''}`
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
                        {formatDecimal(item.net_margin_pct, 1)}%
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
              onClick={() => updateView({ offset: Math.max(0, offset - limit) })}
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
              onClick={() => updateView({ offset: offset + limit })}
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>}
      </CardContent>
    </Card>
  )
}
