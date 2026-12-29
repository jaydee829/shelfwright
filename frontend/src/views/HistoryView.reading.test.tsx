import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getHistory: vi.fn(),
  getRatingCounts: vi.fn(),
  getToRead: vi.fn(),
  finishToRead: vi.fn(),
  deleteHistory: vi.fn(),
}))

import { ApiError, finishToRead, getHistory, getToRead, type HistoryItem, type ToReadEntry } from '../api/client'
import { localDate, todayLocal } from '../lib/bookFormat'
import { seriesDrawn } from '../test/seriesDrawn'
import { toReadEntry } from '../test/toReadFixtures'
import { withRatings } from '../test/withRatings'
import HistoryView from './HistoryView'

const fifth = toReadEntry({
  id: 'e4', work_id: 'w4', title: 'The Fifth Season', authors: ['N. K. Jemisin'], genres: ['fantasy'],
  state: 'reading', format: 'audiobook', started_at: '2026-12-02T09:00:00+00:00',
  tropes: ['Braided timelines', 'Broken world', 'Second person', 'Found family'],
})
const read = (id: string, title: string, date: string): HistoryItem => ({
  id, title, authors: ['A. Uthor'], date_completed: date, rating: 4, format: 'ebook', genre: 'fantasy', tropes: ['quest'],
})

const renderView = () => render(<HistoryView />, { wrapper: withRatings() })
const titles = () => Array.from(document.querySelectorAll('.history-title')).map((n) => n.textContent)
const row = (title: string) => screen.getByText(title).closest('li') as HTMLElement

function load(history: HistoryItem[], reading: ToReadEntry[]) {
  vi.mocked(getHistory).mockResolvedValueOnce(history)
  vi.mocked(getToRead).mockResolvedValueOnce({ reading, saved: [] })
}

afterEach(() => vi.clearAllMocks())

