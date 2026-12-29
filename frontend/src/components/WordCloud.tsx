import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useWordCloud, type Word } from '@isoterik/react-word-cloud'
import type { Ranked } from '../api/client'
import { prepareCloudWords, type CloudWord } from './wordCloudText'
import { LARGE_PX, MIN_PX, NARROW_PX, colorClass, planCloud, sizeValue, trimmedBand } from './wordCloudLayout'
import './WordCloud.css'

// d3-cloud measures glyphs on a canvas using this exact string before render.
// Keep in sync with `.word-cloud text { font-family }` (var(--font-display)) in WordCloud.css.
const FONT = "'Literata Variable', Georgia, serif"
// Only where ResizeObserver is missing (jsdom); a browser always lays out at the measured width.
const DEFAULT_WIDTH = 600
// Each relayout starts a d3-cloud run that cannot be cancelled, so a drag-resize waits for
// the width to settle instead of starting one run per frame.
const RESIZE_SETTLE_MS = 150

/** A compact, rotated, frequency-accentuated word cloud. Runs the d3-cloud
 * "Wordle" layout via useWordCloud and renders the SVG <text> itself so color
 * (--cat-* palette), font, and light/dark theming stay under CSS control.
 * Shared by the trope cloud and the style cloud.
 *
 * `ranking` names what the order means in the accessible summary ("Most frequent" unless the
 * caller ranks by something else, as the signature tropes do, GH #257). `describeCount`, when
 * given, says what a word's count is: it follows each of the summary's leading entries and is the
 * hover text of every drawn word. When the items carry a weight the summary counts and names the
 * items themselves (`noun`, e.g. "trope"), not the words their names are split into, and each
 * word's hover names its whole item. */
export default function WordCloud({
  items,
  ranking = 'Most frequent',
  noun = 'word',
  describeCount,
}: {
  items: Ranked[]
  ranking?: string
  noun?: string
  describeCount?: (count: number) => string
}) {
  const words = useMemo(() => prepareCloudWords(items), [items])
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState<number | null>(() =>
    typeof ResizeObserver === 'undefined' ? DEFAULT_WIDTH : null,
  )
  const measured = useRef(false)
  const empty = words.length === 0

  useEffect(() => {
    const el = ref.current
    if (!el || typeof ResizeObserver === 'undefined') return
    let timer: ReturnType<typeof setTimeout> | undefined
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width
      // A hidden or not-yet-laid-out container reports 0; keep waiting for a real width.
      if (!w || w <= 0) return
      // Round: d3-cloud measures glyphs on a canvas, and sub-pixel widths drift
      // the measurement vs. the SVG render (overlap).
      const next = Math.round(w)
      clearTimeout(timer)
      if (measured.current) {
        timer = setTimeout(() => setWidth(next), RESIZE_SETTLE_MS)
      } else {
        measured.current = true
        setWidth(next)
      }
    })
    ro.observe(el)
    return () => {
      clearTimeout(timer)
      ro.disconnect()
    }
    // `empty`: the container only exists once there are words, so observe it when it appears.
  }, [empty])

  if (empty) return null

  const label = summary(items, words, ranking, noun, describeCount)
  // useWordCloud@1.3.0 ignores new inputs while a layout is running (its effect bails on
  // `isLoading`), so a width or word change that lands mid-layout would leave the old layout
  // drawn into the new canvas — the phone cut-off of #255. Keying the layout on its inputs
  // gives every change a fresh hook that lays out exactly what it was given.
  const layoutKey = `${width}|${words.map((w) => `${w.name}:${sizeValue(w)}`).join('|')}`

  return (
    <div className="word-cloud" ref={ref} role="img" aria-label={label}>
      {width !== null && <CloudLayout key={layoutKey} words={words} width={width} describeCount={describeCount} />}
    </div>
  )
}

