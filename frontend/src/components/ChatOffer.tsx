import type { RefObject } from 'react'
import { Link } from 'react-router'
import type { OfferWords } from '../lib/chatOffer'
import './ChatOffer.css'

/** The key section's own address (#192, slice 4): the Settings page opens scrolled to it, focus on its heading. */
export const KEY_SETTINGS_PATH = '/settings/claude-key'

interface ChatOfferProps {
  /** What failed, what the reader can do, and which way on beside the standard model (`chatOfferWords`). */
  words: OfferWords
  /** Held while a turn is running, so a second press cannot send the message twice. */
  disabled: boolean
  onRetry: () => void
  onStandard: () => void
  /** Set to the first control, so the view can put focus back on it after a press that failed again. */
  firstRef?: RefObject<HTMLElement | null>
}

/** Under a message whose turn Claude could not start (#190, ADR-148; a reader's own key: #192): what failed, and the
 *  reader's ways on. No other model answers unless the reader presses "Answer with the standard model". Only the
 *  sentence is in the live region, so it is announced once, without the button names. */
export default function ChatOffer({ words, disabled, onRetry, onStandard, firstRef }: ChatOfferProps) {
  const first = (el: HTMLElement | null) => {
    if (firstRef) firstRef.current = el
  }
  const { action } = words
  return (
    <div className="chat-offer">
      <div role="alert">
        <p className="chat-offer__what">{words.sentence}</p>
        <p className="chat-offer__hint">{words.hint}</p>
      </div>
      <div className="chat-offer__actions">
        {action === 'retry' && (
          <button ref={first} type="button" className="btn" onClick={onRetry} disabled={disabled}>
            Try again
          </button>
        )}
        {action === 'settings' && (
          // A link, not a button: it goes to a page. Held like the buttons while a turn runs.
          <Link
            ref={first}
            to={KEY_SETTINGS_PATH}
            className="btn"
            aria-disabled={disabled || undefined}
            onClick={(e) => {
              if (disabled) e.preventDefault()
            }}
          >
            Open Settings
          </Link>
        )}
        <button
          ref={action === 'none' ? first : undefined}
          type="button"
          className={action === 'none' ? 'btn' : 'btn btn--ghost'}
          onClick={onStandard}
          disabled={disabled}
        >
          Answer with the standard model
        </button>
      </div>
    </div>
  )
}
