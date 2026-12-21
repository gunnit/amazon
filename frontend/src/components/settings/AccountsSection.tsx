import { AdsRefresh, hasImportWarning } from '@/components/AdsRefresh'
import { QueryError } from '@/components/QueryError'
import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  AlertTriangle,
  Check,
  Clock,
  Edit,
  ExternalLink,
  Eye,
  History,
  KeyRound,
  Link2,
  Loader2,
  Megaphone,
  Plus,
  RefreshCw,
  Search,
  Store,
  Trash2,
} from 'lucide-react'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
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
import { useToast } from '@/components/ui/use-toast'
import { VendorReconnectControl } from './VendorReconnectControl'
import { useAuthStore } from '@/store/authStore'
import { SecretRotationBanner } from '@/components/SecretRotationBanner'
import { StaleDataBanner } from '@/components/StaleDataBanner'
import { cn, formatDate } from '@/lib/utils'
import { isPlaceholderAccountName } from '@/lib/accountNaming'
import { accountsApi, authApi } from '@/services/api'
import { useTranslation } from '@/i18n'
import { docHref } from '@/components/docs/registry'
import { apiErrorDetail } from '@/lib/apiError'
import type {
  AccountSummary,
  AccountType,
  AdsConnectionState,
  AdvertisingProfile,
  AmazonAccount,
  ApiKeysResponse,
  BackfillStatus,
  SyncStatus,
  VendorReconnectCandidate,
} from '@/types'

type ConnectionMode = 'manual' | 'ads'
type StatusFilter = 'all' | 'connected' | 'partial' | 'missing' | 'error' | 'warning'

type AccountPayload = {
  account_name: string
  account_type: AccountType
  marketplace_id: string
  marketplace_country: string
  refresh_token?: string
  advertising_refresh_token?: string
  advertising_profile_id?: string
}

const marketplaces = [
  { id: 'A1PA6795UKMFR9', country: 'DE', nameKey: 'marketplace.DE' },
  { id: 'APJ6JRA9NG5V4', country: 'IT', nameKey: 'marketplace.IT' },
  { id: 'A1F83G8C2ARO7P', country: 'UK', nameKey: 'marketplace.UK' },
  { id: 'A13V1IB3VIYZZH', country: 'FR', nameKey: 'marketplace.FR' },
  { id: 'A1RKKUPIHCS9HS', country: 'ES', nameKey: 'marketplace.ES' },
]

const adsCountry = (code: string) => code.toUpperCase() === 'GB' ? 'UK' : code.toUpperCase()

function matchesAdsProfile(profile: AdvertisingProfile, account: AmazonAccount | undefined, marketplaceId: string) {
  const market = marketplaces.find((item) => item.id === marketplaceId)
  if (marketplaceId && profile.marketplace_id && profile.marketplace_id !== marketplaceId) return false
  if (market && profile.country_code && adsCountry(profile.country_code) !== market.country) return false
  if (!account) {
    return !!profile.marketplace_id && !!profile.country_code &&
      (profile.account_type === 'seller' || profile.account_type === 'vendor')
  }
  return (!profile.marketplace_id || profile.marketplace_id === account.marketplace_id) &&
    (!profile.country_code || adsCountry(profile.country_code) === adsCountry(account.marketplace_country)) &&
    (!profile.account_type || profile.account_type === account.account_type)
}

/** Prefer the structured code over Amazon's raw text; fall back to a generic line. */
function translateCode(
  t: (key: string) => string,
  prefix: string,
  code: string | null | undefined,
  fallback = 'generic',
): string {
  const key = code ? `${prefix}.${code}` : ''
  return key && t(key) !== key ? t(key) : t(`${prefix}.${fallback}`)
}

function connectionState(account: AmazonAccount): StatusFilter {
  if (account.sync_status === 'error') return 'error'
  if (account.sync_error_code === 'VENDOR_MARKETPLACE_MISMATCH') return 'partial'
  // Import warnings have their own status. A failed inventory report does not
  // disconnect the account from either Amazon API.
  if (account.has_refresh_token && resolveAdsState(account) === 'ok') {
    return 'connected'
  }
  if (account.has_refresh_token || account.has_advertising_refresh_token || account.advertising_profile_id) {
    return 'partial'
  }
  return 'missing'
}

function resolveAdsState(account: AmazonAccount): AdsConnectionState {
  if (account.ads_connection_state) return account.ads_connection_state
  if (account.has_ads_client_credentials === false) return 'missing_client_credentials'
  if (!account.has_advertising_refresh_token) return 'missing_refresh_token'
  if (!account.advertising_profile_id) return 'missing_profile'
  return 'ok'
}

function StatusBadge({ status, hasWarning = false }: { status: SyncStatus; hasWarning?: boolean }) {
  const { t } = useTranslation()
  if (status === 'success' && hasWarning) {
    return (
      <Badge
        variant="outline"
        className="gap-1 whitespace-nowrap border-amber-300 text-amber-700 dark:border-amber-700 dark:text-amber-400"
      >
        <AlertTriangle className="h-3 w-3" />
        {t('accounts.status.syncedWithWarnings')}
      </Badge>
    )
  }
  const config = {
    success: { label: t('accounts.status.synced'), icon: Check, className: 'bg-emerald-500 text-white' },
    syncing: { label: t('accounts.status.syncing'), icon: Loader2, className: 'bg-blue-500 text-white' },
    error: { label: t('accounts.status.error'), icon: AlertCircle, className: '' },
    pending: { label: t('accounts.status.pending'), icon: Clock, className: '' },
  }[status]
  const Icon = config.icon

  return (
    <Badge
      variant={status === 'error' ? 'destructive' : status === 'pending' ? 'outline' : 'secondary'}
      className={cn('gap-1 whitespace-nowrap', config.className)}
    >
      <Icon className={cn('h-3 w-3', status === 'syncing' && 'animate-spin')} />
      {config.label}
    </Badge>
  )
}

