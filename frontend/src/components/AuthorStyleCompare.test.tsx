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

  it('explains an author whose tagged books do not cover every spoke', async () => {
    const gaps = author('Gappy Author', 4, null, 4)
    render(<AuthorStyleCompare radar={reader} authorStyles={{ min_tagged_works: 3, authors: [gaps] }} />)

    await userEvent.click(screen.getByRole('checkbox', { name: /gappy author/i }))

    expect(screen.getByText(/don't cover every spoke/i)).toBeInTheDocument()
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
