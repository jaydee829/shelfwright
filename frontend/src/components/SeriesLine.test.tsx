import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { SeriesOnScreen } from '../api/client'
import SeriesLine from './SeriesLine'

const s = (name: string, number: string | null = null): SeriesOnScreen => ({ name, number })
const CITY_WATCH = [s('City Watch', '1'), s('Discworld', '8')]

/** What is drawn, with the spaces that may not break shown as "_". */
function drawn(series: SeriesOnScreen[]) {
  const { container } = render(<SeriesLine series={series} />)
  return container.querySelector('[aria-hidden="true"]')!.textContent!.replaceAll('\u00a0', '_')
}

describe('SeriesLine', () => {
  it.each([
    ['one series', [s('The Empyrean', '2')], 'The Empyrean_#2'],
    ['a novella', [s('The Kingkiller Chronicle', '2.5')], 'The Kingkiller Chronicle_#2.5'],
    ['a set', [s('The Camel Club', '1-3')], 'The Camel Club_#1-3'],
    ['a prequel at 0', [s('The Expanse', '0')], 'The Expanse_#0'],
    ['a series without a number', [s('Hogarth Shakespeare')], 'Hogarth Shakespeare'],
    ['two series, in the order the server gives', CITY_WATCH, 'City Watch_#1_· Discworld_#8'],
  ])('shows %s, and never parts a name from its number', (_what, series, text) => {
    expect(drawn(series)).toBe(text)
  })

  it.each([
    [CITY_WATCH, 'Series: City Watch, number 1; Discworld, number 8'],
    [[s('The Camel Club', '1-3')], 'Series: The Camel Club, numbers 1 to 3'],
    [[s('Hogarth Shakespeare')], 'Series: Hogarth Shakespeare'],
  ])('says it in words to a screen reader, and only once', (series, words) => {
    const { container } = render(<SeriesLine series={series} />)
    expect(screen.getByText(words)).toHaveClass('sr-only')
    // everything else, the "#" and the dot among it, is hidden from it
    const heard = container.cloneNode(true) as HTMLElement
    heard.querySelectorAll('[aria-hidden="true"]').forEach((e) => e.remove())
    expect(heard.textContent).toBe(words)
  })

  it.each([
    ['no series', []],
    ['no answer from an older server', undefined],
    ['null', null],
  ])('draws nothing at all for %s, so that no gap is left', (_what, series) => {
    const { container } = render(<SeriesLine series={series} />)
    expect(container).toBeEmptyDOMElement()
  })
})