function BackfillBadge({ account }: { account: AmazonAccount }) {
  const { t } = useTranslation()
  const status = account.last_backfill_status as BackfillStatus | null | undefined
  if (!status) {
    return (
      <Badge variant="outline" className="gap-1 whitespace-nowrap text-muted-foreground">
        {t('accounts.backfill.never')}
      </Badge>
    )
  }
  const config: Record<BackfillStatus, { label: string; icon: typeof Check; className?: string; variant?: 'destructive' | 'outline' | 'secondary' }> = {
    running: { label: t('accounts.backfill.running'), icon: Loader2, className: 'bg-blue-500 text-white', variant: 'secondary' },
    success: { label: t('accounts.backfill.success'), icon: Check, className: 'bg-emerald-500 text-white', variant: 'secondary' },
    partial: { label: t('accounts.backfill.partial'), icon: AlertTriangle, variant: 'outline', className: 'border-amber-300 text-amber-700 dark:border-amber-700 dark:text-amber-400' },
    error: { label: t('accounts.backfill.error'), icon: AlertCircle, variant: 'destructive' },
  }
  const { label, icon: Icon, className, variant } = config[status]
  const tooltipParts = [
    account.last_backfill_range_start && account.last_backfill_range_end
      ? `${account.last_backfill_range_start} → ${account.last_backfill_range_end}`
      : null,
    account.last_backfill_records != null ? `${account.last_backfill_records} rec` : null,
    account.last_backfill_error || null,
  ].filter(Boolean)
  return (
    <Badge variant={variant} className={cn('gap-1 whitespace-nowrap', className)} title={tooltipParts.join(' · ') || undefined}>
      <Icon className={cn('h-3 w-3', status === 'running' && 'animate-spin')} />
      {label}
    </Badge>
  )
}

function CredentialBadge({
  connected,
  label,
}: {
  connected: boolean
  label: string
}) {
  return connected ? (
    <Badge className="gap-1 whitespace-nowrap bg-emerald-500 text-white">
      <Check className="h-3 w-3" />
      {label}
    </Badge>
  ) : (
    <Badge variant="outline" className="gap-1 whitespace-nowrap border-amber-300 text-amber-700 dark:border-amber-700 dark:text-amber-400">
      <AlertTriangle className="h-3 w-3" />
      {label}
    </Badge>
  )
}

function SpApiStateBadge({ account }: { account: AmazonAccount }) {
  const { t } = useTranslation()
  if (account.sync_error_code === 'VENDOR_MARKETPLACE_MISMATCH') {
    return <CredentialBadge connected={false} label={t('accounts.marketplaceMismatch')} />
  }
  return <CredentialBadge connected={account.has_refresh_token} label={account.has_refresh_token ? t('accounts.connected') : t('accounts.missing')} />
}

function AdsStateBadge({ account }: { account: AmazonAccount }) {
  const { t } = useTranslation()
  const state = resolveAdsState(account)
  const label = t(`accounts.adsState.${state}`)
  const detail = account.ads_connection_detail || undefined
  if (state === 'ok') {
    return (
      <Badge className="gap-1 whitespace-nowrap bg-emerald-500 text-white" title={detail}>
        <Check className="h-3 w-3" />
        {label}
      </Badge>
    )
  }
  const isAuthFailure = state === 'auth_failure'
  return (
    <Badge
      variant="outline"
      className={cn(
        'gap-1 whitespace-nowrap',
        isAuthFailure
          ? 'border-red-300 text-red-700 dark:border-red-700 dark:text-red-400'
          : 'border-amber-300 text-amber-700 dark:border-amber-700 dark:text-amber-400',
      )}
      title={detail}
    >
      <AlertTriangle className="h-3 w-3" />
      {label}
    </Badge>
  )
}

