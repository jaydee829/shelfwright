import type { HistoryItem } from '../api/client'
import { seriesInWords } from './seriesWords'

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

export function starCount(n: number): string {
  return plural(n, 'star')
}

/** "2 ratings are not saved yet.", or "answers" when a skip is among them. */
export function notSavedYet(stuck: { skipped: boolean }[]): string {
  const what = stuck.some((s) => s.skipped) ? 'answer' : 'rating'
  return `${plural(stuck.length, `${what} is`, `${what}s are`)} not saved yet.`
}

/** What became of an answer about a book that was deleted elsewhere. */
export function noLongerThere(books: { title: string }[]): string {
  const which = books.length === 1 ? `${books[0].title} is` : `${books.length} books are`
  return `Not saved: ${which} no longer in your History.`
}

const ORDINALS = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth']

export function ordinal(n: number): string {
  if (n >= 1 && n <= ORDINALS.length) return ORDINALS[n - 1]
  const teen = n % 100 >= 11 && n % 100 <= 13
  return `${n}${teen ? 'th' : (['th', 'st', 'nd', 'rd'][n % 10] ?? 'th')}`
}

/** "second read", for a book read more than once; null for a book read once. */
export function readName(entry: HistoryItem): string | null {
  if (!entry.read_number || !entry.read_count || entry.read_count < 2) return null
  return `${ordinal(entry.read_number)} read`
}

export function capitalised(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** The entry's name for a screen reader: two reads of one book share a title. `withSeries` is for a
 *  title that two books share. */
export function entryLabel(entry: HistoryItem, withSeries = false): string {
  const series = withSeries && seriesInWords(entry.series ?? [])
  return [entry.title, series, readName(entry)].filter(Boolean).join(', ')
}

/** The titles that books of different series share ("Omnibus"), now that a title is shown without its
 *  series. Saying the series on every button would be long for the many that need none. */
export function sharedTitles(entries: HistoryItem[]): ReadonlySet<string> {
  const seriesOf = new Map<string, string>()
  const shared = new Set<string>()
  for (const { title, series } of entries) {
    const words = seriesInWords(series ?? [])
    if ((seriesOf.get(title) ?? words) !== words) shared.add(title)
    seriesOf.set(title, words)
  }
  return shared
}

const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
]

/** "June 2026" from YYYY-MM-DD. Read from the text: `new Date('2026-06-01')` is midnight UTC,
 *  which is still May for a reader in the Americas. */
export function monthYear(isoDate: string): string {
  return `${MONTHS[Number(isoDate.slice(5, 7)) - 1]} ${isoDate.slice(0, 4)}`
}

export function articled(noun: string): string {
  return `${/^[aeiou]/i.test(noun) ? 'an' : 'a'} ${noun}`
}
