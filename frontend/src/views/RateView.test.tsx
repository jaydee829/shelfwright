import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { Link, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as client from '../api/client'
import { deferred } from '../test/deferred'
import { seriesDrawn } from '../test/seriesDrawn'
import { withRatings } from '../test/withRatings'
import HistoryView from './HistoryView'
import RateView, { NEXT_BOOK_MS, PAGE, SETTLE_MS } from './RateView'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client')

const book = (id: string, title: string, over: Partial<client.HistoryItem> = {}): client.HistoryItem => ({
  id, title, authors: ['Ines Calder'], date_completed: '2026-06-01', rating: null, format: 'paperback',
  genre: 'Fantasy', tropes: ['Endless house'], read_number: 1, read_count: 1, ...over,
})
const answer = (books: client.HistoryItem[], over: Partial<client.BooksToRate> = {}): client.BooksToRate => ({
  rated: 0, unrated: books.length, skipped: 0, books, ...over,
})
const [saltglass, ashfall, lantern] = [
  book('a', 'Saltglass', { authors: ['Peregrine Holt'] }), book('b', 'Ashfall'), book('c', 'The Lantern Road'),
]
const offline = () => new TypeError('Failed to fetch')

/** Let time pass, and everything that was waiting for it happen. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms))

async function open(first: client.BooksToRate | Error = answer([saltglass, ashfall, lantern])) {
  if (first instanceof Error) vi.mocked(client.getBooksToRate).mockRejectedValue(first)
  else vi.mocked(client.getBooksToRate).mockResolvedValueOnce(first)
  const view = render(
    <Routes>
      <Route path="/history/rate" element={<RateView />} />
      <Route path="/history" element={<HistoryView />} />
      <Route path="/import" element={<Link to="/history">Back to History</Link>} />
    </Routes>,
    { wrapper: withRatings(['/history/rate']) },
  )
  await pass()
  return view
}

const title = () => document.querySelector('.quick-title')?.textContent
const star = (n: number) => screen.getByRole('radio', { name: n === 1 ? '1 star' : `${n} stars` })
const rated = () => screen.getAllByRole('radio').findIndex((r) => r.getAttribute('aria-checked') === 'true') + 1
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const status = () => document.querySelector('.quick-status')!.textContent
const said = () => screen.getByTestId('said').textContent
const fullPage = () => Array.from({ length: PAGE }, (_, i) => book(`n${i}`, `Book ${i}`))
/** Rate the book on show and wait for the next one. */
async function rate(n: number) {
  fireEvent.click(star(n))
  await pass(NEXT_BOOK_MS)
  await pass(SETTLE_MS)
}
const saves = () => vi.mocked(client.updateHistory).mock.calls.map(([id, body]) => [id, body.rating])
const skips = () => vi.mocked(client.skipRating).mock.calls.map(([id]) => id)

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('scrollTo', vi.fn())
  localStorage.clear()
  vi.mocked(client.updateHistory).mockResolvedValue(saltglass)
  vi.mocked(client.skipRating).mockResolvedValue()
  vi.mocked(client.getHistory).mockResolvedValue([saltglass, ashfall, lantern])
  vi.mocked(client.getRatingCounts).mockResolvedValue({ rated: 0, unrated: 1, skipped: 0 })
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

describe('the rating screen: its start', () => {
  it('asks about the first book, with why and how, and no number of books left', async () => {
    await open()
    expect(screen.getByRole('heading', { name: 'Rate past books' })).toHaveFocus()
    expect(client.getBooksToRate).toHaveBeenCalledExactlyOnceWith(PAGE, 0, false)
    expect(status()).toBe(
      'Ratings teach the Librarian what you like and what you do not. Tap a star and the next book comes up. ' +
        'Every tap is saved, so stop whenever you like.' +
        'Recent books come first, with one by each author before a second.',
    )
    expect(title()).toBe('Saltglass')
    expect(screen.getByText('Peregrine Holt')).toBeInTheDocument()
    expect(screen.getByText('Paperback, finished in June 2026')).toBeInTheDocument()
    expect(screen.getByText('Endless house')).toBeInTheDocument()
    expect(screen.getByRole('radiogroup', { name: 'Rating for Saltglass by Peregrine Holt' })).toBeInTheDocument()
    expect(rated()).toBe(0)
    expect(button('Back')).toBeDisabled()
    expect(button("Don't remember, skip")).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Clear' })).not.toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/\b[23] (books|left)/)
  })

  it.each([
    [2, 'You have read this twice. The rating is for your latest read, an audiobook finished in June 2026.'],
    [3, 'You have read this 3 times. The rating is for your latest read, an audiobook finished in June 2026.'],
  ])('says which read is meant when a book was read %i times', async (n, text) => {
    await open(answer([book('a', 'The Lantern Road', { read_number: n, read_count: n, format: 'audiobook' })]))
    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it('shows the series of the book, and says it with the book', async () => {
    const series = [{ name: 'City Watch', number: '1' }, { name: 'Discworld', number: '8' }]
    const { container } = await open(answer([book('a', 'Guards! Guards!', { series }), book('b', 'Circe', { series: [] })]))
    expect(seriesDrawn(container)).toBe('City Watch #1 · Discworld #8')
    await pass(100)
    expect(said()).toBe('')

    await rate(4)
    expect(title()).toBe('Circe')
    expect(seriesDrawn(container)).toBeNull()
    expect(said()).toBe('Guards! Guards!: 4 stars. Next: Circe by Ines Calder.')

    fireEvent.click(button('Back'))
    await pass(100)
    expect(said()).toBe('Guards! Guards! by Ines Calder. Series: City Watch, number 1; Discworld, number 8.')
  })

  it('manages without a format, tropes or a genre', async () => {
    await open(answer([book('a', 'Bare', { format: null, genre: null, tropes: [] })]))
    expect(screen.getByText('Finished in June 2026')).toBeInTheDocument()
  })

  it('offers a retry when the books cannot be loaded', async () => {
    await open(offline())
    expect(screen.getByRole('alert')).toHaveTextContent(/couldn't load the books to rate/i)
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([ashfall]))
    fireEvent.click(button('Try again'))
    await pass()
    expect(title()).toBe('Ashfall')
  })

  it('says so when no book is left, and offers the skipped ones', async () => {
    await open(answer([], { rated: 12, skipped: 2 }))
    expect(screen.getByRole('heading', { name: 'No books to rate' })).toHaveFocus()
    expect(button('See the 2 skipped books again')).toBeInTheDocument()
  })
})

describe('the rating screen: rating', () => {
  it('saves a tap at once and brings up the next book a moment later', async () => {
    await open()
    fireEvent.click(star(4))
    expect(client.updateHistory).toHaveBeenCalledExactlyOnceWith(
      'a', { rating: 4 }, { signal: expect.any(AbortSignal), keepalive: true },
    )
    expect(rated()).toBe(4)
    await pass(NEXT_BOOK_MS - 1)
    // Nothing moves under the thumb until the next book: same book, same buttons, same words.
    expect(title()).toBe('Saltglass')
    expect(status()).toMatch(/^Ratings teach/)
    expect(button("Don't remember, skip")).toBeInTheDocument()
    await pass(1)
    expect(title()).toBe('Ashfall')
    expect(rated()).toBe(0)
    expect(status()).toBe('Saltglass: 4 stars. Saved.')
    await pass(100)
    expect(said()).toBe('Saltglass: 4 stars. Next: Ashfall by Ines Calder.')
    expect(button('Back')).toBeEnabled()
  })

  it('a double tap rates one book, even when its second tap comes as the next book appears', async () => {
    await open()
    fireEvent.click(star(4))
    await pass(150)
    fireEvent.click(star(4))
    await pass(NEXT_BOOK_MS - 150)
    expect(title()).toBe('Ashfall')
    fireEvent.click(star(4)) // aimed at the book that has just gone
    await pass(SETTLE_MS)
    expect(rated()).toBe(0)
    expect(saves()).toEqual([['a', 4]])
    fireEvent.click(star(2)) // the reader has seen the book by now
    expect(saves()).toEqual([['a', 4], ['b', 2]])
  })

  it('a change of mind before the next book replaces the rating and waits anew', async () => {
    await open()
    fireEvent.click(star(2))
    await pass(NEXT_BOOK_MS - 100)
    fireEvent.click(star(5))
    await pass(NEXT_BOOK_MS - 100)
    expect(title()).toBe('Saltglass')
    await pass(100)
    expect(title()).toBe('Ashfall')
    expect(saves()).toEqual([['a', 2], ['a', 5]])
  })

  it('rates by keyboard and keeps the focus on the stars', async () => {
    await open()
    act(() => star(1).focus())
    fireEvent.keyDown(star(1), { key: '3' })
    await pass(NEXT_BOOK_MS)
    await pass(SETTLE_MS)
    expect(title()).toBe('Ashfall')
    expect(star(1)).toHaveFocus()
    fireEvent.keyDown(star(1), { key: '5' })
    expect(saves()).toEqual([['a', 3], ['b', 5]])
  })

  /** What a browser does while a key is held: one press, a pause, then a repeat every 33 ms. A
   *  repeat of Enter clicks the focused button unless its keydown is refused. */
  async function hold(key: string, ms: number) {
    const down = (repeat: boolean) => {
      const go = fireEvent.keyDown(document.activeElement!, { key, repeat })
      if (go && key === 'Enter') fireEvent.click(document.activeElement!)
    }
    down(false)
    await pass(500)
    for (let held = 500; held < ms; held += 33) {
      down(true)
      await pass(33)
    }
  }

  it.each([
    ['Enter on skip', 'Enter', () => button("Don't remember, skip"), [['a'], []]],
    ['Enter on a star', 'Enter', () => star(4), [[], [['a', 4]]]],
    ['a number', '4', () => star(1), [[], [['a', 4]]]],
  ])('one press is one answer, however long it is held: %s', async (_name, key, on, answers) => {
    await open()
    act(() => on().focus())
    await hold(key, 3000)
    expect([skips(), saves()]).toEqual(answers)
    expect(title()).toBe('Ashfall')
  })

  it('takes every tap that is not a slip, also on the star just used', async () => {
    await open()
    fireEvent.click(star(4))
    await pass(NEXT_BOOK_MS)
    await pass(SETTLE_MS - 50)
    fireEvent.click(star(4)) // too soon after the book came up: not an answer, and not a first tap either
    await pass(100)
    fireEvent.click(star(4))
    expect(saves()).toEqual([['a', 4], ['b', 4]])
  })

  it('a double tap is on one book: the same star is free again on the next', async () => {
    await open()
    fireEvent.click(star(4))
    await pass(100)
    fireEvent.click(button("Don't remember, skip")) // goes on at once instead of waiting
    await pass(SETTLE_MS)
    fireEvent.click(star(4))
    expect([title(), saves()]).toEqual(['Ashfall', [['a', 4], ['b', 4]]])
  })

  it('says a save is slow without stopping the reader', async () => {
    vi.mocked(client.updateHistory).mockReturnValueOnce(deferred<client.HistoryItem>().promise)
    await open()
    await rate(4)
    expect(title()).toBe('Ashfall')
    expect(status()).toBe('Saving Saltglass. You can carry on.')
  })

  it('leaving at once keeps the rating just tapped', async () => {
    await open()
    fireEvent.click(star(4))
    fireEvent.click(button('Done'))
    await pass(NEXT_BOOK_MS * 2)
    expect(saves()).toEqual([['a', 4]])
    expect(screen.getByRole('heading', { name: 'History' })).toHaveFocus()
    expect(screen.getByText('You rated 1 book. 1 is left to rate.')).toBeInTheDocument()
  })
})

describe('the rating screen: skip, back and clear', () => {
  it('a skip is remembered on the server and the next book comes up at once', async () => {
    await open()
    fireEvent.click(button("Don't remember, skip"))
    expect(skips()).toEqual(['a'])
    expect(saves()).toEqual([])
    expect(title()).toBe('Ashfall')
    await pass()
    expect(status()).toBe('Skipped Saltglass. It will not come up again unless you ask.')
  })

  it('a double tap on skip skips one book: the second has not been seen yet', async () => {
    await open()
    fireEvent.click(button("Don't remember, skip"))
    await pass(150)
    fireEvent.click(button("Don't remember, skip"))
    await pass(SETTLE_MS)
    expect([skips(), title()]).toEqual([['a'], 'Ashfall'])
    fireEvent.click(button("Don't remember, skip"))
    expect(skips()).toEqual(['a', 'b'])
  })

  it('Back shows what was answered: a rating, or a skip', async () => {
    await open()
    await rate(4)
    fireEvent.click(button("Don't remember, skip"))
    await pass()
    expect(title()).toBe('The Lantern Road')
    fireEvent.click(button('Back'))
    await pass()
    expect(title()).toBe('Ashfall')
    expect(status()).toBe('You skipped this book. Tap a star to rate it after all.')
    expect(document.querySelector('.quick-ends .now')).toHaveTextContent('Skipped')
    fireEvent.click(button('Back'))
    await pass()
    expect([title(), rated()]).toEqual(['Saltglass', 4])
    expect(document.querySelector('.quick-ends .now')).toHaveTextContent('4 stars')
    // The Back button that had the focus can no longer hold it.
    expect(star(4)).toHaveFocus()
    // Answered books are passed over, not answered again.
    fireEvent.click(button('Next book'))
    fireEvent.click(button('Next book'))
    await pass()
    expect(title()).toBe('The Lantern Road')
    expect([saves(), skips()]).toEqual([[['a', 4]], ['b']])
  })

  it('a skipped book can be rated after all', async () => {
    await open()
    fireEvent.click(button("Don't remember, skip"))
    await pass(SETTLE_MS)
    fireEvent.click(button('Back'))
    await pass(SETTLE_MS)
    await rate(5)
    expect([skips(), saves()]).toEqual([['a'], [['a', 5]]])
    expect(status()).toBe('Saltglass: 5 stars. Saved.')
  })

  it('Clear takes a rating away and stays on the book', async () => {
    await open()
    await rate(4)
    fireEvent.click(button('Back'))
    await pass(SETTLE_MS)
    fireEvent.click(button('Clear'))
    await pass(NEXT_BOOK_MS * 2)
    expect(saves()).toEqual([['a', 4], ['a', null]])
    expect([title(), rated()]).toEqual(['Saltglass', 0])
    expect(status()).toBe('Saltglass: rating cleared.')
    expect(button("Don't remember, skip")).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Clear' })).not.toBeInTheDocument()
    expect(star(1)).toHaveFocus()
  })
})

describe('the rating screen: saves that fail', () => {
  it('names the book, lets the reader carry on, and saves it on Try again', async () => {
    vi.mocked(client.updateHistory).mockRejectedValueOnce(offline())
    await open()
    await rate(4)
    expect(title()).toBe('Ashfall')
    expect(screen.getByRole('alert')).toHaveTextContent('Not saved: Saltglass. Try again')
    await rate(2)
    expect(screen.getByRole('alert')).toHaveTextContent('Not saved: Saltglass.')
    expect(status()).toContain('Ashfall: 2 stars. Saved.')
    fireEvent.click(button('Try again'))
    await pass()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(saves()).toEqual([['a', 4], ['b', 2], ['a', 4]])
    expect(title()).toBe('The Lantern Road')
  })

  it('counts them on a phone without a connection, skips included, and sends all on Try again', async () => {
    vi.mocked(client.updateHistory).mockRejectedValue(offline())
    vi.mocked(client.skipRating).mockRejectedValueOnce(offline())
    await open()
    await rate(4)
    await rate(2)
    expect(screen.getByRole('alert')).toHaveTextContent('2 ratings are not saved yet.')
    fireEvent.click(button("Don't remember, skip"))
    await pass()
    expect(screen.getByRole('heading', { name: 'That was the last book' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('3 answers are not saved yet.')
    vi.mocked(client.updateHistory).mockResolvedValue(saltglass)
    fireEvent.click(button('Try again'))
    await pass()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(saves()).toEqual([['a', 4], ['b', 2], ['a', 4], ['b', 2]])
    expect(skips()).toEqual(['c', 'c'])
  })

  it('counts again in History when the last rating lands while History is loading', async () => {
    const [save, rows] = [deferred<client.HistoryItem>(), deferred<client.HistoryItem[]>()]
    vi.mocked(client.updateHistory).mockReturnValueOnce(save.promise)
    vi.mocked(client.getHistory).mockReturnValueOnce(rows.promise)
    vi.mocked(client.getRatingCounts)
      .mockResolvedValueOnce({ rated: 0, unrated: 9, skipped: 0 }) // asked before the rating landed
      .mockResolvedValue({ rated: 1, unrated: 8, skipped: 0 })
    await open()
    fireEvent.click(star(4))
    fireEvent.click(button('Done'))
    await act(async () => save.resolve(saltglass))
    await act(async () => rows.resolve([ashfall]))
    await pass()
    expect(screen.getByText('You rated 1 book. 8 are left to rate.')).toBeInTheDocument()
  })

  it('takes the unsaved ratings along to History, where they can be tried again', async () => {
    vi.mocked(client.updateHistory).mockRejectedValueOnce(offline())
    // The server still counts the book whose rating it has not got; to the reader it is done.
    vi.mocked(client.getRatingCounts).mockResolvedValue({ rated: 0, unrated: 3, skipped: 0 })
    await open()
    await rate(4)
    fireEvent.click(button('Done'))
    await pass()
    const line = screen.getByText(/1 rating is not saved yet\./)
    expect(screen.getByText('You rated 1 book. 2 are left to rate.')).toBeInTheDocument()
    fireEvent.click(within(line).getByRole('button', { name: 'Try again' }))
    await pass()
    expect(screen.queryByText(/not saved yet/)).not.toBeInTheDocument()
    expect(saves()).toEqual([['a', 4], ['a', 4]])
  })

  it('says when a book was deleted meanwhile, once, and does not count it', async () => {
    vi.mocked(client.updateHistory).mockRejectedValueOnce(Object.assign(new Error('404'), { status: 404 }))
    vi.mocked(client.getHistory).mockResolvedValue([ashfall, lantern])
    await open()
    await rate(4)
    expect(status()).toBe('Not saved: Saltglass is no longer in your History.')
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
    fireEvent.click(button('Done'))
    await pass()
    expect(screen.getByText('Ashfall')).toBeInTheDocument()
    expect(screen.queryByText(/You rated/)).not.toBeInTheDocument()
    expect(screen.queryByText(/no longer in your History/)).not.toBeInTheDocument()
  })

  it.each([
    ['only once the reader is back in History', 'after Done'],
    ['while another book was the last one answered', 'before Done'],
  ])('leaves it to History to say that a book was deleted when that is known %s', async (_name, when) => {
    const save = deferred<client.HistoryItem>()
    const refuse = () => act(async () => save.reject(Object.assign(new Error('404'), { status: 404 })))
    vi.mocked(client.updateHistory).mockReturnValueOnce(save.promise)
    vi.mocked(client.getHistory).mockResolvedValue([ashfall, lantern])
    await open()
    await rate(4)
    await rate(2)
    if (when === 'before Done') await refuse()
    expect(screen.queryByText(/no longer in your History/)).not.toBeInTheDocument()
    fireEvent.click(button('Done'))
    await pass()
    if (when === 'after Done') await refuse()
    expect(screen.getByRole('alert').textContent).toBe('Not saved: Saltglass is no longer in your History.')
  })

  it.each([
    ['rating', () => rate(4)],
    ['skip', async () => {
      fireEvent.click(button("Don't remember, skip"))
      await pass(SETTLE_MS)
    }],
  ])('says at the end that the last book was deleted, whatever the answer: %s', async (_name, give) => {
    const gone = Object.assign(new Error('404'), { status: 404 })
    vi.mocked(client.updateHistory).mockRejectedValueOnce(gone)
    vi.mocked(client.skipRating).mockRejectedValueOnce(gone)
    await open(answer([saltglass]))
    await give()
    expect(screen.getByRole('heading', { name: 'That was the last book' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Not saved: Saltglass is no longer in your History.')
    expect(screen.getByText('You rated no books this time.')).toBeInTheDocument()
    expect(screen.queryByText(/up again next time/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /skipped book/ })).not.toBeInTheDocument()
    vi.mocked(client.getHistory).mockResolvedValue([ashfall])
    fireEvent.click(button('Back to History'))
    await pass()
    expect(screen.getByText('Ashfall')).toBeInTheDocument()
    expect(screen.queryByText(/no longer in your History/)).not.toBeInTheDocument() // said once
  })

  it('does not ask again about a book whose rating is still unsaved', async () => {
    vi.mocked(client.getRatingCounts).mockResolvedValue({ rated: 0, unrated: 2, skipped: 0 })
    vi.mocked(client.updateHistory).mockRejectedValueOnce(offline())
    await open()
    await rate(4)
    fireEvent.click(button('Done'))
    await pass()
    // The server has not got the rating, so it lists the book again.
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([saltglass, ashfall]))
    fireEvent.click(screen.getByRole('link', { name: 'Carry on rating' }))
    await pass()
    expect(title()).toBe('Ashfall')
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it.each([
    ['is still on its way', () => new Promise<void>(() => {})],
    ['was not saved', () => Promise.reject(offline())],
  ])('does not ask again about a book whose skip %s', async (_name, skipping) => {
    vi.mocked(client.getRatingCounts).mockResolvedValue({ rated: 0, unrated: 9, skipped: 0 })
    vi.mocked(client.skipRating).mockImplementationOnce(skipping)
    await open()
    fireEvent.click(button("Don't remember, skip"))
    await pass(SETTLE_MS)
    fireEvent.click(button('Done'))
    await pass()
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([saltglass, ashfall]))
    fireEvent.click(screen.getByRole('link', { name: 'Rate past books' }))
    await pass(2000) // the screen waits a moment for answers on their way
    expect(title()).toBe('Ashfall')
  })
})

describe('the rating screen: more books than one page', () => {
  const many = (from: number, n: number) => Array.from({ length: n }, (_, i) => book(`n${from + i}`, `Book ${from + i}`))
  const skipOne = async () => {
    fireEvent.click(button("Don't remember, skip"))
    await pass(SETTLE_MS)
  }

  it('fetches more before the reader runs out, without asking twice about a book', async () => {
    await open(answer(many(0, PAGE), { unrated: 1100 }))
    expect(client.getBooksToRate).toHaveBeenCalledTimes(1)
    // The answered books have left the server's list, so it starts with those not yet shown.
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer(many(PAGE - 5, PAGE)))
    for (let i = 0; i < PAGE - 5; i++) await skipOne()
    expect(client.getBooksToRate).toHaveBeenCalledTimes(2)
    expect(client.getBooksToRate).toHaveBeenLastCalledWith(PAGE, 0, false)
    const seen = [title()]
    for (let i = 0; i < 10; i++) {
      await skipOne()
      seen.push(title())
    }
    expect(seen).toEqual(many(PAGE - 5, 11).map((b) => b.title))
  })

  it('looks further when a whole page is already here', async () => {
    await open(answer(many(0, PAGE)))
    vi.mocked(client.getBooksToRate)
      .mockResolvedValueOnce(answer(many(0, PAGE), { unrated: PAGE + 2 }))
      .mockResolvedValueOnce(answer(many(PAGE, 2), { unrated: PAGE + 2 }))
    for (let i = 0; i < PAGE; i++) await skipOne()
    expect(vi.mocked(client.getBooksToRate).mock.calls.slice(1)).toEqual([[PAGE, 0, false], [PAGE, PAGE, false]])
    expect(title()).toBe(`Book ${PAGE}`)
  })

  it('keeps the focus when the reader gets ahead of the next page', async () => {
    await open(answer(many(0, PAGE)))
    const slow = deferred<client.BooksToRate>()
    vi.mocked(client.getBooksToRate).mockReturnValueOnce(slow.promise)
    for (let i = 0; i < PAGE; i++) {
      act(() => button("Don't remember, skip").focus())
      await skipOne()
    }
    expect(screen.getByText('Loading more books…')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Rate past books' })).toHaveFocus() // the buttons are gone
    await act(async () => slow.resolve(answer(many(PAGE, 2))))
    await pass(100)
    expect(title()).toBe(`Book ${PAGE}`)
    expect(star(1)).toHaveFocus()
    expect(said()).toContain(`Next: Book ${PAGE} by Ines Calder.`)
  })

  it('stops asking when the count and the list never agree', async () => {
    await open(answer(many(0, PAGE)))
    vi.mocked(client.getBooksToRate).mockClear().mockResolvedValue(answer([], { unrated: 5 }))
    for (let i = 0; i < PAGE; i++) await skipOne()
    expect(screen.getByRole('heading', { name: 'That was the last book' })).toBeInTheDocument()
    expect(client.getBooksToRate).toHaveBeenCalledTimes(3)
  })

  it('does not call it the last book when the rest cannot be loaded', async () => {
    await open(answer(many(0, PAGE)))
    vi.mocked(client.getBooksToRate).mockRejectedValue(offline())
    for (let i = 0; i < PAGE; i++) await skipOne()
    expect(screen.queryByText('That was the last book')).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(/couldn't load more books/i)
    vi.mocked(client.getBooksToRate).mockReset().mockResolvedValueOnce(answer(many(PAGE, 1)))
    fireEvent.click(button('Try again'))
    await pass()
    expect(title()).toBe(`Book ${PAGE}`)
  })
})

describe('the rating screen: its end, and coming back', () => {
  it('sums up, points on, and goes back to the last book', async () => {
    await open()
    await rate(4)
    await rate(5)
    fireEvent.click(button("Don't remember, skip"))
    await pass()
    expect(screen.getByRole('heading', { name: 'That was the last book' })).toHaveFocus()
    expect(screen.getByText('You rated 2 books and skipped 1.')).toBeInTheDocument()
    expect(screen.getByText('The Librarian takes your ratings into account from your next request.')).toBeInTheDocument()
    expect(button('See the skipped book again')).toBeInTheDocument()
    fireEvent.click(button('Back to the last book'))
    await pass()
    expect(title()).toBe('The Lantern Road')
    expect(button('Next book')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Rate past books' })).toHaveFocus() // the button pressed is gone
  })

  it.each([
    [[], 'You skipped 3 books.'],
    [[1], 'You rated 1 book and skipped 2.'],
    [[1, 1, 1], 'You rated 3 books.'],
  ])('sums up %j ratings of three books as "%s"', async (ratings, text) => {
    await open()
    for (const n of ratings) await rate(n)
    for (let i = ratings.length; i < 3; i++) {
      fireEvent.click(button("Don't remember, skip"))
      await pass(SETTLE_MS)
    }
    expect(screen.getByText(text)).toBeInTheDocument()
    expect(screen.queryByText(/takes your ratings into account/) !== null).toBe(ratings.length > 0)
  })

  it('shows the skipped books again when asked, and passing them on changes nothing', async () => {
    await open(answer([saltglass], { skipped: 1 }))
    fireEvent.click(button("Don't remember, skip"))
    await pass()
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([saltglass, ashfall], { unrated: 0, skipped: 2 }))
    fireEvent.click(button('See the 2 skipped books again'))
    await pass()
    expect(client.getBooksToRate).toHaveBeenLastCalledWith(PAGE, 0, true)
    expect(status()).toMatch(/^These are the books you skipped\. Tap a star/)
    expect(title()).toBe('Saltglass')
    fireEvent.click(button('Next book'))
    await pass(SETTLE_MS)
    expect(skips()).toEqual(['a'])
    await rate(3)
    expect(saves()).toEqual([['b', 3]])
    expect(button('See the skipped book again')).toBeInTheDocument()
  })

  it('goes on counting from the same visit when the skipped books are shown again', async () => {
    await open()
    await rate(5)
    await rate(4)
    fireEvent.click(button("Don't remember, skip"))
    await pass(SETTLE_MS)
    expect(screen.getByText('You rated 2 books and skipped 1.')).toBeInTheDocument()

    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([lantern], { unrated: 0, skipped: 1 }))
    fireEvent.click(button('See the skipped book again'))
    await pass()
    fireEvent.click(button('Next book'))
    await pass(SETTLE_MS)
    expect(screen.getByText('You rated 2 books and skipped 1.')).toBeInTheDocument()

    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([lantern], { unrated: 0, skipped: 1 }))
    fireEvent.click(button('See the skipped book again'))
    await pass()
    await rate(3)
    expect(screen.getByText('You rated 3 books.')).toBeInTheDocument()
    fireEvent.click(button('Back to History'))
    await pass()
    expect(screen.getByText(/^You rated 3 books\./)).toBeInTheDocument()
  })

  it('misses no skipped book when a rating lands between two pages of one look for more', async () => {
    let list = Array.from({ length: PAGE + 5 }, (_, i) => book(`n${i}`, `Book ${i}`))
    const page = (limit: number, offset = 0) =>
      answer(list.slice(offset, offset + limit), { unrated: 0, skipped: list.length })
    await open(answer([], { skipped: list.length }))
    vi.mocked(client.getBooksToRate).mockImplementation(async (limit, offset) => page(limit, offset))
    fireEvent.click(button(/skipped books again/))
    await pass()
    const next = async () => {
      fireEvent.click(button('Next book'))
      await pass(SETTLE_MS)
    }
    for (let i = 0; i < 14; i++) await next()
    // Rating Book 14 brings up the look for more. The server takes the rating after its first page
    // and before its second, so every book after it moves up by one place, past the page's edge.
    let landed = false
    vi.mocked(client.getBooksToRate).mockImplementation(async (limit, offset = 0) => {
      const answered = page(limit, offset)
      if (!landed) list = list.filter((b) => b.id !== 'n14')
      landed = true
      return answered
    })
    await rate(3)
    const seen = new Set([title()])
    while (title()) {
      await next()
      seen.add(title())
    }
    expect([...seen].filter(Boolean).sort()).toEqual(
      Array.from({ length: 10 }, (_, i) => `Book ${PAGE - 5 + i}`).sort(),
    )
    expect(screen.getByRole('heading', { name: 'That was the last book' })).toBeInTheDocument()
  })

  it('waits for the last skip to be saved before it asks for the skipped books', async () => {
    const slow = deferred<void>()
    vi.mocked(client.skipRating).mockReturnValueOnce(slow.promise)
    await open(answer([saltglass]))
    fireEvent.click(button("Don't remember, skip"))
    fireEvent.click(button('See the skipped book again'))
    await pass(100)
    expect(client.getBooksToRate).toHaveBeenCalledTimes(1)
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([saltglass], { unrated: 0, skipped: 1 }))
    await act(async () => slow.resolve())
    await pass()
    expect(title()).toBe('Saltglass')
  })

  it('greets a returning reader with what they have done', async () => {
    const first = await open()
    await rate(4)
    first.unmount()
    vi.mocked(client.getBooksToRate).mockReset()
    await open(answer([ashfall], { rated: 7 }))
    expect(status()).toMatch(/^You have rated 7 books so far\. You carry on where you stopped\./)
  })

  it('does not greet a reader whose ratings came with an import as one who was here before', async () => {
    await open(answer([ashfall], { rated: 300 }))
    expect(status()).toMatch(/^Ratings teach/)
  })

  it.each(['as the screen opens', 'with a later page'])(
    'asks again about a book whose rating was cleared on another device, %s',
    async (when) => {
      vi.mocked(client.getHistory).mockResolvedValue([ashfall, lantern]) // Saltglass is on a later page
      await open()
      await rate(4)
      fireEvent.click(button('Done'))
      await pass()
      const list = when === 'as the screen opens' ? [saltglass, ashfall] : fullPage()
      vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer(list))
      fireEvent.click(screen.getByRole('link', { name: 'Carry on rating' }))
      await pass()
      if (when === 'with a later page') {
        vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([saltglass]))
        for (let i = 0; i < PAGE; i++) {
          fireEvent.click(button("Don't remember, skip"))
          await pass(SETTLE_MS)
        }
      }
      expect(title()).toBe('Saltglass')
      expect(rated()).toBe(0)
    },
  )

  it('asks again about a skipped book whose other read was given a rating and lost it again', async () => {
    vi.mocked(client.getRatingCounts).mockResolvedValue({ rated: 0, unrated: 9, skipped: 0 })
    vi.mocked(client.getHistory).mockResolvedValue([
      ashfall, book('a-first', 'Saltglass', { authors: ['Peregrine Holt'], rating: null, read_number: 1, read_count: 2 }),
    ])
    await open()
    fireEvent.click(button("Don't remember, skip"))
    await pass(SETTLE_MS)
    fireEvent.click(button('Done'))
    await pass()
    const first = within(screen.getByRole('radiogroup', { name: /^Rating for Saltglass, first read/ }))
    fireEvent.click(first.getByRole('radio', { name: '4 stars' }))
    await pass(1000) // past the time in which a second tap is a slip
    fireEvent.click(first.getByRole('radio', { name: '4 stars' }))
    await pass()
    expect(saves()).toEqual([['a-first', 4], ['a-first', null]])
    vi.mocked(client.getBooksToRate).mockResolvedValueOnce(answer([saltglass, ashfall]))
    fireEvent.click(screen.getByRole('link', { name: 'Rate past books' }))
    await pass()
    expect(title()).toBe('Saltglass')
    expect(button("Don't remember, skip")).toBeInTheDocument()
    expect(document.querySelector('.quick-ends .now')!.textContent).toBe('')
  })

  it('forgets the summary in History once the reader has been elsewhere', async () => {
    await open()
    await rate(4)
    fireEvent.click(button('Done'))
    await pass()
    expect(screen.getByText(/^You rated 1 book/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Carry on rating' })).toHaveAttribute('href', '/history/rate')
    fireEvent.click(screen.getByRole('link', { name: 'Import history' }))
    fireEvent.click(screen.getByRole('link', { name: 'Back to History' }))
    await pass()
    expect(screen.getByRole('heading', { name: 'History' })).toBeInTheDocument()
    expect(screen.queryByText(/^You rated 1 book/)).not.toBeInTheDocument()
  })
})
