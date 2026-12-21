import { lazy, Suspense, useEffect, useState } from 'react'
import { demoDestination, isDemoRoute } from '@/lib/demoAccount'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'
import { Loader2 } from 'lucide-react'
import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { useAuthStore } from '@/store/authStore'
import { Toaster } from '@/components/ui/toaster'
import Layout from '@/components/Layout'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import Login from '@/pages/Login'
import ForgotPassword from '@/pages/ForgotPassword'
import ResetPassword from '@/pages/ResetPassword'
import AmazonOAuthForward from '@/pages/AmazonOAuthForward'

const DemoReport = lazy(() => import('@/pages/DemoReport'))
const Dashboard = lazy(() => import('@/pages/Dashboard'))
const Performance = lazy(() => import('@/pages/Performance'))
const ProductAnalytics = lazy(() => import('@/pages/ProductAnalytics'))
const Forecasts = lazy(() => import('@/pages/Forecasts'))
const MarketResearch = lazy(() => import('@/pages/MarketResearch'))
const BrandAnalysis = lazy(() => import('@/pages/BrandAnalysis'))
const Catalog = lazy(() => import('@/pages/Catalog'))
const Recommendations = lazy(() => import('@/pages/Recommendations'))
const Settings = lazy(() => import('@/pages/Settings'))
const Advertising = lazy(() => import('@/pages/Advertising'))
// Gate the import as well as the route so default builds ship no review bundle.
const AdsAutomation = import.meta.env.VITE_ADS_AUTOMATION_REVIEW === 'true'
  ? lazy(() => import('@/pages/AdsAutomation'))
  : null
const CampaignDetails = lazy(() => import('@/pages/CampaignDetails'))
const Alerts = lazy(() => import('@/pages/Alerts'))
const Accounts = lazy(() => import('@/pages/Accounts'))
const Docs = lazy(() => import('@/pages/Docs'))
const NotFound = lazy(() => import('@/pages/NotFound'))

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { isAuthenticated } = useAuthStore()
  const location = useLocation()

  if (!isAuthenticated) {
    return <Navigate to="/login" replace state={isDemoRoute(location) ? { demo: location.pathname } : null} />
  }

  return <>{children}</>
}

function LegacyPerformanceLink() {
  const { search, hash } = useLocation()
  return <Navigate to={{ pathname: '/performance', search, hash }} replace />
}

function App() {
  const { isAuthenticated, loadUser, logout, error, isLoading } = useAuthStore()
  const { t, language } = useTranslation()
  const location = useLocation()
  const demo = isDemoRoute(location)
  const [authChecked, setAuthChecked] = useState(false)

  useEffect(() => {
    document.documentElement.lang = language
  }, [language])

  useEffect(() => {
    void loadUser().finally(() => setAuthChecked(true))
    const onStorage = (event: StorageEvent) => {
      if (event.key === 'access_token' && !localStorage.getItem('access_token')) {
        window.location.replace('/login')
      }
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [loadUser])

  const loading = (
    <div role="status" className="grid min-h-48 place-items-center">
      <Loader2 className="h-7 w-7 animate-spin text-primary" />
      <span className="sr-only">{t('common.loading')}</span>
    </div>
  )

  if (!authChecked) return loading
  if (error === 'sessionUnavailable') {
    return (
      <main className="mx-auto max-w-md space-y-4 p-6">
        <p role="alert">{t('login.sessionUnavailable')}</p>
        <div className="flex flex-wrap gap-3">
          <Button disabled={isLoading} onClick={() => void loadUser()}>{t('common.retry')}</Button>
          <Button disabled={isLoading} variant="outline" onClick={() => void logout()}>{t('nav.logout')}</Button>
        </div>
      </main>
    )
  }

  return (
    <ErrorBoundary>
      <Suspense fallback={loading}>
        <Routes>
          <Route path="/login" element={
            isAuthenticated ? <Navigate to={demoDestination(location.state)} replace /> : <Login />
          } />
          <Route path="/forgot-password" element={
            isAuthenticated ? <Navigate to="/" replace /> : <ForgotPassword />
          } />
          <Route path="/reset-password" element={
            isAuthenticated ? <Navigate to="/" replace /> : <ResetPassword />
          } />
          <Route path="/amazon/callback" element={<AmazonOAuthForward />} />

          <Route path="/" element={
            <ProtectedRoute>
              <Layout />
            </ProtectedRoute>
          }>
            <Route index element={<Dashboard />} />
            <Route path="accounts" element={<Accounts />} />
            <Route path="performance" element={demo ? <DemoReport /> : <Performance />} />
            <Route path="reports" element={<LegacyPerformanceLink />} />
            <Route path="analytics" element={<LegacyPerformanceLink />} />
            <Route path="analytics/product/:asin" element={<ProductAnalytics />} />
            <Route path="advertising" element={<Advertising />} />
            {AdsAutomation && (
              <Route path="ads-automation" element={<AdsAutomation />} />
            )}
            <Route path="advertising/campaigns/:accountId/:campaignId" element={<CampaignDetails />} />
            <Route path="forecasts" element={<Forecasts />} />
            <Route path="market-research" element={<MarketResearch />} />
            <Route
              path="brand-analysis"
              element={
                <ErrorBoundary>
                  {demo ? <DemoReport /> : <BrandAnalysis />}
                </ErrorBoundary>
              }
            />
            <Route path="brand-intelligence" element={<Navigate to="/performance" replace />} />
            <Route path="brand-pulse" element={<Navigate to="/performance?tab=ads-vs-organic" replace />} />
            <Route path="catalog" element={demo ? <DemoReport /> : <Catalog />} />
            <Route path="recommendations" element={<Recommendations />} />
            <Route path="alerts" element={<Alerts />} />
            <Route path="settings" element={<Settings />} />
            <Route path="docs" element={<Docs />} />
            <Route path="docs/:slug" element={<Docs />} />
            <Route path="*" element={<NotFound />} />
          </Route>

          <Route
            path="*"
            element={isAuthenticated ? <Navigate to="/" replace /> : <Navigate to="/login" replace />}
          />
        </Routes>
      </Suspense>
      <Toaster />
    </ErrorBoundary>
  )
}

export default App
