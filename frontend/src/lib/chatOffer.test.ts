import { describe, expect, it } from 'vitest'
import { MAX_CAP } from '../components/ClaudeKeySettings'
import { DAILY_LIMIT_MAX, chatOfferRetries, chatOfferSentence, chatOfferWords } from './chatOffer'

// The block's words for a stop on a reader's own Claude key (#192, slice 5). The list of kinds the server can send is
// pinned from the other side by test/unit/test_chat_offer_words_cover_kinds.py, which reads this table's keys.

const SETTINGS_KEY_HINT =
  "You can fix your key in Settings, which opens in a new tab, and then try again here. Or have Shelfwright's standard model answer instead."
const RETRY_HINT = "You can try again, or have Shelfwright's standard model answer instead."

describe("the block's words on a reader's own key", () => {
  it.each([
    ['key_invalid', 'Claude could not answer this message: Anthropic did not accept your Claude key.'],
    ['key_no_permission', 'Claude could not answer this message: your Claude key is not allowed to do this.'],
    ['no_credit', 'Claude could not answer this message: Anthropic says your Claude key has no credit left.'],
    ['spend_limit', 'Claude could not answer this message: your Claude key has reached its spend limit.'],
  ])('%s: says it is the reader\'s key, and offers Settings, not Try again', (kind, sentence) => {
    expect(chatOfferWords(kind, 'reader')).toEqual({ sentence, hint: SETTINGS_KEY_HINT, action: 'settings' })
  })

  it('the daily limit is "your daily limit", stops until tomorrow as Settings says, and offers Settings', () => {
    const words = chatOfferWords('daily_cap', 'reader')
    expect(words).toEqual({
      sentence: 'Claude did not answer this message: your Claude key has reached your daily limit.',
      hint: "Until tomorrow, each message stops and asks whether Shelfwright's standard model should answer. You can set your daily limit, up to 200, in Settings, which opens in a new tab, and then try again here.",
      action: 'settings',
    })
    // The highest limit the hint names is the one Settings accepts.
    expect(DAILY_LIMIT_MAX).toBe(MAX_CAP)
    // Only a reader's own key has a daily limit: a frame that left out whose key it was still reads the same.
    expect(chatOfferWords('daily_cap')).toEqual(words)
  })

  it('key_unread names no vendor and no key, whoever the reader is, and offers Try again', () => {
    const words = { sentence: 'Shelfwright could not check your settings for this message.', hint: RETRY_HINT, action: 'retry' }
    expect(chatOfferWords('key_unread', 'reader')).toEqual(words)
    expect(chatOfferWords('key_unread')).toEqual(words)
    expect(words.sentence).not.toMatch(/Claude|Anthropic|key/i)
  })

  it('unavailable on the reader\'s key: our side could not use it just now; Try again may meet it working', () => {
    expect(chatOfferWords('unavailable', 'reader')).toEqual({
      sentence: 'Claude could not be started for this message: Shelfwright could not use your key just now.',
      hint: RETRY_HINT,
      action: 'retry',
    })
  })

  it.each(['rate_limited', 'provider_busy', 'provider_error', 'call_ceiling'])(
    '%s is about Anthropic, not whose key: the same words and Try again as on the app\'s key',
    (kind) => {
      expect(chatOfferWords(kind, 'reader')).toEqual(chatOfferWords(kind))
      expect(chatOfferWords(kind, 'reader').action).toBe('retry')
    },
  )

  it('a kind the page does not know: "Claude" only when the frame says the turn was on the reader\'s key', () => {
    expect(chatOfferWords('a_kind_from_the_future', 'reader')).toEqual({
      sentence: 'Claude could not answer this message.',
      hint: RETRY_HINT,
      action: 'retry',
    })
    for (const keySource of [undefined, 'app', 7]) {
      expect(chatOfferWords('a_kind_from_the_future', keySource)).toEqual({
        sentence: 'This message could not be answered just now.',
        hint: RETRY_HINT,
        action: 'retry',
      })
    }
    expect(chatOfferWords(4).sentence).toBe('This message could not be answered just now.')
    expect(chatOfferWords('__proto__', 'reader').sentence).toBe('Claude could not answer this message.')
    expect(chatOfferWords('toString').action).toBe('retry')
  })

  it('never says "partway" or a kind\'s name: nothing was written, and the words are the reader\'s', () => {
    for (const kind of ['key_invalid', 'key_no_permission', 'no_credit', 'spend_limit', 'daily_cap', 'key_unread',
      'unavailable', 'rate_limited', 'provider_busy', 'provider_error', 'call_ceiling']) {
      const { sentence, hint } = chatOfferWords(kind, 'reader')
      expect(`${sentence} ${hint}`).not.toMatch(/partway|_|checked again/)
    }
  })
})

describe("the app's key keeps its words and buttons", () => {
  it.each([
    ['key_invalid', 'Claude could not answer this message: Anthropic did not accept the Claude key.', 'retry'],
    ['no_credit', 'Claude could not answer this message: Anthropic says the Claude key has no credit left.', 'retry'],
    ['unavailable', 'Claude could not be started for this message.', 'none'],
  ])('%s', (kind, sentence, action) => {
    expect(chatOfferWords(kind)).toMatchObject({ sentence, action })
    expect(chatOfferWords(kind, 'app')).toEqual(chatOfferWords(kind))
    expect(chatOfferSentence(kind)).toBe(sentence)
    expect(chatOfferRetries(kind)).toBe(action === 'retry')
  })
})
