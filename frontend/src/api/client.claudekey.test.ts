import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn() }))

import { getIdToken } from '../auth/firebase'
import {
  ClaudeKeyError,
  changeClaudeKey,
  checkClaudeKey,
  getClaudeKey,
  removeClaudeKey,
  saveClaudeKey,
} from './client'

// A made-up key: never a real one. The tests search for it in everything that could carry it.
const CANARY = 'sk-ant-api03-CANARY-settings-made-up-not-a-key-4f2a'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

function call(n = 0) {
  const [path, init] = vi.mocked(fetch).mock.calls[n]
  return {
    path: String(path),
    method: init?.method ?? 'GET',
    body: init?.body ? JSON.parse(init.body as string) : undefined,
    auth: (init!.headers as Headers).get('Authorization'),
  }
}

async function failure(promise: Promise<unknown>): Promise<ClaudeKeyError> {
  try {
    await promise
  } catch (error) {
    expect(error).toBeInstanceOf(ClaudeKeyError)
    return error as ClaudeKeyError
  }
  throw new Error('expected a failure')
}

describe('the Claude key client', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('reads the status with the sign-in token', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ available: false }))
    expect(await getClaudeKey()).toEqual({ available: false })
    expect(call()).toEqual({ path: '/api/me/claude-key', method: 'GET', body: undefined, auth: 'Bearer tok-123' })
  })

  it('sends the key in the body of one PUT, never in the URL', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ available: true, saved: false, presets_offered: [] }))
    await saveClaudeKey(CANARY)
    const sent = call()
    expect(sent).toMatchObject({ path: '/api/me/claude-key', method: 'PUT', body: { api_key: CANARY } })
    expect(sent.path).not.toContain('CANARY')
  })

  it('changes only the settings it is given, checks again and removes', async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(json({ available: true }))
      .mockResolvedValueOnce(json({ available: true }))
      .mockResolvedValueOnce(json({ saved: false }))
    await changeClaudeKey({ daily_cap: 12 })
    await checkClaudeKey()
    await removeClaudeKey()
    expect(call(0)).toMatchObject({ method: 'PATCH', body: { daily_cap: 12 } })
    expect(call(1)).toMatchObject({ path: '/api/me/claude-key/check', method: 'POST', body: undefined })
    expect(call(2)).toMatchObject({ path: '/api/me/claude-key', method: 'DELETE' })
  })

  it.each([
    [422, { detail: { code: 'key_refused', reason: 'admin_key', message: 'server words' } }, 'admin_key'],
    [422, { detail: { code: 'key_refused', reason: 'malformed' } }, 'malformed'],
    [503, { detail: { code: 'check_unavailable' } }, 'check_unavailable'],
    [503, { detail: { code: 'store_unavailable' } }, 'store_unavailable'],
    [429, { detail: { code: 'too_many_checks' } }, 'too_many_checks'],
    [409, { detail: { code: 'key_changed' } }, 'key_changed'],
    [404, { detail: { code: 'no_key' } }, 'no_key'],
    [401, { detail: 'Invalid or expired credentials.' }, 'signed_out'],
    [500, 'not json', 'unknown'],
  ])('turns a %s into one outcome word, never the key or the server words', async (status, body, outcome) => {
    vi.mocked(fetch).mockResolvedValueOnce(
      typeof body === 'string' ? new Response(body, { status }) : json(body, status),
    )
    const error = await failure(saveClaudeKey(CANARY))
    expect([error.status, error.outcome]).toEqual([status, outcome])
    expect(`${error.message} ${String(error)} ${JSON.stringify(error)}`).not.toContain('CANARY')
    expect(error.message).not.toContain('server words')
  })

  it('reads no answer at all as a network failure', async () => {
    vi.mocked(fetch).mockRejectedValueOnce(new TypeError(`Failed to fetch ${CANARY}`))
    const error = await failure(saveClaudeKey(CANARY))
    expect([error.status, error.outcome]).toEqual([0, 'network'])
    expect(error.message).not.toContain('CANARY')
  })
})
