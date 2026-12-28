import type { HistoryItem } from '../api/client'
import { entryLabel, starCount } from './ratingWords'
import { isTransient } from './retry'

/** A save this slow is worth a word ("Saving…"); a faster one would only flicker. */
export const SLOW_MS = 600
/** A request with no answer after this long counts as failed, so the reader can try again. Longer
 *  than a cold start of the server. */
export const SAVE_TIMEOUT_MS = 30_000

/** `failed` can be tried again; `gone` cannot: the entry was deleted elsewhere. */
export type SaveStatus = 'idle' | 'saving' | 'saved' | 'failed' | 'gone'

export interface RatingState {
  entry: HistoryItem
  /** What the stars show, saved or not. */
  value: number | null
  /** The reader's answer is "Don't remember, skip". */
  skipped: boolean
  status: SaveStatus
  slow: boolean
  /** The rating Undo puts back; absent when there is nothing to undo. */
  undo?: number | null
  /** This state is itself the result of an Undo. */
  undone: boolean
  /** Given on the rating screen, which has its own words for what happened. */
  fromScreen: boolean
  /** The reader has been told that the entry is gone. */
  told?: boolean
}

export interface RatingApi {
  save: (id: string, rating: number | null, signal: AbortSignal) => Promise<unknown>
  skip: (id: string, signal: AbortSignal) => Promise<unknown>
}

type Answer = { rating: number | null } | 'skip'

/** What the store knows about an entry beyond what is shown. */
interface Job {
  wanted: Answer
  /** The rating the server is known to hold. */
  saved: number | null
  /** A request failed in a way that leaves open whether the server applied it, and none has
   *  succeeded since. */
  doubt: boolean
  /** The clock when the last request settled. */
  settledAt: number
}

/** Ratings on their way to the server, for as long as the app is open: History, the rating screen
 *  and the edit page share one, so a save outlives the page it was made on (GH #334).
 *
 *  Each entry has at most one request in flight. A rating changed meanwhile waits for it, and
 *  only the newest is sent then: two requests in flight could reach the server in either order
 *  and leave the older rating. (Not after a time-out: the request given up on may still arrive.)
 *
 *  Nothing here outlives a reload: a rating that was not saved is lost with the page. */
export class RatingStore {
  #api: RatingApi
  #say: (text: string) => void
  #states = new Map<string, RatingState>()
  #jobs = new Map<string, Job>()
  #running = new Map<string, Promise<void>>()
  #listeners = new Set<() => void>()
  #clock = 0

  /** The entry rated last: the one whose row says "Saved" and offers Undo. */
  lastId: string | null = null
  /** How many answers the server has taken; a change means its counts have changed too. */
  saves = 0
  /** Changes with every state, for a view that shows more than one entry. */
  version = 0
  /** Books rated on the rating screen in the visit now ending or just ended. */
  visitRated = 0

