import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { BookFormat } from '../api/client'
import { todayLocal } from '../lib/bookFormat'
import FinishStep from './FinishStep'
import { DOUBLE_TAP_MS } from './StarRating'

const NEED_A_DATE = 'A year is enough — add one, or pick the exact date.'
const THIS_YEAR = new Date().getFullYear()

function renderStep(mode: 'finished' | 'read', entryFormat: BookFormat | null = null, extra = {}) {
  const onSave = vi.fn()
  const onCancel = vi.fn()
  render(<FinishStep mode={mode} entryFormat={entryFormat} onSave={onSave} onCancel={onCancel} {...extra} />)
  return { onSave, onCancel }
}

const save = () => userEvent.click(screen.getByRole('button', { name: 'Save to History' }))
const setDate = (value: string) => fireEvent.change(screen.getByLabelText(/exact date|finished on/i), { target: { value } })

describe('FinishStep — Finished', () => {
  it('defaults the date to today and asks no format when the entry has one', async () => {
    const { onSave } = renderStep('finished', 'audiobook')
    expect(screen.getByLabelText('Finished on')).toHaveValue(todayLocal())
    expect(screen.queryByRole('group', { name: 'Format' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Year')).not.toBeInTheDocument()

    await save()

    // no format sent: the server uses the one chosen at Start reading
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ date_completed: todayLocal(), rating: null })
  })

  it('asks for a format when the entry has none, and will not save without it', async () => {
    const { onSave } = renderStep('finished', null)
    expect(screen.getByRole('group', { name: 'Format' })).toBeInTheDocument()

    await save()
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('Choose a format.')

    await userEvent.click(screen.getByRole('button', { name: 'Hardcover' }))
    await save()
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ date_completed: todayLocal(), rating: null, format: 'hardcover' })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('sends the chosen date and rating', async () => {
    const { onSave } = renderStep('finished', 'ebook')
    setDate('2026-03-04')
    await userEvent.click(screen.getByRole('radio', { name: '4 stars' }))
    await save()
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ date_completed: '2026-03-04', rating: 4 })
  })

  it('tapping the current rating clears it', async () => {
    const { onSave } = renderStep('finished', 'ebook')
    await userEvent.click(screen.getByRole('radio', { name: '3 stars' }))
    await new Promise((r) => setTimeout(r, DOUBLE_TAP_MS)) // sooner, it would be a double tap
    await userEvent.click(screen.getByRole('radio', { name: '3 stars' }))
    await save()
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ rating: null }))
  })

  it.each([
    ['a cleared date', '', 'Pick the date you finished it.'],
    ['a future date', '2999-01-01', 'That date is in the future.'],
  ])('refuses %s without calling save', async (_label, value, message) => {
    const { onSave } = renderStep('finished', 'ebook')
    setDate(value)
    await save()
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent(message)
  })
})

describe('FinishStep — I read this', () => {
  it('starts with no date and no year, and requires a format even when the entry has one', () => {
    renderStep('read', 'audiobook')
    expect(screen.getByLabelText('Year')).toHaveValue('')
    expect(screen.getByLabelText(/exact date/i)).toHaveValue('')
    expect(screen.getByRole('group', { name: 'Format' })).toBeInTheDocument()
    // the format last chosen for this book is offered as the starting choice
    expect(screen.getByRole('button', { name: 'Audiobook' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('renders the year as a plain numeric text field with no stepper', () => {
    renderStep('read')
    const year = screen.getByLabelText('Year')
    expect(year).toHaveAttribute('type', 'text')
    expect(year).toHaveAttribute('inputmode', 'numeric')
    expect(year).not.toHaveAttribute('min')
    expect(year).not.toHaveAttribute('step')
    expect(document.querySelector('input[type="number"]')).toBeNull()
  })

  it('says a year is enough when both the year and the date are empty', async () => {
    const { onSave } = renderStep('read')
    await userEvent.click(screen.getByRole('button', { name: 'Ebook' }))
    await save()
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent(NEED_A_DATE)
  })

  it('accepts a year alone', async () => {
    const { onSave } = renderStep('read')
    await userEvent.type(screen.getByLabelText('Year'), '2019')
    await userEvent.click(screen.getByRole('button', { name: 'Paperback' }))
    await userEvent.click(screen.getByRole('radio', { name: '5 stars' }))
    await save()
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ year: 2019, rating: 5, format: 'paperback' })
  })

  it.each([[String(1900)], [String(THIS_YEAR)]])('accepts the boundary year %s', async (year) => {
    const { onSave } = renderStep('read', 'ebook')
    await userEvent.type(screen.getByLabelText('Year'), year)
    await save()
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ year: Number(year) }))
  })

  it.each([['1899'], [String(THIS_YEAR + 1)], ['19'], ['abcd'], ['20.5'], ['-200']])(
    'refuses the year %s',
    async (year) => {
      const { onSave } = renderStep('read', 'ebook')
      await userEvent.type(screen.getByLabelText('Year'), year)
      await save()
      expect(onSave).not.toHaveBeenCalled()
      expect(screen.getByRole('alert')).toHaveTextContent(`Enter a year between 1900 and ${THIS_YEAR}.`)
    },
  )

  it('sends only the exact date when both a year and a date are given', async () => {
    const { onSave } = renderStep('read', 'ebook')
    await userEvent.type(screen.getByLabelText('Year'), '2019')
    setDate('2021-03-04')
    await save()
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ date_completed: '2021-03-04', rating: null, format: 'ebook' })
  })

  it('will not save without a format', async () => {
    const { onSave } = renderStep('read', null)
    await userEvent.type(screen.getByLabelText('Year'), '2019')
    await save()
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('Choose a format.')
  })
})

describe('FinishStep — shared', () => {
  it('Cancel reports a cancel and saves nothing', async () => {
    const { onSave, onCancel } = renderStep('finished', 'ebook')
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onCancel).toHaveBeenCalledOnce()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('shows a failure handed down from the server', () => {
    renderStep('finished', 'ebook', { error: 'That book has moved since this page loaded.' })
    expect(screen.getByRole('alert')).toHaveTextContent('That book has moved since this page loaded.')
  })

  it('disables its controls and says Saving… while the save is in flight', () => {
    renderStep('read', null, { busy: true })
    expect(screen.getByRole('button', { name: 'Saving…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled()
    expect(screen.getByLabelText('Year')).toBeDisabled()
    expect(screen.getByRole('radio', { name: '4 stars' })).toBeDisabled()
  })
})
