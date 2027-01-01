import { chatOfferSentence } from '../lib/chatOffer'
import { outcomeOf } from '../lib/claudeKeyWords'
import { getIdToken } from '../auth/firebase'
import type { ActivityStep } from './activityLabels'

// All user-facing API routes are served under /api/* (#151) so they can never collide
// with an SPA client route. This is the single place the prefix is applied — every call
// site keeps its bare literal path (e.g. '/history').
const API_PREFIX = '/api'

export class ApiError extends Error {
  // Explicit fields, not constructor parameter properties: the build runs tsc with
  // erasableSyntaxOnly, which rejects TS-only runtime syntax (TS1294).
  status: number
  detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

/** One series a book is in, as the server chose to show it (GH #300). */
export interface SeriesOnScreen {
  name: string
  /** "8", "2.5", or "1-3" for a set; null when the book's place in the series is not known. */
  number: string | null
}

export interface HistoryItem {
  id: string
  /** As a screen shows it: without the series a stored title may carry (GH #300). */
  title: string
  /** At most two, in display order: render as given. Absent from older servers. */
  series?: SeriesOnScreen[]
  authors: string[]
  date_completed: string | null
  rating: number | null
  format: string | null
  notes?: string | null
  genre?: string | null
  tropes?: string[]
  enrichment_enqueued?: boolean
  /** Which read of the book this row is, oldest first, and how many reads it has (GH #334).
   *  Absent from older servers. */
  read_number?: number
  read_count?: number
}

/** The reader's books by whether they have a rating (GH #334): one book however often read. */
export interface RatingCounts {
  rated: number
  /** Without a rating, and not skipped. */
  unrated: number
  skipped: number
}

/** `books` holds one row per book, its latest read, in the order to ask about them. */
export interface BooksToRate extends RatingCounts {
  books: HistoryItem[]
}

export type BookFormat = 'ebook' | 'audiobook' | 'paperback' | 'hardcover'

/** One book on the To Read list (GH #160, #129). */
export interface ToReadEntry {
  id: string
  work_id: string
  title: string
  /** As `HistoryItem.series`. */
  series?: SeriesOnScreen[]
  authors: string[]
  genres: string[]
  source: 'chat' | 'reader' | 'import'
  state: 'saved' | 'reading' | 'finished' | 'removed'
  format: BookFormat | null
  started_at: string | null
  created_at: string
  /** The Librarian's reason, when the entry came from a pitch. */
  justification: string | null
  /** The tropes the Librarian said drove the pick (#68): at most three, each also in
   *  `tropes`, where they come first. Null when there are none. */
  because_tropes: string[] | null
  /** A book from the reader's history or To Read list this pick echoes; null whenever
   *  `because_kind` is. */
  because_title: string | null
  /** By the reader's current rating of that book: 'loved' (4–5 stars), 'read' (unrated or
   *  3), 'saved' (not read, but on their To Read list), or null (1–2 stars, or no such book):
   *  no line is shown. */
  because_kind: 'loved' | 'read' | 'saved' | null
  /** Display order is the server's: render as given, never re-sort. */
  tropes: string[]
  read_status: 'new' | 'reread'
  last_read: string | null
  rating: number | null
}

export interface ToReadList {
  reading: ToReadEntry[]
  saved: ToReadEntry[]
}

/** Send `date_completed` (YYYY-MM-DD) or `year`; an exact date wins when both are sent. */
export interface FinishInput {
  date_completed?: string
  year?: number
  rating?: number | null
  format?: BookFormat
}

export interface FinishResult {
  entry: ToReadEntry
  history_id: string | null
  read_number: number
  already_logged: boolean
}

export interface Ranked {
  name: string
  count: number
  /** The word's size in a cloud, 0 to 1, when the list is ranked by something other than its
   * count (the signature tropes, GH #257): the cloud then keeps the list's order. Without it a
   * cloud orders and sizes its words by count. */
  weight?: number
}

export type StyleAxis =
  | 'pace' | 'density' | 'depth' | 'inner_focus'
  | 'humor' | 'warmth' | 'lexicon' | 'world_building'

export type StyleRadar = Record<StyleAxis, number | null>

/** One of the reader's most-read authors on the style radar (GH #71). `scores` is null
 * (and `enough_data` false) when too few of their books have style tags for a fair shape,
 * or when a spoke the chart draws would rest on too few of them (GH #267).
 * `axis_work_counts` is how many of the reader's books by the author carry a tag on each
 * scale; rereads do not add to it. */
export interface AuthorStyle {
  author_id: string
  author: string
  work_count: number
  tagged_work_count: number
  axis_work_counts?: Partial<Record<StyleAxis, number>>
  enough_data: boolean
  scores: StyleRadar | null
}

export interface AuthorStyles {
  min_tagged_works: number
  /** Fewest books behind each drawn spoke; the book minimum when the server names none. */
  min_axis_works?: number
  authors: AuthorStyle[]
}

export interface Analysis {
  snapshot: {
    total_read: number
    read_this_year: number
    average_rating: number | null
    distinct_authors: number
    formats: Ranked[]
  }
  genres: Ranked[]
  moods: Ranked[]
  /** The reader's most distinctive tropes, ranked as the chat ranks them (GH #257); `count` is
   * how many of the reader's books carry each, a re-read once. */
  top_tropes: Ranked[]
  /** How many of the reader's books a signature trope must be on (3, or 5% of them). */
  signature_min_books?: number
  authors: Ranked[]
  narrators: Ranked[]
  style_radar?: StyleRadar
  style_cloud?: Ranked[]
  author_radars?: AuthorStyles
}

/** One book the Librarian presented in a reply (GH #163): a Save / Not for me row. */
export interface ChatRec {
  pitch_id: string
  work_id: string
  title: string
  /** As `HistoryItem.series`. */
  series?: SeriesOnScreen[]
  authors: string[]
  /** What the reader has done with the book, as of when the reply was loaded. */
  state: 'none' | 'saved' | 'reading' | 'finished' | 'dismissed'
  /** The reader's active To Read entry for the book, when it is on the list. */
  entry_id: string | null
  /** ISO date the reader last finished this book, from their history when the reply was
   *  loaded; the row then marks it as a re-read (#282). Absent from older servers. */
  finished_on?: string | null
}

const CHAT_REC_STATES: ReadonlySet<string> = new Set(['none', 'saved', 'reading', 'finished', 'dismissed'])

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  steps?: ActivityStep[]
  /** Present only on an assistant message that presented books. */
  recommendations?: ChatRec[]
  /** Who answered (#190): present only on a reply that was not a plain Gemini turn, which only an
   *  account on the Claude allow-list gets. The same shape is streamed and stored. */
  answered_by?: AnsweredBy
}