  constructor(api: RatingApi, say: (text: string) => void = () => {}) {
    this.#api = api
    this.#say = say
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener)
    return () => this.#listeners.delete(listener)
  }

  get(id: string): RatingState | undefined {
    return this.#states.get(id)
  }

  /** Answers that are not saved and can be tried again, in the order they were given. */
  unsaved(): RatingState[] {
    return [...this.#states.values()].filter((s) => s.status === 'failed')
  }

  /** Ratings lost because the entry was deleted elsewhere, until the reader has been told. */
  lost(): RatingState[] {
    return [...this.#states.values()].filter((s) => s.status === 'gone' && !s.skipped && !s.told)
  }

  /** The reader has been told of these lost ratings; without `ids`, of all. */
  told(ids?: string[]): void {
    for (const s of this.lost()) if (!ids || ids.includes(s.entry.id)) this.#set(s.entry.id, { ...s, told: true })
  }

  rate(entry: HistoryItem, value: number | null, { fromScreen = false, undoing = false } = {}): void {
    if (!fromScreen) this.told()
    const job = this.#job(entry)
    const now = this.#states.get(entry.id)
    // After a failure the choice on show never reached the server: Undo goes back past it.
    const before = !now ? entry.rating : now.status === 'failed' ? job.saved : now.value
    this.lastId = entry.id
    this.#start(entry, { value, skipped: false, undo: undoing ? undefined : before, undone: undoing, fromScreen }, { rating: value })
  }

  skip(entry: HistoryItem): void {
    this.#start(entry, { value: null, skipped: true, undo: undefined, undone: false, fromScreen: true }, 'skip')
  }

  undo(id: string): void {
    const state = this.#states.get(id)
    const job = this.#jobs.get(id)
    if (!state || !job) return
    if (state.status !== 'failed') return this.rate(state.entry, state.undo ?? null, { undoing: true })
    this.lastId = null
    this.#set(id, { ...state, value: job.saved, status: 'idle', undo: undefined, slow: false })
    this.#say(`${entryLabel(state.entry)}: ${job.saved === null ? 'no rating' : starCount(job.saved)}.`)
    if (job.doubt) {
      // The server may hold the rating the reader has just taken back. Best effort and quiet:
      // to the reader this is over, and History shows what the server has when it next loads.
      job.wanted = { rating: job.saved }
      this.#send(id, job)
    }
  }

  retry(ids: string[]): void {
    for (const id of ids) {
      const state = this.#states.get(id)
      const job = this.#jobs.get(id)
      if (!job || state?.status !== 'failed') continue
      if (!state.skipped) this.lastId = id
      this.#start(state.entry, state, job.wanted)
    }
  }

  /** The entry was edited or deleted elsewhere in the app: what is shown for it is out of date. */
  forget(id: string): void {
    this.#jobs.delete(id)
    this.#states.delete(id)
    if (this.lastId === id) this.lastId = null
    this.#changed()
  }

  forgetLast(): void {
    if (this.lastId === null) return
    this.lastId = null
    this.#changed()
  }

  setVisitRated(n: number): void {
    if (this.visitRated === n) return
    this.visitRated = n
    this.#changed()
  }

  /** Resolves when no request for the entry is in flight, however the last one ended. */
  whenSent(id: string): Promise<void> {
    return this.#running.get(id) ?? Promise.resolve()
  }

  async whenAllSent(): Promise<void> {
    await Promise.all(this.#running.values())
  }

  /** A point in time to compare saves with: take it before asking for rows, and hand it to
   *  `absorb` with them. */
  mark(): number {
    return ++this.#clock
  }

  /** Rows the server sent. A save that had settled before they were asked for (`since`) is older
   *  than they are, so where they differ the rows are right: the rating was changed on another
   *  device or in another tab. `toAsk`: the rows are the books still to ask about, so one that was
   *  skipped here has been rated since, and the rating cleared. Other rows say nothing of skips. */
  absorb(rows: HistoryItem[], since: number, toAsk = false): void {
    for (const row of rows) {
      const state = this.#states.get(row.id)
      const job = this.#jobs.get(row.id)
      if (!state || !job || this.#running.has(row.id) || job.settledAt > since) continue
      job.saved = row.rating
      if (state.status === 'failed') {
        // Only the answer was lost: the server has the rating after all.
        if (!state.skipped && row.rating === state.value)
          this.#set(row.id, { ...state, status: 'idle', undo: undefined })
        continue
      }
      if (row.rating === state.value && !(toAsk && state.skipped)) continue
      if (this.lastId === row.id) this.lastId = null
      this.#set(row.id, {
        ...state, value: row.rating, skipped: false, status: 'idle', undo: undefined, undone: false,
      })
    }
  }

  #job(entry: HistoryItem): Job {
    let job = this.#jobs.get(entry.id)
    if (!job) {
      job = { wanted: { rating: entry.rating }, saved: entry.rating, doubt: false, settledAt: 0 }
      this.#jobs.set(entry.id, job)
    }
    return job
  }

  #start(
    entry: HistoryItem,
    shown: Pick<RatingState, 'value' | 'skipped' | 'undo' | 'undone' | 'fromScreen'>,
    answer: Answer,
  ): void {
    const job = this.#job(entry)
    // A new object even for the same answer: `#run` tells a newer request by identity.
    job.wanted = answer === 'skip' ? answer : { ...answer }
    const { value, skipped, undo, undone, fromScreen } = shown
    const state: RatingState = { entry, value, skipped, undo, undone, fromScreen, status: 'saving', slow: false }
    this.#set(entry.id, state)
    setTimeout(() => {
      if (this.#states.get(entry.id) === state) this.#set(entry.id, { ...state, slow: true })
    }, SLOW_MS)
    this.#send(entry.id, job)
  }

  #send(id: string, job: Job): void {
    if (this.#running.has(id)) return // the request in flight sends the newest answer when it ends
    this.#running.set(id, this.#run(id, job))
  }

  async #run(id: string, job: Job): Promise<void> {
    for (;;) {
      const answer = job.wanted
      let failure: unknown = null
      try {
        await this.#request(id, answer)
      } catch (err) {
        failure = err ?? new Error('failed')
      }
      if (failure === null) {
        if (answer !== 'skip') job.saved = answer.rating
        this.saves++
      }
      // A refusal says nothing about the request before it, whose answer was lost.
      job.doubt = failure !== null && (job.doubt || isTransient(failure))
      const forgotten = this.#jobs.get(id) !== job
      if (!forgotten && job.wanted !== answer) continue
      this.#running.delete(id)
      job.settledAt = this.mark()
      if (!forgotten) this.#settle(id, job, failure)
      // Forgotten and rated again while this request was in flight: that rating is still to send.
      const next = this.#jobs.get(id)
      if (forgotten && next && this.#states.get(id)?.status === 'saving') this.#send(id, next)
      return
    }
  }

  #settle(id: string, job: Job, failure: unknown): void {
    const state = this.#states.get(id)
    // Not 'saving' only after an Undo of a failure, which has already said all there is to say.
    if (state?.status === 'saving') {
      if (failure === null) {
        this.#set(id, { ...state, status: 'saved', slow: false })
        if (!state.fromScreen) {
          const what = state.value === null ? 'rating cleared.' : `${starCount(state.value)}, saved.`
          this.#say(`${entryLabel(state.entry)}: ${what}`)
        }
        return
      }
      const gone = (failure as { status?: unknown }).status === 404
      this.#set(id, {
        ...state, slow: false, status: gone ? 'gone' : 'failed', value: gone ? job.saved : state.value,
      })
      return
    }
    this.#changed()
  }

  async #request(id: string, answer: Answer): Promise<void> {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const tooLate = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        abort.abort()
        reject(new Error('no answer'))
      }, SAVE_TIMEOUT_MS)
    })
    const call =
      answer === 'skip' ? this.#api.skip(id, abort.signal) : this.#api.save(id, answer.rating, abort.signal)
    try {
      await Promise.race([call, tooLate])
    } finally {
      clearTimeout(timer)
    }
  }

  #set(id: string, state: RatingState): void {
    this.#states.set(id, state)
    this.#changed()
  }

  #changed(): void {
    this.version++
    for (const listener of [...this.#listeners]) listener()
  }
}
