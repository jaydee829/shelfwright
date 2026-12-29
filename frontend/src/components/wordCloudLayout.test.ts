import { describe, expect, it } from 'vitest'
import {
  CLOUD_SHAPES,
  DESKTOP_CLOUD_WIDTH,
  PHONE_CLOUD_WIDTHS,
  RUNAWAY_TROPE_COUNTS,
  SIGNATURE_TROPES,
} from '../test/cloudShapes'
import { packCloud } from '../test/cloudPacker'
import type { Ranked } from '../api/client'
import {
  MIN_PX,
  colorClass,
  fitPx,
  hashString,
  maxPx,
  planCloud,
  rotateFor,
  sizeFor,
  trimmedBand,
  type CloudPlan,
} from './wordCloudLayout'
import { prepareCloudWords } from './wordCloudText'

describe('fitPx (a long label is shrunk to fit, never dropped)', () => {
  const horizontal = 'Stream of Consciousness' // 23 characters
  const vertical = 'Distinct Character Voices' // 25 characters

  it('rests on these labels being drawn one each way', () => {
    expect(rotateFor(horizontal)).toBe(0)
    expect(rotateFor(vertical)).toBe(90)
  })

  it.each([
    ['a short word keeps its size', 'Dark', 50, 600, 360, 50],
    ['a long horizontal label is capped by the width', horizontal, 50, 390, 234, (390 * 0.85) / (23 * 0.55)],
    ['a long horizontal label that fits is left alone', horizontal, 30, 1100, 660, 30],
    ['a vertical label is capped by the height', vertical, 40, 600, 360, (360 * 0.85) / (25 * 0.55)],
    ['never below the legible floor', vertical, 40, 200, 120, MIN_PX],
    ['an empty label does not divide by zero', '', 20, 600, 360, 20],
  ])('%s', (_name, text, size, width, height, expected) => {
    expect(fitPx(text, size, width, height)).toBeCloseTo(expected)
  })
})

describe('maxPx (width-responsive ceiling)', () => {
  it('shrinks on narrow widths and caps on wide ones', () => {
    expect(maxPx(200)).toBe(36) // floor
    expect(maxPx(375)).toBe(41) // round(375*0.11)=41
    expect(maxPx(1280)).toBe(60) // cap
  })
})

describe('sizeFor (proportional to count)', () => {
  // d3-cloud truncates each size to whole px (`~~fontSize(d)`), so these are the drawn sizes.
  it('gives the runaway counts the sizes in GH #265 on a 772 px desktop cloud', () => {
    const sizes = RUNAWAY_TROPE_COUNTS.map((c) => Math.trunc(sizeFor(c, 200, 772)))
    expect(sizes).toEqual([60, 30, 27, 27, 26, 26, 25, 25, 24, 24])
  })

  it('puts the largest count at the width-responsive cap', () => {
    expect(sizeFor(20, 20, 1280)).toBeCloseTo(60)
    expect(sizeFor(20, 20, 358)).toBeCloseTo(maxPx(358))
  })

  it('is proportional to count, not anchored on the smallest one', () => {
    expect(sizeFor(10, 20, 1280)).toBeCloseTo(MIN_PX + 0.5 * (60 - MIN_PX))
    expect(sizeFor(19, 20, 1280)).toBeCloseTo(MIN_PX + 0.95 * (60 - MIN_PX))
  })

  it('clamps a count outside 0..largest and survives an empty largest', () => {
    expect(sizeFor(100, 20, 1280)).toBeCloseTo(60)
    expect(sizeFor(-3, 20, 1280)).toBeCloseTo(MIN_PX)
    expect(sizeFor(0, 0, 1280)).toBeCloseTo(MIN_PX)
  })
})

