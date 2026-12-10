import { useEffect, useRef, useState } from 'react'
import {
  ApiError, commitImport, getActiveImport, getImportJob, importErrorMessage, previewImport, retryImport,
  type ColumnMapping, type ImportPreview, type ImportStatus,
} from '../api/client'
import './ImportView.css'

type Step = 'checking' | 'upload' | 'map' | 'review' | 'progress'
// 'retrying' = a poll failed and a backed-off retry is scheduled; 'lost' = polling has
// stopped and only the user's "Check again" restarts it.
type PollState = 'ok' | 'retrying' | 'lost'
const FIELDS: Array<keyof ColumnMapping> = ['title', 'author', 'format', 'date_completed', 'rating', 'notes', 'shelf']
const REQUIRED: Array<keyof ColumnMapping> = ['title', 'author', 'date_completed']

const POLL_MS = 2000
const POLL_BACKOFF_CAP_MS = 30000
// Consecutive failures before polling stops. With the doubling below that is
// 4s + 8s + 16s + 30s ≈ 1 min of retries — long enough to ride out a deploy or a
// cold start, short enough that a dead backend doesn't poll silently forever (#106).
const POLL_MAX_FAILURES = 5
// fetch has no timeout of its own; a hung mount check would leave the file input disabled.
const ACTIVE_CHECK_TIMEOUT_MS = 8000

// The last job this browser started or resumed (#106). The server's /import/active is the
// source of truth for a job that is still RUNNING; this pointer only covers what the server
// can't say — "which finished job was I looking at?" — so the report and the failed-row
// retry survive a reload until the user dismisses them. It is never trusted: the poll
// validates it against the server, which 404s an id that isn't this user's.
const STORAGE_KEY = 'shelfwright.import.jobId'
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function readStoredJob(): string | null {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v && UUID_RE.test(v) ? v : null
  } catch {
    return null // storage blocked (private mode / policy) — resume still works via the server
  }
}

function storeJob(id: string | null) {
  try {
    if (id) localStorage.setItem(STORAGE_KEY, id)
    else localStorage.removeItem(STORAGE_KEY)
  } catch {
    // storage blocked — see readStoredJob
  }
}

function pollBackoffMs(failures: number): number {
  return Math.min(POLL_MS * 2 ** failures, POLL_BACKOFF_CAP_MS)
}

// A 4xx other than timeout/rate-limit won't fix itself on a retry (signed out, access
// revoked) — stop at once and let the user decide, rather than burning the retry budget.
function isPermanent(e: unknown): boolean {
  return e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 408 && e.status !== 429
}

