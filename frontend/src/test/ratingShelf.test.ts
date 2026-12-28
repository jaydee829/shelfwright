import { describe, expect, it } from 'vitest'
import type { HistoryItem } from '../api/client'
import { RatingShelf } from './ratingShelf'

// The harness must ask in the server's order (`api/history_reads.py`), or its screenshots show
// something the app does not do. The same rule is held for the server by test_unrated_books_db.py.
const book = (title: string, author: string, date: string, rating: number | null = null): HistoryItem => ({
  id: title, title, authors: [author], date_completed: date, rating, format: 'ebook',
})
const rows = () => [
  book('A1', 'Calder', '2026-12-09'), book('A2', 'Calder', '2026-12-08'), book('A3', 'Calder', '2026-12-07'),
  book('A4', 'Calder', '2026-12-06'), book('B1', 'Holt', '2020-03-01'), book('B2', 'Holt', '2020-02-01'),
  book('B3', 'Holt', '2020-01-01'), book('C1', 'Varnay', '2010-01-01'),
]
const titles = (shelf: RatingShelf) => shelf.ask(20).books.map((b) => b.title)

describe('RatingShelf', () => {
  it.each(['rate', 'skip', 'both'])('keeps the order of the books still to come, whatever is answered: %s', (how) => {
    const shelf = new RatingShelf(rows())
    const order = titles(shelf)
    expect(order).toEqual(['A1', 'B1', 'C1', 'A2', 'B2', 'A3', 'B3', 'A4'])
    order.forEach((title, i) => {
      if (how === 'rate' || (how === 'both' && i % 2 === 0)) shelf.rate(title, 4)
      else shelf.skip(title)
      expect(titles(shelf)).toEqual(order.slice(i + 1))
    })
  })

  it('counts every rated book of an author as a turn', () => {
    const shelf = new RatingShelf([
      book('Two rated', 'Calder', '2026-12-09'), book('r1', 'Calder', '2001-01-01', 3), book('r2', 'Calder', '2002-01-01', 3),
      book('One rated', 'Holt', '2020-01-01'), book('r3', 'Holt', '2003-01-01', 3),
      book('None rated', 'Varnay', '2010-01-01'),
    ])
    expect(titles(shelf)).toEqual(['None rated', 'One rated', 'Two rated'])
  })
})