describe('HistoryView — in-progress books', () => {
  it('lists books being read first, tagged In progress, with format, start date and chips', async () => {
    load([read('h1', 'Piranesi', '2026-11-28')], [fifth])
    renderView()
    await screen.findByText('Piranesi')

    expect(titles()).toEqual(['The Fifth Season', 'Piranesi'])
    const inProgress = within(row('The Fifth Season'))
    expect(inProgress.getByText('In progress')).toBeInTheDocument()
    expect(inProgress.getByText('Audiobook')).toBeInTheDocument()
    // the reader's calendar date, not the UTC one
    expect(inProgress.getByText(`Started ${localDate('2026-12-02T09:00:00+00:00')}`)).toBeInTheDocument()
    expect(inProgress.getByText('fantasy')).toHaveClass('history-genre')
    // three tropes, like every other history row
    expect(Array.from(row('The Fifth Season').querySelectorAll('.chip:not(.history-genre)')).map((c) => c.textContent)).toEqual([
      'Braided timelines', 'Broken world', 'Second person',
    ])
    expect(inProgress.getByRole('button', { name: 'Finished The Fifth Season' })).toBeInTheDocument()
    // an in-progress book is not a history entry: no edit/delete menu
    expect(inProgress.queryByRole('button', { name: /actions for/i })).not.toBeInTheDocument()
    expect(within(row('Piranesi')).queryByText('In progress')).not.toBeInTheDocument()
  })

  it('shows the series of a book being read, and still does once it is finished', async () => {
    const inSeries = { ...fifth, series: [{ name: 'The Broken Earth', number: '1' }] }
    load([read('h1', 'Piranesi', '2026-11-28')], [inSeries])
    vi.mocked(finishToRead).mockResolvedValueOnce({
      entry: { ...inSeries, state: 'finished' }, history_id: 'h9', read_number: 1, already_logged: false,
    })
    renderView()
    await screen.findByText('Piranesi')
    expect(seriesDrawn(row('The Fifth Season'))).toBe('The Broken Earth #1')
    expect(seriesDrawn(row('Piranesi'))).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: 'Finished The Fifth Season' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save to History' }))
    await waitFor(() => expect(screen.queryByText('In progress')).not.toBeInTheDocument())
    expect(seriesDrawn(row('The Fifth Season'))).toBe('The Broken Earth #1')
  })

  it('shows the list, not the empty-shelf panel, when the only thing on it is being read', async () => {
    load([], [fifth])
    renderView()
    expect(await screen.findByText('The Fifth Season')).toBeInTheDocument()
    expect(screen.queryByText(/your shelf is empty/i)).not.toBeInTheDocument()
  })

  it('still loads the reading log when the To Read call fails', async () => {
    vi.mocked(getHistory).mockResolvedValueOnce([read('h1', 'Piranesi', '2026-11-28')])
    vi.mocked(getToRead).mockRejectedValueOnce(new ApiError(500, '/to-read → 500'))
    renderView()
    expect(await screen.findByText('Piranesi')).toBeInTheDocument()
    expect(screen.queryByText('In progress')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('Finished opens the shared finish step with today’s date and no format field', async () => {
    load([], [fifth])
    renderView()
    await userEvent.click(await screen.findByRole('button', { name: 'Finished The Fifth Season' }))
    expect(screen.getByLabelText('Finished on')).toHaveValue(todayLocal())
    expect(screen.queryByRole('group', { name: 'Format' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: 'Finished The Fifth Season' })).toBeInTheDocument()
    expect(finishToRead).not.toHaveBeenCalled()
  })

  it('asks for the format when the in-progress book has none', async () => {
    load([], [{ ...fifth, format: null }])
    renderView()
    await userEvent.click(await screen.findByRole('button', { name: 'Finished The Fifth Season' }))
    expect(screen.getByRole('group', { name: 'Format' })).toBeInTheDocument()
  })

  it('saving turns the in-progress row into a history row, in date order', async () => {
    load([read('h1', 'Piranesi', '2026-11-28')], [fifth])
    vi.mocked(finishToRead).mockResolvedValueOnce({
      entry: { ...fifth, state: 'finished' }, history_id: 'h9', read_number: 1, already_logged: false,
    })
    renderView()
    await userEvent.click(await screen.findByRole('button', { name: 'Finished The Fifth Season' }))
    await userEvent.click(within(row('The Fifth Season')).getByRole('radio', { name: '5 stars' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save to History' }))

    expect(finishToRead).toHaveBeenCalledExactlyOnceWith('e4', { date_completed: todayLocal(), rating: 5 })
    await waitFor(() => expect(screen.queryByText('In progress')).not.toBeInTheDocument())
    expect(titles()).toEqual(['The Fifth Season', 'Piranesi'])
    const finished = within(row('The Fifth Season'))
    expect(finished.getByRole('radio', { name: '5 stars' })).toHaveAttribute('aria-checked', 'true')
    expect(finished.getByText('audiobook')).toBeInTheDocument()
    expect(finished.getByText(todayLocal())).toBeInTheDocument()
    // it is a real history entry now: it has the edit/delete menu
    expect(finished.getByRole('button', { name: 'Actions for The Fifth Season' })).toBeInTheDocument()
  })

  it('an already-logged read just clears the in-progress row, adding no duplicate', async () => {
    load([read('h1', 'The Fifth Season', todayLocal())], [fifth])
    vi.mocked(finishToRead).mockResolvedValueOnce({
      entry: { ...fifth, state: 'finished' }, history_id: 'h1', read_number: 1, already_logged: true,
    })
    renderView()
    await userEvent.click(await screen.findByRole('button', { name: 'Finished The Fifth Season' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save to History' }))
    await waitFor(() => expect(screen.queryByText('In progress')).not.toBeInTheDocument())
    expect(titles()).toEqual(['The Fifth Season'])
  })

  it('does not insert a row older than everything loaded while more pages remain', async () => {
    // Pages are fetched by offset: a row that belongs beyond the loaded window must wait
    // for "Load more", or the next page would skip one.
    const page = Array.from({ length: 50 }, (_, i) => read(`a${i}`, `Book ${i}`, '2026-06-01'))
    load(page, [fifth])
    vi.mocked(finishToRead).mockResolvedValueOnce({
      entry: { ...fifth, state: 'finished' }, history_id: 'h9', read_number: 1, already_logged: false,
    })
    renderView()
    // fireEvent and text/label queries on purpose: with 50 rows on screen, userEvent and role
    // queries are slow enough to threaten the test timeout on a loaded CI runner.
    fireEvent.click(await screen.findByLabelText('Finished The Fifth Season'))
    fireEvent.change(screen.getByLabelText('Finished on'), { target: { value: '2020-01-01' } })
    fireEvent.click(screen.getByText('Save to History'))

    await waitFor(() => expect(screen.queryByText('In progress')).not.toBeInTheDocument())
    expect(finishToRead).toHaveBeenCalledWith('e4', { date_completed: '2020-01-01', rating: null })
    expect(titles()).toHaveLength(50)
    expect(titles()).not.toContain('The Fifth Season')
  })

  it('drops rows it already shows when a page arrives shifted by a finish', async () => {
    // "Load more" was answered after the server had added the finished book's row: every
    // row moved down one, so the page starts with a row already on screen.
    const first = Array.from({ length: 50 }, (_, i) => read(`a${i}`, `Book ${i}`, '2026-06-01'))
    load(first, [])
    vi.mocked(getHistory).mockResolvedValueOnce([first[49], read('b0', 'Older Book', '2026-01-01')])
    renderView()
    await screen.findByText('Book 0')

    fireEvent.click(screen.getByText('Load more'))

    await screen.findByText('Older Book')
    expect(titles()).toHaveLength(51)
    expect(titles().filter((t) => t === 'Book 49')).toHaveLength(1)
  })

  it('a failed save keeps the in-progress row and the open step, with the server’s sentence', async () => {
    load([], [fifth])
    vi.mocked(finishToRead).mockRejectedValueOnce(new ApiError(409, 'That book has moved since this page loaded.'))
    renderView()
    await userEvent.click(await screen.findByRole('button', { name: 'Finished The Fifth Season' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save to History' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('That book has moved since this page loaded.')
    expect(screen.getByText('In progress')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save to History' })).toBeEnabled()
  })
})
