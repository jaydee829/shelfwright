import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getToRead: vi.fn(),
  getAvailability: vi.fn(),
  addToRead: vi.fn(),
  startReading: vi.fn(),
  putBackToRead: vi.fn(),
  removeToRead: vi.fn(),
  restoreToRead: vi.fn(),
  finishToRead: vi.fn(),
}))

import {
  ApiError,
  addToRead,
  finishToRead,
  getAvailability,
  getToRead,
  putBackToRead,
  removeToRead,
  restoreToRead,
  startReading,
  type ToReadEntry,
} from '../api/client'
import { deferred } from '../test/deferred'
import { toReadEntry } from '../test/toReadFixtures'
import ToReadView from './ToReadView'

const hailMary = toReadEntry()
const remains = toReadEntry({
  id: 'e2', work_id: 'w2', title: 'The Remains of the Day', authors: ['Kazuo Ishiguro'],
  source: 'reader', justification: null,
})
const rose = toReadEntry({
  id: 'e3', work_id: 'w3', title: 'The Name of the Rose', authors: ['Umberto Eco'],
  source: 'import', justification: null,
})
const fifth = toReadEntry({
  id: 'e4', work_id: 'w4', title: 'The Fifth Season', authors: ['N. K. Jemisin'],
  state: 'reading', format: 'audiobook', started_at: '2026-12-02T09:00:00+00:00',
})

const renderView = () => render(<ToReadView />, { wrapper: MemoryRouter })
const titles = () => Array.from(document.querySelectorAll('.rec-title')).map((n) => n.textContent)
const sections = () => screen.queryAllByRole('heading', { level: 3 }).map((h) => h.textContent)
const card = (title: string) => screen.getByText(title).closest('article') as HTMLElement
const count = () => document.querySelector('.view-head__summary')?.textContent

function load(list: { reading?: ToReadEntry[]; saved?: ToReadEntry[] }) {
  vi.mocked(getToRead).mockResolvedValueOnce({ reading: list.reading ?? [], saved: list.saved ?? [] })
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(getAvailability).mockResolvedValue({})
})
afterEach(() => vi.clearAllMocks())

describe('ToReadView — the list', () => {
  it('shows Reading now above On the list, with the count', async () => {
    load({ reading: [fifth], saved: [hailMary, remains, rose] })
    renderView()
    await screen.findByText('The Fifth Season')
    expect(screen.getByRole('heading', { level: 2, name: 'To Read' })).toBeInTheDocument()
    expect(sections()).toEqual(['Reading now', 'On the list'])
    expect(titles()).toEqual(['The Fifth Season', 'Project Hail Mary', 'The Remains of the Day', 'The Name of the Rose'])
    expect(count()).toBe('4 books')
  })

  it('shows no section headings when nothing is being read', async () => {
    load({ saved: [hailMary] })
    renderView()
    await screen.findByText('Project Hail Mary')
    expect(sections()).toEqual([])
    expect(count()).toBe('1 book')
  })

  it('says nothing else is saved when everything on the list is being read', async () => {
    load({ reading: [fifth] })
    renderView()
    await screen.findByText('The Fifth Season')
    expect(screen.getByText(/Nothing else saved/)).toBeInTheDocument()
    expect(screen.queryByText('Nothing saved yet')).not.toBeInTheDocument()
  })

  it('shows the empty state, with a way into Chat and the add form', async () => {
    load({})
    renderView()
    expect(await screen.findByText('Nothing saved yet')).toBeInTheDocument()
    expect(screen.getByText('Ask the Librarian in Chat, or add a book you’ve found.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Ask the Librarian' })).toHaveAttribute('href', '/')
    expect(count()).toBe('0 books')
    expect(getAvailability).not.toHaveBeenCalled()

    await userEvent.click(within(screen.getByText('Nothing saved yet').parentElement!).getByRole('button', { name: 'Add a book' }))
    expect(screen.getByRole('form', { name: /add a book/i })).toBeInTheDocument()
  })

  it('replaces the spinner with a retryable error when the load fails, and recovers on retry', async () => {
    // Two rejections: the first is absorbed by the automatic retry.
    vi.mocked(getToRead)
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockRejectedValueOnce(new TypeError('offline'))
    renderView()
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't load your To Read list/i)
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()
    // A failed load is not an empty list.
    expect(screen.queryByText('Nothing saved yet')).not.toBeInTheDocument()

    load({ saved: [hailMary] })
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Project Hail Mary')).toBeInTheDocument()
  })

  it('asks availability once for the books on the list and passes it to the cards', async () => {
    load({ reading: [fifth], saved: [hailMary] })
    vi.mocked(getAvailability).mockResolvedValueOnce({
      w1: { links: [{ kind: 'libby', label: 'Libby', url: 'https://example.test/libby' }], libby: [] },
    })
    renderView()
    expect(await within(await screen.findByText('Project Hail Mary').then(() => card('Project Hail Mary'))).findByRole('link', { name: 'Libby' })).toBeInTheDocument()
    expect(getAvailability).toHaveBeenCalledExactlyOnceWith(['w1', 'w4'])
  })

  it('still lists the books when availability fails', async () => {
    load({ saved: [hailMary] })
    vi.mocked(getAvailability).mockRejectedValueOnce(new Error('availability → 500'))
    renderView()
    expect(await screen.findByText('Project Hail Mary')).toBeInTheDocument()
  })
})