function summary(
  items: Ranked[],
  words: CloudWord[],
  ranking: string,
  noun: string,
  describeCount?: (count: number) => string,
): string {
  if (items.some((item) => item.weight !== undefined)) {
    // A name may hold commas or brackets of its own; the count follows a comma, entries a semicolon.
    const entries = items.slice(0, 3).map((item) => (describeCount ? `${item.name}, ${describeCount(item.count)}` : item.name))
    const more = items.length > 3 ? `; and ${items.length - 3} more` : ''
    return `Word cloud of ${items.length} ${noun}${items.length === 1 ? '' : 's'}. ${ranking}: ${entries.join('; ')}${more}.`
  }
  const top = words
    .slice(0, 3)
    .map((w) => (describeCount ? `${w.name} (${describeCount(w.count)})` : w.name))
    .join(', ')
  const more = words.length > 3 ? ` and ${words.length - 3} more` : ''
  return `Word cloud of ${words.length} word${words.length === 1 ? '' : 's'}. ${ranking}: ${top}${more}.`
}

function CloudLayout({
  words,
  width,
  describeCount,
}: {
  words: CloudWord[]
  width: number
  describeCount?: (count: number) => string
}) {
  const { height, placements } = useMemo(() => planCloud(words, width), [words, width])

  // Stabilise every hook input so the d3-cloud layout recomputes only when the words or
  // width actually change — NOT on a theme toggle or unrelated re-render. A fresh function
  // identity here (an inline accessor) would re-trigger the layout effect every render →
  // setState → an infinite "Maximum update depth" loop, and would re-pack (reshuffle) the
  // cloud on every toggle. Stable inputs ⇒ the layout runs once; the colour theme swaps via
  // CSS only. (Spiral placement uses d3-cloud's default RNG — useWordCloud@1.3.0 ignores a
  // `random` option — so the arrangement is fresh per page load, which is fine for a cloud.)
  const cloudWords = useMemo(() => words.map((w) => ({ text: w.name, value: sizeValue(w) })), [words])
  const fontSize = useCallback((word: Word) => placements.get(word.text)?.size ?? MIN_PX, [placements])
  const rotate = useCallback((word: Word) => placements.get(word.text)?.rotate ?? 0, [placements])
  // d3-cloud truncates sizes to whole px; a large word is drawn bold (`.lg`), so it must be
  // measured bold too, or it overruns the room the layout gave it.
  const fontWeight = useCallback(
    (word: Word) => (Math.trunc(placements.get(word.text)?.size ?? MIN_PX) >= LARGE_PX ? '600' : 'normal'),
    [placements],
  )

  const { computedWords = [] } = useWordCloud({
    words: cloudWords,
    width,
    height,
    font: FONT,
    fontWeight,
    fontStyle: 'normal',
    fontSize,
    rotate,
    padding: 1,
    spiral: 'archimedean',
  })

  // Measured after the words render and before paint, so the page never shows the untrimmed
  // cloud. jsdom has no SVG geometry (no getBBox): there the cloud keeps its full height.
  const group = useRef<SVGGElement>(null)
  const [band, setBand] = useState<{ y: number; height: number } | null>(null)
  useLayoutEffect(() => {
    const g = group.current
    if (width >= NARROW_PX || !g || typeof g.getBBox !== 'function' || computedWords.length === 0) return
    const box = g.getBBox()
    const next = trimmedBand(box.y, box.height, height)
    // Same band, same state: `computedWords` can be a fresh array on every render.
    setBand((prev) => (prev && prev.y === next.y && prev.height === next.height ? prev : next))
  }, [computedWords, width, height])

  const colorByText = new Map(words.map((w, i) => [w.name, colorClass(i)]))
  const wordByText = new Map(words.map((w) => [w.name, w]))
  const view = band ?? { y: 0, height }

  return (
    <svg width={width} height={view.height} viewBox={`0 ${view.y} ${width} ${view.height}`} aria-hidden="true">
      <g ref={group} transform={`translate(${width / 2},${height / 2})`}>
        {computedWords.map((w) => (
          <text
            key={w.text}
            className={`${colorByText.get(w.text) ?? 'cat-1'}${w.size >= LARGE_PX ? ' lg' : ''}`}
            textAnchor="middle"
            transform={`translate(${w.x},${w.y}) rotate(${w.rotate})`}
            style={{ fontSize: `${w.size}px`, fontFamily: FONT }}
          >
            {w.text}
            {describeCount && wordByText.has(w.text) && (
              <title>{`${wordByText.get(w.text)!.trope ?? w.text}: ${describeCount(wordByText.get(w.text)!.count)}`}</title>
            )}
          </text>
        ))}
      </g>
    </svg>
  )
}
