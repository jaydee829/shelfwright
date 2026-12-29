import type { Ranked } from '../api/client'

export const MIN_PX = 14
export const LARGE_PX = 34 // size at/above which a word also gets bold weight

const MAX_FACTOR = 0.11
const MAX_FLOOR = 36
const MAX_CEIL = 60

const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, n))

/** Largest font size, derived from container width so it shrinks on mobile. */
export function maxPx(width: number): number {
  return clamp(Math.round(width * MAX_FACTOR), MAX_FLOOR, MAX_CEIL)
}

/** What a word is sized by: its weight when the list carries one (the signature tropes, ranked
 * by the server, GH #257), otherwise its count. */
export function sizeValue(word: Ranked): number {
  return word.weight ?? word.count
}

/** Count -> px in proportion to the largest count, from a legible floor to a width-responsive
 * cap. Anchoring on the smallest count instead (the earlier rule) squeezed every word below a
 * runaway leader to the floor (GH #265). */
export function sizeFor(count: number, largest: number, width: number): number {
  return sizeUnder(count, largest, maxPx(width))
}

function sizeUnder(count: number, largest: number, cap: number): number {
  const share = largest > 0 ? clamp(count / largest, 0, 1) : 0
  return MIN_PX + share * (cap - MIN_PX)
}

// Literata's average glyph is about 0.55em wide; FIT leaves room for the spiral to place it.
const GLYPH_EM = 0.55
const FIT = 0.85

/** Shrinks a size until the word fits the box along the direction it is drawn. The layout
 * drops a word that cannot be placed, and a long frequent label ("Third-Person Limited")
 * is the one that would not fit at its frequency's size. Never below MIN_PX. */
export function fitPx(
  text: string,
  size: number,
  width: number,
  height: number,
  rotate: 0 | 90 = rotateFor(text),
  fit: number = FIT,
): number {
  const extent = rotate === 90 ? height : width
  const widest = (extent * fit) / (Math.max(text.length, 1) * GLYPH_EM)
  return Math.max(MIN_PX, Math.min(size, widest))
}

/** Deterministic 32-bit FNV-1a-style string hash. */
export function hashString(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return h >>> 0
}

/** ~30% of words land vertical (90 deg), deterministically per word text. */
export function rotateFor(text: string): 0 | 90 {
  return hashString(text) % 10 < 3 ? 90 : 0
}

const ASPECT = 0.6
// Below this cloud width (phones; a 412 px phone gives 380) the phone rules apply. A 6-word
// label at the floor size spans most of a phone cloud, so it needs a free row of its own.
export const NARROW_PX = 600
const NARROW_ASPECT = 1.0
// A vertical word needs a free column, and d3-cloud fills a cloud in rows: placed late, a
// vertical word is the likeliest to be dropped. Long labels never stand up; on a phone,
// where the columns are shortest, no word does (measured in the QC harness).
const SHORT_CHARS = 12

/** Cloud height: taller on a phone, so every word has room to be placed (GH #265). */
export function cloudHeight(width: number): number {
  return Math.round(width * (width < NARROW_PX ? NARROW_ASPECT : ASPECT))
}

/** The per-word rotation for short words; long labels, and every word on a phone, lie flat. */
export function orientationFor(text: string, width: number): 0 | 90 {
  if (width < NARROW_PX || text.length > SHORT_CHARS) return 0
  return rotateFor(text)
}

// d3-cloud places words largest first, so only the top word meets an empty cloud. A word
// stretched to 85% of the cloud and placed later needs a whole free row or column: on a
// desktop those words are held to a shorter run. Not on a phone: there a long label is
// already near the floor, and shrinking it further only moves it to the end of the
// placement order, where the cloud is fullest (measured in the QC harness).
const FIT_LATER = 0.6
// Share of the cloud the words may cover. Past it, words are dropped however they are drawn:
// a flat list of 20 style tags at the full cap covered 0.83 of a phone cloud and lost 4.
const AREA_BUDGET = 0.6
const LINE_EM = 1.1

export type Placement = { size: number; rotate: 0 | 90 }
export type CloudPlan = { height: number; placements: Map<string, Placement> }

function placeUnder(words: Ranked[], width: number, height: number, cap: number): Map<string, Placement> {
  // Spread is safe here: a cloud holds at most a few hundred words, far below the call-stack limit.
  const largest = Math.max(...words.map(sizeValue))
  const placements = new Map<string, Placement>()
  let top = Infinity
  words.forEach((w, rank) => {
    const rotate = orientationFor(w.name, width)
    const fit = rank > 0 && width >= NARROW_PX ? FIT_LATER : FIT
    const fitted = fitPx(w.name, sizeUnder(sizeValue(w), largest, cap), width, height, rotate, fit)
    // A long top label is shrunk to fit; nothing below it may then outgrow it, or the cloud
    // would read as if another word led. Equal sizes also keep d3-cloud's (stable) largest-
    // first order, so the top word is placed first, on an empty board.
    const size = Math.min(top, fitted)
    if (rank === 0) top = size
    placements.set(w.name, { size, rotate })
  })
  return placements
}

function coverage(placements: Map<string, Placement>, width: number, height: number): number {
  let area = 0
  for (const [text, { size, rotate }] of placements) {
    const extent = rotate === 90 ? height : width
    const run = text.length * GLYPH_EM * size
    // A label longer than half the cloud cannot share its row (or column) with another
    // sizeable word, so it uses the whole of it.
    area += (run > extent / 2 ? extent : run) * LINE_EM * size
  }
  return area / (width * height)
}

/** Height, and each word's font size and rotation, for a cloud of `width` px. `words` are in
 * rank order (most frequent first), as `prepareCloudWords` returns them. Sizes follow
 * `sizeFor`; when the words would cover more of the cloud than it can hold, the cap is
 * lowered (the floor stays) until they fit, so the sizes stay proportional to count. */
export function planCloud(words: Ranked[], width: number): CloudPlan {
  const height = cloudHeight(width)
  let lo = MIN_PX
  let hi = maxPx(width)
  let placements = placeUnder(words, width, height, hi)
  if (coverage(placements, width, height) > AREA_BUDGET) {
    for (let i = 0; i < 12; i++) {
      const mid = (lo + hi) / 2
      if (coverage(placeUnder(words, width, height, mid), width, height) > AREA_BUDGET) hi = mid
      else lo = mid
    }
    placements = placeUnder(words, width, height, lo)
  }
  return { height, placements }
}

const TRIM_MARGIN = 8

/** The band of a phone cloud to draw: its words' vertical extent (`top`/`extent` measured
 * around the cloud's centre) plus a margin, within the cloud. d3-cloud packs words around
 * the centre, so the height that gives every word room to be placed would otherwise show as
 * empty bands above and below them. */
export function trimmedBand(top: number, extent: number, height: number): { y: number; height: number } {
  const y = Math.max(0, Math.floor(height / 2 + top - TRIM_MARGIN))
  const bottom = Math.min(height, Math.ceil(height / 2 + top + extent + TRIM_MARGIN))
  return { y, height: bottom - y }
}

/** Cycles the categorical palette so every word (incl. the smallest) stays readable. */
export function colorClass(index: number): string {
  return `cat-${(index % 6) + 1}`
}
