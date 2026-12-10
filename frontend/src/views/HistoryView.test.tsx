import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router'
import HistoryView from './HistoryView'
import * as client from '../api/client'

// The auto-mock of '../api/client' imports the real module to derive its shape,
// which transitively loads firebase (getAuth throws without env keys under test).
vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client')

function item(id: string, title: string): client.HistoryItem {
  return { id, title, authors: ['A. Uthor'], date_completed: '2024-01-01', rating: 4, format: 'ebook' }
}

const renderView = () => render(<HistoryView />, { wrapper: MemoryRouter })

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
    expect(screen.getByRole('button', { name: /^edit$/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^delete$/i })).toBeInTheDocument()
  })

  it('confirms then deletes the row', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    vi.mocked(client.deleteHistory).mockResolvedValueOnce()
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    await userEvent.click(screen.getByRole('button', { name: /^delete$/i }))
    await userEvent.click(screen.getByRole('button', { name: /delete entry/i }))
    expect(client.deleteHistory).toHaveBeenCalledWith('a0')
    await waitFor(() => expect(screen.queryByText('Jhereg')).not.toBeInTheDocument())
  })

  it('shows an error and keeps the row when delete fails', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    vi.mocked(client.deleteHistory).mockRejectedValueOnce(new Error('boom'))
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    await userEvent.click(screen.getByRole('button', { name: /^delete$/i }))
    await userEvent.click(screen.getByRole('button', { name: /delete entry/i }))
    expect(await screen.findByText(/couldn't delete that entry/i)).toBeInTheDocument()
    expect(screen.getByText('Jhereg')).toBeInTheDocument()  // row stays
  })

  it('cancel in the confirm dialog keeps the row', async () => {
    vi.mocked(client.getHistory).mockResolvedValueOnce([item('a0', 'Jhereg')])
    renderView()
    await screen.findByText('Jhereg')
    await userEvent.click(screen.getByRole('button', { name: /actions for Jhereg/i }))
    await userEvent.click(screen.getByRole('button', { name: /^delete$/i }))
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
})
