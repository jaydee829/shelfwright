import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({ addBook: vi.fn() }))

import { addBook } from '../api/client'
import AddBookView from './AddBookView'

function renderView(state?: { title: string; author: string }) {
  return render(
    <MemoryRouter initialEntries={[{ pathname: '/add', state }]}>
      <AddBookView />
    </MemoryRouter>,
  )
}

const submit = () => userEvent.click(screen.getByRole('button', { name: /add to history/i }))

async function fillAndSubmit() {
  await userEvent.type(screen.getByLabelText(/title/i), 'Dune')
  await userEvent.type(screen.getByLabelText(/author/i), 'Frank Herbert')
  await submit()
}

describe('AddBookView', () => {
  // Use the single-use `...Once` mock variants. A persistent `mockResolvedValue`
  // overridden by a persistent `mockRejectedValue` leaves a rejected promise that
  // vitest reports as an unhandled error (vitest-dev/vitest#1692). Once-variants are
  // consumed exactly once, so nothing lingers between tests.
  afterEach(() => vi.clearAllMocks())

  const okResult = {
    work_id: 'w1', title: 'Dune', read_number: 1, already_logged: false, enrichment_enqueued: true,
    pick_resolved: false, to_read_resolved: false,
  }

  it('prefills the date-finished field with today', () => {
    renderView()
    const today = new Date().toISOString().slice(0, 10)
    expect(screen.getByLabelText(/date finished/i)).toHaveValue(today)
  })

  it('submits the form and shows a confirmation', async () => {
    vi.mocked(addBook).mockResolvedValueOnce(okResult)
    renderView()
    await fillAndSubmit()

    expect(vi.mocked(addBook)).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'Dune', author: 'Frank Herbert' }),
    )
    expect(await screen.findByText(/Enriching in the background/i)).toBeInTheDocument()
  })

  it.each([
    ['a rating', 4, 4],
    ['none', null, null],
  ])('sends %s chosen with the stars', async (_name, stars, rating) => {
    vi.mocked(addBook).mockResolvedValueOnce(okResult)
    renderView()
    if (stars) await userEvent.click(screen.getByRole('radio', { name: `${stars} stars` }))
    await fillAndSubmit()
    expect(addBook).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ title: 'Dune', rating }))
  })

  it('shows an error when the book is not found', async () => {
    vi.mocked(addBook).mockRejectedValueOnce(new Error('addBook → 404'))
    renderView()
    await userEvent.type(screen.getByLabelText(/title/i), 'Ghost')
    await userEvent.type(screen.getByLabelText(/author/i), 'Nobody')
    await submit()
    expect(await screen.findByText(/couldn.t add/i)).toBeInTheDocument()
  })

  it('disables submit until title and author are filled', () => {
    renderView()
    expect(screen.getByRole('button', { name: /add to history/i })).toBeDisabled()
  })

  it('still prefills title and author from navigation state', () => {
    renderView({ title: 'Dune', author: 'Frank Herbert' })
    expect(screen.getByLabelText(/title/i)).toHaveValue('Dune')
    expect(screen.getByLabelText(/author/i)).toHaveValue('Frank Herbert')
  })

  it('says so when logging the read took the book off the To Read list', async () => {
    vi.mocked(addBook).mockResolvedValueOnce({ ...okResult, to_read_resolved: true })
    renderView()
    await fillAndSubmit()
    expect(await screen.findByText(/Also took it off your To Read list/i)).toBeInTheDocument()
  })

  it('says the read was already logged instead of claiming a new add', async () => {
    vi.mocked(addBook).mockResolvedValueOnce({ ...okResult, already_logged: true })
    renderView()
    await fillAndSubmit()
    expect(await screen.findByText(/"Dune" is already in your History for that date/i)).toBeInTheDocument()
    expect(screen.queryByText(/Added "Dune"/)).toBeNull()
    expect(screen.queryByText(/couldn.t add/i)).toBeNull()
  })

  it.each([
    ['nothing was on the list', okResult],
    // a pick with no list entry behind it is not something the reader can see any more
    ['only a hidden pick was resolved', { ...okResult, pick_resolved: true }],
  ])('does not mention the To Read list when %s', async (_label, result) => {
    vi.mocked(addBook).mockResolvedValueOnce(result)
    renderView()
    await fillAndSubmit()
    await screen.findByText(/Enriching in the background/i)
    expect(screen.queryByText(/To Read list/i)).toBeNull()
    expect(screen.queryByText(/Picks/)).toBeNull()
  })
})