describe('ToReadView — new since last visit', () => {
  it('marks entries not seen on a previous visit, keyed by entry id under "toread"', async () => {
    localStorage.setItem('seen:toread', JSON.stringify(['e2']))
    load({ saved: [hailMary, remains] })
    renderView()
    await screen.findByText('Project Hail Mary')
    expect(within(card('Project Hail Mary')).getByText('New')).toBeInTheDocument()
    expect(within(card('The Remains of the Day')).queryByText('New')).not.toBeInTheDocument()
    await waitFor(() => expect(JSON.parse(localStorage.getItem('seen:toread')!).sort()).toEqual(['e1', 'e2']))
  })

  it('marks nothing on a first visit, so the books carried over from Picks are not all New at once', async () => {
    load({ saved: [hailMary, remains] })
    const first = renderView()
    await screen.findByText('Project Hail Mary')
    expect(screen.queryByText('New')).not.toBeInTheDocument()
    // the visit is recorded once the list has rendered
    await waitFor(() => expect(JSON.parse(localStorage.getItem('seen:toread')!).sort()).toEqual(['e1', 'e2']))
    first.unmount()

    // next visit: only what arrived since is New
    load({ saved: [rose, hailMary, remains] })
    renderView()
    await screen.findByText('The Name of the Rose')
    expect(within(card('The Name of the Rose')).getByText('New')).toBeInTheDocument()
    expect(within(card('Project Hail Mary')).queryByText('New')).not.toBeInTheDocument()
  })

  it('records a visit to an empty list too', async () => {
    load({})
    renderView()
    await screen.findByText('Nothing saved yet')
    await waitFor(() => expect(localStorage.getItem('seen:toread')).toBe('[]'))
  })
})

