import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({
  getIdToken: vi.fn(),
}))

import { getIdToken } from '../auth/firebase'
import { chatOfferRetries, chatOfferSentence } from '../lib/chatOffer'
import {
  ApiError,
  addBook,
  chatErrorSentence,
  getAnalysis,
  getAvailability,
  probeAccess,
  searchLibraries,
  streamChat,
} from './client'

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

describe('api client', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('attaches the bearer token on requests', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response('ok', { status: 200 }))
    await probeAccess()
    const [, init] = vi.mocked(fetch).mock.calls[0]
    expect((init!.headers as Headers).get('Authorization')).toBe('Bearer tok-123')
  })

  it('probeAccess maps 200 → ready and 403 → notInvited', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response('{}', { status: 200 }))
    expect(await probeAccess()).toBe('ready')
    vi.mocked(fetch).mockResolvedValueOnce(new Response('no', { status: 403 }))
    expect(await probeAccess()).toBe('notInvited')
  })

  it.each([
    ['a 500', () => vi.mocked(fetch).mockResolvedValueOnce(new Response('boom', { status: 500 }))],
    ['a 401', () => vi.mocked(fetch).mockResolvedValueOnce(new Response('no', { status: 401 }))],
    ['a network failure', () => vi.mocked(fetch).mockRejectedValueOnce(new TypeError('Failed to fetch'))],
    ['a token-refresh failure', () => vi.mocked(getIdToken).mockRejectedValueOnce(new Error('auth/network-request-failed'))],
  ])('probeAccess resolves to error (never rejects, never notInvited) on %s', async (_label, arrange) => {
    arrange()
    await expect(probeAccess()).resolves.toBe('error')
  })

  it.each([404, 500, 503])('a failed GET rejects with a typed ApiError carrying the %i status', async (status) => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response('nope', { status }))
    const err = await getAnalysis().catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(status)
  })

  it('streamChat parses activity, text, done across chunk boundaries', async () => {
    // The "text" event is split across two network chunks to prove buffering.
    vi.mocked(fetch).mockResolvedValue(
      sseStream([
        'event: activity\ndata: {"kind":"search","detail":"Explorer is searching"}\n\n',
        'event: text\ndata: {"text":"Hello',
        ' there"}\n\nevent: done\ndata: {}\n\n',
      ]),
    )
    const activity: string[] = []
    let text = ''
    let errored = false
    await streamChat('hi', {
      onActivity: (_k, d) => activity.push(d),
      onText: (t) => (text += t),
      onError: () => (errored = true),
    })
    expect(activity).toEqual(['Explorer is searching'])
    expect(text).toBe('Hello there')
    expect(errored).toBe(false)
  })

  it('streamChat sends the conversation being shown and reports the one that took the message (#264)', async () => {
    vi.mocked(fetch).mockResolvedValue(
      sseStream([
        'event: conversation\ndata: {"id":"c9","started_new":true}\n\n',
        'event: text\ndata: {"text":"Hi"}\n\nevent: done\ndata: {}\n\n',
      ]),
    )
    const seen: unknown[] = []
    let text = ''
    await streamChat('hi', {
      conversationId: 'c1',
      onConversation: (c) => seen.push(c),
      onActivity: () => {},
      onText: (t) => (text += t),
      onError: () => {},
    })
    const [, init] = vi.mocked(fetch).mock.calls[0]
    expect(JSON.parse(init!.body as string)).toEqual({ message: 'hi', conversation_id: 'c1', time_zone: expect.any(String) })
    expect(seen).toEqual([{ id: 'c9', startedNew: true, moved: false }])
    expect(text).toBe('Hi')
  })

  it('streamChat passes on the thread a moved turn went into (review F1)', async () => {
    vi.mocked(fetch).mockResolvedValue(
      sseStream([
        'event: conversation\ndata: {"id":"c5","started_new":false,"moved":true,' +
          '"messages":[{"role":"user","content":"from the phone"},{"role":"assistant","content":"a reply"}]}\n\n',
        'event: done\ndata: {}\n\n',
      ]),
    )
    const seen: unknown[] = []
    await streamChat('hi', { conversationId: 'c1', onConversation: (c) => seen.push(c), onActivity: () => {}, onText: () => {}, onError: () => {} })
    expect(seen).toEqual([
      {
        id: 'c5',
        startedNew: false,
        moved: true,
        messages: [
          { role: 'user', content: 'from the phone' },
          { role: 'assistant', content: 'a reply' },
        ],
      },
    ])
  })

  it('streamChat from a blank chat names no conversation', async () => {
    vi.mocked(fetch).mockResolvedValue(sseStream(['event: done\ndata: {}\n\n']))
    await streamChat('hi', { conversationId: null, onActivity: () => {}, onText: () => {}, onError: () => {} })
    const [, init] = vi.mocked(fetch).mock.calls[0]
    expect(JSON.parse(init!.body as string)).toEqual({ message: 'hi', time_zone: expect.any(String) })
  })

  describe('the time zone a message is sent with', () => {
    const inZone = (timeZone: string | undefined) =>
      vi
        .spyOn(Intl, 'DateTimeFormat')
        .mockReturnValue({ resolvedOptions: () => ({ timeZone }) } as unknown as Intl.DateTimeFormat)
    const send = async () => {
      const onError = vi.fn()
      let text = ''
      vi.mocked(fetch).mockResolvedValueOnce(
        sseStream(['event: text\ndata: {"text":"Hi"}\n\nevent: done\ndata: {}\n\n']),
      )
      await streamChat('hi', { onActivity: () => {}, onText: (t) => (text += t), onError })
      expect(onError).not.toHaveBeenCalled()
      expect(text).toBe('Hi')
      const [, init] = vi.mocked(fetch).mock.lastCall!
      return JSON.parse(init!.body as string)
    }
    afterEach(() => vi.restoreAllMocks())

    it("is the browser's at that moment, so a reader who travels sends the new one", async () => {
      inZone('Australia/Sydney')
      expect(await send()).toEqual({ message: 'hi', time_zone: 'Australia/Sydney' })
      inZone('Europe/London')
      expect(await send()).toEqual({ message: 'hi', time_zone: 'Europe/London' })
    })

    it('is left out when the browser does not say, and the message goes out all the same', async () => {
      inZone(undefined)
      expect(await send()).toEqual({ message: 'hi' })
      vi.spyOn(Intl, 'DateTimeFormat').mockImplementation(() => {
        throw new RangeError('no time zone')
      })
      expect(await send()).toEqual({ message: 'hi' })
    })
  })

  it('streamChat ignores a conversation frame without an id', async () => {
    vi.mocked(fetch).mockResolvedValue(sseStream(['event: conversation\ndata: {"started_new":true}\n\n']))
    const seen: unknown[] = []
    await streamChat('hi', { onConversation: (c) => seen.push(c), onActivity: () => {}, onText: () => {}, onError: () => {} })
    expect(seen).toEqual([])
  })

  it('streamChat reports a single error event', async () => {
    vi.mocked(fetch).mockResolvedValue(sseStream(['event: error\ndata: {"detail":"boom"}\n\n']))
    let detail = ''
    await streamChat('hi', { onActivity: () => {}, onText: () => {}, onError: (d) => (detail = d) })
    expect(detail).toBe('boom')
  })

  describe('who answered, a fallback and a typed failure (#190)', () => {
    const noop = { onActivity: () => {}, onText: () => {}, onError: () => {} }
    const claude = { provider: 'anthropic', model: 'claude-haiku-5-5', key_source: 'app', fallback_reason: null }

    const failure = (data: Record<string, unknown>) =>
      `event: error\ndata: ${JSON.stringify({ detail: 'The Librarian hit a problem. Please try again.', ...data })}\n\n`

    it.each([
      ['key_invalid', 'Claude could not answer this message: Anthropic did not accept the Claude key.'],
      ['key_no_permission', 'Claude could not answer this message: the Claude key is not allowed to do this.'],
      ['no_credit', 'Claude could not answer this message: Anthropic says the Claude key has no credit left.'],
      ['spend_limit', 'Claude could not answer this message: the Claude key has reached its spend limit.'],
      ['rate_limited', 'Claude could not answer this message: it is getting too many requests right now.'],
      ['provider_busy', 'Claude could not answer this message: Anthropic is busy right now.'],
      ['provider_error', "Claude could not answer this message: something went wrong on Anthropic's side."],
      ['unavailable', 'Claude could not be started for this message.'],
      ['call_ceiling', 'Claude took too long to answer this message.'],
      // A frame that does not say the turn was on a reader's key may not have been a Claude turn: no vendor named.
      ['a_kind_from_the_future', 'This message could not be answered just now.'],
    ])('passes on the offer of the standard model with the %s failure, in its own sentence', async (kind, sentence) => {
      vi.mocked(fetch).mockResolvedValue(sseStream([failure({ kind, offer: 'standard_model' })]))
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onError: (d, offer) => seen.push([d, offer]) })
      expect(seen).toEqual([[sentence, { kind }]])
      expect(chatOfferSentence(kind)).toBe(sentence)
      expect(sentence).not.toMatch(/partway|_/)
    })

    it.each([
      ['key_invalid', 'Claude could not answer this message: Anthropic did not accept your Claude key.'],
      ['daily_cap', 'Claude did not answer this message: your Claude key has reached your daily limit.'],
      ['key_unread', 'Shelfwright could not check your settings for this message.'],
      ['unavailable', 'Claude could not be started for this message: Shelfwright could not use your key just now.'],
      ['provider_busy', 'Claude could not answer this message: Anthropic is busy right now.'],
      ['a_kind_from_the_future', 'Claude could not answer this message.'],
    ])("passes on a stop on the reader's own key (#192), %s, with whose key it was", async (kind, sentence) => {
      vi.mocked(fetch).mockResolvedValue(sseStream([failure({ kind, offer: 'standard_model', key_source: 'reader' })]))
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onError: (d, offer) => seen.push([d, offer]) })
      expect(seen).toEqual([[sentence, { kind, keySource: 'reader' }]])
    })

    it("says nothing of whose key on the app's key: the offer is the kind alone", async () => {
      vi.mocked(fetch).mockResolvedValue(sseStream([failure({ kind: 'no_credit', offer: 'standard_model', key_source: 'app' })]))
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onError: (_d, offer) => seen.push(offer) })
      expect(seen).toEqual([{ kind: 'no_credit' }])
      expect(Object.keys(seen[0] as object)).toEqual(['kind'])
    })

    it.each([
      ['key_invalid', 'Anthropic did not accept your Claude key, so the Librarian had to stop partway through this reply.'],
      ['key_no_permission', 'Your Claude key is not allowed to do this, so the Librarian had to stop partway through this reply.'],
      ['no_credit', 'Anthropic says your Claude key has no credit left, so the Librarian had to stop partway through this reply.'],
      ['spend_limit', 'Your Claude key has reached its spend limit, so the Librarian had to stop partway through this reply.'],
      ['provider_busy', 'Anthropic is busy right now. Please try again in a few minutes.'],
    ])("a failure after a tool on the reader's own key, %s, reads: %s", async (kind, sentence) => {
      vi.mocked(fetch).mockResolvedValue(sseStream([failure({ kind, key_source: 'reader' })]))
      let detail = ''
      await streamChat('hi', { ...noop, onError: (d) => (detail = d) })
      expect(detail).toBe(sentence)
    })

    it.each(['app', 'READER', 'reader ', true, 1, {}])(
      "keeps the app's words after a tool when the key source is %s, not exactly 'reader'",
      (keySource) => {
        expect(chatErrorSentence('no_credit', keySource)).toBe(chatErrorSentence('no_credit'))
        expect(chatErrorSentence('no_credit', keySource)).toBe(
          'Anthropic says the Claude key has no credit left, so the Librarian had to stop partway through this reply.',
        )
      },
    )

    it('offers Try again for every offered kind but unavailable, which a second try cannot change', () => {
      const kinds = ['key_invalid', 'key_no_permission', 'no_credit', 'spend_limit', 'rate_limited', 'provider_busy',
        'provider_error', 'call_ceiling', 'a_kind_from_the_future', '__proto__']
      for (const kind of kinds) expect(chatOfferRetries(kind)).toBe(true)
      expect(chatOfferRetries('unavailable')).toBe(false)
    })

    it.each([
      ['an offer with no kind', { offer: 'standard_model' }],
      ['an offer that is not text', { kind: 'key_invalid', offer: true }],
      ['an offer of something else', { kind: 'key_invalid', offer: 'claude' }],
      ['a kind that is not text', { kind: 4, offer: 'standard_model' }],
    ])('offers nothing for %s', async (_label, data) => {
      vi.mocked(fetch).mockResolvedValue(sseStream([failure(data)]))
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onError: (_d, offer) => seen.push(offer) })
      expect(seen).toEqual([undefined])
    })

    it('asks for the standard model, with the reason, only when told to; else the body is as before', async () => {
      vi.mocked(fetch).mockResolvedValue(sseStream(['event: done\ndata: {}\n\n']))
      await streamChat('hi', { ...noop, standardModel: { reason: 'no_credit' } })
      const [, chosen] = vi.mocked(fetch).mock.lastCall!
      expect(JSON.parse(chosen!.body as string)).toMatchObject({
        message: 'hi',
        standard_model: true,
        standard_model_reason: 'no_credit',
      })
      vi.mocked(fetch).mockResolvedValue(sseStream(['event: done\ndata: {}\n\n']))
      await streamChat('hi', noop)
      const [, plain] = vi.mocked(fetch).mock.lastCall!
      const body = JSON.parse(plain!.body as string)
      expect(Object.keys(body).filter((k) => k.startsWith('standard'))).toEqual([])
    })

    it('passes on who answered, after the text', async () => {
      vi.mocked(fetch).mockResolvedValue(
        sseStream([
          'event: text\ndata: {"text":"Here you are."}\n\n',
          `event: answered_by\ndata: ${JSON.stringify(claude)}\n\nevent: done\ndata: {}\n\n`,
        ]),
      )
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onAnsweredBy: (a) => seen.push(a) })
      expect(seen).toEqual([claude])
    })

    it.each([
      ['a fallback', { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'no_credit' }],
      ['a reason not known', { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'unknown' }],
      ["the reader's key", { provider: 'anthropic', model: 'claude-sonnet-5-5', key_source: 'reader', fallback_reason: null }],
    ])('passes on who answered for %s whole, reason and key source included', async (_label, who) => {
      vi.mocked(fetch).mockResolvedValue(
        sseStream(['event: text\ndata: {"text":"ok"}\n\n', `event: answered_by\ndata: ${JSON.stringify(who)}\n\n`]),
      )
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onAnsweredBy: (a) => seen.push(a) })
      expect(seen).toEqual([who])
    })

    it('drops an answered_by frame it cannot read rather than pass on half a label', async () => {
      vi.mocked(fetch).mockResolvedValue(
        sseStream([
          'event: answered_by\ndata: {"model":"claude-haiku-5-5"}\n\n',
          'event: answered_by\ndata: "anthropic"\n\n',
          'event: answered_by\ndata: {"provider":"anthropic","model":7}\n\n',
        ]),
      )
      const seen: unknown[] = []
      await streamChat('hi', { ...noop, onAnsweredBy: (a) => seen.push(a) })
      expect(seen).toEqual([])
    })

    it('says a typed failure without the offer in its own sentence, never the server detail or the kind', async () => {
      vi.mocked(fetch).mockResolvedValue(
        sseStream(['event: error\ndata: {"detail":"The Librarian hit a problem. Please try again.","kind":"provider_busy"}\n\n']),
      )
      let detail = ''
      await streamChat('hi', { ...noop, onError: (d) => (detail = d) })
      expect(detail).toBe(chatErrorSentence('provider_busy'))
      expect(detail).not.toMatch(/provider_busy|529|overloaded/i)
    })

    it.each([
      ['key_invalid', 'Anthropic did not accept the Claude key, so the Librarian had to stop partway through this reply.'],
      ['key_no_permission', 'The Claude key is not allowed to do this, so the Librarian had to stop partway through this reply.'],
      ['no_credit', 'Anthropic says the Claude key has no credit left, so the Librarian had to stop partway through this reply.'],
      ['spend_limit', 'The Claude key has reached its spend limit, so the Librarian had to stop partway through this reply.'],
      ['rate_limited', 'Claude is getting too many requests right now. Please wait a little and try again.'],
      ['provider_busy', 'Anthropic is busy right now. Please try again in a few minutes.'],
      ['provider_error', "Claude hit a problem on Anthropic's side. Please try again."],
      ['unavailable', 'Claude could not be started for this reply. Please try again.'],
      ['refused', 'Claude declined this request. Try asking in a different way.'],
      ['call_ceiling', 'The Librarian stopped because this reply was taking too much work. Try asking for less at once.'],
    ])('the %s failure reads: %s', async (kind, sentence) => {
      vi.mocked(fetch).mockResolvedValue(
        sseStream([`event: error\ndata: {"detail":"The Librarian hit a problem. Please try again.","kind":"${kind}"}\n\n`]),
      )
      let detail = ''
      await streamChat('hi', { ...noop, onError: (d) => (detail = d) })
      expect(detail).toBe(sentence)
    })

    it.each([['an unknown kind', '"kind":"brand_new_kind",'], ['a kind that is not text', '"kind":4,'], ['no kind', '']])(
      'keeps the server detail on %s',
      async (_label, kind) => {
        vi.mocked(fetch).mockResolvedValue(sseStream([`event: error\ndata: {${kind}"detail":"The Librarian hit a problem. Please try again."}\n\n`]))
        let detail = ''
        await streamChat('hi', { ...noop, onError: (d) => (detail = d) })
        expect(detail).toBe('The Librarian hit a problem. Please try again.')
      },
    )

    it('still ignores an event type it does not know, and works without the new handlers', async () => {
      vi.mocked(fetch).mockResolvedValue(
        sseStream([
          'event: something_new\ndata: {"x":1}\n\n',
          'event: notice\ndata: {"answered_by":"standard_model"}\n\n',  // an older server's event: skipped
          'event: text\ndata: {"text":"ok"}\n\n',
          `event: answered_by\ndata: ${JSON.stringify(claude)}\n\nevent: done\ndata: {}\n\n`,
        ]),
      )
      let text = ''
      let errored = false
      await streamChat('hi', { onActivity: () => {}, onText: (t) => (text += t), onError: () => (errored = true) })
      expect(text).toBe('ok')
      expect(errored).toBe(false)
    })
  })

  it('streamChat surfaces the 429 quota detail message', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: { code: 'chat_quota', message: 'Daily limit reached.' } }), {
        status: 429,
      }),
    )
    let detail = ''
    await streamChat('hi', { onActivity: () => {}, onText: () => {}, onError: (d) => (detail = d) })
    expect(detail).toBe('Daily limit reached.')
  })

  it('streamChat surfaces the 422 message-too-long detail message', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: { code: 'message_too_long', message: 'Message too long.' } }), {
        status: 422,
      }),
    )
    let detail = ''
    await streamChat('hi', { onActivity: () => {}, onText: () => {}, onError: (d) => (detail = d) })
    expect(detail).toBe('Message too long.')
  })

  it('streamChat falls back to the generic copy on a 500', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response('boom', { status: 500 }))
    let detail = ''
    await streamChat('hi', { onActivity: () => {}, onText: () => {}, onError: (d) => (detail = d) })
    expect(detail).toBe('The Librarian hit a problem. Please try again.')
  })
})

