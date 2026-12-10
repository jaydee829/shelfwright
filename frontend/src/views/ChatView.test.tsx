import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatHandlers, Conversation } from '../api/client'
import { deferred } from '../test/deferred'

vi.mock('../api/client', () => ({
  getCurrentConversation: vi.fn(),
  newConversation: vi.fn(),
  streamChat: vi.fn(),
}))

import { getCurrentConversation, newConversation, streamChat } from '../api/client'
import ChatView from './ChatView'

const bubbles = () => Array.from(document.querySelectorAll('.bubble')).map((b) => `${b.classList[1]}: ${b.textContent}`)
const sendButton = () => screen.getByRole('button', { name: /send/i })
const newChatButton = () => screen.getByRole('button', { name: /new chat/i })
const composer = () => screen.getByPlaceholderText<HTMLInputElement>(/ask the librarian/i)

/** A stream the test drives by hand: it stays open until `finish()`. */
function openStream() {
  const done = deferred<void>()
  let handlers: ChatHandlers | undefined
  vi.mocked(streamChat).mockImplementationOnce((_msg: string, h: ChatHandlers) => {
    handlers = h
    return done.promise
  })
  return {
    text: (chunk: string) => act(() => handlers!.onText(chunk)),
    finish: () => act(async () => done.resolve()),
  }
}

