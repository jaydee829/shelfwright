import { useImperativeHandle, useRef, useState, type KeyboardEvent, type Ref } from 'react'
import { starCount } from '../lib/ratingWords'
import LineIcon from './LineIcon'
import './StarRating.css'

/** A second tap on the same star this soon is a slip, not a wish to clear the rating. */
export const DOUBLE_TAP_MS = 700
/** RatingsProvider puts the text with this id on the page once, for every group of stars. */
export const STAR_HELP_ID = 'star-help'

const MOVES: Record<string, number> = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 }

interface Tap {
  star: number
  itemKey: string | undefined
  at: number
}

/** Whether a tap is one more of a run of taps on the same star of the same thing. Counted from the
 *  last tap, not the first, so a long run stays one tap. */
function isSlip(last: Tap | null, star: number, itemKey: string | undefined): boolean {
  return last !== null && last.star === star && last.itemKey === itemKey && Date.now() - last.at < DOUBLE_TAP_MS
}

export interface StarRatingHandle {
  focus: () => void
}

/** Five stars to tap. Tapping the chosen star again clears the rating.
 *
 *  A radio group with one difference: the arrow keys move the focus and choose nothing, because
 *  in History and on the rating screen every choice is a save. Space, Enter or 1 to 5 choose. */
export default function StarRating({
  label,
  value,
  onPick,
  failed = false,
  disabled = false,
  itemKey,
  ref,
}: {
  label: string
  value: number | null
  /** False when the choice was not taken: the tap then counts for nothing, nor as a first tap. */
  onPick: (value: number | null) => boolean | void
  /** The rating shown is not saved. */
  failed?: boolean
  disabled?: boolean
  /** Names what is rated, where one group serves one book after another. */
  itemKey?: string
  ref?: Ref<StarRatingHandle>
}) {
  const stars = useRef<(HTMLButtonElement | null)[]>([])
  const lastTap = useRef<Tap | null>(null)
  // The star the arrow keys have reached; null while the focus is elsewhere.
  const [reached, setReached] = useState<number | null>(null)
  const [pressed, setPressed] = useState<{ star: number; itemKey?: string } | null>(null)
  const [movedOver, setMovedOver] = useState(itemKey)

  const home = value ?? 1
  const tabStop = reached ?? home

  const focusStar = (star: number) => stars.current[star - 1]?.focus()
  useImperativeHandle(ref, () => ({ focus: () => stars.current[home - 1]?.focus() }), [home])

  function pick(next: number | null): boolean {
    if (onPick(next) === false) return false
    setPressed(next === null ? null : { star: next, itemKey })
    return true
  }

  function onKeyDown(e: KeyboardEvent) {
    if (disabled || e.ctrlKey || e.metaKey || e.altKey) return
    // A held Enter key clicks again and again, also when the focus came here only while it was down.
    if (e.repeat && (e.key === 'Enter' || e.key === ' ')) return e.preventDefault()
    if (e.key in MOVES) focusStar(((tabStop - 1 + MOVES[e.key] + 5) % 5) + 1)
    else if (e.key === 'Home') focusStar(1)
    else if (e.key === 'End') focusStar(5)
    else if (/^[1-5]$/.test(e.key)) {
      const star = Number(e.key)
      // One press is one rating, also when the group has gone on to another book since.
      if (star !== value && !e.repeat) {
        focusStar(star)
        pick(star)
      }
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      if (value !== null) pick(null)
    } else return
    e.preventDefault()
  }

  return (
    <span
      className={`rate${failed ? ' is-failed' : ''}${movedOver === itemKey ? '' : ' still'}`}
      role="radiogroup"
      aria-label={label}
      aria-describedby={STAR_HELP_ID}
      onKeyDown={onKeyDown}
      onPointerMove={() => setMovedOver(itemKey)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setReached(null)
      }}
    >
      {[1, 2, 3, 4, 5].map((star) => {
        const just = pressed?.star === star && pressed.itemKey === itemKey
        return (
          <button
            key={star}
            ref={(el) => {
              stars.current[star - 1] = el
            }}
            type="button"
            role="radio"
            className={`star${value !== null && star <= value ? ' on' : ''}${just ? ' just' : ''}`}
            aria-label={starCount(star)}
            aria-checked={star === value}
            tabIndex={star === tabStop ? 0 : -1}
            disabled={disabled}
            onFocus={() => setReached(star)}
            onClick={() => {
              if (isSlip(lastTap.current, star, itemKey) || pick(star === value ? null : star))
                lastTap.current = { star, itemKey, at: Date.now() }
            }}
          >
            <LineIcon name="star" size={26} />
          </button>
        )
      })}
    </span>
  )
}
