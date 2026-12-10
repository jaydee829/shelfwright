import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'

// Prevent Firebase from throwing auth/invalid-api-key under test (no env keys).
vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))

import ImportView from './ImportView'
import * as client from '../api/client'
import { ApiError } from '../api/client'

const STORAGE_KEY = 'shelfwright.import.jobId'
const JOB_A = '11111111-1111-4111-8111-111111111111'
const JOB_B = '22222222-2222-4222-8222-222222222222'

let activeImport: MockInstance<typeof client.getActiveImport>

beforeEach(() => {
  // Default: the server reports no import in flight, so the view lands on the upload step.
  activeImport = vi.spyOn(client, 'getActiveImport').mockResolvedValue({ import_job_id: null })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  localStorage.clear()
})

const PREVIEW: client.ImportPreview = {
  source: 'goodreads',
  headers: ['Title', 'Author'],
  suggested_mapping: { title: 'Title', author: 'Author', date_completed: 'Date Read' },
  preview_rows: [{ title: 'Dune', author: 'Frank Herbert', format: 'ebook', date_completed: '2024-03-05', rating: 5, shelf: 'read' }],
  counts: { read_dated: 1, read_undated: 0, bad_date: 0, to_read: 1, currently_reading: 0, total: 2 },
  bad_date_example: null,
}

const BAD_DATE_PREVIEW: client.ImportPreview = {
  ...PREVIEW,
  counts: { read_dated: 0, read_undated: 0, bad_date: 2, to_read: 0, currently_reading: 0, total: 2 },
  bad_date_example: 'October 14, 2017 0:34',
}

const RUNNING: client.ImportStatus = {
  import_job_id: JOB_A, source: 'goodreads', total_rows: 2,
  counts: { processing: 1, done: 1 }, outcomes: { linked: 1 }, complete: false, stalled: 0, report: [],
}

const COMPLETE: client.ImportStatus = {
  import_job_id: JOB_A, source: 'goodreads', total_rows: 2,
  counts: { done: 1, skipped: 1 }, outcomes: { linked: 1 }, complete: true, stalled: 0,
  report: [{ title: 'Blank', author: 'No Date', status: 'skipped', outcome: null, skip_reason: 'no_date', error: null }],
}

const csvFile = () => new File(['Title,Author\nDune,Frank Herbert'], 'export.csv', { type: 'text/csv' })

const fileInput = () => screen.getByTestId('import-file') as HTMLInputElement

/** Wait out the mount-time "is an import already running?" check, then pick a file. */
async function uploadFile() {
  await waitFor(() => expect(fileInput()).toBeEnabled())
  fireEvent.change(fileInput(), { target: { files: [csvFile()] } })
}

/** Upload → map → review → click "Start import". */
async function startImport() {
  await uploadFile()
  await screen.findByText(/Detected: goodreads/i)
  fireEvent.click(screen.getByRole('button', { name: /continue/i }))
  fireEvent.click(screen.getByRole('button', { name: /start import/i }))
}

