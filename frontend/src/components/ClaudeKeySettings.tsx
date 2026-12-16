import { useId, useState } from 'react'
import './ClaudeKeySettings.css'

export type ModelPreset = 'economy' | 'balanced' | 'best'

export interface SavedClaudeKey {
  lastFour: string
  savedOn: string
  /** The switch. Off keeps the key stored; only Remove deletes it. */
  enabled: boolean
  status: 'working' | 'broken'
  /** Shown when status is broken, e.g. "since 14:02: Anthropic says this key has no credit." */
  problem?: string
}

export interface ClaudeKeySettingsProps {
  savedKey: SavedClaudeKey | null
  preset: ModelPreset
  dailyCap: number
  /** True while a pasted key is being checked with Anthropic. */
  checking?: boolean
  /** Why the last pasted key was refused. Nothing is saved when this is set. */
  rejection?: string | null
  onCheckAndSave: (pastedKey: string) => void
  onToggle: (enabled: boolean) => void
  onRetry: () => void
  onRemove: () => void
  onPresetChange: (preset: ModelPreset) => void
  onDailyCapChange: (cap: number) => void
}

const PRESETS: {
  id: ModelPreset
  label: string
  detail: string
  cost: string
  comingLater?: boolean
}[] = [
  {
    id: 'economy',
    label: 'Economy',
    detail: 'Claude Haiku 5.5 for all four helpers.',
    cost: 'Cost estimate to come.',
  },
  {
    id: 'balanced',
    label: 'Balanced',
    detail: 'Librarian and Critic on Claude Sonnet 5.5. Analyst and Explorer on Claude Haiku 5.5.',
    cost: 'About 8 to 17 cents for a set of recommendations (estimate). A web search adds about 1 to 2 cents.',
  },
  {
    id: 'best',
    label: 'Best',
    detail: 'Claude Opus 5.5 for Librarian and Critic.',
    cost: 'Cost estimate to come.',
    comingLater: true,
  },
]

function InfoTip({ id }: { id: string }) {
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
              <li key={p.id}><b>{p.label}.</b> {p.detail}{p.comingLater ? ' Coming later.' : ''}</li>
            ))}
          </ul>
          Librarian and Critic write and check your recommendations. Analyst and Explorer look up and
          compare books.
        </span>
      )}
    </span>
  )
}

