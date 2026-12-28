import { act, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createRef, useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import StarRating, { DOUBLE_TAP_MS, type StarRatingHandle } from './StarRating'

afterEach(() => vi.useRealTimers())

/** The control as its users hold it: the value comes back from the parent. */
function Held({ start = null, onPick, ...rest }: {
  start?: number | null
  onPick?: (n: number | null) => void
  handle?: React.Ref<StarRatingHandle>
  disabled?: boolean
  itemKey?: string
}) {
  const { handle, ...props } = rest
  const [value, setValue] = useState<number | null>(start)
  return (
    <StarRating
      ref={handle}
      label="Rating for Saltglass by Peregrine Holt"
      value={value}
      onPick={(n) => {
        onPick?.(n)
        setValue(n)
      }}
      {...props}
    />
  )
}
const star = (n: number) => screen.getByRole('radio', { name: n === 1 ? '1 star' : `${n} stars` })
const checked = () => screen.getAllByRole('radio').map((r) => r.getAttribute('aria-checked') === 'true')

describe('StarRating', () => {
  it('is one named group of five, with the rating as the chosen one', () => {
    render(<Held start={3} />)
    expect(screen.getByRole('radiogroup', { name: 'Rating for Saltglass by Peregrine Holt' })).toBeInTheDocument()
    expect(checked()).toEqual([false, false, true, false, false])
    // Filled up to the rating: the picture does not rest on colour, an empty star is an outline.
    expect(document.querySelectorAll('.star.on')).toHaveLength(3)
  })

  it('has one tab stop: the rating, or the first star when there is none', async () => {
    const { unmount } = render(<Held start={4} />)
    await userEvent.tab()
    expect(star(4)).toHaveFocus()
    await userEvent.tab()
    expect(document.body).toHaveFocus()
    unmount()
    render(<Held />)
    await userEvent.tab()
    expect(star(1)).toHaveFocus()
  })

  it('a tap picks, a later tap on another star changes, and a later tap on the same star clears', () => {
    vi.useFakeTimers()
    const onPick = vi.fn()
    render(<Held onPick={onPick} />)
    fireEvent.click(star(4))
    vi.advanceTimersByTime(50)
    fireEvent.click(star(2)) // a correction may be quick
    vi.advanceTimersByTime(DOUBLE_TAP_MS)
    fireEvent.click(star(2))
    expect(onPick.mock.calls).toEqual([[4], [2], [null]])
    expect(checked()).toEqual([false, false, false, false, false])
  })

  it('takes a double tap as one, however long the run of taps goes on', () => {
    vi.useFakeTimers()
    const onPick = vi.fn()
    render(<Held onPick={onPick} />)
    // A held Enter key repeats too: together these last well over the double-tap time.
    for (let i = 0; i < 6; i++) {
      fireEvent.click(star(4))
      vi.advanceTimersByTime(DOUBLE_TAP_MS / 2)
    }
    expect(onPick.mock.calls).toEqual([[4]])
    expect(star(4)).toHaveAttribute('aria-checked', 'true')
  })

  it('takes a held number key as one press', () => {
    const onPick = vi.fn()
    // The parent moves on to another book, as the rating screen does, so the value is empty again.
    const props = { label: 'Rating', value: null, onPick }
    const { rerender } = render(<StarRating {...props} itemKey="a" />)
    act(() => star(1).focus())
    fireEvent.keyDown(star(1), { key: '4' })
    rerender(<StarRating {...props} itemKey="b" />)
    expect(fireEvent.keyDown(star(4), { key: '4', repeat: true })).toBe(false)
    expect(onPick.mock.calls).toEqual([[4]])
    // Moving with a held arrow key is as it was.
    fireEvent.keyDown(star(4), { key: 'ArrowRight', repeat: true })
    expect(star(5)).toHaveFocus()
  })

  it('a tap the parent refuses does not count as the first of two', () => {
    vi.useFakeTimers()
    const onPick = vi.fn().mockReturnValueOnce(false)
    render(<StarRating label="Rating" value={null} onPick={onPick} />)
    fireEvent.click(star(4))
    vi.advanceTimersByTime(50)
    fireEvent.click(star(4))
    expect(onPick.mock.calls).toEqual([[4], [4]])
  })

  it('arrows, Home and End move the focus and save nothing', async () => {
    const onPick = vi.fn()
    render(<Held start={2} onPick={onPick} />)
    await userEvent.tab()
    await userEvent.keyboard('{ArrowRight}')
    expect(star(3)).toHaveFocus()
    await userEvent.keyboard('{ArrowUp}{ArrowUp}{ArrowUp}')
    expect(star(1)).toHaveFocus() // round the end
    await userEvent.keyboard('{ArrowLeft}')
    expect(star(5)).toHaveFocus()
    await userEvent.keyboard('{Home}')
    expect(star(1)).toHaveFocus()
    await userEvent.keyboard('{End}{ArrowDown}')
    expect(star(4)).toHaveFocus()
    expect(onPick).not.toHaveBeenCalled()
    await userEvent.keyboard(' ')
    expect(onPick.mock.calls).toEqual([[4]])
  })

  it('rates with 1 to 5 and clears with Delete or Backspace', async () => {
    const onPick = vi.fn()
    render(<Held onPick={onPick} />)
    await userEvent.tab()
    await userEvent.keyboard('5')
    expect(star(5)).toHaveFocus()
    await userEvent.keyboard('5') // already the rating: a number never clears
    await userEvent.keyboard('{Delete}')
    await userEvent.keyboard('{Delete}{Backspace}') // nothing left to clear
    await userEvent.keyboard('3{Backspace}')
    await userEvent.keyboard('07') // not a rating
    expect(onPick.mock.calls).toEqual([[5], [null], [3], [null]])
  })

  it('leaves the browser its own shortcuts', async () => {
    const onPick = vi.fn()
    render(<Held onPick={onPick} />)
    await userEvent.tab()
    await userEvent.keyboard('{Control>}1{/Control}{Alt>}2{/Alt}{Meta>}3{/Meta}')
    expect(onPick).not.toHaveBeenCalled()
  })

  it('does nothing while disabled', () => {
    const onPick = vi.fn()
    render(<Held start={2} onPick={onPick} disabled />)
    fireEvent.click(star(4))
    expect(star(4)).toBeDisabled()
    expect(onPick).not.toHaveBeenCalled()
  })

  it('does not submit the form it stands in', () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault())
    render(<form onSubmit={onSubmit}><Held /></form>)
    fireEvent.click(star(4))
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('can be given the focus: on the rating, or on the first star', () => {
    const handle = createRef<StarRatingHandle>()
    const { unmount } = render(<Held start={3} handle={handle} />)
    act(() => handle.current?.focus())
    expect(star(3)).toHaveFocus()
    unmount()
    render(<Held handle={handle} />)
    act(() => handle.current?.focus())
    expect(star(1)).toHaveFocus()
  })

  it('previews nothing on a new book until the pointer moves over it', () => {
    // The stars stay in place from book to book, so the pointer is still over the star just tapped.
    const { rerender } = render(<Held itemKey="a" />)
    const group = screen.getByRole('radiogroup')
    fireEvent.pointerMove(group)
    expect(group).not.toHaveClass('still')
    rerender(<Held itemKey="b" />)
    expect(group).toHaveClass('still')
    fireEvent.pointerMove(group)
    expect(group).not.toHaveClass('still')
  })
})
