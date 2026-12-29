import { readFileSync } from 'node:fs'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  startReading: vi.fn(),
  putBackToRead: vi.fn(),
  removeToRead: vi.fn(),
  finishToRead: vi.fn(),
}))

import {
  ApiError,
  finishToRead,
  putBackToRead,
  removeToRead,
  startReading,
  type FinishResult,
  type ToReadEntry,
} from '../api/client'
import { todayLocal } from '../lib/bookFormat'
import { deferred } from '../test/deferred'
import { seriesDrawn } from '../test/seriesDrawn'
import { toReadEntry } from '../test/toReadFixtures'
import ToReadCard from './ToReadCard'

function renderCard(entry: ToReadEntry, props: { isNew?: boolean } = {}) {
  const handlers = { onChange: vi.fn(), onRemoved: vi.fn(), onFinished: vi.fn() }
  render(<ToReadCard entry={entry} {...props} {...handlers} />)
  return handlers
}

const reading = (overrides: Partial<ToReadEntry> = {}) =>
  toReadEntry({ state: 'reading', format: 'audiobook', started_at: '2026-12-02T09:00:00+00:00', ...overrides })
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const finishResult = (entry: ToReadEntry): FinishResult => ({
  entry: { ...entry, state: 'finished' },
  history_id: 'h1',
  read_number: 1,
  already_logged: false,
})

afterEach(() => vi.clearAllMocks())