/** Who answered a reply (ADR-146). `fallback_reason` is set on a reply the reader chose the standard
 *  model for after Claude stopped (ADR-148): the kind of that failure, or `unknown`. */
export interface AnsweredBy {
  provider: string
  model: string
  key_source: string
  fallback_reason: string | null
}

/** A dormant conversation the blank chat offers to continue (#264). */
export interface ResumableConversation {
  id: string
  /** ISO time of its newest message. */
  last_active_at: string
  messages: ChatMessage[]
}

export interface Conversation {
  /** null when chat opens blank: the most recent conversation is dormant or expired (#264). */
  id: string | null
  messages: ChatMessage[]
  /** Present (non-null) only on a blank chat with a dormant conversation to continue. */
  resumable?: ResumableConversation | null
}

export interface BookLink {
  kind: 'libby' | 'hoopla' | 'bookshop' | 'amazon'
  label: string
  url: string
}

export interface LibbyFormat {
  format: string
  available: boolean
  copies_owned: number | null
  copies_available: number | null
  holds_ratio: number | null
  wait_days: number | null
}

export interface LibbyAvailability {
  library: string
  slug: string
  formats: LibbyFormat[]
}

export interface BookAvailability {
  links: BookLink[]
  libby: LibbyAvailability[]
}

export interface SavedLibrary {
  slug: string
  name: string
}

/** fetch with the Firebase ID token attached. */
async function authedFetchRaw(path: string, init: RequestInit = {}): Promise<Response> {
  const token = await getIdToken()
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  return fetch(`${API_PREFIX}${path}`, { ...init, headers })
}

/** A non-OK response as a typed error, so a caller can tell a 4xx (final) from a 5xx
 *  (worth retrying) instead of parsing a message string (GH #104). */
