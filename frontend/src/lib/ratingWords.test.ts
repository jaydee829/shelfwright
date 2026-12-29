import { describe, expect, it } from 'vitest'
import type { HistoryItem } from '../api/client'
import { articled, entryLabel, monthYear, noLongerThere, notSavedYet, ordinal, plural, readName, starCount } from './ratingWords'

const book = (over: Partial<HistoryItem> = {}): HistoryItem => ({
  id: 'a', title: 'The Lantern Road', authors: ['Odile Varnay'], date_completed: '2026-06-21', rating: null,
  format: 'audiobook', ...over,
})

describe('rating words', () => {
  it('counts in words a sentence can use', () => {
    expect([starCount(1), starCount(4)]).toEqual(['1 star', '4 stars'])
    expect([plural(1, 'book'), plural(0, 'book'), plural(2, 'rating is', 'ratings are')]).toEqual([
      '1 book', '0 books', '2 ratings are',
    ])
  })

  it('calls a skip an answer, not a rating', () => {
    const [rating, skip] = [{ skipped: false }, { skipped: true }]
    expect(notSavedYet([rating])).toBe('1 rating is not saved yet.')
    expect(notSavedYet([rating, rating])).toBe('2 ratings are not saved yet.')
    expect(notSavedYet([skip])).toBe('1 answer is not saved yet.')
    expect(notSavedYet([rating, skip])).toBe('2 answers are not saved yet.')
  })

  it('names one deleted book, and counts more', () => {
    expect(noLongerThere([book()])).toBe('Not saved: The Lantern Road is no longer in your History.')
    expect(noLongerThere([book(), book()])).toBe('Not saved: 2 books are no longer in your History.')
  })

  it.each([
    [1, 'first'], [2, 'second'], [10, 'tenth'], [11, '11th'], [12, '12th'], [13, '13th'],
    [21, '21st'], [22, '22nd'], [23, '23rd'], [101, '101st'], [111, '111th'],
  ])('says %i as "%s"', (n, word) => {
    expect(ordinal(n)).toBe(word)
  })

  it('names the read only of a book read more than once', () => {
    expect(readName(book())).toBeNull()
    expect(readName(book({ read_number: 1, read_count: 1 }))).toBeNull()
    expect(readName(book({ read_number: 2, read_count: 2 }))).toBe('second read')
    expect(entryLabel(book())).toBe('The Lantern Road')
    expect(entryLabel(book({ read_number: 1, read_count: 3 }))).toBe('The Lantern Road, first read')
    const series = [{ name: 'Lanterns', number: '2' }]
    expect(entryLabel(book({ series, read_number: 1, read_count: 3 }), true)).toBe('The Lantern Road, Lanterns, number 2, first read')
    expect(entryLabel(book(), true)).toBe('The Lantern Road')
  })

  it('reads a stored date as a month, whatever the time zone', () => {
    expect(monthYear('2026-12-01')).toBe('December 2026')
    expect(monthYear('2019-01-01')).toBe('January 2019')
  })

  it('puts the right article before a format', () => {
    expect(['ebook', 'audiobook', 'paperback', 'hardcover'].map(articled)).toEqual([
      'an ebook', 'an audiobook', 'a paperback', 'a hardcover',
    ])
  })
})
