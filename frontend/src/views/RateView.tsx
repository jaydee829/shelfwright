import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { useNavigate } from 'react-router'
import { getBooksToRate, type BooksToRate, type HistoryItem } from '../api/client'
import BookChips from '../components/BookChips'
import LineIcon from '../components/LineIcon'
import LoadError from '../components/LoadError'
import StarRating, { type StarRatingHandle } from '../components/StarRating'
import { hasUsedRatingScreen, rememberRatingScreenUsed } from '../lib/ratingPrefs'
import type { RatingState, RatingStore } from '../lib/ratingStore'
import { articled, capitalised, monthYear, notSavedYet, plural, starCount } from '../lib/ratingWords'
import { useLoad } from '../lib/useLoad'
import { useRatings, useRatingStore } from '../lib/useRatings'
import './HistoryView.css'
import './RateView.css'

/** Books asked for at a time. */
export const PAGE = 20
/** More are fetched once this few are still to come, so the reader never waits for them. */
const REFILL_AT = 5
/** Long enough to see what was chosen before the next book comes up. */
export const NEXT_BOOK_MS = 700
/** A star tapped this soon after a book appears was meant for the one before: a slow double tap
 *  would otherwise rate a book the reader has not seen. */
export const SETTLE_MS = 300
/** How long to wait for answers still being saved before asking for a list they change. */
const SAVES_GRACE_MS = 2000

/** Rate past books, one at a time (GH #334). */
export default function RateView() {
  const [visit, setVisit] = useState({ n: 0, again: false })
  return <Visit key={visit.n} again={visit.again} onAgain={() => setVisit((v) => ({ n: v.n + 1, again: true }))} />
}

/** One run through the books without a rating or, with `again`, through the skipped ones. */
function Visit({ again, onAgain }: { again: boolean; onAgain: () => void }) {
  const { store } = useRatings()
  const load = useLoad(
    useCallback(async () => {
      const grace = new Promise((resolve) => setTimeout(resolve, SAVES_GRACE_MS))
      await Promise.race([store.whenAllSent(), grace])
      return getBooksToRate(PAGE, 0, again)
    }, [store, again]),
  )
  useEffect(() => {
    store.setVisitRated(0)
    store.forgetLast()
  }, [store])

  if (load.failed) return <LoadError what="the books to rate" onRetry={load.retry} />
  if (load.data === null) return <p>Loading…</p>
  return <Deck first={load.data} again={again} onAgain={onAgain} />
}

/** The rating to show for a book: the one given here, saved or not, before the server's. */
const ratingOf = (store: RatingStore, book: HistoryItem) => {
  const given = store.get(book.id)
  return given ? given.value : book.rating
}

/** Books this device has no answer for. The server still lists one whose answer is not saved. */
const unanswered = (store: RatingStore, books: HistoryItem[], again: boolean) =>
  books.filter((b) => ratingOf(store, b) === null && (again || !store.get(b.id)?.skipped))

/** The next books that are not in the queue yet, and whether the server has no others.
 *
 *  Answered books leave the server's list, so the next ones are at its start. Books passed over a
 *  second time (`again`) do not, nor do those whose answer is not saved yet: then a page can hold
 *  nothing new, and the one after it is asked for. */
async function booksAfter(queue: HistoryItem[], store: RatingStore, again: boolean) {
  const known = new Set(queue.map((b) => b.id))
  for (let offset = 0; ; offset += PAGE) {
    const { books } = await getBooksToRate(PAGE, offset, again)
    const fresh = unanswered(store, books, again).filter((b) => !known.has(b.id))
    const complete = books.length < PAGE
    if (fresh.length > 0 || complete) return { fresh, complete }
  }
}

type What = 'rated' | 'cleared' | 'skipped' | 'was-skipped'

interface DeckState {
  queue: HistoryItem[]
  at: number
  /** Which way the book on show came in: from the next (1), the one before (-1), or neither (0),
   *  when the screen itself has just opened: at the start, or back from its end. */
  came: 1 | -1 | 0
  /** The first answer or step has been made, so the introduction gives way to the last answer. */
  started: boolean
  line: { book: HistoryItem; what: What } | null
  /** Rated, and skipped, in this visit. */
  rated: ReadonlySet<string>
  skippedHere: ReadonlySet<string>
  /** Skipped now, in this visit or before it. */
  skipped: ReadonlySet<string>
  /** While the next book is on its way the buttons stay as they were before the tap. */
  held: { hasRating: boolean; answered: boolean } | null
  /** The server has no book that is not in the queue. */
  complete: boolean
}