function httpError(what: string, res: Response): ApiError {
  return new ApiError(res.status, `${what} → ${res.status}`)
}

async function getJson<T>(path: string): Promise<T> {
  const res = await authedFetchRaw(path)
  if (!res.ok) throw httpError(path, res)
  return res.json() as Promise<T>
}

/** One lightweight authed call to decide invited-or-not. 200 → ready, 403 → notInvited,
 *  anything else → error (treated as not-ready by the caller). Never rejects: a network
 *  or token-refresh failure is also 'error', so the gate cannot be stranded on a throw. */
export async function probeAccess(): Promise<'ready' | 'notInvited' | 'error'> {
  let res: Response
  try {
    res = await authedFetchRaw('/conversations/current')
  } catch {
    return 'error'
  }
  if (res.ok) return 'ready'
  if (res.status === 403) return 'notInvited'
  return 'error'
}

// ---- request access (GH #165) ----

export interface AccessRequestState {
  /** 'none' = no request yet; 'pending' = received (also what a declined requester sees);
   *  'approved' = the operator let them in — reload to enter the app. */
  status: 'none' | 'pending' | 'approved'
}

async function readAccessRequest(res: Response, what: string): Promise<AccessRequestState> {
  if (!res.ok) {
    let detail = `${what} → ${res.status}`
    try {
      const parsed = await res.json()
      if (typeof parsed?.detail === 'string') detail = parsed.detail
    } catch {
      // non-JSON error body — keep the generic detail
    }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<AccessRequestState>
}

/** The signed-in (not yet invited) person's own request state. */
export async function getAccessRequest(): Promise<AccessRequestState> {
  return readAccessRequest(await authedFetchRaw('/access-request'), 'access request')
}

/** Ask to join. The email is never sent — the server takes it from the verified ID token. */
export async function submitAccessRequest(firstName: string, lastName: string): Promise<AccessRequestState> {
  const res = await authedFetchRaw('/access-request', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ first_name: firstName, last_name: lastName }),
  })
  return readAccessRequest(res, 'request access')
}

/** `q` narrows the log to books whose title, author or series matches every word (GH #107, #300). */
export function getHistory(limit = 50, offset = 0, q?: string): Promise<HistoryItem[]> {
  const search = q ? `&q=${encodeURIComponent(q)}` : ''
  return getJson<HistoryItem[]>(`/history?limit=${limit}&offset=${offset}${search}`)
}

export async function deleteHistory(id: string): Promise<void> {
  const res = await authedFetchRaw(`/history/${id}`, { method: 'DELETE' })
  if (!res.ok) throw httpError('delete history', res)
}

export interface HistoryUpdate {
  date_completed?: string | null
  rating?: number | null
  notes?: string | null
  format?: string
}

export async function updateHistory(id: string, body: HistoryUpdate, init: RequestInit = {}): Promise<HistoryItem> {
  const res = await authedFetchRaw(`/history/${id}`, {
    ...init,
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    let detail = `update history → ${res.status}`
    try {
      const parsed = await res.json()
      if (typeof parsed?.detail === 'string') detail = parsed.detail
    } catch {
      // non-JSON error body — keep the generic detail
    }
    throw new ApiError(res.status, detail)
  }
  return res.json()
}

/** The books without a rating, or the skipped ones, in the order the rating screen asks. */
export function getBooksToRate(limit: number, offset = 0, skipped = false): Promise<BooksToRate> {
  return getJson<BooksToRate>(`/history/unrated?limit=${limit}&offset=${offset}${skipped ? '&skipped=true' : ''}`)
}

export async function getRatingCounts(): Promise<RatingCounts> {
  const { rated, unrated, skipped } = await getBooksToRate(0)
  return { rated, unrated, skipped }
}

/** Leave the book of this entry alone on the rating screen, on every device. */
export async function skipRating(id: string, init: RequestInit = {}): Promise<void> {
  const res = await authedFetchRaw(`/history/${id}/skip-rating`, { ...init, method: 'POST' })
  if (!res.ok) throw httpError('skip rating', res)
}

// ---- To Read list (GH #160, #129) ----

export function getToRead(): Promise<ToReadList> {
  return getJson<ToReadList>('/to-read')
}

/** POST to a To Read route. A failure is an ApiError whose detail is the server's own
 *  sentence when it sent one (a 422 "We couldn't find that book…", a 409 "…has moved…"). */
async function postToRead<T>(path: string, what: string, body?: unknown): Promise<T> {
  const res = await authedFetchRaw(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  })
  if (!res.ok) throw await importError(res, what)
  return res.json() as Promise<T>
}

