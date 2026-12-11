import type { BookFormat } from '../api/client'
import { BOOK_FORMATS, formatLabel } from '../lib/bookFormat'
import './steps.css'

/** The four formats as a single-choice group. `selected` marks the current choice. */
export function FormatChoices({
  selected,
  onPick,
  disabled,
}: {
  selected?: BookFormat | null
  onPick: (format: BookFormat) => void
  disabled?: boolean
}) {
  return (
    <span className="choices" role="group" aria-label="Format">
      {BOOK_FORMATS.map((f) => (
        <button
          key={f}
          type="button"
          className={`choice${selected === f ? ' on' : ''}`}
          aria-pressed={selected === f}
          disabled={disabled}
          onClick={() => onPick(f)}
        >
          {formatLabel(f)}
        </button>
      ))}
    </span>
  )
}

/** "Start reading": one tap on a format starts the book; there is nothing else to fill in. */
export default function FormatStep({
  onPick,
  onCancel,
  busy,
}: {
  onPick: (format: BookFormat) => void
  onCancel: () => void
  busy?: boolean
}) {
  return (
    <div className="finish-step" data-step="start">
      <div className="step-row">
        <span className="step-q">How are you reading it?</span>
        <FormatChoices onPick={onPick} disabled={busy} />
        <button type="button" className="link-btn" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </div>
  )
}
