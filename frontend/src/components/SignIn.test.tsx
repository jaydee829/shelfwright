import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ signIn: vi.fn() }),
}))

import { CREDITED_SOURCES, expectDataCredit } from '../test/dataCredit'
import SignIn from './SignIn'

describe('SignIn branding', () => {
  it('shows Shelfwright as the product name with the reading-companion subtitle', () => {
    render(<SignIn />)
    expect(screen.getByRole('heading', { name: /Shelfwright/ })).toBeInTheDocument()
    expect(screen.getByText('Your personal reading companion.')).toBeInTheDocument()
  })

  it('names the sources of the book data in one line, below the sign-in button', () => {
    render(<SignIn />)
    const line = expectDataCredit()
    const button = screen.getByRole('button', { name: 'Sign in with Google' })
    expect(button.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getAllByRole('button')).toHaveLength(1)
    expect(screen.getAllByRole('link')).toHaveLength(CREDITED_SOURCES.length)
  })
})
