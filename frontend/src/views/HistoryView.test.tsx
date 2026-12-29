import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import HistoryView from './HistoryView'
import * as client from '../api/client'
import { deferred } from '../test/deferred'
import { seriesDrawn } from '../test/seriesDrawn'
import { withRatings } from '../test/withRatings'

// The auto-mock of '../api/client' imports the real module to derive its shape,
// which transitively loads firebase (getAuth throws without env keys under test).
vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client')

function item(id: string, title: string): client.HistoryItem {
  return { id, title, authors: ['A. Uthor'], date_completed: '2024-01-01', rating: 4, format: 'ebook' }
}

const renderView = () => render(<HistoryView />, { wrapper: withRatings() })

afterEach(() => vi.clearAllMocks())

describe('HistoryView pagination', () => {
  it('loads the first page and appends the next on "Load more"', async () => {
    const full = Array.from({ length: 50 }, (_, i) => item(`a${i}`, `Book ${i}`))
    vi.mocked(client.getHistory).mockResolvedValueOnce(full).mockResolvedValueOnce([item('b0', 'Page 2 Book')])

    renderView()
    expect(await screen.findByText('Book 0')).toBeInTheDocument()
    expect(client.getHistory).toHaveBeenCalledWith(50, 0)

    await userEvent.click(screen.getByRole('button', { name: /load more/i }))
    expect(await screen.findByText('Page 2 Book')).toBeInTheDocument()
    expect(client.getHistory).toHaveBeenCalledWith(50, 50)
  })

  it('replaces the spinner with a retryable error when the first page fails, and recovers on retry', async () => {
    // Two rejections: the first is absorbed by the automatic retry.
    vi.mocked(client.getHistory)
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce([item('a0', 'Recovered Book')])
    renderView()
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't load your reading history/i)
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()
    // A failed load is not an empty shelf — the onboarding panel would be a lie.
    expect(screen.queryByText(/your shelf is empty/i)).not.toBeInTheDocument()
    expect(client.getHistory).toHaveBeenCalledTimes(2)

    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Recovered Book')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(client.getHistory).toHaveBeenCalledTimes(3)
    expect(client.getHistory).toHaveBeenLastCalledWith(50, 0)
  })

  it('keeps the loaded rows and says so when "Load more" fails, then appends on a second try', async () => {
    const full = Array.from({ length: 50 }, (_, i) => item(`a${i}`, `Book ${i}`))
    vi.mocked(client.getHistory)
      .mockResolvedValueOnce(full)
      .mockRejectedValueOnce(new Error('/history → 500'))
      .mockResolvedValueOnce([item('b0', 'Page 2 Book')])
    renderView()
    await screen.findByText('Book 0')

    const more = screen.getByRole('button', { name: /load more/i })
    await userEvent.click(more)
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't load more/i)
    expect(screen.getByText('Book 0')).toBeInTheDocument()
    expect(screen.getByText('Book 49')).toBeInTheDocument()
    expect(more).toBeEnabled()
    expect(more).toHaveTextContent('Load more')

    await userEvent.click(more)
    expect(await screen.findByText('Page 2 Book')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(client.getHistory).toHaveBeenLastCalledWith(50, 50)
  })

  it('hides "Load more" when the first page is short (no more rows)', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Only Book')])
    renderView()
    expect(await screen.findByText('Only Book')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /load more/i })).not.toBeInTheDocument()
  })

  it('renders genre + trope chips when a row has tropes', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([
      {
        id: 'x', title: 'Tropey', authors: ['A'], date_completed: '2024-01-01', rating: 4, format: 'ebook',
        genre: 'Fantasy', tropes: ['Found Family', 'Antihero', 'Heist'],
      },
    ])
    renderView()
    expect(await screen.findByText('Tropey')).toBeInTheDocument()
    expect(screen.getByText('Fantasy')).toBeInTheDocument()
    expect(screen.getByText('Found Family')).toBeInTheDocument()
    expect(screen.queryByText(/Enriching/)).not.toBeInTheDocument()
  })

  it('shows each book its series under the author, and leaves no gap where there is none', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([
      { ...item('x', 'Guards! Guards!'), series: [{ name: 'City Watch', number: '1' }, { name: 'Discworld', number: '8' }] },
      { ...item('y', 'Circe'), series: [] },
      item('z', 'Emma'), // an older server says nothing of series
    ])
    renderView()
    const row = (title: string) => screen.getByText(title).closest('.history-main') as HTMLElement
    await screen.findByText('Guards! Guards!')
    expect(Array.from(row('Guards! Guards!').children).map((c) => c.classList[0])).toEqual([
      'history-title', 'history-authors', 'series-line',
    ])
    expect(seriesDrawn(row('Guards! Guards!'))).toBe('City Watch #1 · Discworld #8')
    expect(seriesDrawn(row('Circe'))).toBeNull()
    expect(seriesDrawn(row('Emma'))).toBeNull()
  })

  it('renders an Enriching… chip when a row has no tropes', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([
      {
        id: 'y', title: 'Fresh', authors: ['B'], date_completed: '2024-01-01', rating: null, format: 'ebook',
        genre: null, tropes: [],
      },
    ])
    renderView()
    expect(await screen.findByText('Fresh')).toBeInTheDocument()
    expect(screen.getByText(/Enriching/)).toBeInTheDocument()
  })

  it('opens the ⋮ menu with Edit and Delete', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    expect(screen.getByRole('menuitem', { name: /^edit$/i })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: /^delete$/i })).toBeInTheDocument()
  })

  it('confirms then deletes the row', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    vi.mocked(client.deleteHistory).mockResolvedValueOnce()
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    await userEvent.click(screen.getByRole('menuitem', { name: /^delete$/i }))
    await userEvent.click(screen.getByRole('button', { name: /delete entry/i }))
    expect(client.deleteHistory).toHaveBeenCalledWith('a0')
    await waitFor(() => expect(screen.queryByText('Jhereg')).not.toBeInTheDocument())
  })

  it('names the series in the delete question, which the title no longer does', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([
      { ...item('a0', 'Omnibus'), series: [{ name: 'The Camel Club', number: '1-3' }] },
      item('a1', 'Circe'),
    ])
    renderView()
    await screen.findByText('Omnibus')
    const ask = async (title: string) => {
      await userEvent.click(screen.getByRole('button', { name: `Actions for ${title}` }))
      await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
      return screen.getByRole('dialog', { name: 'Confirm delete' })
    }
    const question = await ask('Omnibus')
    expect(question).toHaveTextContent('Delete your read of "Omnibus" finished')
    expect(seriesDrawn(question)).toBe('The Camel Club #1-3')
    expect(within(question).getByText('Series: The Camel Club, numbers 1 to 3')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(seriesDrawn(await ask('Circe'))).toBeNull()
  })

  it('names the series in the buttons of two books that share a title, and only there', async () => {
    const box = (id: string, number: string) => ({ ...item(id, 'Omnibus'), series: [{ name: 'The Camel Club', number }] })
    vi.mocked(client.getHistory).mockResolvedValueOnce([
      box('a0', '1-3'), box('a1', '4-6'), { ...item('a2', 'Fourth Wing'), series: [{ name: 'The Empyrean', number: '1' }] },
    ])
    renderView()
    await screen.findByText('Fourth Wing')
    const names = screen.getAllByRole('button', { name: /^Actions for/ }).map((b) => b.getAttribute('aria-label'))
    expect(names).toEqual([
      'Actions for Omnibus, The Camel Club, numbers 1 to 3',
      'Actions for Omnibus, The Camel Club, numbers 4 to 6',
      'Actions for Fourth Wing',
    ])
    expect(screen.getByRole('radiogroup', { name: /^Rating for Omnibus, The Camel Club, numbers 4 to 6 by/ })).toBeInTheDocument()
  })

  it('shows an error and keeps the row when delete fails', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    vi.mocked(client.deleteHistory).mockRejectedValueOnce(new Error('boom'))
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    await userEvent.click(screen.getByRole('menuitem', { name: /^delete$/i }))
    await userEvent.click(screen.getByRole('button', { name: /delete entry/i }))
    expect(await screen.findByText(/couldn't delete that entry/i)).toBeInTheDocument()
    expect(screen.getByText('Jhereg')).toBeInTheDocument()  // row stays
  })

  it('cancel in the confirm dialog keeps the row', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    await userEvent.click(screen.getByRole('menuitem', { name: /^delete$/i }))
    await userEvent.click(screen.getByRole('button', { name: /cancel/i }))
    expect(client.deleteHistory).not.toHaveBeenCalled()
    expect(screen.getByText('Jhereg')).toBeInTheDocument()
  })

  it('shows the header Import history button linking to /import', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Only Book')])
    renderView()
    await screen.findByText('Only Book')
    expect(screen.getByRole('link', { name: /import history/i })).toHaveAttribute('href', '/import')
  })

  it('shows an onboarding panel with import + add CTAs when history is empty', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([])
    renderView()
    expect(await screen.findByText(/your shelf is empty/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /import your history/i })).toHaveAttribute('href', '/import')
    expect(screen.getByRole('link', { name: /add a book/i })).toHaveAttribute('href', '/add')
  })

  // #105: pages are requested by offset, so a delete may not overlap a page request — it would
  // shift the rows under it. The delete waits; afterwards the list and the next offset are exact.
  it('holds a delete while "Load more" is in flight, keeping rows and offsets exact', async () => {
    const page = (prefix: string) => Array.from({ length: 50 }, (_, i) => item(`${prefix}${i}`, `Book ${prefix}${i}`))
    const [first, second] = [page('a'), page('b')]
    const secondRequest = deferred<client.HistoryItem[]>()
    vi.mocked(client.getHistory)
      .mockResolvedValueOnce(first)
      .mockReturnValueOnce(secondRequest.promise)
      .mockResolvedValueOnce([item('c0', 'Book c0')])
    vi.mocked(client.deleteHistory).mockResolvedValueOnce()
    renderView()
    await screen.findByText('Book a0')
    // Text and label queries on purpose: role queries walk all 100 rows' accessible names and are
    // slow enough here to threaten the test timeout.
    const titles = () => Array.from(document.querySelectorAll('.history-title')).map((n) => n.textContent)

    fireEvent.click(screen.getByText('Load more'))
    fireEvent.click(screen.getByLabelText('Actions for Book a0'))
    fireEvent.click(screen.getByText('Delete'))
    const deleteEntry = screen.getByText('Delete entry')
    expect(deleteEntry).toBeDisabled()
    fireEvent.click(deleteEntry)
    expect(client.deleteHistory).not.toHaveBeenCalled()

    await act(async () => secondRequest.resolve(second))
    expect(titles()).toEqual([...first, ...second].map((h) => h.title))

    expect(deleteEntry).toBeEnabled()
    fireEvent.click(deleteEntry)
    await waitFor(() => expect(screen.queryByText('Book a0')).not.toBeInTheDocument())
    expect(client.deleteHistory).toHaveBeenCalledTimes(1)
    expect(client.deleteHistory).toHaveBeenCalledWith('a0')

    fireEvent.click(screen.getByText('Load more'))
    await screen.findByText('Book c0')
    expect(vi.mocked(client.getHistory).mock.calls).toEqual([[50, 0], [50, 50], [50, 99]])
    expect(titles()).toEqual([...first.slice(1), ...second, { title: 'Book c0' }].map((h) => h.title))
  })
})

