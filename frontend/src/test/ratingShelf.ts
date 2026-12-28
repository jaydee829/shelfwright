import type { BooksToRate, HistoryItem } from '../api/client'

/** A made-up reader's History for the visual QC harness (GH #334): 22 reads of 20 books, most
 *  without a rating, two read twice. Nobody's reading history; the books are real, the tropes
 *  loosely so. */
const read = (
  title: string, authors: string, date: string, format: string, genre: string, tropes: string[],
  rating: number | null = null, number = 1, count = 1,
): Omit<HistoryItem, 'id'> => ({
  title, authors: authors.split(' & '), date_completed: date, format, genre, tropes, rating, notes: null,
  read_number: number, read_count: count,
})

const READS = [
  read('Piranesi', 'Susanna Clarke', '2026-12-14', 'paperback', 'Fantasy', ['Endless house', 'Lost memory', 'Gentle narrator']),
  read('The Thursday Murder Club', 'Richard Osman', '2026-11-29', 'audiobook', 'Mystery', ['Amateur sleuths', 'Found family', 'Village secrets']),
  read('Project Hail Mary', 'Andy Weir', '2026-11-08', 'audiobook', 'Science Fiction', ['Lone problem-solver', 'First contact', 'Unlikely friendship'], 5),
  read('The Obelisk Gate', 'N. K. Jemisin', '2026-10-19', 'ebook', 'Fantasy', ['Broken world', 'Second person', 'Mother and daughter']),
  read('The Fifth Season', 'N. K. Jemisin', '2026-09-27', 'ebook', 'Fantasy', ['Broken world', 'Braided timelines', 'Hidden powers']),
  read('Circe', 'Madeline Miller', '2026-09-06', 'paperback', 'Fantasy', ['Myth retold', 'Exile', 'Finding a voice']),
  read('Murder on the Orient Express', 'Agatha Christie', '2026-08-15', 'paperback', 'Mystery', ['Closed circle', 'Everyone lies', 'Brilliant detective']),
  read('This Is How You Lose the Time War', 'Amal El-Mohtar & Max Gladstone', '2026-07-30', 'hardcover', 'Science Fiction', ['Enemies to lovers', 'Told in letters', 'Time travel']),
  read('The Hobbit', 'J. R. R. Tolkien', '2026-06-21', 'audiobook', 'Fantasy', ['Reluctant hero', 'Quest', 'Dragon hoard'], null, 2, 2),
  read('Pride and Prejudice', 'Jane Austen', '2026-05-17', 'paperback', 'Classics', ['Slow burn', 'Wrong first impressions', 'Sharp wit'], 5, 2, 2),
  read('Station Eleven', 'Emily St. John Mandel', '2026-04-04', 'ebook', 'Science Fiction', ['After the collapse', 'Braided timelines', 'Travelling players']),
  read('The Name of the Rose', 'Umberto Eco', '2026-02-22', 'paperback', 'Mystery', ['Monastery murders', 'Forbidden library', 'Brilliant detective'], 2),
  read('The Immortal Life of Henrietta Lacks', 'Rebecca Skloot', '2025-12-28', 'ebook', 'Nonfiction', ['Family history', 'Science and ethics']),
  read('Dune', 'Frank Herbert', '2025-10-11', 'audiobook', 'Science Fiction', ['Chosen one', 'Desert planet', 'House politics']),
  read('Rebecca', 'Daphne du Maurier', '2025-08-03', 'paperback', 'Gothic', ['Haunted by the past', 'Grand house', 'Unnamed narrator']),
  read('And Then There Were None', 'Agatha Christie', '2025-05-25', 'paperback', 'Mystery', ['Closed circle', 'Island setting', 'Guilty secrets']),
  read('The Martian', 'Andy Weir', '2024-11-16', 'ebook', 'Science Fiction', ['Lone problem-solver', 'Survival', 'Hard science']),
  read('Small Gods', 'Terry Pratchett', '2024-07-07', 'paperback', 'Fantasy', ['Satire', 'Reluctant prophet', 'Gods among us']),
  read('Kindred', 'Octavia E. Butler', '2023-12-30', 'ebook', 'Science Fiction', ['Time travel', 'Family history', 'Survival']),
  read('The Hobbit', 'J. R. R. Tolkien', '2021-03-14', 'paperback', 'Fantasy', ['Reluctant hero', 'Quest', 'Dragon hoard'], null, 1, 2),
  read('Pride and Prejudice', 'Jane Austen', '2018-08-05', 'paperback', 'Classics', ['Slow burn', 'Wrong first impressions', 'Sharp wit'], 3, 1, 2),
  read('The Night Circus', 'Erin Morgenstern', '2017-06-18', 'hardcover', 'Fantasy', ['Duelling magicians', 'Slow burn', 'Dreamlike setting']),
]

