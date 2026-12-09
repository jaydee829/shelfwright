import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({
  getIdToken: vi.fn(),
}))

import { getIdToken } from '../auth/firebase'
import { ApiError, getAccessRequest, submitAccessRequest } from './client'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

describe('access-request client (GH #165)', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('reads the caller\'s own state from /api/access-request with the bearer token', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ status: 'pending', first_name: 'Ada', last_name: 'L' }))
    expect(await getAccessRequest()).toEqual({ status: 'pending', first_name: 'Ada', last_name: 'L' })
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(url).toBe('/api/access-request')
    expect((init!.headers as Headers).get('Authorization')).toBe('Bearer tok-123')
  })

  it('posts only the names — never an email', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ status: 'pending', first_name: 'Ada', last_name: 'L' }))
    await submitAccessRequest('Ada', 'L')
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(url).toBe('/api/access-request')
    expect(init!.method).toBe('POST')
    expect(JSON.parse(init!.body as string)).toEqual({ first_name: 'Ada', last_name: 'L' })
    expect((init!.headers as Headers).get('Authorization')).toBe('Bearer tok-123')
  })

  it('surfaces a 422 detail string so the form can show the server wording', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ detail: 'Names can only contain letters.' }, 422))
    const err = await submitAccessRequest('Ada1', 'L').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(422)
    expect((err as ApiError).detail).toBe('Names can only contain letters.')
  })

  it('throws ApiError with the status when the backend is unavailable (non-string detail)', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ detail: [{ msg: 'x' }] }, 503))
    const err = await getAccessRequest().catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(503)
  })
})
