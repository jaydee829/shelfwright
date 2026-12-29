import type { Ranked } from '../api/client'

const LEADING_ARTICLE = /^(the|a|an)\s+/i
const ARTICLE_ONLY = /^(the|a|an)$/i

/** Cloud-local preprocessing for trope/style labels. Splits '/'-joined names,
 * strips a single leading article, collapses whitespace, drops empty/article-only
 * parts, then merges case-insensitive duplicates summing their counts. The full
 * names are preserved everywhere else in the app. Sorted by count desc.
 *
 * Words with a `weight` (GH #257) are ranked by the server, not by count: they keep its order
 * (by weight, which falls down the list), and a duplicate takes the larger weight and count,
 * since two tropes that share a word may share books too. */
export function prepareCloudWords(items: Ranked[]): Ranked[] {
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

function cleanParts(name: string): string[] {
  return name
    .split('/')
    .map((part) => part.trim().replace(/\s+/g, ' ').replace(LEADING_ARTICLE, '').trim())
    .filter((part) => part && !ARTICLE_ONLY.test(part))
}

function prepareRankedWords(items: Ranked[]): Ranked[] {
  const merged = new Map<string, Ranked>()
  for (const item of items) {
    const weight = item.weight ?? 0
    for (const cleaned of cleanParts(item.name)) {
      const key = cleaned.toLowerCase()
      const existing = merged.get(key)
      if (existing) {
        existing.count = Math.max(existing.count, item.count)
        existing.weight = Math.max(existing.weight ?? 0, weight)
      } else merged.set(key, { name: cleaned, count: item.count, weight })
    }
  }
  // Stable: words of equal weight stay in the server's order.
  return [...merged.values()].sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0))
}
