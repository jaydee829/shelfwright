import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { useLoad } from './useLoad'

const offline = () => new TypeError('Failed to fetch')
const http = (status: number) => Object.assign(new Error(`→ ${status}`), { status })

describe('useLoad', () => {
  it('starts loading and resolves to data', async () => {
    const fetcher = vi.fn<() => Promise<string[]>>().mockResolvedValueOnce(['a'])
    const { result } = renderHook(() => useLoad(fetcher))
    expect(result.current).toMatchObject({ data: null, failed: false })
    await waitFor(() => expect(result.current.data).toEqual(['a']))
    expect(result.current.failed).toBe(false)
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('absorbs one transient failure without ever reporting failed', async () => {
    const fetcher = vi.fn<() => Promise<string>>().mockRejectedValueOnce(offline()).mockResolvedValueOnce('ok')
    const seenFailed: boolean[] = []
    const { result } = renderHook(() => {
      const load = useLoad(fetcher)
      seenFailed.push(load.failed)
      return load
    })
    await waitFor(() => expect(result.current.data).toBe('ok'))
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(seenFailed).not.toContain(true)
  })

  it('reports failed after the automatic retry also fails, then recovers on retry()', async () => {
    const fetcher = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(offline())
      .mockRejectedValueOnce(http(503))
      .mockResolvedValueOnce('ok')
    const { result } = renderHook(() => useLoad(fetcher))
    await waitFor(() => expect(result.current.failed).toBe(true))
    expect(result.current.data).toBeNull()
    expect(fetcher).toHaveBeenCalledTimes(2)

    act(() => result.current.retry())
    // back to loading immediately — the error must not linger beside a spinner
    expect(result.current).toMatchObject({ data: null, failed: false })
    await waitFor(() => expect(result.current.data).toBe('ok'))
    expect(result.current.failed).toBe(false)
    expect(fetcher).toHaveBeenCalledTimes(3)
  })

  it('fails straight away on a 4xx — no automatic retry', async () => {
    const fetcher = vi.fn<() => Promise<string>>().mockRejectedValueOnce(http(404))
    const { result } = renderHook(() => useLoad(fetcher))
    await waitFor(() => expect(result.current.failed).toBe(true))
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('update() edits loaded data and is a no-op before a load succeeds', async () => {
    let finish!: (value: string[]) => void
    const fetcher = vi.fn<() => Promise<string[]>>().mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const { result } = renderHook(() => useLoad(fetcher))
    act(() => result.current.update((cur) => [...cur, 'too-early']))
    expect(result.current.data).toBeNull()

    await act(async () => finish(['a']))
    act(() => result.current.update((cur) => [...cur, 'b']))
    expect(result.current.data).toEqual(['a', 'b'])
  })

  it('drops a result that arrives after unmount', async () => {
    let finish!: (value: string) => void
    const fetcher = vi.fn<() => Promise<string>>().mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const { result, unmount } = renderHook(() => useLoad(fetcher))
    unmount()
    await act(async () => finish('late'))
    expect(result.current.data).toBeNull()
  })
})
