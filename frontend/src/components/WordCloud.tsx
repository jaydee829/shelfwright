import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useWordCloud, type Word } from '@isoterik/react-word-cloud'
import type { Ranked } from '../api/client'
import { prepareCloudWords } from './wordCloudText'
import { LARGE_PX, colorClass, fitPx, rotateFor, sizeFor } from './wordCloudLayout'
import './WordCloud.css'

// d3-cloud measures glyphs on a canvas using this exact string before render.
// Keep in sync with `.word-cloud text { font-family }` (var(--font-display)) in WordCloud.css.
const FONT = "'Literata Variable', Georgia, serif"
const ASPECT = 0.6
// Only where ResizeObserver is missing (jsdom); a browser always lays out at the measured width.
const DEFAULT_WIDTH = 600
// Each relayout starts a d3-cloud run that cannot be cancelled, so a drag-resize waits for
// the width to settle instead of starting one run per frame.
const RESIZE_SETTLE_MS = 150

/** A compact, rotated, frequency-accentuated word cloud. Runs the d3-cloud
 * "Wordle" layout via useWordCloud and renders the SVG <text> itself so color
 * (--cat-* palette), font, and light/dark theming stay under CSS control.
 * Shared by the trope cloud and the style cloud. */
export default function WordCloud({ items }: { items: Ranked[] }) {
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

  const top = words.slice(0, 3).map((w) => w.name).join(', ')
  const more = words.length > 3 ? ` and ${words.length - 3} more` : ''
  const label = `Word cloud of ${words.length} word${words.length === 1 ? '' : 's'}. Most frequent: ${top}${more}.`
  // useWordCloud@1.3.0 ignores new inputs while a layout is running (its effect bails on
  // `isLoading`), so a width or word change that lands mid-layout would leave the old layout
  // drawn into the new canvas — the phone cut-off of #255. Keying the layout on its inputs
  // gives every change a fresh hook that lays out exactly what it was given.
  const layoutKey = `${width}|${words.map((w) => `${w.name}:${w.count}`).join('|')}`

  return (
    <div className="word-cloud" ref={ref} role="img" aria-label={label}>
      {width !== null && <CloudLayout key={layoutKey} words={words} width={width} />}
    </div>
  )
}

function CloudLayout({ words, width }: { words: Ranked[]; width: number }) {
  // Spread is safe here: a cloud holds at most a few hundred words, far below the call-stack limit.
  const counts = words.map((w) => w.count)
  const lo = Math.min(...counts)
  const hi = Math.max(...counts)
  const height = Math.round(width * ASPECT)

  // Stabilise every hook input so the d3-cloud layout recomputes only when the words or
  // width actually change — NOT on a theme toggle or unrelated re-render. A fresh function
  // identity here (an inline accessor) would re-trigger the layout effect every render →
  // setState → an infinite "Maximum update depth" loop, and would re-pack (reshuffle) the
  // cloud on every toggle. Stable inputs ⇒ the layout runs once; the colour theme swaps via
  // CSS only. (Spiral placement uses d3-cloud's default RNG — useWordCloud@1.3.0 ignores a
  // `random` option — so the arrangement is fresh per page load, which is fine for a cloud.)
  const cloudWords = useMemo(() => words.map((w) => ({ text: w.name, value: w.count })), [words])
  const fontSize = useCallback(
    (word: Word) => fitPx(word.text, sizeFor(word.value, lo, hi, width), width, height),
    [lo, hi, width, height],
  )
  const rotate = useCallback((word: Word) => rotateFor(word.text), [])

  const { computedWords = [] } = useWordCloud({
    words: cloudWords,
    width,
    height,
    font: FONT,
    fontWeight: 'normal',
    fontStyle: 'normal',
    fontSize,
    rotate,
    padding: 1,
    spiral: 'archimedean',
  })

  const colorByText = new Map(words.map((w, i) => [w.name, colorClass(i)]))

  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <g transform={`translate(${width / 2},${height / 2})`}>
        {computedWords.map((w) => (
          <text
            key={w.text}
            className={`${colorByText.get(w.text) ?? 'cat-1'}${w.size >= LARGE_PX ? ' lg' : ''}`}
            textAnchor="middle"
            transform={`translate(${w.x},${w.y}) rotate(${w.rotate})`}
            style={{ fontSize: `${w.size}px`, fontFamily: FONT }}
          >
            {w.text}
          </text>
        ))}
      </g>
    </svg>
  )
}
