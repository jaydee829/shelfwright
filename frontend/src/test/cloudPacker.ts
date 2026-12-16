import type { CloudPlan } from '../components/wordCloudLayout'

// A browserless stand-in for d3-cloud's placement (the copy bundled in
// @isoterik/react-word-cloud@1.3.0), so "no word is dropped" can be unit-tested: jsdom has no
// canvas to measure glyphs. It copies what decides whether a word can be placed at all:
// sizes truncated to whole px, words placed largest first (stable), a start point in the
// middle half, the archimedean spiral and its stopping rule, and the bounds check on the
// sprite box (width rounded up to 32 px, measured at size + 1). Glyphs are 0.52em wide
// (Literata measured 0.48-0.59em per character on the fixture labels, about 0.51 on
// average) and a line's ink 1em tall. Collision is on whole ink rectangles, so it is stricter
// than d3-cloud, which collides pixels and lets words interlock. It leaves out d3-cloud's
// rule that a later word must overlap the rectangle around the words already placed: with
// pixel collision a word can sit inside that rectangle, with rectangle collision it almost
// never can, and the spiral reaches the nearest free spot (beside the placed words) first
// either way. Calibration (2026-12-16): with the pre-#265 plan it drops about as many words
// as the real layout did at 360-412 px, and with the current plan it finds no word that the
// real layout drops. Passing here is evidence, not proof: the QC harness check runs the real
// layout.

const EM = 0.52
const INK = 1.0 // ink height of a mixed-case line, in em
const PADDING = 1

type Box = { x0: number; y0: number; x1: number; y1: number }

/** Deterministic PRNG so a failing seed can be replayed. */
function mulberry32(seed: number): () => number {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const ceil32 = (n: number) => (Math.ceil(n) + 31) >> 5 << 5

/** Packs `words` (rank order) as d3-cloud would; returns the texts it placed. */
export function packCloud(words: string[], plan: CloudPlan, width: number, seed: number): string[] {
  const random = mulberry32(seed)
  const height = plan.height
  const tags = words
    .map((text) => {
      const p = plan.placements.get(text)!
      const size = Math.trunc(p.size)
      const textW = text.length * EM * (size + 1) + 1
      const ink = INK * (size + 1) + 2 * PADDING
      const vertical = p.rotate === 90
      // sprite box: the bounds check uses it; ink: what collides
      const boxW = vertical ? ceil32(2 * size) : ceil32(textW)
      const boxH = vertical ? textW : ink
      const inkW = vertical ? ink : textW + 2 * PADDING
      const inkH = vertical ? textW + 2 * PADDING : ink
      return { text, size, boxW, boxH, inkW, inkH }
    })
    .sort((a, b) => b.size - a.size)

  const placed: Box[] = []
  const names: string[] = []
  const maxDelta = Math.sqrt(width * width + height * height)
  const e = width / height
  for (const tag of tags) {
    const startX = (width * (random() + 0.5)) >> 1
    const startY = (height * (random() + 0.5)) >> 1
    const dt = random() < 0.5 ? 1 : -1
    const bx1 = tag.boxW >> 1
    const by1 = tag.boxH >> 1
    for (let t = 0; ; t += dt) {
      const r = t * 0.1
      const dx = ~~(e * r * Math.cos(r))
      const dy = ~~(r * Math.sin(r))
      if (Math.min(Math.abs(dx), Math.abs(dy)) >= maxDelta) break
      const x = startX + dx
      const y = startY + dy
      if (x - bx1 < 0 || y - by1 < 0 || x + bx1 > width || y + by1 > height) continue
      const ink: Box = { x0: x - tag.inkW / 2, y0: y - tag.inkH / 2, x1: x + tag.inkW / 2, y1: y + tag.inkH / 2 }
      if (placed.some((b) => ink.x0 < b.x1 && ink.x1 > b.x0 && ink.y0 < b.y1 && ink.y1 > b.y0)) continue
      placed.push(ink)
      names.push(tag.text)
      break
    }
  }
  return names
}
