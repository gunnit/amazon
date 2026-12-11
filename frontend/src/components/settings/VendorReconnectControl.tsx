import { useEffect, useState, type ReactNode } from 'react'
import { isAxiosError } from 'axios'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/use-toast'
import { useTranslation } from '@/i18n'
import { accountsApi } from '@/services/api'
import type { AmazonAccount, VendorReconnectCandidate } from '@/types'

const prefix = 'accounts.vendorReconnect.'

function candidateStatus(candidate: VendorReconnectCandidate, now = Date.now()) {
  const active = candidate.status === 'pending' || candidate.status === 'verified'
  if (candidate.failure_code === 'VENDOR_RECONNECT_STALE_BINDING') return 'stale'
  if (candidate.failure_code === 'VENDOR_RECONNECT_EXPIRED' || (active && Date.parse(candidate.expires_at) <= now)) return 'expired'
  if (candidate.status === 'verified' && (!candidate.sales_verified_at || !candidate.inventory_verified_at)) return 'pending'
  return candidate.status
}

export function VendorReconnectControl({ account, organizationId, onReconnect, children }: {
  account: AmazonAccount
  organizationId: string
  onReconnect: () => void
  children: ReactNode
}) {
  const { t } = useTranslation()
  const { toast } = useToast()
  const client = useQueryClient()
  const [reviewId, setReviewId] = useState<string | null>(null)
  const key = ['vendor-reconnect', organizationId, account.id]
  const query = useQuery({
    queryKey: key,
    enabled: account.is_active,
    queryFn: () => accountsApi.getVendorReconnect(account.id),
    refetchInterval: ({ state }) => {
      const row = state.data
      return row && ['pending', 'verified'].includes(candidateStatus(row)) ? 10000 : false
    },
  })
  const candidate = query.data
  const [clock, setClock] = useState(Date.now)
  const expiresAt = candidate && (candidate.status === 'pending' || candidate.status === 'verified') ? candidate.expires_at : null
  useEffect(() => {
    if (!expiresAt) return
    const delay = Date.parse(expiresAt) - Date.now()
    if (delay < 0 || delay > 2147483647) return
    const timer = window.setTimeout(() => setClock(Date.now()), delay + 1)
    return () => window.clearTimeout(timer)
  }, [expiresAt])
  const status = candidate && candidateStatus(candidate, Math.max(clock, Date.now()))
  const errorText = (code: unknown, fallback: string) => {
    const codeKey = typeof code === 'string' ? prefix + 'error.' + code : ''
    return codeKey && t(codeKey) !== codeKey ? t(codeKey) : t(prefix + fallback)
  }
  const activate = useMutation({
    mutationFn: (id: string) => accountsApi.activateVendorReconnect(account.id, id),
    onSuccess: async (accepted) => {
      client.setQueryData(key, accepted)
      setReviewId(null)
      toast({ title: t(prefix + 'activated'), description: account.account_name })
      await Promise.all([
        client.invalidateQueries({ queryKey: key }),
        client.invalidateQueries({ queryKey: ['accounts'] }),
        client.invalidateQueries({ queryKey: ['accounts-summary'] }),
      ])
    },
    onError: (error, id) => {
      const detail = isAxiosError(error) ? error.response?.data?.detail : null
      const code = typeof detail === 'string' ? detail : detail?.code
      if (code === 'VENDOR_RECONNECT_EXPIRED' || code === 'VENDOR_RECONNECT_STALE_BINDING') {
        client.setQueryData<VendorReconnectCandidate | null>(key, (row) =>
          row?.id === id ? { ...row, status: 'failed', failure_code: code } : row)
      }
      setReviewId(null)
      toast({ variant: 'destructive', title: t(prefix + 'activateError'),
        description: errorText(code, 'refresh') })
      void client.invalidateQueries({ queryKey: key })
      void client.invalidateQueries({ queryKey: ['accounts'] })
    },
  })

  if (!account.is_active) return <>{children}<p className="mt-1 max-w-56 text-xs text-muted-foreground">{t(prefix + 'inactive')}</p></>
  if (query.isError) {
    return <div onClick={(event) => event.stopPropagation()} className="mt-1 grid justify-items-start gap-1 text-xs">
      {children}
      <span>{t(prefix + 'unavailable')}</span>
      <Button variant="link" size="sm" className="h-auto p-0" onClick={() => query.refetch()}>{t(prefix + 'retry')}</Button>
    </div>
  }
  if (query.isPending) return <p className="mt-1 text-xs text-muted-foreground">{t('common.loading')}</p>
  // The sync warning describes the previous grant. The new one already has consent.
  const replacingMismatch = account.sync_error_code === 'VENDOR_MARKETPLACE_MISMATCH'
    && (status === 'pending' || status === 'verified')
  const invalidSales = candidate?.failure_code === 'REPORT_DOCUMENT_INVALID'
    && candidate.inventory_verified_at && !candidate.sales_verified_at
  const showProofs = candidate && (status === 'pending' || status === 'verified' || status === 'failed')
  const allowConsent = status === 'stale' ? account.sync_error_code === 'VENDOR_MARKETPLACE_MISMATCH'
    : !candidate || status === 'failed' || status === 'expired' || status === 'activated' || status === 'superseded'
  return (
    <div className="mt-1 grid min-w-32 justify-items-start gap-1 text-xs" onClick={(event) => event.stopPropagation()}>
      {replacingMismatch
        ? <Badge variant="secondary">{t(prefix + status)}</Badge>
        : <>{children}{status && <span className="font-medium">{t(prefix + status)}</span>}</>}
      {showProofs && (
        <div className="text-muted-foreground">
          <div>{t(prefix + (candidate.sales_verified_at ? 'salesVerified' : status === 'failed' ? 'salesUnverified' : 'salesPending'))}</div>
          <div>{t(prefix + (candidate.inventory_verified_at ? 'inventoryVerified' : status === 'failed' ? 'inventoryUnverified' : 'inventoryPending'))}</div>
        </div>
      )}
      {status === 'failed' && <p className="max-w-56">
        {invalidSales ? t(prefix + 'invalidSales') : errorText(candidate?.failure_code, 'failedHint')}
      </p>}
      {allowConsent && <Button variant="link" size="sm" className="h-auto p-0" onClick={onReconnect}>{t('accounts.reconnectSp')}</Button>}
      {candidate && status === 'verified' && (
        <>
          <Button size="sm" variant="outline" onClick={() => setReviewId(candidate.id)}>{t(prefix + 'review')}</Button>
          <Dialog open={reviewId === candidate.id} onOpenChange={(open) => { if (!open) setReviewId(null) }}>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>{t(prefix + 'confirmTitle', { name: account.account_name })}</DialogTitle>
                <DialogDescription>{t(prefix + 'confirmHint')}</DialogDescription>
              </DialogHeader>
              <div className="grid gap-3 sm:grid-cols-2">
                {[{ label: 'previous', group: candidate.prior_partner_id, country: account.marketplace_country, market: account.marketplace_id },
                  { label: 'returned', group: candidate.returned_partner_id, country: candidate.marketplace_country, market: candidate.marketplace_id }].map(item => (
                  <div key={item.label} className="min-w-0 rounded-md border p-3 text-sm">
                    <div className="font-medium">{t(prefix + item.label)}</div>
                    <div className="my-1 break-all font-mono">{item.group || t(prefix + 'unknownGroup')}</div>
                    <div className="break-all text-muted-foreground">{item.country} · {item.market}</div>
                  </div>
                ))}
              </div>
              <DialogFooter>
                <Button variant="outline" onClick={() => setReviewId(null)} disabled={activate.isPending}>{t('common.cancel')}</Button>
                <Button disabled={activate.isPending} onClick={() => {
                  if (account.is_active && candidateStatus(candidate) === 'verified' && reviewId === candidate.id) activate.mutate(candidate.id)
                  else void query.refetch()
                }}>{t(prefix + 'activate')}</Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
        </>
      )}
    </div>
  )
}
