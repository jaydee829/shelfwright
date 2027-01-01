import { describe, expect, it } from 'vitest'
import { CAP_CHAT, NOT_WORKING_CHAT, notWorkingSentence, outcomeOf, outcomeSentence } from './claudeKeyWords'

// The table is pure data: this test imports nothing of the API client or the sign-in.

describe('claudeKeyWords', () => {
  it.each([
    ['key_invalid', 'Anthropic no longer accepts this key.'],
    ['key_no_permission', 'Anthropic says this key may not use the Claude API.'],
    ['no_credit', 'Anthropic says this key has no credit left.'],
    ['spend_limit', 'This key has reached the spend limit set for it at Anthropic.'],
    ['a_reason_from_the_future', 'This key is not working.'],
    [null, 'This key is not working.'],
    ['__proto__', 'This key is not working.'],
  ])('says why a key is not working: %s', (reason, sentence) => {
    expect(notWorkingSentence(reason)).toBe(sentence)
  })

  it.each([
    ['malformed', 'This does not look like a Claude API key. Nothing was saved.'],
    ['admin_key', 'This is an Admin key. Create a normal API key. Nothing was saved.'],
    ['key_invalid', 'Anthropic did not accept this key. Nothing was saved.'],
    ['key_no_permission', 'Anthropic says this key may not use the Claude API. Nothing was saved.'],
    ['check_unavailable', 'Anthropic could not check the key just now. Nothing changed. Try again later.'],
    ['store_unavailable', 'Shelfwright cannot store a key right now. Nothing changed. Try again later.'],
    ['too_many_checks', 'Too many key checks for now. Try again in a few minutes.'],
    ['key_changed', 'The key changed while it was being checked. Check it again.'],
    ['no_key', 'No Claude key is saved any more.'],
    ['network', 'Shelfwright could not be reached. Nothing changed. Try again.'],
    ['signed_out', 'Your sign-in has expired. Reload the page and sign in again.'],
    ['unknown', 'Something went wrong. Nothing changed. Try again.'],
    ['toString', 'Something went wrong. Nothing changed. Try again.'],
  ])('has a sentence for %s', (outcome, sentence) => {
    expect(outcomeSentence(outcome)).toBe(sentence)
  })

  it.each([
    [0, undefined, undefined, 'network'],
    [401, undefined, undefined, 'signed_out'],
    [401, 'key_refused', 'key_invalid', 'signed_out'],
    [422, 'key_refused', 'malformed', 'malformed'],
    [422, 'key_refused', 'admin_key', 'admin_key'],
    [422, 'key_refused', 'key_invalid', 'key_invalid'],
    [422, 'key_refused', 'key_no_permission', 'key_no_permission'],
    [422, 'key_refused', 'something_else', 'unknown'],
    [503, 'check_unavailable', undefined, 'check_unavailable'],
    [503, 'store_unavailable', undefined, 'store_unavailable'],
    [429, 'too_many_checks', undefined, 'too_many_checks'],
    [409, 'key_changed', undefined, 'key_changed'],
    [404, 'no_key', undefined, 'no_key'],
    [404, 'not_available', undefined, 'unknown'],
    [500, undefined, undefined, 'unknown'],
    [422, 'hasOwnProperty', undefined, 'unknown'],
  ])('reads status %s code %s reason %s as %s', (status, code, reason, outcome) => {
    expect(outcomeOf(status, code, reason)).toBe(outcome)
  })

  it('says that the chat stops and asks, never that another model answers by itself', () => {
    for (const sentence of [NOT_WORKING_CHAT, CAP_CHAT]) {
      expect(sentence).toMatch(/stops and asks whether Shelfwright’s standard model should answer/)
      expect(sentence).not.toMatch(/standard model answers/)
    }
  })
})
