import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ReplyModelLabel from './ReplyModelLabel'

describe('ReplyModelLabel', () => {
  it('names the model and the key', () => {
    render(<ReplyModelLabel variant="claude" />)
    expect(screen.getByText('Claude Sonnet 5.5, your key')).toBeInTheDocument()
  })
  it('explains a fallback and links to Settings', () => {
    render(<ReplyModelLabel variant="fallback" />)
    expect(screen.getByText(/standard model\. your claude key was not accepted/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'open Settings' })).toBeInTheDocument()
  })
})
