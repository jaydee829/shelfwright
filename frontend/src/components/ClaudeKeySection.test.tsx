import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ClaudeKeyStatus, SavedClaudeKeyStatus } from '../api/client'
import { deferred } from '../test/deferred'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../api/client')>()
  return {
    ClaudeKeyError: real.ClaudeKeyError,
    getClaudeKey: vi.fn(),
    saveClaudeKey: vi.fn(),
    changeClaudeKey: vi.fn(),
    checkClaudeKey: vi.fn(),
    removeClaudeKey: vi.fn(),
  }
})

import * as client from '../api/client'
import ClaudeKeySection from './ClaudeKeySection'

// A made-up key: never a real one. The tests look for it everywhere the page could keep it.
const CANARY = 'sk-ant-api03-CANARY-section-made-up-not-a-key-4f2a'
const NONE: ClaudeKeyStatus = { available: true, saved: false, presets_offered: ['economy', 'balanced'] }
const SAVED: SavedClaudeKeyStatus = {
  available: true, saved: true, hint: '4f2a', saved_at: '2026-12-31T09:00:00+00:00', enabled: true,
  preset: 'balanced', daily_cap: 30, status: 'working', status_reason: null, status_at: '2026-12-31T09:00:00+00:00',
  presets_offered: ['economy', 'balanced'],
}  // prettier-ignore
const error = (status: number, outcome: string) => new client.ClaudeKeyError(status, outcome)

const spies: { name: string; spy: ReturnType<typeof vi.spyOn> }[] = []