describe('planCloud sizes words that carry a weight by it (GH #257)', () => {
  const words = prepareCloudWords(SIGNATURE_TROPES)

  it.each([DESKTOP_CLOUD_WIDTH, ...PHONE_CLOUD_WIDTHS])('steps down by weight, not by count, at %i px', (width) => {
    // Short names, so that no word is shrunk to fit its row: what is left is the size rule.
    const short = SIGNATURE_TROPES.map((t, i) => ({ ...t, name: `Trope ${i}` }))
    const shortPlan = planCloud(short, width)
    const sizes = short.map((w) => shortPlan.placements.get(w.name)!.size)
    for (let i = 1; i < sizes.length; i++) expect(sizes[i], short[i].name).toBeLessThan(sizes[i - 1])
    // The real labels: the first is drawn largest, and the trope on the most books, ninth, is
    // drawn smaller than by count, which would have made it the largest.
    const plan = planCloud(words, width)
    const top = plan.placements.get(words[0].name)!.size
    for (const w of words) expect(plan.placements.get(w.name)!.size, w.name).toBeLessThanOrEqual(top)
    const mostBooks = words.reduce((a, b) => (b.count > a.count ? b : a))
    expect(words.indexOf(mostBooks)).toBe(8)
    expect(plan.placements.get(mostBooks.name)!.size).toBeLessThan(top)
    const counted = prepareCloudWords(SIGNATURE_TROPES.map(({ name, count }) => ({ name, count })))
    expect(counted[0].name).toBe(mostBooks.name)
  })

  it('sizes the words in proportion to their weights on a wide cloud', () => {
    const short = prepareCloudWords([
      { name: 'Heist', count: 3, weight: 1 },
      { name: 'Spies', count: 9, weight: 0.5 },
      { name: 'Ruse', count: 4, weight: 0.25 },
    ])
    const plan = planCloud(short, 1280)
    expect(plan.placements.get('Heist')!.size).toBeCloseTo(sizeFor(1, 1, 1280))
    expect(plan.placements.get('Spies')!.size).toBeCloseTo(sizeFor(0.5, 1, 1280))
    expect(plan.placements.get('Ruse')!.size).toBeCloseTo(sizeFor(0.25, 1, 1280))
  })

  it('keeps sizing a word with no weight by its count (the style cloud)', () => {
    const styles = prepareCloudWords([
      { name: 'Dark', count: 10 },
      { name: 'Lyrical', count: 5 },
    ])
    const plan = planCloud(styles, DESKTOP_CLOUD_WIDTH)
    expect(plan.placements.get('Lyrical')!.size).toBeCloseTo(sizeFor(5, 10, DESKTOP_CLOUD_WIDTH))
  })
})

const shapes = Object.entries(CLOUD_SHAPES).flatMap(([shape, { tropes, styles }]) => [
  { name: `${shape} tropes`, words: prepareCloudWords(tropes) },
  { name: `${shape} styles`, words: prepareCloudWords(styles) },
])
const phoneCases = shapes.flatMap((s) => PHONE_CLOUD_WIDTHS.map((width) => ({ ...s, width })))

describe('planCloud on a desktop', () => {
  it.each(shapes)('$name: 0.6 tall; short words rotated by the per-word hash, long labels flat', ({ words }) => {
    const plan = planCloud(words, DESKTOP_CLOUD_WIDTH)
    expect(plan.height).toBe(Math.round(DESKTOP_CLOUD_WIDTH * 0.6))
    for (const w of words) {
      const expected = w.name.length > 12 ? 0 : rotateFor(w.name)
      expect(plan.placements.get(w.name)?.rotate, w.name).toBe(expected)
    }
  })
})

describe('planCloud on a phone (GH #265)', () => {
  it.each(phoneCases)('$name at $width px: the cloud is taller than the desktop proportion', ({ words, width }) => {
    expect(planCloud(words, width).height).toBeGreaterThan(Math.round(width * 0.6))
  })

  it.each(phoneCases)('$name at $width px: every word lies flat', ({ words, width }) => {
    const plan = planCloud(words, width)
    for (const w of words) expect(plan.placements.get(w.name)?.rotate, w.name).toBe(0)
  })

  it.each([...phoneCases, ...shapes.map((s) => ({ ...s, width: DESKTOP_CLOUD_WIDTH }))])(
    '$name at $width px: no word is drawn larger than the top-ranked one',
    ({ words, width }) => {
      const plan = planCloud(words, width)
      const top = Math.trunc(plan.placements.get(words[0].name)!.size)
      for (const w of words) expect(Math.trunc(plan.placements.get(w.name)!.size), w.name).toBeLessThanOrEqual(top)
    },
  )

  it.each(phoneCases)('$name at $width px: every word is placed (packing model)', ({ words, width }) => {
    expect(structurallyDropped(words, planCloud(words, width), width)).toEqual([])
  })
})

