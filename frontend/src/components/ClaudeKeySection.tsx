import { useEffect, useState } from 'react'
import {
  ClaudeKeyError,
  changeClaudeKey,
  checkClaudeKey,
  getClaudeKey,
  removeClaudeKey,
  saveClaudeKey,
  type ClaudeKeyStatus,
  type ClaudePreset,
  type SavedClaudeKeyStatus,
} from '../api/client'
import { WORKING_SENTENCE, notWorkingSentence, outcomeSentence } from '../lib/claudeKeyWords'
import ClaudeKeySettings, { type Busy, type KeyMessage } from './ClaudeKeySettings'

// The key section on the Settings page (#192, slice 4), wired to the key routes of slice 2. It shows only when the
// status route says the feature is available; when it says not, or cannot be read, the section is absent.
// Each setting saves on its own (a PATCH with only that field); the switch and the preset change on screen at once and
// go back, with a sentence, if the server refuses.

type Loaded = Extract<ClaudeKeyStatus, { available: true }>

function sentenceOf(error: unknown): string {
  return outcomeSentence(error instanceof ClaudeKeyError ? error.outcome : 'unknown')
}

/** `arrive`: the page was opened at the section's own address, `/settings/claude-key`. */
export default function ClaudeKeySection({ arrive = false }: { arrive?: boolean } = {}) {
  const [state, setState] = useState<Loaded | null>(null)
  const [busy, setBusy] = useState<Busy>(null)
  const [message, setMessage] = useState<KeyMessage | null>(null)

  useEffect(() => {
    let gone = false
    getClaudeKey()
      .then((found) => { if (!gone && found.available) setState(found) })
      .catch(() => { /* absent, not greyed: a failed read shows nothing */ })
    return () => { gone = true }
  }, [])

  if (state === null) return null
  const saved: SavedClaudeKeyStatus | null = state.saved ? state : null

  function adopt(next: ClaudeKeyStatus) {
    if (next.available) setState(next)
  }

  async function run(kind: Exclude<Busy, null>, action: () => Promise<void>) {
    setBusy(kind)
    setMessage(null)
    try {
      await action()
    } finally {
      setBusy(null)
    }
  }

  function fail(error: unknown) {
    setMessage({ text: sentenceOf(error), tone: 'error' })
    // The key may have gone elsewhere (removed in another tab): read the status again.
    if (error instanceof ClaudeKeyError && (error.outcome === 'no_key' || error.outcome === 'key_changed')) {
      getClaudeKey().then(adopt).catch(() => {})
    }
  }

  const statusLine = (next: ClaudeKeyStatus) =>
    next.available && next.saved
      ? next.status === 'working'
        ? WORKING_SENTENCE
        : `Saved. ${notWorkingSentence(next.status_reason)}`
      : ''

  function save(pasted: string) {
    void run('save', async () => {
      try {
        const next = await saveClaudeKey(pasted)
        adopt(next)
        setMessage({ text: statusLine(next), tone: 'ok' })
      } catch (error) {
        fail(error)
      }
    })
  }

  function check() {
    void run('check', async () => {
      try {
        const next = await checkClaudeKey()
        adopt(next)
        setMessage({ text: statusLine(next), tone: 'ok' })
      } catch (error) {
        fail(error)
      }
    })
  }

  function change(field: Partial<{ enabled: boolean; preset: ClaudePreset; daily_cap: number }>, said: string) {
    if (!saved) return
    const before = saved
    // On screen at once; back as it was, with a sentence, if the server refuses.
    setState({ ...saved, ...field })
    void run('settings', async () => {
      try {
        adopt(await changeClaudeKey(field))
        setMessage({ text: said, tone: 'ok' })
      } catch (error) {
        setState(before)
        fail(error)
      }
    })
  }

  function setCap(cap: number) {
    if (!Number.isInteger(cap)) {
      setMessage({ text: outcomeSentence('cap_out_of_range'), tone: 'error' })
      return
    }
    change({ daily_cap: cap }, `Daily limit saved: ${cap} replies a day.`)
  }

  function remove() {
    void run('remove', async () => {
      try {
        await removeClaudeKey()
        setState({ available: true, saved: false, presets_offered: state!.presets_offered })
        setMessage({ text: 'Your key was removed from Shelfwright.', tone: 'ok' })
      } catch (error) {
        fail(error)
      }
    })
  }

  return (
    <ClaudeKeySettings
      arrive={arrive}
      savedKey={saved}
      presetsOffered={state.presets_offered}
      busy={busy}
      message={message}
      onCheckAndSave={save}
      onToggle={(enabled) => change({ enabled }, enabled ? 'Switched on.' : 'Switched off.')}
      onRetry={check}
      onRemove={remove}
      onPresetChange={(preset) => change({ preset }, 'Model choice saved.')}
      onDailyCapChange={setCap}
    />
  )
}
