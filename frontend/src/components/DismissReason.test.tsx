import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { oneThingChoices, type DismissReasonValue, type ReasonBook } from '../lib/dismissReason'
import DismissReason from './DismissReason'

const book = (over: Partial<ReasonBook> = {}): ReasonBook => ({
  title: 'The Salt-Wind Accord', authors: ['Maren Okafor'], tropes: ['Slow Burn'], narrator: null, ...over,
})

// Only Date is faked: the slip guard reads the clock, user-event's own timers stay real.
let clock = 1_000_000
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(clock)
})
afterEach(() => vi.useRealTimers())
const wait = (ms: number) => vi.setSystemTime((clock += ms))

describe('oneThingChoices', () => {
  it('offers at most three story elements and two authors, the narrator only when known, and Too long last', () => {
    const many = oneThingChoices(book({ tropes: ['A', 'B', 'C', 'D'], authors: ['X', 'Y', 'Z'], narrator: 'N' }))
    expect(many).toEqual([
      { what: 'trope', name: 'A' }, { what: 'trope', name: 'B' }, { what: 'trope', name: 'C' },
      { what: 'author', name: 'X' }, { what: 'author', name: 'Y' },
      { what: 'narrator', name: 'N' },
      { what: 'length', name: 'Too long' },
    ])
    expect(oneThingChoices(book({ tropes: [], narrator: null }))).toEqual([
      { what: 'author', name: 'Maren Okafor' }, { what: 'length', name: 'Too long' },
    ])
  })
})

function Harness({ initial = null, onChoose }: { initial?: DismissReasonValue | null; onChoose: (v: DismissReasonValue) => void }) {
  return <DismissReason book={book({ narrator: 'Tobias Ferrante' })} value={initial} saving={null} error={null} onChoose={onChoose} onAddToHistory={() => {}} />
}

describe('DismissReason', () => {
  it('offers the three reasons and passes a one-thing choice through', async () => {
    const onChoose = vi.fn()
    render(<Harness onChoose={onChoose} />)
    for (const name of ['Not my kind of book', 'Something about this one', "I've read it"])
      expect(screen.getByRole('button', { name })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Something about this one' }))
    wait(800)
    expect(screen.getByText('What put you off?')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'The narrator, Tobias Ferrante' }))
    expect(onChoose).toHaveBeenCalledWith({ reason: 'one_thing', about: { what: 'narrator', name: 'Tobias Ferrante' } })
  })

  it('ignores the second half of a double tap that lands on the next row of choices', async () => {
    const onChoose = vi.fn()
    render(<Harness onChoose={onChoose} />)
    await userEvent.click(screen.getByRole('button', { name: 'Something about this one' }))
    wait(200)
    await userEvent.click(screen.getByRole('button', { name: 'Slow Burn' }))
    expect(onChoose).not.toHaveBeenCalled()
    wait(800)
    await userEvent.click(screen.getByRole('button', { name: 'Slow Burn' }))
    expect(onChoose).toHaveBeenCalledTimes(1)
  })

  it('shows a saved reason with Change, which brings the reasons back with the current one pressed', async () => {
    render(<Harness initial={{ reason: 'read_elsewhere' }} onChoose={vi.fn()} />)
    expect(screen.getByText("Noted: you've read it.", { selector: '.dismiss-reason__noted' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add it to your History' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Change the reason for The Salt-Wind Accord' }))
    expect(screen.getByRole('button', { name: "I've read it" })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Not my kind of book' })).toHaveFocus()
  })
})
