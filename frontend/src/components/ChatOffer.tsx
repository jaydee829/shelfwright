import type { Ref } from 'react'
import './ChatOffer.css'

interface ChatOfferProps {
  /** What failed, in the reader's words (`chatOfferSentence`). */
  sentence: string
  /** Held while a turn is running, so a second press cannot send the message twice. */
  disabled: boolean
  onRetry: () => void
  onStandard: () => void
  /** The Try again button, so the view can put focus back on it after a press that failed again. */
  retryRef?: Ref<HTMLButtonElement>
}

/** Under a message whose turn Claude could not start (#190, ADR-148): what failed, and the reader's two
 *  ways on. No other model answers unless the reader presses "Answer with the standard model". Only the
 *  sentence is in the live region, so it is announced once, without the button names. */
export default function ChatOffer({ sentence, disabled, onRetry, onStandard, retryRef }: ChatOfferProps) {
  return (
    <div className="chat-offer">
      <div role="alert">
        <p className="chat-offer__what">{sentence}</p>
        <p className="chat-offer__hint">You can try again, or have Shelfwright&apos;s standard model answer instead.</p>
      </div>
      <div className="chat-offer__actions">
        <button ref={retryRef} type="button" className="btn" onClick={onRetry} disabled={disabled}>
          Try again
        </button>
        <button type="button" className="btn btn--ghost" onClick={onStandard} disabled={disabled}>
          Answer with the standard model
        </button>
      </div>
    </div>
  )
}
