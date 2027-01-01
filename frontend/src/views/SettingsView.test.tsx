import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import SettingsView from './SettingsView'
import * as client from '../api/client'
import { deferred, type Deferred } from '../test/deferred'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client')
// The key section (#192) has tests of its own; here it is a stand-in, so these tests stay about libraries.
vi.mock('../components/ClaudeKeySection', () => ({ default: () => <div>claude-key-section</div> }))

describe('SettingsView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(client.getMyLibraries).mockResolvedValue([{ slug: 'kcls', name: 'KCLS' }])
    vi.mocked(client.searchLibraries).mockResolvedValue([{ slug: 'spl', name: 'Seattle PL' }])
    vi.mocked(client.saveMyLibraries).mockResolvedValue(undefined)
  })

  it('loads and shows saved libraries', async () => {
    render(<SettingsView />)
    expect(await screen.findByText('KCLS')).toBeInTheDocument()
  })

  it('is the Settings page, and its Save button belongs to the Libraries section', async () => {
    render(<SettingsView />)
    expect(screen.getByRole('heading', { level: 2, name: 'Settings' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 2, name: 'Libraries' })).not.toBeInTheDocument()
    const libraries = screen.getByRole('region', { name: 'Libraries' })
    expect(within(libraries).getByRole('heading', { level: 3, name: 'Libraries' })).toBeInTheDocument()
    expect(within(libraries).getByRole('button', { name: 'Save' })).toBeInTheDocument()
    expect(within(libraries).getByRole('textbox', { name: 'Search for your library' })).toBeInTheDocument()
    expect(within(libraries).queryByText('claude-key-section')).not.toBeInTheDocument()
    expect(await within(libraries).findByText('KCLS')).toBeInTheDocument()
  })

  it('holds the own-key section (#192), which decides by itself whether to show', async () => {
    render(<SettingsView />)
    expect(await screen.findByText('claude-key-section')).toBeInTheDocument()
  })

  it('cannot save before loading, and retries a failed read without losing existing libraries', async () => {
    // Two rejections: the first is absorbed by the automatic retry.
    vi.mocked(client.getMyLibraries).mockRejectedValueOnce(new Error('offline')).mockRejectedValueOnce(new Error('offline'))
    render(<SettingsView />)
    const save = screen.getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent(/loading saved libraries/i)
    const retry = await screen.findByRole('button', { name: /try again/i })
    expect(screen.getByRole('alert')).toHaveTextContent(/couldn't load your saved libraries/i)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(save).toBeDisabled()
    fireEvent.click(save)
    expect(client.saveMyLibraries).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox')).toBeDisabled()
    fireEvent.click(retry)
    expect(await screen.findByText('KCLS')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(client.getMyLibraries).toHaveBeenCalledTimes(3)
    fireEvent.click(save)
    expect(client.saveMyLibraries).toHaveBeenCalledWith([{ slug: 'kcls', name: 'KCLS' }])
    expect(client.saveMyLibraries).toHaveBeenCalledOnce()
  })

  it('allows saving after a successful load of an empty list', async () => {
    vi.mocked(client.getMyLibraries).mockResolvedValueOnce([])
    render(<SettingsView />)
    const save = screen.getByRole('button', { name: 'Save' })
    await waitFor(() => expect(save).toBeEnabled())
    fireEvent.click(save)
    expect(client.saveMyLibraries).toHaveBeenCalledWith([])
  })

  it('searches, adds, and saves a library', async () => {
    render(<SettingsView />)
    await screen.findByText('KCLS')
    fireEvent.change(screen.getByPlaceholderText(/search/i), { target: { value: 'seattle' } })
    fireEvent.click(await screen.findByText(/add/i))
    fireEvent.click(screen.getByText(/save/i))
    await waitFor(() => expect(client.saveMyLibraries).toHaveBeenCalled())
    const saved = vi.mocked(client.saveMyLibraries).mock.calls[0][0]
    expect(saved.map((l) => l.slug)).toEqual(['kcls', 'spl'])
  })

  // #105: the debounce cancels the timer, not a request already in flight. The older, slower
  // search answers after the newer one; however it settles, it must not touch the results.
  it.each<[string, (older: Deferred<client.SavedLibrary[]>) => void]>([
    ['resolves', (older) => older.resolve([{ slug: 'aus-nz', name: 'Australasian Libraries' }])],
    ['rejects', (older) => older.reject(new Error('timeout'))],
  ])('keeps the newest search results when an older search %s afterwards', async (_outcome, settleOlder) => {
    const older = deferred<client.SavedLibrary[]>()
    const newer = deferred<client.SavedLibrary[]>()
    vi.mocked(client.searchLibraries).mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise)
    render(<SettingsView />)
    const search = screen.getByPlaceholderText(/search/i)

    fireEvent.change(search, { target: { value: 'aus' } })
    await waitFor(() => expect(client.searchLibraries).toHaveBeenCalledTimes(1))
    fireEvent.change(search, { target: { value: 'austin' } })
    await waitFor(() => expect(client.searchLibraries).toHaveBeenCalledTimes(2))
    expect(vi.mocked(client.searchLibraries).mock.calls).toEqual([['aus'], ['austin']])

    await act(async () => newer.resolve([{ slug: 'austin', name: 'Austin Public Library' }]))
    expect(screen.getByText('Austin Public Library')).toBeInTheDocument()

    await act(async () => settleOlder(older))
    const rows = Array.from(document.querySelectorAll('.settings__result-row span')).map((n) => n.textContent)
    expect(rows).toEqual(['Austin Public Library'])
  })

  it('drops an in-flight search when the query is cleared', async () => {
    const pending = deferred<client.SavedLibrary[]>()
    vi.mocked(client.searchLibraries).mockReturnValueOnce(pending.promise)
    render(<SettingsView />)
    const search = screen.getByPlaceholderText(/search/i)

    fireEvent.change(search, { target: { value: 'aus' } })
    await waitFor(() => expect(client.searchLibraries).toHaveBeenCalledTimes(1))
    fireEvent.change(search, { target: { value: '' } })
    await act(async () => pending.resolve([{ slug: 'aus-nz', name: 'Australasian Libraries' }]))

    expect(document.querySelectorAll('.settings__result-row')).toHaveLength(0)
    expect(client.searchLibraries).toHaveBeenCalledTimes(1)
  })
})
