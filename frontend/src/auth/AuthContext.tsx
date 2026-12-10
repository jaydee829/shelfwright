import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { probeAccess } from '../api/client'
import { withRetry } from '../lib/retry'
import { onAuth, signInWithGoogle, signOutUser } from './firebase'

const PROBE_RETRIES = 2

export type AuthStatus = 'loading' | 'signedOut' | 'notInvited' | 'accessError' | 'ready'

interface AuthUser {
  email: string | null
  displayName?: string | null
}

interface AuthValue {
  status: AuthStatus
  user: AuthUser | null
  retryAccess: () => void
  signIn: () => Promise<unknown>
  signOut: () => Promise<void>
}

const AuthContext = createContext<AuthValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>('loading')
  const [user, setUser] = useState<AuthUser | null>(null)

  const currentProbe = useRef<symbol | null>(null)

  const checkAccess = useCallback(async () => {
    const request = Symbol('access probe')
    currentProbe.current = request
    setStatus('loading')
    // Only an explicit not-invited response is a denial. Network/token failures
    // and transient HTTP errors are recoverable without another Firebase login.
    // This is the first authed call after sign-in, i.e. the one a Cloud Run cold start
    // hits — so it retries quietly before giving up to the "Try again" screen.
    const access = await withRetry(
      async () => {
        const result = await probeAccess()
        if (result === 'error') throw new Error('access probe failed')
        return result
      },
      { retries: PROBE_RETRIES, keepGoing: () => currentProbe.current === request },
    ).catch(() => 'error' as const)
    if (currentProbe.current === request) setStatus(access === 'error' ? 'accessError' : access)
  }, [])

  useEffect(() => {
    const unsubscribe = onAuth((fbUser) => {
      if (!fbUser) {
        currentProbe.current = null
        setUser(null)
        setStatus('signedOut')
        return
      }
      setUser({ email: fbUser.email, displayName: fbUser.displayName })
      void checkAccess()
    })
    return () => {
      currentProbe.current = null
      unsubscribe()
    }
  }, [checkAccess])

  return (
    <AuthContext.Provider value={{ status, user, retryAccess: checkAccess, signIn: signInWithGoogle, signOut: signOutUser }}>
      {children}
    </AuthContext.Provider>
  )
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
