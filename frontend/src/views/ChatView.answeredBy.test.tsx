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
  ['a fallback', { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'spend_limit' }, 'Standard model: Claude was not available for this reply'],
  ['not set up', { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: 'settings' }, 'Standard model: Claude is not set up (its settings are incomplete)'],
])('a streamed reply after %s, through the parser', (_label, who, shown) => {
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
      sse('notice', { answered_by: 'standard_model' }),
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
