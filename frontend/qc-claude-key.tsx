/* QC HARNESS ONLY (#192 mock-up): a stand-in for the future settings state. Everything is held in
 * React state; nothing is stored, sent or read back, so a pasted key never leaves this page.
 * URL: qc.html?settings=claude-key&state=none|checking|saved|off|broken|rejected
 *      add &reject=admin|org|bad to pick which refusal `rejected` shows. */
import { useEffect, useRef, useState } from 'react'
import ClaudeKeySettings, {
  type ModelPreset,
  type SavedClaudeKey,
} from './src/components/ClaudeKeySettings'
import ReplyModelLabel from './src/components/ReplyModelLabel'

const REFUSALS = {
  bad: 'Anthropic did not accept this key.',
  admin: 'This is an Admin key. Create a normal API key.',
  org: 'This key covers a whole organization. Create one for a single workspace.',
}
type Refusal = keyof typeof REFUSALS

// What the typed text decides. The text is only inspected here and then dropped.
function judgeKey(pasted: string): Refusal | null {
  const t = pasted.trim().toLowerCase()
  if (t.startsWith('admin')) return 'admin'
  if (t.startsWith('org')) return 'org'
  if (t.startsWith('bad')) return 'bad'
  return null
}

const SAVED: SavedClaudeKey = { lastFour: '4f2a', savedOn: '16 Dec 2026', enabled: true, status: 'working' }
const BROKEN: SavedClaudeKey = {
  ...SAVED, status: 'broken', problem: 'since 14:02: Anthropic says this key has no credit.',
}
const STATES = ['none', 'checking', 'saved', 'off', 'broken', 'rejected'] as const

export default function ClaudeKeyMock() {
  const q = new URLSearchParams(location.search)
  const state = q.get('state') ?? 'none'
  const [savedKey, setSavedKey] = useState<SavedClaudeKey | null>(
    state === 'saved' ? SAVED : state === 'off' ? { ...SAVED, enabled: false } : state === 'broken' ? BROKEN : null,
  )
  const [checking, setChecking] = useState(state === 'checking')
  const [rejection, setRejection] = useState<string | null>(
    state === 'rejected' ? REFUSALS[(q.get('reject') as Refusal) in REFUSALS ? (q.get('reject') as Refusal) : 'bad'] : null,
  )
  const [preset, setPreset] = useState<ModelPreset>('balanced')
  const [cap, setCap] = useState(30)
  const retries = useRef(0)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])

  function later(fn: () => void) {
    setChecking(true)
    timer.current = window.setTimeout(() => { setChecking(false); fn() }, 1200)
  }

  return (
    <div className="ckmock">
      <header className="view-head"><h2>Settings</h2></header>
      <ClaudeKeySettings
        savedKey={savedKey}
        preset={preset}
        dailyCap={cap}
        checking={checking}
        rejection={rejection}
        onCheckAndSave={(pasted) => {
          setRejection(null)
          const verdict = judgeKey(pasted)
          later(() => {
            if (verdict) setRejection(REFUSALS[verdict])
            else setSavedKey(SAVED)
          })
        }}
        onToggle={(enabled) => setSavedKey((k) => (k ? { ...k, enabled } : k))}
        onRetry={() => {
          retries.current += 1
          later(() => { if (retries.current % 2 === 0) setSavedKey(SAVED) })
        }}
        onRemove={() => { setSavedKey(null); setRejection(null) }}
        onPresetChange={setPreset}
        onDailyCapChange={setCap}
      />

      <section className="ckmock__panel" aria-label="Under a chat reply">
        <h3>Under a chat reply</h3>
        <div className="ckmock__reply">
          <div className="bubble assistant">Here are three books to try next.</div>
          <ReplyModelLabel variant="claude" />
        </div>
        <div className="ckmock__reply">
          <div className="bubble assistant">Here are three books to try next.</div>
          <ReplyModelLabel variant="fallback" onOpenSettings={() => window.scrollTo({ top: 0, behavior: 'instant' })} />
        </div>
      </section>

      <section className="ckmock__panel ckmock__notes" aria-label="Mock-up notes">
        <h3>Mock-up notes</h3>
        <p>Nothing here is saved or sent. Type any text in the key field; do not paste a real key.</p>
        <ul>
          <li>Text starting with <code>admin</code> shows the Admin key refusal.</li>
          <li>Text starting with <code>org</code> shows the whole-organization refusal.</li>
          <li>Text starting with <code>bad</code> shows "did not accept". Anything else is saved.</li>
          <li>In the not-working state, Try again fails the first time and works the second.</li>
        </ul>
        <p className="ckmock__jump">
          Jump to:{' '}
          {STATES.map((s) => (
            <a key={s} href={`?settings=claude-key&state=${s}${location.hash}`}>{s}</a>
          ))}
        </p>
      </section>
    </div>
  )
}
