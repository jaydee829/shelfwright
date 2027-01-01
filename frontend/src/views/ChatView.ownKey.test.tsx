import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router'
import type { AnsweredBy, ChatHandlers, ChatOffer } from '../api/client'
import { chatOfferSentence } from '../lib/chatOffer'
import { deferred } from '../test/deferred'

// The chat's block for a stop on a reader's own Claude key (#192, slice 5): "Open Settings" (a new tab) before "Try again"
// where only the reader can mend it, the press on the standard model, and the label of a reply on the reader's key.
// The app key's block has its tests in ChatView.test.tsx.

vi.mock('../api/client', () => ({
  getCurrentConversation: vi.fn(),
  newConversation: vi.fn(),
  streamChat: vi.fn(),
  saveToReadByPitch: vi.fn(),
  dismissPitch: vi.fn(),
  undismissPitch: vi.fn(),
  removeToRead: vi.fn(),
  ApiError: class ApiError extends Error {},
}))

import { getCurrentConversation, newConversation, streamChat } from '../api/client'
import ChatView from './ChatView'

const bubbles = () => Array.from(document.querySelectorAll('.bubble')).map((b) => `${b.classList[1]}: ${b.textContent}`)
const sendButton = () => screen.getByRole('button', { name: /send/i })
const composer = () => screen.getByPlaceholderText<HTMLInputElement>(/ask the librarian/i)
const standard = () => screen.getByRole('button', { name: 'Answer with the standard model' })
const openSettings = () => screen.getByRole('link', { name: /^Open Settings/ })
const tryAgain = () => screen.getByRole('button', { name: 'Try again' })
const offerBlock = () => document.querySelector('.chat-offer') as HTMLElement | null

function openStream() {
  const done = deferred<void>()
  let handlers: ChatHandlers | undefined
  vi.mocked(streamChat).mockImplementationOnce((_msg: string, h: ChatHandlers) => {
    handlers = h
    return done.promise
  })
  return {
    text: (chunk: string) => act(() => handlers!.onText(chunk)),
    answeredBy: (who: AnsweredBy) => act(() => handlers!.onAnsweredBy?.(who)),
    error: (detail: string, offer?: ChatOffer) => act(() => handlers!.onError(detail, offer)),
    standardModel: () => handlers!.standardModel,
    finish: () => act(async () => done.resolve()),
  }
}

