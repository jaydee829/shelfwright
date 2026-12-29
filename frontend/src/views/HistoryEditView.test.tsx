import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { useEffect } from 'react'
import { Route, Routes } from 'react-router'
import { ApiError, type HistoryItem } from '../api/client'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  updateHistory: vi.fn(),
  deleteHistory: vi.fn(),
  getHistory: vi.fn(),
}))
import * as client from '../api/client'
import { deferred } from '../test/deferred'
import { seriesDrawn } from '../test/seriesDrawn'
import { withRatings } from '../test/withRatings'
import { useRatings } from '../lib/useRatings'
import type { RatingStore } from '../lib/ratingStore'
import HistoryEditView from './HistoryEditView'

const row: HistoryItem = {
  id: 'h1', title: 'Jhereg', authors: ['Steven Brust'], date_completed: '2019-03-14',
  rating: 4, format: 'ebook', notes: 'fun', genre: 'Fantasy', tropes: ['Antihero'],
}

function renderAt(state: HistoryItem | null) {
  return render(
    <>
      <Store />
      <Routes>
        <Route path="/history/:id/edit" element={<HistoryEditView />} />
        <Route path="/history" element={<div>history-list</div>} />
      </Routes>
    </>,
    { wrapper: withRatings([{ pathname: '/history/h1/edit', state }]) },
  )
}

/** The ratings the app shell holds, for a test to act as the History page did before. */
let store: RatingStore
function Store() {
  const ratings = useRatings()
  useEffect(() => {
    store = ratings.store
  }, [ratings])
  return null
}
const save = () => userEvent.click(screen.getByRole('button', { name: /save changes/i }))

