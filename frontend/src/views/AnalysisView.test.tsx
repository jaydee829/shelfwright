import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Analysis } from '../api/client'

vi.mock('../api/client', () => ({ getAnalysis: vi.fn() }))

vi.mock('@isoterik/react-word-cloud', () => ({
  useWordCloud: () => ({ computedWords: [], isLoading: false }),
}))

import { getAnalysis } from '../api/client'
import AnalysisView from './AnalysisView'

const base: Analysis = {
  snapshot: {
    total_read: 12, read_this_year: 4, average_rating: 4.2, distinct_authors: 9,
    formats: [{ name: 'Audiobook', count: 10 }, { name: 'Ebook', count: 2 }],
  },
  genres: [{ name: 'Sci-Fi', count: 6 }],
  moods: [{ name: 'Epic', count: 5 }],
  top_tropes: [{ name: 'Chosen One', count: 3, weight: 1 }, { name: 'Heist', count: 5, weight: 0.917 }],
  signature_min_books: 3,
  authors: [{ name: 'Herbert', count: 2 }],
  narrators: [{ name: 'Vance', count: 4 }],
  style_radar: {
    pace: 0.7, density: 0.4, depth: 0.6, inner_focus: 0.5,
    humor: 0.2, warmth: 0.7, lexicon: 0.5, world_building: 0.8,
  },
  style_cloud: [{ name: 'Atmospheric', count: 7 }, { name: 'Lyrical', count: 3 }],
}

describe('AnalysisView', () => {
  // Block body on purpose: an expression body would RETURN the mock, and vitest runs a
  // function returned from beforeEach as teardown — one phantom getAnalysis() call per test.
  beforeEach(() => {
    vi.mocked(getAnalysis).mockResolvedValue(base)
  })
  afterEach(() => vi.clearAllMocks())

  it('renders the snapshot, tropes, style, and people in one scroll', async () => {
    render(<AnalysisView />)
    expect(await screen.findByText('12')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: /chosen one/i })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: /atmospheric/i })).toBeInTheDocument()
    expect(screen.getByText('Vance')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: /shape of your reading/i })).toBeInTheDocument()
  })

  it('ends the page with one line naming the sources of the book data, after every section', async () => {
    const { container } = render(<AnalysisView />)
    expect(await screen.findByText('12')).toBeInTheDocument()
    // Hardcover's API terms allow its aggregate data on a public site only "if it's mentioned to be
    // Hardcover data" (ADR-131); the other two are the catalog's other sources a reader sees.
    const sources = [
      { name: 'Hardcover', href: 'https://hardcover.app' },
      { name: 'Google Books', href: 'https://books.google.com' },
      { name: 'Open Library', href: 'https://openlibrary.org' },
    ]
    const line = screen.getByText(/book details, genres and moods come in part from/i)
    expect(container.querySelector('.analysis')?.lastElementChild).toBe(line)
    for (const { name, href } of sources) {
      const link = within(line).getByRole('link', { name })
      expect(link).toHaveAttribute('href', href)
      expect(link).toHaveAttribute('target', '_blank')
      expect(link.getAttribute('rel')?.split(' ').sort()).toEqual(['noopener', 'noreferrer'])
    }
    // the page's own links are the line's alone: nothing else on it became a link
    expect(screen.getAllByRole('link')).toHaveLength(sources.length)
  })

  it('says the signature tropes are the most distinctive, on at least the minimum of books (GH #257)', async () => {
    vi.mocked(getAnalysis).mockResolvedValueOnce({ ...base, signature_min_books: 10 })
    render(<AnalysisView />)
    const cloud = await screen.findByRole('img', { name: /chosen one/i })
    expect(cloud.getAttribute('aria-label')).toBe(
      'Word cloud of 2 tropes. Most distinctive: Chosen One, on 3 of your books; Heist, on 5 of your books.',
    )
    const caption = screen.getByText(/set your reading apart from the catalog/i)
    expect(caption).toHaveTextContent(/each on at least 10 of your books/i)
    expect(caption).toHaveTextContent(/weighted by your ratings where you gave them/i)
    // The style cloud still counts.
    expect(screen.getByRole('img', { name: /atmospheric/i }).getAttribute('aria-label')).toMatch(/most frequent/i)
  })

  it('does not speak of ratings to a reader who gave none', async () => {
    vi.mocked(getAnalysis).mockResolvedValueOnce({ ...base, snapshot: { ...base.snapshot, average_rating: null } })
    render(<AnalysisView />)
    const caption = await screen.findByText(/set your reading apart from the catalog/i)
    expect(caption).not.toHaveTextContent(/rating/i)
    expect(caption).toHaveTextContent(/each on at least 3 of your books/i)
  })

  it('says why there are no signature tropes when none is on enough books', async () => {
    vi.mocked(getAnalysis).mockResolvedValueOnce({ ...base, top_tropes: [], signature_min_books: 3 })
    render(<AnalysisView />)
    expect(await screen.findByText(/no trope is on 3 or more of your books yet/i)).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: /most distinctive/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/set your reading apart/i)).not.toBeInTheDocument()
    expect(screen.getByText('Vance')).toBeInTheDocument()
  })

  it('shows no trope note to a reader with no books', async () => {
    vi.mocked(getAnalysis).mockResolvedValueOnce({
      ...base,
      snapshot: { ...base.snapshot, total_read: 0 },
      top_tropes: [],
      signature_min_books: 3,
    })
    render(<AnalysisView />)
    expect(await screen.findByText('Vance')).toBeInTheDocument()
    expect(screen.queryByText(/no trope is on/i)).not.toBeInTheDocument()
    expect(screen.getAllByText('No data yet.').length).toBeGreaterThan(0)
  })

  it('names the floor of three books when the server does not send a minimum', async () => {
    vi.mocked(getAnalysis).mockResolvedValueOnce({ ...base, signature_min_books: undefined })
    render(<AnalysisView />)
    expect(await screen.findByText(/set your reading apart/i)).toHaveTextContent(/at least 3 of your books/i)
  })

  it('overlays the reader’s top authors from the payload on the style radar', async () => {
    const scores = { ...base.style_radar!, pace: 0.1 }
    vi.mocked(getAnalysis).mockResolvedValueOnce({
      ...base,
      author_radars: {
        min_tagged_works: 3,
        authors: [{ author_id: 'a1', author: 'Herbert', work_count: 4, tagged_work_count: 4, enough_data: true, scores }],
      },
    })
    render(<AnalysisView />)
    expect(await screen.findByRole('checkbox', { name: /herbert/i })).toBeChecked()
    expect(screen.getByRole('img', { name: /shape of your reading/i }).getAttribute('aria-label')).toMatch(
      /herbert: pace 10%/i,
    )
  })

  it('degrades gracefully when style fields are absent', async () => {
    vi.mocked(getAnalysis).mockResolvedValueOnce({ ...base, style_radar: undefined, style_cloud: undefined })
    render(<AnalysisView />)
    expect(await screen.findByText('12')).toBeInTheDocument()
    expect(screen.getByText(/gathering your style/i)).toBeInTheDocument()
  })

  it('replaces the spinner with a retryable error when the load fails, and recovers on retry', async () => {
    // Two rejections: the first is absorbed by the automatic retry.
    vi.mocked(getAnalysis).mockRejectedValueOnce(new TypeError('offline')).mockRejectedValueOnce(new TypeError('offline'))
    render(<AnalysisView />)
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't load your analysis/i)
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()
    expect(getAnalysis).toHaveBeenCalledTimes(2)

    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('12')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(getAnalysis).toHaveBeenCalledTimes(3)
  })
})
