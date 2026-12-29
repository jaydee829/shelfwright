import { useCallback, useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { Link, useLocation, useNavigate } from 'react-router'
import {
  deleteHistory,
  finishToRead,
  getHistory,
  getRatingCounts,
  getToRead,
  serverMessage,
  type FinishInput,
  type HistoryItem,
  type RatingCounts,
  type ToReadEntry,
} from '../api/client'
import BookChips from '../components/BookChips'
import FinishStep from '../components/FinishStep'
import HistoryRow from '../components/HistoryRow'
import LineIcon from '../components/LineIcon'
import LoadError from '../components/LoadError'
import { RatingButton, RatingLines, UnsavedLine } from '../components/RatingLine'
import SeriesLine from '../components/SeriesLine'
import { formatLabel, localDate } from '../lib/bookFormat'
import { isRatingLineHidden, rememberRatingLineHidden } from '../lib/ratingPrefs'
import type { RatingStore } from '../lib/ratingStore'
import { sharedTitles } from '../lib/ratingWords'
import { useLoad } from '../lib/useLoad'
import { useRatings } from '../lib/useRatings'
import '../components/ToReadCard.css'
import './HistoryView.css'

const PAGE_SIZE = 50
/** Typing pauses this long before the server is asked, so a word is one request, not one per key. */
const SEARCH_DEBOUNCE_MS = 300
/** Matches the server's cap; longer text would be rejected with a 422. */
const SEARCH_MAX_CHARS = 200

interface SearchResults {
  items: HistoryItem[]
  hasMore: boolean
}

interface Shelf {
  items: HistoryItem[]
  hasMore: boolean
  /** Books in "Reading now" on the To Read list, shown above the log (GH #129). */
  reading: ToReadEntry[]
  /** How many books have no rating (GH #334); null while it is not known. */
  counts: RatingCounts | null
  /** `store.saves` when the counts were asked for: a later save has changed them. */
  countedAt: number
}

/** In-progress books are an addition to this page, not what it is for: if that call fails
 *  the reading log still loads, without them. */
async function loadReading(): Promise<ToReadEntry[]> {
  try {
    return (await getToRead()).reading
  } catch {
    return []
  }
}

/** The count, likewise: without it the page has no line about rating, and nothing else is lost. */
async function loadCounts(): Promise<RatingCounts | null> {
  try {
    return (await getRatingCounts()) ?? null
  } catch {
    return null
  }
}

/** History rows, compared with the ratings this page has saved or is saving: the newer wins. */
async function loadRows(store: RatingStore, ...page: Parameters<typeof getHistory>): Promise<HistoryItem[]> {
  const since = store.mark()
  const rows = await getHistory(...page)
  store.absorb(rows, since)
  return rows
}

async function loadFirstPage(store: RatingStore): Promise<Shelf> {
  const countedAt = store.saves
  const [page, reading, counts] = await Promise.all([loadRows(store, PAGE_SIZE, 0), loadReading(), loadCounts()])
  return { items: page, hasMore: page.length === PAGE_SIZE, reading, counts, countedAt }
}

/** The history row for a book just finished, built from the finish response. */
function finishedRow(entry: ToReadEntry, historyId: string, readNumber: number, input: FinishInput): HistoryItem {
  return {
    id: historyId,
    title: entry.title,
    series: entry.series,
    authors: entry.authors,
    date_completed: input.date_completed ?? null,
    rating: input.rating ?? null,
    format: input.format ?? entry.format,
    genre: entry.genres[0] ?? null,
    tropes: entry.tropes.slice(0, 3),
    // the newest read of the book, unless the reader set its date before an earlier one
    read_number: readNumber,
    read_count: readNumber,
  }
}

function InProgressRow({
  entry,
  onFinished,
}: {
  entry: ToReadEntry
  onFinished: (row: HistoryItem | null) => void
}) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function finish(input: FinishInput) {
    setBusy(true)
    setError(null)
    try {
      const result = await finishToRead(entry.id, input)
      // An already-logged read is in the log already; there is no new row to show.
      onFinished(
        result.already_logged || !result.history_id
          ? null
          : finishedRow(result.entry, result.history_id, result.read_number, input),
      )
    } catch (err) {
      setError(serverMessage(err, "Couldn't save that — try again."))
      setBusy(false)
    }
  }

  return (
    <li className="book-card history-row history-row--reading">
      <div className="prov-row">
        <span className="rec-badge inprogress">In progress</span>
      </div>
      <div className="history-main">
        <span className="history-title">{entry.title}</span>
        <span className="history-authors">{entry.authors.join(', ')}</span>
        <SeriesLine series={entry.series} />
      </div>
      <div className="history-meta">
        <span className="rate-facts">
          {entry.format && <span className="history-format">{formatLabel(entry.format)}</span>}
          {entry.started_at && <span className="history-date">Started {localDate(entry.started_at)}</span>}
        </span>
      </div>
      <BookChips genre={entry.genres[0]} tropes={entry.tropes.slice(0, 3)} />
      {open ? (
        <FinishStep
          mode="finished"
          entryFormat={entry.format}
          onSave={(input) => void finish(input)}
          onCancel={() => {
            setOpen(false)
            setError(null)
          }}
          busy={busy}
          error={error}
        />
      ) : (
        <div className="rec-actions">
          <button className="btn" onClick={() => setOpen(true)} aria-label={`Finished ${entry.title}`}>
            Finished
          </button>
        </div>
      )}
    </li>
  )
}

