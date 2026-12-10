import { describe, expect, it, vi } from 'vitest'
import { isTransient, withRetry } from './retry'

const http = (status: number) => Object.assign(new Error(`→ ${status}`), { status })

describe('isTransient', () => {
  it.each([
    ['a network TypeError', new TypeError('Failed to fetch'), true],
    ['a thrown non-error', 'boom', true],
    ['a 500', http(500), true],
    ['a 503', http(503), true],
    ['a 400', http(400), false],
    ['a 403', http(403), false],
    ['a 404', http(404), false],
  ])('%s → %s', (_label, err, expected) => {
    expect(isTransient(err)).toBe(expected)
  })
})

describe('withRetry', () => {
  it('returns the first success without a second call', async () => {
    const fn = vi.fn().mockResolvedValueOnce('ok')
    await expect(withRetry(fn, { retries: 2 })).resolves.toBe('ok')
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('retries a transient failure and returns the recovery', async () => {
    const fn = vi.fn().mockRejectedValueOnce(new TypeError('offline')).mockResolvedValueOnce('ok')
    await expect(withRetry(fn, { retries: 1 })).resolves.toBe('ok')
    expect(fn).toHaveBeenCalledTimes(2)
  })

  it('gives up with the last error once the retries are spent', async () => {
    const fn = vi.fn().mockRejectedValueOnce(http(500)).mockRejectedValueOnce(http(502)).mockRejectedValueOnce(http(503))
    await expect(withRetry(fn, { retries: 2 })).rejects.toMatchObject({ status: 503 })
    expect(fn).toHaveBeenCalledTimes(3)
  })

  it('does not repeat a request the server definitively refused', async () => {
    const fn = vi.fn().mockRejectedValueOnce(http(404))
    await expect(withRetry(fn, { retries: 2 })).rejects.toMatchObject({ status: 404 })
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('stops retrying when the caller no longer wants the result', async () => {
    const fn = vi.fn().mockRejectedValueOnce(new TypeError('offline'))
    await expect(withRetry(fn, { retries: 2, keepGoing: () => false })).rejects.toThrow('offline')
    expect(fn).toHaveBeenCalledTimes(1)
  })
})
