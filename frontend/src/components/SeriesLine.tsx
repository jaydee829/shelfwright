import type { SeriesOnScreen } from '../api/client'
import { seriesInShort, seriesInWords } from '../lib/seriesWords'
import './SeriesLine.css'

/** A book's series under its author (GH #300): "City Watch #1 · Discworld #8". Which series, in what order
 *  and under what number is the server's choice; this only puts the words together. Nothing for a book in no
 *  series, nor for an answer from a server that does not send them yet. */
export default function SeriesLine({ series }: { series?: SeriesOnScreen[] | null }) {
  if (!series?.length) return null
  return (
    <span className="series-line">
      <span aria-hidden="true">
        {series.map((one, i) => (
          <span key={i} className={i > 0 ? 'series-later' : undefined}>
            {seriesInShort(one)}
            {/* the dot stays with the series before it, so that no line begins with one */}
            {i < series.length - 1 && '\u00a0· '}
          </span>
        ))}
      </span>
      <span className="sr-only">Series: {seriesInWords(series)}</span>
    </span>
  )
}
