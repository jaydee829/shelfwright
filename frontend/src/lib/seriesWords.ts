import type { SeriesOnScreen } from '../api/client'

const NO_BREAK = '\u00a0'

/** "City Watch #1", with a space that keeps the last word of the name and the number on one line. */
export function seriesInShort({ name, number }: SeriesOnScreen): string {
  return number === null ? name : `${name}${NO_BREAK}#${number}`
}

/** "City Watch, number 1; Discworld, number 8", for a screen reader, which may say "#1" as "hash one" or
 *  leave the "#" out. */
export function seriesInWords(series: SeriesOnScreen[]): string {
  return series
    .map(({ name, number }) => {
      if (number === null) return name
      const [first, last] = number.split('-')
      return last ? `${name}, numbers ${first} to ${last}` : `${name}, number ${number}`
    })
    .join('; ')
}