/** Fake-timer tests: run pending promise continuations, then advance the clock by `ms`. */
async function advance(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

describe('ImportView', () => {
  it('previews after upload and advances to mapping', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    render(<ImportView />)
    await uploadFile()
    await waitFor(() => expect(screen.getByText(/Detected: goodreads/i)).toBeInTheDocument())
    expect(screen.getByText(/1 read/i)).toBeInTheDocument()
  })

  it('re-previews with the edited mapping and warns about unreadable dates', async () => {
    const spy = vi.spyOn(client, 'previewImport')
      .mockResolvedValueOnce(PREVIEW)
      .mockResolvedValueOnce(BAD_DATE_PREVIEW)
    render(<ImportView />)
    await uploadFile()
    await screen.findByText(/Detected: goodreads/i)
    expect(screen.queryByText(/couldn't be read/i)).not.toBeInTheDocument()
    // FIELDS order: title, author, format, date_completed, ...
    const dateSelect = screen.getAllByRole('combobox')[3]
    fireEvent.change(dateSelect, { target: { value: 'Author' } })
    await screen.findByText(/2 of 2 rows have dates that couldn't be read/i)
    expect(screen.getByText(/October 14, 2017 0:34/)).toBeInTheDocument()
    expect(spy).toHaveBeenLastCalledWith(
      expect.any(File),
      expect.objectContaining({ date_completed: 'Author' }),
    )
  })

  it('review step notes how many rows will be skipped for unreadable dates', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(BAD_DATE_PREVIEW)
    render(<ImportView />)
    await uploadFile()
    await screen.findByText(/Detected: goodreads/i)
    fireEvent.click(screen.getByRole('button', { name: /continue/i }))
    expect(screen.getByText(/2 rows will be skipped \(unreadable dates\)/i)).toBeInTheDocument()
  })

  it('disables Continue while a mapping re-preview is in flight', async () => {
    let resolveSecond!: (p: client.ImportPreview) => void
    vi.spyOn(client, 'previewImport')
      .mockResolvedValueOnce(PREVIEW)
      .mockImplementationOnce(() => new Promise((res) => { resolveSecond = res }))
    render(<ImportView />)
    await uploadFile()
    await screen.findByText(/Detected: goodreads/i)
    fireEvent.change(screen.getAllByRole('combobox')[3], { target: { value: 'Author' } })
    expect(screen.getByRole('button', { name: /continue/i })).toBeDisabled()
    resolveSecond(BAD_DATE_PREVIEW)
    await screen.findByText(/2 of 2 rows have dates that couldn't be read/i)
    expect(screen.getByRole('button', { name: /continue/i })).toBeEnabled()
  })

  it('blocks Continue and shows an error when the re-preview fails, until one succeeds', async () => {
    vi.spyOn(client, 'previewImport')
      .mockResolvedValueOnce(PREVIEW)
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(BAD_DATE_PREVIEW)
    render(<ImportView />)
    await uploadFile()
    await screen.findByText(/Detected: goodreads/i)
    fireEvent.change(screen.getAllByRole('combobox')[3], { target: { value: 'Author' } })
    await screen.findByText(/couldn't refresh the preview/i)
    expect(screen.getByRole('button', { name: /continue/i })).toBeDisabled()
    // re-selecting a column retries; a successful preview clears the block
    fireEvent.change(screen.getAllByRole('combobox')[3], { target: { value: 'Title' } })
    await screen.findByText(/2 of 2 rows have dates that couldn't be read/i)
    expect(screen.getByRole('button', { name: /continue/i })).toBeEnabled()
  })

  it('commits and then polls status to completion', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    vi.spyOn(client, 'commitImport').mockResolvedValue({ import_job_id: 'j1', total_rows: 2, enqueued: 2 })
    vi.spyOn(client, 'getImportJob').mockResolvedValue({
      import_job_id: 'j1', source: 'goodreads', total_rows: 2,
      counts: { done: 2 }, outcomes: { linked: 2 }, complete: true, stalled: 0, report: [],
    })
    render(<ImportView />)
    await startImport()
    await waitFor(() => expect(screen.getByText(/2 \/ 2/)).toBeInTheDocument())
  })

  it('surfaces the server detail.message when commit is rejected over the row cap (#100)', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    // #100: a persistent mockRejectedValue overrides EVERY call (vitest#1692) and would fail
    // as an "unhandled error" outside the awaited assertion — use ...Once (frontend-test-pitfalls).
    vi.spyOn(client, 'commitImport').mockRejectedValueOnce(
      new ApiError(413, 'This import has 301 rows; your current limit is 300. Split the file.'),
    )
    render(<ImportView />)
    await startImport()
    await screen.findByText(/your current limit is 300/i)
  })

  it('offers retry when rows are stalled (not yet complete)', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    vi.spyOn(client, 'commitImport').mockResolvedValue({ import_job_id: 'j1', total_rows: 2, enqueued: 2 })
    vi.spyOn(client, 'getImportJob').mockResolvedValue({
      import_job_id: 'j1', source: 'goodreads', total_rows: 2,
      counts: { processing: 1, done: 1 }, outcomes: {}, complete: false, stalled: 1, report: [],
    })
    vi.spyOn(client, 'retryImport').mockResolvedValue({ retried: 1 })
    render(<ImportView />)
    await startImport()
    await waitFor(() => expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument())
  })
})

describe('ImportView — resuming an import after navigation/reload (#106)', () => {
  it('resumes the job the server reports as in flight', async () => {
    activeImport.mockResolvedValueOnce({ import_job_id: JOB_A })
    const poll = vi.spyOn(client, 'getImportJob').mockResolvedValue(RUNNING)
    render(<ImportView />)
    await screen.findByText(/keeps running if you leave/i)
    expect(screen.getByText('1 / 2')).toBeInTheDocument()
    expect(screen.getByText(/1 imported/)).toBeInTheDocument()
    expect(poll).toHaveBeenCalledWith(JOB_A)
    // no way to start a second import over the live one
    expect(screen.queryByTestId('import-file')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /import another file/i })).not.toBeInTheDocument()
    expect(localStorage.getItem(STORAGE_KEY)).toBe(JOB_A)
  })

  it('prefers the server-reported job over a different locally remembered one', async () => {
    localStorage.setItem(STORAGE_KEY, JOB_B)
    activeImport.mockResolvedValueOnce({ import_job_id: JOB_A })
    const poll = vi.spyOn(client, 'getImportJob').mockResolvedValue(RUNNING)
    render(<ImportView />)
    await screen.findByText(/keeps running if you leave/i)
    expect(poll).toHaveBeenCalledWith(JOB_A)
    expect(poll).not.toHaveBeenCalledWith(JOB_B)
    expect(localStorage.getItem(STORAGE_KEY)).toBe(JOB_A)
  })

  it('shows the remembered job’s report when it finished while the user was away', async () => {
    localStorage.setItem(STORAGE_KEY, JOB_A)
    const poll = vi.spyOn(client, 'getImportJob').mockResolvedValue(COMPLETE)
    render(<ImportView />)
    await screen.findByText(/import complete/i)
    expect(poll).toHaveBeenCalledWith(JOB_A)
    expect(screen.getByText('2 / 2')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /download report/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /import another file/i })).toBeInTheDocument()
  })

  it('falls back to the remembered job when the in-flight check itself fails', async () => {
    localStorage.setItem(STORAGE_KEY, JOB_A)
    activeImport.mockRejectedValueOnce(new Error('network down'))
    const poll = vi.spyOn(client, 'getImportJob').mockResolvedValue(RUNNING)
    render(<ImportView />)
    await screen.findByText(/keeps running if you leave/i)
    expect(poll).toHaveBeenCalledWith(JOB_A)
  })

  it('lands on the upload step when the in-flight check fails and nothing is remembered', async () => {
    activeImport.mockRejectedValueOnce(new Error('network down'))
    const poll = vi.spyOn(client, 'getImportJob')
    render(<ImportView />)
    await waitFor(() => expect(fileInput()).toBeEnabled())
    expect(poll).not.toHaveBeenCalled()
  })

  it('drops a remembered job the server does not recognise (404) and returns to upload', async () => {
    vi.useFakeTimers()
    localStorage.setItem(STORAGE_KEY, JOB_B)
    const poll = vi.spyOn(client, 'getImportJob').mockRejectedValueOnce(new ApiError(404, 'import job not found'))
    render(<ImportView />)
    await advance()
    expect(poll).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull()
    expect(fileInput()).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    // A stale pointer is not retried. The 1ms step first drains a 0ms housekeeping timer
    // the test environment (not the view) can leave queued when this runs mid-suite; a
    // poll retry would be >= 2s out and would still be counted here.
    await advance(1)
    expect(vi.getTimerCount()).toBe(0)
    await advance(120_000)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it('never sends a remembered value that is not a job id to the server', async () => {
    localStorage.setItem(STORAGE_KEY, '../history')
    const poll = vi.spyOn(client, 'getImportJob')
    render(<ImportView />)
    await waitFor(() => expect(fileInput()).toBeEnabled())
    expect(poll).not.toHaveBeenCalled()
  })

  it('remembers a newly committed job, and "Import another file" forgets it and resets the form', async () => {
    const previewSpy = vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    vi.spyOn(client, 'commitImport').mockResolvedValueOnce({ import_job_id: JOB_A, total_rows: 2, enqueued: 2 })
    vi.spyOn(client, 'getImportJob').mockResolvedValue(COMPLETE)
    render(<ImportView />)
    await startImport()
    await screen.findByText(/import complete/i)
    expect(localStorage.getItem(STORAGE_KEY)).toBe(JOB_A)

    fireEvent.click(screen.getByRole('button', { name: /import another file/i }))
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull()
    expect(fileInput()).toBeEnabled()
    expect(fileInput().value).toBe('')
    expect(screen.queryByText(/import complete/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Detected: goodreads/i)).not.toBeInTheDocument()

    // the reset form is live: a fresh selection previews again
    fireEvent.change(fileInput(), { target: { files: [csvFile()] } })
    await screen.findByText(/Detected: goodreads/i)
    expect(previewSpy).toHaveBeenCalledTimes(2)
  })

  it('does not resume into a job when unmounted before the in-flight check returns', async () => {
    let resolveActive!: (v: { import_job_id: string | null }) => void
    activeImport.mockImplementationOnce(() => new Promise((res) => { resolveActive = res }))
    const poll = vi.spyOn(client, 'getImportJob')
    const { unmount } = render(<ImportView />)
    unmount()
    await act(async () => { resolveActive({ import_job_id: JOB_A }) })
    expect(poll).not.toHaveBeenCalled()
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull()
  })
})

