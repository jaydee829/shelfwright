import { describe, expect, it } from 'vitest'
import { prepareCloudWords } from './wordCloudText'

describe('prepareCloudWords', () => {
  it('strips a single leading article', () => {
    expect(prepareCloudWords([{ name: 'The Seer', count: 5 }])).toEqual([{ name: 'Seer', count: 5 }])
    expect(prepareCloudWords([{ name: 'A Court of Thorns', count: 2 }])).toEqual([
      { name: 'Court of Thorns', count: 2 },
    ])
  })

  it('does not strip an article mid-word', () => {
    expect(prepareCloudWords([{ name: 'Theseus', count: 1 }])).toEqual([{ name: 'Theseus', count: 1 }])
  })

  it('splits on "/" and keeps both sides', () => {
    const out = prepareCloudWords([{ name: 'Enemies / Lovers', count: 4 }])
    expect(out).toEqual([
      { name: 'Enemies', count: 4 },
      { name: 'Lovers', count: 4 },
    ])
  })

  it('merges case-insensitive duplicates summing counts', () => {
    const out = prepareCloudWords([
      { name: 'Enemies / Lovers', count: 4 },
      { name: 'lovers', count: 3 },
    ])
    expect(out).toEqual([
      { name: 'Lovers', count: 7 },
      { name: 'Enemies', count: 4 },
    ])
  })

  it('sorts by count descending', () => {
    const out = prepareCloudWords([
      { name: 'Rare', count: 1 },
      { name: 'Common', count: 9 },
    ])
    expect(out.map((w) => w.name)).toEqual(['Common', 'Rare'])
  })

  it('collapses internal whitespace and trims', () => {
    expect(prepareCloudWords([{ name: '  Slow   Burn  ', count: 2 }])).toEqual([
      { name: 'Slow Burn', count: 2 },
    ])
  })

  it('drops empty and article-only parts', () => {
    expect(prepareCloudWords([{ name: 'The / Seer', count: 5 }])).toEqual([{ name: 'Seer', count: 5 }])
    expect(prepareCloudWords([{ name: ' / ', count: 5 }])).toEqual([])
  })

  it('returns [] for empty input', () => {
    expect(prepareCloudWords([])).toEqual([])
  })

  it('does not mutate the input objects', () => {
    const input = [{ name: 'Found Family', count: 3 }]
    prepareCloudWords(input)
    expect(input).toEqual([{ name: 'Found Family', count: 3 }])
  })

  describe('words with a weight (the signature tropes, GH #257)', () => {
    it("keeps the server's order, not the count's", () => {
      const out = prepareCloudWords([
        { name: 'Rogue Agent', count: 3, weight: 1 },
        { name: 'Cat and Mouse', count: 3, weight: 0.917 },
        { name: 'Unreliable Narrator', count: 5, weight: 0.833 },
      ])
      expect(out.map(({ name, count, weight }) => ({ name, count, weight }))).toEqual([
        { name: 'Rogue Agent', count: 3, weight: 1 },
        { name: 'Cat and Mouse', count: 3, weight: 0.917 },
        { name: 'Unreliable Narrator', count: 5, weight: 0.833 },
      ])
    })

    it('gives both sides of a split name the trope’s weight, books and whole name', () => {
      expect(prepareCloudWords([{ name: 'Spy Infiltration / Wolf in Sheep', count: 3, weight: 0.75 }])).toEqual([
        { name: 'Spy Infiltration', count: 3, weight: 0.75, trope: 'Spy Infiltration / Wolf in Sheep' },
        { name: 'Wolf in Sheep', count: 3, weight: 0.75, trope: 'Spy Infiltration / Wolf in Sheep' },
      ])
    })

    it('gives a duplicate word to the higher-ranked trope, with its books, never a sum', () => {
      // Two tropes that share a word may share books: summing would claim books it cannot know.
      const out = prepareCloudWords([
        { name: 'Heist / Long Con', count: 3, weight: 0.5 },
        { name: 'Rogue Agent', count: 4, weight: 0.4 },
        { name: 'long con', count: 6, weight: 0.3 },
      ])
      expect(out).toEqual([
        { name: 'Heist', count: 3, weight: 0.5, trope: 'Heist / Long Con' },
        { name: 'Long Con', count: 3, weight: 0.5, trope: 'Heist / Long Con' },
        { name: 'Rogue Agent', count: 4, weight: 0.4, trope: 'Rogue Agent' },
      ])
    })
  })
})
