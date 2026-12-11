import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn() }))

import { getIdToken } from '../auth/firebase'
import {
  ApiError,
  addToRead,
  finishToRead,
  getToRead,
  putBackToRead,
  removeToRead,
  restoreToRead,
  serverMessage,
  startReading,
} from './client'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

function lastCall() {
  const [path, init] = vi.mocked(fetch).mock.calls[0]
  return {
    path,
    method: init?.method ?? 'GET',
    body: init?.body ? JSON.parse(init.body as string) : undefined,
    auth: (init!.headers as Headers).get('Authorization'),
  }
}

describe('To Read client', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('getToRead fetches the two sections', async () => {
    const list = { reading: [{ id: 'e4' }], saved: [{ id: 'e1' }] }
    vi.mocked(fetch).mockResolvedValueOnce(json(list))
    await expect(getToRead()).resolves.toEqual(list)
    expect(lastCall()).toMatchObject({ path: '/api/to-read', method: 'GET', auth: 'Bearer tok-123' })
  })

  it.each([
    ['addToRead by title', () => addToRead({ title: 'Piranesi', author: 'Susanna Clarke' }), '/api/to-read', { title: 'Piranesi', author: 'Susanna Clarke' }],
    ['addToRead by work id', () => addToRead({ work_id: 'w1' }), '/api/to-read', { work_id: 'w1' }],
    ['startReading', () => startReading('e1', 'audiobook'), '/api/to-read/e1/start', { format: 'audiobook' }],
    ['putBackToRead', () => putBackToRead('e1'), '/api/to-read/e1/put-back', {}],
    ['removeToRead', () => removeToRead('e1'), '/api/to-read/e1/remove', {}],
    ['restoreToRead', () => restoreToRead('e1'), '/api/to-read/e1/restore', {}],
    ['finishToRead', () => finishToRead('e1', { year: 2019, rating: 4, format: 'ebook' }), '/api/to-read/e1/finish', { year: 2019, rating: 4, format: 'ebook' }],
  ])('%s POSTs JSON to the right route with the token', async (_name, call, path, body) => {
    const answer = { id: 'e1' }
    vi.mocked(fetch).mockResolvedValueOnce(json(answer))
    await expect(call()).resolves.toEqual(answer)
    expect(lastCall()).toEqual({ path, method: 'POST', body, auth: 'Bearer tok-123' })
  })

  it('escapes the entry id in the path', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({}))
    await removeToRead('a/b?c')
    expect(lastCall().path).toBe('/api/to-read/a%2Fb%3Fc/remove')
  })

  it.each([
    [422, "We couldn't find that book. Check the title and author."],
    [409, 'That book has moved since this page loaded. Refresh and try again.'],
    [404, 'That book is not on your list.'],
  ])('a %i carries the server’s own sentence as the ApiError detail', async (status, detail) => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ detail }, status))
    const failure = await addToRead({ title: 'x', author: 'y' }).catch((e: unknown) => e)
    expect(failure).toBeInstanceOf(ApiError)
    expect(failure).toMatchObject({ status, detail })
    expect(serverMessage(failure, 'fallback')).toBe(detail)
  })

  it.each([
    ['a 500 with a non-JSON body', () => new Response('boom', { status: 500 })],
    ['a 422 whose detail is Pydantic’s list', () => json({ detail: [{ msg: 'Field required' }] }, 422)],
  ])('%s falls back to the caller’s message', async (_label, response) => {
    vi.mocked(fetch).mockResolvedValueOnce(response())
    const failure = await startReading('e1', 'ebook').catch((e: unknown) => e)
    expect(failure).toBeInstanceOf(ApiError)
    expect(serverMessage(failure, "Couldn't update this book — try again.")).toBe(
      "Couldn't update this book — try again.",
    )
  })

  it('serverMessage never shows a non-ApiError’s raw text', () => {
    expect(serverMessage(new TypeError('Failed to fetch'), 'fallback')).toBe('fallback')
  })
})
