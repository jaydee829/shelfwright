import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

// Mock only the network call; ApiError and serverMessage stay real, so the test exercises
// the same "use the server's sentence" path production does.
vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  addToRead: vi.fn(),
}))

import { ApiError, addToRead, type SavedToReadEntry } from '../api/client'
import { deferred } from '../test/deferred'
import AddToReadForm from './AddToReadForm'

const entry = { id: 'e1', title: 'Piranesi', created: true } as SavedToReadEntry

function renderForm() {
  const onAdded = vi.fn()
  const onCancel = vi.fn()
  render(<AddToReadForm onAdded={onAdded} onCancel={onCancel} />)
  return { onAdded, onCancel }
}

async function fill(title: string, author: string) {
  if (title) await userEvent.type(screen.getByLabelText('Title'), title)
  if (author) await userEvent.type(screen.getByLabelText('Author'), author)
}
const add = () => userEvent.click(screen.getByRole('button', { name: 'Add' }))

afterEach(() => vi.clearAllMocks())

describe('AddToReadForm', () => {
  it.each([
    ['', ''],
    ['Piranesi', ''],
    ['', 'Susanna Clarke'],
    ['   ', 'Susanna Clarke'],
  ])('keeps Add disabled for title=%j author=%j', async (title, author) => {
    renderForm()
    await fill(title, author)
    expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled()
  })

  it('sends the trimmed title and author and hands back the new entry', async () => {
    vi.mocked(addToRead).mockResolvedValueOnce(entry)
    const { onAdded } = renderForm()
    await fill('  Piranesi ', ' Susanna Clarke ')
    await add()
    expect(addToRead).toHaveBeenCalledExactlyOnceWith({ title: 'Piranesi', author: 'Susanna Clarke' })
    expect(onAdded).toHaveBeenCalledExactlyOnceWith(entry)
  })

  it('shows the server’s own message inline when the book cannot be found, and keeps what was typed', async () => {
    vi.mocked(addToRead).mockRejectedValueOnce(
      new ApiError(422, "We couldn't find that book. Check the title and author."),
    )
    const { onAdded } = renderForm()
    await fill('No Such Book', 'Nobody')
    await add()
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "We couldn't find that book. Check the title and author.",
    )
    expect(onAdded).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Title')).toHaveValue('No Such Book')
    expect(screen.getByRole('button', { name: 'Add' })).toBeEnabled()
  })

  it.each([
    ['a server error with no message', new ApiError(500, 'add to read → 500')],
    ['a network failure', new TypeError('Failed to fetch')],
  ])('falls back to a plain retry line on %s', async (_label, failure) => {
    vi.mocked(addToRead).mockRejectedValueOnce(failure)
    renderForm()
    await fill('Piranesi', 'Susanna Clarke')
    await add()
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't add that book — try again.")
  })

  it('cannot be submitted twice while the lookup is in flight', async () => {
    const pending = deferred<SavedToReadEntry>()
    vi.mocked(addToRead).mockReturnValueOnce(pending.promise)
    const { onAdded } = renderForm()
    await fill('Piranesi', 'Susanna Clarke')
    await add()
    const button = screen.getByRole('button', { name: 'Finding…' })
    expect(button).toBeDisabled()
    await userEvent.click(button)
    expect(addToRead).toHaveBeenCalledOnce()
    pending.resolve(entry)
    await vi.waitFor(() => expect(onAdded).toHaveBeenCalledOnce())
  })

  it('caps both fields at the server’s 500 characters, whose refusal the form could not explain', () => {
    renderForm()
    expect(screen.getByLabelText('Title')).toHaveAttribute('maxlength', '500')
    expect(screen.getByLabelText('Author')).toHaveAttribute('maxlength', '500')
  })

  it('Cancel closes without adding', async () => {
    const { onCancel } = renderForm()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onCancel).toHaveBeenCalledOnce()
    expect(addToRead).not.toHaveBeenCalled()
  })
})