export default function ImportView() {
  const [step, setStep] = useState<Step>('checking')
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<ImportPreview | null>(null)
  const [mapping, setMapping] = useState<ColumnMapping>({})
  const [toRead, setToRead] = useState(true)
  const [currently, setCurrently] = useState(true)
  const [jobId, setJobId] = useState<string | null>(null)
  const [status, setStatus] = useState<ImportStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [pollKey, setPollKey] = useState(0)
  const [pollState, setPollState] = useState<PollState>('ok')

  // Async handlers outlive the view when the user navigates mid-request; every
  // continuation checks this before touching state.
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  function resume(id: string) {
    storeJob(id)
    setJobId(id)
    setStatus(null)
    setPollState('ok')
    setStep('progress')
  }

  // On mount, pick up an import that is already running (or the finished one this browser
  // was last showing) instead of offering the upload step over a live job (#106).
  useEffect(() => {
    let settled = false
    // The check failing — or hanging — must not lock the user out of the upload step: fall
    // back to the local pointer, and commit's own 409 still guards against a duplicate
    // import (and switches to the running job).
    function settle(activeId: string | null) {
      if (settled) return
      settled = true
      window.clearTimeout(giveUp)
      const id = activeId ?? readStoredJob()
      if (id) {
        storeJob(id)
        setJobId(id)
        setStep('progress')
      } else {
        setStep('upload')
      }
    }
    const giveUp = window.setTimeout(() => settle(null), ACTIVE_CHECK_TIMEOUT_MS)
    getActiveImport().then((r) => settle(r.import_job_id), () => settle(null))
    return () => {
      settled = true
      window.clearTimeout(giveUp)
    }
  }, [])

  // Shared by the first preview and mapping re-previews: last-request-wins, so a slow
  // response for an earlier file/mapping can never overwrite a later one.
  const previewSeq = useRef(0)
  const [previewStale, setPreviewStale] = useState(false)

  async function onFile(f: File) {
    // A disabled <input> still delivers a queued change event; without this guard two quick
    // selections race and commit could pair file B with file A's column mapping.
    if (busy || step !== 'upload') return
    const seq = ++previewSeq.current
    setFile(f)
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const p = await previewImport(f)
      if (!mounted.current || seq !== previewSeq.current) return
      setPreview(p)
      setMapping(p.suggested_mapping)
      setPreviewStale(false)
      setStep('map')
    } catch (e) {
      if (!mounted.current || seq !== previewSeq.current) return
      setFile(null)
      setError(importErrorMessage(e, 'Could not read that file. Make sure it is a CSV with a header row.'))
    } finally {
      if (mounted.current && seq === previewSeq.current) setBusy(false)
    }
  }

  const missing = REQUIRED.filter((f) => !mapping[f])

  // Re-preview on every mapping edit so counts and the bad-date warning reflect what
  // commit will actually do. Last-request-wins guards out-of-order responses; Continue is
  // blocked while a preview is in flight or stale (a failed refresh would otherwise let
  // the user proceed on counts computed from a previous mapping).
  async function onMappingChange(field: keyof ColumnMapping, value: string | null) {
    const next = { ...mapping, [field]: value }
    setMapping(next)
    if (!file) return
    const seq = ++previewSeq.current
    setBusy(true)
    setError(null)
    try {
      const p = await previewImport(file, next)
      if (mounted.current && seq === previewSeq.current) {
        setPreview(p)
        setPreviewStale(false)
        setBusy(false)
      }
    } catch {
      if (mounted.current && seq === previewSeq.current) {
        setPreviewStale(true)
        setBusy(false)
        setError("Couldn't refresh the preview for that mapping — re-select a column to retry.")
      }
    }
  }

  async function onCommit() {
    if (!file || busy) return
    setBusy(true)
    setError(null)
    try {
      const res = await commitImport(file, mapping, { importToRead: toRead, importCurrentlyReading: currently })
      if (!mounted.current) {
        // Navigated away mid-commit: the job exists, so leave the pointer for the next mount.
        storeJob(res.import_job_id)
        return
      }
      resume(res.import_job_id)
    } catch (e) {
      if (!mounted.current) return
      // 409 import_in_flight: an import is already running (started in another tab, or the
      // mount check couldn't reach the server). Show that job rather than a dead end.
      if (e instanceof ApiError && e.status === 409) {
        const running = await getActiveImport().then((r) => r.import_job_id).catch(() => null)
        if (!mounted.current) return
        if (running) {
          setNotice('You already have an import running — here is its progress. You can start another once it finishes.')
          resume(running)
          return
        }
      }
      // 413 import_rows_limit / 409 / 429 carry a human message worth showing verbatim;
      // anything else falls back to the generic copy.
      setError(importErrorMessage(e, 'Import could not start. Please try again.'))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  async function onRetry() {
    if (!jobId || busy) return
    setBusy(true)
    setError(null)
    try {
      await retryImport(jobId)
      if (!mounted.current) return
      setStatus(null)
      setPollState('ok')
      setPollKey((k) => k + 1) // restart polling so progress reappears after retry
    } catch (e) {
      if (mounted.current) setError(importErrorMessage(e, 'Retry could not start. Please try again.'))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  function onCheckAgain() {
    setPollState('ok')
    setPollKey((k) => k + 1)
  }

  function onStartOver() {
    storeJob(null)
    previewSeq.current += 1
    setJobId(null)
    setStatus(null)
    setFile(null)
    setPreview(null)
    setMapping({})
    setPreviewStale(false)
    setError(null)
    setNotice(null)
    setPollState('ok')
    setStep('upload')
  }

  useEffect(() => {
    if (step !== 'progress' || !jobId) return
    const id = jobId
    let active = true
    let timer: number | undefined
    let failures = 0
    async function tick() {
      try {
        const s = await getImportJob(id)
        if (!active) return
        failures = 0
        setPollState('ok')
        setStatus(s)
        if (!s.complete) timer = window.setTimeout(tick, POLL_MS)
      } catch (e) {
        if (!active) return
        if (e instanceof ApiError && e.status === 404) {
          // Not this user's job, or it no longer exists: the pointer is stale, not the import.
          storeJob(null)
          setJobId(null)
          setStatus(null)
          setNotice(null)
          setStep('upload')
          return
        }
        failures += 1
        if (isPermanent(e) || failures >= POLL_MAX_FAILURES) {
          setPollState('lost')
          return
        }
        setPollState('retrying')
        timer = window.setTimeout(tick, pollBackoffMs(failures))
      }
    }
    tick()
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [step, jobId, pollKey])

  function downloadReport() {
    if (!status) return
    const header = 'title,author,status,outcome,skip_reason,error\n'
    const body = status.report
      .map((r) => [r.title, r.author, r.status, r.outcome, r.skip_reason, r.error]
        .map((v) => `"${(v ?? '').toString().replace(/"/g, '""')}"`).join(','))
      .join('\n')
    const url = URL.createObjectURL(new Blob([header + body], { type: 'text/csv' }))
    const a = document.createElement('a')
    a.href = url
    a.download = 'import-report.csv'
    a.click()
    URL.revokeObjectURL(url)
  }

  const done = (status?.counts.done ?? 0) + (status?.counts.failed ?? 0) + (status?.counts.skipped ?? 0)
  const checking = step === 'checking'
  const inputDisabled = checking || busy

  return (
    <div className="import">
      <h2>Import reading history</h2>
      {notice && <p className="import-notice" role="status">{notice}</p>}
      {error && <p className="import-error" role="alert">{error}</p>}

      {(step === 'upload' || checking) && (
        <div className="import-step">
          <p>Upload a CSV — a Goodreads export, or your own with title, author and date columns.</p>
          <label className={`import-file-label${inputDisabled ? ' import-file-label--disabled' : ''}`}>
            {checking ? 'Checking for an import in progress…' : busy ? 'Reading your file…' : 'Choose CSV file'}
            <input
              data-testid="import-file"
              type="file"
              accept=".csv,text/csv"
              disabled={inputDisabled}
              onChange={(e) => {
                const f = e.target.files?.[0]
                // Clear the input so picking the SAME file again (after a failed preview, or
                // after a finished import) still fires a change event.
                e.target.value = ''
                if (f) onFile(f)
              }}
            />
          </label>
        </div>
      )}

      {step === 'map' && preview && (
        <div className="import-step">
          <p>Detected: {preview.source}</p>
          <div className="import-counts">
            <span>{preview.counts.read_dated} read</span>
            <span>{preview.counts.to_read} to-read</span>
            <span>{preview.counts.currently_reading} currently-reading</span>
          </div>
          {preview.counts.bad_date > 0 && (
            <p className="import-warning">
              ⚠ {preview.counts.bad_date} of {preview.counts.total} rows have dates that couldn't be read
              {preview.bad_date_example ? <> (e.g. "{preview.bad_date_example}")</> : null}.
              These rows will be skipped — pick a different column or fix the dates in your file.
            </p>
          )}
          <div className="import-map-fields">
            {FIELDS.map((field) => (
              <label key={field}>
                {field}
                <select
                  value={mapping[field] ?? ''}
                  onChange={(e) => onMappingChange(field, e.target.value || null)}
                >
                  <option value="">—</option>
                  {preview.headers.map((h) => <option key={h} value={h}>{h}</option>)}
                </select>
              </label>
            ))}
          </div>
          {missing.length > 0 && <p className="import-error">Map required columns: {missing.join(', ')}</p>}
          <div className="import-actions">
            <button className="btn" disabled={missing.length > 0 || busy || previewStale} onClick={() => setStep('review')}>Continue</button>
          </div>
        </div>
      )}

      {step === 'review' && preview && (
        <div className="import-step">
          <p>{preview.counts.read_dated} books will be added to your history.</p>
          {preview.counts.bad_date > 0 && (
            <p className="import-warning">
              ⚠ {preview.counts.bad_date} rows will be skipped (unreadable dates). Go back to adjust
              the date column, or continue without them.
            </p>
          )}
          <label className="import-check-label">
            <input type="checkbox" checked={toRead} onChange={(e) => setToRead(e.target.checked)} />
            Import {preview.counts.to_read} to-read books as wishlist
          </label>
          <label className="import-check-label">
            <input type="checkbox" checked={currently} onChange={(e) => setCurrently(e.target.checked)} />
            Import {preview.counts.currently_reading} currently-reading as wishlist
          </label>
          <div className="import-actions">
            <button className="btn btn--ghost" disabled={busy} onClick={() => setStep('map')}>Back</button>
            <button className="btn" disabled={busy} onClick={onCommit}>Start import</button>
          </div>
        </div>
      )}

      {step === 'progress' && (
        <div className="import-step">
          <p className="import-progress-title">
            {status?.complete
              ? 'Import complete'
              : status
                ? 'Import in progress — it keeps running if you leave this page.'
                : 'Loading your import…'}
          </p>
          <div className="import-progress-bar">
            <span style={{ width: `${status && status.total_rows ? (done / status.total_rows) * 100 : 0}%` }} />
          </div>
          <p className="import-progress-count">{done} / {status?.total_rows ?? '…'}</p>
          {status && (
            <ul className="import-status-list">
              <li className="import-status-done">✓ {status.counts.done ?? 0} imported</li>
              <li className="import-status-failed">⚠ {status.counts.failed ?? 0} failed</li>
              <li className="import-status-skipped">⏭ {status.counts.skipped ?? 0} skipped</li>
            </ul>
          )}
          {pollState === 'retrying' && (
            <p className="import-progress-note" role="status">Trouble reaching the server — retrying…</p>
          )}
          {pollState === 'lost' && (
            <p className="import-error" role="alert">
              Lost contact with your import. Anything already started keeps running — check again
              to pick the progress back up.
            </p>
          )}
          {status && (status.stalled ?? 0) > 0 && (
            <p className="import-error">{status.stalled} row(s) appear stuck. You can retry them.</p>
          )}
          <div className="import-actions">
            {pollState === 'lost' && (
              <button className="btn btn--ghost" onClick={onCheckAgain}>Check again</button>
            )}
            {status && ((status.counts.failed ?? 0) > 0 || (status.stalled ?? 0) > 0) && (
              <button className="btn btn--danger" disabled={busy} onClick={onRetry}>Retry failed/stalled</button>
            )}
            {status?.complete && status.report.length > 0 && (
              <button className="btn btn--ghost" onClick={downloadReport}>Download report</button>
            )}
            {status?.complete && (
              <button className="btn btn--ghost" onClick={onStartOver}>Import another file</button>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
