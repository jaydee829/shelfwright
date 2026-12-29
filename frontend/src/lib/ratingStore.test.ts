import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { HistoryItem } from '../api/client'
import { deferred, type Deferred } from '../test/deferred'
import { RatingStore, SAVE_TIMEOUT_MS, SLOW_MS } from './ratingStore'

const book = (over: Partial<HistoryItem> = {}): HistoryItem => ({
  id: 'a', title: 'Saltglass', authors: ['Peregrine Holt'], date_completed: '2026-06-21', rating: null, format: 'ebook', ...over,
})
const httpError = (status: number) => Object.assign(new Error(`→ ${status}`), { status })
const offline = () => new TypeError('Failed to fetch')
/** Let every settled promise's continuations run. */
const flush = () => vi.advanceTimersByTimeAsync(0)

let calls: { what: string; id: string; answer: Deferred<unknown>; signal: AbortSignal }[]
let said: string[]
let store: RatingStore

beforeEach(() => {
  vi.useFakeTimers()
  calls = []
  said = []
  const call = (what: string, id: string, signal: AbortSignal) => {
    const answer = deferred<unknown>()
    calls.push({ what, id, answer, signal })
    return answer.promise
  }
  store = new RatingStore(
    {
      save: (id, rating, signal) => call(`rate ${rating}`, id, signal),
      skip: (id, signal) => call('skip', id, signal),
    },
    (text) => said.push(text),
  )
})
afterEach(() => vi.useRealTimers())

const sent = () => calls.map((c) => c.what)

describe('RatingStore: saving', () => {
  it('shows the rating at once and says so once the server has it', async () => {
    store.rate(book(), 4)
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saving', slow: false })
    expect(said).toEqual([])
    calls[0].answer.resolve({})
    await flush()
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saved', undo: null, undone: false })
    expect(store.lastId).toBe('a')
    expect(store.saves).toBe(1)
    expect(said).toEqual(['Saltglass: 4 stars, saved.'])
    expect(sent()).toEqual(['rate 4'])
  })

  it('sends one request at a time for a book, and the newest rating last', async () => {
    // Two requests in flight could reach the server in either order, and leave the older rating.
    store.rate(book(), 3)
    store.rate(book(), 5)
    store.rate(book(), 4)
    expect(sent()).toEqual(['rate 3'])
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saving' })
    calls[0].answer.resolve({})
    await flush()
    // The 5 was never sent: the reader had already changed it.
    expect(sent()).toEqual(['rate 3', 'rate 4'])
    expect(store.get('a')?.status).toBe('saving')
    calls[1].answer.resolve({})
    await flush()
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saved' })
    expect(said).toEqual(['Saltglass: 4 stars, saved.'])
  })

  it('saves different books side by side', () => {
    store.rate(book(), 3)
    store.rate(book({ id: 'b' }), 5)
    expect(calls.map((c) => [c.id, c.what])).toEqual([['a', 'rate 3'], ['b', 'rate 5']])
    expect(store.lastId).toBe('b')
  })

  it('says a save is slow only after a moment, and stops saying so when it lands', async () => {
    store.rate(book(), 4)
    await vi.advanceTimersByTimeAsync(SLOW_MS - 1)
    expect(store.get('a')?.slow).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(store.get('a')?.slow).toBe(true)
    calls[0].answer.resolve({})
    await flush()
    expect(store.get('a')).toMatchObject({ status: 'saved', slow: false })
  })

  it('clears a rating, and says cleared', async () => {
    store.rate(book({ rating: 2 }), null)
    calls[0].answer.resolve({})
    await flush()
    expect(sent()).toEqual(['rate null'])
    expect(store.get('a')).toMatchObject({ value: null, status: 'saved', undo: 2 })
    expect(said).toEqual(['Saltglass: rating cleared.'])
  })

  it('names the read when a book was read twice', async () => {
    store.rate(book({ read_number: 2, read_count: 2 }), 1)
    calls[0].answer.resolve({})
    await flush()
    expect(said).toEqual(['Saltglass, second read: 1 star, saved.'])
  })

  it('is quiet about a rating given on the rating screen, which speaks for itself', async () => {
    store.rate(book(), 4, { fromScreen: true })
    calls[0].answer.resolve({})
    await flush()
    expect(said).toEqual([])
    expect(store.get('a')?.fromScreen).toBe(true)
  })
})

