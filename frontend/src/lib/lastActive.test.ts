import { describe, expect, it } from 'vitest'
import { lastActiveLabel } from './lastActive'

// Local times: the label counts calendar days where the reader is, not 24-hour blocks.
const at = (y: number, m: number, d: number, h = 12, min = 0) => new Date(y, m - 1, d, h, min)

describe('lastActiveLabel', () => {
  const now = at(2026, 6, 15, 9, 30)

  it.each([
    ['earlier the same day', at(2026, 6, 15, 0, 5), 'from earlier today'],
    ['late the evening before, under a day ago', at(2026, 6, 14, 22, 0), 'from yesterday'],
    ['the morning before, over a day ago', at(2026, 6, 14, 8, 0), 'from yesterday'],
    ['two calendar days back', at(2026, 6, 13, 23, 59), 'from 2 days ago'],
    ['six days back', at(2026, 6, 9, 10, 0), 'from 6 days ago'],
    ['across a month end', at(2026, 5, 31, 10, 0), 'from 15 days ago'],
  ])('%s', (_label, then, expected) => {
    expect(lastActiveLabel(then.toISOString(), now)).toBe(expected)
  })

  it('treats a time a moment ahead of the device clock as today', () => {
    expect(lastActiveLabel(at(2026, 6, 15, 9, 31).toISOString(), now)).toBe('from earlier today')
  })

  it('says nothing for an unreadable time', () => {
    expect(lastActiveLabel('not a date', now)).toBe('')
  })
})
