import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnsweredBy, ChatHandlers, ChatMessage, ChatOffer, Conversation } from '../api/client'
import { deferred } from '../test/deferred'

vi.mock('../api/client', async (importOriginal) => ({
  // which kinds offer "Try again" is the client's own table (#190): the real one, not a copy
  chatOfferRetries: (await importOriginal<typeof import('../api/client')>()).chatOfferRetries,
  getCurrentConversation: vi.fn(),
  newConversation: vi.fn(),
  streamChat: vi.fn(),
  // the book rows under a reply (#163)
  saveToReadByPitch: vi.fn(),
  dismissPitch: vi.fn(),
  undismissPitch: vi.fn(),
  removeToRead: vi.fn(),
  ApiError: class ApiError extends Error {},
}))

import {
  dismissPitch,
  getCurrentConversation,
  newConversation,
  saveToReadByPitch,
  streamChat,
  type ChatRec,
  type SavedToReadEntry,
} from '../api/client'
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
    /** What the view passed for this turn (the conversation it continues, #264). */
    sentFor: () => handlers!.conversationId ?? null,
    conversation: (id: string, startedNew: boolean, moved?: { messages?: ChatMessage[] }) =>
      act(() => handlers!.onConversation?.({ id, startedNew, moved: moved !== undefined, messages: moved?.messages })),
    text: (chunk: string) => act(() => handlers!.onText(chunk)),
    books: (items: ChatRec[]) => act(() => handlers!.onRecommendations?.(items)),
    answeredBy: (who: AnsweredBy) => act(() => handlers!.onAnsweredBy?.(who)),
    activity: (kind: string, detail: string) => act(() => handlers!.onActivity(kind, detail)),
    error: (detail: string, offer?: ChatOffer) => act(() => handlers!.onError(detail, offer)),
    /** What the view asked of the server for this turn (#190): the standard model, and why. */
    standardModel: () => handlers!.standardModel,
    finish: () => act(async () => done.resolve()),
  }
}

