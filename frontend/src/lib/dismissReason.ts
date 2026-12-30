/* #372 mock-up: the words and choices of the optional reason after "Not for me", as the design on
 * #372 gives them. Used only by DismissReason, which only the QC harness's mock page renders. */

/** "Something about this one": what the one thing was. Mirrors the design's `dismiss_about`. */
export interface DismissAbout {
  what: 'trope' | 'author' | 'narrator' | 'length'
  name: string
}

export type DismissReasonValue =
  | { reason: 'kind' }
  | { reason: 'read_elsewhere' }
  | { reason: 'one_thing'; about: DismissAbout }

/** What the second row of choices is built from. `tropes` come in the order the design asks:
 *  the ones the Librarian gave as its reason for this pick first, then the book's top ones. */
export interface ReasonBook {
  title: string
  authors: string[]
  tropes: string[]
  /** Only when the catalog has one on an audiobook edition. */
  narrator?: string | null
}

/** Up to three story elements, one choice per author (at most two), the narrator when known,
 *  and "Too long", always. No genres: the kind of book is the first reason. */
export function oneThingChoices(book: ReasonBook): DismissAbout[] {
  return [
    ...book.tropes.slice(0, 3).map((name) => ({ what: 'trope' as const, name })),
    ...book.authors.slice(0, 2).map((name) => ({ what: 'author' as const, name })),
    ...(book.narrator ? [{ what: 'narrator' as const, name: book.narrator }] : []),
    { what: 'length', name: 'Too long' },
  ]
}

/** A one-thing choice as its button reads. One author is "The author"; two need their names. */
export function choiceLabel(about: DismissAbout, authorCount: number): string {
  if (about.what === 'author') return authorCount > 1 ? about.name : 'The author'
  if (about.what === 'narrator') return 'The narrator'
  return about.name
}

/** The line that replaces the chips once a reason is saved. */
export function notedText(value: DismissReasonValue): string {
  if (value.reason === 'kind') return 'Noted: not your kind of book.'
  if (value.reason === 'read_elsewhere') return "Noted: you've read it."
  const { what, name } = value.about
  if (what === 'author') return `Noted: the author, ${name}.`
  if (what === 'narrator') return `Noted: the narrator, ${name}.`
  if (what === 'length') return 'Noted: too long.'
  return `Noted: ${name}.`
}

export const sameReason = (a: DismissReasonValue | null, b: DismissReasonValue | null): boolean =>
  JSON.stringify(a) === JSON.stringify(b)