export default function HistoryView() {
  const navigate = useNavigate()
  const { store, say } = useRatings()
  const shelf = useLoad(useCallback(() => loadFirstPage(store), [store]))
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreFailed, setMoreFailed] = useState(false)
  const [menuFor, setMenuFor] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<HistoryItem | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Search (GH #107). `input` is what is typed; `query` is that text once typing has paused.
  // `results` is null while a query's first page is in flight (or failed), and unused when
  // `query` is empty, in which case the full shelf is shown.
  const [input, setInput] = useState('')
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SearchResults | null>(null)
  const [searchFailed, setSearchFailed] = useState(false)
  const [searchTry, setSearchTry] = useState(0)
  // Bumped whenever the query changes: a response for an older query sees a stale number and
  // is dropped, so a slow earlier search cannot overwrite a newer one.
  const searchGen = useRef(0)
  const [lineHidden, setLineHidden] = useState(isRatingLineHidden)
  const ratingButton = useRef<HTMLAnchorElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)

  // The number in the line changes with every rating saved, here or in the last moments of the
  // rating screen, and with a book added or removed. It is asked for again rather than worked
  // out: this page does not know whether another read of the book has a rating.
  const updateShelf = shelf.update
  const countsGen = useRef(0)
  const recount = useCallback(async () => {
    const gen = ++countsGen.current
    const counts = await loadCounts()
    if (counts && gen === countsGen.current) updateShelf((cur) => ({ ...cur, counts }))
  }, [updateShelf])
  useEffect(() => {
    let counted = store.saves
    return store.subscribe(() => {
      if (store.saves === counted) return
      counted = store.saves
      void recount()
    })
  }, [store, recount])
  // A save that landed while the page was loading: there was no page yet to count again for.
  const countedAt = shelf.data?.countedAt
  useEffect(() => {
    if (countedAt !== undefined && countedAt !== store.saves) void recount()
  }, [countedAt, store, recount])

  // "Saved" belongs to the rating just given on this page, not to one given before leaving it.
  useEffect(() => store.forgetLast(), [store])

  // Back from the rating screen, whose button took the focus with it.
  const { state: arrival } = useLocation() as { state: { focusHeading?: boolean } | null }
  const loaded = shelf.data !== null
  useEffect(() => {
    if (!loaded || !arrival?.focusHeading) return
    window.scrollTo(0, 0)
    heading.current?.focus({ preventScroll: true })
  }, [loaded, arrival])

  useEffect(() => {
    if (menuFor === null) return
    const close = () => setMenuFor(null)
    document.addEventListener('click', close)
    return () => document.removeEventListener('click', close)
  }, [menuFor])

  const editEntry = useCallback((h: HistoryItem) => void navigate(`/history/${h.id}/edit`, { state: h }), [navigate])

  useEffect(() => {
    const trimmed = input.trim()
    if (trimmed === query) return
    // Clearing is immediate; only typing waits.
    const wait = trimmed === '' ? 0 : SEARCH_DEBOUNCE_MS
    const timer = setTimeout(() => {
      // A new query starts from nothing: the old list is dropped, not appended to.
      setResults(null)
      setSearchFailed(false)
      setMoreFailed(false)
      setQuery(trimmed)
    }, wait)
    return () => clearTimeout(timer)
  }, [input, query])

  useEffect(() => {
    const gen = ++searchGen.current
    if (query === '') return
    loadRows(store, PAGE_SIZE, 0, query)
      .then((page) => {
        if (gen === searchGen.current) setResults({ items: page, hasMore: page.length === PAGE_SIZE })
      })
      .catch(() => {
        if (gen === searchGen.current) setSearchFailed(true)
      })
  }, [query, searchTry, store])

  // "Load more" and delete take turns (#105). The page is requested by offset, so a delete the
  // server applies while that request is in flight shifts every later row up by one and the page
  // would silently skip a row; the client cannot tell which of the two the server handled first.
  async function loadMore() {
    if (shelf.data === null || loadingMore || deleting) return
    const inSearch = query !== ''
    if (inSearch && results === null) return
    const gen = searchGen.current
    setLoadingMore(true)
    setMoreFailed(false)
    try {
      if (inSearch && results !== null) {
        const page = await loadRows(store, PAGE_SIZE, results.items.length, query)
        if (gen !== searchGen.current) return
        setResults((cur) => {
          if (cur === null) return cur
          const shown = new Set(cur.items.map((h) => h.id))
          return { items: [...cur.items, ...page.filter((h) => !shown.has(h.id))], hasMore: page.length === PAGE_SIZE }
        })
        return
      }
      const page = await loadRows(store, PAGE_SIZE, shelf.data.items.length)
      // Skip rows already shown: finishing an in-progress book while this page was in flight
      // adds a row on the server and shifts the page by one, so its first row can be one we have.
      shelf.update((cur) => {
        const shown = new Set(cur.items.map((h) => h.id))
        return { ...cur, items: [...cur.items, ...page.filter((h) => !shown.has(h.id))], hasMore: page.length === PAGE_SIZE }
      })
    } catch {
      if (gen === searchGen.current) setMoreFailed(true)
    } finally {
      setLoadingMore(false)
    }
  }

  async function doDelete() {
    if (!confirm || deleting || loadingMore) return
    setDeleting(true)
    setError(null)
    try {
      await deleteHistory(confirm.id)
      shelf.update((cur) => ({ ...cur, items: cur.items.filter((h) => h.id !== confirm.id) }))
      setResults((cur) => (cur === null ? cur : { ...cur, items: cur.items.filter((h) => h.id !== confirm.id) }))
      store.forget(confirm.id)
      setConfirm(null)
      void recount()
    } catch {
      setError("Couldn't delete that entry — try again.")
    } finally {
      setDeleting(false)
    }
  }

  /** A book was finished from its in-progress row: it leaves that row, and its new history
   *  row is shown at once — but only where it belongs. Pages are fetched by offset, so a row
   *  older than everything loaded so far is left for "Load more" to bring; inserting it here
   *  would make the next page skip a row. */
  function onFinished(entryId: string, row: HistoryItem | null) {
    void recount()
    shelf.update((cur) => {
      const reading = cur.reading.filter((e) => e.id !== entryId)
      if (row === null || !row.date_completed) return { ...cur, reading }
      const date = row.date_completed
      const at = cur.items.findIndex((h) => (h.date_completed ?? '') <= date)
      if (at === -1 && cur.hasMore) return { ...cur, reading }
      const items = [...cur.items]
      items.splice(at === -1 ? items.length : at, 0, row)
      return { ...cur, reading, items }
    })
  }

  if (shelf.failed) return <LoadError what="your reading history" onRetry={shelf.retry} />
  if (shelf.data === null) return <p>Loading…</p>
  const searching = query !== ''
  const items = searching ? (results?.items ?? []) : shelf.data.items
  const shared = sharedTitles(items)
  const hasMore = searching ? (results?.hasMore ?? false) : shelf.data.hasMore
  // In-progress books are not searched, so they step aside while a search is showing.
  const reading = searching ? [] : shelf.data.reading
  const awaitingResults = searching && results === null && !searchFailed
  const noMatches = searching && results !== null && results.items.length === 0
  const clearSearch = () => setInput('')
  if (shelf.data.items.length === 0 && shelf.data.reading.length === 0)
    return (
      <div className="history-empty">
        <LineIcon name="shelf" size={56} className="history-empty-seal" />
        <h2 className="history-empty-title">Your shelf is empty</h2>
        <p className="history-empty-body">
          Bring your reading history with you — import it in bulk to get personalised picks right away.
        </p>
        <Link to="/import" className="btn history-empty-cta">
          <LineIcon name="import" size={18} />
          Import your history
        </Link>
        <p className="history-empty-quiet">
          Or just{' '}
          <Link to="/add" className="history-empty-add">
            <LineIcon name="add" size={15} />
            Add a book
          </Link>{' '}
          and it'll show up here.
        </p>
      </div>
    )

  return (
    <div>
      <header className="view-head">
        <h2 ref={heading} className="view-title" tabIndex={-1}>
          History
        </h2>
        {lineHidden && (shelf.data.counts?.unrated ?? 0) > 0 && <RatingButton ref={ratingButton} />}
        <Link to="/import" className="btn btn--ghost history-import-link">
          <LineIcon name="import" size={18} className="history-import-icon" />
          Import history
        </Link>
      </header>
      <div className="history-search" role="search">
        <LineIcon name="search" size={18} className="history-search-icon" />
        <input
          type="search"
          className="history-search-input"
          aria-label="Search your history by title, author or series"
          placeholder="Search by title, author or series"
          value={input}
          maxLength={SEARCH_MAX_CHARS}
          autoComplete="off"
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') clearSearch()
          }}
        />
        {input !== '' && (
          <button type="button" className="history-search-clear" aria-label="Clear search" onClick={clearSearch}>
            <LineIcon name="close" size={16} />
          </button>
        )}
      </div>
      <UnsavedLine
        listed={awaitingResults ? null : new Set(items.map((h) => h.id))}
        onRetry={() => heading.current?.focus({ preventScroll: true })}
      />
      {input.trim() === '' && (
        <RatingLines
          counts={shelf.data.counts}
          hidden={lineHidden}
          onHide={() => {
            rememberRatingLineHidden()
            flushSync(() => setLineHidden(true)) // the button is on the page before it gets the focus
            ratingButton.current?.focus()
            say('Hidden. Rate past books is now a button beside Import history.')
          }}
        />
      )}
      {awaitingResults && (
        <p className="history-search-status" role="status">
          Searching…
        </p>
      )}
      {searchFailed && (
        <p className="inline-error inline-error--centered" role="alert">
          Couldn't search your history.{' '}
          <button type="button" className="btn btn--ghost" onClick={() => {
              setSearchFailed(false)
              setSearchTry((n) => n + 1)
            }}>
            Try again
          </button>
        </p>
      )}
      {noMatches && (
        <div className="history-search-empty" role="status">
          <p>No books match “{query}”.</p>
          <button type="button" className="btn btn--ghost" onClick={clearSearch}>
            Clear search
          </button>
        </div>
      )}
      <ul className="history-list">
        {reading.map((entry) => (
          <InProgressRow key={entry.id} entry={entry} onFinished={(row) => onFinished(entry.id, row)} />
        ))}
        {items.map((h) => (
          <HistoryRow
            key={h.id}
            entry={h}
            sameTitle={shared.has(h.title)}
            menuOpen={menuFor === h.id}
            onMenu={setMenuFor}
            onEdit={editEntry}
            onDelete={setConfirm}
          />
        ))}
      </ul>
      {hasMore && (
        <button className="btn btn--ghost history-load-more" onClick={() => void loadMore()} disabled={loadingMore || deleting}>
          {loadingMore ? 'Loading…' : 'Load more'}
        </button>
      )}
      {moreFailed && (
        <p className="inline-error inline-error--centered" role="alert">
          Couldn't load more of your history — try again.
        </p>
      )}
      {confirm && (
        <div className="confirm-backdrop" role="dialog" aria-modal="true" aria-label="Confirm delete">
          <div className="confirm-box">
            <p>
              Delete your read of "{confirm.title}"
              {confirm.date_completed ? ` finished ${confirm.date_completed}` : ''}?
              {/* two volumes can share the title as it is shown */}
              <SeriesLine series={confirm.series} /> This can't be undone.
            </p>
            {error && <p className="confirm-error">{error}</p>}
            <div className="confirm-actions">
              <button
                className="btn btn--ghost"
                onClick={() => {
                  setConfirm(null)
                  setError(null)
                }}
                disabled={deleting}
              >
                Cancel
              </button>
              <button className="btn btn--danger" onClick={() => void doDelete()} disabled={deleting || loadingMore}>
                {deleting ? 'Deleting…' : 'Delete entry'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
