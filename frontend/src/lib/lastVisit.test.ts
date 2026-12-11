import { beforeEach, describe, it, expect } from 'vitest'
import { computeNewIds, hasVisited, markSeen } from './lastVisit'

beforeEach(() => localStorage.clear())

describe('computeNewIds', () => {
  it('treats all ids as new on first visit', () => {
    expect(computeNewIds('recs', ['a', 'b'])).toEqual(new Set(['a', 'b']))
  })
  it('returns only unseen ids after markSeen', () => {
    markSeen('recs', ['a', 'b'])
    expect(computeNewIds('recs', ['a', 'b', 'c'])).toEqual(new Set(['c']))
  })
  it('is namespaced by key', () => {
    markSeen('recs', ['a'])
    expect(computeNewIds('history', ['a'])).toEqual(new Set(['a']))
  })
})

describe('hasVisited', () => {
  it('is false before anything was recorded for the key and true after', () => {
    expect(hasVisited('toread')).toBe(false)
    markSeen('toread', ['a'])
    expect(hasVisited('toread')).toBe(true)
    expect(hasVisited('recs')).toBe(false)
  })
  it('records a visit to an empty list, so what arrives later is new', () => {
    markSeen('toread', [])
    expect(hasVisited('toread')).toBe(true)
    expect(computeNewIds('toread', ['a'])).toEqual(new Set(['a']))
  })
})