describe('RatingStore: undo', () => {
  it('puts the rating before back, as a save of its own, and offers no undo of that', async () => {
    store.rate(book({ rating: 2 }), 5)
    calls[0].answer.resolve({})
    await flush()
    store.undo('a')
    expect(store.get('a')).toMatchObject({ value: 2, status: 'saving', undone: true })
    expect(store.get('a')?.undo).toBeUndefined()
    calls[1].answer.resolve({})
    await flush()
    expect(sent()).toEqual(['rate 5', 'rate 2'])
    expect(store.get('a')).toMatchObject({ value: 2, status: 'saved', undone: true })
  })

  it('after a refusal puts the saved rating back and sends nothing', async () => {
    store.rate(book({ rating: 2 }), 5)
    calls[0].answer.reject(httpError(422))
    await flush()
    store.undo('a')
    expect(store.get('a')).toMatchObject({ value: 2, status: 'idle' })
    expect(store.lastId).toBeNull()
    expect(sent()).toEqual(['rate 5'])
    expect(said).toEqual(['Saltglass: 2 stars.'])
  })

  it.each([['a dropped connection', offline()], ['a server error', httpError(503)]])(
    'after %s also tells the server, which may have saved it all the same',
    async (_name, failure) => {
      store.rate(book(), 5)
      calls[0].answer.reject(failure)
      await flush()
      store.undo('a')
      expect(store.get('a')).toMatchObject({ value: null, status: 'idle' })
      expect(sent()).toEqual(['rate 5', 'rate null'])
      // Still no connection: the reader has already moved on, so nothing asks for attention.
      calls[1].answer.reject(offline())
      await flush()
      expect(store.get('a')).toMatchObject({ value: null, status: 'idle' })
      expect(store.unsaved()).toEqual([])
    },
  )
})

describe('RatingStore: whether the server has a rating that failed', () => {
  // The first request may have been applied, its answer lost. A refusal of the next says nothing
  // about that, so taking the rating back must still reach the server.
  it('is still in doubt after a second failure that was a refusal', async () => {
    store.rate(book({ rating: 2 }), 5)
    calls[0].answer.reject(offline())
    await flush()
    store.retry(['a'])
    calls[1].answer.reject(httpError(401))
    await flush()
    store.undo('a')
    expect(store.get('a')).toMatchObject({ value: 2, status: 'idle' })
    expect(sent()).toEqual(['rate 5', 'rate 5', 'rate 2'])
  })

  it('also when the rating was changed while the first request was failing', async () => {
    store.rate(book({ rating: 2 }), 5)
    store.rate(book({ rating: 2 }), 4)
    calls[0].answer.reject(offline())
    await flush()
    calls[1].answer.reject(httpError(401))
    await flush()
    store.undo('a')
    expect(sent()).toEqual(['rate 5', 'rate 4', 'rate 2'])
  })

  it('is settled by the next request that succeeds', async () => {
    store.rate(book({ rating: 2 }), 5)
    calls[0].answer.reject(offline())
    await flush()
    store.retry(['a'])
    calls[1].answer.resolve({})
    await flush()
    store.rate(book({ rating: 2 }), 1)
    calls[2].answer.reject(httpError(422))
    await flush()
    store.undo('a')
    expect(store.get('a')).toMatchObject({ value: 5, status: 'idle' })
    expect(sent()).toEqual(['rate 5', 'rate 5', 'rate 1'])
  })
})

