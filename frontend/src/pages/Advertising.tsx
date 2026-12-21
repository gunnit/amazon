import { AdsRefresh } from '@/components/AdsRefresh'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  Megaphone,
  Target,
  MousePointerClick,
  DollarSign,
  ShoppingCart,
  ShoppingBag,
  Eye,
  TrendingUp,
  AlertTriangle,
  Lightbulb,
  Loader2,
} from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { EmptyState } from '@/components/EmptyState'
import { CampaignLink, campaignAlias, campaignDetailPath } from '@/components/CampaignLink'
import { CampaignPrivacyToggle } from '@/components/CampaignPrivacyToggle'
import { Badge } from '@/components/ui/badge'
import { FilterBar, DateRangeFilter, AccountFilter } from '@/components/filters'
import { useFilterStore, getFilterDateRange } from '@/store/filterStore'
import { useTranslation } from '@/i18n'
import { accountsApi, analyticsApi } from '@/services/api'
import { formatCurrency, formatDecimal, formatLocalizedDate, formatNumber, cn } from '@/lib/utils'
import type {
  AdsConnectionState,
  AdvertisingInsights,
  AdvertisingRecommendation,
  AmazonAccount,
  CampaignInsight,
} from '@/types'

// Backend recommendations carry a stable code; localize by code and fall back
// to the English message for any code we don't have a translation for.
const RECOMMENDATION_KEYS: Record<string, string> = {
  mixed_currency: 'advertising.mixedCurrency',
  incomplete_reports: 'advertising.incompleteReports',
  no_spend: 'advertising.recNoSpend',
  high_roas: 'advertising.recHighRoas',
  high_acos: 'advertising.recHighAcos',
  low_ctr: 'advertising.recLowCtr',
  no_conversion: 'advertising.recNoConversion',
  stable: 'advertising.recStable',
}

function localizeRecommendation(rec: AdvertisingRecommendation, t: (key: string) => string): string {
  const key = RECOMMENDATION_KEYS[rec.code]
  return key ? t(key) : rec.message
}

function resolveAdsState(account: AmazonAccount): AdsConnectionState {
  if (account.ads_connection_state) return account.ads_connection_state
  if (account.has_ads_client_credentials === false) return 'missing_client_credentials'
  if (!account.has_advertising_refresh_token) return 'missing_refresh_token'
  if (!account.advertising_profile_id) return 'missing_profile'
  return 'ok'
}

function MetricCard({
  label,
  value,
  icon: Icon,
  className,
}: {
  label: string
  value: string
  icon: React.ElementType
  className?: string
}) {
  return (
    <Card className={className}>
      <CardContent className="pt-6">
        <div className="flex items-center justify-between">
          <div>
            <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
            <p className="mt-1 text-2xl font-semibold">{value}</p>
          </div>
          <Icon className="h-5 w-5 text-muted-foreground/60" />
        </div>
      </CardContent>
    </Card>
  )
}

const formatLabels: Record<string, string> = {
  sponsoredproducts: 'SP', sponsoredbrands: 'SB', sponsoreddisplay: 'SD', sp: 'SP', sb: 'SB', sd: 'SD', dsp: 'DSP',
}

function adFormat(type: string) {
  return formatLabels[(type || '').toLowerCase().replace(/[_\s-]/g, '')] || type || '—'
}

function CampaignTypeLabel({ type }: { type: string }) {
  return (
    <Badge variant="outline" className="text-[10px] font-medium">
      {adFormat(type)}
    </Badge>
  )
}

