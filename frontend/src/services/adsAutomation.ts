import { isAxiosError } from 'axios'
import api from './api'

export type AdsPolicy = {
  metric: 'roas' | 'acos'
  goal: number
  max_bid: number
  max_daily_spend: number
}

export type AdsRule = {
  weekdays: number[]
  start_hour: number
  end_hour: number
  action: 'pause' | 'resume' | 'bid'
  percent: number
  keyword_id?: string
}

export type AdsMetrics = { clicks: number; spend: number; sales: number }
export type AdsTarget = AdsMetrics & {
  ad_group_id: string
  keyword_id: string
  keyword: string
  match_type: string
  asin: string
  bid: number
  proposed_bid: number | null
  reason: string
}
export type AdsHour = AdsMetrics & { hour: number }
export type AdsEvent = {
  id: string
  at: string
  actor: string
  description: string
  can_undo: boolean
}
type Campaign = { id: string; name: string }
type Access = { can_approve: boolean; demo: boolean }
export type AdsDetail = Campaign & Access & {
  scheduler_enabled: boolean
  hour_error?: string | null
  currency: string
  timezone: string
  blockers: string[]
  policy: AdsPolicy
  campaign_state: string | null
  daily_spend: number | null
  as_of: string | null
  period?: { start: string; end: string; attribution_days: 7 | 14 } | null
  targets: AdsTarget[]
  hours: AdsHour[]
  rule: AdsRule | null
  history: AdsEvent[]
  revision: number
}
export type AdsPreview = { token: string; description: string; expires_at: string }
export type AdsProposal =
  | { kind: 'bid'; keyword_id: string }
  | { kind: 'rule'; rule: AdsRule }
  | { kind: 'disable' }

const endpoint = (accountId: string) => `/ads-automation/${encodeURIComponent(accountId)}`

export async function listAdsCampaigns(accountId: string, demo: boolean, signal: AbortSignal) {
  const { data } = await api.get<Access & { campaigns: Campaign[] }>(endpoint(accountId), {
    params: { demo }, signal,
  })
  if (data.demo !== demo) throw new Error('Dati di origine diversa')
  return data.campaigns
}

// Scope all operations to the same account, campaign and evidence source.
// The server owns the proposed bid, preview token and reversible event IDs.
export function adsReview(accountId: string, campaignId: string, demo: boolean) {
  const path = `${endpoint(accountId)}/${encodeURIComponent(campaignId)}`
  const params = { demo }
  function checked(data: AdsDetail) {
    if (data.id !== campaignId || data.demo !== demo) throw new Error('Campagna non corrispondente')
    return data
  }
  async function save(action: 'policy' | 'approve' | 'undo', body: object) {
    return checked((await api.post<AdsDetail>(`${path}/${action}`, body, { params })).data)
  }
  return {
    load: async (signal: AbortSignal) => checked((await api.get<AdsDetail>(path, { params, signal })).data),
    policy: (revision: number, policy: AdsPolicy) => save('policy', { revision, policy }),
    preview: async (revision: number, policy: AdsPolicy, proposal: AdsProposal) => {
      const { data } = await api.post<AdsPreview>(`${path}/preview`, { revision, policy, ...proposal }, { params })
      return data
    },
    approve: (token: string) => save('approve', { token }),
    undo: (id: string) => save('undo', { id }),
    schema: async () => {
      if (demo) throw new Error('Dati di esempio')
      return (await api.get<Blob>(`${path}/schema`, { responseType: 'blob' })).data
    },
    importFile: async (revision: number, file: File) => {
      if (demo || file.size > 5 * 1024 * 1024) throw new Error('Importazione non consentita')
      // Upload bytes unchanged. Parsing in JS would round large numeric Amazon IDs.
      const { data } = await api.post<AdsDetail>(`${path}/evidence`, file, {
        headers: { 'Content-Type': 'application/json' }, params: { revision },
      })
      return checked(data)
    },
  }
}

export function adsError(error: unknown) {
  if (isAxiosError(error)) {
    const status = error.response?.status
    const detail = error.response?.data?.detail
    if (status && status < 500 && typeof detail === 'string') return detail
    if (status === 422) return 'Controlla i valori inseriti e riprova.'
    if (status === 403) return 'Non hai i permessi necessari per questa operazione.'
  }
  return 'Impossibile verificare i dati. Aggiorna la campagna prima di riprovare.'
}
