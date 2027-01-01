import { render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ClaudeKeyStatus, SavedClaudeKeyStatus } from '../api/client'
import SettingsView from './SettingsView'
import * as client from '../api/client'

// The whole Settings page (#192) with the real key section: the two sections together, the page with the feature
// off, and the key section's own address. The libraries behaviour has its tests in SettingsView.test.tsx.

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../api/client')>()
  return {
    ClaudeKeyError: real.ClaudeKeyError,
    getMyLibraries: vi.fn(),
    searchLibraries: vi.fn(),
    saveMyLibraries: vi.fn(),
    getClaudeKey: vi.fn(),
    saveClaudeKey: vi.fn(),
    changeClaudeKey: vi.fn(),
    checkClaudeKey: vi.fn(),
    removeClaudeKey: vi.fn(),
  }
})

const SAVED: SavedClaudeKeyStatus = {
  available: true, saved: true, hint: '4f2a', saved_at: '2026-12-31T09:00:00+00:00', enabled: true,
  preset: 'balanced', daily_cap: 30, status: 'working', status_reason: null, status_at: '2026-12-31T09:00:00+00:00',
  presets_offered: ['economy', 'balanced'],
}  // prettier-ignore
const KEY_HEADING = { level: 3, name: 'Your own Claude key' } as const

const scrolled = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('CSS', { supports: (property: string) => property === '-webkit-text-security' })
  // jsdom has no layout, so no scrollIntoView of its own.
  Element.prototype.scrollIntoView = scrolled
  vi.mocked(client.getMyLibraries).mockResolvedValue([{ slug: 'kcls', name: 'KCLS' }])
  vi.mocked(client.searchLibraries).mockResolvedValue([])
  vi.mocked(client.saveMyLibraries).mockResolvedValue(undefined)
})

afterEach(() => {
  vi.unstubAllGlobals()
  delete (Element.prototype as Partial<Element>).scrollIntoView
})

describe('the Settings page', () => {
  it('shows Libraries, then the key section, as two sections of one page', async () => {
    vi.mocked(client.getClaudeKey).mockResolvedValue(SAVED)
    render(<SettingsView />)
    await screen.findByRole('heading', KEY_HEADING)
    expect(screen.getByRole('heading', { level: 2, name: 'Settings' })).toBeInTheDocument()
    const regions = screen.getAllByRole('region')
    expect(regions.map((r) => within(r).getAllByRole('heading')[0].textContent)).toEqual(['Libraries', 'Your own Claude key'])
    // The same heading level and the same card, so neither reads as part of the other.
    expect(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual(['Libraries', 'Your own Claude key'])
    expect(regions.every((r) => r.classList.contains('settings-card'))).toBe(true)
    // Save is the Libraries section's, not the key's.
    expect(within(regions[0]).getByRole('button', { name: 'Save' })).toBeInTheDocument()
    expect(within(regions[1]).queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
    expect(regions[1].contains(regions[0])).toBe(false)
    expect(scrolled).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(document.body)
  })

  it.each<[string, () => void]>([
    ['the feature is off', () => vi.mocked(client.getClaudeKey).mockResolvedValue({ available: false } as ClaudeKeyStatus)],
    ['the status cannot be read', () => vi.mocked(client.getClaudeKey).mockRejectedValue(new Error('offline'))],
  ])('is Settings with the Libraries section alone when %s', async (_when, answer) => {
    answer()
    render(<SettingsView />)
    expect(await screen.findByText('KCLS')).toBeInTheDocument()
    await waitFor(() => expect(client.getClaudeKey).toHaveBeenCalled())
    expect(screen.getByRole('heading', { level: 2, name: 'Settings' })).toBeInTheDocument()
    const libraries = screen.getByRole('region', { name: 'Libraries' })
    expect(screen.getAllByRole('region')).toEqual([libraries])
    expect(within(libraries).getByRole('button', { name: 'Save' })).toBeEnabled()
    expect(screen.queryByRole('heading', { name: 'Your own Claude key' })).not.toBeInTheDocument()
  })

  it("lands on the key section at its own address: scrolled into view, focus on its heading", async () => {
    vi.mocked(client.getClaudeKey).mockResolvedValue(SAVED)
    render(<SettingsView section="claude-key" />)
    const heading = await screen.findByRole('heading', KEY_HEADING)
    await waitFor(() => expect(heading).toHaveFocus())
    expect(scrolled).toHaveBeenCalledOnce()
    const section = screen.getByRole('region', { name: 'Your own Claude key' })
    expect(scrolled.mock.contexts[0]).toBe(section)
    // A heading takes the focus from script only, not from Tab.
    expect(heading).toHaveAttribute('tabindex', '-1')
  })

  it('stays at the top of the page at that address when the key feature is off', async () => {
    vi.mocked(client.getClaudeKey).mockResolvedValue({ available: false } as ClaudeKeyStatus)
    render(<SettingsView section="claude-key" />)
    expect(await screen.findByText('KCLS')).toBeInTheDocument()
    await waitFor(() => expect(client.getClaudeKey).toHaveBeenCalled())
    expect(scrolled).not.toHaveBeenCalled()
    expect(screen.getByRole('heading', { level: 2, name: 'Settings' })).toBeInTheDocument()
  })
})
