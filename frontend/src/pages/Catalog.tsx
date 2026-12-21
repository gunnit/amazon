import { QueryError } from '@/components/QueryError'
import { formatNumber, marketCurrency } from '@/lib/utils'
import { getProductCodeType } from '@/lib/productCode'
import { AmazonProductLinks } from '@/components/analytics/AmazonProductLinks'
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Download, ImageOff, Info, Loader2, Package } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useToast } from '@/components/ui/use-toast'
import { accountsApi, catalogApi, catalogMonitorApi } from '@/services/api'
import { useTranslation } from '@/i18n'
import { DateRangeFilter } from '@/components/filters'
import { useFilterStore, getFilterDateRange } from '@/store/filterStore'
import type { Product } from '@/types'
import { AccountPicker } from '@/components/catalog/AccountPicker'
import { PricesCard } from '@/components/catalog/PricesCard'
import { AvailabilityCard } from '@/components/catalog/AvailabilityCard'
import { QualityPanel } from '@/components/catalog-monitor/QualityPanel'
import { RulesPanel } from '@/components/catalog-monitor/RulesPanel'
import { ProtectionPanel } from '@/components/catalog-monitor/ProtectionPanel'
import { VariationsPanel } from '@/components/catalog-monitor/VariationsPanel'
import { BulkPanel } from '@/components/catalog-monitor/BulkPanel'
import { ApprovalsPanel } from '@/components/catalog-monitor/ApprovalsPanel'
import { AWAITING_ACTION } from '@/components/catalog-monitor/changeLabels'

type StringSortKey = 'asin' | 'title' | 'sku' | 'brand'
type NumberSortKey = 'current_price' | 'current_bsr'
type SortKey = StringSortKey | NumberSortKey
type SortDirection = 'asc' | 'desc'

const STRING_SORT_KEYS: StringSortKey[] = ['asin', 'title', 'sku', 'brand']


function isStringSortKey(key: SortKey): key is StringSortKey {
  return (STRING_SORT_KEYS as SortKey[]).includes(key)
}

function compareProducts(left: Product, right: Product, sortKey: SortKey, sortDirection: SortDirection) {
  const modifier = sortDirection === 'asc' ? 1 : -1

  if (isStringSortKey(sortKey)) {
    return modifier * (left[sortKey] ?? '').localeCompare(right[sortKey] ?? '')
  }

  return modifier * ((left[sortKey] ?? 0) - (right[sortKey] ?? 0))
}