/** What adding or saving a book answers: the entry, and whether this request put it on the
 *  list. `created` is false when the book was already there, saved perhaps in another tab, so
 *  an Undo of this save must not remove it (#309). */
export interface SavedToReadEntry extends ToReadEntry {
  created: boolean
}

/** Add a book the reader chose. Saving one that is already on the list returns that entry. */
export function addToRead(book: { work_id: string } | { title: string; author: string }): Promise<SavedToReadEntry> {
  return postToRead<SavedToReadEntry>('/to-read', 'add to read', book)
}

/** Save a book from its chat row (GH #163). The entry is linked to the pitch; saving a book
 *  that is already on the list returns that entry. Costs no chat turn. */
export function saveToReadByPitch(pitchId: string): Promise<SavedToReadEntry> {
  return postToRead<SavedToReadEntry>('/to-read', 'save', { pitch_id: pitchId })
}

export interface PitchVerdict {
  pitch_id: string
  /** The row's state after the change, as the server now sees it. */
  state: ChatRec['state']
}

/** Not for me. Rejects with a 409 ApiError when the book is on the To Read list. */
export function dismissPitch(pitchId: string): Promise<PitchVerdict> {
  return postToRead<PitchVerdict>(`/pitches/${encodeURIComponent(pitchId)}/dismiss`, 'dismiss')
}

/** Undo a Not for me. */
export function undismissPitch(pitchId: string): Promise<PitchVerdict> {
  return postToRead<PitchVerdict>(`/pitches/${encodeURIComponent(pitchId)}/undismiss`, 'undismiss')
}

export function startReading(id: string, format: BookFormat): Promise<ToReadEntry> {
  return postToRead<ToReadEntry>(`/to-read/${encodeURIComponent(id)}/start`, 'start reading', { format })
}

export function putBackToRead(id: string): Promise<ToReadEntry> {
  return postToRead<ToReadEntry>(`/to-read/${encodeURIComponent(id)}/put-back`, 'put back')
}

export function removeToRead(id: string): Promise<ToReadEntry> {
  return postToRead<ToReadEntry>(`/to-read/${encodeURIComponent(id)}/remove`, 'remove')
}

/** Undo a remove. */
export function restoreToRead(id: string): Promise<ToReadEntry> {
  return postToRead<ToReadEntry>(`/to-read/${encodeURIComponent(id)}/restore`, 'restore')
}

/** Log the read to History and take the book off the list. */
export function finishToRead(id: string, input: FinishInput): Promise<FinishResult> {
  return postToRead<FinishResult>(`/to-read/${encodeURIComponent(id)}/finish`, 'finish', input)
}

export function getAnalysis(): Promise<Analysis> {
  return getJson<Analysis>('/analysis')
}

export function getCurrentConversation(): Promise<Conversation> {
  return getJson<Conversation>('/conversations/current')
}

export async function newConversation(): Promise<Conversation> {
  const res = await authedFetchRaw('/conversations', { method: 'POST' })
  if (!res.ok) throw httpError('new conversation', res)
  return res.json() as Promise<Conversation>
}

export interface AddBookInput {
  title: string
  author: string
  format?: string
  rating?: number | null
  notes?: string | null
  date_completed?: string | null
}

export interface AddBookResult {
  work_id: string
  title: string
  read_number: number
  already_logged: boolean
  enrichment_enqueued: boolean
  pick_resolved: boolean
  /** The book was on the To Read list and logging the read took it off. */
  to_read_resolved?: boolean
}