describe('ToReadView — actions', () => {
  it('Start reading moves the card to the top of Reading now', async () => {
    load({ reading: [fifth], saved: [hailMary, remains] })
    const started = { ...remains, state: 'reading' as const, format: 'ebook' as const, started_at: '2026-12-10T09:00:00+00:00' }
    vi.mocked(startReading).mockResolvedValueOnce(started)
    renderView()
    await screen.findByText('The Remains of the Day')

    await userEvent.click(within(card('The Remains of the Day')).getByRole('button', { name: 'Start reading' }))
    await userEvent.click(screen.getByRole('button', { name: 'Ebook' }))

    await waitFor(() => expect(titles()).toEqual(['The Remains of the Day', 'The Fifth Season', 'Project Hail Mary']))
    expect(within(card('The Remains of the Day')).getByText('In progress')).toBeInTheDocument()
    expect(count()).toBe('3 books')
    // the set of books did not change, so availability is not asked again
    expect(getAvailability).toHaveBeenCalledOnce()
  })

  it('the first started book brings the section headings with it', async () => {
    load({ saved: [hailMary] })
    vi.mocked(startReading).mockResolvedValueOnce({ ...hailMary, state: 'reading', format: 'ebook' })
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Start reading' }))
    await userEvent.click(screen.getByRole('button', { name: 'Ebook' }))
    await waitFor(() => expect(sections()).toEqual(['Reading now', 'On the list']))
  })

  it('Put back returns the card to the list', async () => {
    load({ reading: [fifth], saved: [hailMary] })
    vi.mocked(putBackToRead).mockResolvedValueOnce({ ...fifth, state: 'saved', started_at: null })
    renderView()
    await screen.findByText('The Fifth Season')
    await userEvent.click(screen.getByRole('button', { name: 'Put back' }))
    await waitFor(() => expect(sections()).toEqual([]))
    expect(titles()).toEqual(['The Fifth Season', 'Project Hail Mary'])
    expect(within(card('The Fifth Season')).getByRole('button', { name: 'Start reading' })).toBeInTheDocument()
  })

  it('Remove leaves a "Removed … Undo" line in the card’s place and drops the count', async () => {
    load({ saved: [hailMary, remains] })
    vi.mocked(removeToRead).mockResolvedValueOnce({ ...hailMary, state: 'removed' })
    renderView()
    await screen.findByText('Project Hail Mary')

    await userEvent.click(screen.getByRole('button', { name: 'Remove Project Hail Mary' }))

    const line = await screen.findByRole('status')
    expect(line).toHaveTextContent('Removed Project Hail Mary.')
    expect(within(line).getByRole('button', { name: 'Undo' })).toBeInTheDocument()
    expect(titles()).toEqual(['The Remains of the Day'])
    expect(count()).toBe('1 book')
    // the line sits where the card was: before the remaining card
    expect(line.compareDocumentPosition(card('The Remains of the Day')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('Undo calls /restore and puts the card back where it was', async () => {
    load({ saved: [hailMary, remains] })
    vi.mocked(removeToRead).mockResolvedValueOnce({ ...hailMary, state: 'removed' })
    vi.mocked(restoreToRead).mockResolvedValueOnce(hailMary)
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Project Hail Mary' }))

    await userEvent.click(await screen.findByRole('button', { name: 'Undo' }))

    expect(restoreToRead).toHaveBeenCalledExactlyOnceWith('e1')
    await waitFor(() => expect(titles()).toEqual(['Project Hail Mary', 'The Remains of the Day']))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(count()).toBe('2 books')
  })

  it('Undo of a book that was being read returns it to Reading now', async () => {
    load({ reading: [fifth] })
    vi.mocked(removeToRead).mockResolvedValueOnce({ ...fifth, state: 'removed' })
    vi.mocked(restoreToRead).mockResolvedValueOnce(fifth)
    renderView()
    await screen.findByText('The Fifth Season')
    await userEvent.click(screen.getByRole('button', { name: 'Remove The Fifth Season' }))
    // the trace stays in the Reading now section; the list is not "empty" while it can be undone
    expect(await screen.findByRole('status')).toBeInTheDocument()
    expect(sections()).toEqual(['Reading now', 'On the list'])

    await userEvent.click(screen.getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(within(card('The Fifth Season')).getByText('In progress')).toBeInTheDocument())
  })

  it('a failed Undo keeps the line and the Undo, with an error', async () => {
    load({ saved: [hailMary] })
    vi.mocked(removeToRead).mockResolvedValueOnce({ ...hailMary, state: 'removed' })
    vi.mocked(restoreToRead).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Project Hail Mary' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Undo' }))

    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't undo that — try again.")
    expect(screen.getByRole('button', { name: 'Undo' })).toBeEnabled()
    expect(titles()).toEqual([])
  })

  it('an Undo refused because the book is on the list again says so and withdraws the Undo', async () => {
    load({ saved: [hailMary] })
    vi.mocked(removeToRead).mockResolvedValueOnce({ ...hailMary, state: 'removed' })
    vi.mocked(restoreToRead).mockRejectedValueOnce(new ApiError(409, 'That book has moved since this page loaded.'))
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Project Hail Mary' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Undo' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('That book is already back on your list.')
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument()
  })

  it('a second tap on Undo while the first is in flight sends one request', async () => {
    load({ saved: [hailMary] })
    vi.mocked(removeToRead).mockResolvedValueOnce({ ...hailMary, state: 'removed' })
    const pending = deferred<ToReadEntry>()
    vi.mocked(restoreToRead).mockReturnValueOnce(pending.promise)
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Project Hail Mary' }))
    const undo = await screen.findByRole('button', { name: 'Undo' })
    await userEvent.click(undo)
    expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(restoreToRead).toHaveBeenCalledOnce()
    pending.resolve(hailMary)
    await waitFor(() => expect(titles()).toEqual(['Project Hail Mary']))
  })

  it('a failed Remove leaves the card in place with an inline error and the count unchanged', async () => {
    load({ saved: [hailMary] })
    vi.mocked(removeToRead).mockRejectedValueOnce(new ApiError(500, 'remove → 500'))
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Project Hail Mary' }))
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't update this book — try again.")
    expect(titles()).toEqual(['Project Hail Mary'])
    expect(count()).toBe('1 book')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it.each([
    [false, 'Finished The Fifth Season — it’s in your History now.'],
    [true, 'Finished The Fifth Season — it was already in your History for that date.'],
  ])('Finished (already logged: %s) leaves a line pointing at History, with no Undo', async (alreadyLogged, text) => {
    load({ reading: [fifth], saved: [hailMary] })
    vi.mocked(finishToRead).mockResolvedValueOnce({
      entry: { ...fifth, state: 'finished' }, history_id: 'h1', read_number: 1, already_logged: alreadyLogged,
    })
    renderView()
    await screen.findByText('The Fifth Season')
    await userEvent.click(screen.getByRole('button', { name: 'Finished' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save to History' }))

    const line = await screen.findByRole('status')
    expect(line).toHaveTextContent(text)
    expect(within(line).getByRole('link', { name: 'See History' })).toHaveAttribute('href', '/history')
    expect(within(line).queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument()
    expect(titles()).toEqual(['Project Hail Mary'])
    expect(count()).toBe('1 book')
  })
})

describe('ToReadView — Add a book', () => {
  it('opens and closes the form from the header button', async () => {
    load({ saved: [hailMary] })
    renderView()
    await screen.findByText('Project Hail Mary')
    const toggle = screen.getByRole('button', { name: 'Add a book' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('form', { name: /add a book/i })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('form')).not.toBeInTheDocument()
  })

  it('puts an added book first on the list, marked New, closes the form and fetches its availability', async () => {
    load({ saved: [hailMary] })
    vi.mocked(addToRead).mockResolvedValueOnce({ ...remains, created: true })
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Add a book' }))
    await userEvent.type(screen.getByLabelText('Title'), 'The Remains of the Day')
    await userEvent.type(screen.getByLabelText('Author'), 'Kazuo Ishiguro')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))

    await waitFor(() => expect(titles()).toEqual(['The Remains of the Day', 'Project Hail Mary']))
    expect(within(card('The Remains of the Day')).getByText('Added by you')).toBeInTheDocument()
    expect(within(card('The Remains of the Day')).getByText('New')).toBeInTheDocument()
    expect(screen.queryByRole('form')).not.toBeInTheDocument()
    expect(count()).toBe('2 books')
    await waitFor(() => expect(getAvailability).toHaveBeenLastCalledWith(['w1', 'w2']))
    // seen now, so it is not New again on the next visit
    await waitFor(() => expect(JSON.parse(localStorage.getItem('seen:toread')!)).toContain('e2'))
  })

  it('does not duplicate a book that was already on the list', async () => {
    load({ saved: [hailMary, remains] })
    vi.mocked(addToRead).mockResolvedValueOnce({ ...remains, created: false })
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Add a book' }))
    await userEvent.type(screen.getByLabelText('Title'), 'The Remains of the Day')
    await userEvent.type(screen.getByLabelText('Author'), 'Kazuo Ishiguro')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))

    await waitFor(() => expect(screen.queryByRole('form')).not.toBeInTheDocument())
    expect(titles()).toEqual(['Project Hail Mary', 'The Remains of the Day'])
    expect(count()).toBe('2 books')
  })

  it('shows the 422 message inline and keeps the form open', async () => {
    load({ saved: [hailMary] })
    vi.mocked(addToRead).mockRejectedValueOnce(
      new ApiError(422, "We couldn't find that book. Check the title and author."),
    )
    renderView()
    await screen.findByText('Project Hail Mary')
    await userEvent.click(screen.getByRole('button', { name: 'Add a book' }))
    await userEvent.type(screen.getByLabelText('Title'), 'No Such Book')
    await userEvent.type(screen.getByLabelText('Author'), 'Nobody')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))

    expect(await screen.findByRole('alert')).toHaveTextContent("We couldn't find that book. Check the title and author.")
    expect(screen.getByRole('form', { name: /add a book/i })).toBeInTheDocument()
    expect(titles()).toEqual(['Project Hail Mary'])
  })
})
