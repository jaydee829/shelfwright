import { useId, useState, type FormEvent } from 'react'
import type { BookFormat, FinishInput } from '../api/client'
import { todayLocal } from '../lib/bookFormat'
import { FormatChoices } from './FormatStep'
import './steps.css'

const NEED_A_DATE = 'A year is enough — add one, or pick the exact date.'
const EARLIEST_YEAR = 1900

function Stars({ value, onChange, disabled }: { value: number; onChange: (n: number) => void; disabled?: boolean }) {
  return (
    <span className="stars" role="group" aria-label="Rating">
      {[1, 2, 3, 4, 5].map((n) => (
        <button
          key={n}
          type="button"
          className={n <= value ? 'on' : ''}
          aria-label={`${n} star${n > 1 ? 's' : ''}`}
          aria-pressed={n === value}
          disabled={disabled}
          // tapping the current rating clears it: the rating is optional
          onClick={() => onChange(n === value ? 0 : n)}
        >
          ★
        </button>
      ))}
    </span>
  )
}

/** The date-and-rating step that ends a book, shared by To Read and History.
 *
 *  `finished` — the reader was tracking it: the date defaults to today, and the format is
 *  asked only when the entry has none (an imported currently-reading book).
 *  `read` — "I read this", never tracked: no default date, a year alone is enough, and the
 *  format is required. */
export default function FinishStep({
  mode,
  entryFormat,
  onSave,
  onCancel,
  busy,
  error,
}: {
  mode: 'finished' | 'read'
  entryFormat: BookFormat | null
  onSave: (input: FinishInput) => void
  onCancel: () => void
  busy?: boolean
  /** A failure from the server, shown in place of the step's own validation message. */
  error?: string | null
}) {
  const ids = useId()
  const [date, setDate] = useState(mode === 'finished' ? todayLocal() : '')
  const [year, setYear] = useState('')
  const [rating, setRating] = useState(0)
  const [format, setFormat] = useState<BookFormat | null>(entryFormat)
  const [problem, setProblem] = useState<string | null>(null)

  const asksFormat = mode === 'read' || entryFormat === null
  const today = todayLocal()
  const thisYear = Number(today.slice(0, 4))

  function submit(e: FormEvent) {
    e.preventDefault()
    const input: FinishInput = { rating: rating || null }
    const typedYear = year.trim()
    if (date) {
      // exact date wins over a year typed beside it
      if (date > today) return setProblem('That date is in the future.')
      input.date_completed = date
    } else if (mode === 'read' && typedYear) {
      const y = Number(typedYear)
      if (!/^\d{4}$/.test(typedYear) || y < EARLIEST_YEAR || y > thisYear)
        return setProblem(`Enter a year between ${EARLIEST_YEAR} and ${thisYear}.`)
      input.year = y
    } else {
      return setProblem(mode === 'read' ? NEED_A_DATE : 'Pick the date you finished it.')
    }
    if (asksFormat) {
      if (!format) return setProblem('Choose a format.')
      input.format = format
    }
    setProblem(null)
    onSave(input)
  }

  const shown = problem ?? error ?? null

  return (
    <form className="finish-step" data-step={mode} onSubmit={submit} noValidate>
      {mode === 'finished' ? (
        <div className="step-row">
          <label htmlFor={`${ids}-date`}>
            <span className="step-q">Finished on</span>
          </label>
          <input
            id={`${ids}-date`}
            type="date"
            value={date}
            max={today}
            disabled={busy}
            onChange={(e) => setDate(e.target.value)}
          />
        </div>
      ) : (
        <div className="step-row">
          <span className="step-q step-q--lead">When did you finish it?</span>
          {/* each label wraps together with its field, so a narrow card never parts them */}
          <span className="step-field">
            <label htmlFor={`${ids}-year`}>Year</label>
            {/* text + inputMode, not type=number: no stepper arrows (which start at 1900) */}
            <input
              id={`${ids}-year`}
              className="step-year"
              type="text"
              inputMode="numeric"
              autoComplete="off"
              maxLength={4}
              placeholder="e.g. 2019"
              value={year}
              disabled={busy}
              onChange={(e) => setYear(e.target.value)}
            />
          </span>
          <span className="step-field">
            <label htmlFor={`${ids}-date`}>
              or exact date <span className="opt">optional</span>
            </label>
            <input
              id={`${ids}-date`}
              type="date"
              value={date}
              max={today}
              disabled={busy}
              onChange={(e) => setDate(e.target.value)}
            />
          </span>
        </div>
      )}
      <div className="step-row">
        <span className="step-inline">
          Rating <span className="opt">optional</span>
          <Stars value={rating} onChange={setRating} disabled={busy} />
        </span>
      </div>
      {asksFormat && (
        <div className="step-row">
          <span className="step-inline">Format</span>
          <FormatChoices selected={format} onPick={setFormat} disabled={busy} />
        </div>
      )}
      {shown && (
        <div className="step-row step-error" role="alert">
          {shown}
        </div>
      )}
      <div className="step-row">
        <button type="submit" className="btn" disabled={busy}>
          {busy ? 'Saving…' : 'Save to History'}
        </button>
        <button type="button" className="link-btn" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </form>
  )
}
