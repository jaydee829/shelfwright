// The offered kinds' sentences and buttons (#190, ADR-148; a reader's own key: #192, slice 5), as pure data:
// importing this module loads nothing else, so a view and its tests can read the table without the API client (or
// its sign-in).

/** What the block offers beside "Answer with the standard model", which every stop offers (the owner's rule: no model
 *  other than the reader's answers without the reader's press for that message). `retry`: "Try again", for a failure
 *  a second try may not meet. `settings`: "Open Settings" (in a new tab, so the waiting message stays on screen) and
 *  then "Try again", for what only the reader can mend; a try before they do stops again at routing, before the key is
 *  opened, so nothing reaches Anthropic. `none`: nothing else, for a route that is not set up, which a second try cannot change. */
export type OfferAction = 'retry' | 'settings' | 'none'

export interface OfferWords {
  /** What happened. */
  sentence: string
  /** What the reader can do, under it. */
  hint: string
  action: OfferAction
}

const HINT_RETRY = "You can try again, or have Shelfwright's standard model answer instead."
const HINT_NONE = "Claude is not set up right now. Shelfwright's standard model can answer instead."

// The app's key (stage 4's allow-listed route) and any turn whose key is not said to be the reader's. What failed,
// when Claude stopped before any tool ran: nothing was written, so these do not say "partway". `unavailable` is a route
// that could not be set up (no key, a setting it refuses, a failed load): it stays so until a redeploy.
const CLAUDE_COULD_NOT = 'Claude could not answer this message:'
const retry = (sentence: string): OfferWords => ({ sentence, hint: HINT_RETRY, action: 'retry' })
const APP_OFFERS: Record<string, OfferWords> = {
  key_invalid: retry(`${CLAUDE_COULD_NOT} Anthropic did not accept the Claude key.`),
  key_no_permission: retry(`${CLAUDE_COULD_NOT} the Claude key is not allowed to do this.`),
  no_credit: retry(`${CLAUDE_COULD_NOT} Anthropic says the Claude key has no credit left.`),
  spend_limit: retry(`${CLAUDE_COULD_NOT} the Claude key has reached its spend limit.`),
  rate_limited: retry(`${CLAUDE_COULD_NOT} it is getting too many requests right now.`),
  provider_busy: retry(`${CLAUDE_COULD_NOT} Anthropic is busy right now.`),
  provider_error: retry(`${CLAUDE_COULD_NOT} something went wrong on Anthropic's side.`),
  unavailable: { sentence: 'Claude could not be started for this message.', hint: HINT_NONE, action: 'none' },
  call_ceiling: retry('Claude took too long to answer this message.'),
}
const GENERIC = retry('Claude could not answer this message.')

// A turn on the reader's own key (the error frame's `key_source: "reader"`). Only what differs from the app's table is
// here; Anthropic's own troubles (rate_limited, provider_busy, provider_error, call_ceiling) are not about whose key,
// and keep their words. The four findings about the key, at routing (a key marked not working) or before any tool, and
// the daily limit offer Settings. `unavailable` is our side failing to use the key just now (the count, the preset, a
// setting the route refuses, a failed load, the key store): a second try may meet it working.
const SETTINGS_KEY_HINT =
  "You can fix your key in Settings, which opens in a new tab, and then try again here. Or have Shelfwright's standard model answer instead."
/** The highest daily limit Settings accepts (its `MAX_CAP`; a test pins that the two agree). */
export const DAILY_LIMIT_MAX = 200
const settings = (sentence: string, hint = SETTINGS_KEY_HINT): OfferWords => ({ sentence, hint, action: 'settings' })
const READER_OFFERS: Record<string, OfferWords> = {
  key_invalid: settings(`${CLAUDE_COULD_NOT} Anthropic did not accept your Claude key.`),
  key_no_permission: settings(`${CLAUDE_COULD_NOT} your Claude key is not allowed to do this.`),
  no_credit: settings(`${CLAUDE_COULD_NOT} Anthropic says your Claude key has no credit left.`),
  spend_limit: settings(`${CLAUDE_COULD_NOT} your Claude key has reached its spend limit.`),
  // The reader's own cap, or Shelfwright's bound of 200, which no cap exceeds: either way the reader's daily limit.
  daily_cap: settings(
    'Claude did not answer this message: your Claude key has reached your daily limit.',
    `Until tomorrow, each message stops and asks whether Shelfwright's standard model should answer. You can set your daily limit, up to ${DAILY_LIMIT_MAX}, in Settings, which opens in a new tab, and then try again here.`,
  ),
  unavailable: retry('Claude could not be started for this message: Shelfwright could not use your key just now.'),
}

// While the feature is on, a fault reading whose key is on stops EVERY reader's message, readers who have never used
// Claude among them (routing's `key_unread`, sent with `key_source: "reader"` whoever it is). So it names no vendor and
// claims nothing about a key the reader may not have, and there is nothing to mend in Settings.
const KEY_UNREAD = retry('Shelfwright could not check your settings for this message.')
// A kind this page does not know, on a frame that does not say the turn was on a reader's key: it may not have been a
// Claude turn at all, so the sentence names no vendor.
const UNKNOWN = retry('This message could not be answered just now.')

const own = (table: Record<string, OfferWords>, kind: string): OfferWords | undefined =>
  Object.hasOwn(table, kind) ? table[kind] : undefined

/** The block's words and buttons for a stop that offers the standard model: by kind, and by whose key it was. A kind
 *  this page does not know gets a plain sentence with "Try again" beside the standard model; it says "Claude" only
 *  when the frame says the turn was on the reader's own Claude key. */
export function chatOfferWords(kind: unknown, keySource?: unknown): OfferWords {
  const reader = keySource === 'reader'
  if (typeof kind !== 'string') return reader ? GENERIC : UNKNOWN
  if (kind === 'key_unread') return KEY_UNREAD
  // The reader's daily limit holds even on a frame that left out `key_source`: only a reader's own key has one.
  if (kind === 'daily_cap') return READER_OFFERS.daily_cap
  return (reader ? own(READER_OFFERS, kind) : undefined) ?? own(APP_OFFERS, kind) ?? (reader ? GENERIC : UNKNOWN)
}

/** The sentence for a failure that offers the standard model: what failed, by kind and whose key. */
export function chatOfferSentence(kind: unknown, keySource?: unknown): string {
  return chatOfferWords(kind, keySource).sentence
}

/** Whether "Try again" is offered beside the standard model for this kind on the app's key: not when Claude is not
 *  set up, which a second try cannot change. */
export function chatOfferRetries(kind: unknown): boolean {
  return chatOfferWords(kind).action === 'retry'
}
