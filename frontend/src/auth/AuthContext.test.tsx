import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Hoisted handles so the firebase mock and the tests share the same callbacks.
const h = vi.hoisted(() => ({
  authCb: null as ((user: unknown) => void) | null,
}))

vi.mock('./firebase', () => ({
  onAuth: (cb: (user: unknown) => void) => {
    h.authCb = cb
    return () => {}
  },
  signInWithGoogle: vi.fn(),
  signOutUser: vi.fn(),
}))

vi.mock('../api/client', () => ({
  probeAccess: vi.fn(),
}))

import { probeAccess } from '../api/client'
import { AuthProvider, useAuth } from './AuthContext'

function Probe() {
  const { status, user, retryAccess } = useAuth()
  return <><div>status:{status} user:{user ? user.email : 'none'}</div><button onClick={retryAccess}>Retry</button></>
}

function renderProvider() {
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  )
}

describe('AuthContext', () => {
  beforeEach(() => {
    h.authCb = null
    vi.mocked(probeAccess).mockReset()
  })
  afterEach(() => vi.clearAllMocks())

  it('starts in loading then resolves to signedOut when no user', async () => {
    renderProvider()
    expect(screen.getByText(/status:loading/)).toBeInTheDocument()
    await act(async () => { h.authCb!(null) })
    await waitFor(() => expect(screen.getByText(/status:signedOut/)).toBeInTheDocument())
  })

  it('probes the backend and becomes ready for an invited user', async () => {
    vi.mocked(probeAccess).mockResolvedValue('ready')
    renderProvider()
    await act(async () => { h.authCb!({ email: 'friend@example.com' }) })
    await waitFor(() => expect(screen.getByText(/status:ready/)).toBeInTheDocument())
    expect(screen.getByText(/user:friend@example.com/)).toBeInTheDocument()
  })

  it('becomes notInvited when the backend rejects with 403', async () => {
    vi.mocked(probeAccess).mockResolvedValue('notInvited')
    renderProvider()
    await act(async () => { h.authCb!({ email: 'stranger@example.com' }) })
    await waitFor(() => expect(screen.getByText(/status:notInvited/)).toBeInTheDocument())
  })

  const failOnce = (failure: string) => {
    if (failure === 'network') vi.mocked(probeAccess).mockRejectedValueOnce(new TypeError('offline'))
    else vi.mocked(probeAccess).mockResolvedValueOnce('error')
  }

  it.each(['network', 'backend'])('rides out a brief %s error without showing the error screen', async (failure) => {
    // The cold-start case: the first two probes fail, the third succeeds.
    failOnce(failure)
    failOnce(failure)
    vi.mocked(probeAccess).mockResolvedValueOnce('ready')
    const seen: string[] = []
    function Recorder() {
      seen.push(useAuth().status)
      return null
    }
    render(<AuthProvider><Probe /><Recorder /></AuthProvider>)
    await act(async () => { h.authCb!({ email: 'friend@example.com' }) })
    expect(await screen.findByText(/status:ready/)).toBeInTheDocument()
    expect(probeAccess).toHaveBeenCalledTimes(3)
    expect(seen).not.toContain('accessError')
    expect(seen).not.toContain('notInvited')
  })

  it.each(['network', 'backend'])('gives up on a persistent %s error with a retry, never "not invited"', async (failure) => {
    failOnce(failure)
    failOnce(failure)
    failOnce(failure)
    vi.mocked(probeAccess).mockResolvedValueOnce('ready')
    renderProvider()
    await act(async () => { h.authCb!({ email: 'friend@example.com' }) })
    expect(await screen.findByText(/status:accessError user:friend@example.com/)).toBeInTheDocument()
    expect(probeAccess).toHaveBeenCalledTimes(3)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/status:ready/)).toBeInTheDocument()
    expect(probeAccess).toHaveBeenCalledTimes(4)
  })

  it('does not retry a 403 — not-invited is an answer, not an outage', async () => {
    vi.mocked(probeAccess).mockResolvedValueOnce('notInvited')
    renderProvider()
    await act(async () => { h.authCb!({ email: 'stranger@example.com' }) })
    expect(await screen.findByText(/status:notInvited/)).toBeInTheDocument()
    expect(probeAccess).toHaveBeenCalledTimes(1)
  })

  it('stops probing once the user signs out mid-retry', async () => {
    vi.mocked(probeAccess).mockResolvedValueOnce('error')
    renderProvider()
    await act(async () => { h.authCb!({ email: 'friend@example.com' }); h.authCb!(null) })
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)) })
    expect(screen.getByText(/status:signedOut user:none/)).toBeInTheDocument()
    expect(probeAccess).toHaveBeenCalledTimes(1)
  })

  it('ignores a probe that completes after sign-out', async () => {
    let finish!: (value: 'ready') => void
    vi.mocked(probeAccess).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    renderProvider()
    act(() => { h.authCb!({ email: 'friend@example.com' }); h.authCb!(null) })
    await act(async () => { finish('ready') })
    expect(screen.getByText(/status:signedOut user:none/)).toBeInTheDocument()
  })
})