beforeEach(() => {
  vi.clearAllMocks()
  // A browser that masks text fields (Chrome, Edge, Safari, Firefox 114+); jsdom has no CSS.supports of its own.
  vi.stubGlobal('CSS', { supports: (property: string) => property === '-webkit-text-security' })
  spies.length = 0
  for (const [name, target, method] of [
    ['localStorage.setItem', Storage.prototype, 'setItem'],
    ['console.log', console, 'log'],
    ['console.info', console, 'info'],
    ['console.warn', console, 'warn'],
    ['console.error', console, 'error'],
    ['console.debug', console, 'debug'],
  ] as const) {
    spies.push({ name, spy: vi.spyOn(target as never, method as never) })
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
  // Nothing the page called with the key: storage, the console, the URL.
  for (const { name, spy } of spies) {
    expect(JSON.stringify(spy.mock.calls), name).not.toContain('CANARY')
    spy.mockRestore()
  }
  expect(window.location.href).not.toContain('CANARY')
  expect(JSON.stringify({ ...localStorage })).not.toContain('CANARY')
  expect(JSON.stringify({ ...sessionStorage })).not.toContain('CANARY')
})

async function shownIn(status: ClaudeKeyStatus) {
  vi.mocked(client.getClaudeKey).mockResolvedValue(status)
  const rendered = render(<ClaudeKeySection />)
  await screen.findByRole('heading', { name: 'Your own Claude key' })
  return rendered
}

async function shown(status: ClaudeKeyStatus) {
  await shownIn(status)
}

const field = () => screen.getByLabelText('Paste your Claude key') as HTMLInputElement

async function paste(user: ReturnType<typeof userEvent.setup>, key = CANARY) {
  await user.type(field(), key)
  await user.click(screen.getByRole('button', { name: 'Check and save' }))
}

describe('ClaudeKeySection: when it shows', () => {
  it('is absent when the feature is off', async () => {
    vi.mocked(client.getClaudeKey).mockResolvedValue({ available: false })
    const { container } = render(<ClaudeKeySection />)
    await waitFor(() => expect(client.getClaudeKey).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('is absent, not greyed, when the status cannot be read', async () => {
    vi.mocked(client.getClaudeKey).mockRejectedValue(error(0, 'network'))
    const { container } = render(<ClaudeKeySection />)
    await waitFor(() => expect(client.getClaudeKey).toHaveBeenCalled())
    await act(async () => {})
    expect(container).toBeEmptyDOMElement()
  })
})

describe('ClaudeKeySection: what the key pays for', () => {
  it('says the key pays for each whole reply, its searches included, under its own daily limit', async () => {
    await shown(NONE)
    const lead = screen.getByText(/your key pays for each whole reply/)
    expect(lead).toHaveTextContent(
      'When it is on, your key pays for each whole reply: the Librarian, its agents and their web searches, which ' +
        'Anthropic bills separately.',
    )
    expect(lead).toHaveTextContent(
      "Those replies do not count toward Shelfwright's daily limit; your own daily limit applies instead.",
    )
    expect(lead.closest('section')?.querySelector('.ck__head')?.nextElementSibling).toBe(lead) // beside the switch
  })
})

describe('ClaudeKeySection: saving a key', () => {
  it('with no key: the steps, a masked text field in no form, and a switch that cannot be pressed', async () => {
    const { container } = await shownIn(NONE)
    expect(screen.getByText(/create a key at/i)).toBeInTheDocument()
    const input = field()
    // Not a login form: no <form>, no password field, so no browser offers to save the key as a password.
    expect(container.querySelector('form')).toBeNull()
    expect(container.querySelector('input[type="password"]')).toBeNull()
    expect(input).toHaveAttribute('type', 'text')
    expect(input).toHaveClass('ck__input--masked')
    expect(input).toHaveAttribute('autocomplete', 'off')
    expect(input).toHaveAttribute('autocorrect', 'off')
    expect(input).toHaveAttribute('autocapitalize', 'off')
    expect(input).toHaveAttribute('spellcheck', 'false')
    expect(screen.getByRole('switch')).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Check and save' })).toBeDisabled()
  })

  it('empties the field the moment the key is sent, holds every button while it is checked, then shows the hint', async () => {
    const user = userEvent.setup()
    await shown(NONE)
    const answer = deferred<ClaudeKeyStatus>()
    vi.mocked(client.saveClaudeKey).mockReturnValue(answer.promise)

    await paste(user)

    expect(client.saveClaudeKey).toHaveBeenCalledWith(CANARY)
    expect(field().value).toBe('')
    expect(field()).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('Checking your key with Anthropic…')
    expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled()

    await act(async () => answer.resolve(SAVED))

    expect(screen.getByRole('status')).toHaveTextContent('Your key is saved and working.')
    expect(screen.getByText('Key ending ...4f2a')).toBeInTheDocument()
    expect(screen.getByText('Working')).toBeInTheDocument()
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByLabelText('Paste your Claude key')).not.toBeInTheDocument()
    expect(document.body.innerHTML).not.toContain('CANARY')
  })

  it.each([
    ['malformed', 422, 'This does not look like a Claude API key. Nothing was saved.'],
    ['admin_key', 422, 'This is an Admin key. Create a normal API key. Nothing was saved.'],
    ['key_invalid', 422, 'Anthropic did not accept this key. Nothing was saved.'],
    ['key_no_permission', 422, 'Anthropic says this key may not use the Claude API. Nothing was saved.'],
    ['check_unavailable', 503, 'Anthropic could not check the key just now. Nothing changed. Try again later.'],
    ['store_unavailable', 503, 'Shelfwright cannot store a key right now. Nothing changed. Try again later.'],
    ['too_many_checks', 429, 'Too many key checks for now. Try again in a few minutes.'],
    ['network', 0, 'Shelfwright could not be reached. Nothing changed. Try again.'],
    ['signed_out', 401, 'Your sign-in has expired. Reload the page and sign in again.'],
    ['unknown', 500, 'Something went wrong. Nothing changed. Try again.'],
  ])('a refused save (%s) says so, saves nothing and leaves the field empty', async (outcome, status, sentence) => {
    const user = userEvent.setup()
    await shown(NONE)
    vi.mocked(client.saveClaudeKey).mockRejectedValue(error(status, outcome))

    await paste(user)

    expect(await screen.findByRole('alert')).toHaveTextContent(sentence)
    expect(field().value).toBe('')
    expect(field()).not.toBeDisabled()
    expect(screen.queryByText(/key ending/i)).not.toBeInTheDocument()
    expect(document.body.innerHTML).not.toContain('CANARY')
  })

  it('a key Anthropic accepts without credit is saved and says why it is not working', async () => {
    const user = userEvent.setup()
    await shown(NONE)
    vi.mocked(client.saveClaudeKey).mockResolvedValue({ ...SAVED, status: 'not_working', status_reason: 'no_credit' })

    await paste(user)

    expect(await screen.findByRole('status')).toHaveTextContent('Saved. Anthropic says this key has no credit left.')
    expect(screen.getByText('Not working')).toBeInTheDocument()
  })

  it('replace asks for the new key and keeps the saved one until it is checked; cancel empties the field', async () => {
    const user = userEvent.setup()
    await shown(SAVED)
    await user.click(screen.getByRole('button', { name: 'Replace' }))
    await user.type(field(), CANARY)
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByLabelText('Paste your Claude key')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Replace' }))
    expect(field().value).toBe('')
    expect(client.saveClaudeKey).not.toHaveBeenCalled()
  })
})

describe('ClaudeKeySection: a saved key', () => {
  it.each([
    ['key_invalid', 'Anthropic no longer accepts this key.'],
    ['key_no_permission', 'Anthropic says this key may not use the Claude API.'],
    ['no_credit', 'Anthropic says this key has no credit left.'],
    ['spend_limit', 'This key has reached the spend limit set for it at Anthropic.'],
  ])('not working (%s): why, what the chat does, and Try again', async (reason, sentence) => {
    await shown({ ...SAVED, status: 'not_working', status_reason: reason })
    const note = screen.getByText(new RegExp(sentence.replace('.', '\\.')))
    expect(note).toHaveTextContent('each message stops and asks whether Shelfwright’s standard model should answer')
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Add credit' }) !== null).toBe(reason === 'no_credit')
  })

  it('says the daily limit stops and asks, never that another model answers by itself', async () => {
    await shown(SAVED)
    expect(screen.getByText(/replies a day on your key/)).toHaveTextContent(
      'After that, each message stops and asks whether Shelfwright’s standard model should answer, until tomorrow.',
    )
    expect(document.body.textContent).not.toMatch(/standard model answers until/)
  })

  it('the switch saves only itself, at once, and goes back with a sentence when refused', async () => {
    const user = userEvent.setup()
    await shown(SAVED)
    vi.mocked(client.changeClaudeKey).mockResolvedValueOnce({ ...SAVED, enabled: false })
    await user.click(screen.getByRole('switch'))
    expect(client.changeClaudeKey).toHaveBeenLastCalledWith({ enabled: false })
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText(/key saved, switched off/i)).toBeInTheDocument()

    vi.mocked(client.changeClaudeKey).mockRejectedValueOnce(error(0, 'network'))
    await user.click(screen.getByRole('switch'))
    expect(client.changeClaudeKey).toHaveBeenLastCalledWith({ enabled: true })
    expect(await screen.findByRole('alert')).toHaveTextContent('Shelfwright could not be reached.')
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
  })

  it('the preset saves only itself; Best is shown as coming later and cannot be chosen', async () => {
    const user = userEvent.setup()
    await shown(SAVED)
    expect(screen.getByRole('radio', { name: /balanced/i })).toBeChecked()
    const best = screen.getByRole('radio', { name: /^best/i })
    expect(best).toBeDisabled()
    expect(best.closest('label')).toHaveTextContent('Best (coming later)')
    vi.mocked(client.changeClaudeKey).mockRejectedValueOnce(error(503, 'store_unavailable'))

    await user.click(screen.getByRole('radio', { name: /economy/i }))

    expect(client.changeClaudeKey).toHaveBeenCalledWith({ preset: 'economy' })
    expect(await screen.findByRole('alert')).toHaveTextContent('Shelfwright cannot store a key right now.')
    expect(screen.getByRole('radio', { name: /balanced/i })).toBeChecked()
  })

  it('the daily limit saves only itself on Enter, from 1 to 200', async () => {
    const user = userEvent.setup()
    await shown(SAVED)
    const cap = screen.getByLabelText('Daily limit')
    vi.mocked(client.changeClaudeKey).mockResolvedValueOnce({ ...SAVED, daily_cap: 200 })

    await user.clear(cap)
    await user.type(cap, '200{Enter}')

    expect(client.changeClaudeKey).toHaveBeenCalledTimes(1)
    expect(client.changeClaudeKey).toHaveBeenCalledWith({ daily_cap: 200 })
    expect(await screen.findByRole('status')).toHaveTextContent('Daily limit saved: 200 replies a day.')
  })

  it.each(['0', '201', '2.5', '-3'])('a daily limit of %s is refused here and sends nothing', async (typed) => {
    const user = userEvent.setup()
    await shown(SAVED)
    const cap = screen.getByLabelText('Daily limit') as HTMLInputElement

    await user.clear(cap)
    await user.type(cap, `${typed}{Enter}`)

    expect(client.changeClaudeKey).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('The daily limit must be a whole number from 1 to 200.')
    expect(cap.value).toBe('30')
  })

  it('try again checks the key and shows what Anthropic said', async () => {
    const user = userEvent.setup()
    await shown({ ...SAVED, status: 'not_working', status_reason: 'no_credit' })
    vi.mocked(client.checkClaudeKey).mockResolvedValue(SAVED)

    await user.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('status')).toHaveTextContent('Your key is saved and working.')
    expect(screen.getByText('Working')).toBeInTheDocument()
  })

  it.each([
    ['key_changed', 409, 'The key changed while it was being checked. Check it again.'],
    ['no_key', 404, 'No Claude key is saved any more.'],
    ['too_many_checks', 429, 'Too many key checks for now. Try again in a few minutes.'],
  ])('try again refused (%s) says so; a changed or gone key reads the status again', async (outcome, status, sentence) => {
    const user = userEvent.setup()
    await shown({ ...SAVED, status: 'not_working', status_reason: 'no_credit' })
    vi.mocked(client.checkClaudeKey).mockRejectedValue(error(status, outcome))

    await user.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(sentence)
    const reads = outcome === 'too_many_checks' ? 1 : 2
    await waitFor(() => expect(client.getClaudeKey).toHaveBeenCalledTimes(reads))
  })

  it('remove asks once; Keep it keeps the key; Yes removes it', async () => {
    const user = userEvent.setup()
    await shown(SAVED)
    vi.mocked(client.removeClaudeKey).mockResolvedValue(undefined)

    await user.click(screen.getByRole('button', { name: 'Remove' }))
    const ask = screen.getByRole('alertdialog', { name: 'Remove your Claude key' })
    expect(ask).toHaveTextContent('This does not cancel the key at Anthropic.')
    await user.click(within(ask).getByRole('button', { name: 'Keep it' }))
    expect(client.removeClaudeKey).not.toHaveBeenCalled()
    expect(screen.getByText('Key ending ...4f2a')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Remove' }))
    await user.click(screen.getByRole('button', { name: 'Yes, remove it' }))

    expect(client.removeClaudeKey).toHaveBeenCalledTimes(1)
    expect(await screen.findByRole('status')).toHaveTextContent('Your key was removed from Shelfwright.')
    expect(screen.getByLabelText('Paste your Claude key')).toBeInTheDocument()
  })

  it('can be used with the keyboard alone, in order', async () => {
    const user = userEvent.setup()
    await shown(NONE)
    vi.mocked(client.saveClaudeKey).mockResolvedValue(SAVED)
    await user.tab() // the switch is disabled without a key, so focus skips it to the link in the steps
    expect(screen.getByRole('link', { name: 'platform.claude.com' })).toHaveFocus()
    await user.tab()
    expect(field()).toHaveFocus()
    await user.keyboard(`${CANARY}{Enter}`)
    expect(client.saveClaudeKey).toHaveBeenCalledWith(CANARY)
    expect(await screen.findByRole('switch')).toHaveAttribute('aria-checked', 'true')
  })
})


describe('ClaudeKeySection: the key field (the security pass on #468)', () => {
  it('two Enter presses in one frame send the key once', async () => {
    await shown(NONE)
    vi.mocked(client.saveClaudeKey).mockReturnValue(deferred<ClaudeKeyStatus>().promise)
    fireEvent.change(field(), { target: { value: CANARY } })

    act(() => {
      fireEvent.keyDown(field(), { key: 'Enter' })
      fireEvent.keyDown(field(), { key: 'Enter' })
    })

    expect(client.saveClaudeKey).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('')
  })

  it('Enter sends once, and the button sends once', async () => {
    const user = userEvent.setup()
    await shown(NONE)
    vi.mocked(client.saveClaudeKey).mockRejectedValue(error(422, 'key_invalid'))
    await user.type(field(), `${CANARY}{Enter}`)
    expect(client.saveClaudeKey).toHaveBeenCalledTimes(1)
    await screen.findByRole('alert')
    await user.type(field(), CANARY)
    await user.click(screen.getByRole('button', { name: 'Check and save' }))
    expect(client.saveClaudeKey).toHaveBeenCalledTimes(2)
  })

  it('a browser that cannot mask a text field gets a password field, never a visible key', async () => {
    vi.stubGlobal('CSS', { supports: () => false })
    const { container } = await shownIn(NONE)
    expect(field()).toHaveAttribute('type', 'password')
    expect(field()).toHaveAttribute('autocomplete', 'new-password')
    expect(container.querySelector('form')).toBeNull()
  })

  it('says only what the server does with the key, and what goes to Anthropic', async () => {
    await shown(NONE)
    expect(screen.getByText(/we store it encrypted/i)).toHaveTextContent(
      'We check that the key works. We do not check your credit balance. We store it encrypted and use it only ' +
        'for your own chats. It is never shown again, not even to you.',
    )
    expect(document.body.textContent).not.toMatch(/nobody can read it back/i)
    expect(screen.getByText(/go to Anthropic/)).toHaveTextContent(
      'When your key is on, your messages, the conversation so far, the book details the Librarian looks up, and ' +
        'what it reads of your reading history, ratings, To Read list and past suggestions go to Anthropic, under ' +
        'your own agreement with them.',
    )
  })
})
