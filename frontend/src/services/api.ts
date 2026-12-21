import axios from 'axios'
import type {
  User, AuthTokens, Organization,
  AmazonAccount, AccountSummary, AccountType, AdvertisingProfile, AdvertisingProfilesRequest, VendorReconnectCandidate,
  DashboardKPIs, TrendData, SalesAggregated, ComparisonResponse, TodayMetrics,
  AdsVsOrganicResponse, AdvertisingInsights, CampaignDetail, CampaignSearchReport,
  HourlyOrdersData, ProductTrendsResponse, ProductTrendInsightsResponse, ReturnsAnalyticsResponse, TopPerformersResponse,
  PaginatedProductPerformance, PerProductSortKey,
  Forecast, Product,
  ForecastExportJob,
  ForecastProductOption,
  QualityResponse, QualityQueryParams, QualityItemDetail, QualityRulesResponse, QualityRuleOverride,
  ScanState, CatalogCapabilities,
  CatalogAnomaly, ChangeBatchResponse, ChangeActionResponse, ChangeRequest, ChangeRequestStatus,
  HistoryVersion, BaselineStatus, VariationFamily, BulkUploadMode, BulkUploadResponse,
  BaselineUploadResponse, FeedFileDownload,
  InventoryReportItem, AdvertisingMetricsItem,
  ScheduledReport, ScheduledReportRun,
  GoogleSheetsConnection, GoogleSheetsSync, GoogleSheetsSyncRun,
  ApiKeysUpdate, ApiKeysResponse,
  MarketResearchReport, MarketResearchListItem, ComparisonMatrixResponse, MarketSearchResponse, MarketSearchResult,
  TrackedCompetitor, CompetitorHistoryResponse,
  BrandAnalysisJob, BrandAnalysisListItem, BrandPulseResponse,
  BrandIntelligenceReport, BrandIntelligenceReportListItem,
  BrandIntelligenceGenerateResponse, BrandIntelligenceSchedule,
  AlertRule, AlertBulkMutationResponse, AlertListResponse, AlertMutationResponse, AlertStatus, AlertSummary, AlertType, AlertScope,
} from '@/types'
import { createTokenRefresher } from './tokenRefresh'
import type { EmailIssue } from '@/lib/emailStatus'

const API_URL = import.meta.env.VITE_API_URL || ''

// Calls that wait for Amazon once per listing (validation, submit, feed status).
const LONG_TIMEOUT_MS = 300000

/**
 * A file download that fails answers JSON inside a Blob: turn it back into
 * `response.data.detail` so apiErrorDetail can translate it like any other error.
 */
async function withJsonError<T>(request: Promise<T>): Promise<T> {
  try {
    return await request
  } catch (error) {
    const response = (error as { response?: { data?: unknown } })?.response
    if (response?.data instanceof Blob) {
      try {
        response.data = JSON.parse(await response.data.text())
      } catch {
        // not JSON: leave the body as it is
      }
    }
    throw error
  }
}

const api = axios.create({
  baseURL: `${API_URL}/api/v1`,
  timeout: 20000,
  headers: {
    'Content-Type': 'application/json',
  },
  paramsSerializer: {
    // FastAPI expects repeated keys for arrays: ?account_ids=a&account_ids=b
    indexes: null,
  },
})

// Request interceptor to add auth token
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

async function withSessionLock<T>(task: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!navigator.locks) return task()
  return await navigator.locks.request('inthezon-session', { signal }, task)
}

async function requestRefresh(refreshToken: string, signal?: AbortSignal): Promise<AuthTokens> {
  const { data } = await axios.post<AuthTokens>(`${API_URL}/api/v1/auth/refresh`, {
    refresh_token: refreshToken,
  }, { timeout: 15000, signal })
  return data
}

// Response interceptor for token refresh: one refresh for every request that
// answered 401 (see tokenRefresh.ts for the rules).
const tokenRefresher = createTokenRefresher({
  store: {
    getAccess: () => localStorage.getItem('access_token'),
    getRefresh: () => localStorage.getItem('refresh_token'),
    save: ({ access_token, refresh_token }) => {
      localStorage.setItem('access_token', access_token)
      localStorage.setItem('refresh_token', refresh_token)
    },
    clear: () => {
      localStorage.removeItem('access_token')
      localStorage.removeItem('refresh_token')
    },
  },
  withLock: withSessionLock,
  requestRefresh,
  redirectToLogin: () => {
    window.location.href = '/login'
  },
})

/** The new access token; concurrent callers share one refresh call. */
export const refreshAccessToken = tokenRefresher.refreshAccessToken

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config

    // Let public forms display their own errors. Redirecting here clears the form.
    if (['/auth/login', '/auth/forgot-password', '/auth/reset-password'].includes(originalRequest?.url)) {
      return Promise.reject(error)
    }

    // 403 from HTTPBearer means no/invalid Authorization header — redirect to login
    if (error.response?.status === 403 && !originalRequest?._retry) {
      const token = localStorage.getItem('access_token')
      if (!token) {
        window.location.href = '/login'
        return Promise.reject(error)
      }
    }

    if (error.response?.status === 401 && originalRequest && !originalRequest._retry) {
      originalRequest._retry = true
      return tokenRefresher.recover(
        originalRequest.headers?.Authorization,
        (accessToken) => {
          originalRequest.headers.Authorization = `Bearer ${accessToken}`
          return api(originalRequest)
        },
        error,
      )
    }

    return Promise.reject(error)
  }
)

export type OrgRole = 'admin' | 'member' | 'viewer'
// `viewer` exists in the backend enum but nothing enforces read-only, so the UI
// never offers it.
export type OfferedRole = Exclude<OrgRole, 'viewer'>

export interface OrganizationWithRole extends Organization {
  my_role?: OrgRole | null
}

export interface OrganizationMember {
  user_id: string
  organization_id: string
  role: OrgRole
  user: User
}

export interface MemberInvite {
  user: User
  invite_link: string
  expires_in_days: number
}

