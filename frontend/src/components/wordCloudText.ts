import type { Ranked } from '../api/client'

const LEADING_ARTICLE = /^(the|a|an)\s+/i
const ARTICLE_ONLY = /^(the|a|an)$/i

/** Cloud-local preprocessing for trope/style labels. Splits '/'-joined names,
 * strips a single leading article, collapses whitespace, drops empty/article-only
 * parts, then merges case-insensitive duplicates summing their counts. The full
 * names are preserved everywhere else in the app. Sorted by count desc.
 *
 * Words with a `weight` (GH #257) are ranked by the server, not by count: they keep its order
 * (by weight, which falls down the list), each names the whole trope it came from (`trope`),
 * and a word two tropes share belongs to the higher-ranked one, with its books: summed counts
 * would claim books that the two may share. */
export function prepareCloudWords(items: Ranked[]): CloudWord[] {
  if (items.some((item) => item.weight !== undefined)) return prepareRankedWords(items)
  const merged = new Map<string, Ranked>()
  for (const item of items) {
    for (const cleaned of cleanParts(item.name)) {
      const key = cleaned.toLowerCase()
      const existing = merged.get(key)
      if (existing) existing.count += item.count
      else merged.set(key, { name: cleaned, count: item.count })
    }
  }
  return [...merged.values()].sort((a, b) => b.count - a.count)
}

/** A word of the cloud; `trope` is the whole name it was split from, for ranked lists. */
export type CloudWord = Ranked & { trope?: string }

function cleanParts(name: string): string[] {
  return name
    .split('/')
    .map((part) => part.trim().replace(/\s+/g, ' ').replace(LEADING_ARTICLE, '').trim())
    .filter((part) => part && !ARTICLE_ONLY.test(part))
}

function prepareRankedWords(items: Ranked[]): CloudWord[] {
  const merged = new Map<string, CloudWord>()
  // Highest weight first (stable), so a shared word goes to the higher-ranked trope.
  const ranked = [...items].sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0))
  for (const item of ranked) {
    for (const cleaned of cleanParts(item.name)) {
      const key = cleaned.toLowerCase()
      if (!merged.has(key)) merged.set(key, { name: cleaned, count: item.count, weight: item.weight ?? 0, trope: item.name })
    }
  }
  return [...merged.values()]
}
