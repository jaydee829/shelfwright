import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import SettingsView from './SettingsView'
import * as client from '../api/client'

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

  it('cannot save before loading, and retries a failed read without losing existing libraries', async () => {
    vi.mocked(client.getMyLibraries).mockRejectedValueOnce(new Error('offline'))
    render(<SettingsView />)
    const save = screen.getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    const retry = await screen.findByRole('button', { name: /try again/i })
    fireEvent.click(save)
    expect(client.saveMyLibraries).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox')).toBeDisabled()
    fireEvent.click(retry)
    expect(await screen.findByText('KCLS')).toBeInTheDocument()
    fireEvent.click(save)
    expect(client.saveMyLibraries).toHaveBeenCalledWith([{ slug: 'kcls', name: 'KCLS' }])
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
})
