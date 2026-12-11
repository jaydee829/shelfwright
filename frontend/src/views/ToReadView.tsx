import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router'
import {
  getAvailability,
  getToRead,
  restoreToRead,
  serverMessage,
  type BookAvailability,
  type FinishResult,
  type ToReadEntry,
} from '../api/client'
import AddToReadForm from '../components/AddToReadForm'
import LineIcon from '../components/LineIcon'
import LoadError from '../components/LoadError'
import ToReadCard from '../components/ToReadCard'
import { computeNewIds, hasVisited, markSeen } from '../lib/lastVisit'
import { useLoad } from '../lib/useLoad'
import './HistoryView.css'
import './ToReadView.css'

const SEEN_KEY = 'toread'

/** What is left where a card was, until the reader leaves the tab. */
interface Trace {
  kind: 'removed' | 'finished'
  alreadyLogged?: boolean
  undoing?: boolean
  error?: string
  /** The undo was refused for good (the book is on the list again): no more Undo. */
  final?: boolean
}

interface Item {
  entry: ToReadEntry
  /** Where the card sits; a trace stays in the section its card was in. */
  section: 'reading' | 'saved'
  trace?: Trace
}

interface Shelf {
  items: Item[]
  newIds: Set<string>
}

const sectionOf = (entry: ToReadEntry): Item['section'] => (entry.state === 'reading' ? 'reading' : 'saved')

// "New since last visit" is measured here and frozen with the list, so the markers survive
// whatever the reader does on this visit. The ids are marked seen only once the list has
// rendered (an effect in the view): a load whose result is thrown away — a superseded
// attempt, React's development double-run — must not use up the markers.
async function loadShelf(): Promise<Shelf> {
  const list = await getToRead()
  const entries = [...list.reading, ...list.saved]
  // A first visit has no "last visit" to be new since. Without this, every book the
  // migration carried over from Picks would be flagged New at once on rollout day.
  const newIds = hasVisited(SEEN_KEY) ? computeNewIds(SEEN_KEY, entries.map((e) => e.id)) : new Set<string>()
  return { items: entries.map((entry) => ({ entry, section: sectionOf(entry) })), newIds }
}

function TraceLine({ item, onUndo }: { item: Item; onUndo: () => void }) {
  const { entry, trace } = item
  if (!trace) return null
  return (
    <div className="ghost-line" role="status">
      <span>
        {trace.kind === 'removed' ? 'Removed ' : 'Finished '}
        <em>{entry.title}</em>
        {trace.kind === 'removed'
          ? '.'
          : trace.alreadyLogged
            ? ' — it was already in your History for that date.'
            : ' — it’s in your History now.'}
      </span>
      {trace.kind === 'removed' && !trace.final && (
        <button className="link-btn link-btn--accent" onClick={onUndo} disabled={trace.undoing}>
          Undo
        </button>
      )}
      {trace.kind === 'finished' && (
        <Link className="link-btn link-btn--accent" to="/history">
          See History
        </Link>
      )}
      {trace.error && (
        <span className="ghost-line__error" role="alert">
          {trace.error}
        </span>
      )}
    </div>
  )
}

