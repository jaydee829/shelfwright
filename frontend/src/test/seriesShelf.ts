import type { ChatRec, HistoryItem, SeriesOnScreen, ToReadEntry } from '../api/client'
import { toReadEntry } from './toReadFixtures'

/** A made-up reader's books for the visual QC harness, one or more for each way a series line can look (GH
 *  #300): as the server sends them, so at most two series each and the title already without them. Nobody's
 *  reading; the books and their series are real, under the names the owner gave some of them. */
interface Book {
  title: string
  authors: string[]
  series: SeriesOnScreen[]
  genre: string
  tropes: string[]
}

const book = (title: string, authors: string, series: string[], genre: string, tropes: string[]): Book => ({
  title, authors: authors.split(' & '), genre, tropes,
  // "City Watch #1", or a name alone
  series: series.map((s) => {
    const [name, number] = s.split(' #')
    return { name, number: number ?? null }
  }),
})

const BOOKS = {
  // one series; stored as "Iron Flame (The Empyrean, #2)" and "Fourth Wing (The Empyrean, #1)"
  flame: book('Iron Flame', 'Rebecca Yarros', ['The Empyrean #2'], 'Fantasy', ['Military Academy / Boot Camp', 'Power Vacuum and Political Intrigue', 'Star-Crossed Romance']),
  wing: book('Fourth Wing', 'Rebecca Yarros', ['The Empyrean #1'], 'Fantasy', ['Unlikely Alliance / Enemy of My Enemy', 'Magical Academy', 'The Chosen One (Subverted)']),
  // two series, the smaller first
  guards: book('Guards! Guards!', 'Terry Pratchett', ['City Watch #1', 'Discworld #8'], 'Fantasy', ['Hidden / Latent Power', 'The Million-to-One Chance', 'Ragtag Band of Misfits']),
  arms: book('Men at Arms', 'Terry Pratchett', ['City Watch #2', 'Discworld #15'], 'Fantasy', ['Ragtag Band of Misfits']),
  // three series, of which the smallest and the largest are sent
  empire: book('The Final Empire', 'Brandon Sanderson', ['Mistborn Era 1 #1', 'The Cosmere #3'], 'High Fantasy', ['The Heist', 'Found Family', 'The Chosen One (Subverted)']),
  alloy: book('The Alloy of Law', 'Brandon Sanderson', ['Mistborn Era 2 #1', 'The Cosmere #8'], 'Fantasy', ['Frontier Justice', 'Unlikely Alliance / Enemy of My Enemy', 'Hidden / Latent Power']),
  hero: book('The Hero of Ages', 'Brandon Sanderson', ['Mistborn Era 1 #3', 'The Cosmere #5'], 'High Fantasy', ['Found Family']),
  ender: book('Ender’s Shadow', 'Orson Scott Card', ['The Shadow Series #1', 'The Enderverse #7'], 'Science Fiction', ['The Combat Pragmatist', 'Rags to Rank / Rise Through the Ranks', 'Military Academy / Boot Camp']),
  // a place between two volumes, a set, and a series without a number
  slow: book('The Slow Regard of Silent Things', 'Patrick Rothfuss', ['The Kingkiller Chronicle #2.5'], 'Fantasy', ['Underground World', 'Solitary Heroine', 'Quiet Magic']),
  camel: book('The Camel Club Box Set', 'David Baldacci', ['The Camel Club #1-3'], 'Thriller', ['The Cabal of Conspirators', 'Unlikely Alliance / Enemy of My Enemy', 'Found Family']),
  hag: book('Hag-Seed', 'Margaret Atwood', ['Hogarth Shakespeare'], 'Literary Fiction', ['Shakespeare Retold', 'Revenge on Stage', 'Prison Theatre']),
  // the longest lines: one long name, and two names that do not fit beside each other on a phone
  strange: book('The Strange Case of the Alchemist’s Daughter', 'Theodora Goss', ['The Extraordinary Adventures of the Athena Club #1'], 'Fantasy', ['Found Family', 'Victorian London', 'Classic Monsters Retold']),
  european: book('European Travel for the Monstrous Gentlewoman', 'Theodora Goss', ['The Extraordinary Adventures of the Athena Club #2'], 'Fantasy', ['Found Family', 'Rescue Mission', 'Classic Monsters Retold']),
  thief: book('The Lightning Thief', 'Rick Riordan', ['Percy Jackson and the Olympians #1', 'Camp Half-Blood Chronicles #1'], 'Fantasy', ['Hidden Parentage', 'Myth Retold', 'Summer Camp for Heroes']),
  // no series: no line and no gap. The second title keeps what it says: "BookShots" is an imprint, not a
  // series, so the book is linked to nothing of that name
  hail: book('Project Hail Mary', 'Andy Weir', [], 'Science Fiction', ['Found Family', 'First Contact', 'Last Line of Defense / Sole Saviors']),
  circe: book('Circe', 'Madeline Miller', [], 'Fantasy', ['Myth Retold', 'Exile', 'Finding a Voice']),
  cross: book('Cross Kill (BookShots, #1)', 'James Patterson', [], 'Thriller', ['Back from the Dead', 'Brilliant Detective']),
} satisfies Record<string, Book>
type Key = keyof typeof BOOKS