// Auth API
export const authApi = {
  logout: async (): Promise<void> => {
    // Bound the entire sign-out, including any wait for another tab to rotate.
    const controller = new AbortController()
    const { signal } = controller
    const timer = setTimeout(() => controller.abort(), 5000)
    const revoke = (access: string, refresh: string | null) =>
      axios.post(`${API_URL}/api/v1/auth/logout`, refresh ? { refresh_token: refresh } : null, {
        headers: { Authorization: `Bearer ${access}` }, signal,
      })
    try {
      await withSessionLock(async () => {
        const access = localStorage.getItem('access_token')
        const refresh = localStorage.getItem('refresh_token')
        if (!access) return
        try {
          await revoke(access, refresh)
        } catch (error) {
          if (!refresh || !axios.isAxiosError(error) || error.response?.status !== 401) throw error
          // Expired access. Revoke the rotated pair without persisting it.
          const tokens = await requestRefresh(refresh, signal)
          await revoke(tokens.access_token, tokens.refresh_token)
        }
      }, signal)
    } finally {
      clearTimeout(timer)
    }
  },

  login: async (email: string, password: string): Promise<AuthTokens> => {
    const response = await api.post('/auth/login', { email, password })
    return response.data
  },

  forgotPassword: async (email: string): Promise<{ message: string }> => {
    const response = await api.post('/auth/forgot-password', { email })
    return response.data
  },

  resetPassword: async (token: string, newPassword: string): Promise<void> => {
    await api.post('/auth/reset-password', { token, new_password: newPassword })
  },

  getCurrentUser: async (): Promise<User> => {
    const response = await api.get('/auth/me')
    return response.data
  },

  updateProfile: async (data: { email?: string; full_name?: string }): Promise<User> => {
    const response = await api.put('/auth/me', data)
    return response.data
  },

  changePassword: async (currentPassword: string, newPassword: string): Promise<void> => {
    await api.put('/auth/me/password', {
      current_password: currentPassword,
      new_password: newPassword,
    })
  },

  getNotificationPreferences: async (): Promise<{
    daily_digest: boolean
    alert_emails: boolean
    sync_notifications: boolean
  }> => {
    const response = await api.get('/auth/me/notifications')
    return response.data
  },

  updateNotificationPreferences: async (data: {
    daily_digest: boolean
    alert_emails: boolean
    sync_notifications: boolean
  }): Promise<void> => {
    await api.put('/auth/me/notifications', data)
  },

  getEmailStatus: async (): Promise<{
    status: 'configured' | 'missing_credentials' | 'error'
    email_issue?: EmailIssue | null
    sender_verified?: boolean | null
    provider: string
    from_email: string | null
    detail: string | null
  }> => {
    const response = await api.get('/auth/me/email-status')
    return response.data
  },

  deleteAccount: async (): Promise<void> => {
    await api.delete('/auth/me')
  },

  getOrganization: async (): Promise<OrganizationWithRole> => {
    const response = await api.get('/auth/organization')
    return response.data
  },

  updateOrganization: async (data: { name: string }): Promise<OrganizationWithRole> => {
    const response = await api.put('/auth/organization', data)
    return response.data
  },

  getMembers: async (): Promise<OrganizationMember[]> => {
    const response = await api.get('/auth/organization/members')
    return response.data
  },

  createMember: async (data: {
    email: string
    full_name?: string
    role?: OfferedRole
  }): Promise<MemberInvite> => {
    const response = await api.post('/auth/organization/members', data)
    return response.data
  },

  createMemberResetLink: async (userId: string): Promise<MemberInvite> => {
    const response = await api.post(`/auth/organization/members/${userId}/reset-link`)
    return response.data
  },

  updateMember: async (
    userId: string,
    data: { role?: OrgRole; is_active?: boolean },
  ): Promise<OrganizationMember> => {
    const response = await api.patch(`/auth/organization/members/${userId}`, data)
    return response.data
  },

  getApiKeys: async (): Promise<ApiKeysResponse> => {
    const response = await api.get('/auth/organization/api-keys')
    return response.data
  },

  updateApiKeys: async (data: ApiKeysUpdate): Promise<ApiKeysResponse> => {
    const response = await api.put('/auth/organization/api-keys', data)
    return response.data
  },

  deleteApiKeys: async (): Promise<ApiKeysResponse> => {
    const response = await api.delete('/auth/organization/api-keys')
    return response.data
  },
}

// Accounts API
export const accountsApi = {
  list: async (): Promise<AmazonAccount[]> => {
    const response = await api.get('/accounts')
    return response.data
  },

  getVendorReconnect: async (accountId: string): Promise<VendorReconnectCandidate | null> => {
    const response = await api.get(`/accounts/${accountId}/vendor-reconnect`)
    return response.data
  },

  activateVendorReconnect: async (accountId: string, candidateId: string): Promise<VendorReconnectCandidate> => {
    const response = await api.post(`/accounts/${accountId}/vendor-reconnect/${candidateId}/activate`)
    return response.data
  },

  getSummary: async (params?: { start_date?: string; end_date?: string }): Promise<AccountSummary> => {
    const response = await api.get('/accounts/summary', { params })
    return response.data
  },

  create: async (data: Partial<AmazonAccount>): Promise<AmazonAccount> => {
    const response = await api.post('/accounts', data)
    return response.data
  },

  startOAuth: async (data: {
    account_type: AccountType
    marketplace_id: string
    marketplace_country: string
    account_name?: string
    account_id?: string
  }): Promise<{ consent_url: string }> => {
    const response = await api.post('/accounts/oauth/start', data)
    return response.data
  },

  get: async (id: string): Promise<AmazonAccount> => {
    const response = await api.get(`/accounts/${id}`)
    return response.data
  },

  update: async (id: string, data: Partial<AmazonAccount>): Promise<AmazonAccount> => {
    const response = await api.put(`/accounts/${id}`, data)
    return response.data
  },

  listAdvertisingProfiles: async (data: AdvertisingProfilesRequest): Promise<AdvertisingProfile[]> => {
    const response = await api.post('/accounts/advertising/profiles', data)
    return response.data
  },

  delete: async (id: string): Promise<void> => {
    await api.delete(`/accounts/${id}`)
  },

  triggerSync: async (id: string): Promise<void> => {
    await api.post(`/accounts/${id}/sync`)
  },

  triggerBackfill: async (id: string, months = 24): Promise<void> => {
    await api.post(`/accounts/${id}/backfill`, undefined, { params: { months } })
  },

  triggerBackfillAll: async (months = 24): Promise<void> => {
    await api.post('/accounts/backfill-all', undefined, { params: { months } })
  },
}