export async function addBook(input: AddBookInput): Promise<AddBookResult> {
  const res = await authedFetchRaw('/books', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
  if (!res.ok) throw httpError('addBook', res)
  return res.json() as Promise<AddBookResult>
}

/** The stream's opening event: which conversation took the message (#264). */
export interface ChatConversationEvent {
  id: string
  /** The server started a conversation (the blank chat's first message, or a Continue that
   *  came too late). */
  startedNew: boolean
  /** The view's thread was an older conversation of the reader's and the turn went into their
   *  newest, active one (another device, or New chat in another tab). */
  moved: boolean
  /** With `moved`: that thread before this turn. Absent if the server could not load it. */
  messages?: ChatMessage[]
}

export interface ChatHandlers {
  /** The conversation the view shows, sent so the turn continues it (#264); null or absent from
   *  a blank chat. The server decides whether it may still take the message. */
  conversationId?: string | null
  /** The conversation that took the message, before any other event. */
  onConversation?: (event: ChatConversationEvent) => void
  onActivity: (kind: string, detail: string) => void
  onText: (text: string) => void
  /** The turn failed. `offer` is set when the reader may have the standard model answer the same
   *  message instead (#190, ADR-148: Claude stopped before any tool ran). */
  onError: (detail: string, offer?: ChatOffer) => void
  /** The books the reply presented, sent after its text (GH #163). Absent for a turn with none. */
  onRecommendations?: (items: ChatRec[]) => void
  /** Who answered, sent after the text, only for a reply that was not a plain Gemini turn (#190). */
  onAnsweredBy?: (answeredBy: AnsweredBy) => void
  /** Send this message to the standard model, because the turn before stopped with `reason` (the
   *  offer's kind). The server ignores it for an account that is not on the Claude allow-list. */
  standardModel?: { reason: string }
  signal?: AbortSignal
}

/** What a stopped turn offers (#190): the reader may send the same message to the standard model. */
export interface ChatOffer {
  /** The failure's kind, sent back with the request so the stored reply can say why. */
  kind: string
  /** Set when the turn was on the reader's own Claude key (#192): the block then says "your key". */
  keySource?: 'reader'
}

const GENERIC_CHAT_ERROR = 'The Librarian hit a problem. Please try again.'

// A failure without the offer of the standard model came after a tool had run (ADR-148), hence
// "partway through". A refusal never carries the offer, before or after a tool.
const STOPPED = 'so the Librarian had to stop partway through this reply.'
const CHAT_ERROR_SENTENCES: Record<string, string> = {
  key_invalid: `Anthropic did not accept the Claude key, ${STOPPED}`,
  key_no_permission: `The Claude key is not allowed to do this, ${STOPPED}`,
  no_credit: `Anthropic says the Claude key has no credit left, ${STOPPED}`,
  spend_limit: `The Claude key has reached its spend limit, ${STOPPED}`,
  rate_limited: 'Claude is getting too many requests right now. Please wait a little and try again.',
  provider_busy: 'Anthropic is busy right now. Please try again in a few minutes.',
  provider_error: "Claude hit a problem on Anthropic's side. Please try again.",
  unavailable: 'Claude could not be started for this reply. Please try again.',
  refused: 'Claude declined this request. Try asking in a different way.',
  call_ceiling: 'The Librarian stopped because this reply was taking too much work. Try asking for less at once.',
}

// The same findings about a reader's own key (#192, plan section 5.6); every other kind reads as above.
const READER_CHAT_ERROR_SENTENCES: Record<string, string> = {
  key_invalid: `Anthropic did not accept your Claude key, ${STOPPED}`,
  key_no_permission: `Your Claude key is not allowed to do this, ${STOPPED}`,
  no_credit: `Anthropic says your Claude key has no credit left, ${STOPPED}`,
  spend_limit: `Your Claude key has reached its spend limit, ${STOPPED}`,
}

/** The sentence a reader sees for a typed chat failure (#190), or undefined for a kind this client
 *  does not know, which then shows the server's own sentence as before. */
export function chatErrorSentence(kind: unknown, keySource?: unknown): string | undefined {
  if (typeof kind !== 'string') return undefined
  if (keySource === 'reader' && Object.hasOwn(READER_CHAT_ERROR_SENTENCES, kind)) return READER_CHAT_ERROR_SENTENCES[kind]
  return Object.hasOwn(CHAT_ERROR_SENTENCES, kind) ? CHAT_ERROR_SENTENCES[kind] : undefined
}

/** The browser's time zone by name, sent with each message so that "today" and "last night" are
 *  the reader's days and not the server's. Undefined when the browser does not say: the message
 *  must go out all the same, and the server then goes by its own date. */
function timeZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone
  } catch {
    return undefined
  }
}