const read = (key: Key, date: string, format: string, rating: number | null = null, number = 1, count = 1) => ({
  ...BOOKS[key], id: `s-${key}-${number}`, date_completed: date, format, rating, notes: null,
  read_number: number, read_count: count,
})

/** The History list, most of it without a rating, so that the rating screen has books to ask about. */
export const SERIES_READS: HistoryItem[] = [
  read('wing', '2026-12-06', 'audiobook', 5),
  read('guards', '2026-11-14', 'paperback', 4),
  read('hail', '2026-10-03', 'audiobook'),
  read('empire', '2026-08-22', 'ebook'),
  read('alloy', '2026-07-19', 'ebook'),
  read('slow', '2026-06-30', 'hardcover'),
  read('european', '2024-05-02', 'paperback', null, 2, 2),
  read('strange', '2024-03-17', 'paperback'),
  read('thief', '2023-08-09', 'paperback'),
  read('cross', '2022-01-15', 'ebook'),
  read('european', '2021-09-10', 'paperback', null, 1, 2),
  read('ender', '2021-05-03', 'paperback'),
]

const entry = (key: Key, over: Partial<ToReadEntry>) => {
  const { genre, ...rest } = BOOKS[key]
  return toReadEntry({ ...rest, genres: [genre], id: `s-${key}`, work_id: `sw-${key}`, justification: null, ...over })
}

export const SERIES_TO_READ: ToReadEntry[] = [
  entry('flame', {
    state: 'reading', format: 'audiobook', started_at: '2026-12-12T09:00:00+00:00',
    justification: 'Violet’s second year at Basgiath War College.',
    // the title of the other book is shown without its series too
    because_title: 'Fourth Wing', because_kind: 'loved',
  }),
  entry('camel', { source: 'reader' }),
  entry('hag', { justification: 'A director who was pushed out of his theatre stages The Tempest in a prison.' }),
  entry('european', { source: 'import' }),
  entry('thief', { source: 'import' }),
  entry('circe', { justification: 'The witch of the Odyssey tells her own story.' }),
]

const row = (key: Key, over: Partial<ChatRec> = {}): ChatRec => {
  const { title, authors, series } = BOOKS[key]
  return { pitch_id: `sp-${key}`, work_id: `sw-${key}`, title, authors, series, state: 'none', entry_id: null, ...over }
}

/** A reply with its rows in every state a row can load with. */
export const SERIES_CHAT = [
  { role: 'user' as const, content: 'The next books in series I have started, please, and something on its own.' },
  {
    role: 'assistant' as const,
    content:
      'Two next volumes are waiting for you: **Men at Arms** and **The Hero of Ages**. **Circe** stands on its own. ' +
      '**Hag-Seed** is already on your list, and **Ender’s Shadow** may be worth a second read.',
    recommendations: [
      row('arms'),
      row('hero'),
      row('circe'),
      row('hag', { state: 'saved', entry_id: 's-hag' }),
      row('ender', { finished_on: '2021-05-03' }),
      row('european'),
      row('thief', { state: 'dismissed' }),
    ],
  },
]