describe('addBook', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok-123')
  })
  afterEach(() => vi.unstubAllGlobals())

  it('POSTs the form and returns the result', async () => {
    const body = {
      work_id: 'w1', title: 'Project Hail Mary',
      read_number: 1, already_logged: false, enrichment_enqueued: true,
    }
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await addBook({ title: 'Project Hail Mary', author: 'Andy Weir', format: 'ebook', rating: 5 })

    expect(result).toEqual(body)
    const [path, init] = fetchMock.mock.calls[0]
    expect(path).toBe('/api/books')
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toMatchObject({ title: 'Project Hail Mary', author: 'Andy Weir' })
  })

  it('throws on a 404 (book not found)', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('nope', { status: 404 })))
    await expect(addBook({ title: 'X', author: 'Y' })).rejects.toMatchObject({ name: 'ApiError', status: 404 })
  })
})

describe('availability client', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('posts work_ids and returns the availability map', async () => {
    const map = { w1: { links: [{ kind: 'amazon', label: 'Amazon', url: 'u' }], libby: [] } }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      { ok: true, json: () => Promise.resolve(map) } as Response))
    const out = await getAvailability(['w1'])
    expect(out.w1.links[0].kind).toBe('amazon')
  })

  it('searchLibraries hits the directory endpoint', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      { ok: true, json: () => Promise.resolve([{ slug: 'kcls', name: 'KCLS' }]) } as Response))
    const out = await searchLibraries('king')
    expect(out[0].slug).toBe('kcls')
  })
})
