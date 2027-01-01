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
        {action === 'settings' && (
          // A link, not a button: it goes to a page. In a new tab, because the stopped message lives only on this
          // screen (nothing was stored) and leaving the Chat tab resets it; back here, "Try again" sends it. Held like
          // the buttons while a turn runs.
          <Link
            ref={first}
            to={KEY_SETTINGS_PATH}
            target="_blank"
            rel="noopener noreferrer"
            className="btn"
            aria-disabled={disabled || undefined}
            onClick={(e) => {
              if (disabled) e.preventDefault()
            }}
          >
            Open Settings<span className="sr-only"> (opens in a new tab)</span>
          </Link>
        )}
        {(action === 'retry' || action === 'settings') && (
          <button
            ref={action === 'retry' ? first : undefined}
            type="button"
            className={action === 'retry' ? 'btn' : 'btn btn--ghost'}
            onClick={onRetry}
            disabled={disabled}
          >
            Try again
          </button>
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
