import { useEffect, useId, useRef, useState } from 'react'
import type { ClaudePreset, SavedClaudeKeyStatus } from '../api/client'
import { CAP_CHAT, NOT_WORKING_CHAT, notWorkingSentence } from '../lib/claudeKeyWords'
import { canMaskText } from '../lib/maskText'
import './ClaudeKeySettings.css'

// The "Your own Claude key" section (#192). Lifted from the approved mock-up (PR #275) and wired by
// `ClaudeKeySection` to the key routes. This component holds no key: the paste field's text lives here only
// until the form is submitted, and is cleared at that moment, before any answer.

export type Busy = 'save' | 'check' | 'settings' | 'remove' | null

export interface KeyMessage {
  text: string
  tone: 'ok' | 'error'
}

export interface ClaudeKeySettingsProps {
  /** The page was opened at the section's own address: bring the section into view and focus its heading. */
  arrive?: boolean
  /** The saved key as the server describes it (never the key: its last four characters), or null for none. */
  savedKey: SavedClaudeKeyStatus | null
  presetsOffered: ClaudePreset[]
  busy: Busy
  message: KeyMessage | null
  onCheckAndSave: (pastedKey: string) => void
  onToggle: (enabled: boolean) => void
  onRetry: () => void
  onRemove: () => void
  onPresetChange: (preset: ClaudePreset) => void
  onDailyCapChange: (cap: number) => void
}

const PRESETS: { id: ClaudePreset; label: string; detail: string; cost: string }[] = [
  { id: 'economy', label: 'Economy', detail: 'Claude Haiku 5.5 for all four agents.', cost: 'cost estimate to come.' },
  {
    id: 'balanced',
    label: 'Balanced',
    detail: 'Librarian and Critic on Claude Sonnet 5.5. Analyst and Explorer on Claude Haiku 5.5.',
    cost: 'about 8 to 17 cents for a set of recommendations (estimate). A web search adds about 1 to 2 cents.',
  },
  { id: 'best', label: 'Best', detail: 'Claude Opus 5.5 for Librarian and Critic.', cost: 'cost estimate to come.' },
]
export const MIN_CAP = 1
export const MAX_CAP = 200

function savedOn(iso: string | null): string {
  if (!iso) return ''
  const when = new Date(iso)
  return Number.isNaN(when.getTime())
    ? ''
    : when.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

function InfoTip({ id, offered }: { id: string; offered: ClaudePreset[] }) {
  // Hover and focus open it for mouse and keyboard; a tap pins it open for touch.
  const [hover, setHover] = useState(false)
  const [focus, setFocus] = useState(false)
  const [pinned, setPinned] = useState(false)
  const open = hover || focus || pinned
  return (
    <span className="ck-tip" onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}>
      <button
        type="button"
        className="ck-tip__btn"
        aria-label="What the model choices mean"
        aria-describedby={open ? id : undefined}
        aria-expanded={open}
        onClick={() => setPinned((p) => !p)}
        onFocus={() => setFocus(true)}
        onBlur={() => setFocus(false)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') { setPinned(false); setHover(false); setFocus(false) }
        }}
      >
        <span aria-hidden="true">i</span>
      </button>
      {open && (
        <span role="tooltip" id={id} className="ck-tip__pop">
          <strong>What the choices mean</strong>
          <ul>
            {PRESETS.map((p) => (
              <li key={p.id}><b>{p.label}.</b> {p.detail}{offered.includes(p.id) ? '' : ' Coming later.'}</li>
            ))}
          </ul>
        </span>
      )}
    </span>
  )
}

