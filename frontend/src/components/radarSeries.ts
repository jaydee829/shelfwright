import type { StyleAxis, StyleRadar } from '../api/client'

export const AXIS_LABEL: Record<StyleAxis, string> = {
  pace: 'Pace', density: 'Density', depth: 'Depth', inner_focus: 'Inner focus',
  humor: 'Humor', warmth: 'Warmth', lexicon: 'Lexicon', world_building: 'World-building',
}
const ORDER: StyleAxis[] = ['pace', 'density', 'depth', 'inner_focus', 'humor', 'warmth', 'lexicon', 'world_building']
const MIN_AXES = 3

/** The axes the chart draws: those the reader's own shape has a value on, in display order. */
export function drawnAxes(radar?: StyleRadar): StyleAxis[] {
  return radar ? ORDER.filter((a) => radar[a] != null) : []
}

/** Whether the reader's shape has enough axes to draw at all. */
export function hasShape(radar?: StyleRadar): boolean {
  return drawnAxes(radar).length >= MIN_AXES
}

export type MarkerShape = 'circle' | 'square' | 'triangle'

/** How each overlaid author is drawn. Line style and marker differ as well as colour, so
 * the series stay apart for a reader who cannot tell the colours apart. */
export const OVERLAY_STYLES: { className: string; dash?: string; marker: MarkerShape }[] = [
  { className: 'radar-series-1', marker: 'circle' },
  { className: 'radar-series-2', dash: '7 4', marker: 'square' },
  { className: 'radar-series-3', dash: '2 3', marker: 'triangle' },
]

export interface RadarOverlay {
  /** Stable key for the series; also its data key in the chart. */
  key: string
  label: string
  scores: StyleRadar
  /** Index into OVERLAY_STYLES. */
  slot: number
}