const rec = (over: Partial<ChatRec> = {}): ChatRec => ({
  pitch_id: 'p1', work_id: 'w1', title: 'Piranesi', authors: ['Susanna Clarke'], state: 'none', entry_id: null, ...over,
})
const bookGroups = () => screen.queryAllByRole('group', { name: 'Books in this reply' })
const titlesIn = (group: HTMLElement) =>
  Array.from(group.querySelectorAll('.book-row__title')).map((t) => t.textContent)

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

  describe('New chat sits in the message bar', () => {
    it('is inside the message form, is not its submit control, and tabs New chat, text box, Send', async () => {
      render(<ChatView />)
      const box = await screen.findByPlaceholderText(/ask the librarian/i)
      const form = box.closest('form')!
      expect(form).toContainElement(newChatButton())
      expect(newChatButton()).toHaveAttribute('type', 'button')
      expect(sendButton()).toHaveAttribute('type', 'submit')
      await userEvent.type(box, 'x')
      await userEvent.tab({ shift: true })
      expect(newChatButton()).toHaveFocus()
      await userEvent.tab()
      expect(box).toHaveFocus()
      await userEvent.tab()
      expect(sendButton()).toHaveFocus()
    })

    it('Enter in the text box sends the message and does not start a new chat', async () => {
      vi.mocked(streamChat).mockImplementation(async (_m: string, h: ChatHandlers) => h.onText('ok'))
      render(<ChatView />)
      await userEvent.type(await screen.findByPlaceholderText(/ask the librarian/i), 'hello{Enter}')
      await waitFor(() => expect(vi.mocked(streamChat)).toHaveBeenCalledWith('hello', expect.anything()))
      expect(vi.mocked(newConversation)).not.toHaveBeenCalled()
    })

    it('disables New chat and Send while a reply streams', async () => {
      const stream = openStream()
      render(<ChatView />)
      await userEvent.type(await screen.findByPlaceholderText(/ask the librarian/i), 'hi{Enter}')
      await waitFor(() => expect(newChatButton()).toBeDisabled())
      expect(sendButton()).toBeDisabled()
      await stream.finish()
      await waitFor(() => expect(newChatButton()).toBeEnabled())
    })

    it('shows an alert in the message bar when starting a new chat fails', async () => {
      vi.mocked(newConversation).mockRejectedValueOnce(new Error('503'))
      render(<ChatView />)
      const box = await screen.findByPlaceholderText(/ask the librarian/i)
      await userEvent.click(newChatButton())
      const alert = await screen.findByRole('alert')
      expect(alert).toHaveTextContent("Couldn't start a new chat")
      expect(box.closest('form')).toContainElement(alert)
    })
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

  describe('book rows under a reply (#163)', () => {
    it('renders the rows of a loaded conversation under the reply that presented them', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce({
        id: 'c1',
        messages: [
          { role: 'user', content: 'something quiet' },
          { role: 'assistant', content: 'Two for you.', recommendations: [rec(), rec({ pitch_id: 'p2', title: 'Babel', state: 'saved', entry_id: 'e2' })] },
          { role: 'user', content: 'thanks' },
          { role: 'assistant', content: 'Any time.' },
        ],
      })
      render(<ChatView />)
      expect(await screen.findByText('Two for you.')).toBeInTheDocument()

      const groups = bookGroups()
      expect(groups).toHaveLength(1)
      expect(titlesIn(groups[0])).toEqual(['Piranesi', 'Babel'])
      // under ITS reply: same message row as the bubble, after it
      const messageRow = screen.getByText('Two for you.').closest('.msg-row')!
      expect(messageRow).toContainElement(groups[0])
      expect(messageRow.lastElementChild).toBe(groups[0])
      expect(screen.getByText('Any time.').closest('.msg-row')!.querySelector('.chat-books')).toBeNull()
      expect(screen.getByText('On your list')).toBeInTheDocument()
    })

    it('shows the rows when the stream delivers them, and keeps them when the turn finishes', async () => {
      render(<ChatView />)
      await screen.findByPlaceholderText(/ask the librarian/i)
      const stream = openStream()
      await userEvent.type(composer(), 'recommend{enter}')

      await stream.text('Try this.')
      expect(bookGroups()).toHaveLength(0)
      await stream.books([rec()])
      expect(titlesIn(bookGroups()[0])).toEqual(['Piranesi'])
      await stream.finish()

      expect(titlesIn(bookGroups()[0])).toEqual(['Piranesi'])
      expect(screen.getByText('Try this.').closest('.msg-row')).toContainElement(bookGroups()[0])
      expect(bubbles()).toEqual(['user: recommend', 'assistant: Try this.'])
    })

    it('renders no container for a turn with no recommendations event', async () => {
      render(<ChatView />)
      await screen.findByPlaceholderText(/ask the librarian/i)
      const stream = openStream()
      await userEvent.type(composer(), 'just chatting{enter}')
      await stream.text('Lovely weather.')
      await stream.finish()

      expect(bookGroups()).toHaveLength(0)
      expect(document.querySelector('.chat-books')).toBeNull()
    })

    it('a tap on a row never sends a chat message, and survives the next turn', async () => {
      vi.mocked(saveToReadByPitch).mockResolvedValueOnce({ id: 'e1', state: 'saved', created: true } as SavedToReadEntry)
      vi.mocked(dismissPitch).mockResolvedValueOnce({ pitch_id: 'p2', state: 'dismissed' })
      render(<ChatView />)
      await screen.findByPlaceholderText(/ask the librarian/i)
      const first = openStream()
      await userEvent.type(composer(), 'recommend{enter}')
      await first.text('Two for you.')
      await first.books([rec(), rec({ pitch_id: 'p2', title: 'Babel' })])
      await first.finish()
      expect(streamChat).toHaveBeenCalledTimes(1)

      await userEvent.click(screen.getByRole('button', { name: 'Save Piranesi to To Read' }))
      await userEvent.click(screen.getByRole('button', { name: 'Not for me: Babel' }))

      expect(await screen.findByText('Saved')).toBeInTheDocument()
      await waitFor(() => expect(screen.getByText('Babel').closest('.book-row')).toHaveClass('is-dismissed'))
      expect(streamChat).toHaveBeenCalledTimes(1) // the taps cost no turn
      expect(bubbles()).toEqual(['user: recommend', 'assistant: Two for you.'])

      // the next turn rewrites the tail of the thread; the earlier rows keep their state
      const second = openStream()
      await userEvent.type(composer(), 'more{enter}')
      await second.text('One more.')
      await second.books([rec({ pitch_id: 'p3', title: 'Circe' })])
      await second.finish()

      expect(bookGroups()).toHaveLength(2)
      expect(screen.getByText('Saved')).toBeInTheDocument()
      expect(screen.getByText('Babel').closest('.book-row')).toHaveClass('is-dismissed')
      expect(titlesIn(bookGroups()[1])).toEqual(['Circe'])
    })

    it('"New chat" clears the rows with the thread', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValueOnce({
        id: 'c1',
        messages: [{ role: 'assistant', content: 'Try this.', recommendations: [rec()] }],
      })
      render(<ChatView />)
      expect(await screen.findByText('Piranesi')).toBeInTheDocument()

      await userEvent.click(newChatButton())

      await waitFor(() => expect(bookGroups()).toHaveLength(0))
    })
  })

  describe('a dormant conversation (#264)', () => {
    const yesterday = () => {
      const d = new Date()
      d.setDate(d.getDate() - 1)
      return d.toISOString()
    }
    const earlier = [
      { role: 'user' as const, content: 'something with dragons' },
      { role: 'assistant' as const, content: 'Try Temeraire.' },
    ]
    const dormant = (): Conversation => ({
      id: null,
      messages: [],
      resumable: { id: 'c0', last_active_at: yesterday(), messages: earlier },
    })
    const continueButton = () => screen.queryByRole('button', { name: /continue your earlier chat/i })

    it('opens blank with a quiet offer to continue, saying when, and not the earlier messages', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      expect(await screen.findByRole('button', { name: /continue your earlier chat/i })).toBeInTheDocument()
      expect(screen.getByText('from yesterday')).toBeInTheDocument()
      expect(bubbles()).toEqual([])
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(sendButton()).toBeEnabled()
      expect(newChatButton()).toBeEnabled()
    })

    it('Continue shows the earlier messages, and the next message continues that conversation', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      await userEvent.click(await screen.findByRole('button', { name: /continue your earlier chat/i }))

      expect(bubbles()).toEqual(['user: something with dragons', 'assistant: Try Temeraire.'])
      expect(continueButton()).not.toBeInTheDocument()
      expect(getCurrentConversation).toHaveBeenCalledTimes(1) // the offer carried the messages

      const turn = openStream()
      await userEvent.type(composer(), 'more like that{enter}')
      expect(turn.sentFor()).toBe('c0')
      await turn.conversation('c0', false)
      await turn.text('Try Uprooted.')
      await turn.finish()
      expect(bubbles()).toEqual([
        'user: something with dragons',
        'assistant: Try Temeraire.',
        'user: more like that',
        'assistant: Try Uprooted.',
      ])
    })

    it('a message in the blank chat starts a new conversation and withdraws the offer', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      await screen.findByRole('button', { name: /continue your earlier chat/i })

      const first = openStream()
      await userEvent.type(composer(), 'a fresh question{enter}')
      expect(first.sentFor()).toBeNull()
      await first.conversation('c7', true)
      // withdrawn once the server says it started a conversation, not before (review F3)
      expect(continueButton()).not.toBeInTheDocument()
      await first.text('Happy to help.')
      await first.finish()
      expect(bubbles()).toEqual(['user: a fresh question', 'assistant: Happy to help.'])

      // the next message carries on in the conversation the server started
      const second = openStream()
      await userEvent.type(composer(), 'and another{enter}')
      expect(second.sentFor()).toBe('c7')
      await second.finish()
    })

    it('a Continue that arrived too late shows the new thread with only the new message', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      await userEvent.click(await screen.findByRole('button', { name: /continue your earlier chat/i }))

      const turn = openStream()
      await userEvent.type(composer(), 'still there?{enter}')
      await turn.conversation('c8', true)
      await turn.text('A new chat, then.')
      await turn.finish()

      expect(bubbles()).toEqual(['user: still there?', 'assistant: A new chat, then.'])
      const next = openStream()
      await userEvent.type(composer(), 'ok{enter}')
      expect(next.sentFor()).toBe('c8')
      await next.finish()
    })

    it('Continue puts focus in the message box (review F4)', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      await userEvent.click(await screen.findByRole('button', { name: /continue your earlier chat/i }))
      expect(composer()).toHaveFocus()
    })

    it('a send from the blank chat that fails before the server answers keeps the offer (review F3)', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      await screen.findByRole('button', { name: /continue your earlier chat/i })

      const turn = openStream()
      await userEvent.type(composer(), 'a fresh question{enter}')
      await turn.error('Daily limit reached.')
      await turn.finish()

      expect(bubbles()).toEqual(['user: a fresh question', 'assistant: Daily limit reached.'])
      await userEvent.click(screen.getByRole('button', { name: /continue your earlier chat/i }))
      expect(bubbles()).toEqual(['user: something with dragons', 'assistant: Try Temeraire.'])
      const next = openStream()
      await userEvent.type(composer(), 'back to it{enter}')
      expect(next.sentFor()).toBe('c0')
      await next.finish()
    })

    it('a turn moved into the newest conversation shows that thread with this exchange (review F1)', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: earlier, resumable: null })
      render(<ChatView />)
      expect(await screen.findByText('Try Temeraire.')).toBeInTheDocument()

      const turn = openStream()
      await userEvent.type(composer(), 'from the laptop{enter}')
      expect(turn.sentFor()).toBe('c1')
      await turn.conversation('c5', false, {
        messages: [
          { role: 'user', content: 'from the phone' },
          { role: 'assistant', content: 'Phone reply.' },
        ],
      })
      await turn.text('Laptop reply.')
      await turn.finish()

      expect(bubbles()).toEqual([
        'user: from the phone',
        'assistant: Phone reply.',
        'user: from the laptop',
        'assistant: Laptop reply.',
      ])
      expect(getCurrentConversation).toHaveBeenCalledTimes(1) // the event carried the thread
      const next = openStream()
      await userEvent.type(composer(), 'again{enter}')
      expect(next.sentFor()).toBe('c5')
      await next.finish()
    })

    it('a moved turn without the thread shows this exchange alone', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: earlier, resumable: null })
      render(<ChatView />)
      expect(await screen.findByText('Try Temeraire.')).toBeInTheDocument()
      const turn = openStream()
      await userEvent.type(composer(), 'from the laptop{enter}')
      await turn.conversation('c5', false, {})
      await turn.text('Laptop reply.')
      await turn.finish()
      expect(bubbles()).toEqual(['user: from the laptop', 'assistant: Laptop reply.'])
    })

    it('an active conversation keeps sending its own id', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: earlier, resumable: null })
      render(<ChatView />)
      expect(await screen.findByText('Try Temeraire.')).toBeInTheDocument()
      expect(continueButton()).not.toBeInTheDocument()
      const turn = openStream()
      await userEvent.type(composer(), 'hello{enter}')
      expect(turn.sentFor()).toBe('c1')
      await turn.finish()
    })

    it('an expired conversation opens blank with no offer', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue({ id: null, messages: [], resumable: null })
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      expect(continueButton()).not.toBeInTheDocument()
      expect(bubbles()).toEqual([])
    })

    it('New chat withdraws the offer and continues the conversation it created', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue(dormant())
      render(<ChatView />)
      await screen.findByRole('button', { name: /continue your earlier chat/i })

      await userEvent.click(newChatButton())
      await waitFor(() => expect(continueButton()).not.toBeInTheDocument())

      const turn = openStream()
      await userEvent.type(composer(), 'hi{enter}')
      expect(turn.sentFor()).toBe('c2')
      await turn.finish()
    })

    it('offers nothing until the conversation has loaded', async () => {
      const load = deferred<Conversation>()
      vi.mocked(getCurrentConversation).mockReturnValueOnce(load.promise)
      render(<ChatView />)
      expect(continueButton()).not.toBeInTheDocument() // nothing offered before the load answers
      await act(async () => load.resolve(dormant()))
      expect(continueButton()).toBeEnabled()
    })
  })
  describe('who answered a reply (#190)', () => {
    const claude: AnsweredBy = { provider: 'anthropic', model: 'claude-haiku-5-5', key_source: 'app', fallback_reason: null }
    const fallback: AnsweredBy = { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'no_credit' }
    const assistantRows = () =>
      Array.from(document.querySelectorAll('.msg-row')).filter((r) => r.querySelector('.bubble.assistant'))
    const childClasses = (row: Element) => Array.from(row.children).map((c) => c.className)

    it('a stored reply without answered_by renders exactly as before: the bubble, and nothing under it', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue({
        id: 'c1',
        messages: [
          { role: 'user', content: 'hi' },
          { role: 'assistant', content: 'Try **The Quiet Orrery**.' },
        ],
      })
      render(<ChatView />)
      await screen.findByText('The Quiet Orrery')
      expect(document.querySelector('.reply-label')).toBeNull()
      expect(childClasses(assistantRows()[0])).toEqual(['bubble assistant'])
    })

    it('a streamed reply without answered_by renders exactly as before', async () => {
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'hi{enter}')
      await turn.text('Try The Quiet Orrery.')
      await turn.finish()
      expect(document.querySelector('.reply-label')).toBeNull()
      expect(childClasses(assistantRows()[0])).toEqual(['bubble assistant'])
    })

    it('a stored reply with answered_by shows its label directly under the bubble', async () => {
      vi.mocked(getCurrentConversation).mockResolvedValue({
        id: 'c1',
        messages: [
          { role: 'user', content: 'hi' },
          { role: 'assistant', content: 'Try The Quiet Orrery.', answered_by: claude },
        ],
      })
      render(<ChatView />)
      expect(await screen.findByText('Claude Haiku 5.5')).toHaveClass('reply-label')
      expect(childClasses(assistantRows()[0])).toEqual(['bubble assistant', 'reply-label'])
    })

    it('a streamed reply and the same reply loaded later render the same', async () => {
      const books = [rec({ title: 'The Quiet Orrery', authors: ['Wren Halloway'] })]
      const stored: ChatMessage = { role: 'assistant', content: 'Try The Quiet Orrery.', answered_by: fallback, recommendations: books }
      vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: [{ role: 'user', content: 'hi' }, stored] })
      const loaded = render(<ChatView />)
      await screen.findByText('Standard model: Claude was not available for this reply')
      const storedHtml = assistantRows()[0].outerHTML
      loaded.unmount()

      vi.mocked(getCurrentConversation).mockResolvedValue({ id: 'c1', messages: [] })
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'hi{enter}')
      await turn.text('Try The Quiet Orrery.')
      await turn.answeredBy(fallback)
      await turn.books(books)
      await turn.finish()
      expect(assistantRows()[0].outerHTML).toBe(storedHtml)
    })

    it('the label survives the books arriving after it', async () => {
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'hi{enter}')
      await turn.text('Try The Quiet Orrery.')
      await turn.answeredBy(claude)
      await turn.books([rec({ title: 'The Quiet Orrery' })])
      expect(screen.getByText('Claude Haiku 5.5')).toBeInTheDocument()
      await turn.finish()
      expect(screen.getByText('Claude Haiku 5.5')).toBeInTheDocument()
      expect(bookGroups()).toHaveLength(1)
    })

    it('shows a failure sentence as the reply, with no label', async () => {
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'hi{enter}')
      await turn.error('Anthropic is busy right now. Please try again in a few minutes.')
      await turn.finish()
      expect(bubbles()).toEqual(['user: hi', 'assistant: Anthropic is busy right now. Please try again in a few minutes.'])
      expect(document.querySelector('.reply-label')).toBeNull()
    })
  })

  describe('a turn Claude could not start: it stops and asks (#190, ADR-148)', () => {
    const BUSY = 'Claude could not answer this message: Anthropic is busy right now.'
    const KEY = 'Claude could not answer this message: Anthropic did not accept the Claude key.'
    const standardBy: AnsweredBy = { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'provider_busy' }
    const tryAgain = () => screen.getByRole('button', { name: 'Try again' })
    const standard = () => screen.getByRole('button', { name: 'Answer with the standard model' })
    const offerBlock = () => document.querySelector('.chat-offer')

    async function stopped(sentence = BUSY, kind = 'provider_busy') {
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'something gentle{enter}')
      await turn.error(sentence, { kind })
      await turn.finish()
      return turn
    }

    it('shows the sentence and two buttons under the reader’s message, and no reply bubble', async () => {
      await stopped()
      expect(bubbles()).toEqual(['user: something gentle'])
      expect(screen.getByRole('alert')).toHaveTextContent(BUSY)
      // the live region holds the words only, so the buttons are not read out as part of it
      expect(within(screen.getByRole('alert')).queryByRole('button')).toBeNull()
      expect(tryAgain()).toBeEnabled()
      expect(standard()).toBeEnabled()
      // it sits after the reader's message, on the Librarian's side of the thread
      const thread = document.querySelector('.chat-thread')!
      const rows = Array.from(thread.children)
      expect(rows.indexOf(offerBlock()!)).toBeGreaterThan(rows.findIndex((r) => r.textContent?.includes('something gentle')))
      expect(document.querySelector('.reply-label')).toBeNull()
    })

    it('does not take focus when it appears', async () => {
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'something gentle{enter}')
      expect(document.activeElement).toBe(composer())
      await turn.error(BUSY, { kind: 'provider_busy' })
      await turn.finish()
      expect(document.activeElement).toBe(composer())
    })

    it('Try again sends the same message on the normal route, holds both buttons, then shows the reply', async () => {
      await stopped()
      const again = openStream()
      await userEvent.click(tryAgain())
      expect(vi.mocked(streamChat)).toHaveBeenLastCalledWith('something gentle', expect.anything())
      expect(again.standardModel()).toBeUndefined()
      expect(again.sentFor()).toBe('c1')
      expect(tryAgain()).toBeDisabled()
      expect(standard()).toBeDisabled()
      expect(sendButton()).toBeDisabled()
      await again.activity('tool', 'Explorer')
      expect(screen.getByRole('status')).toBeInTheDocument() // the usual activity shows meanwhile
      await again.text('Try The Quiet Orrery.')
      await again.finish()
      expect(offerBlock()).toBeNull()
      // the reader's message is on screen once, with the reply under it
      expect(bubbles()).toEqual(['user: something gentle', 'assistant: Try The Quiet Orrery.'])
      expect(document.activeElement).toBe(composer())
    })

    it('Answer with the standard model sends the same message with the kind, and the reply carries its label', async () => {
      await stopped()
      const chosen = openStream()
      await userEvent.click(standard())
      expect(vi.mocked(streamChat)).toHaveBeenLastCalledWith('something gentle', expect.anything())
      expect(chosen.standardModel()).toEqual({ reason: 'provider_busy' })
      expect(tryAgain()).toBeDisabled()
      expect(standard()).toBeDisabled()
      await chosen.text('Try The Lamplighter of Vell.')
      await chosen.answeredBy(standardBy)
      await chosen.finish()
      expect(offerBlock()).toBeNull()
      expect(bubbles()).toEqual(['user: something gentle', 'assistant: Try The Lamplighter of Vell.'])
      expect(screen.getByText('Standard model: Claude was not available for this reply')).toHaveClass('reply-label')
    })

    it('cannot be pressed twice to send twice', async () => {
      await stopped()
      openStream()
      act(() => {
        fireEvent.click(standard())
        fireEvent.click(standard())
        fireEvent.click(tryAgain())
      })
      expect(vi.mocked(streamChat)).toHaveBeenCalledTimes(2) // the first send, and one press
      expect(standard()).toBeDisabled()
    })

    it('a second failure shows the offer again, as a new announcement, with focus back on Try again', async () => {
      await stopped()
      const first = offerBlock()
      const again = openStream()
      await userEvent.click(tryAgain())
      await again.error(KEY, { kind: 'key_invalid' })
      await again.finish()
      expect(offerBlock()).not.toBe(first) // a fresh live region, so it is announced again
      expect(screen.getByRole('alert')).toHaveTextContent(KEY)
      expect(bubbles()).toEqual(['user: something gentle'])
      expect(document.activeElement).toBe(tryAgain())
      const chosen = openStream()
      await userEvent.click(standard())
      expect(chosen.standardModel()).toEqual({ reason: 'key_invalid' }) // the latest kind
      await chosen.finish()
    })

    it('a failure on the standard model ends as any failed turn: its sentence as the reply, no buttons', async () => {
      await stopped()
      const chosen = openStream()
      await userEvent.click(standard())
      await chosen.error('The Librarian hit a problem. Please try again.')
      await chosen.finish()
      expect(offerBlock()).toBeNull()
      expect(bubbles()).toEqual(['user: something gentle', 'assistant: The Librarian hit a problem. Please try again.'])
    })

    it('a new message instead of either button withdraws the offer and keeps the sentence in the thread', async () => {
      await stopped()
      const next = openStream()
      await userEvent.type(composer(), 'never mind, something funny{enter}')
      expect(offerBlock()).toBeNull()
      expect(next.standardModel()).toBeUndefined()
      expect(vi.mocked(streamChat)).toHaveBeenLastCalledWith('never mind, something funny', expect.anything())
      await next.text('Try A Ledger of Small Disasters.')
      await next.finish()
      expect(bubbles()).toEqual([
        'user: something gentle',
        `assistant: ${BUSY}`,
        'user: never mind, something funny',
        'assistant: Try A Ledger of Small Disasters.',
      ])
    })

    it('New chat clears the offer', async () => {
      await stopped()
      await userEvent.click(newChatButton())
      await waitFor(() => expect(offerBlock()).toBeNull())
    })

    it('when Claude could not be started, offers only the standard model, says why, and focus returns to it', async () => {
      const UNAVAILABLE = 'Claude could not be started for this message.'
      await stopped(UNAVAILABLE, 'unavailable')
      expect(screen.getByRole('alert')).toHaveTextContent(UNAVAILABLE)
      expect(screen.getByRole('alert')).toHaveTextContent(
        "Claude is not set up right now. Shelfwright's standard model can answer instead.",
      )
      expect(screen.getByRole('alert')).not.toHaveTextContent(/try again/i)
      expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
      expect(within(offerBlock() as HTMLElement).getAllByRole('button')).toEqual([standard()])
      const chosen = openStream()
      await userEvent.click(standard())
      expect(chosen.standardModel()).toEqual({ reason: 'unavailable' })
      await chosen.error(UNAVAILABLE, { kind: 'unavailable' }) // (not what the server does: a check of focus only)
      await chosen.finish()
      expect(document.activeElement).toBe(standard())
    })

    it('a failure after a tool, with no offer, is a sentence and no buttons, as before', async () => {
      render(<ChatView />)
      await waitFor(() => expect(sendButton()).toBeEnabled())
      const turn = openStream()
      await userEvent.type(composer(), 'hi{enter}')
      await turn.error('Anthropic did not accept the Claude key, so the Librarian had to stop partway through this reply.')
      await turn.finish()
      expect(offerBlock()).toBeNull()
      expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
      expect(bubbles()).toEqual([
        'user: hi',
        'assistant: Anthropic did not accept the Claude key, so the Librarian had to stop partway through this reply.',
      ])
    })
  })
})