export default function ToReadView() {
  const shelf = useLoad(loadShelf)
  const [avail, setAvail] = useState<Record<string, BookAvailability>>({})
  const [adding, setAdding] = useState(false)

  const items = shelf.data?.items ?? null
  const newIds = shelf.data?.newIds

  // Availability is fetched when the SET of books changes (first load, a book added) — not
  // when one is started, removed or finished, which leave the set as it was.
  const workIdsKey = useMemo(() => (items ? [...new Set(items.map((i) => i.entry.work_id))].sort().join(',') : ''), [items])
  useEffect(() => {
    if (!workIdsKey) return
    let live = true
    getAvailability(workIdsKey.split(','))
      .then((a) => {
        if (live) setAvail(a)
      })
      .catch(() => {
        /* links-only fallback: leave avail as it was */
      })
    return () => {
      live = false
    }
  }, [workIdsKey])

  const idsKey = useMemo(() => (items ? items.map((i) => i.entry.id).join(',') : null), [items])
  useEffect(() => {
    // also on an empty list: the visit itself is what later entries are "new since"
    if (idsKey !== null) markSeen(SEEN_KEY, idsKey ? idsKey.split(',') : [])
  }, [idsKey])

  function patch(id: string, change: (item: Item) => Item) {
    shelf.update((cur) => ({ ...cur, items: cur.items.map((i) => (i.entry.id === id ? change(i) : i)) }))
  }

  function onChange(entry: ToReadEntry) {
    // A book just started goes to the top of Reading now; one put back keeps its place.
    shelf.update((cur) => {
      const rest = cur.items.filter((i) => i.entry.id !== entry.id)
      const moved: Item = { entry, section: sectionOf(entry) }
      if (moved.section === 'reading') return { ...cur, items: [moved, ...rest] }
      return { ...cur, items: cur.items.map((i) => (i.entry.id === entry.id ? moved : i)) }
    })
  }

  function onRemoved(entry: ToReadEntry) {
    patch(entry.id, (i) => ({ ...i, trace: { kind: 'removed' } }))
  }

  function onFinished(result: FinishResult) {
    patch(result.entry.id, (i) => ({ ...i, trace: { kind: 'finished', alreadyLogged: result.already_logged } }))
  }

  async function undo(id: string) {
    patch(id, (i) => ({ ...i, trace: { kind: 'removed', undoing: true } }))
    try {
      const entry = await restoreToRead(id)
      patch(id, () => ({ entry, section: sectionOf(entry) }))
    } catch (err) {
      // A refusal (the book was saved again meanwhile) is final, so the Undo goes away
      // with it; anything else can be tried again.
      const final = (err as { status?: number } | null)?.status === 409
      const error = final ? 'That book is already back on your list.' : serverMessage(err, "Couldn't undo that — try again.")
      patch(id, (i) => ({ ...i, trace: { kind: 'removed', error, final } }))
    }
  }

  function onAdded(entry: ToReadEntry) {
    setAdding(false)
    shelf.update((cur) => {
      const item: Item = { entry, section: sectionOf(entry) }
      // Adding a book that is already on the list returns that entry: show it where it is.
      if (cur.items.some((i) => i.entry.id === entry.id))
        return { ...cur, items: cur.items.map((i) => (i.entry.id === entry.id ? item : i)) }
      return { items: [item, ...cur.items], newIds: new Set(cur.newIds).add(entry.id) }
    })
  }

  if (shelf.failed) return <LoadError what="your To Read list" onRetry={shelf.retry} />
  if (items === null || !newIds) return <p>Loading…</p>

  const reading = items.filter((i) => i.section === 'reading')
  const saved = items.filter((i) => i.section === 'saved')
  const live = (list: Item[]) => list.filter((i) => !i.trace).length
  const count = live(items)

  const renderItem = (item: Item) =>
    item.trace ? (
      <TraceLine key={item.entry.id} item={item} onUndo={() => void undo(item.entry.id)} />
    ) : (
      <ToReadCard
        key={item.entry.id}
        entry={item.entry}
        isNew={item.entry.state === 'saved' && newIds.has(item.entry.id)}
        availability={avail[item.entry.work_id]}
        onChange={onChange}
        onRemoved={onRemoved}
        onFinished={onFinished}
      />
    )

  return (
    <div>
      <header className="view-head">
        <h2>To Read</h2>
        <span className="view-head__summary">
          {count} {count === 1 ? 'book' : 'books'}
        </span>
        <span className="view-head__spacer" />
        <button
          className="btn btn--ghost head-btn"
          aria-expanded={adding}
          onClick={() => setAdding((open) => !open)}
        >
          <LineIcon name="add" size={18} />
          Add a book
        </button>
      </header>
      {adding && <AddToReadForm onAdded={onAdded} onCancel={() => setAdding(false)} />}

      {reading.length > 0 && (
        <>
          <h3 className="section-head">Reading now</h3>
          <div className="rec-list">{reading.map(renderItem)}</div>
          <h3 className="section-head">On the list</h3>
        </>
      )}
      <div className="rec-list">{saved.map(renderItem)}</div>

      {count === 0 ? (
        <div className="history-empty">
          <LineIcon name="bookmark" size={56} className="history-empty-seal" />
          <h2 className="history-empty-title">Nothing saved yet</h2>
          <p className="history-empty-body">Ask the Librarian in Chat, or add a book you’ve found.</p>
          <div className="toread-empty-actions">
            <Link to="/" className="btn toread-empty-link">
              Ask the Librarian
            </Link>
            <button className="btn btn--ghost" onClick={() => setAdding(true)}>
              Add a book
            </button>
          </div>
        </div>
      ) : (
        live(saved) === 0 && (
          <p className="placeholder-note">
            Nothing else saved — ask the Librarian in Chat, or add a book you’ve found.
          </p>
        )
      )}
    </div>
  )
}