describe('ChatView', () => {
  beforeEach(() => {
    vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: [] })
    vi.mocked(newConversation).mockResolvedValue({ id: 'c2', messages: [] })
  })
  afterEach(() => vi.clearAllMocks())

  it('loads and shows prior messages on resume', async () => {
    vi.mocked(getCurrentConversation).mockResolvedValue({
      id: 'c1',
      messages: [
        { role: 'user', content: 'hi' },
        { role: 'assistant', content: 'hello friend' },
      ],
    })
    render(<ChatView />)
    expect(await screen.findByText('hello friend')).toBeInTheDocument()
  })

  it('sends a message and streams activity then reply', async () => {
    vi.mocked(streamChat).mockImplementation(async (_msg: string, h: ChatHandlers) => {
      h.onActivity('search', 'Explorer is searching')
      h.onText('Try Dune.')
    })
    render(<ChatView />)
    await screen.findByPlaceholderText(/ask the librarian/i)

    await userEvent.type(screen.getByPlaceholderText(/ask the librarian/i), 'recommend a book')
    await userEvent.click(screen.getByRole('button', { name: /send/i }))

    expect(await screen.findByText('recommend a book')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText('Try Dune.')).toBeInTheDocument())
    expect(vi.mocked(streamChat)).toHaveBeenCalledWith('recommend a book', expect.anything())
  })

  it('starts a new chat, clearing the thread', async () => {
    vi.mocked(getCurrentConversation).mockResolvedValue({
      id: 'c1',
      messages: [{ role: 'assistant', content: 'old thread' }],
    })
    render(<ChatView />)
    expect(await screen.findByText('old thread')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /new chat/i }))
    await waitFor(() => expect(screen.queryByText('old thread')).not.toBeInTheDocument())
    expect(vi.mocked(newConversation)).toHaveBeenCalled()
  })

  it('shows a live trail step for a mapped agent, then a collapsed trail after the reply', async () => {
    vi.mocked(streamChat).mockImplementation(async (_msg: string, h: ChatHandlers) => {
      h.onActivity('tool', 'Explorer') // maps to an Explorer phrase (stage)
      h.onText('Try Dune.')
    })
    render(<ChatView />)
    await screen.findByPlaceholderText(/ask the librarian/i)
    await userEvent.type(screen.getByPlaceholderText(/ask the librarian/i), 'recommend a book')
    await userEvent.click(screen.getByRole('button', { name: /send/i }))

    await waitFor(() => expect(screen.getByText('Try Dune.')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: /how i found these/i })).toBeInTheDocument()
  })

  it('hides unmapped tool calls (no trail recorded)', async () => {
    vi.mocked(streamChat).mockImplementation(async (_msg: string, h: ChatHandlers) => {
      h.onActivity('tool', 'search_internal_database') // unmapped -> hidden
      h.onText('Done.')
    })
    render(<ChatView />)
    await screen.findByPlaceholderText(/ask the librarian/i)
    await userEvent.type(screen.getByPlaceholderText(/ask the librarian/i), 'hi')
    await userEvent.click(screen.getByRole('button', { name: /send/i }))

    await waitFor(() => expect(screen.getByText('Done.')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /how i found these/i })).not.toBeInTheDocument()
  })

  it('dedupes consecutive same-stage events into one step (random phrase per call)', async () => {
    vi.mocked(streamChat).mockImplementation(async (_msg: string, h: ChatHandlers) => {
      // Two Explorer events: phrases are random per call, so dedupe must key on the detail,
      // not the phrase text — otherwise these collapse to two steps.
      h.onActivity('tool', 'Explorer')
      h.onActivity('tool', 'Explorer')
      h.onText('Try Dune.')
    })
    render(<ChatView />)
    await screen.findByPlaceholderText(/ask the librarian/i)
    await userEvent.type(screen.getByPlaceholderText(/ask the librarian/i), 'recommend a book')
    await userEvent.click(screen.getByRole('button', { name: /send/i }))

    await waitFor(() => expect(screen.getByText('Try Dune.')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: /how i found these \(1 step\)/i })).toBeInTheDocument()
  })

  it('renders **bold** in assistant replies but leaves snake_case alone', async () => {
    vi.mocked(getCurrentConversation).mockResolvedValue({
      id: 'c1',
      messages: [{ role: 'assistant', content: 'Try **Dune** via search_internal_database.' }],
    })
    render(<ChatView />)
    // bold renders without the asterisks…
    expect(await screen.findByText('Dune')).toBeInTheDocument()
    // …and snake_case stays intact (the _internal_ run is NOT italicised/split)
    expect(screen.getByText(/search_internal_database/)).toBeInTheDocument()
  })

  // #105: the thread has one writer at a time. Each case holds a request open, tries to send
  // through it, then lets it answer late and checks the thread turn by turn.
  describe('request ordering (#105)', () => {
    const HISTORY: Conversation = {
      id: 'c1',
      messages: [
        { role: 'user', content: 'hi' },
        { role: 'assistant', content: 'hello friend' },
      ],
    }

    it('holds a send until the conversation has loaded, then appends it under the history', async () => {
      const history = deferred<Conversation>()
      vi.mocked(getCurrentConversation).mockReturnValueOnce(history.promise)
      render(<ChatView />)

      expect(screen.getByRole('status')).toHaveTextContent(/loading your conversation/i)
      expect(sendButton()).toBeDisabled()
      expect(newChatButton()).toBeDisabled()

      // Drafting is allowed while loading; submitting (Enter) is not, and the draft is kept.
      await userEvent.type(composer(), 'recommend a book{enter}')
      // Enter is already stopped by the disabled Send button; submit the form itself so the guard
      // inside send() is what has to hold.
      fireEvent.submit(composer().form!)
      expect(streamChat).not.toHaveBeenCalled()
      expect(composer()).toHaveValue('recommend a book')
      expect(bubbles()).toEqual([])

      await act(async () => history.resolve(HISTORY))
      expect(screen.queryByRole('status')).not.toBeInTheDocument()
      expect(sendButton()).toBeEnabled()
      expect(composer()).toHaveValue('recommend a book')

      const stream = openStream()
      await userEvent.click(sendButton())
      await stream.text('Try ')
      await stream.text('Dune.')
      await stream.finish()

      expect(streamChat).toHaveBeenCalledTimes(1)
      expect(streamChat).toHaveBeenCalledWith('recommend a book', expect.anything())
      expect(bubbles()).toEqual([
        'user: hi',
        'assistant: hello friend',
        'user: recommend a book',
        'assistant: Try Dune.',
      ])
      expect(composer()).toHaveValue('')
      expect(sendButton()).toBeEnabled()
    })

    it('keeps Send held after a failed load, then recovers through "Try again"', async () => {
      const first = deferred<Conversation>()
      const second = deferred<Conversation>()
      vi.mocked(getCurrentConversation).mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
      render(<ChatView />)

      await act(async () => first.reject(new Error('cold start timed out')))
      expect(screen.getByRole('alert')).toHaveTextContent(/couldn't load your conversation/i)
      expect(screen.queryByRole('status')).not.toBeInTheDocument()
      expect(sendButton()).toBeDisabled()
      expect(newChatButton()).toBeEnabled()

      // The draft survives, but nothing can be sent onto a thread that is not the stored one.
      await userEvent.type(composer(), 'still there?{enter}')
      fireEvent.submit(composer().form!)
      expect(streamChat).not.toHaveBeenCalled()

      await userEvent.click(screen.getByRole('button', { name: /try again/i }))
      expect(getCurrentConversation).toHaveBeenCalledTimes(2)
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(screen.getByRole('status')).toHaveTextContent(/loading your conversation/i)
      // The retry is a writer like the first load: a send may not slip in ahead of its answer.
      fireEvent.submit(composer().form!)
      expect(streamChat).not.toHaveBeenCalled()
      expect(newChatButton()).toBeDisabled()

      await act(async () => second.resolve(HISTORY))
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(bubbles()).toEqual(['user: hi', 'assistant: hello friend'])
      expect(composer()).toHaveValue('still there?')

      const stream = openStream()
      await userEvent.click(sendButton())
      await stream.text('Yes.')
      await stream.finish()
      expect(streamChat).toHaveBeenCalledTimes(1)
      expect(bubbles()).toEqual(['user: hi', 'assistant: hello friend', 'user: still there?', 'assistant: Yes.'])
    })

    it('shows the load error again when the retry fails too', async () => {
      vi.mocked(getCurrentConversation)
        .mockRejectedValueOnce(new Error('down'))
        .mockRejectedValueOnce(new Error('still down'))
      render(<ChatView />)

      await userEvent.click(await screen.findByRole('button', { name: /try again/i }))
      await waitFor(() => expect(getCurrentConversation).toHaveBeenCalledTimes(2))
      expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't load your conversation/i)
      expect(screen.getByRole('button', { name: /try again/i })).toBeEnabled()
      expect(sendButton()).toBeDisabled()
    })

    it('lets "New chat" replace a thread that failed to load', async () => {
      vi.mocked(getCurrentConversation).mockRejectedValueOnce(new Error('down'))
      vi.mocked(newConversation).mockResolvedValueOnce({ id: 'c2', messages: [] })
      render(<ChatView />)
      await screen.findByRole('alert')

      await userEvent.click(newChatButton())
      await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
      expect(getCurrentConversation).toHaveBeenCalledTimes(1)

      const stream = openStream()
      await userEvent.type(composer(), 'fresh start{enter}')
      await stream.text('Hello.')
      await stream.finish()
      expect(bubbles()).toEqual(['user: fresh start', 'assistant: Hello.'])
    })

    it('surfaces a failed "New chat", keeps the thread usable, and succeeds on the second attempt', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce(HISTORY)
      vi.mocked(newConversation)
        .mockRejectedValueOnce(new Error('503'))
        .mockResolvedValueOnce({ id: 'c2', messages: [] })
      render(<ChatView />)
      expect(await screen.findByText('hello friend')).toBeInTheDocument()

      await userEvent.click(newChatButton())
      expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't start a new chat/i)
      expect(bubbles()).toEqual(['user: hi', 'assistant: hello friend'])
      expect(sendButton()).toBeEnabled()
      expect(newChatButton()).toBeEnabled()

      await userEvent.click(newChatButton())
      await waitFor(() => expect(bubbles()).toEqual([]))
      expect(newConversation).toHaveBeenCalledTimes(2)
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(sendButton()).toBeEnabled()
    })

    it('clears a "New chat" error once a message is sent on the existing thread', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce(HISTORY)
      vi.mocked(newConversation).mockRejectedValueOnce(new Error('503'))
      render(<ChatView />)
      await screen.findByText('hello friend')
      await userEvent.click(newChatButton())
      await screen.findByRole('alert')

      const stream = openStream()
      await userEvent.type(composer(), 'carry on{enter}')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      await stream.text('Sure.')
      await stream.finish()
      expect(bubbles()).toEqual(['user: hi', 'assistant: hello friend', 'user: carry on', 'assistant: Sure.'])
    })

    it('holds a send while "New chat" is in flight, so its late answer cannot wipe the turn', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce(HISTORY)
      const fresh = deferred<Conversation>()
      vi.mocked(newConversation).mockReturnValueOnce(fresh.promise)
      render(<ChatView />)
      expect(await screen.findByText('hello friend')).toBeInTheDocument()

      await userEvent.click(newChatButton())
      expect(sendButton()).toBeDisabled()
      expect(newChatButton()).toBeDisabled()
      await userEvent.type(composer(), 'something new{enter}')
      fireEvent.submit(composer().form!)
      fireEvent.click(newChatButton())
      expect(streamChat).not.toHaveBeenCalled()
      expect(newConversation).toHaveBeenCalledTimes(1)

      await act(async () => fresh.resolve({ id: 'c2', messages: [] }))
      expect(bubbles()).toEqual([])
      expect(sendButton()).toBeEnabled()

      const stream = openStream()
      await userEvent.click(sendButton())
      await stream.text('Try Dune.')
      await stream.finish()
      expect(streamChat).toHaveBeenCalledTimes(1)
      expect(bubbles()).toEqual(['user: something new', 'assistant: Try Dune.'])
    })

    it('ends the turn and releases the composer when the stream itself rejects', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce(HISTORY)
      vi.mocked(streamChat).mockRejectedValueOnce(new Error('unexpected'))
      render(<ChatView />)
      expect(await screen.findByText('hello friend')).toBeInTheDocument()

      await userEvent.type(composer(), 'first{enter}')
      await waitFor(() => expect(sendButton()).toBeEnabled())
      expect(newChatButton()).toBeEnabled()
      expect(bubbles()).toEqual([
        'user: hi',
        'assistant: hello friend',
        'user: first',
        'assistant: The Librarian hit a problem. Please try again.',
      ])

      const stream = openStream()
      await userEvent.type(composer(), 'second{enter}')
      await stream.text('Here.')
      await stream.finish()
      expect(bubbles().slice(-2)).toEqual(['user: second', 'assistant: Here.'])
      expect(bubbles()).toHaveLength(6)
    })

    // Held before #105 too. Pinned here because the loading, streaming and "New chat" guards now
    // share one flag, so breaking it for one of them breaks it for all three.
    it('ignores "New chat" and a second send while a reply is streaming', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce(HISTORY)
      render(<ChatView />)
      expect(await screen.findByText('hello friend')).toBeInTheDocument()

      const stream = openStream()
      await userEvent.type(composer(), 'first{enter}')
      await stream.text('Thinking')
      expect(sendButton()).toBeDisabled()
      expect(newChatButton()).toBeDisabled()
      await userEvent.type(composer(), 'second{enter}')
      fireEvent.submit(composer().form!)
      await stream.text(' done.')
      await stream.finish()

      expect(streamChat).toHaveBeenCalledTimes(1)
      expect(newConversation).not.toHaveBeenCalled()
      expect(composer()).toHaveValue('second')
      expect(bubbles()).toEqual([
        'user: hi',
        'assistant: hello friend',
        'user: first',
        'assistant: Thinking done.',
      ])
    })
  })
})
