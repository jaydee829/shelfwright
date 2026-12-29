/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { deferred } from '../test/deferred'
import { seriesDrawn } from '../test/seriesDrawn'

// importOriginal below loads the real client, which imports firebase: stub it first.
vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn() }))
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual, // ApiError must be the real class: the component tells a 409 by instanceof
    saveToReadByPitch: vi.fn(),
    dismissPitch: vi.fn(),
    undismissPitch: vi.fn(),
    removeToRead: vi.fn(),
    streamChat: vi.fn(),
  }
})

import {
  ApiError,
  dismissPitch,
  removeToRead,
  saveToReadByPitch,
  streamChat,
  undismissPitch,
  type ChatRec,
  type SavedToReadEntry,
} from '../api/client'
import ChatBookRows from './ChatBookRows'

const rec = (over: Partial<ChatRec> = {}): ChatRec => ({
  pitch_id: 'p1', work_id: 'w1', title: 'Piranesi', authors: ['Susanna Clarke'], state: 'none', entry_id: null, ...over,
})
// `created` is what a Save answers: true when that request put the book on the list (#309).
const entry = (over: Partial<SavedToReadEntry> = {}) =>
  ({ id: 'e1', work_id: 'w1', state: 'saved', created: true, ...over }) as SavedToReadEntry

const LONG = 'The Long Way to a Small, Angry Planet: A Wayfarers Novel, Tenth Anniversary Illustrated Edition'

const row = (title = 'Piranesi') => screen.getByText(title).closest('.book-row') as HTMLElement
const saveButton = (title = 'Piranesi') => screen.getByRole('button', { name: `Save ${title} to To Read` })
const notForMe = (title = 'Piranesi') => screen.getByRole('button', { name: `Not for me: ${title}` })
const buttonsIn = (el: HTMLElement) => within(el).queryAllByRole('button').map((b) => b.textContent)

