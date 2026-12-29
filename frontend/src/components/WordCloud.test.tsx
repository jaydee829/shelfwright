import { act, render, screen } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Ranked } from '../api/client'
import { CLOUD_SHAPES, SIGNATURE_TROPES } from '../test/cloudShapes'
import { LARGE_PX, maxPx, planCloud } from './wordCloudLayout'

// d3-cloud needs a real <canvas>; jsdom can't lay out. The fake keeps the one behaviour of
// useWordCloud@1.3.0 that matters for #255: once a hook instance has started a layout, it
// ignores new inputs (its effect bails while `isLoading`), so whatever width and sizes it
// saw first are the ones it lays out. Each word comes back at the size the accessor gave it.
type HookArgs = {
  words: { text: string; value: number }[]
  width: number
  height: number
  fontSize: (w: { text: string; value: number }) => number
  rotate: (w: { text: string; value: number }) => number
  fontWeight: string | ((w: { text: string; value: number }) => string)
}
const hookCalls: HookArgs[] = []
vi.mock('@isoterik/react-word-cloud', () => ({
  useWordCloud: (args: HookArgs) => {
    const first = useRef<HookArgs | null>(null)
    first.current ??= args
    hookCalls.push(first.current)
    const { words, fontSize, rotate } = first.current
    return {
      computedWords: words.map((w) => ({ ...w, x: 0, y: 0, rotate: rotate(w), size: fontSize(w) })),
      isLoading: false,
    }
  },
}))

import WordCloud from './WordCloud'

// jsdom has no ResizeObserver; this one lets a test say when the container gets a width.
let observers: ResizeObserverCallback[] = []
class FakeResizeObserver {
  private readonly cb: ResizeObserverCallback
  constructor(cb: ResizeObserverCallback) {
    this.cb = cb
  }
  observe() {
    observers.push(this.cb)
  }
  unobserve() {}
  disconnect() {
    observers = observers.filter((c) => c !== this.cb)
  }
}
function resizeTo(width: number) {
  act(() => {
    for (const cb of observers)
      cb([{ contentRect: { width } } as ResizeObserverEntry], {} as ResizeObserver)
  })
}
function settle() {
  act(() => {
    vi.advanceTimersByTime(1000)
  })
}

// The rendered layout must belong to the canvas it is drawn in: no word may be sized for a
// wider canvas than the SVG's viewBox (the phone screenshots in #255 showed a 600px layout
// drawn into a ~330px viewBox, its edges cut off).
function expectLayoutFitsViewBox(container: HTMLElement) {
  const svg = container.querySelector('svg')
  expect(svg).not.toBeNull()
  const viewWidth = Number(svg!.getAttribute('viewBox')!.split(' ')[2])
  const sizes = [...svg!.querySelectorAll('text')].map((t) => parseFloat(t.style.fontSize))
  expect(sizes.length).toBeGreaterThan(0)
  expect(Math.max(...sizes)).toBeLessThanOrEqual(maxPx(viewWidth))
  return viewWidth
}

const many: Ranked[] = [
  { name: 'Found Family', count: 140 },
  ...Array.from({ length: 119 }, (_, i) => ({
    name: `Unreliable Narrator Reveals the Truth ${i}`,
    count: Math.max(1, 60 - i),
  })),
]

