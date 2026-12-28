import type { Ranked } from '../api/client'

// Count shapes for the word clouds at the sizes the API sends (its top 10 tropes and top 20
// style tags), shared by the unit tests and the QC harness (GH #265). Invented names only.

const TROPE_NAMES = ['Found Family', 'Enemies to Lovers', 'Unreliable Narrator Reveals the Truth',
  'Reluctant Chosen One', 'Morally Grey Mentor', 'Hidden Heir to the Throne', 'Slow-Burn Romance',
  'Court Intrigue and Betrayal', 'Outsider Hero', 'Prophecy Misread']
const STYLE_NAMES = ['Third-Person Limited', 'Atmospheric', 'Rotating POVs', 'Dark', 'Detailed Imagery',
  'Witty Banter', 'Emotionally Intense', 'Single POV', 'Nonlinear Timeline', 'Lyrical', 'Hopeful',
  'Distinct Character Voices', 'First-Person', 'Earnest', 'Linear', 'Suspenseful', 'Irreverent',
  'Stream of Consciousness', 'Cinematic', 'Present Tense']
// Several 30+ character labels, the longest first in both lists.
const LONG_TROPE_NAMES = ['Unreliable Narrator Reveals the Truth', 'Found Family', 'Mentor Sacrifices Everything for Them',
  'Enemies to Lovers', 'Hidden Heir to the Throne Returns Home', 'Slow-Burn Romance',
  'Court Intrigue and a Quiet Betrayal', 'Outsider Hero', 'A Prophecy Misread by Everyone at Court', 'Heist']
const LONG_STYLE_NAMES = ['Rotating First-Person Points of View', 'Atmospheric', 'Stream of Consciousness Interiority',
  'Dark', 'Distinct Character Voices Throughout', 'Witty Banter', 'Slowly Unfolding Nonlinear Timeline', 'Lyrical',
  'Rich and Detailed Sensory Imagery', 'Hopeful', 'Emotionally Intense Climactic Scenes', 'Single POV',
  'Third-Person Limited', 'Earnest', 'Linear', 'Suspenseful', 'Irreverent', 'Cinematic', 'Present Tense', 'Spare']

const ranked = (names: string[], counts: number[]): Ranked[] => names.map((name, i) => ({ name, count: counts[i] }))

/** One trope far ahead of nine close together: a long-time reader's real shape. */
export const RUNAWAY_TROPE_COUNTS = [200, 70, 60, 60, 55, 55, 50, 48, 47, 45]
const RUNAWAY_STYLE_COUNTS = [200, ...Array.from({ length: 19 }, (_, i) => 70 - 2 * i)]
const FLAT_TROPE_COUNTS = [60, 59, 58, 57, 56, 55, 54, 52, 51, 50]
const FLAT_STYLE_COUNTS = Array.from({ length: 20 }, (_, i) => 60 - Math.floor(i / 2))
const EVEN_TROPE_COUNTS = [60, 50, 43, 37, 34, 28, 23, 22, 21, 16]
const EVEN_STYLE_COUNTS = STYLE_NAMES.map((_, i) => Math.round(90 - (i * (90 - 12)) / 19))

export type CloudShape = { tropes: Ranked[]; styles: Ranked[] }

export const CLOUD_SHAPES: Record<'runaway' | 'flat' | 'long', CloudShape> = {
  runaway: { tropes: ranked(TROPE_NAMES, RUNAWAY_TROPE_COUNTS), styles: ranked(STYLE_NAMES, RUNAWAY_STYLE_COUNTS) },
  // every count within 20% of the largest
  flat: { tropes: ranked(TROPE_NAMES, FLAT_TROPE_COUNTS), styles: ranked(STYLE_NAMES, FLAT_STYLE_COUNTS) },
  long: { tropes: ranked(LONG_TROPE_NAMES, EVEN_TROPE_COUNTS), styles: ranked(LONG_STYLE_NAMES, EVEN_STYLE_COUNTS) },
}

// `?reader=heavy` / `?reader=even` in the harness (GH #255): the runaway tropes, or an even
// slope, with the original style names on an even slope.
export const HEAVY_SHAPE: CloudShape = { tropes: CLOUD_SHAPES.runaway.tropes, styles: ranked(STYLE_NAMES, EVEN_STYLE_COUNTS) }
export const EVEN_SHAPE: CloudShape = { tropes: ranked(TROPE_NAMES, EVEN_TROPE_COUNTS), styles: HEAVY_SHAPE.styles }

/** Cloud widths the Analysis page gives a cloud on 360, 390 and 412 px wide phones (measured in
 * the QC harness, 2026-12-16). */
export const PHONE_CLOUD_WIDTHS = [328, 358, 380]
/** The cloud width on a 1280 px wide desktop. */
export const DESKTOP_CLOUD_WIDTH = 772
