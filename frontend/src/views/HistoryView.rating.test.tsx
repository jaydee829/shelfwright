import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Link, Route, Routes, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as client from '../api/client'
import { DOUBLE_TAP_MS } from '../components/StarRating'
import { deferred } from '../test/deferred'
import { withRatings } from '../test/withRatings'
import HistoryView from './HistoryView'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client')

const book = (id: string, title: string, over: Partial<client.HistoryItem> = {}): client.HistoryItem => ({
  id, title, authors: ['Ines Calder'], date_completed: '2026-06-01', rating: null, format: 'ebook',
  read_number: 1, read_count: 1, ...over,
})
const counts = (unrated: number, over: Partial<client.RatingCounts> = {}) => ({ rated: 0, unrated, skipped: 0, ...over })
const refused = (status: number) => Object.assign(new Error(`→ ${status}`), { status })

/** Shows where a link or the Edit command led, and with what. */
function Landed({ at }: { at: string }) {
  const { state } = useLocation()
  return <div data-testid="landed">{`${at} ${JSON.stringify(state)}`}</div>
}

async function open(rows: client.HistoryItem[], unrated = 0) {
  vi.mocked(client.getHistory).mockResolvedValueOnce(rows)
  vi.mocked(client.getRatingCounts).mockResolvedValue(counts(unrated))
  const view = render(
    <Routes>
      <Route path="/history" element={<HistoryView />} />
      <Route path="/history/rate" element={<Landed at="rating screen" />} />
      <Route path="/history/:id/edit" element={<Landed at="edit" />} />
    </Routes>,
    { wrapper: withRatings() },
  )
  await screen.findByRole('heading', { name: 'History' })
  return view
}
const stars = (title: string | RegExp) =>
  screen.getByRole('radiogroup', { name: typeof title === 'string' ? `Rating for ${title} by Ines Calder` : title })
const star = (title: string, n: number) => within(stars(title)).getByRole('radio', { name: n === 1 ? '1 star' : `${n} stars` })
const rated = (title: string) =>
  within(stars(title)).getAllByRole('radio').findIndex((r) => r.getAttribute('aria-checked') === 'true') + 1
const row = (title: string) => screen.getByText(title).closest('li')!
/** What a browser does while Enter is held: it clicks the focused button, at each repeat too, unless
 *  the key press is refused. (A link likewise in Firefox; Chromium clicks a link once.) */
function holdEnter() {
  for (const repeat of [false, true, true]) {
    if (fireEvent.keyDown(document.activeElement!, { key: 'Enter', repeat })) fireEvent.click(document.activeElement!)
  }
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(client.updateHistory).mockResolvedValue(book('x', 'x'))
})
afterEach(() => vi.resetAllMocks())

