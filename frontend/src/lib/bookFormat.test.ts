import { describe, expect, it } from 'vitest'
import { BOOK_FORMATS, formatLabel, todayLocal } from './bookFormat'

describe('bookFormat', () => {
  it('lists the app’s four formats in display order', () => {
    expect(BOOK_FORMATS).toEqual(['ebook', 'audiobook', 'paperback', 'hardcover'])
    expect(BOOK_FORMATS.map(formatLabel)).toEqual(['Ebook', 'Audiobook', 'Paperback', 'Hardcover'])
  })

  it.each([
    [new Date(2026, 11, 10, 0, 0, 1), '2026-12-10'],
    // late evening: the UTC date may already be the 11th, the reader's calendar is not
    [new Date(2026, 11, 10, 23, 59, 59), '2026-12-10'],
    [new Date(2026, 0, 5, 12), '2026-01-05'],
  ])('todayLocal(%s) is the date on the reader’s own calendar', (now, expected) => {
    expect(todayLocal(now)).toBe(expected)
  })
})
