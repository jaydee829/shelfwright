import type { AnsweredBy } from '../api/client'

// Display names of the Librarian models a Claude route can carry (core/claude_models.py).
// An id missing here is tidied by `tidyModelId`, so a new model shows a readable name, not nothing.
const MODEL_NAMES: Record<string, string> = {
  'claude-haiku-5-5': 'Claude Haiku 5.5',
  'claude-sonnet-5-5': 'Claude Sonnet 5.5',
  'claude-opus-5-5': 'Claude Opus 5.5',
  'claude-sonnet-5': 'Claude Sonnet 5',
  'claude-opus-5': 'Claude Opus 5',
}

// A tidied id longer than this is cut: the label is one quiet line, not a place for a long string.
const MAX_TIDIED = 40

/** "claude-sonnet-4-6" → "Claude Sonnet 4.6"; a trailing date snapshot is dropped. */
function tidyModelId(id: string): string {
  const parts = id.split('-').filter((p) => p && !/^\d{8}$/.test(p))
  const words: string[] = []
  for (const p of parts) {
    const prev = words[words.length - 1]
    if (/^\d+$/.test(p) && prev !== undefined && /\d$/.test(prev)) words[words.length - 1] = `${prev}.${p}`
    else words.push(p.charAt(0).toUpperCase() + p.slice(1))
  }
  const tidied = words.join(' ')
  return tidied.length > MAX_TIDIED ? `${tidied.slice(0, MAX_TIDIED - 1).trimEnd()}…` : tidied
}

// Own keys only: a stored "__proto__" or "toString" must not reach a prototype's member.
const own = (table: Record<string, string>, key: string): string | undefined =>
  Object.hasOwn(table, key) ? table[key] : undefined

export function modelDisplayName(id: string): string {
  return own(MODEL_NAMES, id) ?? (tidyModelId(id) || 'Claude')
}

export function isAnsweredBy(value: unknown): value is AnsweredBy {
  if (!value || typeof value !== 'object') return false
  const v = value as Record<string, unknown>
  return typeof v.provider === 'string' && typeof v.model === 'string'
}

/** The label's words, or null when there is nothing a reader should be shown. Total: whatever a
 *  stored row holds, the answer is a string or null, so one odd row cannot break the thread. */
export function replyModelText(answeredBy: unknown): string | null {
  if (!isAnsweredBy(answeredBy)) return null
  if (answeredBy.provider === 'anthropic') {
    const name = modelDisplayName(answeredBy.model)
    return answeredBy.key_source === 'reader' ? `${name}, your key` : name
  }
  // A Gemini answer is labelled only as the standard model; any other provider, which the server
  // never sends, gets no label rather than a model id. A reason means the reader chose the standard
  // model after Claude stopped (ADR-148); whichever kind it was, the label says the same.
  if (answeredBy.provider !== 'gemini') return null
  const reason = answeredBy.fallback_reason
  if (typeof reason !== 'string' || !reason) return 'Standard model'
  // #192: a stop on reading whose key is on reaches readers who may never have used Claude, so it names no vendor; the
  // daily limit is the reader's own.
  if (reason === 'key_unread') return 'Standard model: your settings could not be checked for this reply'
  if (reason === 'daily_cap') return 'Standard model: your daily limit was reached'
  return 'Standard model: Claude was not available for this reply'
}
