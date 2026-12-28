import { useMemo, useState } from 'react'
import type { AuthorStyle, AuthorStyles, StyleAxis, StyleRadar as RadarData } from '../api/client'
import LineIcon from './LineIcon'
import { AXIS_LABEL, drawnAxes, hasShape, OVERLAY_STYLES, type RadarOverlay } from './radarSeries'
import StyleRadar, { Marker } from './StyleRadar'
import './AuthorStyleCompare.css'

const MAX_SELECTED = OVERLAY_STYLES.length
const DEFAULT_SELECTED = 2
const READER_KEY = 'reader'

interface Picked {
  id: string
  /** Style slot held for as long as the author stays picked, so dropping one author never
   * repaints another. */
  slot: number
}

function defaultPicks(authors: AuthorStyle[]): Picked[] {
  return authors
    .filter((a) => a.enough_data)
    .slice(0, DEFAULT_SELECTED)
    .map((a, slot) => ({ id: a.author_id, slot }))
}

function books(n: number) {
  return `${n} ${n === 1 ? 'book' : 'books'}`
}

function listed(parts: string[]) {
  return parts.length < 2 ? parts.join('') : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`
}

/** The drawn spokes that would rest on too few of the author's books (GH #267), each as
 * "Warmth has only 1". Empty when the server sent no counts. */
function thinSpokes(a: AuthorStyle, drawn: StyleAxis[], minAxis: number) {
  const counts = a.axis_work_counts
  if (!counts) return []
  return drawn
    .map((axis) => ({ axis, n: counts[axis] ?? 0 }))
    .filter(({ n }) => n < minAxis)
    .map(({ axis, n }) => `${AXIS_LABEL[axis]} has ${n === 0 ? 'none' : `only ${n}`}`)
}

function whyNoShape(a: AuthorStyle, minTagged: number, minAxis: number, drawn: StyleAxis[]) {
  if (a.tagged_work_count < minTagged) {
    const has = a.tagged_work_count === 1 ? 'has' : 'have'
    return (
      `Not enough style data for ${a.author} yet: only ${a.tagged_work_count} of the ${books(a.work_count)} ` +
      `you've read by ${a.author} ${has} style tags, and a fair shape needs at least ${minTagged}.`
    )
  }
  const thin = thinSpokes(a, drawn, minAxis)
  if (thin.length > 0) {
    return (
      `Not enough style data for ${a.author} yet: each spoke of the chart needs at least ${minAxis} of your ` +
      `books by them tagged on its scale. ${listed(thin)}.`
    )
  }
  return `Not enough style data for ${a.author} yet: their tagged books don't cover every spoke of the chart.`
}

function Swatch({ slot }: { slot: number | null }) {
  if (slot === null) {
    return (
      <svg className="legend-swatch radar-shape-swatch" width="28" height="14" aria-hidden="true">
        <rect x="2" y="2" width="24" height="10" rx="2" />
      </svg>
    )
  }
  const style = OVERLAY_STYLES[slot]
  return (
    <svg className={`legend-swatch ${style.className}`} width="28" height="14" aria-hidden="true">
      <line x1="1" y1="7" x2="27" y2="7" stroke="currentColor" strokeWidth="2" strokeDasharray={style.dash} />
      <Marker shape={style.marker} cx={14} cy={7} />
    </svg>
  )
}

function LegendToggle({
  label, slot, shown, onToggle,
}: { label: string; slot: number | null; shown: boolean; onToggle: () => void }) {
  return (
    <li>
      <button type="button" className="legend-toggle" aria-pressed={shown} onClick={onToggle}>
        <span className="legend-check" aria-hidden="true">{shown && <LineIcon name="check" size={14} />}</span>
        <Swatch slot={slot} />
        <span className="legend-label">{label}</span>
      </button>
    </li>
  )
}

