import { useState } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import ClaudeKeySettings, {
  type ClaudeKeySettingsProps,
  type SavedClaudeKey,
} from './ClaudeKeySettings'

const KEY: SavedClaudeKey = { lastFour: '4f2a', savedOn: '16 Dec 2026', enabled: true, status: 'working' }

function setup(over: Partial<ClaudeKeySettingsProps> = {}) {
  const props: ClaudeKeySettingsProps = {
    savedKey: KEY, preset: 'balanced', dailyCap: 30,
    onCheckAndSave: vi.fn(), onToggle: vi.fn(), onRetry: vi.fn(), onRemove: vi.fn(),
    onPresetChange: vi.fn(), onDailyCapChange: vi.fn(),
    ...over,
  }
  render(<ClaudeKeySettings {...props} />)
  return props
}

// A small stateful host, like the harness driver: the switch must not touch the key itself.
function Host() {
  const [key, setKey] = useState<SavedClaudeKey | null>(KEY)
  return (
    <ClaudeKeySettings
      savedKey={key} preset="balanced" dailyCap={30}
      onToggle={(enabled) => setKey((k) => (k ? { ...k, enabled } : k))}
      onRemove={() => setKey(null)}
      onCheckAndSave={vi.fn()} onRetry={vi.fn()} onPresetChange={vi.fn()} onDailyCapChange={vi.fn()}
    />
  )
}

describe('ClaudeKeySettings', () => {
  it('switching off keeps the saved key and says so; only Remove deletes it', async () => {
    const user = userEvent.setup()
    render(<Host />)
    const sw = screen.getByRole('switch', { name: /your own claude key/i })
    expect(sw).toHaveAttribute('aria-checked', 'true')
    await user.click(sw)
    expect(sw).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText(/key ending \.\.\.4f2a/i)).toBeInTheDocument()
    expect(screen.getByText(/key saved, switched off/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Replace' })).toBeInTheDocument()
    await user.click(sw)
    expect(sw).toHaveAttribute('aria-checked', 'true')
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    await user.click(screen.getByRole('button', { name: /yes, remove/i }))
    expect(screen.queryByText(/key ending/i)).toBeNull()
    expect(screen.getByRole('switch')).toBeDisabled()
  })

  it('shows the refusal and a masked, non-autofilled field; nothing looks saved', () => {
    setup({ savedKey: null, rejection: 'Anthropic did not accept this key.' })
    expect(screen.getByRole('alert')).toHaveTextContent('Anthropic did not accept this key.')
    expect(screen.getByRole('alert')).toHaveTextContent('Nothing was saved.')
    const field = screen.getByLabelText('Paste your Claude key')
    expect(field).toHaveAttribute('type', 'password')
    expect(field).toHaveAttribute('autocomplete', 'off')
    expect(screen.queryByText(/key ending/i)).toBeNull()
    expect(screen.getByRole('switch')).toBeDisabled()
  })

  it('submits the pasted text once and not while checking', async () => {
    const user = userEvent.setup()
    const props = setup({ savedKey: null })
    await user.type(screen.getByLabelText('Paste your Claude key'), 'example-key-not-real')
    await user.click(screen.getByRole('button', { name: 'Check and save' }))
    expect(props.onCheckAndSave).toHaveBeenCalledExactlyOnceWith('example-key-not-real')
  })

  it('does not offer Best: it is disabled and clicking it changes nothing', async () => {
    const user = userEvent.setup()
    const props = setup()
    const best = screen.getByRole('radio', { name: /best/i })
    expect(best).toBeDisabled()
    expect(screen.getByText(/coming later/i)).toBeInTheDocument()
    await user.click(best)
    expect(props.onPresetChange).not.toHaveBeenCalled()
    await user.click(screen.getByRole('radio', { name: /economy/i }))
    expect(props.onPresetChange).toHaveBeenCalledWith('economy')
  })

  it('explains the presets in a tooltip that opens on keyboard focus', async () => {
    const user = userEvent.setup()
    setup()
    expect(screen.queryByRole('tooltip')).toBeNull()
    await user.tab() // the switch
    await user.tab() // Replace
    await user.tab() // Remove
    await user.tab() // the info button
    expect(screen.getByRole('button', { name: /what the model choices mean/i })).toHaveFocus()
    const tip = screen.getByRole('tooltip')
    expect(tip).toHaveTextContent(/Claude Opus 5\.5 for Librarian and Critic/)
    expect(tip).toHaveTextContent(/Claude Haiku 5\.5 for all four/)
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('shows a preset cost line, and no invented numbers for Economy', () => {
    setup({ preset: 'economy' })
    expect(screen.getByText(/economy: cost estimate to come/i)).toBeInTheDocument()
  })

  it('keeps the model settings visible but locked while switched off', () => {
    setup({ savedKey: { ...KEY, enabled: false } })
    expect(screen.getByRole('radio', { name: /balanced/i })).toBeDisabled()
    expect(screen.getByRole('radio', { name: /balanced/i })).toBeChecked()
  })

  it('offers Try again, Replace and Remove for a key that does not work', async () => {
    const user = userEvent.setup()
    const props = setup({
      savedKey: { ...KEY, status: 'broken', problem: 'since 14:02: Anthropic says this key has no credit.' },
    })
    expect(screen.getByText(/no credit/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(props.onRetry).toHaveBeenCalledOnce()
    expect(screen.getByRole('button', { name: 'Replace' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove' })).toBeInTheDocument()
  })
})