describe('HistoryEditView', () => {
  it('prefills from router state and saves edits', async () => {
    vi.mocked(client.updateHistory).mockResolvedValueOnce({ ...row, rating: 5 })
    renderAt(row)
    expect(screen.getByDisplayValue('2019-03-14')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /save changes/i }))
    await waitFor(() =>
      expect(client.updateHistory).toHaveBeenCalledWith('h1', expect.objectContaining({ date_completed: '2019-03-14' })),
    )
    expect(await screen.findByText('history-list')).toBeInTheDocument()
  })

  it('shows the series, and sends the server neither it nor the title', async () => {
    vi.mocked(client.updateHistory).mockClear().mockResolvedValueOnce(row)
    const { container } = renderAt({ ...row, series: [{ name: 'Vlad Taltos', number: '1' }] })
    expect(seriesDrawn(container)).toBe('Vlad Taltos #1')
    await save()
    const [, body] = vi.mocked(client.updateHistory).mock.calls[0]
    expect(Object.keys(body).sort()).toEqual(['date_completed', 'notes', 'rating'])
  })

  it('leaves no gap for a book in no series, or opened from a page loaded before there were any', () => {
    const { container } = renderAt(row)
    expect(seriesDrawn(container)).toBeNull()
  })

  it.each([
    ['a different star', '2 stars', 2],
    ['the chosen star again: no rating', '4 stars', null],
  ])('saves the rating with the rest of the form: %s', async (_name, star, rating) => {
    vi.mocked(client.updateHistory).mockClear().mockResolvedValueOnce(row)
    renderAt(row)
    expect(screen.getByRole('radio', { name: '4 stars' })).toHaveAttribute('aria-checked', 'true')
    await userEvent.click(screen.getByRole('radio', { name: star }))
    // Unlike the stars in the list, these wait for the form to be saved.
    expect(client.updateHistory).not.toHaveBeenCalled()
    await save()
    expect(client.updateHistory).toHaveBeenCalledExactlyOnceWith('h1', { rating, date_completed: '2019-03-14', notes: 'fun' })
  })

  it('waits for a rating still on its way from the list, so that the older one cannot land last', async () => {
    const onItsWay = deferred<HistoryItem>()
    vi.mocked(client.updateHistory).mockClear().mockReturnValueOnce(onItsWay.promise).mockResolvedValueOnce(row)
    renderAt({ ...row, rating: 5 })
    act(() => store.rate(row, 5))
    await userEvent.click(screen.getByRole('radio', { name: '1 star' }))
    await save()
    expect(client.updateHistory).toHaveBeenCalledTimes(1)
    await act(async () => onItsWay.resolve(row))
    await screen.findByText('history-list')
    expect(vi.mocked(client.updateHistory).mock.calls.map(([, body]) => body.rating)).toEqual([5, 1])
    // The list must show what was saved here, not the 5 it remembers.
    expect(store.get('h1')).toBeUndefined()
  })

  it('leaves alone a rating given in the list after the form was sent', async () => {
    const form = deferred<HistoryItem>()
    vi.mocked(client.updateHistory).mockClear().mockReturnValueOnce(form.promise)
    renderAt({ ...row, rating: 2 })
    await save()
    // The reader has gone back to the list meanwhile, and rated the book there: that save fails.
    vi.mocked(client.updateHistory).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(async () => store.rate({ ...row, rating: 2 }, 5))
    await act(async () => form.resolve(row))
    expect(store.get('h1')).toMatchObject({ value: 5, status: 'failed' })
    expect(store.unsaved()).toHaveLength(1)
  })

  it('settles a rating that had failed in the list', async () => {
    vi.mocked(client.updateHistory).mockClear().mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderAt({ ...row, rating: 5 })
    await act(async () => store.rate(row, 5))
    expect(store.unsaved()).toHaveLength(1)
    vi.mocked(client.updateHistory).mockResolvedValueOnce(row)
    await save()
    await screen.findByText('history-list')
    expect(store.unsaved()).toEqual([])
  })

  it('redirects to history when opened with no router state', () => {
    renderAt(null)
    expect(screen.getByText('history-list')).toBeInTheDocument()
  })

  it('renders the format select prefilled with the current format', () => {
    renderAt(row)
    expect(screen.getByLabelText(/format/i)).toHaveValue('ebook')
  })

  it('sends format only when the user changes it', async () => {
    vi.mocked(client.updateHistory).mockResolvedValueOnce({ ...row, format: 'audiobook' })
    renderAt(row)
    await userEvent.selectOptions(screen.getByLabelText(/format/i), 'audiobook')
    await userEvent.click(screen.getByRole('button', { name: /save changes/i }))
    await waitFor(() =>
      expect(client.updateHistory).toHaveBeenCalledWith('h1', expect.objectContaining({ format: 'audiobook' })),
    )
  })

  it('omits format from the payload when unchanged', async () => {
    vi.mocked(client.updateHistory).mockResolvedValueOnce({ ...row })
    renderAt(row)
    await userEvent.click(screen.getByRole('button', { name: /save changes/i }))
    await waitFor(() =>
      expect(client.updateHistory).toHaveBeenCalledWith(
        'h1',
        expect.not.objectContaining({ format: expect.anything() }),
      ),
    )
  })

  it('shows the server message on a 409 collision', async () => {
    // ...Once variant (vitest pitfall memory): a persistent mockRejectedValue leaks
    // an unhandled rejection into later tests.
    vi.mocked(client.updateHistory).mockRejectedValueOnce(
      new ApiError(409, 'You already logged this book as audiobook on 2019-03-14.'),
    )
    renderAt(row)
    await userEvent.selectOptions(screen.getByLabelText(/format/i), 'audiobook')
    await userEvent.click(screen.getByRole('button', { name: /save changes/i }))
    expect(
      await screen.findByText('You already logged this book as audiobook on 2019-03-14.'),
    ).toBeInTheDocument()
  })

  it('falls back to the generic message on non-409 failures', async () => {
    vi.mocked(client.updateHistory).mockRejectedValueOnce(new Error('network'))
    renderAt(row)
    await userEvent.click(screen.getByRole('button', { name: /save changes/i }))
    expect(await screen.findByText(/couldn't save those changes/i)).toBeInTheDocument()
  })
})