export default function AuthorStyleCompare({
  radar,
  authorStyles,
}: {
  radar?: RadarData
  authorStyles?: AuthorStyles
}) {
  const authors = useMemo(() => authorStyles?.authors ?? [], [authorStyles])
  const minTagged = authorStyles?.min_tagged_works ?? 3
  const minAxis = authorStyles?.min_axis_works ?? minTagged
  const [picked, setPicked] = useState<Picked[]>(() => defaultPicks(authors))
  const [hidden, setHidden] = useState<Set<string>>(() => new Set())

  const byId = useMemo(() => new Map(authors.map((a) => [a.author_id, a])), [authors])
  const pickedAuthors = picked.flatMap((p) => {
    const a = byId.get(p.id)
    return a ? [{ ...p, author: a }] : []
  })
  const drawable = pickedAuthors.filter((p) => p.author.scores !== null)
  const lacking = pickedAuthors.filter((p) => p.author.scores === null)

  const overlays: RadarOverlay[] = drawable
    .filter((p) => !hidden.has(p.id))
    .map((p) => ({ key: `author-${p.slot}`, label: p.author.author, scores: p.author.scores as RadarData, slot: p.slot }))

  if (!hasShape(radar)) return <StyleRadar radar={radar} />

  const toggleHidden = (key: string) =>
    setHidden((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })

  const togglePicked = (id: string) =>
    setPicked((prev) => {
      if (prev.some((p) => p.id === id)) return prev.filter((p) => p.id !== id)
      const used = new Set(prev.map((p) => p.slot))
      const slot = [...OVERLAY_STYLES.keys()].find((s) => !used.has(s))
      return slot === undefined ? prev : [...prev, { id, slot }]
    })

  const full = picked.length >= MAX_SELECTED

  return (
    <div className="author-compare">
      {authors.length > 0 && (
        <fieldset className="author-picker">
          <legend>Compare with your top authors</legend>
          <p className="author-picker-hint">Pick up to {MAX_SELECTED}. Your most-read authors, by books read.</p>
          <div className="author-picker-options">
            {authors.map((a) => {
              const checked = picked.some((p) => p.id === a.author_id)
              return (
                <label key={a.author_id} className={`author-option${checked ? ' is-checked' : ''}`}>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!checked && full}
                    onChange={() => togglePicked(a.author_id)}
                  />
                  <span className="author-option-name">{a.author}</span>
                  <span className="author-option-meta">
                    {books(a.work_count)}
                    {!a.enough_data && <span className="author-option-flag"> · not enough style data</span>}
                  </span>
                </label>
              )
            })}
          </div>
        </fieldset>
      )}

      <StyleRadar radar={radar} overlays={overlays} showReader={!hidden.has(READER_KEY)} />

      <ul className="radar-legend" aria-label="Chart legend: select an entry to show or hide it">
        <LegendToggle
          label="Your reading (all books)"
          slot={null}
          shown={!hidden.has(READER_KEY)}
          onToggle={() => toggleHidden(READER_KEY)}
        />
        {drawable.map((p) => (
          <LegendToggle
            key={p.id}
            label={p.author.author}
            slot={p.slot}
            shown={!hidden.has(p.id)}
            onToggle={() => toggleHidden(p.id)}
          />
        ))}
      </ul>

      {lacking.map((p) => (
        <p key={p.id} className="author-lacking" role="status">
          {whyNoShape(p.author, minTagged, minAxis, drawnAxes(radar))}
        </p>
      ))}

      {authors.length === 0 && (
        <p className="muted author-compare-empty">
          Once you've read a few books by the same author, you can compare their style with yours here.
        </p>
      )}

      <p className="radar-caption">
        Each spoke is one style scale. The centre is the low end of each scale (slow-burn pace, spare prose,
        light themes, plot-focused, serious, clinical, plain words, minimal setting) and the rim is the high
        end (fast-paced, ornate, philosophical, deeply interior, comedic, intimate, erudite, expansive). A point
        is the average across your books that have style tags; an author's shape uses only your books by them.
      </p>
    </div>
  )
}