describe('stars in a History row', () => {
  it('a tap saves the rating alone, says so and offers Undo', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall', { rating: 3 })])
    expect(rated('Saltglass')).toBe(0)
    expect(rated('Ashfall')).toBe(3)

    await userEvent.click(star('Saltglass', 4))
    expect(client.updateHistory).toHaveBeenCalledExactlyOnceWith(
      'a', { rating: 4 }, { signal: expect.any(AbortSignal), keepalive: true },
    )
    expect(rated('Saltglass')).toBe(4)
    expect(await within(row('Saltglass')).findByText('Saved')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('said')).toHaveTextContent('Saltglass: 4 stars, saved.'))
    expect(rated('Ashfall')).toBe(3)

    await userEvent.click(screen.getByRole('button', { name: 'Undo: Saltglass' }))
    expect(vi.mocked(client.updateHistory).mock.calls.map(([id, body]) => [id, body])).toEqual([
      ['a', { rating: 4 }], ['a', { rating: null }],
    ])
    expect(await within(row('Saltglass')).findByText('Undone')).toBeInTheDocument()
    expect(rated('Saltglass')).toBe(0)
    // The button that had the focus is gone; the focus stays in the row.
    expect(screen.queryByRole('button', { name: /^Undo/ })).not.toBeInTheDocument()
    expect(stars('Saltglass')).toContainElement(document.activeElement as HTMLElement)
  })

  it('only the row rated last says Saved', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')])
    await userEvent.click(star('Saltglass', 4))
    await within(row('Saltglass')).findByText('Saved')
    await userEvent.click(star('Ashfall', 2))
    await within(row('Ashfall')).findByText('Saved')
    expect(within(row('Saltglass')).queryByText('Saved')).not.toBeInTheDocument()
    expect(rated('Saltglass')).toBe(4)
  })

  it('a save that fails stays on show, says so, and Try again saves it', async () => {
    await open([book('a', 'Saltglass', { rating: 1 })], 1)
    vi.mocked(client.updateHistory).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await userEvent.click(star('Saltglass', 5))
    const problem = await screen.findByRole('alert')
    expect(problem).toHaveTextContent('Not saved.')
    expect(rated('Saltglass')).toBe(5)
    expect(stars('Saltglass')).toHaveClass('is-failed')
    expect(client.getRatingCounts).toHaveBeenCalledTimes(1) // nothing was saved, so nothing to count again

    await userEvent.click(screen.getByRole('button', { name: 'Try again: Saltglass' }))
    expect(await within(row('Saltglass')).findByText('Saved')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(stars('Saltglass')).not.toHaveClass('is-failed')
    expect(stars('Saltglass')).toContainElement(document.activeElement as HTMLElement)
    expect(vi.mocked(client.updateHistory).mock.calls.map(([, body]) => body)).toEqual([{ rating: 5 }, { rating: 5 }])
  })

  it('Enter held on Try again saves the rating, and does not go on to press the star it lands on', async () => {
    await open([book('a', 'Saltglass')])
    vi.mocked(client.updateHistory).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await userEvent.click(star('Saltglass', 5))
    await screen.findByRole('alert')
    await new Promise((r) => setTimeout(r, DOUBLE_TAP_MS)) // past the time in which a tap is a slip
    act(() => screen.getByRole('button', { name: 'Try again: Saltglass' }).focus())
    holdEnter()
    expect(await within(row('Saltglass')).findByText('Saved')).toBeInTheDocument()
    expect(rated('Saltglass')).toBe(5)
    expect(vi.mocked(client.updateHistory).mock.calls.map(([, body]) => body.rating)).toEqual([5, 5])
  })

  it('Undo of a failed save shows the rating the server still has', async () => {
    await open([book('a', 'Saltglass', { rating: 1 })])
    vi.mocked(client.updateHistory).mockRejectedValueOnce(refused(422))
    await userEvent.click(star('Saltglass', 5))
    await screen.findByRole('alert')
    await userEvent.click(screen.getByRole('button', { name: 'Undo: Saltglass' }))
    expect(rated('Saltglass')).toBe(1)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(client.updateHistory).toHaveBeenCalledTimes(1)
  })

  it('an entry deleted on another device says so and offers no retry', async () => {
    await open([book('a', 'Saltglass')])
    vi.mocked(client.updateHistory).mockRejectedValueOnce(refused(404))
    await userEvent.click(star('Saltglass', 5))
    expect(await screen.findByRole('alert')).toHaveTextContent('Not saved. This book is no longer in your History.')
    expect(rated('Saltglass')).toBe(0)
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument()
  })

  it('each read of a book read twice has its own stars, name and label', async () => {
    await open([
      book('new', 'The Lantern Road', { read_number: 2, read_count: 2, rating: 5, format: 'audiobook' }),
      book('old', 'The Lantern Road', { read_number: 1, read_count: 2, date_completed: '2018-01-01' }),
      book('once', 'Saltglass'),
    ])
    expect(screen.getByText('Second read')).toBeInTheDocument()
    expect(screen.getByText('First read')).toBeInTheDocument()
    expect(within(row('Saltglass')).queryByText(/ read$/)).not.toBeInTheDocument()
    await userEvent.click(star('The Lantern Road, first read', 2))
    expect(client.updateHistory).toHaveBeenCalledExactlyOnceWith('old', { rating: 2 }, expect.anything())
    expect(rated('The Lantern Road, second read')).toBe(5)
    expect(rated('The Lantern Road, first read')).toBe(2)
  })

  it('a rating given in a search is there when the search is cleared, and the other way round', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')])
    await userEvent.click(star('Ashfall', 3))
    await within(row('Ashfall')).findByText('Saved')
    vi.mocked(client.getHistory).mockResolvedValueOnce([book('a', 'Saltglass')])
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'salt' } })
    await waitFor(() => expect(screen.queryByText('Ashfall')).not.toBeInTheDocument())
    await screen.findByText('Saltglass')
    await userEvent.click(star('Saltglass', 4))
    await within(row('Saltglass')).findByText('Saved')
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await screen.findByText('Ashfall')
    expect([rated('Saltglass'), rated('Ashfall')]).toEqual([4, 3])
  })

  it('rows that Load more brings can be rated, and earlier ratings stay', async () => {
    const page = Array.from({ length: 50 }, (_, i) => book(`p${i}`, `Book ${i}`))
    await open(page)
    fireEvent.click(star('Book 0', 4))
    vi.mocked(client.getHistory).mockResolvedValueOnce([book('q', 'Page two')])
    fireEvent.click(screen.getByText('Load more'))
    await screen.findByText('Page two')
    fireEvent.click(star('Page two', 2))
    await within(row('Page two')).findByText('Saved')
    expect([rated('Book 0'), rated('Page two')]).toEqual([4, 2])
    expect(client.getHistory).toHaveBeenLastCalledWith(50, 50) // a rating does not move the pages
  })

  it('a rating changed in another tab shows as soon as the row is fetched again', async () => {
    await open([book('a', 'Saltglass')])
    await userEvent.click(star('Saltglass', 4))
    await within(row('Saltglass')).findByText('Saved')
    vi.mocked(client.getHistory).mockResolvedValueOnce([book('a', 'Saltglass', { rating: 2 })])
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'salt' } })
    await waitFor(() => expect(rated('Saltglass')).toBe(2))
    expect(screen.queryByText('Saved')).not.toBeInTheDocument()
  })
})

