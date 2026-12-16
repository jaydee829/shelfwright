import { act, render, screen } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Ranked } from '../api/client'
import { CLOUD_SHAPES } from '../test/cloudShapes'
import { maxPx, planCloud } from './wordCloudLayout'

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
}
vi.mock('@isoterik/react-word-cloud', () => ({
  useWordCloud: (args: HookArgs) => {
    const first = useRef<HookArgs | null>(null)
    first.current ??= args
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

  it('ignores a zero width (hidden container) and lays out once it has one', () => {
    const { container } = render(<WordCloud items={many} />)
    resizeTo(0)
    settle()
    resizeTo(343)
    settle()
    expect(expectLayoutFitsViewBox(container)).toBe(343)
  })
})