export default function Catalog() {
  const { t, language } = useTranslation()
  const { toast } = useToast()

  const [search, setSearch] = useState('')
  const [activeOnly, setActiveOnly] = useState(true)
  // Exact ASIN lookups should also find products Amazon has made inactive.
  const searchTerm = search.trim()
  const asinLookup = /^[A-Z0-9]{10}$/i.test(searchTerm)
  const filterActive = activeOnly && !asinLookup
  const lastRecorded = language === 'it' ? 'Ultimo prezzo registrato' : 'Last recorded price'
  const [activeAccountId, setActiveAccountId] = useState<string>('')
  const [page, setPage] = useState(0)
  const [sortKey, setSortKey] = useState<SortKey>('title')
  const [sortDirection, setSortDirection] = useState<SortDirection>('asc')
  const [selectedProduct, setSelectedProduct] = useState<Product | null>(null)
  const [tab, setTab] = useState('products')
  // the batch Approvals shows alone after a restore or an upload links to it
  const [focusBatchId, setFocusBatchId] = useState<string | null>(null)
  const pageSize = 50

  const { datePreset, customStartDate, customEndDate } = useFilterStore()
  const dateRange = getFilterDateRange({ datePreset, customStartDate, customEndDate })

  const accountsQuery = useQuery({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  const productsQuery = useQuery({
    queryKey: ['catalog', 'products', searchTerm, filterActive, activeAccountId, dateRange.start, dateRange.end],
    queryFn: ({ signal }) =>
      catalogApi.getProducts({
        search: searchTerm || undefined,
        active_only: filterActive,
        date_from: dateRange.start,
        date_to: dateRange.end,
        account_ids: activeAccountId ? [activeAccountId] : undefined,
      }, signal),
  })

  const products = useMemo(() => productsQuery.data ?? [], [productsQuery.data])
  const syncedCount = products.length
  const withSalesCount = useMemo(
    () => products.filter((p) => p.has_sales_in_period === true).length,
    [products],
  )
  const withoutSalesCount = syncedCount - withSalesCount
  const sortedProducts = useMemo(
    () => [...products].sort((a, b) => compareProducts(a, b, sortKey, sortDirection)),
    [products, sortKey, sortDirection],
  )
  const totalPages = Math.ceil(sortedProducts.length / pageSize)
  const pagedProducts = useMemo(
    () => sortedProducts.slice(page * pageSize, page * pageSize + pageSize),
    [sortedProducts, page],
  )

  useEffect(() => {
    setPage(0)
  }, [search, activeOnly, activeAccountId, dateRange.start, dateRange.end])

  const handleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDirection((current) => (current === 'asc' ? 'desc' : 'asc'))
      return
    }
    setSortKey(key)
    setSortDirection(isStringSortKey(key) ? 'asc' : 'desc')
  }

  const priceKind = (p: Product) => p.source === 'manual_import'
    ? t('catalog.products.manualPrice')
    : p.account_type === 'vendor' ? t('catalog.products.listPrice') : t('catalog.products.listingPrice')
  const accounts = accountsQuery.data ?? []
  const byId = new Map(accounts.map(account => [account.id, account]))
  const productAccount = (p: Product) => byId.get(p.account_id)?.account_name ?? p.account_id
  const productCountry = (p: Product) => byId.get(p.account_id)?.marketplace_country
  const priceCurrency = (p: Product) => marketCurrency(productCountry(p))
  const selectedCountry = selectedProduct && productCountry(selectedProduct)
  const formatPrice = (p: Product) => {
    const currency = priceCurrency(p)
    return new Intl.NumberFormat(language === 'it' ? 'it-IT' : 'en-US', currency ? { style: 'currency', currency } : {}).format(Number(p.current_price))
  }

  const handleExport = () => {
    const headers = ['ASIN', 'SKU', 'EAN', t('catalog.products.col.title'), t('catalog.products.col.brand'), t('catalog.products.col.price'), t('catalog.products.priceKind'), t('catalog.products.currency'), t('catalog.products.col.bsr'), t('catalog.products.col.status'), t('catalog.products.account'), t('accounts.marketplace')]
    const escape = (value: unknown) => {
      const str = value == null ? '' : String(value)
      return /[",\n]/.test(str) ? `"${str.replace(/"/g, '""')}"` : str
    }
    const rows = sortedProducts.map((p) => [
      p.asin,
      p.sku && getProductCodeType(p.sku) === 'SKU' ? p.sku : '',
      p.sku && getProductCodeType(p.sku) === 'EAN' ? p.sku : '',
      p.title ?? '',
      p.brand ?? '',
      p.current_price ?? '',
      p.current_price != null ? priceKind(p) : '',
      p.current_price != null ? priceCurrency(p) ?? '' : '',
      p.current_bsr ?? '',
      p.is_active ? t('catalog.products.active') : t('catalog.products.inactive'),
      productAccount(p), productCountry(p) ?? '',
    ])
    const csv = [headers, ...rows].map((row) => row.map(escape).join(',')).join('\n')
    const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `catalog-products-${new Date().toISOString().slice(0, 10)}.csv`
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)
    URL.revokeObjectURL(url)
  }

  // All accounts is meaningful for the product list only. Never choose one
  // marketplace silently for an approval, a scan or a price change.
  const selectedAccountId = activeAccountId
    ? byId.get(activeAccountId)?.id ?? ''
    : accounts.length === 1 ? accounts[0].id : ''

  const sharedProps = {
    accountId: selectedAccountId,
    accounts,
    onAccountChange: (id: string) => {
      setActiveAccountId(id)
      setFocusBatchId(null)
    },
    toast,
    t,
  }

  const accountPanel = (content: ReactNode) => {
    if (accountsQuery.isError) return <QueryError message={t('analytics.productsError')} retry={accountsQuery.refetch} />
    if (accountsQuery.isLoading) return <Loader2 className="mx-auto h-5 w-5 animate-spin" />
    if (!accounts.length) return <p role="status">{language === 'it' ? 'Collega un account Amazon per continuare.' : 'Connect an Amazon account to continue.'}</p>
    if (selectedAccountId) return <div key={selectedAccountId}>{content}</div>
    return (
      <div className="max-w-lg space-y-3 rounded-md border p-5">
        <p className="text-sm">{language === 'it'
          ? 'Questa sezione riguarda un solo account. Scegli l’account e verifica il marketplace prima di continuare.'
          : 'This section covers one account. Choose the account and check its marketplace before continuing.'}</p>
        <AccountPicker {...sharedProps} />
      </div>
    )
  }

  // Same query as the Approvals tab: the badge counts what still needs an operator.
  const changesQuery = useQuery({
    queryKey: ['catalog-monitor', 'changes', selectedAccountId],
    queryFn: () => catalogMonitorApi.listChanges(selectedAccountId),
    enabled: !!selectedAccountId,
  })
  const awaitingCount = (changesQuery.data ?? []).filter((r) =>
    AWAITING_ACTION.includes(r.status),
  ).length

  const openApprovals = (batchId?: string | null) => {
    setFocusBatchId(batchId ?? null)
    setTab('approvals')
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-3">
        <Package className="h-6 w-6 text-primary" />
        <div>
          <h1 className="text-2xl font-bold">{t('catalog.title')}</h1>
          <p className="text-muted-foreground text-sm">{t('catalog.subtitle')}</p>
        </div>
      </div>

      <Tabs
        value={tab}
        onValueChange={(value) => {
          // a tab chosen by hand shows the whole queue, not the batch a link focused
          setTab(value)
          setFocusBatchId(null)
        }}
        className="space-y-4"
      >
        <TabsList className="h-auto flex-wrap justify-start">
          <TabsTrigger value="products">{t('catalog.tab.products')}</TabsTrigger>
          <TabsTrigger value="quality">{t('cm.tab.quality')}</TabsTrigger>
          <TabsTrigger value="protection">{t('cm.tab.protection')}</TabsTrigger>
          <TabsTrigger value="variations">{t('cm.tab.variations')}</TabsTrigger>
          <TabsTrigger value="bulk">{t('cm.tab.bulk')}</TabsTrigger>
          <TabsTrigger value="approvals">
            {t('cm.tab.approvals')}
            {awaitingCount > 0 && (
              <span
                className="ml-1.5 rounded-full bg-primary px-1.5 py-0.5 text-[10px] font-semibold leading-none text-primary-foreground"
                aria-label={t('cm.tab.approvalsBadge', { count: awaitingCount })}
              >
                {awaitingCount}
              </span>
            )}
          </TabsTrigger>
          <TabsTrigger value="prices">{t('catalog.tab.prices')}</TabsTrigger>
          <TabsTrigger value="availability">{t('catalog.tab.availability')}</TabsTrigger>
          <TabsTrigger value="rules">{t('cm.tab.rules')}</TabsTrigger>
        </TabsList>

        <TabsContent value="products">
          <Card>
            <CardHeader>
              <CardTitle>{t('catalog.products.title')}</CardTitle>
              <CardDescription>{t('catalog.products.description')}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap items-end gap-3">
                <div className="flex-1 min-w-[220px]">
                  <Label>{t('catalog.products.search')}</Label>
                  <Input
                    placeholder={t('catalog.products.searchPlaceholder')}
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </div>
                <div className="min-w-[220px]">
                  <Label>{t('catalog.products.account')}</Label>
                  <Select
                    value={activeAccountId || '__all__'}
                    onValueChange={(val) => setActiveAccountId(val === '__all__' ? '' : val)}
                  >
                    <SelectTrigger aria-label={t('catalog.products.account')}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__all__">{t('filter.allAccounts')}</SelectItem>
                      {accounts.map((acc) => (
                        <SelectItem key={acc.id} value={acc.id}>
                          {acc.account_name} · {acc.marketplace_country}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <Label>{t('filter.period')}</Label>
                  <div className="mt-1">
                    <DateRangeFilter />
                  </div>
                </div>
                <Button
                  variant={filterActive ? 'default' : 'outline'}
                  disabled={asinLookup}
                  onClick={() => setActiveOnly((v) => !v)}
                >
                  {filterActive
                    ? t('catalog.products.showingActive')
                    : t('catalog.products.showingAll')}
                </Button>
                <Button
                  variant="outline"
                  onClick={handleExport}
                  disabled={products.length === 0 || !accountsQuery.isSuccess}
                >
                  <Download className="mr-2 h-4 w-4" />
                  {t('export.button')}
                </Button>
              </div>

              {asinLookup && (
                <p className="text-sm text-muted-foreground" role="status">
                  {language === 'it'
                    ? 'La ricerca per ASIN include i prodotti inattivi con il loro ultimo prezzo registrato.'
                    : 'ASIN searches include inactive products and their last recorded price.'}
                </p>
              )}
              {productsQuery.isError && <QueryError message={t('analytics.productsError')} retry={productsQuery.refetch} />}
              <div className="rounded-md border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <SortableHead sortKey="asin" activeKey={sortKey} direction={sortDirection} onSort={handleSort}>
                        ASIN
                      </SortableHead>
                      <TableHead>{t('catalog.products.account')}</TableHead>
                      <TableHead>{t('accounts.marketplace')}</TableHead>
                      <SortableHead sortKey="title" activeKey={sortKey} direction={sortDirection} onSort={handleSort}>
                        {t('catalog.products.col.title')}
                      </SortableHead>
                      <SortableHead sortKey="sku" activeKey={sortKey} direction={sortDirection} onSort={handleSort}>
                        SKU / EAN
                      </SortableHead>
                      <SortableHead sortKey="brand" activeKey={sortKey} direction={sortDirection} onSort={handleSort}>
                        {t('catalog.products.col.brand')}
                      </SortableHead>
                      <SortableHead sortKey="current_price" activeKey={sortKey} direction={sortDirection} onSort={handleSort}>
                        {t('catalog.products.col.price')}
                      </SortableHead>
                      <SortableHead sortKey="current_bsr" activeKey={sortKey} direction={sortDirection} onSort={handleSort}>
                        {t('catalog.products.col.bsr')}
                      </SortableHead>
                      <TableHead>{t('catalog.products.col.status')}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {productsQuery.isLoading && (
                      <TableRow>
                        <TableCell colSpan={9} className="text-center py-8">
                          <Loader2 className="mx-auto h-5 w-5 animate-spin" />
                        </TableCell>
                      </TableRow>
                    )}
                    {products.length === 0 && !productsQuery.isLoading && !productsQuery.isError && (
                      <TableRow>
                        <TableCell colSpan={9} className="text-center py-8 text-muted-foreground">
                          {t('catalog.products.empty')}
                        </TableCell>
                      </TableRow>
                    )}
                    {pagedProducts.map((p) => (
                      <TableRow
                        key={p.id}
                        className="cursor-pointer"
                        onClick={() => setSelectedProduct(p)}
                      >
                        <TableCell className="font-mono text-xs">
                          <button type="button" className="underline underline-offset-2"
                            onClick={event => { event.stopPropagation(); setSelectedProduct(p) }}>{p.asin}</button>
                        </TableCell>
                        <TableCell>{productAccount(p)}</TableCell>
                        <TableCell>{productCountry(p) ?? '—'}</TableCell>
                        <TableCell className="max-w-[320px] truncate" title={p.title ?? p.asin}>
                          {p.title ? (
                            p.title
                          ) : (
                            <span className="text-muted-foreground italic">
                              {t('catalog.products.titleMissing')}
                            </span>
                          )}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {p.sku ? `${getProductCodeType(p.sku)} ${p.sku}` : '—'}
                        </TableCell>
                        <TableCell>{p.brand ?? '—'}</TableCell>
                        <TableCell>
                          {p.current_price != null ? <>
                            {formatPrice(p)}
                            <div className="text-xs text-muted-foreground">{priceKind(p)}</div>
                            {!p.is_active && <div className="text-xs text-muted-foreground">{lastRecorded}</div>}
                          </> : '—'}
                        </TableCell>
                        <TableCell>{p.current_bsr != null ? formatNumber(p.current_bsr) : '—'}</TableCell>
                        <TableCell>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant={p.is_active ? 'default' : 'secondary'}>
                              {p.is_active ? t('catalog.products.active') : t('catalog.products.inactive')}
                            </Badge>
                            {p.has_sales_in_period === false && (
                              <Badge variant="outline" className="text-muted-foreground">
                                {t('catalog.products.noSalesBadge')}
                              </Badge>
                            )}
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>

              {products.length > 0 && (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    {withSalesCount > 0 ? (
                      <div className="flex items-center gap-1.5 text-xs">
                        <span>
                          {t('catalog.products.countSummary', {
                            conVendite: withSalesCount,
                            sincronizzati: syncedCount,
                          })}
                        </span>
                        <span
                          className="text-muted-foreground"
                          title={t('catalog.products.countTooltip')}
                          aria-label={t('catalog.products.countTooltip')}
                        >
                          <Info className="h-3.5 w-3.5" />
                        </span>
                      </div>
                    ) : (
                      <div className="flex items-center gap-1.5 text-xs">
                        <span>
                          {t('catalog.products.emptyPeriod', { sincronizzati: syncedCount })}
                        </span>
                        <span
                          className="text-muted-foreground"
                          title={t('catalog.products.countTooltip')}
                          aria-label={t('catalog.products.countTooltip')}
                        >
                          <Info className="h-3.5 w-3.5" />
                        </span>
                      </div>
                    )}
                    {withoutSalesCount > 0 && (
                      <p className="text-xs text-muted-foreground">
                        {t('catalog.products.countWithoutSales', { senzaVendite: withoutSalesCount })}
                      </p>
                    )}
                  </div>
                  {totalPages > 1 && (
                    <div className="flex items-center gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setPage((p) => Math.max(0, p - 1))}
                        aria-label={t('alerts.previousPage')}
                        disabled={page === 0}
                      >
                        <ChevronLeft className="h-4 w-4" />
                      </Button>
                      <span className="text-xs text-muted-foreground">
                        {page + 1} / {totalPages}
                      </span>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                        aria-label={t('alerts.nextPage')}
                        disabled={page >= totalPages - 1}
                      >
                        <ChevronRight className="h-4 w-4" />
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="quality">
          {accountPanel(<QualityPanel {...sharedProps} />)}
        </TabsContent>

        <TabsContent value="protection">
          {accountPanel(<ProtectionPanel {...sharedProps} onOpenApprovals={openApprovals} />)}
        </TabsContent>

        <TabsContent value="variations">
          {accountPanel(<VariationsPanel {...sharedProps} onOpenProtection={() => setTab('protection')} onOpenApprovals={openApprovals} />)}
        </TabsContent>

        <TabsContent value="bulk">
          {accountPanel(<BulkPanel {...sharedProps} onOpenApprovals={openApprovals} />)}
        </TabsContent>

        <TabsContent value="approvals">
          {accountPanel(<ApprovalsPanel
            {...sharedProps}
            focusBatchId={focusBatchId}
            onClearFocus={() => setFocusBatchId(null)}
          />)}
        </TabsContent>

        <TabsContent value="prices">
          {accountPanel(<PricesCard {...sharedProps} />)}
        </TabsContent>

        <TabsContent value="availability">
          {accountPanel(<AvailabilityCard {...sharedProps} />)}
        </TabsContent>

        <TabsContent value="rules">
          <RulesPanel t={t} toast={toast} />
        </TabsContent>

      </Tabs>

      <Dialog open={selectedProduct !== null} onOpenChange={(open) => !open && setSelectedProduct(null)}>
        <DialogContent className="max-h-[90vh] overflow-y-auto break-words">
          {selectedProduct && (
            <>
              <DialogHeader>
                <DialogTitle>{selectedProduct.title ?? selectedProduct.asin}</DialogTitle>
                <DialogDescription className="font-mono">{selectedProduct.asin} · {productAccount(selectedProduct)} · {selectedCountry ?? '—'}</DialogDescription>
              </DialogHeader>
              {selectedCountry && <AmazonProductLinks asin={selectedProduct.asin} countries={[selectedCountry]} />}
              <dl className="grid grid-cols-[140px_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm">
                {selectedProduct.sku && <>
                  <dt className="text-muted-foreground">{getProductCodeType(selectedProduct.sku)}</dt>
                  <dd>{selectedProduct.sku}</dd>
                </>}
                {selectedProduct.category && <>
                  <dt className="text-muted-foreground">{t('quarterlyReport.category')}</dt>
                  <dd>{selectedProduct.category}</dd>
                </>}
                <dt className="text-muted-foreground">{t('catalog.products.col.brand')}</dt>
                <dd>{selectedProduct.brand ?? '—'}</dd>
                <dt className="text-muted-foreground">
                  {priceKind(selectedProduct)}
                  {!selectedProduct.is_active && selectedProduct.current_price != null && <> · {lastRecorded}</>}
                </dt>
                <dd>
                  {selectedProduct.current_price != null
                    ? formatPrice(selectedProduct)
                    : '—'}
                </dd>
                <dt className="text-muted-foreground">{t('catalog.products.col.bsr')}</dt>
                <dd>{selectedProduct.current_bsr != null ? formatNumber(selectedProduct.current_bsr) : '—'}</dd>
                <dt className="text-muted-foreground">{t('catalog.products.col.status')}</dt>
                <dd>
                  <Badge variant={selectedProduct.is_active ? 'default' : 'secondary'}>
                    {selectedProduct.is_active
                      ? t('catalog.products.active')
                      : t('catalog.products.inactive')}
                  </Badge>
                </dd>
              </dl>
              {selectedProduct.account_type === 'vendor' && (
                <p className="mt-3 flex items-start gap-2 rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">
                  <ImageOff className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  {t('catalog.products.vendorDataUnavailable')}
                </p>
              )}
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}

function SortableHead({
  sortKey,
  activeKey,
  direction,
  onSort,
  children,
}: {
  sortKey: SortKey
  activeKey: SortKey
  direction: SortDirection
  onSort: (key: SortKey) => void
  children: ReactNode
}) {
  const isActive = activeKey === sortKey
  const Icon = !isActive ? ArrowUpDown : direction === 'asc' ? ArrowUp : ArrowDown
  return (
    <TableHead>
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        className="flex items-center gap-1.5 font-medium"
      >
        {children}
        <Icon className={`h-3.5 w-3.5 ${isActive ? 'text-foreground' : 'text-muted-foreground'}`} />
      </button>
    </TableHead>
  )
}
