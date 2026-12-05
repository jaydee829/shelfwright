import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { probeAccess } from '../api/client'
import { onAuth, signInWithGoogle, signOutUser } from './firebase'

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
    const access = await probeAccess().catch(() => 'error' as const)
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