describe('RatingStore: failures', () => {
  it('keeps the choice on show, marked as not saved, and saves it on a retry', async () => {
    store.rate(book({ rating: 1 }), 4)
    calls[0].answer.reject(offline())
    await flush()
    expect(store.get('a')).toMatchObject({ value: 4, status: 'failed', undo: 1 })
    expect(store.unsaved().map((s) => s.entry.id)).toEqual(['a'])
    expect(store.saves).toBe(0)
    expect(said).toEqual([])

    store.retry(['a'])
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saving', undo: 1 })
    calls[1].answer.resolve({})
    await flush()
    expect(sent()).toEqual(['rate 4', 'rate 4'])
    // The undo still goes back to what the server had, not to the failed attempt.
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saved', undo: 1 })
    expect(store.unsaved()).toEqual([])
    expect(said).toEqual(['Saltglass: 4 stars, saved.'])
  })

  it('a second tap on Try again does not send the rating twice', async () => {
    store.rate(book(), 4)
    calls[0].answer.reject(offline())
    await flush()
    store.retry(['a'])
    store.retry(['a'])
    expect(sent()).toEqual(['rate 4', 'rate 4'])
  })

  it('a new rating after a failure can be undone to the rating the server has', async () => {
    store.rate(book({ rating: 2 }), 4)
    calls[0].answer.reject(offline())
    await flush()
    store.rate(book({ rating: 2 }), 5)
    calls[1].answer.resolve({})
    await flush()
    expect(store.get('a')).toMatchObject({ value: 5, status: 'saved', undo: 2 })
  })

  it('a rating changed while a save was failing is still sent', async () => {
    store.rate(book(), 3)
    store.rate(book(), 4)
    calls[0].answer.reject(offline())
    await flush()
    expect(sent()).toEqual(['rate 3', 'rate 4'])
    calls[1].answer.resolve({})
    await flush()
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saved' })
  })

  it('gives up on a request that never answers', async () => {
    store.rate(book(), 4)
    await vi.advanceTimersByTimeAsync(SAVE_TIMEOUT_MS)
    expect(store.get('a')?.status).toBe('failed')
    expect(calls[0].signal.aborted).toBe(true)
    // The late answer changes nothing.
    calls[0].answer.resolve({})
    await flush()
    expect(store.get('a')?.status).toBe('failed')
  })

  it('knows an entry that no longer exists from a save worth repeating', async () => {
    store.rate(book(), 4)
    calls[0].answer.reject(httpError(404))
    await flush()
    expect(store.get('a')).toMatchObject({ value: null, status: 'gone' })
    expect(store.unsaved()).toEqual([])
  })
})

describe('RatingStore: skips', () => {
  it('saves a skip, and a rating given afterwards replaces it', async () => {
    store.skip(book())
    expect(store.get('a')).toMatchObject({ value: null, skipped: true, status: 'saving' })
    store.rate(book(), 5, { fromScreen: true })
    calls[0].answer.resolve({})
    await flush()
    calls[1].answer.resolve({})
    await flush()
    expect(sent()).toEqual(['skip', 'rate 5'])
    expect(store.get('a')).toMatchObject({ value: 5, skipped: false, status: 'saved' })
  })

  it('a skip that failed is among the unsaved, and is retried as a skip', async () => {
    store.skip(book())
    calls[0].answer.reject(offline())
    await flush()
    expect(store.unsaved()).toHaveLength(1)
    store.retry(['a'])
    calls[1].answer.resolve({})
    await flush()
    expect(sent()).toEqual(['skip', 'skip'])
    expect(store.get('a')).toMatchObject({ skipped: true, status: 'saved' })
  })
})