describe('ToReadCard — what it shows', () => {
  it.each([
    ['chat', 'Saved from chat'],
    ['reader', 'Added by you'],
    ['import', 'Imported'],
  ] as const)('labels a %s entry "%s"', (source, label) => {
    renderCard(toReadEntry({ source }))
    expect(screen.getByText(label)).toBeInTheDocument()
  })

  it('shows title, authors, the reason and the genre icon', () => {
    renderCard(toReadEntry({ authors: ['Andy Weir', 'A. N. Other'] }))
    expect(screen.getByText('Project Hail Mary')).toBeInTheDocument()
    expect(screen.getByText('Andy Weir, A. N. Other')).toBeInTheDocument()
    expect(screen.getByText('The same joyful competence you asked for.')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Science Fiction' })).toBeInTheDocument()
  })

  it('shows the series between the author and the reason', () => {
    renderCard(toReadEntry({ series: [{ name: 'The Camel Club', number: '1-3' }] }))
    const card = screen.getByRole('article')
    expect(seriesDrawn(card)).toBe('The Camel Club #1-3')
    expect(Array.from(card.querySelector('.rec-head')!.children).map((c) => c.classList[0])).toEqual([
      'rec-title', 'rec-authors', 'series-line',
    ])
  })

  it.each([['in no series', []], ['from an older server', undefined]])('leaves no gap for a book %s', (_what, series) => {
    renderCard(toReadEntry({ series }))
    expect(seriesDrawn(screen.getByRole('article'))).toBeNull()
  })

  it('shows no reason line when the entry did not come from a pitch', () => {
    renderCard(toReadEntry({ source: 'reader', justification: null }))
    expect(document.querySelector('.rec-why')).toBeNull()
  })

  it('renders every trope in the order the server sent, marking those past three for the phone cut', () => {
    // deliberately not alphabetical and not by length: any client-side sort would reorder it
    const tropes = ['Zeppelins', 'Amnesia', 'Mentor', 'Betrayal', 'Clockwork']
    renderCard(toReadEntry({ tropes }))
    const chips = Array.from(document.querySelectorAll('.chip-row .chip'))
    expect(chips.map((c) => c.textContent)).toEqual(tropes)
    expect(chips.map((c) => c.classList.contains('chip--extra'))).toEqual([false, false, false, true, true])
    expect(document.querySelector('.chip--special')).toBeNull()
  })

  it('hides the chips past three under 768px in CSS, and only there', () => {
    const css = readFileSync('src/components/ToReadCard.css', 'utf8')
    expect(css).toMatch(/@media \(max-width: 767px\)\s*\{\s*\.chip-row \.chip--extra\s*\{\s*display:\s*none/)
  })

  it('says Enriching… while the book has no tropes yet', () => {
    renderCard(toReadEntry({ tropes: [] }))
    expect(screen.getByText('Enriching…')).toBeInTheDocument()
  })

  it.each([
    [{ last_read: '2020-03-01', rating: 4 }, 'Re-read · 2020 · ★★★★'],
    [{ last_read: '2020-03-01', rating: null }, 'Re-read · 2020'],
    [{ last_read: null, rating: null }, 'Re-read'],
  ])('badges a re-read %j as "%s"', (read, text) => {
    renderCard(toReadEntry({ read_status: 'reread', ...read }))
    expect(document.querySelector('.rec-badge.reread')).toHaveTextContent(text)
  })

  it('shows the New marker only when told the entry is new', () => {
    renderCard(toReadEntry(), { isNew: true })
    expect(screen.getByText('New')).toBeInTheDocument()
  })

  it('a saved card offers Start reading, I read this and Remove — and no In progress tag', () => {
    renderCard(toReadEntry())
    expect(button('Start reading')).toBeInTheDocument()
    expect(button('✓ I read this')).toBeInTheDocument()
    expect(button('Remove Project Hail Mary')).toBeInTheDocument()
    expect(screen.queryByText('In progress')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Finished' })).not.toBeInTheDocument()
    expect(screen.queryByText('New')).not.toBeInTheDocument()
  })

  it('a reading card is tagged In progress with its format and offers Finished, Put back and Remove', () => {
    renderCard(reading())
    expect(screen.getByText('In progress')).toBeInTheDocument()
    expect(screen.getByText('Audiobook · Saved from chat')).toBeInTheDocument()
    expect(button('Finished')).toBeInTheDocument()
    expect(button('Put back')).toBeInTheDocument()
    expect(button('Remove Project Hail Mary')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Start reading' })).not.toBeInTheDocument()
  })

  it('a reading card with no format (imported) shows the provenance alone', () => {
    renderCard(reading({ format: null, source: 'import' }))
    expect(document.querySelector('.prov')).toHaveTextContent(/^Imported$/)
  })
})

describe('ToReadCard — why this rec (#68)', () => {
  const chips = () => Array.from(document.querySelectorAll('.chip-row .chip'))
  const special = () => chips().filter((c) => c.classList.contains('chip--special'))
  // as the server sends them: the highlighted tropes first
  const tropes = ['First contact', 'Hard science', 'Lone problem-solver', 'Unlikely friendship', 'Amnesia']

  it.each([
    ['loved', 'Because you loved The Martian'],
    ['read', 'Because you read The Martian'],
    ['saved', 'Because you saved The Martian'],
  ] as const)('words the line by the reader’s rating: %s → "%s"', (because_kind, text) => {
    renderCard(toReadEntry({ because_title: 'The Martian', because_kind }))
    const line = document.querySelector('.because')
    expect(line).toHaveTextContent(new RegExp(`^${text}$`))
    // the title is the emphasised part, not the whole line
    expect(line?.querySelector('em')).toHaveTextContent(/^The Martian$/)
    expect(document.querySelectorAll('.because')).toHaveLength(1)
  })

  it.each([
    ['a title with no kind (rated 1 or 2 stars)', { because_title: 'The Martian', because_kind: null }],
    ['a kind with no title', { because_title: null, because_kind: 'loved' }],
    ['an empty title', { because_title: '', because_kind: 'loved' }],
    ['a response from before the field existed', { because_title: 'The Martian', because_kind: undefined }],
  ] as const)('shows no line for %s', (_label, fields) => {
    renderCard(toReadEntry(fields as Partial<ToReadEntry>))
    expect(document.querySelector('.because')).toBeNull()
    expect(screen.queryByText(/Because you/)).not.toBeInTheDocument()
  })

  it('with both: highlights exactly the named chips, and they are the first chips', () => {
    renderCard(
      toReadEntry({
        tropes,
        because_tropes: ['First contact', 'Hard science'],
        because_title: 'The Martian',
        because_kind: 'loved',
      }),
    )
    expect(document.querySelector('.because')).toHaveTextContent('Because you loved The Martian')
    expect(chips().map((c) => c.textContent)).toEqual(tropes)
    expect(chips().map((c) => c.classList.contains('chip--special'))).toEqual([true, true, false, false, false])
    // the line sits above the chips inside the one why-block
    const block = document.querySelector('.why-block')!
    expect(Array.from(block.children).map((c) => c.className)).toEqual(['because', 'chip-row'])
  })

  it('with tropes only: chips highlighted, no line', () => {
    renderCard(toReadEntry({ tropes, because_tropes: ['First contact'] }))
    expect(special().map((c) => c.textContent)).toEqual(['First contact'])
    expect(document.querySelector('.because')).toBeNull()
  })

  it('with a title only: the line, and no highlighted chip', () => {
    renderCard(toReadEntry({ tropes, because_title: 'The Martian', because_kind: 'read' }))
    expect(document.querySelector('.because')).toHaveTextContent('Because you read The Martian')
    expect(special()).toHaveLength(0)
    expect(chips()).toHaveLength(5)
  })

  it('never hides a highlighted chip on a phone: three highlighted, then the cut', () => {
    renderCard(toReadEntry({ tropes, because_tropes: tropes.slice(0, 3) }))
    expect(chips().map((c) => [c.classList.contains('chip--special'), c.classList.contains('chip--extra')])).toEqual([
      [true, false],
      [true, false],
      [true, false],
      [false, true],
      [false, true],
    ])
  })

  it('four chips, one highlighted: the fourth is cut on a phone and the highlighted one is not', () => {
    renderCard(toReadEntry({ tropes: tropes.slice(0, 4), because_tropes: ['First contact'] }))
    expect(chips().map((c) => c.classList.contains('chip--extra'))).toEqual([false, false, false, true])
    expect(special().every((c) => !c.classList.contains('chip--extra'))).toBe(true)
  })

  it('highlights by exact name only: a name the server did not list is plain', () => {
    renderCard(toReadEntry({ tropes, because_tropes: ['first contact', 'Not on this card'] }))
    expect(special()).toHaveLength(0)
    expect(chips()).toHaveLength(5)
  })

  it('a book with no tropes yet still shows its line, with Enriching… and no empty chip row', () => {
    renderCard(toReadEntry({ tropes: [], because_title: 'The Martian', because_kind: 'loved' }))
    expect(document.querySelector('.because')).toHaveTextContent('Because you loved The Martian')
    expect(document.querySelector('.chip-row')).toBeNull()
    expect(screen.getByText('Enriching…')).toBeInTheDocument()
  })

  it.each([
    ['reader', { source: 'reader', justification: null }],
    ['import', { source: 'import', justification: null }],
    ['chat, pitched before this release', { source: 'chat' }],
    ['empty lists rather than nulls', { because_tropes: [], because_title: '', because_kind: null }],
  ] as const)('an entry with nothing to show (%s) renders exactly the card as it was', (_label, fields) => {
    const entry = toReadEntry(fields as Partial<ToReadEntry>)
    renderCard(entry)
    expect(document.querySelector('.because')).toBeNull()
    expect(document.querySelector('.chip--special')).toBeNull()
    // the whole why-block, element for element, as the card rendered before #68
    expect(document.querySelector('.why-block')!.outerHTML).toBe(
      '<div class="why-block"><div class="chip-row">' +
        '<span class="chip">Lone problem-solver</span>' +
        '<span class="chip">First contact</span>' +
        '<span class="chip">Unlikely friendship</span>' +
        '<span class="chip chip--extra">Hard science</span>' +
        '<span class="chip chip--extra">Amnesia</span>' +
        '</div></div>',
    )
  })

  it('clamps the line to two lines at every width, and never lets it widen the card', () => {
    const css = readFileSync('src/components/ToReadCard.css', 'utf8')
    const rule = css.match(/\.because\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(rule).toMatch(/overflow-wrap:\s*anywhere/)
    expect(rule).toMatch(/-webkit-line-clamp:\s*2/)
    expect(rule).toMatch(/[^-]line-clamp:\s*2/)
    expect(rule).toMatch(/display:\s*-webkit-box/)
    expect(rule).toMatch(/-webkit-box-orient:\s*vertical/)
    expect(rule).toMatch(/overflow:\s*hidden/)
    // at all widths: the clamp is not inside a media query
    expect(css).not.toMatch(/@media[^{]*\{[^}]*\.because\s*\{[^}]*line-clamp/)
  })

  it.each([
    ['loved', 'Because you loved A Very Long Title: With a Subtitle, and Another'],
    ['read', 'Because you read A Very Long Title: With a Subtitle, and Another'],
  ] as const)('carries the whole %s line in a title attribute, so a clamped one can still be read', (kind, full) => {
    renderCard(
      toReadEntry({ because_title: 'A Very Long Title: With a Subtitle, and Another', because_kind: kind }),
    )
    const line = document.querySelector('.because')!
    expect(line).toHaveAttribute('title', full)
    expect(line).toHaveTextContent(full) // the text itself is not cut in the markup
  })
})

describe('ToReadCard — Start reading', () => {
  it('opens the format step in place of the actions; Cancel brings them back without a call', async () => {
    renderCard(toReadEntry())
    await userEvent.click(button('Start reading'))
    expect(screen.getByText('How are you reading it?')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Start reading' })).not.toBeInTheDocument()

    await userEvent.click(button('Cancel'))
    expect(button('Start reading')).toBeInTheDocument()
    expect(startReading).not.toHaveBeenCalled()
  })

  it('starts the book with the picked format and reports the updated entry', async () => {
    const started = reading({ format: 'paperback' })
    vi.mocked(startReading).mockResolvedValueOnce(started)
    const { onChange } = renderCard(toReadEntry())
    await userEvent.click(button('Start reading'))
    await userEvent.click(button('Paperback'))
    expect(startReading).toHaveBeenCalledExactlyOnceWith('e1', 'paperback')
    expect(onChange).toHaveBeenCalledExactlyOnceWith(started)
  })

  it('a failed start leaves the card and the open step in place with an inline error', async () => {
    vi.mocked(startReading).mockRejectedValueOnce(new ApiError(500, 'start reading → 500'))
    const { onChange } = renderCard(toReadEntry())
    await userEvent.click(button('Start reading'))
    await userEvent.click(button('Ebook'))
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't update this book — try again.")
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByText('Project Hail Mary')).toBeInTheDocument()
    expect(screen.getByText('How are you reading it?')).toBeInTheDocument()
    expect(button('Ebook')).toBeEnabled()
  })
})

describe('ToReadCard — Finished and I read this', () => {
  it('Finished opens the finish step with today’s date and no format field', async () => {
    renderCard(reading())
    await userEvent.click(button('Finished'))
    expect(screen.getByLabelText('Finished on')).toHaveValue(todayLocal())
    expect(screen.queryByRole('group', { name: 'Format' })).not.toBeInTheDocument()
  })

  it('Finished asks for the format when the entry has none', async () => {
    renderCard(reading({ format: null, source: 'import' }))
    await userEvent.click(button('Finished'))
    expect(screen.getByRole('group', { name: 'Format' })).toBeInTheDocument()
  })

  it('saving Finished logs the read and reports the result', async () => {
    const entry = reading()
    const result = finishResult(entry)
    vi.mocked(finishToRead).mockResolvedValueOnce(result)
    const { onFinished } = renderCard(entry)
    await userEvent.click(button('Finished'))
    await userEvent.click(screen.getByRole('radio', { name: '5 stars' }))
    await userEvent.click(button('Save to History'))
    expect(finishToRead).toHaveBeenCalledExactlyOnceWith('e1', { date_completed: todayLocal(), rating: 5 })
    expect(onFinished).toHaveBeenCalledExactlyOnceWith(result)
  })

  it('I read this opens with an empty year, an optional exact date and a required format', async () => {
    renderCard(toReadEntry())
    await userEvent.click(button('✓ I read this'))
    expect(screen.getByText('When did you finish it?')).toBeInTheDocument()
    expect(screen.getByLabelText('Year')).toHaveValue('')
    expect(screen.getByLabelText(/exact date/i)).toHaveValue('')
    expect(within(screen.getByRole('group', { name: 'Format' })).getAllByRole('button')).toHaveLength(4)
  })

  it('saving I read this with a year sends the year and the format', async () => {
    const entry = toReadEntry()
    vi.mocked(finishToRead).mockResolvedValueOnce(finishResult(entry))
    const { onFinished } = renderCard(entry)
    await userEvent.click(button('✓ I read this'))
    await userEvent.type(screen.getByLabelText('Year'), '2019')
    await userEvent.click(button('Hardcover'))
    await userEvent.click(button('Save to History'))
    expect(finishToRead).toHaveBeenCalledExactlyOnceWith('e1', { year: 2019, rating: null, format: 'hardcover' })
    expect(onFinished).toHaveBeenCalledOnce()
  })

  it('a refused finish shows the server’s sentence inside the step and keeps what was entered', async () => {
    vi.mocked(finishToRead).mockRejectedValueOnce(new ApiError(422, 'Enter a year between 1900 and 2026.'))
    const { onFinished } = renderCard(toReadEntry())
    await userEvent.click(button('✓ I read this'))
    await userEvent.type(screen.getByLabelText('Year'), '2019')
    await userEvent.click(button('Ebook'))
    await userEvent.click(button('Save to History'))
    expect(await screen.findByRole('alert')).toHaveTextContent('Enter a year between 1900 and 2026.')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(onFinished).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Year')).toHaveValue('2019')
  })
})

describe('ToReadCard — Put back and Remove', () => {
  it('Put back reports the updated entry', async () => {
    const back = toReadEntry({ format: 'audiobook' })
    vi.mocked(putBackToRead).mockResolvedValueOnce(back)
    const { onChange } = renderCard(reading())
    await userEvent.click(button('Put back'))
    expect(putBackToRead).toHaveBeenCalledExactlyOnceWith('e1')
    expect(onChange).toHaveBeenCalledExactlyOnceWith(back)
  })

  it('Remove reports the removal', async () => {
    const removed = toReadEntry({ state: 'removed' })
    vi.mocked(removeToRead).mockResolvedValueOnce(removed)
    const { onRemoved } = renderCard(toReadEntry())
    await userEvent.click(button('Remove Project Hail Mary'))
    expect(removeToRead).toHaveBeenCalledExactlyOnceWith('e1')
    expect(onRemoved).toHaveBeenCalledExactlyOnceWith(removed)
  })

  it.each([
    ['Remove', () => vi.mocked(removeToRead), 'Remove Project Hail Mary', toReadEntry()],
    ['Put back', () => vi.mocked(putBackToRead), 'Put back', reading()],
  ] as const)('a failed %s leaves the card in place with an inline error', async (_label, mock, name, entry) => {
    mock().mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const handlers = renderCard(entry)
    await userEvent.click(button(name))
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't update this book — try again.")
    expect(screen.getByText('Project Hail Mary')).toBeInTheDocument()
    expect(button(name)).toBeEnabled()
    expect(handlers.onRemoved).not.toHaveBeenCalled()
    expect(handlers.onChange).not.toHaveBeenCalled()
  })

  it('shows the server’s sentence when the book has moved (409)', async () => {
    vi.mocked(removeToRead).mockRejectedValueOnce(
      new ApiError(409, 'That book has moved since this page loaded. Refresh and try again.'),
    )
    renderCard(toReadEntry())
    await userEvent.click(button('Remove Project Hail Mary'))
    expect(await screen.findByRole('alert')).toHaveTextContent('That book has moved since this page loaded.')
  })

  it('disables the actions while a call is in flight, so a double tap sends one request', async () => {
    const pending = deferred<ToReadEntry>()
    vi.mocked(removeToRead).mockReturnValueOnce(pending.promise)
    const { onRemoved } = renderCard(toReadEntry())
    const remove = button('Remove Project Hail Mary')
    await userEvent.click(remove)
    expect(remove).toBeDisabled()
    expect(button('Start reading')).toBeDisabled()
    await userEvent.click(remove)
    expect(removeToRead).toHaveBeenCalledOnce()
    pending.resolve(toReadEntry({ state: 'removed' }))
    await vi.waitFor(() => expect(onRemoved).toHaveBeenCalledOnce())
  })
})
