import type { Ranked } from '../api/client'

export const MIN_PX = 14
export const EXP = 1.4
export const LARGE_PX = 34 // size at/above which a word also gets bold weight

const MAX_FACTOR = 0.11
const MAX_FLOOR = 36
const MAX_CEIL = 60

const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, n))

/** Largest font size, derived from container width so it shrinks on mobile. */
export function maxPx(width: number): number {
  return clamp(Math.round(width * MAX_FACTOR), MAX_FLOOR, MAX_CEIL)
}

/** Frequency -> px via a power curve with a legible floor and width-responsive cap. */
export function sizeFor(count: number, lo: number, hi: number, width: number): number {
  // Clamp: a count outside [lo, hi] would make norm negative, and a negative base
  // to a fractional power (EXP) is NaN — which would break SVG rendering.
  const norm = hi === lo ? 0.5 : clamp((count - lo) / (hi - lo), 0, 1)
  return MIN_PX + norm ** EXP * (maxPx(width) - MIN_PX)
}

// Literata's average glyph is about 0.55em wide; FIT leaves room for the spiral to place it.
const GLYPH_EM = 0.55
const FIT = 0.85

/** Shrinks a size until the word fits the box along the direction it is drawn. The layout
 * drops a word that cannot be placed, and a long frequent label ("Third-Person Limited")
 * is the one that would not fit at its frequency's size. Never below MIN_PX. */
export function fitPx(text: string, size: number, width: number, height: number): number {
  const extent = rotateFor(text) === 90 ? height : width
  const widest = (extent * FIT) / (Math.max(text.length, 1) * GLYPH_EM)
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

export type Placement = { size: number; rotate: 0 | 90 }
export type CloudPlan = { height: number; placements: Map<string, Placement> }

/** Height, and each word's font size and rotation, for a cloud of `width` px. `words` are in
 * rank order (most frequent first), as `prepareCloudWords` returns them. */
export function planCloud(words: Ranked[], width: number): CloudPlan {
  const height = Math.round(width * ASPECT)
  // Spread is safe here: a cloud holds at most a few hundred words, far below the call-stack limit.
  const counts = words.map((w) => w.count)
  const lo = Math.min(...counts)
  const hi = Math.max(...counts)
  const placements = new Map<string, Placement>()
  for (const w of words) {
    placements.set(w.name, {
      size: fitPx(w.name, sizeFor(w.count, lo, hi, width), width, height),
      rotate: rotateFor(w.name),
    })
  }
  return { height, placements }
}

/** Cycles the categorical palette so every word (incl. the smallest) stays readable. */
export function colorClass(index: number): string {
  return `cat-${(index % 6) + 1}`
}