/** Answers the rating routes as the server does, over a list held in memory. */
export class RatingShelf {
  #skipped = new Set<string>()
  rows: HistoryItem[]

  /** `rated` and `skipped` books, taken from the front of the queue, are answered already. */
  constructor(rows: HistoryItem[] = RatingShelf.many(), rated = 0, skipped = 0) {
    this.rows = rows
    const given = [4, 3, 5, 4, 2, 4, 5, 3]
    for (let i = 0; i < rated; i++) {
      const [next] = this.ask(1).books
      if (next) this.rate(next.id, given[i % given.length])
    }
    for (let i = 0; i < skipped; i++) {
      const [next] = this.ask(1).books
      if (next) this.skip(next.id)
    }
  }

  static many(): HistoryItem[] {
    return READS.map((r, i) => ({ ...r, id: `r${i}` }))
  }

  #reads(book: HistoryItem): HistoryItem[] {
    return this.rows.filter((r) => r.title === book.title && r.authors[0] === book.authors[0])
  }

  rate(id: string, rating: number | null): HistoryItem | undefined {
    const row = this.rows.find((r) => r.id === id)
    if (!row) return undefined
    if (rating !== null) for (const r of this.#reads(row)) this.#skipped.delete(r.id)
    const updated = { ...row, rating }
    this.rows = this.rows.map((r) => (r.id === id ? updated : r))
    return updated
  }

  skip(id: string): boolean {
    const row = this.rows.find((r) => r.id === id)
    if (row) for (const r of this.#reads(row)) this.#skipped.add(r.id)
    return row !== undefined
  }

  remove(id: string): void {
    this.rows = this.rows.filter((r) => r.id !== id)
  }

  /** The order of `api/history_reads.py`: newest first, one by each author before a second, where
   *  every rated and every skipped book of an author counts as a turn. */
  ask(limit: number, offset = 0, skipped = false): BooksToRate {
    const latest = this.rows.filter((r) => this.#reads(r)[0].id === r.id)
    const isRated = (r: HistoryItem) => this.#reads(r).some((other) => other.rating !== null)
    const turns = new Map<string, number>()
    for (const r of latest) if (isRated(r)) for (const a of r.authors) turns.set(a, (turns.get(a) ?? 0) + 1)
    const open = latest
      .filter((r) => !isRated(r))
      .map((r) => {
        const turn = turns.get(r.authors[0]) ?? 0
        turns.set(r.authors[0], turn + 1)
        return { r, turn }
      })
      .sort((a, b) => a.turn - b.turn || b.r.date_completed!.localeCompare(a.r.date_completed!))
      .map(({ r }) => r)
    const wanted = open.filter((r) => this.#skipped.has(r.id) === skipped)
    const skippedCount = open.filter((r) => this.#skipped.has(r.id)).length
    return {
      rated: latest.length - open.length, unrated: open.length - skippedCount, skipped: skippedCount,
      books: wanted.slice(offset, offset + limit),
    }
  }
}