function AccountDialog({
  open,
  mode,
  account,
  accounts,
  guardVendorToken,
  onOpenChange,
}: {
  open: boolean
  mode: ConnectionMode
  account: AmazonAccount | null
  accounts: AmazonAccount[]
  guardVendorToken: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const [accountName, setAccountName] = useState(account?.account_name || '')
  const [accountType, setAccountType] = useState<AccountType>(account?.account_type || 'seller')
  const [marketplace, setMarketplace] = useState(account?.marketplace_id || '')
  const [spToken, setSpToken] = useState('')
  const [adsToken, setAdsToken] = useState('')
  const [adsClientId, setAdsClientId] = useState('')
  const [adsClientSecret, setAdsClientSecret] = useState('')
  const [selectedAccountId, setSelectedAccountId] = useState(account?.id || 'new')
  const [selectedProfileId, setSelectedProfileId] = useState('')
  const [lookupStarted, setLookupStarted] = useState(false)

  const selectedMarketplace = marketplaces.find((item) => item.id === marketplace)
  const targetAccount = accounts.find((item) => item.id === selectedAccountId)

  const { data: savedApiKeys } = useQuery<ApiKeysResponse>({
    queryKey: ['api-keys'],
    queryFn: () => authApi.getApiKeys(),
  })

  const createMutation = useMutation({
    mutationFn: (data: AccountPayload) => accountsApi.create(data as Partial<AmazonAccount>),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['accounts'] })
      queryClient.invalidateQueries({ queryKey: ['accounts-summary'] })
      toast({ title: t('accounts.saved') })
      onOpenChange(false)
    },
    onError: () => {
      toast({ variant: 'destructive', title: t('accounts.saveFailed') })
    },
  })

  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: string; data: Partial<AccountPayload> }) =>
      accountsApi.update(id, data as Partial<AmazonAccount>),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['accounts'] })
      queryClient.invalidateQueries({ queryKey: ['accounts-summary'] })
      toast({ title: t('accounts.saved') })
      onOpenChange(false)
    },
    onError: (error) => {
      toast({ variant: 'destructive', title: t('accounts.saveFailed'), description: apiErrorDetail(error, t) })
    },
  })

  const profilesMutation = useMutation({
    mutationFn: () => accountsApi.listAdvertisingProfiles({
      refresh_token: adsToken || undefined,
      account_id: account?.id,
      marketplace_country: selectedMarketplace?.country || targetAccount?.marketplace_country,
      client_id: adsClientId || undefined,
      client_secret: adsClientSecret || undefined,
    }),
    onSuccess: () => toast({ title: t('accounts.adsProfilesLoaded') }),
    onError: (error: unknown) => {
      toast({
        variant: 'destructive',
        title: t('accounts.adsProfilesFailed'),
        description: apiErrorDetail(error, t),
      })
    },
  })

  const profiles = profilesMutation.data ?? []
  const canLink = (profile: AdvertisingProfile) =>
    (selectedAccountId === 'new' || !!targetAccount) && matchesAdsProfile(profile, targetAccount, marketplace)
  const profile = profiles.find((item) =>
    item.profile_id === (selectedProfileId || targetAccount?.advertising_profile_id) && canLink(item)
  )
  // An existing token belongs to the original account. Never transfer a listing
  // obtained with that token to another account or a new Ads-only account.
  const hasToken = !!adsToken || (!!account?.has_advertising_refresh_token && targetAccount?.id === account.id)
  const tokenOnly = !!adsToken && !lookupStarted && !!account?.advertising_profile_id &&
    targetAccount?.id === account.id && marketplace === account.marketplace_id
  const canSaveAds = tokenOnly || (hasToken && !!profile)
  const resetProfiles = () => {
    profilesMutation.reset()
    setSelectedProfileId('')
  }

  const save = () => {
    if (mode === 'ads') {
      if (!canSaveAds) return
      if (targetAccount) {
        updateMutation.mutate({
          id: targetAccount.id,
          data: {
            advertising_refresh_token: adsToken || undefined,
            advertising_profile_id: profile?.profile_id,
          },
        })
        return
      }
      if (!profile || !profile.marketplace_id || !profile.country_code) return
      createMutation.mutate({
        account_name: profile.account_name || t('accounts.adsOnlyAccount'),
        account_type: (profile.account_type === 'vendor' ? 'vendor' : 'seller'),
        marketplace_id: profile.marketplace_id,
        marketplace_country: profile.country_code,
        advertising_refresh_token: adsToken || undefined,
        advertising_profile_id: profile.profile_id,
      })
      return
    }

    if (!selectedMarketplace) return
    const payload: AccountPayload = {
      account_name: accountName,
      account_type: accountType,
      marketplace_id: selectedMarketplace.id,
      marketplace_country: selectedMarketplace.country,
      refresh_token: guardVendorToken ? undefined : spToken || undefined,
    }
    if (account) {
      updateMutation.mutate({ id: account.id, data: payload })
    } else {
      createMutation.mutate(payload)
    }
  }

  const isSaving = createMutation.isPending || updateMutation.isPending
  const title = mode === 'ads'
    ? t('accounts.connectAds')
    : account
      ? t('accounts.editAccount')
      : t('accounts.addAccountManually')

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {mode === 'ads' ? t('accounts.adsFlowDesc') : t('accounts.spFlowDesc')}
          </DialogDescription>
        </DialogHeader>

        {mode !== 'ads' ? (
          <div className="space-y-4">
            {savedApiKeys && !(savedApiKeys.sp_api_client_id && savedApiKeys.has_client_secret) && (
              <Alert variant="warning">
                <AlertTriangle className="h-4 w-4" />
                <AlertTitle>{t('accounts.spKeysMissingTitle')}</AlertTitle>
                <AlertDescription>
                  {t('accounts.spKeysMissingDesc')}{' '}
                  <Link to="/settings?tab=amazon-api" className="font-medium underline">
                    {t('settings.tabAmazonApi')}
                  </Link>
                </AlertDescription>
              </Alert>
            )}
            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('accounts.dialog.accountName')}</Label>
                <Input value={accountName} onChange={(e) => setAccountName(e.target.value)} />
              </div>
              <div className="space-y-2">
                <Label>{t('accounts.dialog.accountType')}</Label>
                <Select value={accountType} onValueChange={(value: AccountType) => setAccountType(value)}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="seller">{t('accounts.dialog.seller')}</SelectItem>
                    <SelectItem value="vendor">{t('accounts.dialog.vendor')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="space-y-2">
              <Label>{t('accounts.dialog.marketplace')}</Label>
              <Select value={marketplace} onValueChange={setMarketplace}>
                <SelectTrigger><SelectValue placeholder={t('accounts.dialog.selectMarketplace')} /></SelectTrigger>
                <SelectContent>
                  {marketplaces.map((item) => (
                    <SelectItem key={item.id} value={item.id}>
                      {t(item.nameKey)} ({item.country})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            {guardVendorToken ? (
              <p className="text-sm text-muted-foreground">{t('accounts.vendorReconnect.manualHint')}</p>
            ) : <div className="space-y-2">
              <Label>{t('accounts.dialog.refreshToken')}</Label>
              <Input
                type="password"
                value={spToken}
                onChange={(e) => setSpToken(e.target.value)}
                placeholder={account?.has_refresh_token ? t('accounts.keepExistingToken') : 'Atzr|...'}
              />
              <p className="text-xs text-muted-foreground">{t('accounts.dialog.refreshTokenHelp')}</p>
            </div>}
          </div>
        ) : (
          <div className="space-y-4">
            <Alert>
              <Megaphone className="h-4 w-4" />
              <AlertTitle>{t('accounts.adsSeparateTitle')}</AlertTitle>
              <AlertDescription>{t('accounts.adsSeparateDesc')}</AlertDescription>
            </Alert>
            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('accounts.adsRefreshToken')}</Label>
                <Input
                  type="password"
                  value={adsToken}
                  onChange={(e) => { resetProfiles(); setSelectedAccountId(account?.id || 'new'); setAdsToken(e.target.value) }}
                  placeholder={account?.has_advertising_refresh_token ? t('accounts.keepExistingToken') : 'Atzr|...'}
                />
              </div>
              <div className="space-y-2">
                <Label>{t('accounts.dialog.marketplace')}</Label>
                <Select value={marketplace} onValueChange={(id) => { resetProfiles(); setMarketplace(id) }}>
                  <SelectTrigger><SelectValue placeholder={t('accounts.scanAllRegions')} /></SelectTrigger>
                  <SelectContent>
                    {marketplaces.map((item) => (
                      <SelectItem key={item.id} value={item.id}>
                        {t(item.nameKey)} ({item.country})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('accounts.adsClientId')}</Label>
                <Input value={adsClientId} onChange={(e) => { resetProfiles(); setAdsClientId(e.target.value) }} placeholder={t('accounts.optionalIfConfigured')} />
              </div>
              <div className="space-y-2">
                <Label>{t('accounts.adsClientSecret')}</Label>
                <Input type="password" value={adsClientSecret} onChange={(e) => { resetProfiles(); setAdsClientSecret(e.target.value) }} placeholder={t('accounts.optionalIfConfigured')} />
              </div>
            </div>
            <Button
              type="button"
              variant="outline"
              onClick={() => { setLookupStarted(true); setSelectedProfileId(''); profilesMutation.mutate() }}
              disabled={profilesMutation.isPending || !hasToken}
            >
              {profilesMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Search className="mr-2 h-4 w-4" />}
              {t('accounts.listAdsProfiles')}
            </Button>

            {profiles.length > 0 && (
              <div className="space-y-3">
                <div className="space-y-2">
                  <Label>{t('accounts.advertisingProfile')}</Label>
                  <Select value={profile?.profile_id ?? ''} onValueChange={setSelectedProfileId}>
                    <SelectTrigger aria-label={t('accounts.advertisingProfile')}>
                      <SelectValue placeholder={t('accounts.chooseAdsProfile')} />
                    </SelectTrigger>
                    <SelectContent>
                      {profiles.map((item) => (
                        <SelectItem key={item.profile_id} value={item.profile_id} disabled={!canLink(item)}>
                          {[item.account_name, item.profile_id, item.country_code || t('accounts.unknownMarketplace'), item.account_type].filter(Boolean).join(' · ')}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {profiles.some((item) => !canLink(item)) && (
                    <p className="text-xs text-muted-foreground">{t('accounts.incompatibleAdsProfile')}</p>
                  )}
                </div>
                <div className="space-y-2">
                  <Label>{t('accounts.linkToAccount')}</Label>
                  <Select value={selectedAccountId} disabled={!adsToken}
                    onValueChange={(id) => { setSelectedProfileId(''); setSelectedAccountId(id) }}>
                    <SelectTrigger aria-label={t('accounts.linkToAccount')}><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="new">{t('accounts.createAdsOnlyAccount')}</SelectItem>
                      {accounts.map((item) => (
                        <SelectItem key={item.id} value={item.id}>
                          {item.account_name} - {item.marketplace_country}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
            )}
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            {t('common.cancel')}
          </Button>
          <Button type="button" onClick={save} disabled={isSaving || (mode === 'ads' && !canSaveAds)}>
            {isSaving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {t('common.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function ConnectAmazonDialog({
  open,
  account,
  onOpenChange,
}: {
  open: boolean
  account: AmazonAccount | null
  onOpenChange: (open: boolean) => void
}) {
  const { t } = useTranslation()
  const { toast } = useToast()
  const [accountName, setAccountName] = useState(account?.account_name || '')
  const [accountType, setAccountType] = useState<AccountType>(account?.account_type || 'seller')
  const [marketplace, setMarketplace] = useState(account?.marketplace_id || 'APJ6JRA9NG5V4')

  const isReconnect = !!account
  const selectedMarketplace = marketplaces.find((item) => item.id === marketplace)

  const startMutation = useMutation({
    mutationFn: () => accountsApi.startOAuth({
      account_type: accountType,
      marketplace_id: selectedMarketplace!.id,
      marketplace_country: selectedMarketplace!.country,
      account_name: accountName || undefined,
      account_id: account?.id,
    }),
    onSuccess: ({ consent_url }) => {
      window.location.href = consent_url
    },
    onError: (error: unknown) => {
      toast({ variant: 'destructive', title: t('accounts.oauthStartFailed'), description: apiErrorDetail(error, t) })
    },
  })

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>
            {isReconnect ? t('accounts.reconnectSp') : t('accounts.connectAmazon')}
          </DialogTitle>
          <DialogDescription>
            {isReconnect ? t('accounts.oauthReconnectDesc') : t('accounts.connectAmazonDesc')}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {account && <p className="break-words text-sm font-medium">{account.account_name} · {account.marketplace_country}</p>}
          {!isReconnect && (
            <>
              <div className="space-y-2">
                <Label>{t('accounts.dialog.accountName')}</Label>
                <Input
                  value={accountName}
                  onChange={(e) => setAccountName(e.target.value)}
                  placeholder={t('accounts.oauthNamePlaceholder')}
                />
              </div>
              <div className="grid gap-4 md:grid-cols-2">
                <div className="space-y-2">
                  <Label>{t('accounts.dialog.accountType')}</Label>
                  <Select value={accountType} onValueChange={(value: AccountType) => setAccountType(value)}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="seller">{t('accounts.dialog.seller')}</SelectItem>
                      <SelectItem value="vendor">{t('accounts.dialog.vendor')}</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-2">
                  <Label>{t('accounts.dialog.marketplace')}</Label>
                  <Select value={marketplace} onValueChange={setMarketplace}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {marketplaces.map((item) => (
                        <SelectItem key={item.id} value={item.id}>
                          {t(item.nameKey)} ({item.country})
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
            </>
          )}
          <p className="text-xs text-muted-foreground">{t('accounts.oauthHelp')}</p>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            {t('common.cancel')}
          </Button>
          <Button
            type="button"
            onClick={() => startMutation.mutate()}
            disabled={startMutation.isPending || !selectedMarketplace}
          >
            {startMutation.isPending
              ? <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              : <ExternalLink className="mr-2 h-4 w-4" />}
            {t('accounts.oauthContinue')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function AccountsSection({ embedded = false }: { embedded?: boolean }) {
  const { t, language } = useTranslation()
  const organization = useAuthStore((state) => state.organization)
  const canManageVendor = organization?.my_role === 'admin'
  const { toast } = useToast()
  const queryClient = useQueryClient()
  const [dialogMode, setDialogMode] = useState<ConnectionMode | null>(null)
  const [selectedAccount, setSelectedAccount] = useState<AmazonAccount | null>(null)
  const [detailsAccountId, setDetailsAccountId] = useState<string | null>(null)
  const [oauthDialogOpen, setOauthDialogOpen] = useState(false)
  const [oauthAccount, setOauthAccount] = useState<AmazonAccount | null>(null)
  const [marketplaceFilter, setMarketplaceFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [typeFilter, setTypeFilter] = useState<'all' | AccountType>('all')
  const [searchParams, setSearchParams] = useSearchParams()

  // Landing back from the Amazon consent page (backend callback redirect).
  useEffect(() => {
    const amazonStatus = searchParams.get('amazon_status')
    if (!amazonStatus) return
    if (amazonStatus === 'vendor_verification_pending') {
      toast({ title: t('accounts.vendorReconnect.pending'), description: searchParams.get('account') || undefined })
      queryClient.invalidateQueries({ queryKey: ['vendor-reconnect'] })
    } else if (amazonStatus === 'connected') {
      toast({
        title: t('accounts.oauthSuccessTitle'),
        description: searchParams.get('account') || undefined,
      })
      queryClient.invalidateQueries({ queryKey: ['accounts'] })
      queryClient.invalidateQueries({ queryKey: ['accounts-summary'] })
    } else {
      const reason = searchParams.get('reason')
      if (reason === 'vendor_reconnect_inactive' || reason === 'vendor_reconnect_expired' || reason === 'missing_partner_id') {
        void queryClient.invalidateQueries({ queryKey: ['vendor-reconnect'] })
        void queryClient.invalidateQueries({ queryKey: ['accounts'] })
      }
      toast({
        variant: 'destructive',
        title: t('accounts.oauthErrorTitle'),
        description: translateCode(t, 'accounts.oauthError', reason),
      })
    }
    const nextParams = new URLSearchParams(searchParams)
    nextParams.delete('amazon_status')
    nextParams.delete('account')
    nextParams.delete('reason')
    setSearchParams(nextParams, { replace: true })
  }, [searchParams, setSearchParams, queryClient, t, toast])

  const openOAuthDialog = (account: AmazonAccount | null = null) => {
    setDetailsAccountId(null)
    setOauthAccount(account)
    setOauthDialogOpen(true)
  }

  const renderSpApiStatus = (account: AmazonAccount) => {
    const badge = <SpApiStateBadge account={account} />
    if (account.account_type !== 'vendor' || !canManageVendor) return badge
    return (
      <VendorReconnectControl account={account} organizationId={organization.id} onReconnect={() => openOAuthDialog(account)}>
        {badge}
      </VendorReconnectControl>
    )
  }

  const { data: accounts = [], isLoading, isError } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
    // While any account is syncing/backfilling, poll so its status badge
    // resolves from "Syncing" to "Synced" on its own, without a manual refresh.
    refetchInterval: (query) =>
      (query.state.data ?? []).some(
        (a) => a.sync_status === 'syncing' || a.last_backfill_status === 'running',
      ) ? 8000 : false,
  })

  const detailsAccount = accounts.find(account => account.id === detailsAccountId)

  const { data: summary, isError: summaryError, refetch: retrySummary } = useQuery<AccountSummary>({
    queryKey: ['accounts-summary'],
    queryFn: () => accountsApi.getSummary(),
  })

  const syncMutation = useMutation({
    mutationFn: (id: string) => accountsApi.triggerSync(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['accounts'] })
      toast({ title: t('accounts.syncStarted') })
    },
    onError: () => toast({ variant: 'destructive', title: t('accounts.syncFailed') }),
  })

  const backfillMutation = useMutation({
    mutationFn: (id: string) => accountsApi.triggerBackfill(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['accounts'] })
      toast({ title: t('accounts.backfill.started'), description: t('accounts.backfill.startedDesc') })
    },
    onError: () => toast({ variant: 'destructive', title: t('accounts.backfill.failed') }),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: string) => accountsApi.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['accounts'] })
      queryClient.invalidateQueries({ queryKey: ['accounts-summary'] })
      toast({ title: t('accounts.deleted') })
    },
    onError: () => toast({ variant: 'destructive', title: t('accounts.deleteFailed') }),
  })

  const filteredAccounts = useMemo(() => accounts.filter((account) => {
    if (marketplaceFilter !== 'all' && account.marketplace_country !== marketplaceFilter) return false
    if (typeFilter !== 'all' && account.account_type !== typeFilter) return false
    if (statusFilter === 'warning') return hasImportWarning(account)
    if (statusFilter !== 'all' && connectionState(account) !== statusFilter) return false
    return true
  }), [accounts, marketplaceFilter, statusFilter, typeFilter])

  const marketplaceOptions = Array.from(new Set(accounts.map((account) => account.marketplace_country))).sort()
  const fullConnectionCount = accounts.filter((account) => connectionState(account) === 'connected').length
  const partialConnectionCount = accounts.filter((account) => connectionState(account) === 'partial').length
  const placeholderNamedAccounts = accounts.filter((account) => isPlaceholderAccountName(account.account_name))

  const selectedVendorCandidate = selectedAccount && organization && canManageVendor
    ? queryClient.getQueryData<VendorReconnectCandidate | null>(['vendor-reconnect', organization.id, selectedAccount.id])
    : null
  const guardVendorToken = selectedAccount?.account_type === 'vendor' && selectedAccount.has_refresh_token && (
    selectedAccount.sync_error_code === 'VENDOR_MARKETPLACE_MISMATCH'
    || selectedVendorCandidate?.status === 'pending' || selectedVendorCandidate?.status === 'verified'
  )

  const openDialog = (mode: ConnectionMode, account: AmazonAccount | null = null) => {
    setDetailsAccountId(null)
    setSelectedAccount(account)
    setDialogMode(mode)
  }

  if (isLoading) {
    return (
      <div className="flex h-96 items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </div>
    )
  }

  if (isError) {
    return (
      <Alert variant="destructive">
        <AlertCircle className="h-4 w-4" />
        <AlertTitle>{t('accounts.loadFailed')}</AlertTitle>
        <AlertDescription>{t('accounts.loadFailedDesc')}</AlertDescription>
      </Alert>
    )
  }

  return (
    <div className="space-y-6">
      <SecretRotationBanner />
      <StaleDataBanner />

      <div className="flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
        <div>
          {embedded ? (
            <h2 className="text-2xl font-semibold tracking-tight">{t('accounts.title')}</h2>
          ) : (
            <h1 className="text-3xl font-bold tracking-tight">{t('accounts.title')}</h1>
          )}
          <p className="text-muted-foreground">{t('accounts.subtitle')}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => openOAuthDialog()}>
            <Store className="mr-2 h-4 w-4" />
            {t('accounts.connectAmazon')}
          </Button>
          <Button variant="outline" onClick={() => openDialog('ads')}>
            <Megaphone className="mr-2 h-4 w-4" />
            {t('accounts.connectAds')}
          </Button>
          <Button variant="ghost" onClick={() => openDialog('manual')}>
            <Plus className="mr-2 h-4 w-4" />
            {t('accounts.addAccountManually')}
          </Button>
        </div>
      </div>

      {!embedded && (
        <Alert>
          <Link2 className="h-4 w-4" />
          <AlertTitle>{t('accounts.separateConnectionsTitle')}</AlertTitle>
          <AlertDescription>{t('accounts.separateConnectionsDesc')}</AlertDescription>
        </Alert>
      )}

      {placeholderNamedAccounts.length > 0 && (
        <Alert variant="warning">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>{t('accounts.placeholderNameAlertTitle')}</AlertTitle>
          <AlertDescription>
            {t('accounts.placeholderNameAlertDesc')}
            {' '}
            <span className="font-medium">
              {placeholderNamedAccounts.map((account) => account.account_name).join(', ')}
            </span>
          </AlertDescription>
        </Alert>
      )}

      {summaryError && <QueryError message={t('accounts.summaryError')} retry={retrySummary} />}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Card><CardContent className="pt-5"><div className="text-2xl font-bold">{summary?.total_accounts ?? accounts.length}</div><p className="text-sm text-muted-foreground">{t('accounts.totalAccounts')}</p></CardContent></Card>
        <Card><CardContent className="pt-5"><div className="text-2xl font-bold text-emerald-600">{fullConnectionCount}</div><p className="text-sm text-muted-foreground">{t('accounts.fullConnected')}</p></CardContent></Card>
        <Card><CardContent className="pt-5"><div className="text-2xl font-bold text-amber-600">{partialConnectionCount}</div><p className="text-sm text-muted-foreground">{t('accounts.partialConnected')}</p></CardContent></Card>
        <Card><CardContent className="pt-5"><div className="text-2xl font-bold text-red-600">{summaryError ? '—' : summary?.error_accounts ?? '—'}</div><p className="text-sm text-muted-foreground">{t('accounts.errors')}</p></CardContent></Card>
        <Card><CardContent className="pt-5"><div className="text-2xl font-bold text-amber-600">{accounts.filter(hasImportWarning).length}</div><p className="text-sm text-muted-foreground">{language === 'it' ? 'Import con avvisi' : 'Imports with warnings'}</p></CardContent></Card>
      </div>

      <div className="flex flex-col gap-3 md:flex-row">
        <Select value={marketplaceFilter} onValueChange={setMarketplaceFilter}>
          <SelectTrigger className="md:w-[190px]"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('accounts.allMarketplaces')}</SelectItem>
            {marketplaceOptions.map((country) => <SelectItem key={country} value={country}>{country}</SelectItem>)}
          </SelectContent>
        </Select>
        <Select value={statusFilter} onValueChange={(value: StatusFilter) => setStatusFilter(value)}>
          <SelectTrigger className="md:w-[190px]"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('accounts.allStatuses')}</SelectItem>
            <SelectItem value="connected">{t('accounts.fullConnected')}</SelectItem>
            <SelectItem value="partial">{t('accounts.partialConnected')}</SelectItem>
            <SelectItem value="missing">{t('accounts.missingCredentials')}</SelectItem>
            <SelectItem value="warning">{language === 'it' ? 'Import con avvisi' : 'Imports with warnings'}</SelectItem>
            <SelectItem value="error">{t('accounts.syncFailedStatus')}</SelectItem>
          </SelectContent>
        </Select>
        <Select value={typeFilter} onValueChange={(value: 'all' | AccountType) => setTypeFilter(value)}>
          <SelectTrigger className="md:w-[170px]"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('accounts.allTypes')}</SelectItem>
            <SelectItem value="seller">{t('accounts.dialog.seller')}</SelectItem>
            <SelectItem value="vendor">{t('accounts.dialog.vendor')}</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {accounts.length === 0 ? (
        <div className="rounded-lg border border-dashed p-10 text-center">
          <Store className="mx-auto h-10 w-10 text-muted-foreground" />
          <h3 className="mt-4 text-lg font-semibold">{t('accounts.emptyTitle')}</h3>
          <p className="mx-auto mt-2 max-w-xl text-sm text-muted-foreground">{t('accounts.emptyDesc')}</p>
          <div className="mt-5 flex flex-wrap justify-center gap-2">
            <Button onClick={() => openOAuthDialog()}><Store className="mr-2 h-4 w-4" />{t('accounts.connectAmazon')}</Button>
            <Button variant="outline" onClick={() => openDialog('ads')}><Megaphone className="mr-2 h-4 w-4" />{t('accounts.connectAds')}</Button>
          </div>
        </div>
      ) : (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">{t('accounts.connectedAccounts')}</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t('accounts.accountName')}</TableHead>
                  <TableHead>{t('accounts.marketplace')}</TableHead>
                  <TableHead>{t('accounts.accountType')}</TableHead>
                  <TableHead>{t('accounts.spApiStatus')}</TableHead>
                  <TableHead>{t('accounts.adsStatus')}</TableHead>
                  <TableHead>{t('accounts.advertisingProfile')}</TableHead>
                  <TableHead>{t('accounts.lastSync')}</TableHead>
                  <TableHead>{t('accounts.syncStatus')}</TableHead>
                  <TableHead>{t('accounts.backfill.column')}</TableHead>
                  <TableHead className="text-right">{t('accounts.actions')}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredAccounts.map((account) => {
                  const isPlaceholder = isPlaceholderAccountName(account.account_name)
                  return (
                  <TableRow
                    key={account.id}
                    className={cn(
                      'cursor-pointer',
                      isPlaceholder && 'bg-amber-50/40 dark:bg-amber-950/20',
                    )}
                    onClick={() => setDetailsAccountId(account.id)}
                  >
                    <TableCell className="font-medium">
                      <div className="flex items-center gap-2">
                        <span>{account.account_name}</span>
                        {isPlaceholder && (
                          <button
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation()
                              openDialog('manual', account)
                            }}
                            className="inline-flex"
                            title={t('accounts.placeholderNameTooltip')}
                          >
                            <Badge
                              variant="outline"
                              className="gap-1 whitespace-nowrap border-amber-300 text-amber-700 dark:border-amber-700 dark:text-amber-400"
                            >
                              <AlertTriangle className="h-3 w-3" />
                              {t('accounts.placeholderNameBadge')}
                            </Badge>
                          </button>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>{account.marketplace_country}</TableCell>
                    <TableCell><Badge variant="outline">{account.account_type}</Badge></TableCell>
                    <TableCell>{renderSpApiStatus(account)}</TableCell>
                    <TableCell><AdsStateBadge account={account} /></TableCell>
                    <TableCell className="font-mono text-xs">{account.advertising_profile_id || '-'}</TableCell>
                    <TableCell>{account.last_sync_at ? formatDate(account.last_sync_at) : t('common.never')}</TableCell>
                    <TableCell><StatusBadge status={account.sync_status} hasWarning={hasImportWarning(account)} /></TableCell>
                    <TableCell><BackfillBadge account={account} /></TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-1" onClick={(event) => event.stopPropagation()}>
                        <Button variant="ghost" size="icon" onClick={() => openDialog('manual', account)} aria-label={t('common.edit')}><Edit className="h-4 w-4" /></Button>
                        {account.account_type !== 'vendor' && (<Button variant="ghost" size="icon" onClick={() => openOAuthDialog(account)} aria-label={t('accounts.reconnectSp')} title={t('accounts.reconnectSp')}><KeyRound className="h-4 w-4" /></Button>)}
                        <Button variant="ghost" size="icon" onClick={() => openDialog('ads', account)} aria-label={t('accounts.reconnectAds')}><Megaphone className="h-4 w-4" /></Button>
                        <Button variant="ghost" size="icon" onClick={() => syncMutation.mutate(account.id)} disabled={syncMutation.isPending || account.sync_status === 'syncing'} aria-label={t('accounts.sync')}><RefreshCw className="h-4 w-4" /></Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          onClick={() => {
                            if (window.confirm(t('accounts.backfill.confirm'))) backfillMutation.mutate(account.id)
                          }}
                          disabled={!account.has_refresh_token || backfillMutation.isPending || account.sync_status === 'syncing' || account.last_backfill_status === 'running'}
                          aria-label={t('accounts.backfill.action')}
                          title={t('accounts.backfill.action')}
                        >
                          <History className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="icon" onClick={() => setDetailsAccountId(account.id)} aria-label={t('accounts.viewDetails')}><Eye className="h-4 w-4" /></Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          onClick={() => {
                            if (window.confirm(t('accounts.deleteConfirm'))) deleteMutation.mutate(account.id)
                          }}
                          aria-label={t('common.delete')}
                        >
                          <Trash2 className="h-4 w-4 text-destructive" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                  )
                })}
              </TableBody>
            </Table>
            </div>
          </CardContent>
        </Card>
      )}

      <Dialog open={!!detailsAccount} onOpenChange={(open) => !open && setDetailsAccountId(null)}>
        <DialogContent className="sm:max-w-xl">
          {detailsAccount && (
            <>
              <DialogHeader>
                <DialogTitle>{detailsAccount.account_name}</DialogTitle>
                <DialogDescription>{detailsAccount.marketplace_country} - {detailsAccount.account_type}</DialogDescription>
              </DialogHeader>
              <div className="grid gap-3 text-sm">
                <div className="flex flex-wrap justify-between gap-4"><span className="text-muted-foreground">{t('accounts.spApiStatus')}</span>{renderSpApiStatus(detailsAccount)}</div>
                <div className="flex justify-between gap-4"><span className="text-muted-foreground">{t('accounts.adsStatus')}</span><AdsStateBadge account={detailsAccount} /></div>
                <AdsRefresh accounts={[detailsAccount]} />
                {detailsAccount.ads_connection_detail && resolveAdsState(detailsAccount) !== 'ok' && (
                  <p className="text-xs text-muted-foreground">{detailsAccount.ads_connection_detail}</p>
                )}
                <div className="flex justify-between gap-4"><span className="text-muted-foreground">{t('accounts.advertisingProfile')}</span><span className="font-mono">{detailsAccount.advertising_profile_id || '-'}</span></div>
                <div className="flex justify-between gap-4"><span className="text-muted-foreground">{t('accounts.lastSync')}</span><span>{detailsAccount.last_sync_at ? formatDate(detailsAccount.last_sync_at) : t('common.never')}</span></div>
                <div className="flex justify-between gap-4"><span className="text-muted-foreground">{t('accounts.syncStatus')}</span><StatusBadge status={detailsAccount.sync_status} hasWarning={hasImportWarning(detailsAccount)} /></div>
                <div className="flex justify-between gap-4"><span className="text-muted-foreground">{t('accounts.backfill.column')}</span><BackfillBadge account={detailsAccount} /></div>
                {detailsAccount.last_backfill_range_start && detailsAccount.last_backfill_range_end && (
                  <div className="flex justify-between gap-4">
                    <span className="text-muted-foreground">{t('accounts.backfill.range')}</span>
                    <span>
                      {formatDate(detailsAccount.last_backfill_range_start)} → {formatDate(detailsAccount.last_backfill_range_end)}
                      {detailsAccount.last_backfill_records != null && ` (${detailsAccount.last_backfill_records} ${t('accounts.backfill.records')})`}
                    </span>
                  </div>
                )}
                {detailsAccount.last_backfill_error && (
                  <Alert variant="destructive">
                    <AlertCircle className="h-4 w-4" />
                    <AlertTitle>{t('accounts.backfill.error')}</AlertTitle>
                    <AlertDescription>
                      {t('accounts.backfill.errorDesc')}
                      <details className="mt-2">
                        <summary className="cursor-pointer text-xs opacity-70">{t('accounts.technicalDetail')}</summary>
                        <p className="mt-1 break-words font-mono text-xs opacity-70">{detailsAccount.last_backfill_error}</p>
                      </details>
                    </AlertDescription>
                  </Alert>
                )}
                {detailsAccount.sync_error_message && (
                  <Alert variant={detailsAccount.sync_error_kind === 'warning' ? 'warning' : 'destructive'}>
                    {detailsAccount.sync_error_kind === 'warning' ? <AlertTriangle className="h-4 w-4" /> : <AlertCircle className="h-4 w-4" />}
                    <AlertTitle>{detailsAccount.sync_error_kind === 'warning' ? t('alerts.severity.warning') : t('accounts.lastError')}</AlertTitle>
                    <AlertDescription>
                      {translateCode(t, 'accounts.syncError', detailsAccount.sync_error_code,
                        detailsAccount.sync_error_kind === 'warning' ? 'SYNC_WARNING' : 'generic')}{' '}
                      <Link
                        to={docHref('account-errors', language, detailsAccount.sync_error_code)}
                        className="whitespace-nowrap underline underline-offset-2"
                      >
                        {t('docs.whatToDo')}
                      </Link>
                      <details className="mt-2">
                        <summary className="cursor-pointer text-xs opacity-70">{t('accounts.technicalDetail')}</summary>
                        <p className="mt-1 break-words font-mono text-xs opacity-70">{detailsAccount.sync_error_message}</p>
                      </details>
                    </AlertDescription>
                  </Alert>
                )}
              </div>
              <DialogFooter>
                {detailsAccount.account_type !== 'vendor' && (<Button variant="outline" onClick={() => openOAuthDialog(detailsAccount)}>{t('accounts.reconnectSp')}</Button>)}
                <Button variant="outline" onClick={() => openDialog('ads', detailsAccount)}>{t('accounts.reconnectAds')}</Button>
                <Button
                  variant="outline"
                  onClick={() => {
                    if (window.confirm(t('accounts.backfill.confirm'))) backfillMutation.mutate(detailsAccount.id)
                  }}
                  disabled={!detailsAccount.has_refresh_token || backfillMutation.isPending || detailsAccount.sync_status === 'syncing' || detailsAccount.last_backfill_status === 'running'}
                >
                  <History className="mr-2 h-4 w-4" />
                  {t('accounts.backfill.action')}
                </Button>
                <Button onClick={() => syncMutation.mutate(detailsAccount.id)}>{t('accounts.sync')}</Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>

      <AccountDialog
        guardVendorToken={guardVendorToken}
        key={`${dialogMode || 'closed'}-${selectedAccount?.id || 'new'}`}
        open={!!dialogMode}
        mode={dialogMode || 'manual'}
        account={selectedAccount}
        accounts={accounts}
        onOpenChange={(open) => {
          if (!open) {
            setDialogMode(null)
            setSelectedAccount(null)
          }
        }}
      />

      <ConnectAmazonDialog
        key={`oauth-${oauthAccount?.id || 'new'}-${oauthDialogOpen}`}
        open={oauthDialogOpen}
        account={oauthAccount}
        onOpenChange={(open) => {
          setOauthDialogOpen(open)
          if (!open) setOauthAccount(null)
        }}
      />
    </div>
  )
}
