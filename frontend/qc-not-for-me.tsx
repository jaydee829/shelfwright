/* QC HARNESS ONLY (#372 mock-up): "Not for me" with one optional reason, on made-up books.
 * Everything is held in React state; nothing is stored or sent, and no real flow changes.
 * URL: qc.html?mock=not-for-me   (add &reasonfail=1: the first reason save fails once)
 *
 * The row markup is a copy of ChatBookRows' BookRow with its API calls replaced by timers, so it
 * wears the real row's classes and CSS; the reason line is the DismissReason component. */
import { useEffect, useRef, useState } from 'react'
import DismissReason from './src/components/DismissReason'
import type { DismissReasonValue, ReasonBook } from './src/lib/dismissReason'
import FinishStep from './src/components/FinishStep'
import LineIcon from './src/components/LineIcon'
import './src/components/ChatBookRows.css'
import './src/views/ChatView.css'
import './qc-not-for-me.css'

interface MockBook extends ReasonBook {
  id: string
  state: 'none' | 'dismissed'
  reason?: DismissReasonValue | null
}

const failOnce = { armed: new URLSearchParams(location.search).has('reasonfail') }
const later = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

// Made-up books. Between them: a narrator and none, three story elements, one and none, two
// authors, a long title and a long author name.
const EARLIER: MockBook[] = [
  { id: 'e1', title: 'The Orchard at Wending', authors: ['Priya Lindqvist'], tropes: ['Second Chance', 'Small Town'], state: 'dismissed', reason: null },
  { id: 'e2', title: 'Glasswing Protocol', authors: ['Desmond Achebe-Hart'], tropes: ['Cyberpunk', 'Chosen One'], state: 'dismissed', reason: { reason: 'kind' } },
]
const LATEST: MockBook[] = [
  { id: 'b1', title: 'The Salt-Wind Accord', authors: ['Maren Okafor'], tropes: ['Enemies to Lovers', 'Slow Burn', 'Found Family', 'Political Intrigue'], narrator: 'Tobias Ferrante', state: 'none' },
  { id: 'b2', title: "A Cartography of Small Hours: Being the Collected Letters of the Night Ferry's Last Navigator", authors: ['Wilhelmina Featherstonehaugh-Abernathy'], tropes: ['Epistolary'], state: 'none' },
  { id: 'b3', title: 'Ninefold Lantern', authors: ['Ada Quill', 'Rowan Pell'], tropes: ['Heist', 'Morally Grey Lead', 'Unreliable Narrator'], narrator: 'Sunniva Albrecht', state: 'none' },
  { id: 'b4', title: 'Brine and Bellwether', authors: ['Callum Rees'], tropes: [], state: 'none' },
]

type View = 'none' | 'savedHere' | 'dismissed'

