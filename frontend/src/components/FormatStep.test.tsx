import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import FormatStep from './FormatStep'

describe('FormatStep', () => {
  it('offers exactly the four formats and Cancel', () => {
    render(<FormatStep onPick={vi.fn()} onCancel={vi.fn()} />)
    expect(screen.getByText('How are you reading it?')).toBeInTheDocument()
    const group = screen.getByRole('group', { name: 'Format' })
    expect(Array.from(group.querySelectorAll('button')).map((b) => b.textContent)).toEqual([
      'Ebook',
      'Audiobook',
      'Paperback',
      'Hardcover',
    ])
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
  })

  it.each([
    ['Ebook', 'ebook'],
    ['Audiobook', 'audiobook'],
    ['Paperback', 'paperback'],
    ['Hardcover', 'hardcover'],
  ])('picking %s reports %s in one tap', async (label, value) => {
    const onPick = vi.fn()
    render(<FormatStep onPick={onPick} onCancel={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: label }))
    expect(onPick).toHaveBeenCalledExactlyOnceWith(value)
  })

  it('Cancel reports a cancel and picks nothing', async () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    render(<FormatStep onPick={onPick} onCancel={onCancel} />)
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onCancel).toHaveBeenCalledOnce()
    expect(onPick).not.toHaveBeenCalled()
  })

  it('disables every control while the start is in flight', () => {
    render(<FormatStep onPick={vi.fn()} onCancel={vi.fn()} busy />)
    const buttons = screen.getAllByRole<HTMLButtonElement>('button')
    expect(buttons).toHaveLength(5)
    expect(buttons.filter((b) => !b.disabled)).toEqual([])
  })
})