/** POST a chat turn and consume the SSE stream (EventSource cannot POST or set headers,
 *  so we use fetch + a streaming reader). Parses event frames split on a blank line and
 *  buffers across network chunk boundaries. Events: conversation (first), activity, text,
 *  answered_by, recommendations, error, done. */
export async function streamChat(message: string, handlers: ChatHandlers): Promise<void> {
  let res: Response
  try {
    res = await authedFetchRaw('/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // A field that is undefined is left out of the JSON.
      body: JSON.stringify({
        message,
        conversation_id: handlers.conversationId || undefined,
        time_zone: timeZone(),
        ...(handlers.standardModel && { standard_model: true, standard_model_reason: handlers.standardModel.reason }),
      }),
      signal: handlers.signal,
    })
  } catch {
    handlers.onError(GENERIC_CHAT_ERROR)
    return
  }
  if (!res.ok || !res.body) {
    if (res.status === 429 || res.status === 422) {
      let message = ''
      try {
        const body = await res.json()
        message = body?.detail?.message ?? ''
      } catch {
        // fall through to the generic copy
      }
      handlers.onError(message || GENERIC_CHAT_ERROR)
      return
    }
    handlers.onError(GENERIC_CHAT_ERROR)
    return
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let sep: number
      while ((sep = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, sep)
        buffer = buffer.slice(sep + 2)
        dispatchFrame(frame, handlers)
      }
    }
  } catch {
    // A mid-stream read failure (e.g. the connection dropped) ends the turn as one error.
    handlers.onError(GENERIC_CHAT_ERROR)
  } finally {
    reader.releaseLock()
  }
}

export type ColumnMapping = Partial<Record<
  'title' | 'author' | 'format' | 'date_completed' | 'rating' | 'notes' | 'shelf',
  string | null
>>

export interface ImportPreview {
  source: 'goodreads' | 'generic'
  headers: string[]
  suggested_mapping: ColumnMapping
  preview_rows: Array<{
    title: string; author: string; format: string
    date_completed: string | null; rating: number | null; shelf: string
  }>
  counts: {
    read_dated: number; read_undated: number; bad_date: number
    to_read: number; currently_reading: number; total: number
  }
  bad_date_example: string | null
}

export interface ImportCommitResult {
  import_job_id: string
  total_rows: number
  enqueued: number
}

export interface ImportStatus {
  import_job_id: string
  source: string
  total_rows: number
  counts: Record<string, number>
  outcomes: Record<string, number>
  complete: boolean
  stalled: number
  report: Array<{
    title: string | null; author: string | null; status: string
    outcome: string | null; skip_reason: string | null; error: string | null
  }>
}

/** A failed import call as an ApiError: the status lets the view tell a dead job (404)
 *  from a blip, and the detail carries the server's human message when it sent one —
 *  a plain string (422 "File has N rows; the limit is M") or `{code, message}`
 *  (413 import_rows_limit / 409 import_in_flight, the shape chat's 429 also uses). */
async function importError(res: Response, what: string): Promise<ApiError> {
  let detail = `${what}${NO_SERVER_MESSAGE}${res.status}`
  try {
    const parsed = await res.json()
    if (typeof parsed?.detail === 'string') detail = parsed.detail
    else if (typeof parsed?.detail?.message === 'string') detail = parsed.detail.message
  } catch {
    // non-JSON error body — keep the generic detail
  }
  return new ApiError(res.status, detail)
}

const NO_SERVER_MESSAGE = ' → '

/** What to show the user for a failed call: the server's own message when it sent one,
 *  otherwise `fallback` — never the internal "what → status" placeholder, and never a
 *  non-ApiError's raw text. */
export function serverMessage(e: unknown, fallback: string): string {
  return e instanceof ApiError && e.detail && !e.detail.includes(NO_SERVER_MESSAGE) ? e.detail : fallback
}

/** `serverMessage` under its original name (row limits, an import already running, quota). */
export const importErrorMessage = serverMessage

export async function previewImport(file: File, mapping?: ColumnMapping): Promise<ImportPreview> {
  const form = new FormData()
  form.set('file', file)
  if (mapping) form.set('mapping', JSON.stringify(mapping))
  const res = await authedFetchRaw('/import/preview', { method: 'POST', body: form })
  if (!res.ok) throw await importError(res, 'preview import')
  return res.json() as Promise<ImportPreview>
}

