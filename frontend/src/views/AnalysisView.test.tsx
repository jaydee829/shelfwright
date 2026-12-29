import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Analysis } from '../api/client'

vi.mock('../api/client', () => ({ getAnalysis: vi.fn() }))

vi.mock('@isoterik/react-word-cloud', () => ({
  useWordCloud: () => ({ computedWords: [], isLoading: false }),
}))

import { getAnalysis } from '../api/client'
import { CREDITED_SOURCES, expectDataCredit } from '../test/dataCredit'
import AnalysisView from './AnalysisView'

const base: Analysis = {
  snapshot: {
    total_read: 12, read_this_year: 4, average_rating: 4.2, distinct_authors: 9,
    formats: [{ name: 'Audiobook', count: 10 }, { name: 'Ebook', count: 2 }],
  },
  genres: [{ name: 'Sci-Fi', count: 6 }],
  moods: [{ name: 'Epic', count: 5 }],
  top_tropes: [{ name: 'Chosen One', count: 3 }],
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
    const line = expectDataCredit()
    expect(container.querySelector('.analysis')?.lastElementChild).toBe(line)
    // the page's own links are the line's alone: nothing else on it became a link
    expect(screen.getAllByRole('link')).toHaveLength(CREDITED_SOURCES.length)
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
