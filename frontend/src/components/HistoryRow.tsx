import { memo, useEffect, useRef, type KeyboardEvent } from 'react'
import { flushSync } from 'react-dom'
import type { HistoryItem } from '../api/client'
import type { RatingState } from '../lib/ratingStore'
import { capitalised, entryLabel, readName } from '../lib/ratingWords'
import { useIsLastRated, useRating, useRatings } from '../lib/useRatings'
import BookChips from './BookChips'
import LineIcon from './LineIcon'
import SeriesLine from './SeriesLine'
import StarRating, { type StarRatingHandle } from './StarRating'

/** One read in the History list, with its stars. Memoised, and each row listens for its own
 *  rating only: a long history is a few thousand stars, and a tap must not redraw them all. */
const HistoryRow = memo(function HistoryRow({
  entry,
  sameTitle,
  menuOpen,
  onMenu,
  onEdit,
  onDelete,
}: {
  entry: HistoryItem
  /** A book of another series in the list has this title: the row's buttons name the series too. */
  sameTitle: boolean
  menuOpen: boolean
  /** Open this row's menu, or close the open one with null. */
  onMenu: (id: string | null) => void
  onEdit: (entry: HistoryItem) => void
  onDelete: (entry: HistoryItem) => void
}) {
  const { store } = useRatings()
  const given = useRating(entry.id)
  // A skip is an answer to the rating screen's question; in the list the book has no rating.
  const state = given?.skipped ? undefined : given
  const isLast = useIsLastRated(entry.id)
  const stars = useRef<StarRatingHandle>(null)
  const kebab = useRef<HTMLButtonElement>(null)

  const value = state ? state.value : entry.rating
  const label = entryLabel(entry, sameTitle)
  const read = readName(entry)

  /** Undo and Try again leave the page as they are pressed, so the focus goes to the stars, on the
   *  rating they show afterwards. */
  function toStarsAfter(change: () => void) {
    flushSync(change)
    stars.current?.focus()
  }

  const undoButton = (
    <button type="button" className="link-btn" aria-label={`Undo: ${label}`} onClick={() => toStarsAfter(() => store.undo(entry.id))}>
      Undo
    </button>
  )

  return (
    <li className="history-item">
      <div className="book-card history-row">
        <div className="history-main">
          <span className="history-title">{entry.title}</span>
          <span className="history-authors">{entry.authors.join(', ')}</span>
          <SeriesLine series={entry.series} />
        </div>
        <div className="history-meta">
          <StarRating
            ref={stars}
            label={`Rating for ${label} by ${entry.authors.join(' and ')}`}
            value={value}
            failed={state?.status === 'failed'}
            onPick={(n) => store.rate(entry, n)}
          />
          {state?.status === 'saving' && state.slow && <span className="rate-note">Saving…</span>}
          {state?.status === 'saved' && isLast && (
            <span className="rate-note">
              <LineIcon name="check" size={16} />
              <span className="word">{savedWord(state)}</span>
              {state.undo !== undefined && undoButton}
            </span>
          )}
          <span className="rate-facts">
            {entry.format && <span className="history-format">{entry.format}</span>}
            {entry.date_completed && <span className="history-date">{entry.date_completed}</span>}
            {read && <span className="history-read">{capitalised(read)}</span>}
          </span>
          {state?.status === 'failed' && (
            <div className="rate-problem" role="alert">
              <span>Not saved.</span>
              <button
                type="button"
                className="link-btn"
                aria-label={`Try again: ${label}`}
                onClick={() => toStarsAfter(() => store.retry([entry.id]))}
              >
                Try again
              </button>
              {undoButton}
            </div>
          )}
          {state?.status === 'gone' && (
            <div className="rate-problem" role="alert">
              Not saved. This book is no longer in your History.
            </div>
          )}
        </div>
        <BookChips genre={entry.genre} tropes={entry.tropes} />
      </div>
      <div className="history-actions">
        <button
          ref={kebab}
          type="button"
          className="kebab"
          aria-label={`Actions for ${label}`}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          onClick={(e) => {
            e.stopPropagation() // the list closes an open menu on any other click
            onMenu(menuOpen ? null : entry.id)
          }}
        >
          ⋮
        </button>
        {menuOpen && (
          <RowMenu
            onClose={() => {
              onMenu(null)
              kebab.current?.focus()
            }}
            commands={[
              ['Edit', () => onEdit({ ...entry, rating: value })],
              ...(value === null ? [] : [['Clear rating', () => store.rate(entry, null)] as Command]),
              ['Delete', () => onDelete(entry)],
            ]}
          />
        )}
      </div>
    </li>
  )
})

export default HistoryRow

function savedWord(state: RatingState): string {
  if (state.undone) return 'Undone'
  return state.value === null ? 'Cleared' : 'Saved'
}

type Command = [name: string, run: () => void]

function RowMenu({ commands, onClose }: { commands: Command[]; onClose: () => void }) {
  const menu = useRef<HTMLDivElement>(null)
  useEffect(() => {
    menu.current?.querySelector('button')?.focus()
  }, [])

  function onKeyDown(e: KeyboardEvent) {
    const items = [...menu.current!.querySelectorAll('button')]
    const at = items.indexOf(document.activeElement as HTMLButtonElement)
    if (e.key === 'Escape') onClose()
    else if (e.key === 'ArrowDown') items[(at + 1) % items.length].focus()
    else if (e.key === 'ArrowUp') items[(at - 1 + items.length) % items.length].focus()
    else return
    e.preventDefault()
  }

  return (
    <div ref={menu} className="row-menu" role="menu" onKeyDown={onKeyDown} onClick={(e) => e.stopPropagation()}>
      {commands.map(([name, run]) => (
        <button
          key={name}
          type="button"
          role="menuitem"
          onClick={() => {
            onClose()
            run()
          }}
        >
          {name}
        </button>
      ))}
    </div>
  )
}
