import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { deferred } from '../test/deferred'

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
  type ToReadEntry,
} from '../api/client'
import ChatBookRows from './ChatBookRows'

const rec = (over: Partial<ChatRec> = {}): ChatRec => ({
  pitch_id: 'p1', work_id: 'w1', title: 'Piranesi', authors: ['Susanna Clarke'], state: 'none', entry_id: null, ...over,
})
const entry = (over: Partial<ToReadEntry> = {}) => ({ id: 'e1', work_id: 'w1', state: 'saved', ...over }) as ToReadEntry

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
    ['saved', 'On your To Read list'],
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
    const saving = deferred<ToReadEntry>()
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
    vi.mocked(saveToReadByPitch).mockResolvedValueOnce(entry({ state: 'reading' }))
    const user = userEvent.setup()
    render(<ChatBookRows items={[rec()]} />)
    await user.click(saveButton())
    expect(await within(row()).findByText('Reading now')).toBeInTheDocument()
    expect(buttonsIn(row())).toEqual([])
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

    expect(await within(row()).findByText('On your To Read list')).toBeInTheDocument()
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

    expect(await within(row()).findByText('On your To Read list')).toBeInTheDocument()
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
    const label = await within(row()).findByText('On your To Read list')
    await waitFor(() => expect(label.closest('.book-row__state')).toHaveFocus())
  })

  it('does not take focus when a row first renders', () => {
    render(<ChatBookRows items={[rec(), rec({ pitch_id: 'p2', title: 'Babel', state: 'dismissed' })]} />)
    expect(document.body).toHaveFocus()
  })
})
