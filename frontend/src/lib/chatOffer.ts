// The offered kinds' sentences and buttons (#190, ADR-148), as pure data: importing this module loads
// nothing else, so a view and its tests can read the table without the API client (or its sign-in).

// What failed, when Claude stopped before any tool ran and the reader is offered the standard model
// (ADR-148), and whether "Try again" is worth offering beside it. Nothing was written, so these do not
// say "partway". `unavailable` is a route that could not be set up (no key, a setting it refuses, a
// failed load): it stays so until a redeploy, so trying again cannot help. "The Claude key" is the
// app's today and may be the reader's own with #192: the words fit both.
const CLAUDE_COULD_NOT = 'Claude could not answer this message:'
const CHAT_OFFERS: Record<string, { sentence: string; retry: boolean }> = {
  key_invalid: { sentence: `${CLAUDE_COULD_NOT} Anthropic did not accept the Claude key.`, retry: true },
  key_no_permission: { sentence: `${CLAUDE_COULD_NOT} the Claude key is not allowed to do this.`, retry: true },
  no_credit: { sentence: `${CLAUDE_COULD_NOT} Anthropic says the Claude key has no credit left.`, retry: true },
  spend_limit: { sentence: `${CLAUDE_COULD_NOT} the Claude key has reached its spend limit.`, retry: true },
  rate_limited: { sentence: `${CLAUDE_COULD_NOT} it is getting too many requests right now.`, retry: true },
  provider_busy: { sentence: `${CLAUDE_COULD_NOT} Anthropic is busy right now.`, retry: true },
  provider_error: { sentence: `${CLAUDE_COULD_NOT} something went wrong on Anthropic's side.`, retry: true },
  unavailable: { sentence: 'Claude could not be started for this message.', retry: false },
  call_ceiling: { sentence: 'Claude took too long to answer this message.', retry: true },
}
const CHAT_OFFER_GENERIC = { sentence: 'Claude could not answer this message.', retry: true }

const offerOf = (kind: unknown) =>
  typeof kind === 'string' && Object.hasOwn(CHAT_OFFERS, kind) ? CHAT_OFFERS[kind] : CHAT_OFFER_GENERIC

/** The sentence for a failure that offers the standard model: what failed, by kind. */
export function chatOfferSentence(kind: unknown): string {
  return offerOf(kind).sentence
}

/** Whether "Try again" is offered beside the standard model for this kind: not when Claude is not
 *  set up, which a second try cannot change. */
export function chatOfferRetries(kind: unknown): boolean {
  return offerOf(kind).retry
}
