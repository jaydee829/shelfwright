import { useState, type FormEvent } from 'react'
import { addToRead, serverMessage, type ToReadEntry } from '../api/client'
import './AddToReadForm.css'

/** "Add a book" on the To Read tab: a title and an author, resolved against the catalog
 *  (and the wider world) by the server. Nothing is logged as read. */
export default function AddToReadForm({
  onAdded,
  onCancel,
}: {
  onAdded: (entry: ToReadEntry) => void
  onCancel: () => void
}) {
  const [title, setTitle] = useState('')
  const [author, setAuthor] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const canSubmit = title.trim() !== '' && author.trim() !== '' && !busy

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!canSubmit) return
    setBusy(true)
    setError(null)
    try {
      onAdded(await addToRead({ title: title.trim(), author: author.trim() }))
    } catch (err) {
      // the server's own sentence for a book it could not find; a plain retry line otherwise
      setError(serverMessage(err, "Couldn't add that book — try again."))
      setBusy(false)
    }
  }

  return (
    <form className="add-form" onSubmit={submit} aria-label="Add a book to your To Read list">
      <label>
        Title
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoComplete="off" autoFocus disabled={busy} maxLength={500} />
      </label>
      <label>
        Author
        <input value={author} onChange={(e) => setAuthor(e.target.value)} autoComplete="off" disabled={busy} maxLength={500} />
      </label>
      <button className="btn" type="submit" disabled={!canSubmit}>
        {busy ? 'Finding…' : 'Add'}
      </button>
      <button className="btn btn--ghost" type="button" onClick={onCancel} disabled={busy}>
        Cancel
      </button>
      {error && (
        <p className="inline-error add-form__error" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}
