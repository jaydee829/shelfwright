import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn() }))

import { getIdToken } from '../auth/firebase'
import {
  ApiError,
  dismissPitch,
  getCurrentConversation,
  saveToReadByPitch,
  serverMessage,
  streamChat,
  undismissPitch,
  type ChatRec,
} from './client'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

function sseStream(chunks: string[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      const enc = new TextEncoder()
      for (const c of chunks) controller.enqueue(enc.encode(c))
      controller.close()
    },
  })
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}

function lastCall() {
  const [path, init] = vi.mocked(fetch).mock.calls[0]
  return {
    path,
    method: init?.method ?? 'GET',
    body: init?.body ? JSON.parse(init.body as string) : undefined,
    auth: (init!.headers as Headers).get('Authorization'),
  }
}

const rec = (over: Partial<ChatRec> = {}): ChatRec => ({
  pitch_id: 'p1', work_id: 'w1', title: 'Piranesi', authors: ['Susanna Clarke'], state: 'none', entry_id: null, ...over,
})

describe('chat row client (#163)', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    ['saveToReadByPitch', () => saveToReadByPitch('p1'), '/api/to-read', { pitch_id: 'p1' }],
    ['dismissPitch', () => dismissPitch('p1'), '/api/pitches/p1/dismiss', {}],
    ['undismissPitch', () => undismissPitch('p1'), '/api/pitches/p1/undismiss', {}],
  ])('%s POSTs JSON to the right route with the token', async (_name, call, path, body) => {
    const answer = { id: 'e1' }
    vi.mocked(fetch).mockResolvedValueOnce(json(answer))
    await expect(call()).resolves.toEqual(answer)
    expect(lastCall()).toEqual({ path, method: 'POST', body, auth: 'Bearer tok-123' })
  })

  it('escapes the pitch id in the path', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ pitch_id: 'a/b', state: 'dismissed' }))
    await dismissPitch('a/b')
    expect(lastCall().path).toBe('/api/pitches/a%2Fb/dismiss')
  })

  it('a 409 on dismiss is an ApiError carrying the status and the server sentence', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ detail: 'That book is on your To Read list.' }, 409))
    const error = await dismissPitch('p1').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(409)
    expect(serverMessage(error, 'fallback')).toBe('That book is on your To Read list.')
  })

  it('a failed save rejects with an ApiError (the row shows its own message)', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response('upstream down', { status: 502 }))
    const error = await saveToReadByPitch('p1').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(502)
  })

  it('streamChat delivers the recommendations event between text and done', async () => {
    const items = [
      rec(), // from a server that sends no series
      rec({ pitch_id: 'p2', title: 'The Tainted Cup', state: 'saved', entry_id: 'e9', series: [{ name: 'Shadow of the Leviathan', number: '1' }] }),
    ]
    // the frame is split mid-JSON across two network chunks
    const frame = `event: recommendations\ndata: ${JSON.stringify({ items })}\n\n`
    vi.mocked(fetch).mockResolvedValueOnce(
      sseStream([
        'event: text\ndata: {"text":"Two for you."}\n\n' + frame.slice(0, 40),
        frame.slice(40) + 'event: done\ndata: {}\n\n',
      ]),
    )
    const order: string[] = []
    let got: ChatRec[] = []
    await streamChat('hi', {
      onActivity: () => {},
      onText: () => order.push('text'),
      onError: () => order.push('error'),
      onRecommendations: (i) => {
        order.push('recommendations')
        got = i
      },
    })
    expect(order).toEqual(['text', 'recommendations'])
    expect(got).toEqual(items)
  })

  it('streamChat without an onRecommendations handler ignores the event', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      sseStream([`event: recommendations\ndata: ${JSON.stringify({ items: [rec()] })}\n\nevent: text\ndata: {"text":"ok"}\n\n`]),
    )
    let text = ''
    let errored = false
    await streamChat('hi', { onActivity: () => {}, onText: (t) => (text += t), onError: () => (errored = true) })
    expect(text).toBe('ok')
    expect(errored).toBe(false)
  })

  it.each([
    ['no items key', {}],
    ['items is not a list', { items: 'nope' }],
    ['items is null', { items: null }],
  ])('streamChat ignores a malformed recommendations frame (%s)', async (_name, payload) => {
    vi.mocked(fetch).mockResolvedValueOnce(sseStream([`event: recommendations\ndata: ${JSON.stringify(payload)}\n\n`]))
    const onRecommendations = vi.fn()
    const onError = vi.fn()
    await streamChat('hi', { onActivity: () => {}, onText: () => {}, onError, onRecommendations })
    expect(onRecommendations).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
  })

  it('streamChat drops entries that are not rows and keeps the rest', async () => {
    const good = rec()
    const items = [good, null, 'x', { pitch_id: 'p3' }, { ...rec({ pitch_id: 'p4' }), state: 'bogus' }]
    vi.mocked(fetch).mockResolvedValueOnce(sseStream([`event: recommendations\ndata: ${JSON.stringify({ items })}\n\n`]))
    const onRecommendations = vi.fn()
    await streamChat('hi', { onActivity: () => {}, onText: () => {}, onError: () => {}, onRecommendations })
    expect(onRecommendations).toHaveBeenCalledExactlyOnceWith([good])
  })

  it('getCurrentConversation passes recommendations through on the messages that have them', async () => {
    const conversation = {
      id: 'c1',
      messages: [
        { role: 'user', content: 'hi' },
        { role: 'assistant', content: 'Try this.', recommendations: [rec()] },
        { role: 'assistant', content: 'Anything else?' },
      ],
    }
    vi.mocked(fetch).mockResolvedValueOnce(json(conversation))
    await expect(getCurrentConversation()).resolves.toEqual(conversation)
  })
})