describe('WordCloud', () => {
  it('exposes an accessible summary of the preprocessed words', () => {
    render(
      <WordCloud
        items={[
          { name: 'The Seer', count: 10 },
          { name: 'Enemies / Lovers', count: 6 },
        ]}
      />,
    )
    const label = screen.getByRole('img').getAttribute('aria-label') ?? ''
    expect(label).toContain('Seer')
    expect(label).toContain('Enemies')
    expect(label).toContain('Lovers')
    expect(label).not.toContain('The Seer')
  })

  it('reports the merged word count (split + summed duplicates)', () => {
    render(
      <WordCloud
        items={[
          { name: 'Alpha / Beta', count: 5 },
          { name: 'Beta', count: 2 },
        ]}
      />,
    )
    // 'Alpha' (5) and 'Beta' (5+2=7) -> 2 distinct words
    expect(screen.getByRole('img').getAttribute('aria-label')).toContain('Word cloud of 2 words')
  })

  it('says the style cloud’s words are the most frequent, by default', () => {
    render(<WordCloud items={[{ name: 'Dark', count: 9 }, { name: 'Lyrical', count: 3 }]} />)
    expect(screen.getByRole('img').getAttribute('aria-label')).toBe(
      'Word cloud of 2 words. Most frequent: Dark, Lyrical.',
    )
  })

  it('says what a ranked cloud’s words are, in its order, with the books each is on (GH #257)', () => {
    const { container } = render(
      <WordCloud
        items={SIGNATURE_TROPES}
        ranking="Most distinctive"
        noun="trope"
        describeCount={(n) => `on ${n} of your books`}
      />,
    )
    expect(screen.getByRole('img').getAttribute('aria-label')).toBe(
      'Word cloud of 10 tropes. Most distinctive: Found Family, on 3 of your books; ' +
        'Enemies to Lovers, on 3 of your books; Unreliable Narrator Reveals the Truth, on 4 of your books;' +
        ' and 7 more.',
    )
    expect(screen.getByRole('img').getAttribute('aria-label')).not.toMatch(/frequent/i)
    // Each drawn word names its books on hover.
    const titles = [...container.querySelectorAll('svg text title')].map((t) => t.textContent)
    expect(titles).toContain('Found Family: on 3 of your books')
    expect(titles).toContain('Outsider Hero: on 12 of your books')
    expect(titles).toHaveLength(10)
  })

  it('counts and names a ranked cloud’s tropes, not the words their names split into (GH #257)', () => {
    const items = [
      { name: 'Generation Ship / Ark', count: 12, weight: 1 },
      { name: 'Identity and Divergence (The Clone Problem)', count: 11, weight: 0.917 },
      { name: 'Heist / Long Con', count: 4, weight: 0.833 },
      { name: 'Rogue Agent', count: 3, weight: 0.75 },
    ]
    const { container } = render(
      <WordCloud items={items} ranking="Most distinctive" noun="trope" describeCount={(n) => `on ${n} of your books`} />,
    )
    expect(screen.getByRole('img').getAttribute('aria-label')).toBe(
      'Word cloud of 4 tropes. Most distinctive: Generation Ship / Ark, on 12 of your books; ' +
        'Identity and Divergence (The Clone Problem), on 11 of your books; Heist / Long Con, on 4 of your books;' +
        ' and 1 more.',
    )
    // The cloud still draws the split words; each one's hover names its whole trope.
    const texts = [...container.querySelectorAll('svg text')]
    const titleOf = (word: string) => texts.find((t) => t.firstChild?.textContent === word)?.querySelector('title')?.textContent
    expect(texts).toHaveLength(6)
    expect(titleOf('Ark')).toBe('Generation Ship / Ark: on 12 of your books')
    expect(titleOf('Long Con')).toBe('Heist / Long Con: on 4 of your books')
    expect(titleOf('Rogue Agent')).toBe('Rogue Agent: on 3 of your books')
  })

  it('draws a ranked cloud’s words largest first in the order given, not by count (GH #257)', () => {
    // Short names, so that no word is shrunk to fit its row; the counts run against the order.
    const items = SIGNATURE_TROPES.map((t, i) => ({ ...t, name: `Trope ${i}` }))
    const { container } = render(<WordCloud items={items} ranking="Most distinctive" />)
    const sizeOf = (name: string) =>
      parseFloat(
        [...container.querySelectorAll<SVGTextElement>('svg text')].find((t) => t.textContent === name)!.style.fontSize,
      )
    const sizes = items.map((t) => sizeOf(t.name))
    for (let i = 1; i < sizes.length; i++) expect(sizes[i]).toBeLessThan(sizes[i - 1])
    expect(items[8].count).toBe(Math.max(...items.map((t) => t.count)))
  })

  it('adds no hover text to a cloud that does not ask for it', () => {
    const { container } = render(<WordCloud items={[{ name: 'Dark', count: 9 }]} />)
    expect(container.querySelectorAll('svg text title')).toHaveLength(0)
  })

  it('renders nothing when empty', () => {
    const { container } = render(<WordCloud items={[]} />)
    expect(container.firstChild).toBeNull()
  })
})