describe('a rating that fails when its row is not on show', () => {
  const NOT_SAVED = /1 rating is not saved yet\./
  const DELETED = 'Not saved: Ashfall is no longer in your History.'
  /** Rate Ashfall; its save fails only when the returned function is called. */
  function rateAshfall(failure: Error = new TypeError('Failed to fetch')) {
    const save = deferred<client.HistoryItem>()
    vi.mocked(client.updateHistory).mockReturnValueOnce(save.promise)
    fireEvent.click(star('Ashfall', 4))
    return () => act(async () => save.reject(failure))
  }
  /** History, and a page to leave it for. */
  function openWithAWayOut() {
    vi.mocked(client.getRatingCounts).mockResolvedValue(counts(0))
    render(
      <Routes>
        <Route path="/history" element={<HistoryView />} />
        <Route path="/import" element={<Link to="/history">Back</Link>} />
      </Routes>,
      { wrapper: withRatings() },
    )
  }
  async function search(text: string, found: client.HistoryItem[]) {
    vi.mocked(client.getHistory).mockResolvedValueOnce(found)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: text } })
    await screen.findByText(found[0].title)
  }

  it('is said above the books once the search that found it is cleared, and can be tried again', async () => {
    await open([book('a', 'Saltglass')])
    await search('ash', [book('b', 'Ashfall')])
    const fail = rateAshfall()
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await screen.findByText('Saltglass')
    expect(screen.queryByText(NOT_SAVED)).not.toBeInTheDocument()
    await fail()
    const line = screen.getByText(NOT_SAVED)
    expect(line).toHaveAttribute('role', 'alert')
    await userEvent.click(within(line).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByText(NOT_SAVED)).not.toBeInTheDocument())
    expect(vi.mocked(client.updateHistory).mock.calls.map(([id, body]) => [id, body.rating])).toEqual([['b', 4], ['b', 4]])
    // The button that had the focus is gone; the keyboard goes on from the top of the page.
    expect(screen.getByRole('heading', { name: 'History' })).toHaveFocus()
  })

  it('is said while a search hides the row, and by the row itself when it is back', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')])
    const fail = rateAshfall()
    await search('salt', [book('a', 'Saltglass')])
    await waitFor(() => expect(screen.queryByText('Ashfall')).not.toBeInTheDocument())
    await fail()
    expect(screen.getByText(NOT_SAVED)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await screen.findByText('Ashfall')
    // Once is enough: the row has its own words and its own Try again.
    expect(screen.queryByText(NOT_SAVED)).not.toBeInTheDocument()
    expect(within(row('Ashfall')).getByRole('alert')).toHaveTextContent('Not saved.')
  })

  it('is said on the way back to History when the row is on a later page', async () => {
    const page = Array.from({ length: 50 }, (_, i) => book(`p${i}`, `Book ${i}`))
    vi.mocked(client.getHistory)
      .mockResolvedValueOnce(page)
      .mockResolvedValueOnce([book('b', 'Ashfall')])
      .mockResolvedValueOnce(page)
    openWithAWayOut()
    await screen.findByText('Book 0')
    fireEvent.click(screen.getByText('Load more'))
    await screen.findByText('Ashfall')
    const fail = rateAshfall()
    fireEvent.click(screen.getByText('Import history'))
    await fail()
    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Book 0')
    expect(screen.queryByText('Ashfall')).not.toBeInTheDocument()
    expect(screen.getByText(NOT_SAVED)).toBeInTheDocument()
  })

  it('names a book deleted elsewhere, with nothing to try again, until something else is rated', async () => {
    await open([book('a', 'Saltglass')])
    await search('ash', [book('b', 'Ashfall')])
    const fail = rateAshfall(refused(404))
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await screen.findByText('Saltglass')
    await fail()
    expect(screen.getByRole('alert').textContent).toBe(DELETED)
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument()
    await userEvent.click(star('Saltglass', 3))
    expect(await within(row('Saltglass')).findByText('Saved')).toBeInTheDocument()
    expect(screen.queryByText(DELETED)).not.toBeInTheDocument()
  })

  it('leaves it to the row to say that the book was deleted, while the row is on show', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')])
    await rateAshfall(refused(404))()
    const inRow = 'Not saved. This book is no longer in your History.'
    expect(screen.getAllByRole('alert').map((a) => a.textContent)).toEqual([inRow])
    await userEvent.click(star('Saltglass', 3))
    await within(row('Saltglass')).findByText('Saved')
    expect(within(row('Ashfall')).getByRole('alert')).toHaveTextContent(inRow)
  })

  it('names a book deleted elsewhere on the way back to History, and not the time after', async () => {
    vi.mocked(client.getHistory)
      .mockResolvedValueOnce([book('a', 'Saltglass'), book('b', 'Ashfall')])
      .mockResolvedValue([book('a', 'Saltglass')])
    openWithAWayOut()
    await screen.findByText('Ashfall')
    const fail = rateAshfall(refused(404))
    fireEvent.click(screen.getByText('Import history'))
    await fail()
    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Saltglass')
    expect(screen.getByRole('alert').textContent).toBe(DELETED)
    fireEvent.click(screen.getByText('Import history'))
    fireEvent.click(screen.getByText('Back'))
    await screen.findByText('Saltglass')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('the menu of a History row', () => {
  const menuOf = (title: string) => userEvent.click(screen.getByRole('button', { name: `Actions for ${title}` }))
  const items = () => screen.getAllByRole('menuitem').map((m) => m.textContent)

  it('clears a rating, and offers that only when there is one', async () => {
    await open([book('a', 'Saltglass', { rating: 4 }), book('b', 'Ashfall')])
    await menuOf('Ashfall')
    expect(items()).toEqual(['Edit', 'Delete'])
    await menuOf('Saltglass')
    expect(items()).toEqual(['Edit', 'Clear rating', 'Delete'])
    await userEvent.click(screen.getByRole('menuitem', { name: 'Clear rating' }))
    expect(client.updateHistory).toHaveBeenCalledExactlyOnceWith('a', { rating: null }, expect.anything())
    expect(await within(row('Saltglass')).findByText('Cleared')).toBeInTheDocument()
    expect(rated('Saltglass')).toBe(0)
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Actions for Saltglass' })).toHaveFocus()
  })

  it('works by keyboard, and closes on Escape or a click elsewhere', async () => {
    await open([book('a', 'Saltglass', { rating: 4 })])
    const kebab = screen.getByRole('button', { name: 'Actions for Saltglass' })
    await menuOf('Saltglass')
    expect(kebab).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('menuitem', { name: 'Edit' })).toHaveFocus()
    await userEvent.keyboard('{ArrowDown}')
    expect(screen.getByRole('menuitem', { name: 'Clear rating' })).toHaveFocus()
    await userEvent.keyboard('{ArrowUp}{ArrowUp}')
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus()
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(kebab).toHaveFocus()
    expect(kebab).toHaveAttribute('aria-expanded', 'false')
    await menuOf('Saltglass')
    await userEvent.click(screen.getByRole('heading', { name: 'History' }))
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('Edit carries the rating just given, not the one the page loaded with', async () => {
    await open([book('a', 'Saltglass', { rating: 1 })])
    await userEvent.click(star('Saltglass', 5))
    await menuOf('Saltglass')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit' }))
    expect(screen.getByTestId('landed')).toHaveTextContent(/^edit .*"id":"a".*"rating":5/)
  })

  it('a deleted entry takes its rating and its unsaved state with it', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')], 6)
    vi.mocked(client.updateHistory).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await userEvent.click(star('Saltglass', 5))
    await screen.findByRole('alert')
    vi.mocked(client.deleteHistory).mockResolvedValueOnce()
    vi.mocked(client.getRatingCounts).mockResolvedValue(counts(5))
    await menuOf('Saltglass')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete entry' }))
    await waitFor(() => expect(screen.queryByText('Saltglass')).not.toBeInTheDocument())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(await screen.findByText(/^5 books have no rating/)).toBeInTheDocument()
  })
})

describe('the way to the rating screen', () => {
  const line = () => screen.queryByRole('region', { name: 'Books without a rating' })
  const button = () => screen.queryByRole('link', { name: 'Rate past books' })

  it('is a line above the books while five or more have no rating', async () => {
    await open([book('a', 'Saltglass')], 5)
    expect(line()).toHaveTextContent(
      '5 books have no rating. Ratings teach the Librarian what you like and what you do not.',
    )
    await userEvent.click(within(line()!).getByRole('link', { name: 'Rate past books' }))
    expect(screen.getByTestId('landed')).toHaveTextContent('rating screen')
  })

  it.each([4, 1, 0])('is absent when %i have none: the stars in the list are enough', async (n) => {
    await open([book('a', 'Saltglass')], n)
    expect(line()).not.toBeInTheDocument()
    expect(button()).not.toBeInTheDocument()
  })

  it('speaks of books left once some were skipped', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([book('a', 'Saltglass')])
    vi.mocked(client.getRatingCounts).mockResolvedValue(counts(9, { skipped: 2 }))
    render(<HistoryView />, { wrapper: withRatings() })
    expect(await screen.findByText(/^9 books are left to rate/)).toBeInTheDocument()
  })

  it('counts again after each save, and the line goes when too few are left', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')], 6)
    vi.mocked(client.getRatingCounts).mockResolvedValue(counts(5))
    await userEvent.click(star('Saltglass', 4))
    expect(await screen.findByText(/^5 books have no rating/)).toBeInTheDocument()
    vi.mocked(client.getRatingCounts).mockResolvedValue(counts(4))
    await userEvent.click(star('Ashfall', 4))
    await waitFor(() => expect(line()).not.toBeInTheDocument())
  })

  it('a slow count does not overwrite a newer one', async () => {
    await open([book('a', 'Saltglass'), book('b', 'Ashfall')], 9)
    const slow = deferred<client.RatingCounts>()
    vi.mocked(client.getRatingCounts).mockReturnValueOnce(slow.promise).mockResolvedValue(counts(7))
    await userEvent.click(star('Saltglass', 4))
    await userEvent.click(star('Ashfall', 4))
    expect(await screen.findByText(/^7 books/)).toBeInTheDocument()
    await act(async () => slow.resolve(counts(8)))
    expect(screen.getByText(/^7 books/)).toBeInTheDocument()
  })

  it('Hide turns it into a button beside Import history, and this browser remembers', async () => {
    const { unmount } = await open([book('a', 'Saltglass')], 17)
    await userEvent.click(screen.getByRole('button', { name: 'Hide' }))
    expect(line()).not.toBeInTheDocument()
    expect(button()).toHaveAttribute('href', '/history/rate')
    expect(button()).toHaveFocus()
    expect(button()!.closest('header')).toContainElement(screen.getByRole('link', { name: 'Import history' }))
    unmount()

    const second = await open([book('a', 'Saltglass')], 2)
    expect(line()).not.toBeInTheDocument()
    expect(button()).toBeInTheDocument() // while any book is left, not only from five
    second.unmount()
    await open([book('a', 'Saltglass')], 0)
    expect(button()).not.toBeInTheDocument()
  })

  it('Enter held on Hide hides the line, and does not go on to open the rating screen', async () => {
    await open([book('a', 'Saltglass')], 17)
    act(() => screen.getByRole('button', { name: 'Hide' }).focus())
    holdEnter()
    expect(screen.queryByTestId('landed')).not.toBeInTheDocument()
    expect(line()).not.toBeInTheDocument()
    expect(button()).toHaveFocus()
    holdEnter() // a press of its own
    expect(screen.getByTestId('landed')).toHaveTextContent('rating screen')
  })

  it('steps aside while a search is showing', async () => {
    await open([book('a', 'Saltglass')], 17)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 's' } })
    expect(line()).not.toBeInTheDocument()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } })
    expect(line()).toBeInTheDocument()
  })

  it('History still loads when the count cannot be had', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([book('a', 'Saltglass')])
    vi.mocked(client.getRatingCounts).mockRejectedValue(refused(500))
    render(<HistoryView />, { wrapper: withRatings() })
    expect(await screen.findByText('Saltglass')).toBeInTheDocument()
    expect(line()).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})
