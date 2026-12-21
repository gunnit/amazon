import { useTranslation } from '@/i18n'
import type { AmazonAccount } from '@/types'

export function hasImportWarning(account: AmazonAccount) {
  const state = account.ads_refresh
  return Boolean(account.sync_error_message || account.sync_error_kind === 'warning' ||
    (state && state.completed < state.expected))
}

export function AdsRefresh({ accounts }: { accounts: AmazonAccount[] }) {
  const { language } = useTranslation()
  const it = language === 'it'
  const format = (day: string) => new Date(day + 'T12:00:00').toLocaleDateString(it ? 'it-IT' : 'en-GB')
  const rows = accounts.filter(a => a.is_active && a.ads_refresh)
  if (!rows.length) return null
  const incomplete = rows.some(a => a.ads_refresh!.completed < a.ads_refresh!.expected)
  const aligned = new Set(rows.map(a => a.ads_refresh!.window_end)).size === 1
  const details = rows.map(a => {
    const state = a.ads_refresh!
    const when = state.completed_at && new Date(state.completed_at).toLocaleString(it ? 'it-IT' : 'en-GB', {
      dateStyle: 'short', timeStyle: 'short',
    })
    return (
      <p key={a.id} className="break-words">
        <strong>{a.account_name}</strong> · {it ? 'Ads fino al' : 'Ads through'} {format(state.window_end)} · {state.completed}/{state.expected} {it ? 'report acquisiti' : 'reports received'}
        {when && <> · {it ? 'Ultima acquisizione' : 'Last import'} {when}</>}
        {state.pending > 0 && <> · {state.pending} {it ? 'in attesa di recupero automatico' : 'waiting for automatic recovery'}</>}
        {state.missing.length > 0 && <> · {it ? 'Da verificare' : 'Check'} {state.missing.join(', ')}</>}
        {state.completed < state.expected && state.latest_common_end &&
          <> · {it ? 'Ultima data comune ai report' : 'Last shared report date'} {format(state.latest_common_end)}</>}
      </p>
    )
  })
  return (
    <div className={incomplete
      ? 'rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm'
      : 'text-xs text-muted-foreground'}>
      {rows.length === 1 ? details : (
        <details open={incomplete}>
          <summary className="cursor-pointer">
            {incomplete ? (it ? 'Aggiornamento Ads parziale' : 'Partial Ads refresh')
              : (it ? 'Report Ads acquisiti' : 'Ads reports received')} · {rows.length} {it ? 'profili' : 'profiles'}
            {aligned && ' · ' + format(rows[0].ads_refresh!.window_end)}
          </summary>
          <div className="mt-2 space-y-1">{details}</div>
        </details>
      )}
    </div>
  )
}