export default function ClaudeKeySettings(props: ClaudeKeySettingsProps) {
  const { savedKey, presetsOffered, busy, message } = props
  const uid = useId()
  const [draft, setDraft] = useState('')
  const [replacing, setReplacing] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState(false)
  // The cap being typed; saved on Enter or leaving the field. Reset when the saved cap changes.
  const savedCap = savedKey?.daily_cap ?? 30
  const [capDraft, setCapDraft] = useState(String(savedCap))
  const [seenCap, setSeenCap] = useState(savedCap)
  // A different saved key (or none) resets the form (adjusting state during render).
  const savedId = savedKey ? `${savedKey.hint}|${savedKey.saved_at}` : ''
  const [seenId, setSeenId] = useState(savedId)
  if (seenId !== savedId) {
    setSeenId(savedId)
    setReplacing(false)
    setConfirmRemove(false)
  }
  if (seenCap !== savedCap) {
    setSeenCap(savedCap)
    setCapDraft(String(savedCap))
  }

  const working = busy !== null
  const checking = busy === 'save' || busy === 'check'
  const hasKey = savedKey !== null
  const on = hasKey && savedKey.enabled
  const broken = hasKey && savedKey.status === 'not_working'
  const showPasteField = !hasKey || replacing
  const selected = PRESETS.find((p) => p.id === (savedKey?.preset ?? 'balanced')) ?? PRESETS[1]
  const titleId = `${uid}-title`
  const [masked] = useState(canMaskText)

  // This component mounts only once the status has loaded, so there is something to land on; with the feature off it
  // never mounts and the page stays at its top.
  const heading = useRef<HTMLHeadingElement>(null)
  const arrive = props.arrive ?? false
  useEffect(() => {
    if (!arrive || !heading.current) return
    heading.current.closest('section')?.scrollIntoView?.({ block: 'start' })
    heading.current.focus({ preventScroll: true })
  }, [arrive])

  // One send per press: two Enter presses in one frame read the same render, so `working` cannot stop the second.
  const sending = useRef(false)
  useEffect(() => {
    if (!working) sending.current = false
  }, [working])

  function submit() {
    const pasted = draft.trim()
    // Cleared now, before any answer: the key is in no state of this page once it has been sent.
    setDraft('')
    if (!pasted || working || sending.current) return
    sending.current = true
    props.onCheckAndSave(pasted)
  }

  function commitCap() {
    const n = Number(capDraft)
    if (String(n) === String(savedCap)) return
    if (!Number.isInteger(n) || n < MIN_CAP || n > MAX_CAP) {
      setCapDraft(String(savedCap))
      props.onDailyCapChange(Number.NaN) // the section says why, and sends nothing
      return
    }
    props.onDailyCapChange(n)
  }

  return (
    <section className="ck settings-card" aria-labelledby={titleId} aria-busy={working}>
      <div className="ck__head">
        <h3 id={titleId} ref={heading} tabIndex={-1}>Your own Claude key</h3>
        <div className="ck__switch">
          <button
            type="button"
            role="switch"
            aria-checked={on}
            aria-labelledby={`${titleId} ${uid}-state`}
            disabled={!hasKey || working}
            className={`ck-switch${on ? ' ck-switch--on' : ''}`}
            onClick={() => props.onToggle(!on)}
          >
            <span className="ck-switch__track" aria-hidden="true"><span className="ck-switch__thumb" /></span>
          </button>
          <span id={`${uid}-state`} className="ck__state">{on ? 'On' : 'Off'}</span>
        </div>
      </div>
      <p className="ck__lead">
        When it is on, your key pays for each whole reply: the Librarian, its agents and their web searches, which
        Anthropic bills separately. Those replies do not count toward Shelfwright's daily limit; your own daily limit
        applies instead. Filling in book details for the catalog still runs on Shelfwright's own models.
      </p>

      {hasKey && !savedKey.enabled && (
        <p className="ck__note">Key saved, switched off. Your chats use Shelfwright's standard model.</p>
      )}

      {hasKey && (
        <div className="ck__keyrow">
          <div className="ck__keyinfo">
            <span className="ck__mono">Key ending ...{savedKey.hint ?? '????'}</span>
            <span className="ck__muted">Saved {savedOn(savedKey.saved_at)}</span>
            {broken ? <span className="ck__bad">Not working</span> : <span className="ck__ok">Working</span>}
          </div>
          {!replacing && !confirmRemove && (
            <div className="ck__actions">
              {broken && (
                <button type="button" className="btn btn--ghost" onClick={props.onRetry} disabled={working}>
                  {busy === 'check' ? 'Checking…' : 'Try again'}
                </button>
              )}
              <button type="button" className="btn btn--ghost" onClick={() => setReplacing(true)} disabled={working}>
                Replace
              </button>
              <button type="button" className="btn btn--ghost" onClick={() => setConfirmRemove(true)} disabled={working}>
                Remove
              </button>
            </div>
          )}
        </div>
      )}

      {broken && (
        <p className="ck__note">
          {notWorkingSentence(savedKey.status_reason)} {NOT_WORKING_CHAT}
          {savedKey.status_reason === 'no_credit' && (
            <> <a href="https://platform.claude.com" target="_blank" rel="noreferrer">Add credit</a></>
          )}
        </p>
      )}

      {confirmRemove && (
        <div className="ck__confirm" role="alertdialog" aria-label="Remove your Claude key">
          <p>Remove this key from Shelfwright? You can paste it again later. This does not cancel the key
            at Anthropic.</p>
          <div className="ck__actions">
            <button
              type="button"
              className="btn btn--danger"
              disabled={working}
              onClick={() => { setConfirmRemove(false); props.onRemove() }}
            >
              Yes, remove it
            </button>
            <button type="button" className="btn btn--ghost" onClick={() => setConfirmRemove(false)}>Keep it</button>
          </div>
        </div>
      )}

      {!hasKey && (
        <ol className="ck__steps">
          <li>
            Create a key at <a href="https://platform.claude.com" target="_blank" rel="noreferrer">platform.claude.com</a>.
            Give it its own workspace and set a spend limit there.
          </li>
          <li>Paste it here:</li>
        </ol>
      )}

      {showPasteField && (
        // No <form> and no password field: a password field in a form that is sent and then disappears is what a
        // browser reads as a login, and it would offer to save the key as this site's password. The text field is
        // masked with CSS; Enter and the button send it.
        <div className="ck__paste">
          <label htmlFor={`${uid}-key`} className="ck__sr">Paste your Claude key</label>
          <input
            id={`${uid}-key`}
            name="claude-api-key"
            className={`ck__input${masked ? ' ck__input--masked' : ''}`}
            type={masked ? 'text' : 'password'}
            autoComplete={masked ? 'off' : 'new-password'}
            autoCorrect="off"
            autoCapitalize="off"
            spellCheck={false}
            data-1p-ignore=""
            data-lpignore="true"
            data-bwignore="true"
            data-form-type="other"
            placeholder={hasKey ? 'Paste the new key' : 'Paste your key'}
            value={draft}
            disabled={working}
            aria-describedby={`${uid}-fine`}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                submit()
              }
            }}
          />
          <button type="button" className="btn" disabled={working || !draft.trim()} onClick={submit}>
            {busy === 'save' ? 'Checking…' : 'Check and save'}
          </button>
          {replacing && !working && (
            <button type="button" className="btn btn--ghost" onClick={() => { setReplacing(false); setDraft('') }}>
              Cancel
            </button>
          )}
        </div>
      )}
      {showPasteField && (
        <p id={`${uid}-fine`} className="ck__fine">
          We check that the key works. We do not check your credit balance. We store it encrypted and use it only
          for your own chats. It is never shown again, not even to you.
        </p>
      )}

      <p className="ck__status" role="status" aria-live="polite">
        {checking ? 'Checking your key with Anthropic…' : message?.tone === 'ok' ? message.text : ''}
      </p>
      {message?.tone === 'error' && !checking && (
        <p className="ck__reject" role="alert">{message.text}</p>
      )}

      {hasKey && (
        <fieldset className="ck__prefs" disabled={!on || working}>
          <legend className="ck__sr">Model and daily limit</legend>
          <div className="ck__prefhead">
            <span id={`${uid}-model`} className="ck__label">Model</span>
            <InfoTip id={`${uid}-tip`} offered={presetsOffered} />
          </div>
          <div className="ck__presets" role="radiogroup" aria-labelledby={`${uid}-model`}>
            {PRESETS.map((p) => {
              const later = !presetsOffered.includes(p.id)
              return (
                <label key={p.id} className={`ck__preset${later ? ' ck__preset--later' : ''}`}>
                  <input
                    type="radio"
                    name={`${uid}-preset`}
                    value={p.id}
                    checked={savedKey.preset === p.id}
                    disabled={later}
                    onChange={() => props.onPresetChange(p.id)}
                  />
                  <span>{p.label}{later && <em> (coming later)</em>}</span>
                </label>
              )
            })}
          </div>
          <p className="ck__cost">{selected.label}: {selected.cost}</p>

          <div className="ck__cap">
            <label htmlFor={`${uid}-cap`} className="ck__label">Daily limit</label>
            <input
              id={`${uid}-cap`}
              className="ck__input ck__input--num"
              type="number"
              min={MIN_CAP}
              max={MAX_CAP}
              step={1}
              inputMode="numeric"
              value={capDraft}
              onChange={(e) => setCapDraft(e.target.value)}
              onBlur={commitCap}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commitCap() } }}
            />
            <span className="ck__muted">{CAP_CHAT}</span>
          </div>
          <p className="ck__fine">Each reply shows which model answered.</p>
        </fieldset>
      )}

      <p className="ck__fine">
        When your key is on, your messages, the conversation so far, the book details the Librarian looks up, and
        what it reads of your reading history, ratings, To Read list and past suggestions go to Anthropic, under
        your own agreement with them.
      </p>
    </section>
  )
}
