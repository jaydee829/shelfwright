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
    // no highlight yet: that arrives with the why-this-rec PR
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

  it('shows the because-line only when the server sends one', () => {
    renderCard(toReadEntry({ because_title: 'The Martian' }))
    expect(screen.getByText('The Martian').closest('.because')).toHaveTextContent('Because you loved The Martian')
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
    await userEvent.click(button('5 stars'))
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