describe('ImportView — status polling (#106)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    activeImport.mockResolvedValueOnce({ import_job_id: JOB_A })
  })

  it('polls every 2s while the job is running and stops once it completes', async () => {
    const poll = vi.spyOn(client, 'getImportJob')
      .mockResolvedValueOnce(RUNNING)
      .mockResolvedValueOnce(RUNNING)
      .mockResolvedValueOnce(COMPLETE)
    render(<ImportView />)
    await advance()
    expect(poll).toHaveBeenCalledTimes(1)
    await advance(1999)
    expect(poll).toHaveBeenCalledTimes(1)
    await advance(1)
    expect(poll).toHaveBeenCalledTimes(2)
    await advance(2000)
    expect(poll).toHaveBeenCalledTimes(3)
    expect(screen.getByText(/import complete/i)).toBeInTheDocument()
    // terminal: no timer left, and no further requests however long the view stays open
    expect(vi.getTimerCount()).toBe(0)
    await advance(600_000)
    expect(poll).toHaveBeenCalledTimes(3)
  })

  it('backs off 4s → 8s → 16s → capped 30s, then stops with a visible error after 5 failures', async () => {
    const poll = vi.spyOn(client, 'getImportJob')
      .mockRejectedValueOnce(new Error('down'))
      .mockRejectedValueOnce(new Error('down'))
      .mockRejectedValueOnce(new Error('down'))
      .mockRejectedValueOnce(new Error('down'))
      .mockRejectedValueOnce(new Error('down'))
    render(<ImportView />)
    await advance()
    expect(poll).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/trouble reaching the server/i)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    await advance(3999)
    expect(poll).toHaveBeenCalledTimes(1)
    await advance(1)
    expect(poll).toHaveBeenCalledTimes(2)

    await advance(7999)
    expect(poll).toHaveBeenCalledTimes(2)
    await advance(1)
    expect(poll).toHaveBeenCalledTimes(3)

    await advance(15_999)
    expect(poll).toHaveBeenCalledTimes(3)
    await advance(1)
    expect(poll).toHaveBeenCalledTimes(4)

    // uncapped doubling would wait 32s here; the cap makes it 30s
    await advance(29_999)
    expect(poll).toHaveBeenCalledTimes(4)
    await advance(1)
    expect(poll).toHaveBeenCalledTimes(5)

    expect(screen.getByRole('alert')).toHaveTextContent(/lost contact with your import/i)
    expect(screen.queryByText(/trouble reaching the server/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /check again/i })).toBeInTheDocument()
    expect(vi.getTimerCount()).toBe(0)
    await advance(600_000)
    expect(poll).toHaveBeenCalledTimes(5)
  })

  it('"Check again" recovers from the lost-contact state and resumes normal polling', async () => {
    const poll = vi.spyOn(client, 'getImportJob')
      .mockRejectedValueOnce(new ApiError(403, 'forbidden'))
      .mockResolvedValueOnce(RUNNING)
      .mockResolvedValueOnce(COMPLETE)
    render(<ImportView />)
    await advance()
    expect(screen.getByRole('alert')).toHaveTextContent(/lost contact/i)

    fireEvent.click(screen.getByRole('button', { name: /check again/i }))
    await advance()
    expect(poll).toHaveBeenCalledTimes(2)
    expect(poll).toHaveBeenLastCalledWith(JOB_A)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /check again/i })).not.toBeInTheDocument()
    expect(screen.getByText('1 / 2')).toBeInTheDocument()

    await advance(2000)
    expect(poll).toHaveBeenCalledTimes(3)
    expect(screen.getByText(/import complete/i)).toBeInTheDocument()
  })

  it('a successful poll resets the backoff and clears the retrying note', async () => {
    const poll = vi.spyOn(client, 'getImportJob')
      .mockRejectedValueOnce(new Error('blip'))
      .mockRejectedValueOnce(new Error('blip'))
      .mockResolvedValueOnce(RUNNING)
      .mockRejectedValueOnce(new Error('blip'))
      .mockResolvedValueOnce(RUNNING)
    render(<ImportView />)
    await advance()
    await advance(4000)
    await advance(8000)
    expect(poll).toHaveBeenCalledTimes(3)
    expect(screen.queryByText(/trouble reaching the server/i)).not.toBeInTheDocument()
    expect(screen.getByText('1 / 2')).toBeInTheDocument()

    await advance(2000) // 4th call fails: first failure of a NEW streak
    expect(poll).toHaveBeenCalledTimes(4)
    // progress already shown stays on screen through the blip
    expect(screen.getByText('1 / 2')).toBeInTheDocument()
    await advance(3999)
    expect(poll).toHaveBeenCalledTimes(4)
    await advance(1) // 4s, not the 16s a carried-over streak would wait
    expect(poll).toHaveBeenCalledTimes(5)
  })

  it.each([401, 403])('stops at once on a %i (retrying cannot fix it)', async (status) => {
    const poll = vi.spyOn(client, 'getImportJob').mockRejectedValueOnce(new ApiError(status, 'nope'))
    render(<ImportView />)
    await advance()
    expect(screen.getByRole('alert')).toHaveTextContent(/lost contact/i)
    expect(vi.getTimerCount()).toBe(0)
    await advance(600_000)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it.each([408, 429, 500, 503])('treats a %i as transient and retries with backoff', async (status) => {
    const poll = vi.spyOn(client, 'getImportJob')
      .mockRejectedValueOnce(new ApiError(status, 'later'))
      .mockResolvedValueOnce(COMPLETE)
    render(<ImportView />)
    await advance()
    expect(screen.getByText(/trouble reaching the server/i)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await advance(4000)
    expect(poll).toHaveBeenCalledTimes(2)
    expect(screen.getByText(/import complete/i)).toBeInTheDocument()
  })

  it.each([
    ['a scheduled 2s poll', () => Promise.resolve(RUNNING)],
    ['a backed-off retry', () => Promise.reject(new Error('down'))],
  ])('unmount cancels %s — no leaked timer, no further requests', async (_label, firstPoll) => {
    const poll = vi.spyOn(client, 'getImportJob').mockImplementationOnce(firstPoll)
    const { unmount } = render(<ImportView />)
    await advance()
    expect(poll).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(1)
    unmount()
    expect(vi.getTimerCount()).toBe(0)
    await advance(600_000)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it('unmount during an in-flight poll schedules nothing when it settles', async () => {
    let rejectPoll!: (e: Error) => void
    const poll = vi.spyOn(client, 'getImportJob')
      .mockImplementationOnce(() => new Promise((_res, rej) => { rejectPoll = rej }))
    const { unmount } = render(<ImportView />)
    await advance()
    unmount()
    rejectPoll(new Error('down'))
    await advance()
    expect(vi.getTimerCount()).toBe(0)
    await advance(600_000)
    expect(poll).toHaveBeenCalledTimes(1)
  })
})

describe('ImportView — file input (#106)', () => {
  it('is disabled while checking for an import in progress, then enabled', async () => {
    let resolveActive!: (v: { import_job_id: string | null }) => void
    activeImport.mockImplementationOnce(() => new Promise((res) => { resolveActive = res }))
    const previewSpy = vi.spyOn(client, 'previewImport')
    render(<ImportView />)
    expect(fileInput()).toBeDisabled()
    expect(screen.getByText(/checking for an import in progress/i)).toBeInTheDocument()
    // a selection that lands during the check must not start a preview
    fireEvent.change(fileInput(), { target: { files: [csvFile()] } })
    expect(previewSpy).not.toHaveBeenCalled()

    await act(async () => { resolveActive({ import_job_id: null }) })
    expect(fileInput()).toBeEnabled()
    expect(screen.getByText(/choose csv file/i)).toBeInTheDocument()
  })

  it('unlocks after 8s if the in-flight check hangs, and ignores its late answer', async () => {
    vi.useFakeTimers()
    let resolveActive!: (v: { import_job_id: string | null }) => void
    activeImport.mockImplementationOnce(() => new Promise((res) => { resolveActive = res }))
    const poll = vi.spyOn(client, 'getImportJob')
    render(<ImportView />)
    await advance(7999)
    expect(fileInput()).toBeDisabled()
    await advance(1)
    expect(fileInput()).toBeEnabled()
    expect(vi.getTimerCount()).toBe(0)

    // the user may already be mid-upload: a late "job running" must not yank the view away
    // (commit's 409 handling is what switches to a running job from here)
    await act(async () => { resolveActive({ import_job_id: JOB_A }) })
    expect(fileInput()).toBeEnabled()
    expect(poll).not.toHaveBeenCalled()
  })

  it('is disabled while a preview is in flight, and a second selection is ignored', async () => {
    let resolvePreview!: (p: client.ImportPreview) => void
    const previewSpy = vi.spyOn(client, 'previewImport')
      .mockImplementationOnce(() => new Promise((res) => { resolvePreview = res }))
    render(<ImportView />)
    await uploadFile()
    expect(fileInput()).toBeDisabled()
    fireEvent.change(fileInput(), { target: { files: [new File(['x'], 'other.csv', { type: 'text/csv' })] } })
    expect(previewSpy).toHaveBeenCalledTimes(1)
    expect((previewSpy.mock.calls[0][0] as File).name).toBe('export.csv')

    await act(async () => { resolvePreview(PREVIEW) })
    expect(screen.getByText(/Detected: goodreads/i)).toBeInTheDocument()
  })

  it('clears the input after each selection so the same file can be picked again after a failure', async () => {
    const previewSpy = vi.spyOn(client, 'previewImport')
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(PREVIEW)
    render(<ImportView />)
    await waitFor(() => expect(fileInput()).toBeEnabled())
    const clearValue = vi.spyOn(fileInput(), 'value', 'set')
    fireEvent.change(fileInput(), { target: { files: [csvFile()] } })
    // browsers only fire `change` when the value differs — resetting it is what makes a
    // same-file re-selection possible (jsdom fires regardless, so assert the reset itself)
    expect(clearValue).toHaveBeenCalledWith('')

    await screen.findByText(/could not read that file/i)
    expect(fileInput()).toBeEnabled()
    fireEvent.change(fileInput(), { target: { files: [csvFile()] } })
    await screen.findByText(/Detected: goodreads/i)
    expect(previewSpy).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(/could not read that file/i)).not.toBeInTheDocument()
  })
})

describe('ImportView — limits and refusals are surfaced (#106)', () => {
  it('shows the server’s own message when the preview is refused (file over the row ceiling)', async () => {
    vi.spyOn(client, 'previewImport').mockRejectedValueOnce(
      new ApiError(422, 'File has 2500 rows; the limit is 2000.'),
    )
    render(<ImportView />)
    await uploadFile()
    expect(await screen.findByRole('alert')).toHaveTextContent('File has 2500 rows; the limit is 2000.')
    expect(fileInput()).toBeEnabled()
  })

  it.each([
    [413, 'This import has 301 rows; your current limit is 300. Split the file.'],
    [429, 'You have reached today’s import limit. Try again tomorrow.'],
  ])('shows the server message for a %i on commit and stays on review so it can be retried', async (status, message) => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    vi.spyOn(client, 'commitImport').mockRejectedValueOnce(new ApiError(status, message))
    render(<ImportView />)
    await startImport()
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(screen.getByRole('button', { name: /start import/i })).toBeEnabled()
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull()
  })

  it('on 409 import_in_flight, switches to the import that is already running', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    vi.spyOn(client, 'commitImport').mockRejectedValueOnce(
      new ApiError(409, 'Your previous import is still running — wait for it to finish before starting another.'),
    )
    // mount check: nothing running (default); after the 409: the server names the running job
    activeImport.mockResolvedValueOnce({ import_job_id: null }).mockResolvedValueOnce({ import_job_id: JOB_A })
    const poll = vi.spyOn(client, 'getImportJob').mockResolvedValue(RUNNING)
    render(<ImportView />)
    await startImport()
    expect(await screen.findByText('1 / 2')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent(/already have an import running/i)
    expect(poll).toHaveBeenCalledWith(JOB_A)
    expect(screen.queryByRole('button', { name: /start import/i })).not.toBeInTheDocument()
    expect(localStorage.getItem(STORAGE_KEY)).toBe(JOB_A)
  })

  it('on 409 with no job to show, surfaces the server message instead of a dead end', async () => {
    vi.spyOn(client, 'previewImport').mockResolvedValue(PREVIEW)
    vi.spyOn(client, 'commitImport').mockRejectedValueOnce(
      new ApiError(409, 'Your previous import is still running — wait for it to finish before starting another.'),
    )
    render(<ImportView />)
    await startImport()
    expect(await screen.findByRole('alert')).toHaveTextContent(/previous import is still running/i)
    expect(screen.getByRole('button', { name: /start import/i })).toBeEnabled()
  })
})