describe('ChatBookRows', () => {
  afterEach(() => vi.clearAllMocks())

  it('renders nothing for no items', () => {
    const { container } = render(<ChatBookRows items={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('labels the group and shows each book with its authors, in the order given', () => {
    render(
      <ChatBookRows
        items={[rec(), rec({ pitch_id: 'p2', title: 'Good Omens', authors: ['Terry Pratchett', 'Neil Gaiman'] })]}
      />,
    )
    const group = screen.getByRole('group', { name: 'Books in this reply' })
    const titles = Array.from(group.querySelectorAll('.book-row__title')).map((t) => t.textContent)
    expect(titles).toEqual(['Piranesi', 'Good Omens'])
    expect(within(row('Good Omens')).getByText('Terry Pratchett, Neil Gaiman')).toBeInTheDocument()
  })

  it('an undecided book offers Not for me and Save, apart from each other', () => {
    render(<ChatBookRows items={[rec()]} />)
    expect(buttonsIn(row())).toEqual(['Not for me', 'Save'])
    expect(row().querySelector('.book-row__actions')).toHaveClass('is-choice')
    expect(notForMe()).toHaveClass('link-btn')
    expect(saveButton()).toHaveClass('btn')
    expect(row()).not.toHaveClass('is-dismissed')
  })

  it.each([
    ['saved', 'On your list'],
    ['reading', 'Reading now'],
    ['finished', 'Finished'],
  ] as const)('a book loaded as %s shows "%s" and no actions', (state, label) => {
    render(<ChatBookRows items={[rec({ state, entry_id: state === 'finished' ? null : 'e1' })]} />)
    expect(within(row()).getByText(label)).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual([])
  })

  it('a book loaded as dismissed shows Not for me with Undo, dimmed', () => {
    render(<ChatBookRows items={[rec({ state: 'dismissed' })]} />)
    expect(row()).toHaveClass('is-dismissed')
    expect(within(row()).getByText('Not for me')).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual(['Undo'])
  })

  it('Save: shows Saving…, holds both actions, sends one request for a double tap, then Saved with Undo', async () => {
    const saving = deferred<SavedToReadEntry>()
    vi.mocked(saveToReadByPitch).mockReturnValueOnce(saving.promise)
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.dblClick(saveButton())

    expect(saveButton()).toHaveTextContent('Saving…')
    expect(saveButton()).toBeDisabled()
    expect(notForMe()).toBeDisabled()
    expect(saveToReadByPitch).toHaveBeenCalledExactlyOnceWith('p1')

    saving.resolve(entry())
    expect(await within(row()).findByText('Saved')).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual(['Undo'])
    expect(streamChat).not.toHaveBeenCalled()
  })

  it('Undo after Save removes that entry and returns the row to undecided', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry({ id: 'e42' }))
    vi.mocked(removeToRead).mockResolvedValueOnce(entry({ id: 'e42', state: 'removed' }))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(saveButton())
    await user.click(await screen.findByRole('button', { name: 'Undo saving Piranesi' }))

    expect(removeToRead).toHaveBeenCalledExactlyOnceWith('e42')
    await waitFor(() => expect(buttonsIn(row())).toEqual(['Not for me', 'Save']))
    expect(streamChat).not.toHaveBeenCalled()
  })

  it('a failed Undo of a save keeps the row saved and says so', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    vi.mocked(removeToRead).mockRejectedValueOnce(new ApiError(500, 'remove → 500'))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(saveButton())
    await user.click(await screen.findByRole('button', { name: 'Undo saving Piranesi' }))

    expect(await within(row()).findByRole('alert')).toHaveTextContent("Couldn't undo. Try again.")
    expect(within(row()).getByText('Saved')).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual(['Undo'])
  })

  it('Save failure: says so, keeps both actions, and the next tap retries', async () => {
    vi.mocked(saveToReadByPitch).mockRejectedValueOnce(new ApiError(502, 'save → 502'))
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(saveButton())

    expect(await within(row()).findByRole('alert')).toHaveTextContent("Couldn't save. Try again.")
    expect(buttonsIn(row())).toEqual(['Not for me', 'Save'])
    expect(saveButton()).toBeEnabled()
    expect(notForMe()).toBeEnabled()

    await user.click(saveButton())

    expect(await within(row()).findByText('Saved')).toBeInTheDocument()
    expect(within(row()).queryByRole('alert')).not.toBeInTheDocument()
    expect(saveToReadByPitch).toHaveBeenCalledTimes(2)
  })

  it('saving a book the reader is already reading shows Reading now, with no Undo', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry({ state: 'reading', created: false }))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)
    await user.click(saveButton())
    expect(await within(row()).findByText('Reading now')).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual([])
  })

  it('a stale Save of a book saved meanwhile elsewhere shows On your list, with no Undo (#309)', async () => {
    // The reply loaded before another tab saved the book: the save finds that entry, made by
    // no tap on this row, and this row must not offer to remove it.
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry({ id: 'e7', created: false }))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(saveButton())

    expect(await within(row()).findByText('On your list')).toBeInTheDocument()
    expect(saveToReadByPitch).toHaveBeenCalledExactlyOnceWith('p1')
    expect(buttonsIn(row())).toEqual([])
    expect(within(row()).queryByText('Saved')).not.toBeInTheDocument()
    expect(within(row()).queryByRole('alert')).not.toBeInTheDocument()
    expect(row()).not.toHaveClass('is-undecided')
    expect(removeToRead).not.toHaveBeenCalled()
    expect(dismissPitch).not.toHaveBeenCalled()
    expect(streamChat).not.toHaveBeenCalled()
  })

  it('Not for me: dims the row with Undo; Undo calls undismiss and restores the choice', async () => {
    vi.mocked(dismissPitch).mockResolvedValueOnce({ pitch_id: 'p1', state: 'dismissed' })
    vi.mocked(undismissPitch).mockResolvedValueOnce({ pitch_id: 'p1', state: 'none' })
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(notForMe())

    await waitFor(() => expect(row()).toHaveClass('is-dismissed'))
    expect(dismissPitch).toHaveBeenCalledExactlyOnceWith('p1')
    expect(buttonsIn(row())).toEqual(['Undo'])

    await user.click(screen.getByRole('button', { name: 'Undo Not for me: Piranesi' }))

    await waitFor(() => expect(buttonsIn(row())).toEqual(['Not for me', 'Save']))
    expect(undismissPitch).toHaveBeenCalledExactlyOnceWith('p1')
    expect(row()).not.toHaveClass('is-dismissed')
    expect(saveToReadByPitch).not.toHaveBeenCalled()
    expect(streamChat).not.toHaveBeenCalled()
  })

  it('Not for me holds both actions while it is in flight and sends one request', async () => {
    const pending = deferred<{ pitch_id: string; state: ChatRec['state'] }>()
    vi.mocked(dismissPitch).mockReturnValueOnce(pending.promise)
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.dblClick(notForMe())

    expect(notForMe()).toBeDisabled()
    expect(saveButton()).toBeDisabled()
    expect(dismissPitch).toHaveBeenCalledTimes(1)
    pending.resolve({ pitch_id: 'p1', state: 'dismissed' })
    await waitFor(() => expect(row()).toHaveClass('is-dismissed'))
  })

  it('a 409 on Not for me means the book is on the list: the row says so', async () => {
    vi.mocked(dismissPitch).mockRejectedValueOnce(new ApiError(409, 'That book is on your To Read list.'))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(notForMe())

    expect(await within(row()).findByText('On your list')).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual([])
    expect(within(row()).queryByRole('alert')).not.toBeInTheDocument()
    expect(row()).not.toHaveClass('is-dismissed')
  })

  it('any other Not for me failure leaves the choice in place and says so', async () => {
    vi.mocked(dismissPitch).mockRejectedValueOnce(new ApiError(500, 'dismiss → 500'))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(notForMe())

    expect(await within(row()).findByRole('alert')).toHaveTextContent("Couldn't update. Try again.")
    expect(buttonsIn(row())).toEqual(['Not for me', 'Save'])
    expect(row()).not.toHaveClass('is-dismissed')
  })

  it('Undo of a dismissal shows whatever is true now (the book reached the list meanwhile)', async () => {
    vi.mocked(undismissPitch).mockResolvedValueOnce({ pitch_id: 'p1', state: 'saved' })
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec({ state: 'dismissed' })]} />)

    await user.click(screen.getByRole('button', { name: 'Undo Not for me: Piranesi' }))

    expect(await within(row()).findByText('On your list')).toBeInTheDocument()
    expect(row()).not.toHaveClass('is-dismissed')
  })

  it('a failed Undo of a dismissal keeps it dismissed and says so', async () => {
    vi.mocked(undismissPitch).mockRejectedValueOnce(new Error('offline'))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec({ state: 'dismissed' })]} />)

    await user.click(screen.getByRole('button', { name: 'Undo Not for me: Piranesi' }))

    expect(await within(row()).findByRole('alert')).toHaveTextContent("Couldn't undo. Try again.")
    expect(row()).toHaveClass('is-dismissed')
    expect(buttonsIn(row())).toEqual(['Undo'])
  })

  it('acting on one row leaves the others alone', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec(), rec({ pitch_id: 'p2', work_id: 'w2', title: 'Babel', authors: ['R. F. Kuang'] })]} />)

    await user.click(saveButton('Piranesi'))

    expect(await within(row('Piranesi')).findByText('Saved')).toBeInTheDocument()
    expect(buttonsIn(row('Babel'))).toEqual(['Not for me', 'Save'])
    expect(saveToReadByPitch).toHaveBeenCalledExactlyOnceWith('p1')
  })

  it('a row keeps what the reader did when the list re-renders with the same pitch', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    const user = userEvent.setup()
    const { rerender } = render(<ChatBookRows items={[rec()]} />)
    await user.click(saveButton())
    await within(row()).findByText('Saved')

    rerender(<ChatBookRows items={[rec()]} />) // the parent rebuilt its message objects

    expect(within(row()).getByText('Saved')).toBeInTheDocument()
  })

  it('keeps keyboard focus in the row when an action replaces the control that was used', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    vi.mocked(removeToRead).mockResolvedValueOnce(entry({ state: 'removed' }))
    vi.mocked(dismissPitch).mockRejectedValueOnce(new ApiError(409, 'That book is on your To Read list.'))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)

    await user.click(saveButton())
    const undo = await screen.findByRole('button', { name: 'Undo saving Piranesi' })
    await waitFor(() => expect(undo).toHaveFocus())
    expect(within(row()).getByRole('status')).toHaveTextContent('Saved') // announced, not only shown

    await user.keyboard('{Enter}') // Undo, from the keyboard
    await waitFor(() => expect(notForMe()).toHaveFocus())

    await user.keyboard('{Enter}') // Not for me → 409 → the row has no control left
    const label = await within(row()).findByText('On your list')
    await waitFor(() => expect(label.closest('.book-row__state')).toHaveFocus())
  })

  it.each([
    ['undecided', rec({ title: LONG })],
    ['saved', rec({ title: LONG, state: 'saved', entry_id: 'e1' })],
    ['reading', rec({ title: LONG, state: 'reading', entry_id: 'e1' })],
    ['finished', rec({ title: LONG, state: 'finished' })],
    ['dismissed', rec({ title: LONG, state: 'dismissed' })],
  ] as const)('keeps a long title whole but on one line (%s)', (_state, item) => {
    render(<ChatBookRows items={[{ ...item, authors: ['Becky Chambers', 'A Second Author With A Long Name'] }]} />)
    const title = document.querySelector('.book-row__title') as HTMLElement
    // the data is never cut: the element holds the whole title, and so does its tooltip
    expect(title).toHaveTextContent(LONG)
    expect(title).toHaveAttribute('title', LONG)
    expect(title).toHaveClass('book-row__clip') // the one-line ellipsis rule (ChatBookRows.css)
    const author = document.querySelector('.book-row__author') as HTMLElement
    expect(author).toHaveClass('book-row__clip')
    expect(author).toHaveAttribute('title', 'Becky Chambers, A Second Author With A Long Name')
  })

  it('puts title and author on one line, each carrying its full text as a tooltip', () => {
    const authors = ['Terry Pratchett', 'Neil Gaiman']
    render(<ChatBookRows items={[rec({ title: 'Good Omens', authors })]} />)
    const line = document.querySelector('.book-row__main') as HTMLElement
    // one line: the two are siblings in the same flex row, title first
    expect(Array.from(line.children).map((c) => c.className)).toEqual([
      'book-row__title book-row__clip',
      'book-row__author book-row__clip',
    ])
    expect(line.children[0]).toHaveAttribute('title', 'Good Omens')
    expect(line.children[1]).toHaveAttribute('title', 'Terry Pratchett, Neil Gaiman')
    // the separator is drawn by CSS, so the text a screen reader or a search finds is the data
    expect(line.children[0]).toHaveTextContent(/^Good Omens$/)
    expect(line.children[1]).toHaveTextContent(/^Terry Pratchett, Neil Gaiman$/)
  })

  it('keeps title, author, actions in that DOM order, and marks an undecided row', async () => {
    // The phone layout is CSS on this one structure: the title·author wrapper dissolves
    // (display: contents) and the three reflow into two lines. It needs to know whether the
    // row is undecided, because that decides which line the actions sit on.
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    vi.mocked(removeToRead).mockResolvedValueOnce(entry({ state: 'removed' }))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec(), rec({ pitch_id: 'p2', title: 'Babel', state: 'reading', entry_id: 'e2' })]} />)

    expect(Array.from(row().children).map((c) => c.classList[0])).toEqual(['book-row__main', 'book-row__actions'])
    expect(Array.from(row().querySelector('.book-row__main')!.children).map((c) => c.classList[0])).toEqual([
      'book-row__title',
      'book-row__author',
    ])
    expect(row()).toHaveClass('is-undecided')
    expect(row('Babel')).not.toHaveClass('is-undecided')

    await user.click(saveButton())
    await within(row()).findByText('Saved')
    expect(row()).not.toHaveClass('is-undecided')

    await user.click(screen.getByRole('button', { name: 'Undo saving Piranesi' }))
    await waitFor(() => expect(row()).toHaveClass('is-undecided'))
  })

  it('the phone stylesheet reflows the same markup into two lines', () => {
    // rules only: the comments describe the phone layout from above the media query
    const css = readFileSync(resolve(import.meta.dirname, 'ChatBookRows.css'), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/\s+/g, ' ')
    const phone = css.slice(css.indexOf('@media (max-width: 767px)'))
    const rule = (selector: string) => phone.slice(phone.indexOf(`${selector} {`)).split('}')[0]
    // the desktop one-line wrapper dissolves, so title and author lay out as row children
    expect(rule('.book-row__main')).toContain('display: contents')
    // no "·" before the author when it is on its own line
    expect(rule('.book-row__author::before')).toContain('content: none')
    // decided: title (and state) on line 1, author alone on line 2
    expect(rule('.book-row__title')).toContain('order: 1')
    expect(rule('.book-row__actions')).toContain('order: 2')
    expect(rule('.book-row__author')).toContain('order: 3')
    expect(rule('.book-row__author')).toContain('flex: 1 1 100%')
    // undecided: title alone on line 1; author then the two actions on line 2
    expect(rule('.book-row.is-undecided .book-row__title')).toContain('flex-basis: 100%')
    expect(rule('.book-row.is-undecided .book-row__author')).toContain('order: 2')
    expect(rule('.book-row.is-undecided .book-row__actions')).toContain('order: 3')
    // the desktop rules above the media query are untouched: still one line with a separator
    const desktop = css.slice(0, css.indexOf('@media (max-width: 767px)'))
    expect(desktop).toContain('.book-row__author::before { content: "·"')
    expect(desktop).not.toContain('display: contents')
  })

  it('a book with no author has a title line and nothing else', () => {
    render(<ChatBookRows items={[rec({ authors: [] })]} />)
    const line = document.querySelector('.book-row__main') as HTMLElement
    expect(line.children).toHaveLength(1)
    expect(line.children[0]).toHaveAttribute('title', 'Piranesi')
  })

  it('names the whole title in the action labels, however it is displayed', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec({ title: LONG })]} />)
    expect(screen.getByRole('button', { name: `Not for me: ${LONG}` })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: `Save ${LONG} to To Read` }))
    expect(await screen.findByRole('button', { name: `Undo saving ${LONG}` })).toBeInTheDocument()
  })

  it('the stylesheet clips to one line with an ellipsis and lets the title column shrink', () => {
    // jsdom applies no layout, so the one-line rule is checked as written (the index.theme.test pattern)
    const css = readFileSync(resolve(import.meta.dirname, 'ChatBookRows.css'), 'utf8').replace(/\s+/g, ' ')
    const rule = (selector: string) => css.slice(css.indexOf(`${selector} {`)).split('}')[0]
    expect(rule('.book-row__clip')).toContain('white-space: nowrap')
    expect(rule('.book-row__clip')).toContain('overflow: hidden')
    expect(rule('.book-row__clip')).toContain('text-overflow: ellipsis')
    expect(rule('.book-row__main')).toContain('min-width: 0')
    // one line: a row of title then author, not a column; and the author gives way first
    expect(rule('.book-row__main')).not.toContain('flex-direction: column')
    expect(rule('.book-row__title')).toContain('flex: 0 1 auto')
    // an author with no room for a readable stub wraps to a second line, which is clipped
    expect(rule('.book-row__main')).toContain('flex-wrap: wrap')
    expect(rule('.book-row__main')).toContain('overflow: hidden')
    expect(rule('.book-row__author')).toContain('min-width: 5.5em')
  })

  // GH #282: a book the reader has finished is marked as a re-read, from their history.
  it('marks a book the reader finished before as a re-read, with the year', () => {
    render(
      <ChatBookRows
        items={[
          rec({ finished_on: '2021-05-03' }),
          rec({ pitch_id: 'p2', title: 'Babel', finished_on: null }),
          rec({ pitch_id: 'p3', title: 'Emma' }), // a server that sends no field at all
        ]}
      />,
    )
    const mark = row().querySelector('.book-row__reread') as HTMLElement
    expect(mark).toHaveTextContent(/^Re-read · finished 2021$/)
    expect(mark.querySelector('svg')).not.toBeNull()
    expect(row('Babel').querySelector('.book-row__reread')).toBeNull()
    expect(row('Emma').querySelector('.book-row__reread')).toBeNull()
    expect(screen.getAllByText(/Re-read/)).toHaveLength(1)
  })

  // GH #300
  it('shows the series, reads it with the book, and keeps it when the reader acts on the row', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    const user = userEvent.setup()
    const series = [{ name: 'City Watch', number: '2' }, { name: 'Discworld', number: '15' }]
    render(
      <ChatBookRows
        items={[
          rec({ series, finished_on: '2019-11-30' }),
          rec({ pitch_id: 'p2', title: 'Babel', series: [] }),
          rec({ pitch_id: 'p3', title: 'Emma' }), // a server that sends no field at all
        ]}
      />,
    )
    expect(Array.from(row().children).map((c) => c.classList[0])).toEqual([
      'book-row__main', 'series-line', 'book-row__reread', 'book-row__actions',
    ])
    expect(seriesDrawn(row())).toBe('City Watch #2 · Discworld #15')
    expect(seriesDrawn(row('Babel'))).toBeNull()
    expect(seriesDrawn(row('Emma'))).toBeNull()

    await user.click(saveButton())
    expect(await within(row()).findByText('Saved')).toBeInTheDocument()
    expect(seriesDrawn(row())).toBe('City Watch #2 · Discworld #15')
  })

  it('ignores a finished date it cannot read', () => {
    render(<ChatBookRows items={[rec({ finished_on: 'soon' })]} />)
    expect(row().querySelector('.book-row__reread')).toBeNull()
  })

  it('keeps the re-read mark after the reader acts on the row, and reads it before the actions', async () => {
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry())
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec({ finished_on: '2019-11-30' })]} />)
    expect(Array.from(row().children).map((c) => c.classList[0])).toEqual([
      'book-row__main',
      'book-row__reread',
      'book-row__actions',
    ])
    expect(buttonsIn(row())).toEqual(['Not for me', 'Save'])

    await user.click(saveButton())

    expect(await within(row()).findByText('Saved')).toBeInTheDocument()
    expect(within(row()).getByText('Re-read · finished 2019')).toBeInTheDocument()
  })

  it('the re-read mark is a line of its own, drawn after the actions and any error', () => {
    const css = readFileSync(resolve(import.meta.dirname, 'ChatBookRows.css'), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/\s+/g, ' ')
    const desktop = css.slice(0, css.indexOf('@media (max-width: 767px)'))
    const phone = css.slice(css.indexOf('@media (max-width: 767px)'))
    const rule = (part: string, selector: string) => part.slice(part.indexOf(`${selector} {`)).split('}')[0]
    expect(rule(desktop, '.book-row__reread')).toContain('flex-basis: 100%')
    expect(rule(desktop, '.book-row__reread')).toContain('order: 1')
    expect(rule(desktop, '.book-row__reread')).toContain('color: var(--text-muted)')
    // an error message stays next to the actions it is about, above the mark
    expect(rule(phone, '.book-row__error')).toContain('order: 4')
    expect(rule(phone, '.book-row__reread')).toContain('order: 5')
    // the series, which comes before the mark in the DOM, is drawn just above it
    expect(rule(desktop, '.book-row .series-line')).toContain('flex: 1 1 100%')
    expect(rule(desktop, '.book-row .series-line')).toContain('order: 1')
    expect(rule(phone, '.book-row .series-line')).toContain('order: 5')
  })

  it('does not take focus when a row first renders', () => {
    render(<ChatBookRows items={[rec(), rec({ pitch_id: 'p2', title: 'Babel', state: 'dismissed' })]} />)
    expect(document.body).toHaveFocus()
  })
})