// Reports API
export const reportsApi = {
  getSalesAggregated: async (params: {
    start_date: string
    end_date: string
    account_ids?: string[]
    group_by?: string
  }): Promise<SalesAggregated[]> => {
    const response = await api.get('/reports/sales/aggregated', { params })
    return response.data
  },

  getInventory: async (params?: {
    snapshot_date?: string
    account_ids?: string[]
    low_stock_only?: boolean
    limit?: number
  }): Promise<InventoryReportItem[]> => {
    const response = await api.get('/reports/inventory', { params })
    return response.data
  },

  getAdvertising: async (params: {
    start_date: string
    end_date: string
    account_ids?: string[]
  }): Promise<AdvertisingMetricsItem[]> => {
    const response = await api.get('/reports/advertising', { params })
    return response.data
  },

  getEmailStatus: async (): Promise<{
    email_configured: boolean
    from_email: string
    worker_available: boolean
    // True/False when known via SendGrid's read-only sender check, null when unknown.
    sender_verified: boolean | null
    email_issue?: EmailIssue | null
    email_status_message: string | null
  }> => {
    const response = await api.get('/reports/email-status')
    return response.data
  },

  listSchedules: async (): Promise<ScheduledReport[]> => {
    const response = await api.get('/reports/schedules')
    return response.data
  },

  createSchedule: async (data: {
    name: string
    report_types: string[]
    frequency: 'weekly' | 'monthly' | 'quarterly'
    format: 'excel' | 'pdf' | 'pptx'
    timezone: string
    account_ids: string[]
    recipients: string[]
    parameters: {
      group_by: 'day' | 'week' | 'month'
      low_stock_only: boolean
      language: 'en' | 'it'
      include_comparison: boolean
    }
    schedule_config: Record<string, unknown>
    is_enabled: boolean
  }): Promise<ScheduledReport> => {
    const response = await api.post('/reports/schedules', data)
    return response.data
  },

  updateSchedule: async (scheduleId: string, data: Partial<{
    name: string
    report_types: string[]
    frequency: 'weekly' | 'monthly' | 'quarterly'
    format: 'excel' | 'pdf' | 'pptx'
    timezone: string
    account_ids: string[]
    recipients: string[]
    parameters: {
      group_by: 'day' | 'week' | 'month'
      low_stock_only: boolean
      language: 'en' | 'it'
      include_comparison: boolean
    }
    schedule_config: Record<string, unknown>
    is_enabled: boolean
  }>): Promise<ScheduledReport> => {
    const response = await api.put(`/reports/schedules/${scheduleId}`, data)
    return response.data
  },

  toggleSchedule: async (scheduleId: string, enabled: boolean): Promise<ScheduledReport> => {
    const response = await api.post(`/reports/schedules/${scheduleId}/toggle`, null, {
      params: { enabled },
    })
    return response.data
  },

  deleteSchedule: async (scheduleId: string): Promise<void> => {
    await api.delete(`/reports/schedules/${scheduleId}`)
  },

  listScheduleRuns: async (scheduleId: string, limit = 20): Promise<ScheduledReportRun[]> => {
    const response = await api.get(`/reports/schedules/${scheduleId}/runs`, { params: { limit } })
    return response.data
  },

  runScheduleNow: async (scheduleId: string): Promise<ScheduledReportRun> => {
    const response = await api.post(`/reports/schedules/${scheduleId}/run-now`)
    return response.data
  },

  generateQuarterlyReport: async (data: {
    account_ids: string[]
    report_mode?: 'standard' | 'monthly' | 'strategy'
    start_date?: string
    end_date?: string
    competitor_asins?: string[]
    year: number
    quarter: number
    brand?: string
    category?: string
    asins?: string[]
    language: 'it' | 'en'
    presentation_mode?: boolean
  }): Promise<{ blob: Blob; filename: string }> => {
    // Data, insights (possibly an AI call) and the deck are built in one request.
    const response = await withJsonError(
      api.post('/reports/quarterly', data, { responseType: 'blob', timeout: LONG_TIMEOUT_MS })
    )
    const suffix = data.presentation_mode ? '-presentation' : ''
    const mode = data.report_mode && data.report_mode !== 'standard' ? `-${data.report_mode}` : ''
    const filename = data.start_date && data.end_date
      ? `report${mode}-${data.start_date}-${data.end_date}${suffix}.pptx`
      : `report-trimestrale-${data.year}-Q${data.quarter}${suffix}.pptx`
    if (data.presentation_mode || data.start_date || mode) {
      // An older API can ignore the new flag and return the full identified report.
      const disposition = String(response.headers['content-disposition'] ?? '')
      const serverFilename = disposition.match(/(?:^|;)\s*filename="([^"]+)"/i)?.[1]
      if (serverFilename !== filename) throw new Error('PowerPoint export unconfirmed')
    }
    return { blob: response.data, filename }
  },

  downloadScheduleRun: async (runId: string): Promise<Blob> => {
    const response = await api.get(`/reports/schedules/runs/${runId}/download`, {
      responseType: 'blob',
    })
    return response.data
  },
}

export const googleSheetsApi = {
  getAuthUrl: async (): Promise<string> => {
    const response = await api.get('/google-sheets/oauth/authorize')
    return response.data.auth_url
  },

  getConnection: async (): Promise<GoogleSheetsConnection | null> => {
    try {
      const response = await api.get('/google-sheets/connection')
      // Backend returns 200 with { connected: false } when nothing is linked.
      if (response.data?.connected === false) {
        return null
      }
      return response.data
    } catch (error) {
      // Tolerate older backends that still answer 404 for "no connection".
      if (axios.isAxiosError(error) && error.response?.status === 404) {
        return null
      }
      throw error
    }
  },

  disconnect: async (): Promise<void> => {
    await api.delete('/google-sheets/connection')
  },

  exportToSheets: async (data: {
    data_types: string[]
    start_date: string
    end_date: string
    account_ids?: string[]
    spreadsheet_id?: string
    name?: string
    language?: 'en' | 'it'
    group_by?: 'day' | 'week' | 'month'
    parameters?: Record<string, unknown>
  }): Promise<{
    spreadsheet_id: string
    spreadsheet_url: string
    sheets_created: string[]
  }> => {
    const response = await api.post('/google-sheets/export', data)
    return response.data
  },

  listSyncs: async (): Promise<GoogleSheetsSync[]> => {
    const response = await api.get('/google-sheets/syncs')
    return response.data
  },

  createSync: async (data: {
    name: string
    data_types: string[]
    frequency: 'daily' | 'weekly'
    sync_mode: 'overwrite' | 'append'
    account_ids: string[]
    parameters: Record<string, unknown>
    schedule_config: Record<string, unknown>
    timezone: string
  }): Promise<GoogleSheetsSync> => {
    const response = await api.post('/google-sheets/syncs', data)
    return response.data
  },

  updateSync: async (
    syncId: string,
    data: Partial<{
      name: string
      data_types: string[]
      frequency: 'daily' | 'weekly'
      sync_mode: 'overwrite' | 'append'
      account_ids: string[]
      parameters: Record<string, unknown>
      schedule_config: Record<string, unknown>
      timezone: string
      is_enabled: boolean
    }>
  ): Promise<GoogleSheetsSync> => {
    const response = await api.put(`/google-sheets/syncs/${syncId}`, data)
    return response.data
  },

  toggleSync: async (syncId: string, enabled: boolean): Promise<GoogleSheetsSync> => {
    const response = await api.post(`/google-sheets/syncs/${syncId}/toggle`, null, {
      params: { enabled },
    })
    return response.data
  },

  deleteSync: async (syncId: string): Promise<void> => {
    await api.delete(`/google-sheets/syncs/${syncId}`)
  },

  runSyncNow: async (syncId: string): Promise<GoogleSheetsSyncRun> => {
    const response = await api.post(`/google-sheets/syncs/${syncId}/run-now`)
    return response.data
  },

  listSyncRuns: async (syncId: string, limit = 20): Promise<GoogleSheetsSyncRun[]> => {
    const response = await api.get(`/google-sheets/syncs/${syncId}/runs`, {
      params: { limit },
    })
    return response.data
  },
}

