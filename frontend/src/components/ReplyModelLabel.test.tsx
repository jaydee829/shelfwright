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

  it.each(['key_invalid', 'no_credit', 'rate_limited', 'unavailable'])(
    'says the standard model answered because Claude was not available (%s)',
    (reason) => {
      const text = replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: reason }))
      expect(text).toBe('Standard model: Claude was not available for this reply')
    },
  )

  it.each([
    ['no_key', 'Standard model: Claude is not set up (no key)'],
    ['settings', 'Standard model: Claude is not set up (its settings are incomplete)'],
    ['warm_failed', 'Standard model: Claude is not set up (it could not start)'],
  ])('says Claude is not set up, with the reason %s in plain words', (reason, shown) => {
    expect(replyModelText(by({ provider: 'gemini', model: 'gemini-3.5-flash', fallback_reason: reason }))).toBe(shown)
  })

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