export default function ClaudeKeySettings(props: ClaudeKeySettingsProps) {
  const { savedKey, preset, dailyCap, checking = false, rejection = null } = props
  const uid = useId()
  const [draft, setDraft] = useState('')
  const [replacing, setReplacing] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState(false)
  // Reset the form when a different key becomes the saved one (adjusting state during render).
  const savedId = savedKey ? `${savedKey.lastFour}|${savedKey.savedOn}` : ''
  const [seenId, setSeenId] = useState(savedId)
  if (seenId !== savedId) {
    setSeenId(savedId)
    setDraft('')
    setReplacing(false)
    setConfirmRemove(false)
  }

  const hasKey = savedKey !== null
  const on = hasKey && savedKey.enabled
  const showPasteField = !hasKey || replacing
  const selected = PRESETS.find((p) => p.id === preset) ?? PRESETS[1]
  const titleId = `${uid}-title`

  return (
    <section className="ck" aria-labelledby={titleId}>
      <div className="ck__head">
        <h3 id={titleId}>Your own Claude key</h3>
        <div className="ck__switch">
          <button
            type="button"
            role="switch"
            aria-checked={on}
            aria-labelledby={`${titleId} ${uid}-state`}
            disabled={!hasKey}
            className={`ck-switch${on ? ' ck-switch--on' : ''}`}
            onClick={() => props.onToggle(!on)}
          >
            <span className="ck-switch__track" aria-hidden="true"><span className="ck-switch__thumb" /></span>
          </button>
          <span id={`${uid}-state`} className="ck__state">{on ? 'On' : 'Off'}</span>
        </div>
      </div>
      <p className="ck__lead">
        Run the Librarian on Claude, billed by Anthropic to your key. Finding and analysing new books
        still runs on Shelfwright's own models.
      </p>

      {hasKey && !savedKey.enabled && (
        <p className="ck__note" role="status">
          Key saved, switched off. Your chats use Shelfwright's standard model.
        </p>
      )}

      {hasKey && (
        <div className="ck__keyrow">
          <div className="ck__keyinfo">
            <span className="ck__mono">Key ending ...{savedKey.lastFour}</span>
            {savedKey.status === 'working' ? (
              <>
                <span className="ck__muted">Saved {savedKey.savedOn}</span>
                <span className="ck__ok">Working</span>
              </>
            ) : (
              <span className="ck__bad">Not working {savedKey.problem}</span>
            )}
          </div>
          {!replacing && !confirmRemove && (
            <div className="ck__actions">
              {savedKey.status === 'broken' && (
                <button type="button" className="btn btn--ghost" onClick={props.onRetry} disabled={checking}>
                  {checking ? 'Checking…' : 'Try again'}
                </button>
              )}
              <button type="button" className="btn btn--ghost" onClick={() => setReplacing(true)}>Replace</button>
              <button type="button" className="btn btn--ghost" onClick={() => setConfirmRemove(true)}>Remove</button>
            </div>
          )}
        </div>
      )}

      {hasKey && savedKey.status === 'broken' && (
        <p className="ck__note">
          Your chats are answered by Shelfwright's standard model, within the free daily limit.{' '}
          <a href="https://platform.claude.com" target="_blank" rel="noreferrer">Add credit</a>
        </p>
      )}

      {confirmRemove && (
        <div className="ck__confirm" role="alertdialog" aria-label="Remove your Claude key">
          <p>Remove this key from Shelfwright? You can paste it again later. This does not cancel the key
            at Anthropic.</p>
          <div className="ck__actions">
            <button type="button" className="btn btn--danger" onClick={props.onRemove}>Yes, remove it</button>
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
        <form
          className="ck__paste"
          onSubmit={(e) => {
            e.preventDefault()
            if (draft.trim() && !checking) props.onCheckAndSave(draft.trim())
          }}
        >
          <label htmlFor={`${uid}-key`} className="ck__sr">Paste your Claude key</label>
          <input
            id={`${uid}-key`}
            className="ck__input"
            type="password"
            autoComplete="off"
            spellCheck={false}
            placeholder={hasKey ? 'Paste the new key' : 'Paste your key'}
            value={draft}
            disabled={checking}
            aria-invalid={rejection ? true : undefined}
            aria-describedby={rejection ? `${uid}-rej` : undefined}
            onChange={(e) => setDraft(e.target.value)}
          />
          <button type="submit" className="btn" disabled={checking || !draft.trim()}>
            {checking ? 'Checking…' : 'Check and save'}
          </button>
          {replacing && !checking && (
            <button type="button" className="btn btn--ghost" onClick={() => { setReplacing(false); setDraft('') }}>
              Cancel
            </button>
          )}
        </form>
      )}
      {checking && <p className="ck__note" role="status">Checking your key with Anthropic…</p>}
      {rejection && !checking && (
        <p id={`${uid}-rej`} className="ck__reject" role="alert">
          {rejection} <span className="ck__muted">Nothing was saved.</span>
        </p>
      )}
      {showPasteField && (
        <p className="ck__fine">
          We check that the key works. We do not check your credit balance. We store it encrypted.
          Nobody can read it back, including you.
        </p>
      )}

      {hasKey && (
        <fieldset className="ck__prefs" disabled={!on}>
          <legend className="ck__sr">Model and daily limit</legend>
          <div className="ck__prefhead">
            <span id={`${uid}-model`} className="ck__label">Model</span>
            <InfoTip id={`${uid}-tip`} />
          </div>
          <div className="ck__presets" role="radiogroup" aria-labelledby={`${uid}-model`}>
            {PRESETS.map((p) => (
              <label key={p.id} className={`ck__preset${p.comingLater ? ' ck__preset--later' : ''}`}>
                <input
                  type="radio"
                  name={`${uid}-preset`}
                  value={p.id}
                  checked={preset === p.id}
                  disabled={p.comingLater}
                  onChange={() => props.onPresetChange(p.id)}
                />
                <span>{p.label}{p.comingLater && <em> (coming later)</em>}</span>
              </label>
            ))}
          </div>
          <p className="ck__cost">{selected.label}: {selected.cost}</p>

          <div className="ck__cap">
            <label htmlFor={`${uid}-cap`} className="ck__label">Daily limit</label>
            <input
              id={`${uid}-cap`}
              className="ck__input ck__input--num"
              type="number"
              min={1}
              max={500}
              inputMode="numeric"
              value={dailyCap}
              onChange={(e) => {
                const n = Math.floor(Number(e.target.value))
                if (Number.isFinite(n) && n >= 1) props.onDailyCapChange(n)
              }}
            />
            <span className="ck__muted">
              replies a day on your key. After that, Shelfwright's standard model answers until tomorrow.
            </span>
          </div>
          <p className="ck__fine">Each reply shows which model answered.</p>
        </fieldset>
      )}
    </section>
  )
}
