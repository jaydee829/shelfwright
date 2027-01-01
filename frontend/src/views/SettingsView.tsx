import { useEffect, useState } from 'react'
import { getMyLibraries, searchLibraries, saveMyLibraries, type SavedLibrary } from '../api/client'
import ClaudeKeySection from '../components/ClaudeKeySection'
import LoadError from '../components/LoadError'
import { useLoad } from '../lib/useLoad'
import './SettingsView.css'

export default function SettingsView() {
  // `loaded` gates every write: Save PUTs the WHOLE list, so saving on top of a list we
  // never managed to read would silently replace the user's real one (GH #104).
  const libraries = useLoad(getMyLibraries)
  const loaded = libraries.data !== null
  const saved = libraries.data ?? []
  const setSaved = (next: SavedLibrary[]) => libraries.update(() => next)
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SavedLibrary[]>([])
  const [status, setStatus] = useState<string>('')

  useEffect(() => {
    const q = query.trim()
    // Clearing the timer only cancels a request that has not started. One already in flight can
    // answer after a newer one did (#105), so each run of this effect owns a token that the next
    // run revokes: only the latest query may write `results`, whether it succeeds or fails.
    let superseded = false
    const t = setTimeout(() => {
      if (!q) { setResults([]); return }
      searchLibraries(q)
        .then((found) => { if (!superseded) setResults(found) })
        .catch(() => { if (!superseded) setResults([]) })
    }, 300)
    return () => { superseded = true; clearTimeout(t) }
  }, [query])

  function add(lib: SavedLibrary) {
    if (!saved.some((s) => s.slug === lib.slug)) setSaved([...saved, lib])
  }
  function remove(slug: string) { setSaved(saved.filter((s) => s.slug !== slug)) }
  function move(i: number, delta: number) {
    const j = i + delta
    if (j < 0 || j >= saved.length) return
    const next = [...saved]
    ;[next[i], next[j]] = [next[j], next[i]]
    setSaved(next)
  }
  async function save() {
    if (!loaded) return
    setStatus('Saving…')
    try { await saveMyLibraries(saved); setStatus('Saved') } catch { setStatus('Save failed') }
  }

  return (
    <div className="settings">
      <header className="view-head">
        <h2>Libraries</h2>
        <div className="settings__actions">
          <button className="btn" disabled={!loaded} onClick={() => void save()}>Save</button>
          {status && <span className="settings__status" aria-live="polite">{status}</span>}
        </div>
      </header>
      <p className="settings__hint">Search for the library systems you have a Libby card for. We'll show live
        availability for these on your recommendations, in your priority order.</p>

      {libraries.failed && <LoadError what="your saved libraries" onRetry={libraries.retry} />}
      {!loaded && !libraries.failed && <p role="status">Loading saved libraries…</p>}

      <ul className="settings__saved">
        {saved.map((lib, i) => (
          <li key={lib.slug} className="settings__saved-row">
            <span>{lib.name}</span>
            <span className="settings__controls">
              <button className="btn btn--ghost" onClick={() => move(i, -1)} aria-label="Move up">↑</button>
              <button className="btn btn--ghost" onClick={() => move(i, 1)} aria-label="Move down">↓</button>
              <button className="btn btn--ghost" onClick={() => remove(lib.slug)}>Remove</button>
            </span>
          </li>
        ))}
      </ul>

      <input className="settings__search" placeholder="Search for your library…"
             aria-label="Search for your library" disabled={!loaded}
             value={query} onChange={(e) => setQuery(e.target.value)} />
      <ul className="settings__results">
        {results.map((lib) => (
          <li key={lib.slug} className="settings__result-row">
            <span>{lib.name}</span>
            <button className="btn" onClick={() => add(lib)}>Add</button>
          </li>
        ))}
      </ul>

      {/* #192: present only when the key routes say the feature is available (dark until CLAUDE_OWN_KEYS). */}
      <ClaudeKeySection />
    </div>
  )
}