export async function commitImport(
  file: File,
  mapping: ColumnMapping,
  opts: { importToRead: boolean; importCurrentlyReading: boolean },
): Promise<ImportCommitResult> {
  const form = new FormData()
  form.set('file', file)
  form.set('mapping', JSON.stringify(mapping))
  form.set('import_to_read', String(opts.importToRead))
  form.set('import_currently_reading', String(opts.importCurrentlyReading))
  form.set('original_filename', file.name)
  const res = await authedFetchRaw('/import/commit', { method: 'POST', body: form })
  if (!res.ok) throw await importError(res, 'commit import')
  return res.json() as Promise<ImportCommitResult>
}

/** The signed-in user's in-flight import job, or null (#106). The server derives it from
 *  the same predicate that makes a second commit 409, so it is the source of truth for
 *  "resume this" after a reload — on any device, with or without local storage. */
export async function getActiveImport(): Promise<{ import_job_id: string | null }> {
  const res = await authedFetchRaw('/import/active')
  if (!res.ok) throw await importError(res, 'active import')
  return res.json() as Promise<{ import_job_id: string | null }>
}

export async function getImportJob(jobId: string): Promise<ImportStatus> {
  const res = await authedFetchRaw(`/import/${encodeURIComponent(jobId)}`)
  if (!res.ok) throw await importError(res, 'import status')
  return res.json() as Promise<ImportStatus>
}

export async function retryImport(jobId: string): Promise<{ retried: number }> {
  const res = await authedFetchRaw(`/import/${encodeURIComponent(jobId)}/retry`, { method: 'POST' })
  if (!res.ok) throw await importError(res, 'retry import')
  return res.json() as Promise<{ retried: number }>
}

export async function getAvailability(workIds: string[]): Promise<Record<string, BookAvailability>> {
  const res = await authedFetchRaw('/availability', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ work_ids: workIds }),
  })
  if (!res.ok) throw httpError('availability', res)
  return res.json() as Promise<Record<string, BookAvailability>>
}

export function searchLibraries(q: string): Promise<SavedLibrary[]> {
  return getJson<SavedLibrary[]>(`/libraries/search?q=${encodeURIComponent(q)}`)
}

export async function getMyLibraries(): Promise<SavedLibrary[]> {
  const data = await getJson<{ libraries: SavedLibrary[] }>('/me/libraries')
  return data.libraries
}

export async function saveMyLibraries(libraries: SavedLibrary[]): Promise<void> {
  const res = await authedFetchRaw('/me/libraries', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ libraries }),
  })
  if (!res.ok) throw httpError('save libraries', res)
}

// ---- a reader's own Claude key (#192, slice 4; the routes of slice 2, ADR-150) ----

export type ClaudePreset = 'economy' | 'balanced' | 'best'

/** The key section's state, as `GET /api/me/claude-key` answers it. Never the key: only its last four characters. */
export type ClaudeKeyStatus =
  | { available: false }
  | { available: true; saved: false; presets_offered: ClaudePreset[] }
  | {
      available: true
      saved: true
      hint: string | null
      saved_at: string
      enabled: boolean
      preset: ClaudePreset
      daily_cap: number
      status: 'working' | 'not_working'
      status_reason: string | null
      status_at: string | null
      presets_offered: ClaudePreset[]
    }

export type SavedClaudeKeyStatus = Extract<ClaudeKeyStatus, { saved: true }>

/** A key route that did not answer with a status. `outcome` is one word the key section has a sentence for
 *  (`lib/claudeKeyWords`); the message never holds the key or the server's own words. */
export class ClaudeKeyError extends Error {
  status: number
  outcome: string

  constructor(status: number, outcome: string) {
    super(`claude key request failed: ${outcome} (${status})`)
    this.name = 'ClaudeKeyError'
    this.status = status
    this.outcome = outcome
  }
}

async function claudeKeyCall(init: RequestInit & { path?: string } = {}): Promise<Response> {
  const { path = '', ...rest } = init
  let res: Response
  try {
    res = await authedFetchRaw(`/me/claude-key${path}`, rest)
  } catch {
    throw new ClaudeKeyError(0, 'network')
  }
  if (res.ok) return res
  let code: unknown
  let reason: unknown
  try {
    const body = await res.json()
    const detail = body?.detail
    if (detail && typeof detail === 'object') {
      code = detail.code
      reason = detail.reason
    }
  } catch {
    // not JSON: the status alone decides
  }
  throw new ClaudeKeyError(res.status, outcomeOf(res.status, code, reason))
}

