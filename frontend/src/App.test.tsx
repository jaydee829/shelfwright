import { fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { AuthStatus } from './auth/AuthContext'

const state = vi.hoisted(() => ({ status: 'loading' as AuthStatus, retry: vi.fn(), signOut: vi.fn() }))

vi.mock('./auth/AuthContext', () => ({
  AuthProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
  useAuth: () => ({
    status: state.status,
    user: { email: 'friend@example.com', displayName: 'Friend' },
    retryAccess: state.retry,
    signIn: vi.fn(),
    signOut: state.signOut,
  }),
}))

// NotInvited now talks to the API on mount (GH #165); its behaviour has its own test file.
vi.mock('./components/NotInvited', () => ({ default: () => <div>not-invited-screen</div> }))

// Views render nothing meaningful here; we only assert the gate + shell.
vi.mock('./views/ChatView', () => ({ default: () => <div>chat-view</div> }))
vi.mock('./views/HistoryView', () => ({ default: () => <div>history-view</div> }))
vi.mock('./views/ToReadView', () => ({ default: () => <div>to-read-view</div> }))
vi.mock('./views/AnalysisView', () => ({ default: () => <div>analysis-view</div> }))
vi.mock('./views/AddBookView', () => ({ default: () => <div>add-view</div> }))
vi.mock('./views/HistoryEditView', () => ({ default: () => <div>history-edit-view</div> }))
vi.mock('./views/ImportView', () => ({ default: () => <div>ImportView</div> }))
vi.mock('./views/SettingsView', () => ({
  default: ({ section }: { section?: string }) => <div>{section ? `settings-view ${section}` : 'settings-view'}</div>,
}))
vi.mock('./views/RateView', () => ({ default: () => <div>rate-view</div> }))
// The shell holds the ratings being saved, which reach the API client and through it firebase.
vi.mock('./auth/firebase', () => ({ getIdToken: vi.fn() }))

import App from './App'

describe('App gate', () => {
  it('shows the sign-in screen when signed out', () => {
    state.status = 'signedOut'
    render(<App />)
    expect(screen.getByRole('button', { name: /sign in with google/i })).toBeInTheDocument()
  })

  it('shows the not-invited screen for a verified stranger', () => {
    state.status = 'notInvited'
    render(<App />)
    expect(screen.getByText('not-invited-screen')).toBeInTheDocument()
  })

  it('offers a retry without entering the app when access cannot be checked', () => {
    state.status = 'accessError'
    render(<App />)
    // Reassures that the Google sign-in itself worked, and must not read as a rejection.
    expect(screen.getByRole('alert')).toHaveTextContent(/sign-in as friend@example\.com is fine/i)
    expect(screen.getByRole('heading', { name: /couldn't check your access/i })).toBeInTheDocument()
    expect(screen.queryByText('not-invited-screen')).not.toBeInTheDocument()
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /try again/i }))
    expect(state.retry).toHaveBeenCalledOnce()
    fireEvent.click(screen.getByRole('button', { name: /sign out/i }))
    expect(state.signOut).toHaveBeenCalledOnce()
  })

  it('renders the shell with the chat view when ready', () => {
    state.status = 'ready'
    render(<App />)
    expect(screen.getByText('chat-view')).toBeInTheDocument()
    expect(screen.getByRole('navigation')).toBeInTheDocument()
  })

  it.each(['/to-read', '/recommendations'])('renders the To Read view at %s', (path) => {
    // /recommendations was the Picks tab: old bookmarks and home-screen shortcuts must land.
    state.status = 'ready'
    window.history.pushState({}, '', path)
    render(<App />)
    expect(screen.getByText('to-read-view')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/to-read')
  })

  it('renders the import route', () => {
    state.status = 'ready'
    window.history.pushState({}, '', '/import')
    render(<App />)
    expect(screen.getByText('ImportView')).toBeInTheDocument()
  })

  it.each([
    ['/settings', 'settings-view'],
    // The key section's own address (#192): a later "Open Settings" button in the chat lands here.
    ['/settings/claude-key', 'settings-view claude-key'],
  ])('renders the Settings page at %s', (path, shown) => {
    state.status = 'ready'
    window.history.pushState({}, '', path)
    render(<App />)
    expect(screen.getByText(shown)).toBeInTheDocument()
    expect(window.location.pathname).toBe(path)
  })
})