describe('HistoryView search (GH #107)', () => {
  const searchBox = () => screen.getByRole('searchbox', { name: 'Search your history by title, author or series' })
  const titles = () => Array.from(document.querySelectorAll('.history-title')).map((n) => n.textContent)

  async function loadedWith(rows: client.HistoryItem[]) {
    vi.mocked(client.getHistory).mockResolvedValueOnce(rows)
    renderView()
    await screen.findByText(rows[0].title)
  }

  it('sends one request with the typed text after the debounce, and the results replace the list', async () => {
    await loadedWith([item('a', 'Storm Front'), item('b', 'The Way of Kings')])
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a', 'Storm Front')])

    await userEvent.type(searchBox(), 'butcher storm')
    // Typing is not a request per key: nothing has been asked yet.
    expect(client.getHistory).toHaveBeenCalledTimes(1)

    await waitFor(() => expect(client.getHistory).toHaveBeenCalledTimes(2))
    expect(client.getHistory).toHaveBeenLastCalledWith(50, 0, 'butcher storm')
    await waitFor(() => expect(titles()).toEqual(['Storm Front']))
  })

  it('does not search for whitespace alone', async () => {
    await loadedWith([item('a', 'Storm Front')])
    await userEvent.type(searchBox(), '   ')
    await new Promise((r) => setTimeout(r, 450))
    expect(client.getHistory).toHaveBeenCalledTimes(1)
  })

  it('shows a no-match state, distinct from the empty shelf, with a way to clear', async () => {
    await loadedWith([item('a', 'Storm Front')])
    vi.mocked(client.getHistory).mockResolvedValueOnce([])
    fireEvent.change(searchBox(), { target: { value: 'zzz' } })
    expect(await screen.findByText(/no books match/i)).toHaveTextContent('No books match “zzz”.')
    expect(screen.queryByText(/your shelf is empty/i)).not.toBeInTheDocument()

    // The empty state's own button (the input's "x" has the same accessible name).
    await userEvent.click(screen.getByText('Clear search'))
    expect(await screen.findByText('Storm Front')).toBeInTheDocument()
    expect(screen.queryByText(/no books match/i)).not.toBeInTheDocument()
    expect(searchBox()).toHaveValue('')
  })

  it('clearing restores the full list without another request', async () => {
    await loadedWith([item('a', 'Storm Front'), item('b', 'The Way of Kings')])
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a', 'Storm Front')])
    fireEvent.change(searchBox(), { target: { value: 'storm' } })
    await waitFor(() => expect(titles()).toEqual(['Storm Front']))

    fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await waitFor(() => expect(titles()).toEqual(['Storm Front', 'The Way of Kings']))
    expect(client.getHistory).toHaveBeenCalledTimes(2)
  })

  it('Escape clears the search from the keyboard', async () => {
    await loadedWith([item('a', 'Storm Front'), item('b', 'The Way of Kings')])
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a', 'Storm Front')])
    fireEvent.change(searchBox(), { target: { value: 'storm' } })
    await waitFor(() => expect(titles()).toEqual(['Storm Front']))
    fireEvent.keyDown(searchBox(), { key: 'Escape' })
    await waitFor(() => expect(titles()).toHaveLength(2))
    expect(searchBox()).toHaveValue('')
  })

  it('a slow response for an older query does not overwrite the newer one', async () => {
    await loadedWith([item('a', 'Storm Front')])
    const slow = deferred<client.HistoryItem[]>()
    vi.mocked(client.getHistory).mockReturnValueOnce(slow.promise).mockResolvedValueOnce([item('k', 'The Way of Kings')])

    fireEvent.change(searchBox(), { target: { value: 'storm' } })
    await waitFor(() => expect(client.getHistory).toHaveBeenCalledWith(50, 0, 'storm'))
    fireEvent.change(searchBox(), { target: { value: 'kings' } })
    await waitFor(() => expect(titles()).toEqual(['The Way of Kings']))

    await act(async () => slow.resolve([item('a', 'Storm Front')]))
    expect(titles()).toEqual(['The Way of Kings'])
  })

  it('"Load more" within a search pages the filtered set with the same query', async () => {
    await loadedWith([item('a', 'Storm Front')])
    const page1 = Array.from({ length: 50 }, (_, i) => item(`s${i}`, `Storm ${i}`))
    vi.mocked(client.getHistory)
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce([item('s50', 'Storm 50')])
    fireEvent.change(searchBox(), { target: { value: 'storm' } })
    await screen.findByText('Storm 0')

    fireEvent.click(screen.getByText('Load more'))
    await screen.findByText('Storm 50')
    expect(client.getHistory).toHaveBeenLastCalledWith(50, 50, 'storm')
    expect(titles()).toHaveLength(51)
    expect(screen.queryByText('Load more')).not.toBeInTheDocument()
  })

  it('a failed search says so and can be retried', async () => {
    await loadedWith([item('a', 'Storm Front')])
    vi.mocked(client.getHistory)
      .mockRejectedValueOnce(new Error('/history → 500'))
      .mockResolvedValueOnce([item('a', 'Storm Front')])
    fireEvent.change(searchBox(), { target: { value: 'storm' } })
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't search/i)
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(titles()).toEqual(['Storm Front'])
  })
})
