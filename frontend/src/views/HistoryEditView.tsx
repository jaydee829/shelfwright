import { useState, type FormEvent } from 'react'
import { Navigate, useLocation, useNavigate, useParams } from 'react-router'
import { ApiError, updateHistory, type HistoryItem } from '../api/client'
import SeriesLine from '../components/SeriesLine'
import StarRating from '../components/StarRating'
import { useRatings } from '../lib/useRatings'
import './HistoryEditView.css'

export default function HistoryEditView() {
  const { id } = useParams()
  const navigate = useNavigate()
  const row = (useLocation().state as HistoryItem | null) ?? null
  const { store } = useRatings()
  const [rating, setRating] = useState(row?.rating ?? null)
  const [dateFinished, setDateFinished] = useState(row?.date_completed ?? '')
  const [notes, setNotes] = useState(row?.notes ?? '')
  const [format, setFormat] = useState(row?.format ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (!row || !id) return <Navigate to="/history" replace />

  async function onSubmit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const body: Parameters<typeof updateHistory>[1] = {
        rating,
        date_completed: dateFinished || null,
        notes: notes.trim() || null,
      }
      if (format && format !== row!.format) body.format = format
      // A rating just given in the list may still be on its way, and must not land after this one.
      await store.whenSent(id as string)
      const before = store.get(id as string)
      await updateHistory(id as string, body)
      // What the list remembers is older than this form, unless the reader has gone back there and
      // rated the book since.
      if (store.get(id as string) === before) store.forget(id as string)
      navigate('/history')
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setError(err.detail)
      else setError("Couldn't save those changes — try again.")
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="history-edit">
      <h2>Edit read</h2>
      <p className="history-edit-context">
        <strong>{row.title}</strong>
        <br />
        {row.authors.join(', ')}
        {row.format ? ` · ${row.format}` : ''}
        <SeriesLine series={row.series} />
      </p>
      <form onSubmit={onSubmit} className="history-edit-form">
        <label>
          Format
          <select value={format} onChange={(e) => setFormat(e.target.value)}>
            {!row.format && <option value="">—</option>}
            <option value="ebook">ebook</option>
            <option value="audiobook">audiobook</option>
            <option value="paperback">paperback</option>
            <option value="hardcover">hardcover</option>
          </select>
        </label>
        <div className="rating-field">
          <span aria-hidden="true">Rating</span>
          <StarRating label="Rating" value={rating} onPick={setRating} disabled={busy} />
        </div>
        <label>
          Date finished
          <input
            type="date"
            value={dateFinished}
            onChange={(e) => setDateFinished(e.target.value)}
            max={new Date().toLocaleDateString('en-CA')}
            required
          />
        </label>
        <label>
          Notes
          <textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={3} />
        </label>
        <div className="history-edit-actions">
          <button type="submit" className="btn" disabled={busy}>Save changes</button>
          <button type="button" className="btn btn--ghost" onClick={() => navigate('/history')} disabled={busy}>Cancel</button>
        </div>
      </form>
      {error && <p className="history-edit-error">{error}</p>}
    </div>
  )
}
