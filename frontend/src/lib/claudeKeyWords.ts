// What the "Your own Claude key" section says for each answer of the key routes (#192, slice 4), as pure data:
// importing this module loads nothing else, so a view and its tests can read the table without the API client.
//
// Every sentence says only what the server does (ADR-149, ADR-150 and the owner's decisions of 31 Dec 2026): a
// refused key is never saved; a check Anthropic could not answer changes nothing; a key that is not working is never
// deleted by Shelfwright; and, from the chat (slice 3), a message sent while the key is not working or past the
// reader's daily limit stops and asks whether Shelfwright's standard model should answer.

/** Why a saved key is marked "not working" (`status_reason` from the server), in the reader's words. */
const NOT_WORKING: Record<string, string> = {
  key_invalid: 'Anthropic no longer accepts this key.',
  key_no_permission: 'Anthropic says this key may not use the Claude API.',
  no_credit: 'Anthropic says this key has no credit left.',
  spend_limit: 'This key has reached the spend limit set for it at Anthropic.',
}
const NOT_WORKING_GENERIC = 'This key is not working.'

/** What an answer of the key routes means to the reader. A refused key: the reason, then "Nothing was saved." */
const OUTCOMES: Record<string, string> = {
  // PUT refusals (`key_refused`, by reason); nothing is saved.
  malformed: 'This does not look like a Claude API key. Nothing was saved.',
  admin_key: 'This is an Admin key. Create a normal API key. Nothing was saved.',
  key_invalid: 'Anthropic did not accept this key. Nothing was saved.',
  key_no_permission: 'Anthropic says this key may not use the Claude API. Nothing was saved.',
  // Failures that change nothing stored.
  check_unavailable: 'Anthropic could not check the key just now. Nothing changed. Try again later.',
  store_unavailable: 'Shelfwright cannot store a key right now. Nothing changed. Try again later.',
  too_many_checks: 'Too many key checks for now. Try again in a few minutes.',
  key_changed: 'The key changed while it was being checked. Check it again.',
  no_key: 'No Claude key is saved any more.',
  cap_out_of_range: 'The daily limit must be a whole number from 1 to 200.',
  preset_not_offered: 'That model choice is not offered yet.',
  invalid_request: 'That could not be saved. Nothing changed.',
  network: 'Shelfwright could not be reached. Nothing changed. Try again.',
  signed_out: 'Your sign-in has expired. Reload the page and sign in again.',
}
const OUTCOME_GENERIC = 'Something went wrong. Nothing changed. Try again.'

const own = (table: Record<string, string>, key: unknown): string | undefined =>
  typeof key === 'string' && Object.hasOwn(table, key) ? table[key] : undefined

/** Why a saved key is not working, for the reason the server stored (any other reason gets a plain sentence). */
export function notWorkingSentence(reason: unknown): string {
  return own(NOT_WORKING, reason) ?? NOT_WORKING_GENERIC
}

/** The sentence for an outcome word (a refusal's reason, an error code, `network`, `signed_out`). */
export function outcomeSentence(outcome: unknown): string {
  return own(OUTCOMES, outcome) ?? OUTCOME_GENERIC
}

/** The outcome word for a failed request: the server's `reason` for a refused key, its `code` for anything else,
 *  `signed_out` for a 401, `network` when no answer came. Only words the table knows are passed on. */
export function outcomeOf(status: number, code: unknown, reason: unknown): string {
  if (status === 0) return 'network'
  if (status === 401) return 'signed_out'
  if (code === 'key_refused' && own(OUTCOMES, reason)) return reason as string
  return own(OUTCOMES, code) ? (code as string) : 'unknown'
}

/** The saved-and-working line. */
export const WORKING_SENTENCE = 'Your key is saved and working.'

/** What the chat does while the key is not working (the owner's decision 2 of 31 Dec 2026). */
export const NOT_WORKING_CHAT =
  'Until it works again, each message stops and asks whether Shelfwright’s standard model should answer.'

/** What happens past the reader's daily limit (the owner's decision 2 of 31 Dec 2026). */
export const CAP_CHAT =
  'replies a day on your key. After that, each message stops and asks whether Shelfwright’s standard model should answer, until tomorrow.'
