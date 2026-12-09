import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ signOut: vi.fn() }))

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ user: { email: 'ada@example.com' }, signOut: h.signOut }),
}))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    detail: string
    constructor(status: number, detail: string) {
      super(detail)
      this.status = status
      this.detail = detail
    }
  }
  return { ApiError, getAccessRequest: vi.fn(), submitAccessRequest: vi.fn() }
})

import { ApiError, getAccessRequest, submitAccessRequest } from '../api/client'
import NotInvited from './NotInvited'

const state = (status: 'none' | 'pending' | 'approved') => ({ status })

async function fillAndSubmit(first: string, last: string) {
  const user = userEvent.setup()
  if (first) await user.type(await screen.findByLabelText('First name'), first)
  if (last) await user.type(await screen.findByLabelText('Last name'), last)
  await user.click(await screen.findByRole('button', { name: 'Request access' }))
}

describe('NotInvited request-access page', () => {
  beforeEach(() => {
    vi.mocked(getAccessRequest).mockReset()
    vi.mocked(submitAccessRequest).mockReset()
    h.signOut.mockReset()
  })

  it('shows the form for someone with no request, naming their Google address', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('none'))
    render(<NotInvited />)
    expect(await screen.findByLabelText('First name')).toBeInTheDocument()
    expect(screen.getByLabelText('Last name')).toBeInTheDocument()
    expect(screen.getByText('ada@example.com')).toBeInTheDocument()
    // The email is the verified Google address — there must be no field to type one.
    expect(screen.queryByLabelText(/email/i)).not.toBeInTheDocument()
    expect(screen.getAllByRole('textbox')).toHaveLength(2)
  })

  it('submits trimmed names and switches to "request received"', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('none'))
    vi.mocked(submitAccessRequest).mockResolvedValueOnce(state('pending'))
    render(<NotInvited />)
    await fillAndSubmit('  Ada ', 'Lovelace')
    expect(await screen.findByRole('heading', { name: /Request received/ })).toBeInTheDocument()
    expect(submitAccessRequest).toHaveBeenCalledTimes(1)
    expect(submitAccessRequest).toHaveBeenCalledWith('Ada', 'Lovelace')
    expect(screen.queryByRole('button', { name: 'Request access' })).not.toBeInTheDocument()
  })

  it('requires both names and does not call the server without them', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('none'))
    render(<NotInvited />)
    await fillAndSubmit('Ada', '')
    expect(await screen.findByRole('alert')).toHaveTextContent(/first and last name/i)
    expect(submitAccessRequest).not.toHaveBeenCalled()
  })

  it("shows the server's wording when a name is rejected and keeps the form", async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('none'))
    vi.mocked(submitAccessRequest).mockRejectedValueOnce(
      new ApiError(422, 'Names can only contain letters, spaces, hyphens, and apostrophes.'),
    )
    render(<NotInvited />)
    await fillAndSubmit('Ada1', 'Lovelace')
    expect(await screen.findByRole('alert')).toHaveTextContent('Names can only contain letters')
    expect(screen.getByLabelText('First name')).toHaveValue('Ada1')
    expect(screen.getByRole('button', { name: 'Request access' })).toBeEnabled()
  })

  it('shows a retryable message on a server failure, never a raw status', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('none'))
    vi.mocked(submitAccessRequest).mockRejectedValueOnce(new ApiError(503, 'request access → 503'))
    render(<NotInvited />)
    await fillAndSubmit('Ada', 'Lovelace')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/try again/i)
    expect(alert).not.toHaveTextContent('503')
  })

  it('disables the form while the request is in flight (no double submit)', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('none'))
    let release: (v: ReturnType<typeof state>) => void = () => {}
    vi.mocked(submitAccessRequest).mockReturnValueOnce(new Promise((resolve) => (release = resolve)))
    render(<NotInvited />)
    await fillAndSubmit('Ada', 'Lovelace')
    const sending = await screen.findByRole('button', { name: 'Sending…' })
    expect(sending).toBeDisabled()
    expect(screen.getByLabelText('First name')).toBeDisabled()
    release(state('pending'))
    expect(await screen.findByRole('heading', { name: /Request received/ })).toBeInTheDocument()
    expect(submitAccessRequest).toHaveBeenCalledTimes(1)
  })

  it('shows "request received" straight away for a returning requester', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('pending'))
    render(<NotInvited />)
    expect(await screen.findByRole('heading', { name: /Request received/ })).toBeInTheDocument()
    expect(screen.queryByLabelText('First name')).not.toBeInTheDocument()
    expect(screen.getByText('ada@example.com')).toBeInTheDocument()
  })

  it('offers Continue when the request was approved', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('approved'))
    render(<NotInvited />)
    expect(await screen.findByRole('heading', { name: /You're in/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument()
  })

  it('falls back to the ask-the-operator message when the backend cannot answer', async () => {
    vi.mocked(getAccessRequest).mockRejectedValueOnce(new ApiError(503, 'not available'))
    render(<NotInvited />)
    expect(await screen.findByText(/Ask the operator for an invite/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Request access' })).not.toBeInTheDocument()
  })

  it.each([403, 503])('treats a %i as "request access is not available" (no retry loop)', async (status) => {
    vi.mocked(getAccessRequest).mockRejectedValueOnce(new ApiError(status, 'x'))
    render(<NotInvited />)
    expect(await screen.findByText(/Ask the operator for an invite/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it.each([
    ['a network failure', new TypeError('Failed to fetch')],
    ['a 401 during token refresh', new ApiError(401, 'x')],
    ['a 500', new ApiError(500, 'x')],
  ])('does not call %s "not invited" — it offers a retry that re-checks', async (_label, failure) => {
    vi.mocked(getAccessRequest).mockRejectedValueOnce(failure)
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('pending'))
    render(<NotInvited />)
    const retry = await screen.findByRole('button', { name: 'Try again' })
    expect(screen.queryByText(/hasn't been invited/)).not.toBeInTheDocument()
    await userEvent.setup().click(retry)
    expect(await screen.findByRole('heading', { name: /Request received/ })).toBeInTheDocument()
    expect(getAccessRequest).toHaveBeenCalledTimes(2)
  })

  it('always lets the person sign out', async () => {
    vi.mocked(getAccessRequest).mockResolvedValueOnce(state('pending'))
    render(<NotInvited />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Sign out' }))
    await waitFor(() => expect(h.signOut).toHaveBeenCalledTimes(1))
  })
})