// Analytics API
export const analyticsApi = {
  getDashboard: async (params: {
    start_date: string
    end_date: string
    account_ids?: string[]
    brand?: string
    category?: string
  }): Promise<DashboardKPIs> => {
    const response = await api.get('/analytics/dashboard', { params })
    return response.data
  },

  getTrends: async (params: {
    metrics: string[]
    start_date: string
    end_date: string
    account_ids?: string[]
    brand?: string
    category?: string
  }): Promise<TrendData[]> => {
    const response = await api.get('/analytics/trends', { params })
    return response.data
  },

  getToday: async (params: {
    account_ids?: string[]
  }): Promise<TodayMetrics> => {
    const response = await api.get('/analytics/today', { params })
    return response.data
  },

  getComparison: async (params: {
    period1_start: string
    period1_end: string
    period2_start: string
    period2_end: string
    preset?: 'mom' | 'qoq' | 'yoy'
    category?: string
    brand?: string
    account_ids?: string[]
  }): Promise<ComparisonResponse> => {
    const response = await api.get('/analytics/comparison', { params })
    return response.data
  },

  getAdsVsOrganic: async (params: {
    date_from: string
    date_to: string
    group_by?: 'day' | 'week' | 'month'
    account_id?: string
    account_ids?: string[]
    asin?: string
    language?: 'en' | 'it'
  }): Promise<AdsVsOrganicResponse> => {
    const response = await api.get('/analytics/ads-vs-organic', { params })
    return response.data
  },

  getTopPerformers: async (params: {
    start_date: string
    end_date: string
    limit?: number
    account_ids?: string[]
  }): Promise<TopPerformersResponse> => {
    const response = await api.get('/analytics/top-performers', { params, timeout: 60000 })
    return response.data
  },

  getVendorListingIdentifiers: async (account_id: string, asins: string[]): Promise<{
    identifiers: Record<string, string>
  }> => {
    const response = await api.post('/analytics/vendor-listing-identifiers', { account_id, asins }, { timeout: 30000 })
    return response.data
  },

  getVendorPoIdentifiers: async (account_id: string): Promise<{
    identifiers: Record<string, string>
    start_date: string
    end_date: string
  }> => {
    const response = await api.get('/analytics/vendor-po-identifiers', { params: { account_id } })
    return response.data
  },

  getPerProductPerformance: async (params: {
    start_date: string
    end_date: string
    account_ids?: string[]
    offset?: number
    limit?: number
    sort_by?: PerProductSortKey
    sort_dir?: 'asc' | 'desc'
    search?: string
    asin?: string
  }): Promise<PaginatedProductPerformance> => {
    const response = await api.get('/analytics/per-product-performance', { params })
    return response.data
  },

  getOrdersByHour: async (params: {
    start_date: string
    end_date: string
    account_ids?: string[]
  }): Promise<HourlyOrdersData[]> => {
    const response = await api.get('/analytics/orders-by-hour', { params })
    return response.data
  },

  getProductTrends: async (params: {
    start_date: string
    end_date: string
    account_id?: string
    account_ids?: string[]
    asin?: string
    trend_class?: 'rising_fast' | 'rising' | 'stable' | 'declining' | 'declining_fast'
    language?: 'en' | 'it'
    limit?: number
    brand?: string
    category?: string
  }): Promise<ProductTrendsResponse> => {
    const response = await api.get('/analytics/product-trends', { params, timeout: 60000 })
    return response.data
  },

  getProductTrendInsights: async (params: {
    start_date: string
    end_date: string
    account_id?: string
    account_ids?: string[]
    asin?: string
    trend_class?: 'rising_fast' | 'rising' | 'stable' | 'declining' | 'declining_fast'
    language?: 'en' | 'it'
    limit?: number
  }): Promise<ProductTrendInsightsResponse> => {
    const response = await api.get('/analytics/product-trends/insights', {
      params,
      timeout: 60000,
    })
    return response.data
  },

  getAdvertisingInsights: async (params: {
    start_date: string
    end_date: string
    account_ids?: string[]
    asin?: string
  }): Promise<AdvertisingInsights> => {
    const response = await api.get('/analytics/advertising', { params })
    return response.data
  },

  getCampaignHistory: async (
    campaignId: string,
    params: { account_id: string; start_date: string; end_date: string },
    selection: { asin: string } | { keyword: string; match_type: string },
  ): Promise<CampaignDetail['daily']> => {
    const response = await api.post(
      '/analytics/advertising/campaigns/' + encodeURIComponent(campaignId) + '/history', selection, { params },
    )
    return response.data
  },

  getCampaignSearchTerms: async (campaignId: string, params: {
    account_id: string
    start_date: string
    end_date: string
    submit: boolean
  }, signal: AbortSignal): Promise<CampaignSearchReport> => {
    const response = await api.post<CampaignSearchReport>(
      `/analytics/advertising/campaigns/${encodeURIComponent(campaignId)}/search-terms`, null, { params, signal },
    )
    return response.data
  },

  getCampaignDetail: async (campaignId: string, params: {
    account_id: string
    start_date: string
    end_date: string
  }): Promise<CampaignDetail> => {
    const response = await api.get(`/analytics/advertising/campaigns/${encodeURIComponent(campaignId)}`, { params })
    return response.data
  },

  getReturnsAnalysis: async (params: {
    account_id?: string
    account_ids?: string[]
    language?: string
    date_from?: string
    date_to?: string
    asin?: string
    limit?: number
  }): Promise<ReturnsAnalyticsResponse> => {
    const response = await api.get('/analytics/returns', { params })
    return response.data
  },
}

// Forecasts API
export const forecastsApi = {
  list: async (account_ids?: string[]): Promise<Forecast[]> => {
    const response = await api.get('/forecasts', { params: { account_ids } })
    return response.data
  },

  getAvailableProducts: async (account_id: string): Promise<ForecastProductOption[]> => {
    const response = await api.get('/forecasts/available-products', {
      params: { account_id },
    })
    return response.data
  },

  generate: async (params: {
    account_id: string
    forecast_type?: string
    horizon_days?: number
    asin?: string
  }): Promise<{ id: string; status: string }> => {
    const response = await api.post('/forecasts/generate', null, { params })
    return response.data
  },

  get: async (id: string): Promise<Forecast> => {
    const response = await api.get(`/forecasts/${id}`)
    return response.data
  },
}

// Catalog API
import type {
  AvailabilityResult,
  BulkResult,
  CatalogChangeLogEntry,
  ImportResult,
  PriceUpdateResult,
} from '@/components/catalog/types'

