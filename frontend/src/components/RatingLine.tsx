import type { Ref } from 'react'
import { Link } from 'react-router'
import type { RatingCounts } from '../api/client'
import { noLongerThere, notSavedYet, plural } from '../lib/ratingWords'
import type { RatingState } from '../lib/ratingStore'
import { useRatingStore } from '../lib/useRatings'
import LineIcon from './LineIcon'

/** The line is for "many": below this the stars in the list are enough. */
const MANY = 5

/** Ratings that did not save and that no row says so of: those from the rating screen, and those
 *  given in a row that is no longer in the list, because a search was cleared or begun, or because
 *  the reader left the page and the row is on a later one. One whose book was deleted elsewhere is
 *  named, and cannot be tried again. */
export function UnsavedLine({ listed, onRetry }: {
  /** The entries whose rows are on show; null while the list is being fetched. */
  listed: ReadonlySet<string> | null
  /** Called as the line goes, and with it the button that has the focus. */
  onRetry: () => void
}) {
  const store = useRatingStore()
  const noRow = (s: RatingState) => listed !== null && !listed.has(s.entry.id)
  const stuck = store.unsaved().filter((s) => s.fromScreen || noRow(s))
  const lost = store.lost().filter(noRow)
  return (
    <>
      {lost.length > 0 && (
        <p className="rate-line rate-problem" role="alert">
          {noLongerThere(lost.map((s) => s.entry))}
        </p>
      )}
      {stuck.length > 0 && (
        <p className="rate-line rate-problem" role="alert">
          {notSavedYet(stuck)}
          <button
            type="button"
            className="link-btn"
            onClick={() => {
              store.retry(stuck.map((s) => s.entry.id))
              onRetry()
            }}
          >
            Try again
          </button>
        </p>
      )}
    </>
  )
}

/** The quiet line above the books: what the reader has just rated on the rating screen, or how many
 *  books have no rating and the way to rate them. */
export function RatingLines({
  counts,
  hidden,
  onHide,
}: {
  counts: RatingCounts | null
  /** The reader chose the button beside "Import history" over the line. */
  hidden: boolean
  onHide: () => void
}) {
  const store = useRatingStore()
  // The server still counts a book whose answer it has not got; to the reader it is done.
  const stuck = store.unsaved().filter((s) => s.fromScreen).length
  const left = Math.max(0, (counts?.unrated ?? 0) - stuck)
  const done = store.visitRated
  return (
    <>
      {done > 0 ? (
        <div className="rate-line">
          <p>
            You rated {plural(done, 'book')}.{left > 0 && ` ${left} ${left === 1 ? 'is' : 'are'} left to rate.`}
          </p>
          {left > 0 && !hidden && (
            <div className="rate-line-actions">
              <Link to="/history/rate" className="link-btn link-btn--accent">
                Carry on rating
              </Link>
            </div>
          )}
        </div>
      ) : (
        !hidden &&
        counts !== null &&
        left >= MANY && (
          <section className="rate-line" aria-label="Books without a rating">
            <p>
              {counts.skipped > 0 ? `${left} books are left to rate.` : `${left} books have no rating.`} Ratings teach
              the Librarian what you like and what you do not.
            </p>
            <div className="rate-line-actions">
              <Link to="/history/rate" className="link-btn link-btn--accent">
                Rate past books
              </Link>
              <button type="button" className="link-btn" onClick={onHide}>
                Hide
              </button>
            </div>
          </section>
        )
      )}
    </>
  )
}

/** The line, once hidden: a button in the header while any book is left to rate. */
export function RatingButton({ ref }: { ref?: Ref<HTMLAnchorElement> }) {
  return (
    <Link
      ref={ref}
      to="/history/rate"
      className="btn btn--ghost history-import-link"
      onKeyDown={(e) => {
        // "Hide" hands the focus over while its Enter key may still be down, and Firefox opens a link
        // at the key's repeats too.
        if (e.repeat && e.key === 'Enter') e.preventDefault()
      }}
    >
      <LineIcon name="star" size={18} className="history-import-icon" />
      Rate past books
    </Link>
  )
}
