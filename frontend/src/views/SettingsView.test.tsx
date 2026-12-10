import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import SettingsView from './SettingsView'
import * as client from '../api/client'
import { deferred, type Deferred } from '../test/deferred'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))
vi.mock('../api/client')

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

  it('searches, adds, and saves a library', async () => {
    render(<SettingsView />)
    fireEvent.change(screen.getByPlaceholderText(/search/i), { target: { value: 'seattle' } })
    fireEvent.click(await screen.findByText(/add/i))
    fireEvent.click(screen.getByText(/save/i))
    await waitFor(() => expect(client.saveMyLibraries).toHaveBeenCalled())
    const saved = vi.mocked(client.saveMyLibraries).mock.calls[0][0]
    expect(saved.map((l) => l.slug)).toContain('spl')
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
