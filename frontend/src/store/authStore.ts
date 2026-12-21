import { isAxiosError } from 'axios'
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { User } from '@/types'
import { authApi } from '@/services/api'
import type { OrganizationWithRole } from '@/services/api'

// A short network interruption or a service restart can affect just one of
// these two GETs. Retry that check only, without reissuing login or rotation.
async function verifySessionRead<T>(read: () => Promise<T>): Promise<T> {
  try {
    return await read()
  } catch (error) {
    if (!isAxiosError(error)) throw error
    const transient = error.response
      ? [408, 502, 503, 504].includes(error.response.status)
      : ['ERR_NETWORK', 'ECONNABORTED', 'ETIMEDOUT'].includes(error.code ?? '')
    const token = localStorage.getItem('access_token')
    if (!transient || !token) throw error
    await new Promise(resolve => setTimeout(resolve, 600))
    if (localStorage.getItem('access_token') !== token) throw error
    return read()
  }
}

interface AuthState {
  user: User | null
  organization: OrganizationWithRole | null
  isAuthenticated: boolean
  isLoading: boolean
  error: string | null

  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  loadUser: () => Promise<void>
  setUser: (user: User) => void
  setOrganization: (organization: OrganizationWithRole) => void
  clearError: () => void
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      user: null,
      organization: null,
      isAuthenticated: false,
      isLoading: false,
      error: null,

      login: async (email: string, password: string) => {
        set({ isLoading: true, error: null })
        try {
          const tokens = await authApi.login(email, password)
          localStorage.setItem('access_token', tokens.access_token)
          localStorage.setItem('refresh_token', tokens.refresh_token)

          // Fetch user + organization in parallel — they don't depend on each
          // other. Use allSettled so a transient failure on the org endpoint
          // doesn't strand the user on a spinning login screen: as long as
          // /auth/me works, we authenticate and let the dashboard refetch org
          // data lazily.
          const [userResult, orgResult] = await Promise.allSettled([
            verifySessionRead(authApi.getCurrentUser),
            verifySessionRead(authApi.getOrganization),
          ])

          if (userResult.status === 'rejected') {
            throw userResult.reason
          }

          set({
            user: userResult.value,
            organization: orgResult.status === 'fulfilled' ? orgResult.value : null,
            isAuthenticated: true,
            isLoading: false,
          })
        } catch (error: unknown) {
          const errorMessage = error instanceof Error
            ? error.message
            : 'Login failed'
          set({
            error: errorMessage,
            isLoading: false
          })
          throw error
        }
      },

      logout: async () => {
        set({ isLoading: true })
        try {
          await authApi.logout()
        } catch {
          // A network outage must not keep this browser signed in.
        }
        localStorage.removeItem('access_token')
        localStorage.removeItem('refresh_token')
        set({
          user: null,
          organization: null,
          isAuthenticated: false,
          isLoading: false,
          error: null,
        })
      },

      loadUser: async () => {
        const token = localStorage.getItem('access_token')
        if (!token) {
          set({
            user: null,
            organization: null,
            isAuthenticated: false,
            isLoading: false,
          })
          return
        }

        set({ isLoading: true })
        try {
          const [user, organization] = await Promise.all([
            verifySessionRead(authApi.getCurrentUser), verifySessionRead(authApi.getOrganization),
          ])
          set({
            user,
            organization,
            error: null,
            isAuthenticated: true,
            isLoading: false
          })
        } catch {
          // The refresh handler removes refused credentials. Preserve both
          // tokens on a temporary failure and hide cached data until verified.
          set({
            user: null,
            organization: null,
            error: localStorage.getItem('access_token') ? 'sessionUnavailable' : null,
            isAuthenticated: false,
            isLoading: false
          })
        }
      },

      setUser: (user: User) => set({ user }),

      setOrganization: (organization: OrganizationWithRole) => set({ organization }),

      clearError: () => set({ error: null }),
    }),
    {
      name: 'auth-storage',
      partialize: (state) => ({
        isAuthenticated: state.isAuthenticated,
        user: state.user,
        organization: state.organization,
      }),
    }
  )
)
