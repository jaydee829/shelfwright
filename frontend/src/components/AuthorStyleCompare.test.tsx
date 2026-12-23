import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { AuthorStyle, AuthorStyles, StyleRadar } from '../api/client'
import AuthorStyleCompare from './AuthorStyleCompare'

const reader: StyleRadar = {
  pace: 0.7, density: 0.4, depth: 0.6, inner_focus: 0.5,
  humor: 0.2, warmth: 0.7, lexicon: 0.5, world_building: 0.8,
}

function author(name: string, works: number, scores: StyleRadar | null, tagged = works): AuthorStyle {
  return {
    author_id: `id-${name}`, author: name, work_count: works, tagged_work_count: tagged,
    enough_data: scores !== null, scores,
  }
}

const sanderson = author('Brandon Sanderson', 9, { ...reader, pace: 0.9, world_building: 1 })
const fewTags = author('Susanna Clarke', 6, null, 1)
const leGuin = author('Ursula K. Le Guin', 5, { ...reader, pace: 0.2, inner_focus: 0.9 })
const jemisin = author('N. K. Jemisin', 4, { ...reader, depth: 0.95 })
const butcher = author('Jim Butcher', 3, { ...reader, humor: 0.7 })

const styles: AuthorStyles = { min_tagged_works: 3, authors: [sanderson, fewTags, leGuin, jemisin, butcher] }

const chart = () => screen.getByRole('img', { name: /style radar/i })
const legend = () => screen.getByRole('list', { name: /legend/i })
const picker = () => screen.getByRole('group', { name: /compare with your top authors/i })