function MockRow({ book }: { book: MockBook }) {
  const [view, setView] = useState<View>(book.state)
  const [pending, setPending] = useState<'save' | 'dismiss' | 'undo' | null>(null)
  const [reason, setReason] = useState<DismissReasonValue | null>(book.reason ?? null)
  // A reply opened again shows a dismissed row's reason, or "Why?" when it has none.
  const [reasonOpen, setReasonOpen] = useState(book.reason != null)
  const [saving, setSaving] = useState<DismissReasonValue | null>(null)
  const [reasonError, setReasonError] = useState<string | null>(null)
  const [finishOpen, setFinishOpen] = useState(false)
  const [finishBusy, setFinishBusy] = useState(false)
  const [added, setAdded] = useState(false)
  const rowRef = useRef<HTMLDivElement>(null)
  const refocus = useRef<string | null>(null)

  useEffect(() => {
    const sel = refocus.current
    if (!sel) return
    refocus.current = null
    const row = rowRef.current
    ;(row?.querySelector<HTMLElement>(sel) ?? row?.querySelector<HTMLElement>('.book-row__state'))?.focus()
  }, [view, reasonOpen, finishOpen])

  async function act(kind: 'save' | 'dismiss' | 'undo', next: () => void) {
    if (pending) return
    setPending(kind)
    await later(250)
    refocus.current = 'button'
    next()
    setPending(null)
  }

  const dismiss = () => act('dismiss', () => { setView('dismissed'); setReasonOpen(true) })
  // Undo takes the reason with it; a later Not for me starts with none.
  const undo = () =>
    act('undo', () => {
      setView('none'); setReason(null); setReasonOpen(false); setReasonError(null)
      setFinishOpen(false); setAdded(false)
    })

  async function chooseReason(v: DismissReasonValue) {
    setSaving(v)
    setReasonError(null)
    await later(600)
    setSaving(null)
    if (failOnce.armed) {
      failOnce.armed = false
      setReasonError("Couldn't save the reason. Try again.")
      return
    }
    setReason(v)
    if (v.reason !== 'read_elsewhere') { setFinishOpen(false); setAdded(false) }
  }

  const busy = pending !== null
  const authors = book.authors.join(', ')
  let actions
  if (view === 'none') {
    actions = (
      <div className="book-row__actions is-choice">
        <button type="button" className="link-btn" onClick={() => void dismiss()} disabled={busy} aria-label={`Not for me: ${book.title}`}>
          Not for me
        </button>
        <button type="button" className="btn" onClick={() => void act('save', () => setView('savedHere'))} disabled={busy} aria-label={`Save ${book.title} to To Read`}>
          {pending === 'save' ? 'Saving…' : (<><LineIcon name="plus" size={14} />Save</>)}
        </button>
      </div>
    )
  } else if (view === 'savedHere') {
    actions = (
      <div className="book-row__actions">
        <span className="book-row__state" role="status" tabIndex={-1}><LineIcon name="check" size={16} />Saved</span>
        <button type="button" className="link-btn" onClick={() => void undo()} disabled={busy} aria-label={`Undo saving ${book.title}`}>
          Undo
        </button>
      </div>
    )
  } else {
    actions = (
      <div className="book-row__actions">
        <span className="book-row__state" role="status" tabIndex={-1}>Not for me</span>
        <button type="button" className="link-btn" onClick={() => void undo()} disabled={busy} aria-label={`Undo Not for me: ${book.title}`}>
          Undo
        </button>
      </div>
    )
  }
  // "Not for me · Undo · Why?": outside the actions so a phone can put it on the author's line
  const why = view === 'dismissed' && !reasonOpen && (
    <button
      type="button"
      className="link-btn book-row__why"
      aria-label={`Why is ${book.title} not for you?`}
      onClick={() => { refocus.current = '.dismiss-reason .choice'; setReasonOpen(true) }}
    >
      Why?
    </button>
  )

  return (
    <div ref={rowRef} className={`book-row${view === 'dismissed' ? ' is-dismissed' : ''}${view === 'none' ? ' is-undecided' : ''}${why ? ' has-why' : ''}`}>
      <div className="book-row__main">
        <span className="book-row__title book-row__clip" title={book.title}>{book.title}</span>
        {authors && <span className="book-row__author book-row__clip" title={authors}>{authors}</span>}
      </div>
      {actions}
      {why}
      {view === 'dismissed' && reasonOpen && (
        <DismissReason
          book={book}
          value={reason}
          saving={saving}
          error={reasonError}
          onChoose={(v) => void chooseReason(v)}
          addedToHistory={added}
          onAddToHistory={() => { refocus.current = '.finish-step input'; setFinishOpen(true) }}
        />
      )}
      {view === 'dismissed' && finishOpen && (
        <FinishStep
          mode="read"
          entryFormat={null}
          busy={finishBusy}
          onCancel={() => { refocus.current = '.dismiss-reason .link-btn--accent'; setFinishOpen(false) }}
          onSave={() => {
            setFinishBusy(true)
            void later(600).then(() => {
              setFinishBusy(false)
              setAdded(true)
              refocus.current = '[data-focus="change"]'
              setFinishOpen(false)
            })
          }}
        />
      )}
    </div>
  )
}

function Rows({ books }: { books: MockBook[] }) {
  return (
    <div className="chat-books" role="group" aria-label="Books in this reply">
      {books.map((b) => <MockRow key={b.id} book={b} />)}
    </div>
  )
}

export default function NotForMeMock() {
  return (
    <div className="nfmock">
      <header className="view-head"><h2>Not for me, with a reason</h2></header>
      <p className="nfmock__lede">
        Mock-up for #372 on made-up books. Nothing is saved or sent; reload the page to start again.
      </p>

      <div className="chat-thread">
        <p className="nfmock__caption">An earlier reply, opened again: one book turned down with no reason, one with a reason.</p>
        <div className="msg-row">
          <div className="bubble assistant">
            Two quieter ones from last week: <strong>The Orchard at Wending</strong> and <strong>Glasswing Protocol</strong>.
          </div>
          <Rows books={EARLIER} />
        </div>

        <p className="nfmock__caption">Today's reply. Tap Not for me on any book.</p>
        <div className="msg-row">
          <div className="bubble user">Something with a bit of romance and some scheming, please.</div>
        </div>
        <div className="msg-row">
          <div className="bubble assistant">
            <strong>The Salt-Wind Accord</strong> is a slow-burn treaty romance with real stakes.{' '}
            <strong>A Cartography of Small Hours</strong> tells a love story in letters across one winter.{' '}
            <strong>Ninefold Lantern</strong> is a heist with a crew you cannot quite trust, and{' '}
            <strong>Brine and Bellwether</strong> is a long, salty harbour saga full of scheming families.
          </div>
          <Rows books={LATEST} />
        </div>
      </div>

      <section className="nfmock__notes" aria-label="Mock-up notes">
        <h3>What each book shows under "Something about this one"</h3>
        <ul>
          <li><strong>The Salt-Wind Accord</strong>: three story elements (of four), the author, the narrator, Too long.</li>
          <li><strong>A Cartography of Small Hours</strong>: one story element, the author (a long name), no narrator.</li>
          <li><strong>Ninefold Lantern</strong>: three story elements, both authors by name, the narrator.</li>
          <li><strong>Brine and Bellwether</strong>: no story elements and no narrator, so only the author and Too long.</li>
        </ul>
        <p>
          Add <code>&amp;reasonfail=1</code> to the address to see the first reason save fail once.
          A tap within 0.7 seconds of the line changing is ignored, as a slip.
        </p>
      </section>
    </div>
  )
}
