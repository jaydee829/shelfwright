import { useState } from 'react'
import {
  finishToRead,
  putBackToRead,
  removeToRead,
  serverMessage,
  startReading,
  type BookAvailability,
  type BookFormat,
  type FinishInput,
  type FinishResult,
  type ToReadEntry,
} from '../api/client'
import { formatLabel } from '../lib/bookFormat'
import BookLinks from './BookLinks'
import FinishStep from './FinishStep'
import FormatStep from './FormatStep'
import { GenreIcon } from './GenreIcon'
import { NewMarker } from './NewMarker'
import SeriesLine from './SeriesLine'
import './ToReadCard.css'

const PROVENANCE: Record<ToReadEntry['source'], string> = {
  chat: 'Saved from chat',
  reader: 'Added by you',
  import: 'Imported',
}

/** Chips past this many are hidden on a phone (CSS). Highlighted tropes arrive first from
 *  the server, and it sends at most three, so the cut never hides them. */
const CHIPS_ON_A_PHONE = 3

/** The lead-in follows the reader's current rating of that book (#68): 4–5 stars "loved",
 *  unrated or 3 stars "read". The server sends no kind for 1–2 stars, and then no line. */
const BECAUSE: Record<NonNullable<ToReadEntry['because_kind']>, string> = {
  loved: 'Because you loved',
  read: 'Because you read',
  saved: 'Because you saved',
}

const COULD_NOT_UPDATE = "Couldn't update this book — try again."

function ReadBadge({ entry }: { entry: ToReadEntry }) {
  if (entry.read_status !== 'reread') return null
  const year = entry.last_read ? entry.last_read.slice(0, 4) : null
  const stars = entry.rating ? ` · ${'★'.repeat(entry.rating)}` : ''
  return <span className="rec-badge reread">{year ? `Re-read · ${year}${stars}` : `Re-read${stars}`}</span>
}

type Step = 'start' | 'finished' | 'read' | null

export default function ToReadCard({
  entry,
  isNew,
  availability,
  onChange,
  onRemoved,
  onFinished,
}: {
  entry: ToReadEntry
  isNew?: boolean
  availability?: BookAvailability
  /** The entry after Start reading or Put back. */
  onChange: (entry: ToReadEntry) => void
  onRemoved: (entry: ToReadEntry) => void
  onFinished: (result: FinishResult) => void
}) {
  const [step, setStep] = useState<Step>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const reading = entry.state === 'reading'
  // Gated on the data, not on source === 'chat': a book the reader added and later saved
  // from a chat row keeps source 'reader' but does have a reason.
  const because = entry.because_title && entry.because_kind ? BECAUSE[entry.because_kind] : null
  const highlighted = new Set(entry.because_tropes ?? [])

  /** Run one server call. A failure leaves the card exactly where it was, with a line
   *  under it; the step (if one is open) stays open so nothing typed is lost. */
  async function run<T>(call: () => Promise<T>, done: (value: T) => void) {
    setBusy(true)
    setError(null)
    try {
      const value = await call()
      setStep(null)
      done(value)
    } catch (err) {
      setError(serverMessage(err, COULD_NOT_UPDATE))
    } finally {
      setBusy(false)
    }
  }

  const start = (format: BookFormat) => void run(() => startReading(entry.id, format), onChange)
  const putBack = () => void run(() => putBackToRead(entry.id), onChange)
  const remove = () => void run(() => removeToRead(entry.id), onRemoved)
  const finish = (input: FinishInput) => void run(() => finishToRead(entry.id, input), onFinished)

  function open(next: Step) {
    setError(null)
    setStep(next)
  }

  return (
    <article className="book-card rec-card toread-card">
      <GenreIcon className="rec-genre" genres={entry.genres} />
      <div className="prov-row">
        {isNew && <NewMarker kind="new" />}
        {reading && <span className="rec-badge inprogress">In progress</span>}
        <span className="prov">
          {reading && entry.format ? `${formatLabel(entry.format)} · ` : ''}
          {PROVENANCE[entry.source]}
        </span>
      </div>
      <div className="rec-head">
        <span className="rec-title">{entry.title}</span>
        <span className="rec-authors">{entry.authors.join(', ')}</span>
        <SeriesLine series={entry.series} />
        <ReadBadge entry={entry} />
      </div>
      {entry.justification && <p className="rec-why">{entry.justification}</p>}
      <div className="why-block">
        {because && (
          // clamped to two lines in CSS; the title attribute keeps the whole line readable
          <span className="because" title={`${because} ${entry.because_title}`}>
            {because} <em>{entry.because_title}</em>
          </span>
        )}
        {entry.tropes.length > 0 ? (
          <div className="chip-row">
            {entry.tropes.map((trope, i) => (
              <span
                key={trope}
                className={`chip${highlighted.has(trope) ? ' chip--special' : ''}${i >= CHIPS_ON_A_PHONE ? ' chip--extra' : ''}`}
              >
                {trope}
              </span>
            ))}
          </div>
        ) : (
          <span className="history-enriching">Enriching…</span>
        )}
      </div>

      {step === 'start' && <FormatStep onPick={start} onCancel={() => open(null)} busy={busy} />}
      {(step === 'finished' || step === 'read') && (
        <FinishStep
          mode={step}
          entryFormat={entry.format}
          onSave={finish}
          onCancel={() => open(null)}
          busy={busy}
          error={error}
        />
      )}
      {step === null && (
        <div className="rec-actions">
          {reading ? (
            <>
              <button className="btn" onClick={() => open('finished')} disabled={busy}>
                Finished
              </button>
              <button className="btn btn--ghost" onClick={putBack} disabled={busy}>
                Put back
              </button>
            </>
          ) : (
            <>
              <button className="btn" onClick={() => open('start')} disabled={busy}>
                Start reading
              </button>
              <button className="btn btn--ghost" onClick={() => open('read')} disabled={busy}>
                ✓ I read this
              </button>
            </>
          )}
          <button className="link-btn" onClick={remove} disabled={busy} aria-label={`Remove ${entry.title}`}>
            Remove
          </button>
        </div>
      )}
      {/* FinishStep shows a server failure inside itself; every other step and action here */}
      {error && step !== 'finished' && step !== 'read' && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
      <BookLinks availability={availability} />
    </article>
  )
}
