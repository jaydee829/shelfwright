import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn() }))

import { getIdToken } from '../auth/firebase'
import { getBooksToRate, getRatingCounts, skipRating, updateHistory } from './client'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const lastCall = () => {
  const [path, init] = vi.mocked(fetch).mock.calls[0]
  return { path, init: init!, auth: (init!.headers as Headers).get('Authorization') }
}

describe('rating past books: the client', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it.each<[string, Parameters<typeof getBooksToRate>, string]>([
    ['the first page', [20], '/api/history/unrated?limit=20&offset=0'],
    ['a later one', [20, 40], '/api/history/unrated?limit=20&offset=40'],
    ['the skipped books', [20, 0, true], '/api/history/unrated?limit=20&offset=0&skipped=true'],
  ])('asks for %s', async (_name, args, path) => {
    const answer = { rated: 1, unrated: 2, skipped: 3, books: [] }
    vi.mocked(fetch).mockResolvedValueOnce(json(answer))
    await expect(getBooksToRate(...args)).resolves.toEqual(answer)
    expect(lastCall()).toMatchObject({ path, auth: 'Bearer tok-123' })
  })

  it('asks for the counts without any books', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ rated: 1, unrated: 2, skipped: 3, books: [] }))
    await expect(getRatingCounts()).resolves.toEqual({ rated: 1, unrated: 2, skipped: 3 })
    expect(lastCall().path).toBe('/api/history/unrated?limit=0&offset=0')
  })

  it('sends a rating so that it outlives the page and can be given up on', async () => {
    const { signal } = new AbortController()
    vi.mocked(fetch).mockResolvedValueOnce(json({ id: 'h1', rating: null }))
    await updateHistory('h1', { rating: null }, { signal, keepalive: true })
    const { path, init, auth } = lastCall()
    expect({ path, auth, method: init.method, body: init.body, keepalive: init.keepalive }).toEqual({
      path: '/api/history/h1', auth: 'Bearer tok-123', method: 'PATCH', body: '{"rating":null}', keepalive: true,
    })
    expect(init.signal).toBe(signal)
  })

  it('posts a skip, and rejects with the status when it is refused', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ id: 'h1', skipped: true }))
    await expect(skipRating('h1')).resolves.toBeUndefined()
    expect(lastCall()).toMatchObject({ path: '/api/history/h1/skip-rating', init: { method: 'POST' }, auth: 'Bearer tok-123' })
    vi.mocked(fetch).mockResolvedValueOnce(json({ detail: 'history entry not found' }, 404))
    await expect(skipRating('h1')).rejects.toMatchObject({ status: 404 })
  })
})
