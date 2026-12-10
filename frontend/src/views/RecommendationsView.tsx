import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'
import { getRecommendations, getAvailability, setRecommendationStatus, type BookAvailability, type Recommendation } from '../api/client'
import BookLinks from '../components/BookLinks'
import { GenreIcon } from '../components/GenreIcon'
import LoadError from '../components/LoadError'
import { NewMarker } from '../components/NewMarker'
import { computeNewIds, markSeen } from '../lib/lastVisit'
import { useLoad } from '../lib/useLoad'
import './RecommendationsView.css'

function ReadBadge({ r }: { r: Recommendation }) {
  if (r.read_status === 'reread') {
    const year = r.last_read ? r.last_read.slice(0, 4) : null
    const stars = r.rating ? ` · ${'★'.repeat(r.rating)}` : ''
    return <span className="rec-badge reread">{year ? `Re-read · ${year}${stars}` : `Re-read${stars}`}</span>
  }
  // Recommendations are new-to-you by assumption, so a "New" (not-a-reread) badge is noise.
  // Only the meaningful "Re-read" case gets a badge.
  return null
}

interface Picks {
  recs: Recommendation[]
  newIds: Set<string>
}

// Measure "new since last visit" BEFORE marking these ids seen, and freeze it alongside the
// recs. A later dismiss only filters `recs` — `newIds` stays frozen, so the remaining markers
// persist and the header count (derived below) simply decrements.
async function loadPicks(): Promise<Picks> {
  const recs = await getRecommendations()
  const ids = recs.map((r) => r.id)
  const newIds = computeNewIds('recs', ids)
  markSeen('recs', ids)
  return { recs, newIds }
}

const NO_NEW: Set<string> = new Set()

export default function RecommendationsView() {
  const navigate = useNavigate()
  const picks = useLoad(loadPicks)
  const [avail, setAvail] = useState<Record<string, BookAvailability>>({})
  const [busy, setBusy] = useState<string | null>(null)
  const [failedId, setFailedId] = useState<string | null>(null)
  const [gone, setGone] = useState<Set<string>>(new Set())

  // Dismissals live in `gone`, not in the loaded data, so `loaded` keeps its identity and
  // availability is fetched once per successful load rather than again after every dismiss.
  const loaded = picks.data
  useEffect(() => {
    if (!loaded || loaded.recs.length === 0) return
    let live = true
    getAvailability(loaded.recs.map((r) => r.work_id))
      .then((a) => {
        if (live) setAvail(a)
      })
      .catch(() => { /* links-only fallback: leave avail empty */ })
    return () => {
      live = false
    }
  }, [loaded])

  const recs = useMemo(() => (loaded ? loaded.recs.filter((r) => !gone.has(r.id)) : null), [loaded, gone])
  const newIds = loaded?.newIds ?? NO_NEW
  const visibleNewCount = useMemo(() => (recs ? recs.filter((r) => newIds.has(r.id)).length : 0), [recs, newIds])

  async function resolve(id: string, status: 'Dismissed' | 'Removed') {
    setBusy(id)
    setFailedId(null)
    try {
      await setRecommendationStatus(id, status)
      setGone((cur) => new Set(cur).add(id))
    } catch {
      setFailedId(id)
    } finally { setBusy(null) }
  }
  function readThis(r: Recommendation) {
    navigate('/add', { state: { title: r.title, author: r.authors.join(', '), suggestionId: r.id } })
  }

  if (picks.failed) return <LoadError what="your picks" onRetry={picks.retry} />
  if (recs === null) return <p>Loading…</p>
  if (recs.length === 0) return <p>No recommendations right now — ask the Librarian in Chat for ideas.</p>

  return (
    <div>
      <header className="view-head">
        <h2>Recommendations</h2>
        {visibleNewCount > 0 && <span className="view-head__summary">{visibleNewCount} new</span>}
      </header>
      <div className="rec-list">
        {recs.map((r) => (
          <article key={r.id} className="book-card rec-card">
            <GenreIcon className="rec-genre" genres={r.genres} />
            {newIds.has(r.id) && <NewMarker kind="new" />}
            <div className="rec-head">
              <span className="rec-title">{r.title}</span>
              <span className="rec-authors">{r.authors.join(', ')}</span>
              <ReadBadge r={r} />
            </div>
            {r.justification && <p className="rec-why">{r.justification}</p>}
            <div className="rec-actions">
              <button className="btn" onClick={() => readThis(r)}>✓ I read this</button>
              <button className="btn btn--ghost" onClick={() => void resolve(r.id, 'Removed')} disabled={busy === r.id}>Not right now</button>
              <button className="btn btn--ghost" onClick={() => void resolve(r.id, 'Dismissed')} disabled={busy === r.id}>Not for me</button>
            </div>
            {failedId === r.id && (
              <p className="inline-error" role="alert">
                Couldn't update this pick — try again.
              </p>
            )}
            <BookLinks availability={avail[r.work_id]} />
          </article>
        ))}
      </div>
    </div>
  )
}
