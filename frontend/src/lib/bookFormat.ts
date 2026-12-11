import type { BookFormat } from '../api/client'

/** The app's four formats, in display order. (Here rather than in api/client so a
 *  component can list them without loading the network client.) */
export const BOOK_FORMATS: readonly BookFormat[] = ['ebook', 'audiobook', 'paperback', 'hardcover']

const LABELS: Record<BookFormat, string> = {
  ebook: 'Ebook',
  audiobook: 'Audiobook',
  paperback: 'Paperback',
  hardcover: 'Hardcover',
}

export function formatLabel(format: BookFormat): string {
  return LABELS[format]
}

/** A server timestamp as the YYYY-MM-DD it was on the reader's own calendar. */
export function localDate(iso: string): string {
  return todayLocal(new Date(iso))
}

/** Today as YYYY-MM-DD on the reader's own calendar. (`toISOString` would give the UTC
 *  date, which is already tomorrow for a reader west of Greenwich in the evening.) */
export function todayLocal(now: Date = new Date()): string {
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${now.getFullYear()}-${month}-${day}`
}
