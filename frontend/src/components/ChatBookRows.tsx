import { useEffect, useRef, useState } from 'react'
import {
  ApiError,
  dismissPitch,
  removeToRead,
  saveToReadByPitch,
  undismissPitch,
  type ChatRec,
} from '../api/client'
import LineIcon from './LineIcon'
import SeriesLine from './SeriesLine'
import './steps.css'
import './ChatBookRows.css'

/** What a row shows. `savedHere` is a save made on this row in this visit, which is the only
 *  one that offers Undo: a book that was already on the list when the reply loaded is the
 *  reader's list to manage, not this row's. */
type View =
  | { state: 'none' }
  | { state: 'savedHere'; entryId: string }
  | { state: 'saved' | 'reading' | 'finished' | 'dismissed' }

type Pending = 'save' | 'dismiss' | 'undo' | null

const STATE_LABEL = {
  saved: 'On your list',
  reading: 'Reading now',
  finished: 'Finished',
} as const

/** The year in an ISO date ("2021-05-03" → "2021"); null for anything else. */
function finishedYear(isoDate: ChatRec['finished_on']): string | null {
  const match = typeof isoDate === 'string' ? /^(\d{4})-\d{2}-\d{2}/.exec(isoDate) : null
  return match ? match[1] : null
}

function BookRow({ item }: { item: ChatRec }) {
  // The row owns its state after the first render. Its parent rebuilds message objects while a
  // reply streams, and a row must not forget a tap because of that; rows are keyed by pitch id.
  const [view, setView] = useState<View>({ state: item.state })
  const [pending, setPending] = useState<Pending>(null)
  const [error, setError] = useState<string | null>(null)
  // A second tap can land before the disabled state has rendered; the ref closes that gap.
  const inFlight = useRef(false)
  const rowRef = useRef<HTMLDivElement>(null)
  const refocus = useRef(false)

  // An action replaces the control that was tapped (Save becomes "Saved" and Undo), which
  // would drop keyboard focus to the page. Move it to the row's new control, or to its
  // state label when the row has none left.
  useEffect(() => {
    if (!refocus.current) return
    refocus.current = false
    const row = rowRef.current
    const target = row?.querySelector<HTMLElement>('button') ?? row?.querySelector<HTMLElement>('.book-row__state')
    target?.focus()
  }, [view])

  async function run(kind: Exclude<Pending, null>, failure: string, action: () => Promise<View>, on409?: View) {
    if (inFlight.current) return
    inFlight.current = true
    setPending(kind)
    setError(null)
    try {
      const next = await action()
      refocus.current = true
      setView(next)
    } catch (e) {
      if (on409 && e instanceof ApiError && e.status === 409) {
        refocus.current = true
        setView(on409)
      } else setError(failure)
    } finally {
      inFlight.current = false
      setPending(null)
    }
  }

  const save = () =>
    run('save', "Couldn't save. Try again.", async () => {
      const entry = await saveToReadByPitch(item.pitch_id)
      // Already being read: the save found that entry, and removing it is not this row's Undo.
      if (entry.state === 'reading') return { state: 'reading' }
      // Found already on the list, saved after this reply loaded (another tab, #309): not this
      // row's save either. Only the server can tell; the entry's state and source cannot.
      return entry.created ? { state: 'savedHere', entryId: entry.id } : { state: 'saved' }
    })

  const dismiss = () =>
    run(
      'dismiss',
      "Couldn't update. Try again.",
      async () => ({ state: (await dismissPitch(item.pitch_id)).state }),
      // The server refuses to dismiss a book that is on the list: show the list state instead.
      { state: 'saved' },
    )

  const undoSave = (entryId: string) =>
    run('undo', "Couldn't undo. Try again.", async () => {
      await removeToRead(entryId)
      return { state: 'none' }
    })

  const undoDismiss = () =>
    run('undo', "Couldn't undo. Try again.", async () => ({ state: (await undismissPitch(item.pitch_id)).state }))

  const busy = pending !== null
  const authors = item.authors.join(', ')
  const rereadYear = finishedYear(item.finished_on)
  let actions
  if (view.state === 'none') {
    actions = (
      <div className="book-row__actions is-choice">
        <button type="button" className="link-btn" onClick={() => void dismiss()} disabled={busy} aria-label={`Not for me: ${item.title}`}>
          Not for me
        </button>
        <button type="button" className="btn" onClick={() => void save()} disabled={busy} aria-label={`Save ${item.title} to To Read`}>
          {pending === 'save' ? 'Saving…' : (<><LineIcon name="plus" size={14} />Save</>)}
        </button>
      </div>
    )
  } else if (view.state === 'savedHere') {
    const entryId = view.entryId
    actions = (
      <div className="book-row__actions">
        <span className="book-row__state" role="status" tabIndex={-1}><LineIcon name="check" size={16} />Saved</span>
        <button type="button" className="link-btn" onClick={() => void undoSave(entryId)} disabled={busy} aria-label={`Undo saving ${item.title}`}>
          Undo
        </button>
      </div>
    )
  } else if (view.state === 'dismissed') {
    actions = (
      <div className="book-row__actions">
        <span className="book-row__state" role="status" tabIndex={-1}>Not for me</span>
        <button type="button" className="link-btn" onClick={() => void undoDismiss()} disabled={busy} aria-label={`Undo Not for me: ${item.title}`}>
          Undo
        </button>
      </div>
    )
  } else {
    actions = (
      <div className="book-row__actions">
        <span className="book-row__state" role="status" tabIndex={-1}>
          <LineIcon name={view.state === 'finished' ? 'check' : 'bookmark'} size={16} />
          {STATE_LABEL[view.state]}
        </span>
      </div>
    )
  }

  return (
    <div
      ref={rowRef}
      className={`book-row${view.state === 'dismissed' ? ' is-dismissed' : ''}${view.state === 'none' ? ' is-undecided' : ''}`}
    >
      <div className="book-row__main">
        {/* Clipped by CSS only; `title` keeps the whole text of each reachable. On desktop the
            two share one line ("Title · Author", the separator is CSS). On phones this wrapper
            dissolves and they are two lines, with the actions beside one or the other
            depending on `is-undecided` (ChatBookRows.css). */}
        <span className="book-row__title book-row__clip" title={item.title}>{item.title}</span>
        {authors && <span className="book-row__author book-row__clip" title={authors}>{authors}</span>}
      </div>
      {/* These two come before the actions in the DOM, so they are read with the book; CSS draws each
          on a line of its own below them. The re-read is stated from the reader's history, not from
          the reply (#282). */}
      <SeriesLine series={item.series} />
      {rereadYear && (
        <span className="book-row__reread"><LineIcon name="retry" size={14} />Re-read · finished {rereadYear}</span>
      )}
      {actions}
      {error && <p className="book-row__error" role="alert">{error}</p>}
    </div>
  )
}

/** The books the Librarian presented in one reply, each with one-tap Save / Not for me
 *  (GH #163). No action here sends a chat message or calls a model. */
export default function ChatBookRows({ items }: { items: ChatRec[] }) {
  if (items.length === 0) return null
  return (
    <div className="chat-books" role="group" aria-label="Books in this reply">
      {items.map((item) => (
        <BookRow key={item.pitch_id} item={item} />
      ))}
    </div>
  )
}
