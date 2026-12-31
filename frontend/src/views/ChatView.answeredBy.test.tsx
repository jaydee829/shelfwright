// #190: a streamed reply goes through the real SSE parser into the view, and must carry the same
// label as the same reply loaded later. Only the network and the token are stubbed.
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn() }))

import { getIdToken } from '../auth/firebase'
import ChatView from './ChatView'

const sse = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`

function respond(conversation: unknown, frames: string[]) {
  vi.mocked(fetch).mockImplementation(async (input) => {
    const path = String(input)
    if (path.endsWith('/conversations/current'))
      return new Response(JSON.stringify(conversation), { status: 200, headers: { 'Content-Type': 'application/json' } })
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const f of frames) controller.enqueue(new TextEncoder().encode(f))
        controller.close()
      },
    })
    return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
  })
}

const assistantRow = () => document.querySelector('.msg-row .bubble.assistant')!.parentElement!

describe.each([
  ['the standard model was chosen', { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'spend_limit' }, 'Standard model: Claude was not available for this reply'],
  ['Claude answered', { provider: 'anthropic', model: 'claude-haiku-5-5', key_source: 'app', fallback_reason: null }, 'Claude Haiku 5.5'],
])('a streamed reply when %s, through the parser', (_label, who, shown) => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('carries the same label as the stored reply', async () => {
    const reply = 'Try The Lamplighter of Vell.'
    respond({ id: 'c1', messages: [{ role: 'user', content: 'hi' }, { role: 'assistant', content: reply, answered_by: who }] }, [])
    const stored = render(<ChatView />)
    expect(await screen.findByText(shown)).toBeInTheDocument()
    const storedHtml = assistantRow().outerHTML
    stored.unmount()

    respond({ id: 'c1', messages: [] }, [
      sse('conversation', { id: 'c1', started_new: false, moved: false }),
      sse('text', { text: reply }),
      sse('answered_by', who),
      sse('done', {}),
    ])
    render(<ChatView />)
    const input = await screen.findByPlaceholderText(/ask the librarian/i)
    await waitFor(() => expect(screen.getByRole('button', { name: /send/i })).toBeEnabled())
    await userEvent.type(input, 'hi{enter}')
    expect(await screen.findByText(shown)).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: /send/i })).not.toBeDisabled())
    expect(assistantRow().outerHTML).toBe(storedHtml)
  })
})

describe('a turn Claude could not start, through the parser and the request body (#190, ADR-148)', () => {
  beforeEach(() => {
    vi.mocked(getIdToken).mockResolvedValue('tok')
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('shows the offer, then sends the same message asking for the standard model, and labels the reply', async () => {
    const stopped = [
      sse('conversation', { id: 'c1', started_new: false, moved: false }),
      sse('error', { detail: 'The Librarian hit a problem. Please try again.', kind: 'no_credit', offer: 'standard_model' }),
    ]
    respond({ id: 'c1', messages: [] }, stopped)
    render(<ChatView />)
    const input = await screen.findByPlaceholderText(/ask the librarian/i)
    await waitFor(() => expect(screen.getByRole('button', { name: /send/i })).toBeEnabled())
    await userEvent.type(input, 'something gentle{enter}')
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Claude could not answer this message: Anthropic says the Claude key has no credit left.',
    )

    const who = { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'no_credit' }
    respond({ id: 'c1', messages: [] }, [
      sse('conversation', { id: 'c1', started_new: false, moved: false }),
      sse('text', { text: 'Try The Lamplighter of Vell.' }),
      sse('answered_by', who),
      sse('done', {}),
    ])
    await userEvent.click(screen.getByRole('button', { name: 'Answer with the standard model' }))
    expect(await screen.findByText('Standard model: Claude was not available for this reply')).toBeInTheDocument()
    const chats = vi.mocked(fetch).mock.calls.filter(([url]) => String(url).endsWith('/chat'))
    expect(chats).toHaveLength(2)
    const [first, second] = chats.map(([, init]) => JSON.parse(String(init?.body)))
    expect(first).not.toHaveProperty('standard_model')
    expect(second).toMatchObject({ message: 'something gentle', conversation_id: 'c1', standard_model: true, standard_model_reason: 'no_credit' })
    expect(document.querySelector('.chat-offer')).toBeNull()
  })
})
