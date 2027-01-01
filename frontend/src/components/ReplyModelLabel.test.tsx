import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { AnsweredBy } from '../api/client'
import { modelDisplayName, replyModelText } from '../lib/replyModel'
import ReplyModelLabel from './ReplyModelLabel'

const by = (over: Partial<AnsweredBy>): AnsweredBy => ({
  provider: 'anthropic', model: 'claude-haiku-5-5', key_source: 'app', fallback_reason: null, ...over,
})

describe('ReplyModelLabel', () => {
  it.each([
    ['Economy', 'claude-haiku-5-5', 'Claude Haiku 5.5'],
    ['Balanced', 'claude-sonnet-5-5', 'Claude Sonnet 5.5'],
    ['Best', 'claude-opus-5-5', 'Claude Opus 5.5'],
  ])("names the %s preset's Librarian model in plain words", (_preset, model, shown) => {
    render(<ReplyModelLabel answeredBy={by({ model })} />)
    expect(screen.getByText(shown)).toBeInTheDocument()
  })

  it("says so when the reader's own key paid (#192 will send it)", () => {
    expect(replyModelText(by({ model: 'claude-sonnet-5-5', key_source: 'reader' }))).toBe('Claude Sonnet 5.5, your key')
  })

  it.each(['key_invalid', 'no_credit', 'rate_limited', 'provider_busy', 'unavailable', 'call_ceiling', 'unknown'])(
    'says the standard model answered because Claude was not available (%s)',
    (reason) => {
      const text = replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: reason }))
      expect(text).toBe('Standard model: Claude was not available for this reply')
    },
  )

  // #192: the two stops at routing. key_unread reaches readers who may never have used Claude: no vendor, no key.
  it.each([
    ['key_unread', 'Standard model: your settings could not be checked for this reply'],
    ['daily_cap', 'Standard model: your daily limit was reached'],
  ])('after a press on a %s stop, says why without naming Claude where it need not', (reason, words) => {
    for (const key_source of ['app', 'reader']) {
      expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', key_source, fallback_reason: reason }))).toBe(words)
    }
    expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: 'key_unread' }))).not.toMatch(
      /Claude|Anthropic|key/,
    )
  })

  it("keeps an app-key reason's words byte for byte", () => {
    expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'spend_limit' }))).toBe(
      'Standard model: Claude was not available for this reply',
    )
  })

  it.each(['no_key', 'settings', 'warm_failed'])(
    'reads an old routing word (%s), which the server no longer stores (ADR-148), as Claude not being available',
    (reason) => {
      expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: reason }))).toBe(
        'Standard model: Claude was not available for this reply',
      )
    },
  )

  it('never shows a reason code, a key source or a Gemini model id', () => {
    const shapes = [
      by({ key_source: 'reader' }),
      by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: 'spend_limit' }),
      by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: 'warm_failed' }),
      by({ provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'reader', fallback_reason: 'a_new_reason' }),
    ]
    for (const a of shapes) {
      const text = replyModelText(a)!
      expect(text).not.toMatch(/_|\bapp\b|reader|gemini/i)
    }
  })

  it('tidies a model id it does not know rather than hide the label', () => {
    expect(modelDisplayName('claude-sonnet-4-6')).toBe('Claude Sonnet 4.6')
    expect(modelDisplayName('claude-opus-6-20270301')).toBe('Claude Opus 6')
    expect(modelDisplayName('claude-opus-5')).toBe('Claude Opus 5')
    expect(modelDisplayName('')).toBe('Claude')
  })

  it.each(['__proto__', 'constructor', 'toString', 'hasOwnProperty'])(
    'a stored model of %s is a plain name, never a member of a prototype',
    (model) => {
      for (const key_source of ['app', 'reader']) {
        const text = replyModelText(by({ model, key_source }))
        expect(typeof text).toBe('string')
        expect(text).not.toMatch(/function|native code|\[object/)
        render(<ReplyModelLabel answeredBy={by({ model, key_source })} />)
      }
    },
  )

  it.each(['__proto__', 'constructor', 'toString'])('a fallback reason of %s reads as Claude not being available', (reason) => {
    expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: reason }))).toBe(
      'Standard model: Claude was not available for this reply',
    )
  })

  it.each([
    ['a model that is not text', { provider: 'anthropic', model: 7, key_source: 'app', fallback_reason: null }],
    ['a reason that is not text', { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: { a: 1 } }],
    ['null', null],
    ['a string', 'anthropic'],
  ])('is total: %s gives a string or nothing', (_label, shape) => {
    const text = replyModelText(shape)
    expect(text === null || typeof text === 'string').toBe(true)
    render(<ReplyModelLabel answeredBy={shape as unknown as AnsweredBy} />)
  })

  it('shows no model id for a provider it does not know, and only "Standard model" for Gemini without a reason', () => {
    expect(replyModelText(by({ provider: 'google', model: 'gemini-3.5-flash' }))).toBeNull()
    expect(replyModelText(by({ provider: 'openai', model: 'some-model-2' }))).toBeNull()
    expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: null }))).toBe('Standard model')
  })

  it('cuts a long unknown id so the label stays one short line', () => {
    const text = modelDisplayName(`claude-${'x'.repeat(80)}`)
    expect(text.length).toBeLessThanOrEqual(40)
    expect(text.endsWith('…')).toBe(true)
  })

  it('renders nothing for a shape it cannot read', () => {
    const { container } = render(<ReplyModelLabel answeredBy={{ model: 'claude-haiku-5-5' } as unknown as AnsweredBy} />)
    expect(container).toBeEmptyDOMElement()
    const { container: none } = render(<ReplyModelLabel answeredBy={undefined} />)
    expect(none).toBeEmptyDOMElement()
  })

  it('is a line of text, with no colour-only meaning and nothing to press', () => {
    render(<ReplyModelLabel answeredBy={by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: 'no_credit' })} />)
    const label = screen.getByText('Standard model: Claude was not available for this reply')
    expect(label.tagName).toBe('P')
    expect(label).toHaveClass('reply-label')
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.queryByRole('link')).toBeNull()
  })
})
