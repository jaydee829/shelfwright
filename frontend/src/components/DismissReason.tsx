import { useEffect, useRef, useState } from 'react'
import {
  choiceLabel,
  notedText,
  oneThingChoices,
  sameReason,
  type DismissReasonValue,
  type ReasonBook,
} from '../lib/dismissReason'
import { DOUBLE_TAP_MS } from './StarRating'
import './steps.css'
import './DismissReason.css'

/* #372 MOCK-UP: the optional reason after "Not for me", as the design on #372 words it. Not
 * mounted in the app; only the QC harness's mock page (qc-not-for-me.tsx) renders it. It is
 * presentational (the saved reason, the save in flight and the failure come in as props), so the
 * card's real PR can reuse it once the store and API exist. */

const tapTime = () => Date.now()

function Chip({
  label,
  aria,
  pressed,
  saving,
  disabled,
  focusKey,
  onPick,
}: {
  label: string
  aria?: string
  pressed: boolean
  saving: boolean
  disabled: boolean
  focusKey?: string
  onPick: () => void
}) {
  return (
    <button
      type="button"
      className={`choice${pressed ? ' on' : ''}`}
      aria-pressed={pressed}
      aria-label={aria}
      data-focus={focusKey}
      disabled={disabled}
      onClick={onPick}
    >
      {saving ? 'Saving…' : label}
    </button>
  )
}

export default function DismissReason({
  book,
  value,
  saving,
  error,
  onChoose,
  onAddToHistory,
  addedToHistory = false,
}: {
  book: ReasonBook
  /** The reason saved for this row, or null for none given. */
  value: DismissReasonValue | null
  /** The reason being saved right now: the chips are disabled and this one reads "Saving…". */
  saving: DismissReasonValue | null
  error: string | null
  onChoose: (value: DismissReasonValue) => void
  /** "I've read it" only: opens the existing finish step. */
  onAddToHistory?: () => void
  addedToHistory?: boolean
}) {
  const [stage, setStage] = useState<'reasons' | 'thing'>('reasons')
  const [changing, setChanging] = useState(false)
  // A saved reason closes the chips; a failed one leaves them for another try.
  const [shownValue, setShownValue] = useState(value)
  if (!sameReason(shownValue, value)) {
    setShownValue(value)
    setChanging(false)
    setStage('reasons')
  }

  const rootRef = useRef<HTMLDivElement>(null)
  const focusNext = useRef<string | null>(null)
  // Each tap puts other controls where the tapped one was, so the second half of a double tap
  // would land on one of them. As with the stars, a tap this soon after the last is a slip.
  const lastTap = useRef(0)

  const busy = saving !== null
  const showingNoted = value !== null && !changing

  useEffect(() => {
    const sel = focusNext.current
    if (!sel) return
    focusNext.current = null
    rootRef.current?.querySelector<HTMLElement>(sel)?.focus()
  }, [stage, changing, showingNoted])

  function tap(focus: string, fn: () => void) {
    const now = tapTime()
    if (now - lastTap.current < DOUBLE_TAP_MS) return
    lastTap.current = now
    focusNext.current = focus
    fn()
  }
  function pick(v: DismissReasonValue) {
    tap('[data-focus="change"]', () => onChoose(v))
  }
  const state = (v: DismissReasonValue) => ({
    pressed: changing && sameReason(value, v),
    saving: sameReason(saving, v),
    disabled: busy,
  })

  let line
  if (showingNoted) {
    line = (
      <>
        <span className="dismiss-reason__noted">{notedText(value)}</span>
        {value.reason === 'read_elsewhere' && addedToHistory && (
          <span className="dismiss-reason__noted">Added to your History.</span>
        )}
        <button
          type="button"
          className="link-btn"
          data-focus="change"
          aria-label={`Change the reason for ${book.title}`}
          onClick={() => tap('[data-focus="first"]', () => setChanging(true))}
        >
          Change
        </button>
        {value.reason === 'read_elsewhere' && !addedToHistory && onAddToHistory && (
          <button type="button" className="link-btn link-btn--accent" onClick={onAddToHistory}>
            Add it to your History
          </button>
        )}
      </>
    )
  } else if (stage === 'thing') {
    line = (
      <>
        <span className="dismiss-reason__q">What put you off?</span>
        <span className="choices" role="group" aria-label={`What put you off ${book.title}?`}>
          {oneThingChoices(book).map((about, i) => (
            <Chip
              key={`${about.what}:${about.name}`}
              label={choiceLabel(about, book.authors.length)}
              aria={about.what === 'author' || about.what === 'narrator' ? `The ${about.what}, ${about.name}` : undefined}
              focusKey={i === 0 ? 'first' : undefined}
              {...state({ reason: 'one_thing', about })}
              onPick={() => pick({ reason: 'one_thing', about })}
            />
          ))}
          <button
            type="button"
            className="link-btn"
            disabled={busy}
            onClick={() => tap('[data-focus="something"]', () => setStage('reasons'))}
          >
            Back
          </button>
        </span>
      </>
    )
  } else {
    line = (
      <>
        <span className="dismiss-reason__q">Why? <span className="opt">optional</span></span>
        <span className="choices" role="group" aria-label={`Why is ${book.title} not for you? Optional`}>
          <Chip label="Not my kind of book" focusKey="first" {...state({ reason: 'kind' })} onPick={() => pick({ reason: 'kind' })} />
          <button
            type="button"
            className={`choice${changing && value?.reason === 'one_thing' ? ' on' : ''}`}
            data-focus="something"
            disabled={busy}
            onClick={() => tap('[data-focus="first"]', () => setStage('thing'))}
          >
            Something about this one
          </button>
          <Chip label="I've read it" {...state({ reason: 'read_elsewhere' })} onPick={() => pick({ reason: 'read_elsewhere' })} />
        </span>
      </>
    )
  }

  return (
    <div ref={rootRef} className="dismiss-reason">
      {line}
      {/* Present from the first render, so a screen reader announces each change of the line. */}
      <span className="sr-only" role="status">
        {busy ? 'Saving the reason…' : showingNoted ? notedText(value) : ''}
      </span>
      {error && <p className="dismiss-reason__error" role="alert">{error}</p>}
    </div>
  )
}