describe('WordCloud layout follows the measured width (#255)', () => {
  beforeEach(() => {
    observers = []
    vi.useFakeTimers()
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('lays out for the phone width, not a default, when the width is measured after mount', () => {
    const { container } = render(<WordCloud items={many} />)
    resizeTo(343)
    settle()
    expect(expectLayoutFitsViewBox(container)).toBe(343)
  })

  it('lays out again when the width changes after a layout has started (rotation)', () => {
    const { container } = render(<WordCloud items={many} />)
    resizeTo(800)
    settle()
    resizeTo(343)
    settle()
    expect(expectLayoutFitsViewBox(container)).toBe(343)
  })

  it('settles on the last width of a burst of resizes', () => {
    const { container } = render(<WordCloud items={many} />)
    resizeTo(800)
    settle()
    for (const w of [700, 500, 400, 360]) resizeTo(w)
    settle()
    expect(expectLayoutFitsViewBox(container)).toBe(360)
  })

  it('lays out again when the words change after a layout has started', () => {
    const { container, rerender } = render(<WordCloud items={[{ name: 'Dark', count: 3 }]} />)
    resizeTo(343)
    settle()
    rerender(<WordCloud items={many} />)
    settle()
    expectLayoutFitsViewBox(container)
    const texts = [...container.querySelectorAll('svg text')].map((t) => t.textContent)
    expect(texts).toContain('Found Family')
    expect(texts).not.toContain('Dark')
  })

  it('measures a cloud whose words arrive after it first rendered empty', () => {
    const { container, rerender } = render(<WordCloud items={[]} />)
    rerender(<WordCloud items={many} />)
    resizeTo(343)
    settle()
    expect(expectLayoutFitsViewBox(container)).toBe(343)
  })

  it('draws a phone cloud from the phone plan: taller, the top word flat and largest (#265)', () => {
    const items = CLOUD_SHAPES.runaway.styles
    const { container } = render(<WordCloud items={items} />)
    resizeTo(358)
    settle()
    const svg = container.querySelector('svg')!
    expect(svg.getAttribute('height')).toBe(String(planCloud(items, 358).height))
    expect(Number(svg.getAttribute('height'))).toBeGreaterThan(358 * 0.6)
    const texts = [...svg.querySelectorAll('text')]
    expect(texts).toHaveLength(items.length)
    const top = texts.find((t) => t.textContent === items[0].name)!
    expect(top.getAttribute('transform')).toContain('rotate(0)')
    const sizes = texts.map((t) => parseFloat(t.style.fontSize))
    expect(parseFloat(top.style.fontSize)).toBe(Math.max(...sizes))
  })

  it('has the layout measure each word at the weight it is drawn in (#265)', () => {
    // A bold word measured at normal weight is drawn longer than the room it was given; the
    // top style tag ran past the edge of the desktop cloud.
    hookCalls.length = 0
    render(<WordCloud items={CLOUD_SHAPES.runaway.styles} />)
    resizeTo(772)
    settle()
    const { words, fontSize, fontWeight } = hookCalls.at(-1)!
    expect(typeof fontWeight).toBe('function')
    const weightOf = fontWeight as (w: { text: string; value: number }) => string
    const bold = words.filter((w) => Math.trunc(fontSize(w)) >= LARGE_PX)
    expect(bold.length).toBeGreaterThan(0)
    for (const w of words) expect(weightOf(w), w.text).toBe(bold.includes(w) ? '600' : 'normal')
  })

  describe('trims the empty bands a tall phone cloud leaves (#265)', () => {
    // jsdom has no SVG geometry; stand in for the words' measured extent (centred coordinates).
    beforeEach(() => {
      Object.defineProperty(SVGElement.prototype, 'getBBox', {
        configurable: true,
        value: () => ({ x: -150, y: -80, width: 300, height: 120 }),
      })
    })
    afterEach(() => {
      delete (SVGElement.prototype as { getBBox?: unknown }).getBBox
    })

    it('draws a phone cloud only as tall as its words, plus a margin', () => {
      const { container } = render(<WordCloud items={CLOUD_SHAPES.runaway.tropes} />)
      resizeTo(358)
      settle()
      const svg = container.querySelector('svg')!
      const [x, y, w, h] = svg.getAttribute('viewBox')!.split(' ').map(Number)
      const height = planCloud(CLOUD_SHAPES.runaway.tropes, 358).height
      // words span -80..40 around the centre, so 99..219 of the 358 tall layout
      expect(h).toBeLessThan(height)
      expect(y).toBeLessThanOrEqual(height / 2 - 80)
      expect(y + h).toBeGreaterThanOrEqual(height / 2 + 40)
      expect([x, w]).toEqual([0, 358])
      expect(svg.getAttribute('height')).toBe(String(h))
    })

    it('leaves a desktop cloud at its full height', () => {
      const { container } = render(<WordCloud items={CLOUD_SHAPES.runaway.tropes} />)
      resizeTo(772)
      settle()
      const svg = container.querySelector('svg')!
      expect(svg.getAttribute('viewBox')).toBe(`0 0 772 ${planCloud(CLOUD_SHAPES.runaway.tropes, 772).height}`)
    })
  })

  it('ignores a zero width (hidden container) and lays out once it has one', () => {
    const { container } = render(<WordCloud items={many} />)
    resizeTo(0)
    settle()
    resizeTo(343)
    settle()
    expect(expectLayoutFitsViewBox(container)).toBe(343)
  })
})
