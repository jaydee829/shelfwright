import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError, commitImport, getActiveImport, getImportJob, importErrorMessage, previewImport, retryImport,
} from './client'

vi.mock('../auth/firebase', () => ({ getIdToken: async () => 'tok' }))

afterEach(() => vi.restoreAllMocks())

function mockFetch(body: unknown, ok = true) {
  return vi.spyOn(globalThis, 'fetch').mockResolvedValue({
    ok,
    status: ok ? 200 : 422,
    json: async () => body,
  } as Response)
}

describe('import client', () => {
  it('previewImport posts the file as multipart', async () => {
    const f = mockFetch({ source: 'goodreads', counts: { total: 1 } })
    const file = new File(['Title\nDune'], 'export.csv', { type: 'text/csv' })
    const res = await previewImport(file)
    expect(res.source).toBe('goodreads')
    const [path, init] = f.mock.calls[0]
    expect(path).toBe('/api/import/preview')
    expect((init as RequestInit).method).toBe('POST')
    expect((init as RequestInit).body).toBeInstanceOf(FormData)
  })

  it('commitImport sends mapping + opt-ins', async () => {
    const f = mockFetch({ import_job_id: 'j1', total_rows: 3, enqueued: 2 })
    const file = new File(['x'], 'export.csv', { type: 'text/csv' })
    const res = await commitImport(file, { title: 'Title' }, { importToRead: true, importCurrentlyReading: false })
    expect(res.import_job_id).toBe('j1')
    const body = (f.mock.calls[0][1] as RequestInit).body as FormData
    expect(body.get('import_to_read')).toBe('true')
    expect(body.get('import_currently_reading')).toBe('false')
  })

  it('commitImport surfaces the server detail.message on 413 as an ApiError', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: false,
      status: 413,
      json: async () => ({
        detail: {
          code: 'import_rows_limit',
          message: 'This import has 301 rows; your current limit is 300. Split the file.',
        },
      }),
    } as Response)
    const file = new File(['x'], 'export.csv', { type: 'text/csv' })
    let caught: unknown
    try {
      await commitImport(file, { title: 'Title' }, { importToRead: true, importCurrentlyReading: false })
    } catch (e) {
      caught = e
    }
    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as InstanceType<typeof ApiError>).status).toBe(413)
    expect((caught as InstanceType<typeof ApiError>).detail).toContain('current limit is 300')
  })

  it('commitImport surfaces the server detail.message on 409 as an ApiError', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({
        detail: { code: 'import_in_flight', message: 'Your previous import is still running.' },
      }),
    } as Response)
    const file = new File(['x'], 'export.csv', { type: 'text/csv' })
    let caught: unknown
    try {
      await commitImport(file, { title: 'Title' }, { importToRead: true, importCurrentlyReading: false })
    } catch (e) {
      caught = e
    }
    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as InstanceType<typeof ApiError>).status).toBe(409)
    expect((caught as InstanceType<typeof ApiError>).detail).toBe('Your previous import is still running.')
  })

  it('getImportJob fetches status', async () => {
    mockFetch({ import_job_id: 'j1', complete: true, counts: { done: 3 } })
    const res = await getImportJob('j1')
    expect(res.complete).toBe(true)
  })

  it('retryImport posts to the retry route', async () => {
    const f = mockFetch({ retried: 2 })
    await retryImport('j1')
    expect(f.mock.calls[0][0]).toBe('/api/import/j1/retry')
  })

  it.each([
    ['a running job', { import_job_id: 'j1' }],
    ['no running job', { import_job_id: null }],
  ])('getActiveImport reads the user-scoped in-flight route (%s)', async (_label, body) => {
    const f = mockFetch(body)
    expect(await getActiveImport()).toEqual(body)
    expect(f.mock.calls[0][0]).toBe('/api/import/active')
    expect(new Headers((f.mock.calls[0][1] as RequestInit).headers).get('Authorization')).toBe('Bearer tok')
  })

  it('getImportJob rejects with an ApiError carrying the status, so the view can tell 404 from a blip', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: false,
      status: 404,
      json: async () => ({ detail: 'import job not found' }),
    } as Response)
    const caught = await getImportJob('j1').catch((e: unknown) => e)
    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as ApiError).status).toBe(404)
  })

  it('getImportJob cannot be steered to another route by a crafted job id', async () => {
    const f = mockFetch({ import_job_id: 'x', complete: true, counts: {} })
    await getImportJob('../history')
    expect(f.mock.calls[0][0]).toBe('/api/import/..%2Fhistory')
  })

  it('previewImport surfaces the server’s string detail (file over the row ceiling)', async () => {
    mockFetch({ detail: 'File has 2500 rows; the limit is 2000.' }, false)
    const file = new File(['x'], 'export.csv', { type: 'text/csv' })
    const caught = await previewImport(file).catch((e: unknown) => e)
    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as ApiError).status).toBe(422)
    expect(importErrorMessage(caught, 'fallback')).toBe('File has 2500 rows; the limit is 2000.')
  })

  it('importErrorMessage falls back when the server sent no human message', async () => {
    // FastAPI validation errors carry a list-shaped detail — not something to show a user
    mockFetch({ detail: [{ loc: ['body', 'file'], msg: 'Field required' }] }, false)
    const file = new File(['x'], 'export.csv', { type: 'text/csv' })
    const caught = await previewImport(file).catch((e: unknown) => e)
    expect(caught).toBeInstanceOf(ApiError)
    expect(importErrorMessage(caught, 'fallback')).toBe('fallback')
  })

  it.each([
    ['a network error', new TypeError('Failed to fetch')],
    ['a non-error value', 'boom'],
  ])('importErrorMessage never shows raw text from %s', (_label, thrown) => {
    expect(importErrorMessage(thrown, 'fallback')).toBe('fallback')
  })
})