/** The key section's state; `{available: false}` when the feature is off. */
export async function getClaudeKey(): Promise<ClaudeKeyStatus> {
  return (await claudeKeyCall()).json() as Promise<ClaudeKeyStatus>
}

/** Save (or replace) the reader's key. The key goes in the body of this one request and nowhere else. */
export async function saveClaudeKey(apiKey: string): Promise<ClaudeKeyStatus> {
  const res = await claudeKeyCall({
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key: apiKey }),
  })
  return res.json() as Promise<ClaudeKeyStatus>
}

/** Change one setting (or more) of the saved key: the switch, the preset, the daily cap. */
export async function changeClaudeKey(
  settings: Partial<{ enabled: boolean; preset: ClaudePreset; daily_cap: number }>,
): Promise<ClaudeKeyStatus> {
  const res = await claudeKeyCall({
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  })
  return res.json() as Promise<ClaudeKeyStatus>
}

/** Check the saved key again with Anthropic. */
export async function checkClaudeKey(): Promise<ClaudeKeyStatus> {
  return (await claudeKeyCall({ method: 'POST', path: '/check' })).json() as Promise<ClaudeKeyStatus>
}

/** Remove the saved key. */
export async function removeClaudeKey(): Promise<void> {
  await claudeKeyCall({ method: 'DELETE' })
}

function dispatchFrame(frame: string, handlers: ChatHandlers): void {
  let event = 'message'
  let data = ''
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) {
      event = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      // SSE joins multiple data: lines within one event with a newline.
      const content = line.slice(5).trim()
      data = data ? `${data}\n${content}` : content
    }
  }
  let payload: Record<string, unknown> = {}
  if (data) {
    try {
      const parsed: unknown = JSON.parse(data)
      if (parsed && typeof parsed === 'object') payload = parsed as Record<string, unknown>
    } catch {
      return // ignore an unparseable frame rather than crash the stream
    }
  }
  const text = (key: string, fallback = '') => (typeof payload[key] === 'string' ? (payload[key] as string) : fallback)
  if (event === 'conversation') {
    const id = text('id')
    if (id) {
      const moved = payload.moved === true
      const event: ChatConversationEvent = { id, startedNew: payload.started_new === true, moved }
      if (moved && Array.isArray(payload.messages)) event.messages = payload.messages as ChatMessage[]
      handlers.onConversation?.(event)
    }
  } else if (event === 'activity') handlers.onActivity(text('kind'), text('detail'))
  else if (event === 'text') handlers.onText(text('text'))
  else if (event === 'error') {
    const reader = payload.key_source === 'reader'
    if (payload.offer === 'standard_model' && typeof payload.kind === 'string')
      handlers.onError(chatOfferSentence(payload.kind, payload.key_source), {
        kind: payload.kind,
        ...(reader && { keySource: 'reader' as const }),
      })
    else handlers.onError(chatErrorSentence(payload.kind, payload.key_source) ?? text('detail', GENERIC_CHAT_ERROR))
  }
  else if (event === 'answered_by') {
    if (typeof payload.provider === 'string' && typeof payload.model === 'string') {
      handlers.onAnsweredBy?.({
        provider: payload.provider,
        model: payload.model,
        key_source: text('key_source'),
        fallback_reason: typeof payload.fallback_reason === 'string' ? payload.fallback_reason : null,
      })
    }
  }
  else if (event === 'recommendations') {
    // The reply has already arrived; a frame this client cannot read costs only the rows.
    const items = Array.isArray(payload.items) ? payload.items.filter(isChatRec) : []
    if (items.length > 0) handlers.onRecommendations?.(items)
  }
  // 'done' → stream end, no callback
}

function isChatRec(value: unknown): value is ChatRec {
  if (!value || typeof value !== 'object') return false
  const v = value as Record<string, unknown>
  return (
    typeof v.pitch_id === 'string' &&
    typeof v.work_id === 'string' &&
    typeof v.title === 'string' &&
    Array.isArray(v.authors) &&
    typeof v.state === 'string' &&
    CHAT_REC_STATES.has(v.state)
  )
}