describe('AuthorStyleCompare', () => {
  it('defaults to the top two authors with enough style data, skipping one without', () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)

    const boxes = within(picker()).getAllByRole('checkbox')
    expect(boxes).toHaveLength(5)
    expect(screen.getByRole('checkbox', { name: /brandon sanderson/i })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /ursula k\. le guin/i })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /susanna clarke/i })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: /jemisin/i })).not.toBeChecked()
  })

  it('draws the reader and each selected author as a named series in one shared legend', () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)

    const label = chart().getAttribute('aria-label') ?? ''
    expect(label).toMatch(/your reading: pace 70%/i)
    expect(label).toMatch(/brandon sanderson: pace 90%/i)
    expect(label).toMatch(/ursula k\. le guin: pace 20%/i)
    expect(label).not.toMatch(/jemisin/i)

    const toggles = within(legend()).getAllByRole('button')
    expect(toggles.map((b) => b.textContent)).toEqual([
      expect.stringMatching(/your reading/i),
      expect.stringMatching(/brandon sanderson/i),
      expect.stringMatching(/ursula k\. le guin/i),
    ])
    toggles.forEach((b) => expect(b).toHaveAttribute('aria-pressed', 'true'))
  })

  it('adds a third author when picked and allows no more than three', async () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)

    await userEvent.click(screen.getByRole('checkbox', { name: /jemisin/i }))

    expect(chart().getAttribute('aria-label')).toMatch(/n\. k\. jemisin: pace 70%/i)
    expect(within(legend()).getAllByRole('button')).toHaveLength(4)
    expect(screen.getByRole('checkbox', { name: /jim butcher/i })).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: /susanna clarke/i })).toBeDisabled()
    expect(screen.getByText(/up to 3/i)).toBeInTheDocument()
  })

  it('hides and shows one series from its legend toggle without dropping it from the legend', async () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)
    const toggle = within(legend()).getByRole('button', { name: /ursula k\. le guin/i })

    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(chart().getAttribute('aria-label')).not.toMatch(/le guin/i)
    expect(chart().getAttribute('aria-label')).toMatch(/brandon sanderson/i)

    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(chart().getAttribute('aria-label')).toMatch(/le guin/i)
  })

  it('can hide the reader’s own shape too', async () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)

    await userEvent.click(within(legend()).getByRole('button', { name: /your reading/i }))

    const label = chart().getAttribute('aria-label') ?? ''
    expect(label).not.toMatch(/your reading:/i)
    expect(label).toMatch(/brandon sanderson/i)
  })

  it('explains, instead of drawing, an author without enough style data', async () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)

    await userEvent.click(screen.getByRole('checkbox', { name: /susanna clarke/i }))

    expect(screen.getByText(/only 1 of the 6 books you've read by susanna clarke has style tags/i)).toBeInTheDocument()
    expect(screen.getByText(/at least 3/i)).toBeInTheDocument()
    expect(chart().getAttribute('aria-label')).not.toMatch(/clarke/i)
    expect(within(legend()).queryByRole('button', { name: /clarke/i })).not.toBeInTheDocument()
  })

  it('explains an author whose tagged books do not cover every spoke (a server that sends no counts)', async () => {
    const gaps = author('Gappy Author', 4, null, 4)
    render(<AuthorStyleCompare radar={reader} authorStyles={{ min_tagged_works: 3, authors: [gaps] }} />)

    await userEvent.click(screen.getByRole('checkbox', { name: /gappy author/i }))

    expect(screen.getByText(/don't cover every spoke/i)).toBeInTheDocument()
  })

  // GH #267: three tagged books are not three books on every scale. An author is withheld
  // when one drawn spoke would rest on one or two books, and the note names that spoke.
  const full = { pace: 4, density: 4, depth: 4, inner_focus: 4, humor: 4, warmth: 4, lexicon: 4, world_building: 4 }

  it.each([
    ['one thin spoke', { warmth: 1 }, 'Warmth has only 1.'],
    ['two thin spokes, in chart order', { world_building: 2, warmth: 1 }, 'Warmth has only 1 and World-building has only 2.'],
    [
      'three, one with no book at all',
      { humor: 0, inner_focus: 2, warmth: 1 },
      'Inner focus has only 2, Humor has none and Warmth has only 1.',
    ],
  ])('names the spoke that rests on too few books: %s', async (_case, thin, ending) => {
    const thinAuthor: AuthorStyle = { ...author('Thin Spoke', 4, null, 4), axis_work_counts: { ...full, ...thin } }
    render(
      <AuthorStyleCompare
        radar={reader}
        authorStyles={{ min_tagged_works: 3, min_axis_works: 3, authors: [sanderson, thinAuthor] }}
      />,
    )

    expect(screen.getByRole('checkbox', { name: /thin spoke.*not enough style data/i })).not.toBeChecked()
    await userEvent.click(screen.getByRole('checkbox', { name: /thin spoke/i }))

    expect(screen.getByRole('status')).toHaveTextContent(
      'Not enough style data for Thin Spoke yet: each spoke of the chart needs at least 3 of your books by them ' +
        `tagged on its scale. ${ending}`,
    )
    expect(screen.queryByText(/don't cover every spoke/i)).not.toBeInTheDocument()
    // never drawn, in the chart or its legend, and the author with enough data is untouched
    expect(chart().getAttribute('aria-label')).not.toMatch(/thin spoke/i)
    expect(chart().getAttribute('aria-label')).toMatch(/brandon sanderson: pace 90%/i)
    expect(within(legend()).queryByRole('button', { name: /thin spoke/i })).not.toBeInTheDocument()
  })

  it('counts only the spokes the chart draws', async () => {
    // The reader's shape has no Humor or Lexicon, so the chart draws neither: a thin Humor
    // is not a reason, the thin Warmth is.
    const partial: StyleRadar = { ...reader, humor: null, lexicon: null }
    const thinAuthor: AuthorStyle = {
      ...author('Thin Spoke', 4, null, 4),
      axis_work_counts: { ...full, humor: 1, lexicon: 0, warmth: 2 },
    }
    render(
      <AuthorStyleCompare radar={partial} authorStyles={{ min_tagged_works: 3, min_axis_works: 3, authors: [thinAuthor] }} />,
    )

    await userEvent.click(screen.getByRole('checkbox', { name: /thin spoke/i }))

    expect(screen.getByRole('status')).toHaveTextContent(/tagged on its scale\. Warmth has only 2\.$/)
  })

  it('uses the book minimum for a spoke when the server names no spoke minimum', async () => {
    const thinAuthor: AuthorStyle = { ...author('Thin Spoke', 5, null, 5), axis_work_counts: { ...full, depth: 3 } }
    render(<AuthorStyleCompare radar={reader} authorStyles={{ min_tagged_works: 4, authors: [thinAuthor] }} />)

    await userEvent.click(screen.getByRole('checkbox', { name: /thin spoke/i }))

    expect(screen.getByRole('status')).toHaveTextContent(/needs at least 4 of your books by them tagged on its scale\. Depth has only 3\.$/)
  })

  it('still says too few tagged books first, when that is the reason', async () => {
    const fewAndThin: AuthorStyle = { ...fewTags, axis_work_counts: { ...full, warmth: 1 } }
    render(
      <AuthorStyleCompare radar={reader} authorStyles={{ min_tagged_works: 3, min_axis_works: 3, authors: [fewAndThin] }} />,
    )

    await userEvent.click(screen.getByRole('checkbox', { name: /susanna clarke/i }))

    expect(screen.getByRole('status')).toHaveTextContent(/only 1 of the 6 books you've read by susanna clarke has style tags/i)
  })

  it('marks an author without enough data in the picker', () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)
    expect(screen.getByRole('checkbox', { name: /susanna clarke.*not enough style data/i })).toBeInTheDocument()
  })

  it.each([
    ['no authors', { min_tagged_works: 3, authors: [] }],
    ['no author field (older server)', undefined],
  ])('shows the reader shape and an empty note when there are %s', (_case, authorStyles) => {
    render(<AuthorStyleCompare radar={reader} authorStyles={authorStyles} />)

    expect(chart().getAttribute('aria-label')).toMatch(/your reading: pace 70%/i)
    expect(screen.queryByRole('group', { name: /compare/i })).not.toBeInTheDocument()
    expect(screen.getByText(/read a few books by the same author/i)).toBeInTheDocument()
  })

  it('shows only the gathering message when the reader has no shape yet', () => {
    render(<AuthorStyleCompare radar={undefined} authorStyles={styles} />)

    expect(screen.getByText(/gathering your style/i)).toBeInTheDocument()
    expect(screen.queryByRole('group', { name: /compare/i })).not.toBeInTheDocument()
  })

  it('says what a shape means in plain words', () => {
    render(<AuthorStyleCompare radar={reader} authorStyles={styles} />)
    expect(screen.getByText(/centre is the low end of each scale/i)).toBeInTheDocument()
  })
})