const having = (set: ReadonlySet<string>, id: string) => new Set(set).add(id)
const without = (set: ReadonlySet<string>, id: string) => new Set([...set].filter((x) => x !== id))

function Deck({ first, again, onAgain }: { first: BooksToRate; again: boolean; onAgain: () => void }) {
  const { say } = useRatings()
  const store = useRatingStore()
  const navigate = useNavigate()
  const [cameBack] = useState(() => hasUsedRatingScreen() && first.rated > 0)
  const [deck, setDeck] = useState<DeckState>(() => {
    const queue = unanswered(store, first.books, again)
    return {
      queue, at: 0, came: 0, started: false, line: null, rated: new Set(), skippedHere: new Set(),
      skipped: new Set(again ? queue.map((b) => b.id) : []), held: null, complete: first.books.length < PAGE,
    }
  })
  const [moreFailed, setMoreFailed] = useState(false)
  const stars = useRef<StarRatingHandle>(null)
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const shownAt = useRef(0)
  const fetching = useRef(false)

  const { queue, at, held, line } = deck
  const book = queue[at] as HistoryItem | undefined
  const rating = book ? ratingOf(store, book) : null
  const skipped = book !== undefined && rating === null && deck.skipped.has(book.id)
  const { hasRating, answered } = held ?? { hasRating: rating !== null, answered: rating !== null || skipped }

  const ratedHere = [...deck.rated].filter((id) => store.get(id)?.status !== 'gone').length
  useEffect(() => store.setVisitRated(ratedHere), [store, ratedHere])

  useEffect(() => () => clearTimeout(timer.current), [])

  // ---- more books ----
  const refill = useCallback(() => {
    if (fetching.current) return
    fetching.current = true
    booksAfter(queue, store, again)
      .then(({ fresh, complete }) => {
        fetching.current = false
        setMoreFailed(false)
        setDeck((d) => ({
          ...d, complete, queue: [...d.queue, ...fresh],
          skipped: again ? new Set([...d.skipped, ...fresh.map((b) => b.id)]) : d.skipped,
        }))
      })
      .catch(() => {
        fetching.current = false
        setMoreFailed(true)
      })
  }, [queue, again, store])
  useEffect(() => {
    if (!deck.complete && queue.length - at <= REFILL_AT) refill()
    // `refill` changes with the queue only; a failed one is tried again at the next step.
  }, [deck.complete, queue.length, at, refill])

  // ---- answers ----
  function step(by: 1 | -1, what?: What) {
    clearTimeout(timer.current)
    setDeck((d) => {
      const next = Math.max(0, d.at + by)
      const there = d.queue[next] as HistoryItem | undefined
      const wasSkipped = by < 0 && there && d.skipped.has(there.id) && ratingOf(store, there) === null
      const line = what ? { book: d.queue[d.at], what } : wasSkipped ? { book: there, what: 'was-skipped' as const } : null
      return { ...d, at: next, came: by, started: true, held: null, line }
    })
  }

  function rate(value: number | null) {
    if (!book) return
    clearTimeout(timer.current)
    rememberRatingScreenUsed()
    store.rate(book, value, { fromScreen: true })
    if (value === null) {
      setDeck((d) => ({
        ...d, started: true, held: null, line: { book, what: 'cleared' }, rated: without(d.rated, book.id),
      }))
      say(`${book.title}: rating cleared.`)
      return
    }
    setDeck((d) => ({
      ...d, rated: having(d.rated, book.id), skipped: without(d.skipped, book.id),
      skippedHere: without(d.skippedHere, book.id), held: { hasRating, answered },
    }))
    timer.current = setTimeout(() => step(1, 'rated'), NEXT_BOOK_MS)
  }

  function skip() {
    if (!book) return
    rememberRatingScreenUsed()
    store.skip(book)
    setDeck((d) => ({ ...d, skipped: having(d.skipped, book.id), skippedHere: having(d.skippedHere, book.id) }))
    step(1, 'skipped')
  }

  // ---- a book has come up ----
  const ended = !book && deck.complete
  const heading = useRef<HTMLHeadingElement>(null)
  useLayoutEffect(() => {
    shownAt.current = Date.now()
    window.scrollTo(0, 0)
    if (ended || deck.came === 0) heading.current?.focus({ preventScroll: true })
    if (ended || !book || deck.came === 0) return
    const focused = document.activeElement
    // The stars stay where they are, but the focus belongs on the new book's rating, or on its
    // first star; and a button that has just been disabled cannot keep it.
    if (focused?.closest('.rate') || (at === 0 && !focused?.closest('.quick-buttons button:enabled'))) stars.current?.focus()
    const before = line ? `${sentence(line.what, line.book, store)}${deck.came > 0 ? ' Next: ' : ' '}` : ''
    say(`${before}${book.title} by ${book.authors.join(' and ')}.`)
    // One announcement and one look at the focus per book, not per change of what is shown of it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [at, ended, book?.id])

  const done = () => void navigate('/history', { state: { focusHeading: true } })
  const stuck = store.unsaved()
  const unsaved = stuck.length > 0 && (
    <p className="is-problem" role="alert">
      {stuck.length === 1 ? `Not saved: ${stuck[0].entry.title}. ` : `${notSavedYet(stuck)} `}
      <button type="button" className="link-btn" onClick={() => store.retry(stuck.map((s) => s.entry.id))}>
        Try again
      </button>
    </p>
  )

  if (ended) {
    const open = queue.filter((b) => ratingOf(store, b) === null && !deck.skipped.has(b.id)).length
    const skippedInQueue = queue.filter((b) => ratingOf(store, b) === null && deck.skipped.has(b.id)).length
    return (
      <End
        heading={heading}
        empty={queue.length === 0}
        rated={ratedHere}
        skipped={deck.skippedHere.size}
        open={open}
        skippedInAll={first.skipped - (again ? queue.length : 0) + skippedInQueue}
        unsaved={unsaved}
        onDone={done}
        onBack={() => setDeck((d) => ({ ...d, at: d.queue.length - 1, came: 0, line: null }))}
        onAgain={onAgain}
      />
    )
  }

  return (
    <section className="quick quick--one">
      <header className="view-head">
        <h2 ref={heading} className="view-title" tabIndex={-1}>
          Rate past books
        </h2>
        <button type="button" className="btn btn--ghost" onClick={done}>
          Done
        </button>
      </header>
      <div className="quick-status">
        {/* not while the next book is on its way: a line more would move the stars under the thumb */}
        {(deck.started || !held) && unsaved}
        {deck.started ? (
          line && <LastAnswer line={line} state={store.get(line.book.id)} store={store} />
        ) : (
          <Introduction again={again} ratedBefore={cameBack ? first.rated : 0} />
        )}
      </div>
      {book ? (
        <>
          <div className="quick-stage">
            <BookCard key={book.id} book={book} came={deck.came} />
          </div>
          <div className="quick-panel">
            <StarRating
              ref={stars}
              label={`Rating for ${book.title} by ${book.authors.join(' and ')}`}
              itemKey={book.id}
              value={rating}
              failed={store.get(book.id)?.status === 'failed'}
              onPick={(value) => {
                if (deck.came === 0 || Date.now() - shownAt.current >= SETTLE_MS) rate(value)
              }}
            />
            <div className="quick-ends" aria-hidden="true">
              <span>Did not like it</span>
              <span className="now">{rating !== null ? starCount(rating) : skipped && 'Skipped'}</span>
              <span>Loved it</span>
            </div>
            <div className="quick-buttons">
              <button type="button" className="btn btn--ghost" disabled={at === 0} onClick={() => step(-1)}>
                Back
              </button>
              {hasRating && (
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => {
                    flushSync(() => rate(null)) // the focus goes to the first star, not the one cleared
                    stars.current?.focus()
                  }}
                >
                  Clear
                </button>
              )}
              <button
                type="button"
                className="btn btn--ghost grow"
                onClick={() => {
                  if (held) step(1, 'rated')
                  else if (answered) step(1)
                  else skip()
                }}
              >
                {answered ? 'Next book' : "Don't remember, skip"}
              </button>
            </div>
          </div>
        </>
      ) : moreFailed ? (
        <p className="inline-error" role="alert">
          Couldn't load more books.{' '}
          <button type="button" className="btn btn--ghost" onClick={refill}>
            Try again
          </button>
        </p>
      ) : (
        <p role="status">Loading more books…</p>
      )}
    </section>
  )
}

function Introduction({ again, ratedBefore }: { again: boolean; ratedBefore: number }) {
  const tap = 'Tap a star and the next book comes up. Every tap is saved, so stop whenever you like.'
  if (again) return <p>These are the books you skipped. {tap}</p>
  if (ratedBefore > 0)
    return (
      <>
        <p>
          <strong>You have rated {plural(ratedBefore, 'book')} so far.</strong> You carry on where you stopped.
        </p>
        <p>{tap}</p>
      </>
    )
  return (
    <>
      <p>
        <strong>Ratings teach the Librarian what you like and what you do not.</strong> {tap}
      </p>
      <p>Recent books come first, with one by each author before a second.</p>
    </>
  )
}

/** What was done with a book, in words that are true now: its rating may have changed since. */
function sentence(what: What, book: HistoryItem, store: RatingStore): string {
  if (what === 'was-skipped') return 'You skipped this book.'
  if (what === 'skipped') return `Skipped ${book.title}.`
  const rating = ratingOf(store, book)
  return rating === null ? `${book.title}: rating cleared.` : `${book.title}: ${starCount(rating)}.`
}

function LastAnswer({ line, state, store }: {
  line: { book: HistoryItem; what: What }
  state: RatingState | undefined
  store: RatingStore
}) {
  const { book, what } = line
  // A failed one is in the line above this, with its Try again.
  if (state?.status === 'failed') return null
  if (state?.status === 'gone')
    return <p className="is-problem">Not saved: {book.title} is no longer in your History.</p>
  if (what === 'was-skipped') return <p className="quick-saved">You skipped this book. Tap a star to rate it after all.</p>
  if (what === 'skipped')
    return <p className="quick-saved">Skipped {book.title}. It will not come up again unless you ask.</p>
  if (state?.status === 'saving')
    return (
      <p className="quick-saved">
        {state.slow ? `Saving ${book.title}. You can carry on.` : sentence(what, book, store)}
      </p>
    )
  return (
    <p className="quick-saved">
      <LineIcon name="check" size={16} />
      <span>
        {sentence(what, book, store)}
        {ratingOf(store, book) !== null && ' Saved.'}
      </span>
    </p>
  )
}

function BookCard({ book, came }: { book: HistoryItem; came: DeckState['came'] }) {
  const finished = book.date_completed ? `finished in ${monthYear(book.date_completed)}` : ''
  const reads = book.read_count ?? 1
  const times = reads === 2 ? 'twice' : `${reads} times`
  return (
    <article className={`book-card quick-card${came > 0 ? ' next' : came < 0 ? ' prev' : ''}`}>
      <h3 className="quick-title">{book.title}</h3>
      <div className="quick-author">{book.authors.join(', ')}</div>
      <p className="quick-when">
        {reads > 1
          ? `You have read this ${times}. The rating is for your latest read, ${
              book.format ? `${articled(book.format)} ` : ''
            }${finished}.`
          : capitalised([book.format, finished].filter(Boolean).join(', '))}
      </p>
      {book.tropes && book.tropes.length > 0 && <BookChips genre={book.genre} tropes={book.tropes} />}
    </article>
  )
}

function End({ heading, empty, rated, skipped, open, skippedInAll, unsaved, onDone, onBack, onAgain }: {
  heading: React.Ref<HTMLHeadingElement>
  /** There was no book to ask about at all. */
  empty: boolean
  rated: number
  skipped: number
  /** Books that came up and were given no answer. */
  open: number
  skippedInAll: number
  unsaved: ReactNode
  onDone: () => void
  onBack: () => void
  onAgain: () => void
}) {
  const did =
    rated > 0
      ? `You rated ${plural(rated, 'book')}${skipped > 0 ? ` and skipped ${skipped}` : ''}.`
      : skipped > 0
        ? `You skipped ${plural(skipped, 'book')}.`
        : 'You rated no books this time.'
  return (
    <section className="quick quick-end">
      <header className="view-head">
        <h2 ref={heading} className="view-title" tabIndex={-1}>
          {empty ? 'No books to rate' : 'That was the last book'}
        </h2>
      </header>
      <div className="quick-status">{unsaved}</div>
      <p className="lead">{empty ? 'Every book in your History has a rating or was skipped.' : did}</p>
      {open > 0 && (
        <p>
          {plural(open, 'book')} had no answer. {open === 1 ? 'It comes' : 'They come'} up again next time.
        </p>
      )}
      {rated > 0 && <p>The Librarian takes your ratings into account from your next request.</p>}
      <p>You can change any rating in History. When you finish a new book, you can rate it then.</p>
      <div className="quick-buttons">
        <button type="button" className="btn" onClick={onDone}>
          Back to History
        </button>
        {!empty && (
          <button type="button" className="btn btn--ghost" onClick={onBack}>
            Back to the last book
          </button>
        )}
        {skippedInAll > 0 && (
          <button type="button" className="btn btn--ghost" onClick={onAgain}>
            {skippedInAll === 1 ? 'See the skipped book again' : `See the ${skippedInAll} skipped books again`}
          </button>
        )}
      </div>
    </section>
  )
}