// The bug in GH #265 was structural: the same words were dropped on every load. The packing
// model collides whole rectangles where d3-cloud collides pixels, so now and then it misses a
// spot the real layout finds; a word counts as dropped when the model drops it in two or more
// of eight seeded packings.
function structurallyDropped(words: Ranked[], plan: CloudPlan, width: number): string[] {
  const names = words.map((w) => w.name)
  const misses = new Map<string, number>()
  for (let seed = 1; seed <= 8; seed++) {
    const placed = new Set(packCloud(names, plan, width, seed))
    for (const n of names) if (!placed.has(n)) misses.set(n, (misses.get(n) ?? 0) + 1)
  }
  return names.filter((n) => (misses.get(n) ?? 0) >= 2)
}

// The plan before GH #265: smallest-to-largest power curve, 0.6 tall, per-word hash rotation,
// every word fitted to 85% of the cloud. The QC harness measured it dropping 3 of the flat
// tropes, 4 of the long-label tropes and 9 and 4 of the flat and long-label style tags on a
// 390 px phone.
function pre265Plan(words: Ranked[], width: number): CloudPlan {
  const height = Math.round(width * 0.6)
  const counts = words.map((w) => w.count)
  const [lo, hi] = [Math.min(...counts), Math.max(...counts)]
  const placements = new Map(
    words.map((w) => {
      const size = MIN_PX + ((w.count - lo) / (hi - lo)) ** 1.4 * (maxPx(width) - MIN_PX)
      return [w.name, { size: fitPx(w.name, size, width, height), rotate: rotateFor(w.name) }] as const
    }),
  )
  return { height, placements }
}

describe('packCloud (the packing model can fail)', () => {
  it('drops words that cannot fit', () => {
    const words = CLOUD_SHAPES.flat.styles.map((w) => w.name)
    const placements = new Map(words.map((n) => [n, { size: 40, rotate: 0 as const }]))
    expect(packCloud(words, { height: 120, placements }, 200, 1).length).toBeLessThan(words.length)
  })

  it.each([
    ['flat tropes', CLOUD_SHAPES.flat.tropes],
    ['long tropes', CLOUD_SHAPES.long.tropes],
    ['flat styles', CLOUD_SHAPES.flat.styles],
    ['long styles', CLOUD_SHAPES.long.styles],
  ])('finds words dropped by the pre-#265 plan on a 390 px phone (%s)', (_name, items) => {
    const words = prepareCloudWords(items)
    expect(structurallyDropped(words, pre265Plan(words, 358), 358).length).toBeGreaterThan(0)
  })
})

describe('trimmedBand (a phone cloud drawn only as tall as its words)', () => {
  it.each([
    ['words in the middle get an 8 px margin', -80, 120, 358, { y: 91, height: 136 }],
    ['never above the top of the cloud', -175, 100, 358, { y: 0, height: 112 }],
    ['never below the bottom of the cloud', 100, 75, 358, { y: 271, height: 87 }],
    ['words filling the cloud keep all of it', -179, 358, 358, { y: 0, height: 358 }],
  ])('%s', (_name, top, extent, height, expected) => {
    expect(trimmedBand(top, extent, height)).toEqual(expected)
  })
})

describe('rotateFor (deterministic ~70/30)', () => {
  it('is deterministic and only ever 0 or 90', () => {
    for (const t of ['Found Family', 'Slow Burn', 'Seer', 'Lovers']) {
      const r = rotateFor(t)
      expect([0, 90]).toContain(r)
      expect(rotateFor(t)).toBe(r)
    }
  })
})

describe('hashString', () => {
  it('is deterministic and non-negative', () => {
    expect(hashString('abc')).toBe(hashString('abc'))
    expect(hashString('abc')).toBeGreaterThanOrEqual(0)
  })
})

describe('colorClass', () => {
  it('cycles cat-1..6', () => {
    expect(colorClass(0)).toBe('cat-1')
    expect(colorClass(5)).toBe('cat-6')
    expect(colorClass(6)).toBe('cat-1')
  })
})