export const catalogMonitorApi = {
  getQuality: async (accountId: string, params: QualityQueryParams = {}): Promise<QualityResponse> => {
    const response = await api.get('/catalog-monitor/quality', {
      params: { account_id: accountId, ...params },
    })
    return response.data
  },

  getQualityDetail: async (accountId: string, asin: string): Promise<QualityItemDetail> => {
    const response = await api.get(`/catalog-monitor/quality/${encodeURIComponent(asin)}`, {
      params: { account_id: accountId },
    })
    return response.data
  },

  exportQuality: async (accountId: string): Promise<Blob> => {
    const response = await api.get('/catalog-monitor/quality/export', {
      params: { account_id: accountId },
      responseType: 'blob',
    })
    return response.data
  },

  getRules: async (): Promise<QualityRulesResponse> => {
    const response = await api.get('/catalog-monitor/rules')
    return response.data
  },

  putRules: async (overrides: QualityRuleOverride[]): Promise<QualityRulesResponse> => {
    const response = await api.put('/catalog-monitor/rules', { overrides })
    return response.data
  },

  putKeyword: async (
    accountId: string,
    asin: string,
    keyword: string,
  ): Promise<{ updated: number; unknown: string[] }> => {
    const response = await api.put('/catalog-monitor/keywords', {
      account_id: accountId,
      items: [{ asin, keyword }],
    })
    return response.data
  },

  startScan: async (accountId: string): Promise<{ started: boolean }> => {
    const response = await api.post('/catalog-monitor/scan', { account_id: accountId })
    return response.data
  },

  getScan: async (accountId: string): Promise<ScanState> => {
    const response = await api.get('/catalog-monitor/scan', { params: { account_id: accountId } })
    return response.data
  },

  getCapabilities: async (accountId: string): Promise<CatalogCapabilities | null> => {
    const response = await api.get('/catalog-monitor/capabilities', {
      params: { account_id: accountId },
    })
    return response.data ?? null
  },

  checkCapabilities: async (accountId: string): Promise<CatalogCapabilities> => {
    const response = await api.post(
      '/catalog-monitor/capabilities/check',
      { account_id: accountId },
      { timeout: LONG_TIMEOUT_MS }, // five Amazon probes, each may wait out throttling
    )
    return response.data
  },

  // ---- content protection (R3) ----

  listAnomalies: async (
    accountId: string,
    params: { kind?: string; status?: string; search?: string } = {},
  ): Promise<CatalogAnomaly[]> => {
    const response = await api.get('/catalog-monitor/anomalies', {
      params: { account_id: accountId, ...params },
    })
    return response.data
  },

  /** Creates and validates one restore request per ASIN: Amazon is called once per ASIN. */
  restoreAnomalies: async (anomalyIds: string[]): Promise<ChangeBatchResponse> => {
    const response = await api.post(
      '/catalog-monitor/anomalies/restore',
      { anomaly_ids: anomalyIds },
      { timeout: LONG_TIMEOUT_MS },
    )
    return response.data
  },

  acceptAnomaly: async (anomalyId: string): Promise<CatalogAnomaly> => {
    const response = await api.post(
      `/catalog-monitor/anomalies/${encodeURIComponent(anomalyId)}/accept`,
    )
    return response.data
  },

  getHistory: async (accountId: string, asin: string): Promise<HistoryVersion[]> => {
    const response = await api.get(`/catalog-monitor/history/${encodeURIComponent(asin)}`, {
      params: { account_id: accountId },
    })
    return response.data
  },

  getBaselineStatus: async (accountId: string): Promise<BaselineStatus> => {
    const response = await api.get('/catalog-monitor/baselines/status', {
      params: { account_id: accountId },
    })
    return response.data
  },

  /** Approve the latest live content as the reference (all ASINs, or the given ones). */
  approveBaselines: async (accountId: string, asins?: string[]): Promise<{ count: number }> => {
    const response = await api.post('/catalog-monitor/baselines', {
      account_id: accountId,
      asins: asins ?? null,
    })
    return response.data
  },

  // ---- variations (R2) ----

  listVariations: async (accountId: string): Promise<VariationFamily[]> => {
    const response = await api.get('/catalog-monitor/variations', {
      params: { account_id: accountId },
    })
    return response.data
  },

  restoreVariation: async (
    accountId: string,
    parentAsin: string,
    childAsins?: string[],
  ): Promise<ChangeBatchResponse> => {
    const response = await api.post(
      '/catalog-monitor/variations/restore',
      { account_id: accountId, parent_asin: parentAsin, child_asins: childAsins ?? null },
      { timeout: LONG_TIMEOUT_MS },
    )
    return response.data
  },

  // ---- approval queue (R2-R4) ----

  listChanges: async (
    accountId: string,
    params: { batch_id?: string; status?: ChangeRequestStatus } = {},
  ): Promise<ChangeRequest[]> => {
    const response = await api.get('/catalog-monitor/changes', {
      params: { account_id: accountId, ...params },
    })
    return response.data
  },

  approveChanges: async (ids: string[]): Promise<ChangeActionResponse> => {
    const response = await api.post('/catalog-monitor/changes/approve', { ids })
    return response.data
  },

  rejectChanges: async (ids: string[]): Promise<ChangeActionResponse> => {
    const response = await api.post('/catalog-monitor/changes/reject', { ids })
    return response.data
  },

  /** Sends approved requests to Amazon: one call per SKU, or one feed above the threshold. */
  submitChanges: async (ids: string[]): Promise<ChangeActionResponse> => {
    const response = await api.post(
      '/catalog-monitor/changes/submit',
      { ids },
      { timeout: LONG_TIMEOUT_MS },
    )
    return response.data
  },

  /** Approved file-only requests the operator uploaded by hand on Vendor Central. */
  markUploaded: async (ids: string[]): Promise<ChangeActionResponse> => {
    const response = await api.post('/catalog-monitor/changes/mark-uploaded', { ids })
    return response.data
  },

  refreshFeed: async (accountId: string, feedId: string): Promise<ChangeRequest[]> => {
    const response = await api.post(
      '/catalog-monitor/changes/refresh-feed',
      { account_id: accountId, feed_id: feedId },
      { timeout: LONG_TIMEOUT_MS },
    )
    return response.data
  },

  /** The batch's approved and file-only requests as a JSON_LISTINGS_FEED file for Vendor Central. */
  checkVendorFile: async (accountId: string, batchId: string) => {
    const response = await api.get<{
      checks: Array<{ id: string; sku: string | null; product_type: string | null; parent_sku: string | null; reason: string | null }>
      feed: { header: { sellerId: string }; messages: Array<{ sku: string; productType: string }> } | null
    }>('/catalog-monitor/changes/file-preflight', { params: { account_id: accountId, batch_id: batchId }, timeout: 22000 })
    return response.data
  },

  downloadFeedFile: async (batchId: string): Promise<FeedFileDownload> => {
    const response = await withJsonError(
      api.get('/catalog-monitor/changes/feed-file', {
        params: { batch_id: batchId },
        responseType: 'blob',
      }),
    )
    const blob: Blob = response.data
    let messages: number
    try {
      const document = JSON.parse(await blob.text()) as { messages?: unknown[] }
      messages = Array.isArray(document.messages) ? document.messages.length : 0
    } catch {
      messages = 0
    }
    // Readable only when the API is same-origin or exposes the header through CORS.
    const header = response.headers['x-skipped-requests']
    const skippedIds =
      typeof header === 'string' ? header.split(',').map((s) => s.trim()).filter(Boolean) : null
    return { blob, filename: `listings-feed-${batchId}.json`, messages, skippedIds }
  },

  // ---- bulk export, upload and new items (R4) ----

  exportCatalog: async (accountId: string): Promise<Blob> => {
    const response = await withJsonError(
      api.get('/catalog-monitor/export', {
        params: { account_id: accountId },
        responseType: 'blob',
        timeout: LONG_TIMEOUT_MS,
      }),
    )
    return response.data
  },

  /** ``update`` creates validated change requests; ``baseline`` (admin) stores the file as the reference. */
  uploadBulk: async (
    accountId: string,
    mode: BulkUploadMode,
    file: File,
  ): Promise<BulkUploadResponse | BaselineUploadResponse> => {
    const form = new FormData()
    form.append('account_id', accountId)
    form.append('mode', mode)
    form.append('file', file)
    const response = await api.post('/catalog-monitor/bulk/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: LONG_TIMEOUT_MS,
    })
    return response.data
  },

  newItemsTemplate: async (accountId: string, productType: string): Promise<Blob> => {
    const response = await withJsonError(
      api.get('/catalog-monitor/new-items/template', {
        params: { account_id: accountId, product_type: productType },
        responseType: 'blob',
        timeout: LONG_TIMEOUT_MS,
      }),
    )
    return response.data
  },

  uploadNewItems: async (accountId: string, file: File): Promise<BulkUploadResponse> => {
    const form = new FormData()
    form.append('account_id', accountId)
    form.append('file', file)
    const response = await api.post('/catalog-monitor/new-items/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: LONG_TIMEOUT_MS,
    })
    return response.data
  },
}