function FormatTotals({ campaigns }: { campaigns: CampaignInsight[] }) {
  const { t, language } = useTranslation()
  const groups = new Map<string, { spend: number; sales: number | null; orders: number | null; clicks: number; impressions: number; currency: string }>()
  for (const row of campaigns) {
    const key = adFormat(row.campaign_type) + ' · ' + row.currency
    const total = groups.get(key) ?? { spend: 0, sales: 0, orders: 0, clicks: 0, impressions: 0, currency: row.currency }
    total.spend += Number(row.spend)
    // A missing attribution row invalidates the combined sales and ratios, but not spend.
    total.sales = total.sales == null || row.sales == null ? null : total.sales + Number(row.sales)
    total.orders = total.orders == null || row.orders == null ? null : total.orders + Number(row.orders)
    total.clicks += Number(row.clicks)
    total.impressions += Number(row.impressions)
    groups.set(key, total)
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{language === 'it' ? 'Risultati per formato e valuta' : 'Performance by format and currency'}</CardTitle>
        <CardDescription className="text-xs">{language === 'it'
          ? 'Report disponibili. Sponsored Products usa 7 giorni per Seller e 14 per Vendor. Gli altri formati seguono il report Amazon.'
          : 'Reported data. Sponsored Products uses 7 days for Sellers and 14 for Vendors. Other formats follow the Amazon report.'}</CardDescription>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
          <thead><tr className="border-b text-xs text-muted-foreground">
            {[t('reports.context.type'), t('reports.spend'), t('campaign.sales'), t('campaign.orders'), t('reports.impressions'), t('reports.clicks'), 'ROAS', 'ACoS'].map(label =>
              <th key={label} scope="col" className="pb-2 pr-4 font-medium first:text-left">{label}</th>)}
          </tr></thead>
          <tbody>
            {Array.from(groups).sort(([a], [b]) => a.localeCompare(b)).map(([key, row]) => (
              <tr key={key} className="border-b last:border-0 [&>*]:py-2 [&>*]:pr-4">
                <th scope="row" className="text-left font-medium">{key}</th>
                <td>{formatCurrency(row.spend, row.currency)}</td>
                <td>{row.sales == null ? '—' : formatCurrency(row.sales, row.currency)}</td>
                <td>{row.orders == null ? '—' : formatNumber(row.orders)}</td>
                <td>{formatNumber(row.impressions)}</td>
                <td>{formatNumber(row.clicks)}</td>
                <td>{row.sales != null && row.spend > 0 ? formatDecimal(row.sales / row.spend) + '×' : '—'}</td>
                <td>{row.sales != null && row.sales > 0 ? formatDecimal(row.spend / row.sales * 100, 1) + '%' : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  )
}

const CAMPAIGN_STATE_KEYS: Record<string, string> = {
  enabled: 'advertising.stateEnabled',
  paused: 'advertising.statePaused',
  archived: 'advertising.stateArchived',
}

function CampaignStateBadge({ state }: { state: string }) {
  const { t } = useTranslation()
  if (!state) return <span className="text-muted-foreground">{t('advertising.acosNotAvailable')}</span>
  const normalized = state.toLowerCase()
  const variant = normalized === 'enabled' ? 'success' : normalized === 'paused' ? 'secondary' : 'destructive'
  const key = CAMPAIGN_STATE_KEYS[normalized]
  return (
    <Badge variant={variant} className="text-[10px]">
      {key ? t(key) : state}
    </Badge>
  )
}

function CampaignTable({
  campaigns,
  dateRange,
  title,
  description,
  icon: Icon,
  emptyMessage,
}: {
  campaigns: CampaignInsight[]
  dateRange: { start: string; end: string }
  title: string
  description: string
  icon: React.ElementType
  emptyMessage: string
}) {
  const { t } = useTranslation()
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <Icon className="h-4 w-4 text-muted-foreground" />
          <CardTitle className="text-base">{title}</CardTitle>
          <Badge variant="outline">{campaigns.length}</Badge>
        </div>
        <CardDescription className="text-xs">{description}</CardDescription>
      </CardHeader>
      <CardContent>
        {campaigns.length === 0 ? (
          <p className="py-8 text-center text-sm text-muted-foreground">{emptyMessage}</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b text-left text-xs text-muted-foreground">
                  <th className="pb-2 pr-4 font-medium">{t('reports.campaign')}</th>
                  <th className="pb-2 pr-4 font-medium">{t('reports.context.type')}</th>
                  <th className="pb-2 pr-4 font-medium">{t('reports.status')}</th>
                  <th className="pb-2 pr-4 font-medium text-right">{t('reports.spend')}</th>
                  <th className="pb-2 pr-4 font-medium text-right">{t('campaign.sales')}</th>
                  <th className="pb-2 pr-4 font-medium text-right">{t('campaign.orders')}</th>
                  <th className="pb-2 pr-4 font-medium text-right">{t('reports.impressions')}</th>
                  <th className="pb-2 pr-4 font-medium text-right">{t('reports.clicks')}</th>
                  <th className="pb-2 pr-4 font-medium text-right">ROAS</th>
                  <th className="pb-2 pr-4 font-medium text-right">ACoS</th>
                  <th className="pb-2 font-medium text-right">CTR</th>
                </tr>
              </thead>
              <tbody>
                {campaigns.map((c) => {
                  return (
                  <tr key={`${c.account_id}/${c.campaign_id}`} className="border-b border-border/40 last:border-0">
                    <td className="py-2.5 pr-4 font-medium max-w-[200px]">
                      <CampaignLink accountId={c.account_id} campaignId={c.campaign_id} name={c.campaign_name} dateRange={dateRange} />
                    </td>
                    <td className="py-2.5 pr-4"><CampaignTypeLabel type={c.campaign_type} /></td>
                    <td className="py-2.5 pr-4"><CampaignStateBadge state={c.state} /></td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">{formatCurrency(Number(c.spend), c.currency)}</td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">{c.sales == null ? '—' : formatCurrency(Number(c.sales), c.currency)}</td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">{c.orders == null ? '—' : formatNumber(c.orders)}</td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">{formatNumber(Number(c.impressions))}</td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">{formatNumber(Number(c.clicks))}</td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">
                      {c.sales == null || c.roas == null || Number(c.spend) <= 0 ? (
                        '—'
                      ) : (
                        <span className={cn(Number(c.roas) >= 1 ? 'text-emerald-600' : 'text-rose-600')}>
                          {formatDecimal(Number(c.roas))}×
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 pr-4 text-right tabular-nums">
                      {c.sales == null || c.acos == null || Number(c.sales) <= 0 ? (
                        '—'
                      ) : (
                        <span className={cn(Number(c.acos) <= 30 ? 'text-emerald-600' : Number(c.acos) <= 50 ? 'text-amber-600' : 'text-rose-600')}>
                          {formatDecimal(Number(c.acos), 1)}%
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 text-right tabular-nums">
                      {c.ctr != null && Number(c.impressions) > 0 ? formatDecimal(Number(c.ctr), 2) + '%' : '—'}
                    </td>
                  </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

export default function Advertising() {
  const { t, language } = useTranslation()
  const navigate = useNavigate()
  const { datePreset, customStartDate, customEndDate, accountIds, resetDashboard, campaignPrivacy } = useFilterStore()
  const dateRange = getFilterDateRange({ datePreset, customStartDate, customEndDate })

  const { data, isLoading, isError } = useQuery<AdvertisingInsights>({
    queryKey: ['advertising-insights', dateRange, accountIds],
    queryFn: () => analyticsApi.getAdvertisingInsights({
      start_date: dateRange.start,
      end_date: dateRange.end,
      account_ids: accountIds.length > 0 ? accountIds : undefined,
    }),
  })

  const { data: accountsList = [] } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  const scopedAccounts = accountIds.length > 0
    ? accountsList.filter((account) => accountIds.includes(account.id))
    : accountsList
  const adsStates = scopedAccounts.map(resolveAdsState)
  const okAdsAccounts = adsStates.filter((state) => state === 'ok').length
  const showNoAdsBanner = scopedAccounts.length > 0 && okAdsAccounts === 0
  const showPartialAdsBanner = !showNoAdsBanner && okAdsAccounts < scopedAccounts.length && scopedAccounts.length > 0

  const hasAdsData =
    !!data?.campaigns?.length ||
    data?.coverage === 'full' ||
    (data?.total_impressions || 0) > 0 ||
    (data?.total_spend || 0) > 0 ||
    (data?.top_campaigns?.length || 0) > 0
  // Nothing connected and nothing to show: explain we're waiting on Amazon Ads
  // API approval instead of rendering zeroed KPIs and empty tables.
  const showAdsAwaitingState = !hasAdsData && !data?.ads_data_from && okAdsAccounts === 0
  // Credentials are fine but no rows yet: either the first sync hasn't landed,
  // or data exists outside the selected window (ads_data_from tells us which).
  const showFirstSyncState = !hasAdsData && !showAdsAwaitingState
  const adsDataFrom = data?.ads_data_from
  // Ranking campaigns that never served as "best performing" is misleading.
  const deliveredTopCampaigns = (data?.top_campaigns || []).filter(
    (c) => Number(c.spend) > 0 || Number(c.sales) > 0 || Number(c.impressions) > 0
  )

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-96">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-3xl font-bold tracking-tight">{t('advertising.title')}</h1>
          <p className="text-muted-foreground">
            {accountIds.length > 0 ? t('advertising.subtitleAccount') : t('advertising.subtitle')}
          </p>
        </div>
        <FilterBar onReset={resetDashboard}>
          <DateRangeFilter />
          <AccountFilter />
        </FilterBar>
      </div>

      <AdsRefresh accounts={scopedAccounts} />
      {data?.campaigns?.some(row => row.sales == null || row.orders == null) &&
        <Alert><AlertDescription>{t('analytics.incompleteAttribution')}</AlertDescription></Alert>}
      {data?.coverage === 'partial' && <Alert><AlertDescription>{t('analytics.adsCoverage.partial')}</AlertDescription></Alert>}
      {showNoAdsBanner && showAdsAwaitingState && (
        <Alert variant="warning">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>{t('advertising.noAdsConnectionsTitle')}</AlertTitle>
          <AlertDescription>
            {t('advertising.noAdsConnectionsDesc')}{' '}
            <Link to="/accounts" className="font-medium underline">
              {t('advertising.openAccounts')}
            </Link>
          </AlertDescription>
        </Alert>
      )}
      {showPartialAdsBanner && data?.coverage !== 'full' && (
        <Alert>
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>{t('advertising.partialAdsConnectionsTitle')}</AlertTitle>
          <AlertDescription>
            {t('advertising.partialAdsConnectionsDesc')}{' '}
            <Link to="/accounts" className="font-medium underline">
              {t('advertising.openAccounts')}
            </Link>
          </AlertDescription>
        </Alert>
      )}

      {isError ? (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertDescription>{t('advertising.loadError')}</AlertDescription>
        </Alert>
      ) : showAdsAwaitingState ? (
        <EmptyState
          icon={Megaphone}
          title={t('advertising.awaitingApprovalTitle')}
          description={t('advertising.awaitingApprovalDesc')}
          nextStep={t('advertising.awaitingApprovalNextStep')}
          action={
            <Link to="/accounts" className="text-sm font-medium underline">
              {t('advertising.openAccounts')}
            </Link>
          }
        />
      ) : showFirstSyncState ? (
        <EmptyState
          icon={Megaphone}
          title={adsDataFrom === null ? t('advertising.firstSyncTitle') : t('advertising.noDataInPeriodTitle')}
          description={adsDataFrom === null ? t('advertising.firstSyncDesc') : t('advertising.noDataInPeriodDesc')}
          nextStep={
            adsDataFrom
              ? t('advertising.dataAvailableFrom', { date: formatLocalizedDate(adsDataFrom, language) })
              : undefined
          }
        />
      ) : (
        <>
      {/* KPI Overview */}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        {/* A missing conversion is not a measured zero. */}
        <MetricCard label={t('advertising.totalSpend')} value={data?.total_spend != null && data.currency ? formatCurrency(data.total_spend, data.currency) : "—"} icon={DollarSign} />
        <MetricCard label={t('campaign.sales')} value={data?.total_sales != null && data.currency ? formatCurrency(data.total_sales, data.currency) : "—"} icon={ShoppingCart} />
        <MetricCard label={t('campaign.orders')} value={data?.total_orders != null ? formatNumber(data.total_orders) : "—"} icon={ShoppingBag} />
        <MetricCard label="ROAS" value={data?.total_sales != null && data.overall_roas != null ? formatDecimal(Number(data.overall_roas)) + '×' : "—"} icon={Target} />
        <MetricCard label="ACoS" value={data?.total_sales != null && data.overall_acos != null ? `${formatDecimal(Number(data.overall_acos), 1)}%` : "—"} icon={Megaphone} />
        <MetricCard label="CTR" value={data?.overall_ctr != null ? `${formatDecimal(Number(data.overall_ctr), 2)}%` : '—'} icon={MousePointerClick} />
        <MetricCard label={t('advertising.impressions')} value={formatNumber(data?.total_impressions || 0)} icon={Eye} />
        <MetricCard label={t('reports.clicks')} value={data?.total_clicks == null ? '—' : formatNumber(data.total_clicks)} icon={MousePointerClick} />
      </div>

      {!!data?.campaigns?.length && <FormatTotals campaigns={data.campaigns} />}

      {/* Recommendations */}
      {data?.recommendations && data.recommendations.length > 0 && (
        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <Lightbulb className="h-4 w-4 text-amber-500" />
              <CardTitle className="text-base">{t('advertising.recommendations')}</CardTitle>
            </div>
          </CardHeader>
          <CardContent>
            <ul className="space-y-2">
              {data.recommendations.map((rec) => (
                <li key={rec.code} className="flex items-start gap-2 text-sm text-muted-foreground">
                  <span className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" />
                  {localizeRecommendation(rec, t)}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {/* Campaign Tables */}
      <div className="grid gap-6 lg:grid-cols-1">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {!!data?.campaigns?.length && (
            <select
              value="" aria-label={t('campaign.viewAll')}
              className="h-9 max-w-full rounded-md border bg-background px-2 text-sm font-medium sm:max-w-sm"
              onChange={event => {
                const campaign = data.campaigns[Number(event.target.value)]
                if (campaign) navigate(campaignDetailPath(campaign.account_id, campaign.campaign_id, dateRange))
              }}
            >
              <option value="" disabled>{t('campaign.viewAll')} ({data.campaigns.length})</option>
              {data.campaigns.map((c, index) => (
                <option key={`${c.account_id}/${c.campaign_id}`} value={index}>
                  {campaignPrivacy ? t('campaign.alias', { code: campaignAlias(c.account_id, c.campaign_id) }) : c.campaign_name || c.campaign_id}
                </option>
              ))}
            </select>
          )}
          <CampaignPrivacyToggle />
        </div>
        <CampaignTable
          campaigns={deliveredTopCampaigns}
          dateRange={dateRange}
          title={t('advertising.topCampaigns')}
          description={t('advertising.topCampaignsDesc')}
          icon={TrendingUp}
          emptyMessage={t('advertising.noCampaignDelivery')}
        />
        <CampaignTable
          campaigns={data?.underperforming_campaigns || []}
          dateRange={dateRange}
          title={t('advertising.underperforming')}
          description={t('advertising.underperformingDesc')}
          icon={AlertTriangle}
          emptyMessage={t('advertising.noUnderperforming')}
        />
      </div>
        </>
      )}
    </div>
  )
}