describe('RatingStore: what the server says later', () => {
  it('rows asked for after a save win over it: another tab changed the rating', async () => {
    store.rate(book(), 4)
    calls[0].answer.resolve({})
    await flush()
    const since = store.mark()
    store.absorb([book({ rating: 2 })], since)
    expect(store.get('a')).toMatchObject({ value: 2, status: 'idle' })
    expect(store.lastId).toBeNull()
  })

  it('rows asked for before a save landed do not undo it', async () => {
    store.rate(book(), 4)
    const since = store.mark()
    calls[0].answer.resolve({})
    await flush()
    store.absorb([book({ rating: null })], since)
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saved' })
  })

  it('rows that agree leave "Saved" and its undo alone', async () => {
    store.rate(book(), 4)
    calls[0].answer.resolve({})
    await flush()
    store.absorb([book({ rating: 4 })], store.mark())
    expect(store.get('a')).toMatchObject({ value: 4, status: 'saved', undo: null })
    expect(store.lastId).toBe('a')
  })

  it('a save that seemed to fail is settled when the server turns out to have it', async () => {
    store.rate(book(), 4)
    calls[0].answer.reject(offline())
    await flush()
    store.absorb([book({ rating: 4 })], store.mark())
    expect(store.get('a')).toMatchObject({ value: 4, status: 'idle' })
    expect(store.unsaved()).toEqual([])
  })

  it('a failed rating stays on show over the older one the server still has', async () => {
    store.rate(book(), 4)
    calls[0].answer.reject(offline())
    await flush()
    store.absorb([book({ rating: null })], store.mark())
    expect(store.get('a')).toMatchObject({ value: 4, status: 'failed' })
  })

  it('the list of books to ask about undoes a skip saved before it was asked for, and no other rows do', async () => {
    store.skip(book())
    calls[0].answer.resolve({})
    await flush()
    store.absorb([book()], store.mark()) // History, or the list of skipped books: no news of the skip
    expect(store.get('a')).toMatchObject({ skipped: true, status: 'saved' })
    store.absorb([book()], store.mark(), true)
    expect(store.get('a')).toMatchObject({ value: null, skipped: false, status: 'idle' })
  })

  it('a skip saved after the list was asked for stays', async () => {
    const since = store.mark()
    store.skip(book())
    calls[0].answer.resolve({})
    await flush()
    store.absorb([book()], since, true)
    expect(store.get('a')).toMatchObject({ skipped: true, status: 'saved' })
  })

  it('forgets an entry that was edited or deleted, and ignores its late answer', async () => {
    store.rate(book(), 4)
    store.forget('a')
    expect(store.get('a')).toBeUndefined()
    calls[0].answer.reject(offline())
    await flush()
    expect(store.get('a')).toBeUndefined()
    expect(store.unsaved()).toEqual([])
    expect(said).toEqual([])
  })

  it('sends a rating given after the entry was forgotten, once the old request is out of the way', async () => {
    store.rate(book(), 4)
    store.forget('a')
    store.rate(book({ rating: 1 }), 2)
    expect(sent()).toEqual(['rate 4'])
    calls[0].answer.resolve({})
    await flush()
    expect(sent()).toEqual(['rate 4', 'rate 2'])
    calls[1].answer.resolve({})
    await flush()
    expect(store.get('a')).toMatchObject({ value: 2, status: 'saved', undo: 1 })
  })

  it('lets another writer wait for the save in flight', async () => {
    let free = false
    store.rate(book(), 4)
    void store.whenSent('a').then(() => { free = true })
    await flush()
    expect(free).toBe(false)
    calls[0].answer.resolve({})
    await flush()
    expect(free).toBe(true)
    await expect(store.whenSent('never rated')).resolves.toBeUndefined()
  })
})

describe('RatingStore: telling React', () => {
  it('gives the same state object until that entry changes', async () => {
    const heard = vi.fn()
    const stop = store.subscribe(heard)
    store.rate(book(), 4)
    const before = store.get('a')
    store.rate(book({ id: 'b' }), 2)
    expect(store.get('a')).toBe(before)
    expect(heard).toHaveBeenCalledTimes(2)
    stop()
    calls[0].answer.resolve({})
    await flush()
    expect(store.get('a')).not.toBe(before)
    expect(heard).toHaveBeenCalledTimes(2)
  })
})
