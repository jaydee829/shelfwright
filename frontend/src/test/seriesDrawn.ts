/** The series line drawn inside `el`, with plain spaces; null when there is no such line at all, which is what
 *  a book in no series must have (an empty one would leave a gap). */
export function seriesDrawn(el: Element): string | null {
  const line = el.querySelector('.series-line')
  return line && line.querySelector('[aria-hidden="true"]')!.textContent!.replaceAll('\u00a0', ' ')
}
