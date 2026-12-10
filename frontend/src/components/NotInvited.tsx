import { useEffect, useState, type FormEvent } from 'react'
import { ApiError, getAccessRequest, submitAccessRequest } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import './NotInvited.css'

// 'unavailable' = the backend said request-access is off for this deployment or this
// identity (503 not migrated, 403 no verified email): fall back to the original "ask the
// operator" dead end rather than a broken form. 'retry' = anything transient (network,
// token refresh, 5xx) — that must not masquerade as "you were not invited".
type View = 'checking' | 'form' | 'pending' | 'approved' | 'unavailable' | 'retry'

const MAX_NAME = 50

export default function NotInvited() {
  const { user, signOut } = useAuth()
  const [view, setView] = useState<View>('checking')
  const [firstName, setFirstName] = useState('')
  const [lastName, setLastName] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let live = true
    getAccessRequest()
      .then((state) => {
        if (!live) return
        setView(state.status === 'none' ? 'form' : state.status)
      })
      .catch((err: unknown) => {
        if (!live) return
        const definitive = err instanceof ApiError && (err.status === 503 || err.status === 403)
        setView(definitive ? 'unavailable' : 'retry')
      })
    return () => {
      live = false
    }
  }, [attempt])

  async function onSubmit(e: FormEvent) {
    e.preventDefault()
    const first = firstName.trim()
    const last = lastName.trim()
    if (!first || !last) {
      setError('Please enter both your first and last name.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const state = await submitAccessRequest(first, last)
      setView(state.status === 'approved' ? 'approved' : 'pending')
    } catch (err) {
      // 422 carries the server's own wording (e.g. which characters a name may contain).
      if (err instanceof ApiError && err.status === 422) setError(err.detail)
      else setError("We couldn't send your request. Please try again in a moment.")
    } finally {
      setSubmitting(false)
    }
  }

  const signOutButton = (
    <button type="button" className="btn btn--ghost notinvited-signout" onClick={() => void signOut()}>
      Sign out
    </button>
  )

  return (
    <div className="notinvited-root">
      <div className="notinvited-card">
        {view === 'checking' && (
          <p className="notinvited-body" role="status">
            Checking your access…
          </p>
        )}

        {view === 'form' && (
          <>
            <h1 className="notinvited-title">
              <span className="notinvited-gilt" aria-hidden="true">✦</span> You're not on the list yet
            </h1>
            <p className="notinvited-body">
              You're signed in as <strong>{user?.email}</strong>. Tell us who you are and we'll ask
              the operator to let you in.
            </p>
            <form className="notinvited-form" onSubmit={onSubmit} noValidate>
              <label>
                First name
                <input
                  value={firstName}
                  onChange={(e) => setFirstName(e.target.value)}
                  autoComplete="given-name"
                  maxLength={MAX_NAME}
                  required
                  disabled={submitting}
                />
              </label>
              <label>
                Last name
                <input
                  value={lastName}
                  onChange={(e) => setLastName(e.target.value)}
                  autoComplete="family-name"
                  maxLength={MAX_NAME}
                  required
                  disabled={submitting}
                />
              </label>
              {error && (
                <p className="notinvited-error" role="alert">
                  {error}
                </p>
              )}
              <button type="submit" className="btn notinvited-submit" disabled={submitting}>
                {submitting ? 'Sending…' : 'Request access'}
              </button>
            </form>
            {signOutButton}
          </>
        )}

        {view === 'pending' && (
          <>
            <h1 className="notinvited-title">
              <span className="notinvited-gilt" aria-hidden="true">✦</span> Request received
            </h1>
            <p className="notinvited-body">
              Thanks — the operator has your request. We'll email <strong>{user?.email}</strong> if
              it's approved, and then you can sign in here.
            </p>
            {signOutButton}
          </>
        )}

        {view === 'approved' && (
          <>
            <h1 className="notinvited-title">
              <span className="notinvited-gilt" aria-hidden="true">✦</span> You're in
            </h1>
            <p className="notinvited-body">Your access was approved. Welcome to Shelfwright.</p>
            <button type="button" className="btn notinvited-submit" onClick={() => window.location.reload()}>
              Continue
            </button>
          </>
        )}

        {view === 'retry' && (
          <>
            <h1 className="notinvited-title">
              <span className="notinvited-gilt" aria-hidden="true">✦</span> Couldn't check your access
            </h1>
            <p className="notinvited-body">
              Something went wrong reaching Shelfwright. Your sign-in as <strong>{user?.email}</strong> is
              fine — please try again.
            </p>
            <button
              type="button"
              className="btn notinvited-submit notinvited-retry"
              onClick={() => {
                setView('checking')
                setAttempt((n) => n + 1)
              }}
            >
              Try again
            </button>
            {signOutButton}
          </>
        )}

        {view === 'unavailable' && (
          <>
            <h1 className="notinvited-title">
              <span className="notinvited-gilt" aria-hidden="true">✦</span> You're not on the list yet
            </h1>
            <p className="notinvited-body">
              You're signed in as <strong>{user?.email}</strong>, but this account hasn't been invited.
              Ask the operator for an invite, then sign in again.
            </p>
            {signOutButton}
          </>
        )}
      </div>
    </div>
  )
}