export const catalogApi = {
  getProducts: async (params?: {
    search?: string
    category?: string
    active_only?: boolean
    date_from?: string
    date_to?: string
    account_ids?: string[]
  }, signal?: AbortSignal): Promise<Product[]> => {
    // Catalog sorting, filtering, CSV export and the ASIN selectors need the
    // complete result. The API returns a plain list, so stop on a short page.
    const products: Product[] = []
    const limit = 500
    for (let offset = 0; ; offset += limit) {
      const { data } = await api.get<Product[]>('/catalog/products', {
        params: { ...params, limit, offset }, signal,
      })
      products.push(...data)
      if (data.length < limit) return products
    }
  },

  getBrands: async (params?: { account_ids?: string[] }): Promise<string[]> => {
    const response = await api.get('/catalog/brands', { params })
    return response.data
  },

  getProduct: async (asin: string): Promise<Product> => {
    const response = await api.get(`/catalog/products/${asin}`)
    return response.data
  },

  updateProduct: async (
    asin: string,
    params: {
      title?: string
      brand?: string
      category?: string
      is_active?: boolean
    },
  ): Promise<Product> => {
    const response = await api.put(`/catalog/products/${asin}`, null, { params })
    return response.data
  },

  downloadImportTemplate: async (): Promise<Blob> => {
    const response = await api.get('/catalog/import/template', { responseType: 'blob' })
    return response.data
  },

  importProducts: async (params: {
    account_id: string
    file: File
  }): Promise<ImportResult> => {
    const form = new FormData()
    form.append('file', params.file)
    const response = await api.post('/catalog/import', form, {
      params: { account_id: params.account_id },
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    return response.data
  },

  updatePrices: async (payload: {
    account_id: string
    product_type?: string
    updates: Array<{ asin?: string; sku?: string; price: number }>
  }): Promise<BulkResult<PriceUpdateResult>> => {
    const response = await api.post('/catalog/prices', {
      account_id: payload.account_id,
      product_type: payload.product_type ?? 'PRODUCT',
      updates: payload.updates,
    })
    return response.data
  },

  updateAvailability: async (
    asin: string,
    payload: {
      account_id: string
      is_available: boolean
      quantity?: number
      product_type?: string
    },
  ): Promise<AvailabilityResult> => {
    const response = await api.patch(`/catalog/products/${asin}/availability`, {
      account_id: payload.account_id,
      is_available: payload.is_available,
      quantity: payload.quantity,
      product_type: payload.product_type ?? 'PRODUCT',
    })
    return response.data
  },

  getProductHistory: async (
    asin: string,
    params: { account_id: string; limit?: number },
  ): Promise<CatalogChangeLogEntry[]> => {
    const response = await api.get(`/catalog/products/${asin}/history`, {
      params: { account_id: params.account_id, limit: params.limit ?? 50 },
    })
    return response.data
  },
}

// Strategic Recommendations API
export interface StrategicRecommendation {
  id: string
  organization_id: string
  account_id: string | null
  created_by_id: string | null
  category: 'pricing' | 'advertising' | 'inventory' | 'content'
  priority: 'high' | 'medium' | 'low'
  priority_score: number
  confidence: 'high' | 'medium' | 'low'
  title: string
  rationale: string
  expected_impact: string | null
  context: Record<string, unknown> | null
  status: 'pending' | 'implemented' | 'dismissed'
  implemented_at: string | null
  dismissed_at: string | null
  outcome_notes: string | null
  generated_by: string
  generated_at: string
  created_at: string
  updated_at: string
}

export const recommendationsApi = {
  list: async (params?: {
    status?: 'pending' | 'implemented' | 'dismissed'
    category?: 'pricing' | 'advertising' | 'inventory' | 'content'
    account_id?: string
    limit?: number
    offset?: number
  }): Promise<StrategicRecommendation[]> => {
    const response = await api.get('/recommendations', { params })
    return response.data
  },

  get: async (id: string): Promise<StrategicRecommendation> => {
    const response = await api.get(`/recommendations/${id}`)
    return response.data
  },

  updateStatus: async (
    id: string,
    payload: {
      status: 'pending' | 'implemented' | 'dismissed'
      outcome_notes?: string
    },
  ): Promise<StrategicRecommendation> => {
    const response = await api.patch(`/recommendations/${id}`, payload)
    return response.data
  },

  remove: async (id: string): Promise<void> => {
    await api.delete(`/recommendations/${id}`)
  },

  generate: async (payload?: {
    lookback_days?: number | null
    language?: 'en' | 'it'
    account_id?: string
    asin?: string
  }): Promise<{ created_count: number; recommendations: StrategicRecommendation[] }> => {
    const response = await api.post('/recommendations/generate', payload ?? {})
    return response.data
  },

  exportXlsx: async (params: {
    status?: 'pending' | 'implemented' | 'dismissed'
    category?: 'pricing' | 'advertising' | 'inventory' | 'content'
    account_id?: string
    asin?: string
    ids?: string[]
    language?: 'en' | 'it'
    limit?: number
  }): Promise<Blob> => {
    const response = await api.post('/exports/recommendations-xlsx', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },
}

// Exports API
export const exportsApi = {
  exportExcel: async (params: {
    start_date: string
    end_date: string
    include_sales?: boolean
    include_advertising?: boolean
    account_ids?: string[]
  }): Promise<Blob> => {
    const response = await api.post('/exports/excel', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },

  exportPowerPoint: async (params: {
    report_types?: ('sales' | 'inventory' | 'advertising')[]
    start_date: string
    end_date: string
    account_ids?: string[]
    group_by?: string
    language?: 'en' | 'it'
  }): Promise<Blob> => {
    const response = await api.post('/exports/powerpoint', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },

  exportBundle: async (params: {
    report_types: string[]
    start_date: string
    end_date: string
    account_ids?: string[]
    group_by?: string
    low_stock_only?: boolean
    language?: 'en' | 'it'
    include_comparison?: boolean
  }): Promise<Blob> => {
    const response = await api.post('/exports/bundle', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },

  exportExcelBundle: async (params: {
    report_types: string[]
    start_date: string
    end_date: string
    account_ids?: string[]
    group_by?: string
    low_stock_only?: boolean
    language?: 'en' | 'it'
    include_comparison?: boolean
    template?: 'clean' | 'corporate' | 'executive'
  }): Promise<Blob> => {
    const response = await api.post('/exports/excel-bundle', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },

  exportCsvPackage: async (params: {
    report_type: 'sales' | 'inventory' | 'advertising'
    start_date: string
    end_date: string
    account_ids?: string[]
    group_by?: string
    low_stock_only?: boolean
    language?: 'en' | 'it'
    include_comparison?: boolean
  }): Promise<Blob> => {
    const response = await api.post('/exports/csv', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },

  exportForecastExcel: async (params: {
    forecast_id: string
    template?: 'clean' | 'corporate' | 'executive'
    language?: 'en' | 'it'
  }): Promise<Blob> => {
    const response = await api.post('/exports/forecast-excel', null, {
      params,
      responseType: 'blob',
    })
    return response.data
  },

  createForecastPackage: async (params: {
    forecast_id: string
    template?: 'clean' | 'corporate' | 'executive'
    language?: 'en' | 'it'
    include_insights: boolean
  }): Promise<ForecastExportJob> => {
    const response = await api.post('/exports/forecast-package', params)
    return response.data
  },

  getForecastPackage: async (jobId: string): Promise<ForecastExportJob> => {
    const response = await api.get(`/exports/forecast-package/${jobId}`)
    return response.data
  },

  downloadForecastPackage: async (jobId: string): Promise<Blob> => {
    const response = await api.get(`/exports/forecast-package/${jobId}/download`, {
      responseType: 'blob',
    })
    return response.data
  },

  exportMarketResearchPdf: async (params: {
    report_id: string
    language: string
    chart_images?: Record<string, string>
  }): Promise<Blob> => {
    const response = await api.post('/exports/market-research-pdf', params, {
      responseType: 'blob',
    })
    return response.data
  },
}

// Market Research API
export const marketResearchApi = {
  generate: async (params: {
    source_asin?: string
    account_id: string
    language: string
    extra_competitor_asins?: string[]
    market_competitor_asins?: string[]
    market_search_results?: MarketSearchResult[]
    search_query?: string
    search_type?: string
  }): Promise<MarketResearchReport> => {
    const response = await api.post('/market-research/generate', params)
    return response.data
  },

  list: async (params?: { account_id?: string; limit?: number; offset?: number }): Promise<MarketResearchListItem[]> => {
    const response = await api.get('/market-research', { params })
    return response.data
  },

  get: async (id: string): Promise<MarketResearchReport> => {
    const response = await api.get(`/market-research/${id}`)
    return response.data
  },

  getComparisonMatrix: async (id: string): Promise<ComparisonMatrixResponse> => {
    const response = await api.get(`/market-research/${id}/comparison-matrix`)
    return response.data
  },

  delete: async (id: string): Promise<void> => {
    await api.delete(`/market-research/${id}`)
  },

  completeMetrics: async (params: {
    account_id: string
    report_id?: string
    targets: { asin: string; fields: ('price' | 'rating' | 'review_count')[] }[]
  }): Promise<MarketSearchResult[]> => {
    const response = await api.post('/market-research/complete-metrics', params, { timeout: 90000 })
    return response.data
  },

  marketSearch: async (params: {
    account_id: string
    search_type: string
    query: string
    language?: string
    enrich_asin?: boolean
    reference_only?: boolean
  }): Promise<MarketSearchResponse> => {
    // A single ASIN can require sequential catalog, pricing and Helium 10 requests.
    const response = await api.post('/market-research/market-search', params, { timeout: 90000 })
    return response.data
  },
}

// Competitor Tracking API
export const competitorsApi = {
  fillReviews: async (): Promise<{ checked: number; updated: number; error: string | null }> =>
    (await api.post('/competitors/helium10/reviews', undefined, { timeout: LONG_TIMEOUT_MS })).data,

  list: async (): Promise<TrackedCompetitor[]> => {
    const response = await api.get('/competitors')
    return response.data
  },

  add: async (params: { asin: string; account_id: string }): Promise<TrackedCompetitor> => {
    const response = await api.post('/competitors', params)
    return response.data
  },

  remove: async (id: string): Promise<void> => {
    await api.delete(`/competitors/${id}`)
  },

  history: async (id: string, days = 90): Promise<CompetitorHistoryResponse> => {
    const response = await api.get(`/competitors/${id}/history`, { params: { days } })
    return response.data
  },
}

export interface Helium10Market {
  id: number
  name: string
  marketplace: string | null
  type: 'keywords' | 'brands' | 'asins' | 'automatic' | 'subcategories' | 'other'
  products: number | null
}

export interface Helium10MarketsResponse {
  connected: boolean
  markets: Helium10Market[]
  error: string | null
}

export interface Helium10Product {
  asin: string
  product_name: string
  brand: string | null
  category: string | null
  units: number
  revenue: number
  price: number | null
  rating: number | null
  reviews: number | null
  sellers: number | null
  images: number | null
  bsr: number | null
  buy_box_owner: string | null
}

export interface Helium10Snapshot {
  source: 'helium10_mt360'
  market_id: number
  market_name: string
  marketplace: string | null
  currency: string | null
  start_date: string
  end_date: string
  total_revenue: number | null
  total_units: number | null
  products: Helium10Product[]
}

export const brandAnalysisApi = {
  create: async (params: {
    brand_name: string
    account_id?: string
    language?: 'en' | 'it'
    mode?: 'internal' | 'manual' | 'helium10_mt360'
    market_type?: 'brand' | 'asin'
    market_query?: string
    asin_list?: string[]
    helium10_market_id?: number
  }): Promise<BrandAnalysisJob> => {
    const response = await api.post('/brand-analysis', params)
    return response.data
  },

  // Market Tracker 360 markets of the connected Helium 10 account.
  helium10Markets: async (refresh = false): Promise<Helium10MarketsResponse> => {
    const response = await api.get('/brand-analysis/helium10/markets', {
      params: refresh ? { refresh: true } : undefined,
      timeout: 90000,
    })
    return response.data
  },

  helium10Snapshot: async (marketId: number, days: 28 | 91): Promise<Helium10Snapshot> => {
    const response = await api.post('/brand-analysis/helium10/market-snapshot', {
      market_id: marketId, days,
    }, { timeout: LONG_TIMEOUT_MS })
    return response.data
  },

  beginHelium10Connection: async (): Promise<{ url: string }> =>
    (await api.post('/brand-analysis/helium10/connect')).data,

  completeHelium10Connection: async (code: string, state: string): Promise<void> => {
    await api.post('/brand-analysis/helium10/connect/complete', { code, state })
  },

  list: async (params?: { limit?: number; offset?: number }): Promise<BrandAnalysisListItem[]> => {
    const response = await api.get('/brand-analysis', { params })
    return response.data
  },

  get: async (id: string): Promise<BrandAnalysisJob> => {
    const response = await api.get(`/brand-analysis/${id}`)
    return response.data
  },

  upload: async (id: string, year: 2024 | 2025, file: File): Promise<BrandAnalysisJob> => {
    const form = new FormData()
    form.append('file', file)
    const response = await api.post(`/brand-analysis/${id}/upload/${year}`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    return response.data
  },

  start: async (id: string): Promise<BrandAnalysisJob> => {
    const response = await api.post(`/brand-analysis/${id}/start`)
    return response.data
  },

  cancel: async (id: string): Promise<BrandAnalysisJob> => {
    const response = await api.post(`/brand-analysis/${id}/cancel`)
    return response.data
  },

  download: async (id: string): Promise<Blob> => {
    const response = await withJsonError(api.get(`/brand-analysis/${id}/download`, {
      responseType: 'blob', timeout: LONG_TIMEOUT_MS,
    }))
    return response.data
  },

  delete: async (id: string): Promise<void> => {
    await api.delete(`/brand-analysis/${id}`)
  },
}

export const brandPulseApi = {
  get: async (params: {
    account_ids?: string[]
    window_days?: number
    end_date?: string
    language?: 'en' | 'it'
  }): Promise<BrandPulseResponse> => {
    const response = await api.get('/brand-pulse', { params })
    return response.data
  },
}

export const brandIntelligenceApi = {
  listReports: async (params: {
    account_id: string
    limit?: number
  }): Promise<BrandIntelligenceReportListItem[]> => {
    const response = await api.get('/brand-intelligence/reports', { params })
    return response.data
  },

  getReport: async (id: string): Promise<BrandIntelligenceReport> => {
    const response = await api.get(`/brand-intelligence/reports/${id}`)
    return response.data
  },

  getLatest: async (accountId: string): Promise<BrandIntelligenceReport | null> => {
    try {
      const response = await api.get('/brand-intelligence/reports/latest', {
        params: { account_id: accountId },
      })
      return response.data ?? null
    } catch (error) {
      if (axios.isAxiosError(error) && error.response?.status === 404) {
        return null
      }
      throw error
    }
  },

  generate: async (params: {
    account_id: string
    week?: string
  }): Promise<BrandIntelligenceGenerateResponse> => {
    const response = await api.post('/brand-intelligence/generate', params)
    return response.data
  },

  getSchedule: async (accountId: string): Promise<BrandIntelligenceSchedule> => {
    const response = await api.get('/brand-intelligence/schedule', {
      params: { account_id: accountId },
    })
    return response.data
  },

  updateSchedule: async (
    data: BrandIntelligenceSchedule,
  ): Promise<BrandIntelligenceSchedule> => {
    const response = await api.put('/brand-intelligence/schedule', data)
    return response.data
  },
}

export const alertsApi = {
  getSummary: async (params: AlertScope = {}): Promise<AlertSummary> => {
    const response = await api.get('/alerts/summary', { params })
    return response.data
  },

  listRules: async (): Promise<AlertRule[]> => {
    const response = await api.get('/alerts/rules')
    return response.data
  },

  createRule: async (data: {
    name: string
    alert_type: AlertType
    conditions: Record<string, unknown>
    applies_to_accounts?: string[] | null
    applies_to_asins?: string[] | null
    notification_channels?: string[]
    notification_emails?: string[] | null
    webhook_url?: string | null
  }): Promise<AlertRule> => {
    const response = await api.post('/alerts/rules', data)
    return response.data
  },

  updateRule: async (id: string, data: Partial<AlertRule>): Promise<AlertRule> => {
    const response = await api.put(`/alerts/rules/${id}`, data)
    return response.data
  },

  deleteRule: async (id: string): Promise<void> => {
    await api.delete(`/alerts/rules/${id}`)
  },

  getAlerts: async (params?: {
    severity?: string
    status?: AlertStatus
    type?: AlertType
    account_id?: string
    account_ids?: string[]
    asin?: string
    limit?: number
    offset?: number
  }): Promise<AlertListResponse> => {
    const response = await api.get('/alerts', { params })
    return response.data
  },

  getHistory: async (params?: {
    severity?: string
    status?: AlertStatus
    type?: AlertType
    account_id?: string
    asin?: string
    limit?: number
    offset?: number
  }): Promise<AlertListResponse> => {
    return alertsApi.getAlerts(params)
  },

  updateAlertReadState: async (id: string, read = true): Promise<AlertMutationResponse> => {
    const response = await api.patch(`/alerts/${id}`, { read })
    return response.data
  },

  markAsRead: async (id: string): Promise<AlertMutationResponse> => {
    return alertsApi.updateAlertReadState(id, true)
  },

  markAllAsRead: async (params: AlertScope = {}): Promise<AlertBulkMutationResponse> => {
    const response = await api.patch('/alerts', {
      read: true, scope: Object.values(params).some(Boolean) ? 'filtered' : 'all', ...params,
    })
    return response.data
  },

  getUnreadCount: async (): Promise<{ count: number }> => {
    const response = await api.get('/alerts/unread-count')
    return response.data
  },
}

export default api
