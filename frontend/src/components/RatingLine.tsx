import type { Ref } from 'react'
import { Link } from 'react-router'
import type { RatingCounts } from '../api/client'
import { notSavedYet, plural } from '../lib/ratingWords'
import { useRatingStore } from '../lib/useRatings'
import LineIcon from './LineIcon'

/** The line is for "many": below this the stars in the list are enough. */
const MANY = 5

/** The quiet lines above the books: ratings from the rating screen that did not save, what the
 *  reader has just rated there, or how many books have no rating and the way to rate them. */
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
  const stuck = store.unsaved().filter((s) => s.fromScreen)
  // The server still counts a book whose answer it has not got; to the reader it is done.
  const left = Math.max(0, (counts?.unrated ?? 0) - stuck.length)
  const done = store.visitRated
  return (
    <>
      {stuck.length > 0 && (
        <p className="rate-line rate-problem" role="alert">
          {notSavedYet(stuck)}
          <button type="button" className="link-btn" onClick={() => store.retry(stuck.map((s) => s.entry.id))}>
            Try again
          </button>
        </p>
      )}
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
    <Link ref={ref} to="/history/rate" className="btn btn--ghost history-import-link">
      <LineIcon name="star" size={18} className="history-import-icon" />
      Rate past books
    </Link>
  )
}