function renderChat() {
  render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route path="/" element={<ChatView />} />
        <Route path="/settings/claude-key" element={<p>the key section of Settings</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

/** The reader's message stopped on their own key, with the sentence the client makes of the frame. */
async function stoppedOnReaderKey(kind: string) {
  renderChat()
  await waitFor(() => expect(sendButton()).toBeEnabled())
  const turn = openStream()
  await userEvent.type(composer(), 'something gentle{enter}')
  await turn.error(chatOfferSentence(kind, 'reader'), { kind, keySource: 'reader' })
  await turn.finish()
}

describe("ChatView: a stop on the reader's own key", () => {
  beforeEach(() => {
    vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: [] })
    vi.mocked(newConversation).mockResolvedValue({ id: 'c2', messages: [] })
  })
  afterEach(() => vi.clearAllMocks())

  it.each([
    ['key_invalid', 'Anthropic did not accept your Claude key.', 'You can fix your key in Settings, which opens in a new tab, and then try again here.'],
    ['key_no_permission', 'your Claude key is not allowed to do this.', 'You can fix your key in Settings, which opens in a new tab, and then try again here.'],
    ['no_credit', 'Anthropic says your Claude key has no credit left.', 'You can fix your key in Settings, which opens in a new tab, and then try again here.'],
    ['spend_limit', 'your Claude key has reached its spend limit.', 'You can fix your key in Settings, which opens in a new tab, and then try again here.'],
    ['daily_cap', 'your Claude key has reached your daily limit.', 'You can set your daily limit, up to 200, in Settings, which opens in a new tab, and then try again here.'],
  ])('%s: the sentence, then Open Settings (a new tab), Try again and the standard model', async (kind, words, hint) => {
    await stoppedOnReaderKey(kind)
    expect(screen.getByRole('alert')).toHaveTextContent(words)
    expect(screen.getByRole('alert')).toHaveTextContent(hint)
    expect(bubbles()).toEqual(['user: something gentle'])
    expect(openSettings()).toHaveAttribute('href', '/settings/claude-key')
    expect(openSettings()).toHaveAttribute('target', '_blank')
    expect(openSettings()).toHaveAttribute('rel', 'noopener noreferrer')
    expect(openSettings()).toHaveTextContent(/^Open Settings \(opens in a new tab\)$/)
    const controls = Array.from(offerBlock()!.querySelectorAll('.chat-offer__actions > *'))
    expect(controls).toEqual([openSettings(), tryAgain(), standard()])
    expect(document.activeElement).toBe(composer()) // the block does not take the focus when it appears
  })

  it('"Open Settings" opens the key section in a new tab: the chat keeps the message and its block, and sends nothing', async () => {
    await stoppedOnReaderKey('no_credit')
    const block = offerBlock()
    await userEvent.click(openSettings())
    // This tab stays on the chat (the key section opens in another), so nothing the message needs was unmounted.
    expect(screen.queryByText('the key section of Settings')).toBeNull()
    expect(offerBlock()).toBe(block)
    expect(bubbles()).toEqual(['user: something gentle'])
    expect(vi.mocked(streamChat)).toHaveBeenCalledTimes(1) // the first send only
  })

  it.each(['no_credit', 'daily_cap'])(
    'after %s, Try again sends the same message once on the normal route (the mended key or raised limit answers)',
    async (kind) => {
      await stoppedOnReaderKey(kind)
      const again = openStream()
      act(() => {
        fireEvent.click(tryAgain())
        fireEvent.click(tryAgain())
      })
      expect(vi.mocked(streamChat)).toHaveBeenCalledTimes(2) // the first send, and one press
      expect(vi.mocked(streamChat)).toHaveBeenLastCalledWith('something gentle', expect.anything())
      expect(again.standardModel()).toBeUndefined()
      expect(tryAgain()).toBeDisabled()
      expect(openSettings()).toHaveAttribute('aria-disabled', 'true')
      await again.text('Try Piranesi.')
      await again.answeredBy({ provider: 'anthropic', model: 'claude-sonnet-5-5', key_source: 'reader', fallback_reason: null })
      await again.finish()
      expect(offerBlock()).toBeNull()
      expect(bubbles()).toEqual(['user: something gentle', 'assistant: Try Piranesi.'])
      expect(screen.getByText('Claude Sonnet 5.5, your key')).toHaveClass('reply-label')
    },
  )

  it.each([
    ['key_unread', 'Shelfwright could not check your settings for this message.'],
    ['unavailable', 'Claude could not be started for this message: Shelfwright could not use your key just now.'],
    ['provider_busy', 'Claude could not answer this message: Anthropic is busy right now.'],
  ])('%s: nothing to mend in Settings, so "Try again" and the standard model', async (kind, sentence) => {
    await stoppedOnReaderKey(kind)
    expect(screen.getByRole('alert')).toHaveTextContent(sentence)
    expect(screen.queryByRole('link', { name: /Open Settings/ })).toBeNull()
    expect(within(offerBlock()!).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'Try again',
      'Answer with the standard model',
    ])
  })

  it('after the daily limit, the press sends that one message once, with the kind as the reason, and holds the block', async () => {
    await stoppedOnReaderKey('daily_cap')
    const chosen = openStream()
    act(() => {
      fireEvent.click(standard())
      fireEvent.click(standard())
    })
    expect(vi.mocked(streamChat)).toHaveBeenCalledTimes(2) // the first send, and one press
    expect(vi.mocked(streamChat)).toHaveBeenLastCalledWith('something gentle', expect.anything())
    expect(chosen.standardModel()).toEqual({ reason: 'daily_cap' })
    // While the standard model answers, the block is held: the link as the buttons.
    expect(standard()).toBeDisabled()
    expect(openSettings()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(openSettings())
    expect(screen.queryByText('the key section of Settings')).toBeNull()
    expect(sendButton()).toBeDisabled()
    await chosen.text('Try The Lamplighter of Vell.')
    await chosen.answeredBy({ provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'daily_cap' })
    await chosen.finish()
    expect(offerBlock()).toBeNull()
    expect(bubbles()).toEqual(['user: something gentle', 'assistant: Try The Lamplighter of Vell.'])
    expect(screen.getByText('Standard model: your daily limit was reached')).toHaveClass('reply-label')
  })

  it('a press that stops again puts the focus back on "Open Settings"', async () => {
    await stoppedOnReaderKey('spend_limit')
    const chosen = openStream()
    await userEvent.click(standard())
    await chosen.error(chatOfferSentence('spend_limit', 'reader'), { kind: 'spend_limit', keySource: 'reader' })
    await chosen.finish()
    expect(document.activeElement).toBe(openSettings())
  })

  it('a new message instead keeps the stopped sentence in the thread, in the reader-key words', async () => {
    await stoppedOnReaderKey('daily_cap')
    const next = openStream()
    await userEvent.type(composer(), 'never mind{enter}')
    expect(offerBlock()).toBeNull()
    expect(next.standardModel()).toBeUndefined()
    await next.finish()
    expect(bubbles().slice(0, 2)).toEqual([
      'user: something gentle',
      'assistant: Claude did not answer this message: your Claude key has reached your daily limit.',
    ])
  })

  it('a reply on the reader\'s key says so under it, with the model that answered', async () => {
    renderChat()
    await waitFor(() => expect(sendButton()).toBeEnabled())
    const turn = openStream()
    await userEvent.type(composer(), 'hi{enter}')
    await turn.text('Try Piranesi.')
    await turn.answeredBy({ provider: 'anthropic', model: 'claude-sonnet-5-5', key_source: 'reader', fallback_reason: null })
    await turn.finish()
    expect(screen.getByText('Claude Sonnet 5.5, your key')).toHaveClass('reply-label')
  })
})
