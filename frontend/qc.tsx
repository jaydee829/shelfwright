/* LOCAL VISUAL QC HARNESS (throwaway, git-excluded). Renders the real reskinned
 * AppShell + views with stubbed fetch fixtures — no backend, no Firebase, no auth.
 * Open http://localhost:5173/qc.html. Navigate via the nav; toggle theme in the top bar.
 * NOTE: this is NOT shipped — it only exists in this worktree for eyeballing the reskin. */
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter, Route, Routes } from 'react-router'
import '@fontsource-variable/inter'
import '@fontsource-variable/literata'
import { applyTheme, resolveInitialTheme } from './src/theme'
import { AuthProvider } from './src/auth/AuthContext'
import AppShell from './src/components/AppShell'
import AddBookView from './src/views/AddBookView'
import AnalysisView from './src/views/AnalysisView'
import ChatView from './src/views/ChatView'
import HistoryEditView from './src/views/HistoryEditView'
import HistoryView from './src/views/HistoryView'
import ImportView from './src/views/ImportView'
import RateView from './src/views/RateView'
import SettingsView from './src/views/SettingsView'
import ToReadView from './src/views/ToReadView'
import { CLOUD_SHAPES, EVEN_SHAPE, HEAVY_SHAPE, type CloudShape } from './src/test/cloudShapes'
import { RatingShelf } from './src/test/ratingShelf'
import { SERIES_CHAT, SERIES_READS, SERIES_TO_READ } from './src/test/seriesShelf'
// Last, as in src/main.tsx: where two rules weigh the same the later one wins, and a page that loads
// them in another order shows a look the app does not have.
import './src/index.css'

// ---- fixtures ----
// One entry of every source and state the To Read tab can show. `?empty=1` starts with none.
const entry = (e: Record<string, unknown>) => ({
  source: 'chat', state: 'saved', format: null, started_at: null, created_at: '2026-12-01T10:00:00+00:00',
  justification: null, because_tropes: null, because_title: null, because_kind: null, tropes: [],
  read_status: 'new', last_read: null, rating: null, ...e,
})
// "Why this rec" (#68) states, as the server sends them (highlighted tropes first in `tropes`):
// t1 loved + highlights, t2 read + highlights, t3 highlights with no line, t8 a very long
// because-title, t6 a line with no highlight; t7, t4 and t5 carry no because-data at all.
const seedToRead = [
  entry({
    id: 't6', work_id: 'w6', title: 'The Fifth Season', authors: ['N. K. Jemisin'], genres: ['fantasy'],
    state: 'reading', format: 'audiobook', started_at: '2026-12-02T09:00:00+00:00',
    justification: 'A world that ends on a schedule, told in three braided voices. Harder-edged than your usual fantasy, but the structure pays off the way you like.',
    tropes: ['Braided timelines', 'Broken world', 'Second person', 'Found family'],
    because_title: 'Kindred', because_kind: 'read',
  }),
  entry({
    // imported currently-reading: no format yet, so Finished asks for one
    id: 't7', work_id: 'w7', title: 'Aurora', authors: ['Kim Stanley Robinson'], genres: ['science-fiction'],
    source: 'import', state: 'reading', started_at: '2026-11-20T09:00:00+00:00',
    tropes: ['Generation ship', 'Ship as narrator', 'Fragile ecosystems'],
  }),
  entry({
    // reason is a book on the To Read list, not yet read (because_kind 'saved')
    id: 't9', work_id: 'w9', title: 'Station Eleven', authors: ['Emily St. John Mandel'], genres: ['science-fiction'],
    justification: 'A travelling theatre company crosses a ruined continent. Quiet and elegiac, like the book you saved last week.',
    tropes: ['Post-apocalyptic', 'Interwoven timelines', 'Art survives'],
    because_title: 'The Dispossessed', because_kind: 'saved',
  }),
  entry({
    id: 't1', work_id: 'w1', title: 'Project Hail Mary', authors: ['Andy Weir'], genres: ['science-fiction'],
    justification: 'A lone scientist wakes up light-years from home with a problem only patience and chemistry can solve. The same joyful, step-by-step competence you asked for, with a friendship at its centre.',
    tropes: ['Lone problem-solver', 'Hard science', 'First contact', 'Unlikely friendship', 'Amnesia'],
    because_tropes: ['Lone problem-solver', 'Hard science'], because_title: 'The Martian', because_kind: 'loved',
  }),
  entry({
    id: 't2', work_id: 'w2', title: 'The Left Hand of Darkness', authors: ['Ursula K. Le Guin'], genres: ['science-fiction'],
    justification: 'You said you wanted to revisit Le Guin after The Dispossessed. This is the one where the politics stay in the background and two people cross an ice sheet learning to trust each other.',
    tropes: ['Slow-built trust', 'Anthropological SF', 'Winter journey', 'Envoy among strangers'],
    because_tropes: ['Slow-built trust'], because_title: 'The Dispossessed', because_kind: 'read',
    read_status: 'reread', last_read: '2020-03-01', rating: 4,
  }),
  entry({
    id: 't3', work_id: 'w3', title: 'Jonathan Strange & Mr Norrell', authors: ['Susanna Clarke'], genres: ['fantasy'],
    justification: 'Clarke’s earlier novel: much longer and drier in its wit than Piranesi, but with the same conviction that magic is a kind of scholarship.',
    tropes: ['Scholarly magic', 'Footnotes & false histories', 'Rival magicians', 'Faerie bargains', 'Regency England'],
    because_tropes: ['Scholarly magic', 'Footnotes & false histories', 'Rival magicians'],
  }),
  entry({
    id: 't8', work_id: 'w8', title: 'A Memory Called Empire', authors: ['Arkady Martine'], genres: ['science-fiction'],
    justification: 'An ambassador alone in the capital of the empire that may swallow her home, solving her predecessor’s murder in a language she loves.',
    tropes: ['Court intrigue', 'Outsider at the centre', 'Poetry as politics', 'Inherited memories'],
    because_tropes: ['Court intrigue'], because_kind: 'loved',
    because_title: 'The Strange Case of Dr Jekyll and Mr Hyde, with The Merry Men and Other Tales and Fables: The Complete Annotated Centenary Edition',
  }),
  entry({
    id: 't4', work_id: 'w4', title: 'The Remains of the Day', authors: ['Kazuo Ishiguro'], genres: ['literary'],
    source: 'reader', tropes: ['Unreliable narrator', 'Quiet regret', 'Duty versus feeling'],
  }),
  entry({
    // just added: the deep pass has not run, so no tropes yet
    id: 't5', work_id: 'w5', title: 'The Name of the Rose', authors: ['Umberto Eco'], genres: ['mystery'],
    source: 'import',
  }),
]
const params = new URLSearchParams(location.search)
// GH #300. `?series=1`: another made-up reader, whose books show every form of the series line, on every
// page. Without it no answer holds a series, as from a server older than the client.
const inSeries = params.has('series')
let toRead: Record<string, unknown>[] = params.has('empty') ? [] : inSeries ? SERIES_TO_READ.map((e) => ({ ...e })) : seedToRead

const availability = {
  w6: { links: [{ kind: 'libby', label: 'Libby', url: '#' }, { kind: 'bookshop', label: 'Bookshop.org', url: '#' }, { kind: 'amazon', label: 'Amazon', url: '#' }],
        libby: [{ library: 'Lakeshore Public Library', slug: 'lakeshore', formats: [{ format: 'audiobook', available: true, copies_owned: 3, copies_available: 1, holds_ratio: null, wait_days: null }] }] },
  w1: { links: [{ kind: 'libby', label: 'Libby', url: '#' }, { kind: 'hoopla', label: 'Hoopla', url: '#' }, { kind: 'bookshop', label: 'Bookshop.org', url: '#' }, { kind: 'amazon', label: 'Amazon', url: '#' }],
        libby: [{ library: 'Lakeshore Public Library', slug: 'lakeshore', formats: [
          { format: 'ebook', available: false, copies_owned: 4, copies_available: 0, holds_ratio: 3, wait_days: 21 },
          { format: 'audiobook', available: true, copies_owned: 2, copies_available: 1, holds_ratio: null, wait_days: null }] }] },
  w3: { links: [{ kind: 'libby', label: 'Libby', url: '#' }, { kind: 'bookshop', label: 'Bookshop.org', url: '#' }, { kind: 'amazon', label: 'Amazon', url: '#' }], libby: [] },
}

const history = [
  { id: 'h1', title: 'Piranesi', authors: ['Susanna Clarke'], date_completed: '2026-06-10', rating: 5, format: 'hardcover', notes: 'Luminous.', genre: 'fantasy', tropes: ['unreliable narrator', 'liminal spaces', 'isolation'] },
  { id: 'h2', title: 'Project Hail Mary', authors: ['Andy Weir'], date_completed: '2026-05-22', rating: 4, format: 'audiobook', notes: null, genre: 'science-fiction', tropes: ['first contact', 'problem solving'] },
  { id: 'h3', title: 'The Spear Cuts Through Water', authors: ['Simon Jimenez'], date_completed: '2026-05-01', rating: 5, format: 'ebook', notes: null, genre: 'fantasy', tropes: ['mythic', 'second person'] },
  { id: 'h5', title: 'Storm Front', authors: ['Jim Butcher'], date_completed: '2026-04-30', rating: 4, format: 'ebook', notes: null, genre: 'fantasy', tropes: ['wizard detective', 'urban fantasy'] },
  { id: 'h4', title: 'Babel', authors: ['R. F. Kuang'], date_completed: '2026-04-12', rating: 4, format: 'hardcover', notes: null, genre: 'historical', tropes: [] },
]

// GH #334. `?ratings=many`: a History of 22 made-up reads, most without a rating, for the line
// above the books and the rating screen (`#/history/rate`). `&rated=6&skipped=2` answers the first
// books beforehand (a reader who comes back). `&ratefail=1` fails the first save, `&rateslow=4000`
// answers every save that late, `&rategone=1` answers the first as if the entry had been deleted.
const reads = params.get('ratings') === 'many' ? RatingShelf.many() : inSeries ? SERIES_READS : history
const shelf = new RatingShelf(reads, Number(params.get('rated') ?? 0), Number(params.get('skipped') ?? 0))
if (params.has('rated')) localStorage.setItem('rating-screen-used', '1')
let failSaves = Number(params.get('ratefail') ?? 0)
let goneSaves = Number(params.get('rategone') ?? 0)
const saved = (answer: () => Response): Promise<Response> =>
  new Promise((resolve, reject) =>
    setTimeout(
      () => {
        if (failSaves-- > 0) reject(new TypeError('Failed to fetch'))
        else if (goneSaves-- > 0) resolve(json({ detail: 'history entry not found' }, 404))
        else resolve(answer())
      },
      Number(params.get('rateslow') ?? 150),
    ),
  )

const analysis = {
  snapshot: { total_read: 142, read_this_year: 31, average_rating: 4.2, distinct_authors: 96, formats: [{ name: 'audiobook', count: 71 }, { name: 'hardcover', count: 38 }, { name: 'ebook', count: 33 }] },
  genres: [{ name: 'fantasy', count: 58 }, { name: 'science fiction', count: 47 }, { name: 'literary', count: 18 }, { name: 'mystery', count: 12 }],
  moods: [{ name: 'reflective', count: 40 }, { name: 'adventurous', count: 33 }, { name: 'dark', count: 22 }],
  // GH #257: the most distinctive tropes, as the server ranks them, with the books each is on
  // and a size stepped by place; a reader of 142 books needs a trope on 8 of them.
  top_tropes: [
    { name: 'Scholarly Magic', count: 9, weight: 1 }, { name: 'The Unreliable Archivist', count: 8, weight: 0.917 },
    { name: 'Generation Ship / Ark', count: 11, weight: 0.833 }, { name: 'Court Intrigue', count: 14, weight: 0.75 },
    { name: 'Braided Timelines', count: 8, weight: 0.667 }, { name: 'Morally Grey Mentor', count: 12, weight: 0.583 },
    { name: 'Faerie Bargain', count: 9, weight: 0.5 }, { name: 'First Contact', count: 17, weight: 0.417 },
    { name: 'Heist / Long Con', count: 10, weight: 0.333 }, { name: 'Found Family', count: 29, weight: 0.25 },
  ],
  signature_min_books: 8,
  authors: [{ name: 'N. K. Jemisin', count: 6 }, { name: 'Ursula K. Le Guin', count: 5 }],
  narrators: [{ name: 'Ray Porter', count: 8 }, { name: 'Moira Quirk', count: 4 }],
  style_radar: { pace: 0.74, density: 0.42, depth: 0.66, inner_focus: 0.55, humor: 0.21, warmth: 0.7, lexicon: 0.5, world_building: 0.82 },
  style_cloud: [
    { name: 'Atmospheric', count: 22 }, { name: 'Lyrical', count: 14 },
    { name: 'First / Third Person', count: 12 }, { name: 'Cynical', count: 9 },
    { name: 'Minimalist', count: 7 }, { name: 'Unreliable', count: 5 },
    { name: 'Wry', count: 4 }, { name: 'Naturalistic', count: 3 },
    { name: 'Ornate', count: 2 },
  ],
  // GH #71: top authors for the comparison. Susanna Clarke has too few tagged books, so the
  // defaults skip her (select her to see the not-enough-data note). GH #267: Tamsin Rooke
  // (an invented author) has four tagged books but only one with a Warmth tag and two with
  // a Humor tag, so her shape is withheld and the note names those spokes.
  author_radars: {
    min_tagged_works: 3,
    min_axis_works: 3,
    authors: [
      { author_id: 'a1', author: 'Brandon Sanderson', work_count: 9, tagged_work_count: 9, enough_data: true,
        scores: { pace: 0.83, density: 0.3, depth: 0.45, inner_focus: 0.35, humor: 0.4, warmth: 0.62, lexicon: 0.3, world_building: 1 } },
      { author_id: 'a2', author: 'Susanna Clarke', work_count: 6, tagged_work_count: 1, enough_data: false, scores: null },
      { author_id: 'a6', author: 'Tamsin Rooke', work_count: 5, tagged_work_count: 4, enough_data: false, scores: null,
        axis_work_counts: { pace: 4, density: 4, depth: 4, inner_focus: 3, humor: 2, warmth: 1, lexicon: 4, world_building: 4 } },
      { author_id: 'a3', author: 'Ursula K. Le Guin', work_count: 5, tagged_work_count: 5, enough_data: true,
        scores: { pace: 0.27, density: 0.6, depth: 0.93, inner_focus: 0.8, humor: 0.1, warmth: 0.55, lexicon: 0.67, world_building: 0.85 } },
      { author_id: 'a4', author: 'N. K. Jemisin', work_count: 4, tagged_work_count: 4, enough_data: true,
        scores: { pace: 0.58, density: 0.55, depth: 0.88, inner_focus: 0.62, humor: 0.15, warmth: 0.5, lexicon: 0.5, world_building: 0.92 } },
      { author_id: 'a5', author: 'Jim Butcher', work_count: 3, tagged_work_count: 3, enough_data: true,
        scores: { pace: 1, density: 0.25, depth: 0.25, inner_focus: 0.33, humor: 0.67, warmth: 0.6, lexicon: 0.17, world_building: 0.58 } },
    ],
  },
}

// `?reader=tagged`: a reader whose books all carry style tags (GH #72). The radar values are
// means of evenly spaced scale steps, and the cloud holds vocabulary tags as the server sends
// them: hyphenated, multi-word, and with an acronym that must not be re-cased.
const taggedAnalysis = {
  ...analysis,
  style_radar: { pace: 0.67, density: 0.5, depth: 0.58, inner_focus: 0.42, humor: 0.25, warmth: 0.69, lexicon: 0.33, world_building: 0.83 },
  style_cloud: [
    { name: 'Atmospheric', count: 31 }, { name: 'Third-Person Limited', count: 27 },
    { name: 'Dark', count: 24 }, { name: 'Rotating POVs', count: 19 },
    { name: 'Lyrical', count: 17 }, { name: 'First-Person', count: 15 },
    { name: 'Linear', count: 14 }, { name: 'Detailed Imagery', count: 12 },
    { name: 'Witty Banter', count: 11 }, { name: 'Single POV', count: 10 },
    { name: 'Dual Timeline', count: 9 }, { name: 'Hopeful', count: 8 },
    { name: 'Distinct Character Voices', count: 7 }, { name: 'Unreliable Narrator', count: 6 },
    { name: 'Cinematic', count: 5 }, { name: 'Stream of Consciousness', count: 4 },
    { name: 'Emotionally Intense', count: 3 }, { name: 'Epistolary', count: 3 },
    { name: 'Subtext-Heavy', count: 2 }, { name: 'Present Tense', count: 2 },
  ],
}

// `?reader=heavy`: a long-time reader (GH #255), at the sizes the API sends — its top 10
// tropes and top 20 style tags — with long names. The trope counts have one runaway trope
// and nine close together, the shape a real heavy reader has. `?reader=even` keeps the
// same names with an even slope. `?reader=runaway|flat|long` are the three count shapes the
// no-word-dropped check runs (GH #265; `src/test/cloudShapes.ts`). Synthetic names only.
// `&slow=<ms>` delays the /analysis answer so the clouds mount after the page.
const withClouds = (shape: CloudShape) => ({ ...taggedAnalysis, top_tropes: shape.tropes, style_cloud: shape.styles })
const readers: Record<string, Record<string, unknown>> = {
  tagged: taggedAnalysis,
  heavy: withClouds(HEAVY_SHAPE),
  even: withClouds(EVEN_SHAPE),
  runaway: withClouds(CLOUD_SHAPES.runaway),
  flat: withClouds(CLOUD_SHAPES.flat),
  long: withClouds(CLOUD_SHAPES.long),
  // GH #257: `signature` is the trope cloud as the API now sends it, beside a counted style
  // cloud; `few` a reader of 12 books with two tropes on three of them; `none` one with none.
  signature: withClouds(CLOUD_SHAPES.signature),
  few: {
    ...analysis,
    snapshot: { ...analysis.snapshot, total_read: 12, read_this_year: 4, distinct_authors: 10 },
    top_tropes: [{ name: 'Locked-Room Mystery', count: 3, weight: 1 }, { name: 'Amateur Sleuth', count: 4, weight: 0.917 }],
    signature_min_books: 3,
  },
  none: {
    ...analysis,
    snapshot: { ...analysis.snapshot, total_read: 6, read_this_year: 2, distinct_authors: 6 },
    top_tropes: [],
    signature_min_books: 3,
  },
}
const analysisFor = (reader: string | null) => readers[reader ?? ''] ?? analysis

// Chat: one book row in every state a reply can load with (none / saved / reading / finished /
// dismissed), plus two long titles, one beside the two choices and one beside a state label.
const rec = (r: Record<string, unknown>) => ({ state: 'none', entry_id: null, ...r })
const baseConversation = {
  id: 'c1',
  messages: [
    { role: 'user', content: 'I want something hopeful but not saccharine after a run of bleak sci-fi.' },
    {
      role: 'assistant',
      content: 'Try **The Goblin Emperor** — a court fantasy where decency is the quiet superpower. If you want to stay in SF, **A Psalm for the Wild-Built** is gentle and searching without being sentimental, and the first **Wayfarers** book is the same warmth at novel length.',
      recommendations: [
        rec({ pitch_id: 'q1', work_id: 'c-w1', title: 'The Goblin Emperor', authors: ['Katherine Addison'] }),
        rec({ pitch_id: 'q2', work_id: 'c-w2', title: 'A Psalm for the Wild-Built', authors: ['Becky Chambers'], state: 'saved', entry_id: 'c-e2' }),
        rec({ pitch_id: 'q3', work_id: 'c-w3', title: 'The Long Way to a Small, Angry Planet: A Wayfarers Novel, Tenth Anniversary Illustrated Edition', authors: ['Becky Chambers'] }),
      ],
    },
    { role: 'user', content: 'Lovely. Anything with more bite, in case I change my mind?' },
    {
      role: 'assistant',
      content: 'A few with teeth. You are already partway through **The Fifth Season**, and you finished **Piranesi** in June, so those are here only for comparison. **Babel** is the sharpest of the new ones.',
      recommendations: [
        rec({ pitch_id: 'q4', work_id: 'c-w4', title: 'The Fifth Season', authors: ['N. K. Jemisin'], state: 'reading', entry_id: 'c-e4' }),
        rec({ pitch_id: 'q5', work_id: 'c-w5', title: 'Piranesi', authors: ['Susanna Clarke'], state: 'finished' }),
        rec({ pitch_id: 'q6', work_id: 'c-w6', title: 'The Hundred Thousand Kingdoms: Book One of the Inheritance Trilogy', authors: ['N. K. Jemisin'], state: 'dismissed' }),
        rec({ pitch_id: 'q7', work_id: 'c-w7', title: 'Babel', authors: ['R. F. Kuang'] }),
      ],
    },
  ],
}
// #282: `?chat=reread` is one reply with a book the reader finished years ago (its row says
// "Re-read · finished 2021") beside two new books, one with a long title.
const rereadMessages = [
  { role: 'user', content: 'Something to sink into over the holidays — I would not mind an old favourite.' },
  {
    role: 'assistant',
    content: 'An old friend first: **The Lantern Cartographer** — you read it in 2021, and it rewards a second pass. New to you: **Saltglass Harbour**, and **The Unhurried Ledger of the Thirteenth Lighthouse Keeper** for something slower.',
    recommendations: [
      rec({ pitch_id: 'r1', work_id: 'r-w1', title: 'The Lantern Cartographer', authors: ['Odile Varnay'], finished_on: '2021-03-14' }),
      rec({ pitch_id: 'r2', work_id: 'r-w2', title: 'Saltglass Harbour', authors: ['Peregrine Holt'] }),
      rec({ pitch_id: 'r3', work_id: 'r-w3', title: 'The Unhurried Ledger of the Thirteenth Lighthouse Keeper', authors: ['Imogen Achterberg'] }),
    ],
  },
]
// #190: `?chat=labels` is a conversation whose replies show every kind of label: a plain Gemini
// reply (no label, as every reader off the Claude allow-list sees), a Claude reply, and a reply the
// reader chose the standard model for (ADR-148). `&key=reader` makes the Claude reply one paid by the reader's own key (#192);
// `&model=<id>` gives it another model id (a long unknown one checks the label wraps).
const claudeBy = { provider: 'anthropic', model: params.get('model') ?? 'claude-haiku-5-5', key_source: params.get('key') === 'reader' ? 'reader' : 'app', fallback_reason: null }
const fallbackBy = { provider: 'gemini', model: 'gemini-3.5-flash', key_source: 'app', fallback_reason: params.get('kind') ?? 'no_credit' }
const labelMessages = [
  { role: 'user', content: 'Something quiet for a long train journey?' },
  { role: 'assistant', content: 'Try **The Quiet Orrery**: a clockmaker, a snowed-in town and very little hurry.' },
  { role: 'user', content: 'Lovely. One more, a little stranger?' },
  {
    role: 'assistant',
    content: '**Saltglass Harbour** is stranger: a town where the tide brings back lost letters, a few years late.',
    answered_by: claudeBy,
    recommendations: [rec({ pitch_id: 'l1', work_id: 'l-w1', title: 'Saltglass Harbour', authors: ['Peregrine Holt'] })],
  },
  { role: 'user', content: 'And something short?' },
  { role: 'assistant', content: 'A novella: **The Lamplighter of Vell** is ninety pages and warm.', answered_by: fallbackBy },
]
// `?chat=long` repeats the exchange above to 34 messages (scroll tests for the sticky toolbar);
// `?chat=short` is two plain messages; `?chat=empty` is no messages.
const chatMode = new URLSearchParams(location.search).get('chat')
const conversation = {
  ...baseConversation,
  messages:
    chatMode === 'long'
      ? Array.from({ length: 9 }, () => baseConversation.messages).flat().concat(baseConversation.messages.slice(0, 2).map((m) => ({ ...m })))
      : chatMode === 'short'
        ? [
            { role: 'user', content: 'Something short and cosy?' },
            { role: 'assistant', content: 'Try a novella: **Binti** is brisk and warm.' },
          ]
        : chatMode === 'empty'
          ? []
          : chatMode === 'reread'
            ? rereadMessages
            : chatMode === 'labels'
              ? labelMessages
            : inSeries
              ? SERIES_CHAT
              : baseConversation.messages,
}
// #264: `?chat=dormant` opens a blank chat offering to continue the conversation above (last
// active yesterday); `?chat=expired` opens a blank chat with nothing to continue.
const yesterday = new Date(Date.now() - 24 * 3600 * 1000).toISOString()
const currentConversation =
  chatMode === 'dormant'
    ? { id: null, messages: [], resumable: { id: 'c0', last_active_at: yesterday, messages: baseConversation.messages } }
    : chatMode === 'expired'
      ? { id: null, messages: [], resumable: null }
      : { ...conversation, resumable: null }
// #190: what a sent message streams back. `?turn=offer` stops the turn as Claude would before any
// tool (`&kind=`, default key_invalid) with the offer of the standard model; pressing "Answer with
// the standard model" (or "Try again") then finishes with the reply and its label, or with
// `&hold=1` holds that turn open after one step (the block while sending). `?turn=stopped` is a
// failure after a tool (no offer); `?turn=claude` finishes with a Claude reply and its label;
// `?turn=errors` ends each send with the next typed failure, in this order. Without `turn` a send
// gets today's benign answer.
const ERROR_KINDS = ['key_invalid', 'key_no_permission', 'no_credit', 'spend_limit', 'rate_limited', 'provider_busy', 'provider_error', 'unavailable', 'refused', 'call_ceiling', 'a_kind_from_the_future']
let errorTurns = 0
const sse = (event: string, data: unknown) => `event: ${event}
data: ${JSON.stringify(data)}

`
let offerTurns = 0
function chatStream(mode: string, request: { standard_model?: boolean; standard_model_reason?: string }): Response {
  const opening = sse('conversation', { id: 'c1', started_new: false, moved: false })
  const reply = sse('text', { text: 'Try **The Lamplighter of Vell**: ninety pages, and warm.' })
  const failed = 'The Librarian hit a problem. Please try again.'
  const kind = params.get('kind') ?? 'key_invalid'
  const hold = mode === 'offer' && offerTurns > 0 && params.get('hold') === '1'
  // #192: `&key=reader` makes a stop one on the reader's own key, as the server says it.
  const whose = params.get('key') === 'reader' ? { key_source: 'reader' } : {}
  const frames: Record<string, () => string[]> = {
    offer: () =>
      offerTurns++ === 0
        ? [opening, sse('error', { detail: failed, kind, offer: 'standard_model', ...whose })]
        : hold
          ? [opening, sse('activity', { kind: 'tool', detail: 'Explorer' })]
          : request.standard_model
            ? [opening, reply, sse('answered_by', { ...fallbackBy, fallback_reason: request.standard_model_reason ?? 'unknown' }), sse('done', {})]
            : [opening, reply, sse('answered_by', claudeBy), sse('done', {})],
    stopped: () => [opening, sse('activity', { kind: 'tool', detail: 'Explorer' }), sse('error', { detail: failed, kind, ...whose })],
    claude: () => [opening, reply, sse('answered_by', claudeBy), sse('done', {})],
    errors: () => [opening, sse('error', { detail: failed, kind: ERROR_KINDS[errorTurns++ % ERROR_KINDS.length] })],
  }
  const chosen = (frames[mode] ?? (() => [opening, sse('done', {})]))()
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of chosen) controller.enqueue(new TextEncoder().encode(f))
      if (!hold) controller.close()
    },
  })
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}
const chatBooks = (chatMode === 'dormant' ? baseConversation : conversation).messages.flatMap((m) => ('recommendations' in m ? m.recommendations ?? [] : []))

// ---- a reader's own Claude key (#192): `#/settings` with `?ownkey=` ----
// `ownkey=off` (the feature is off: no section) | `fail` (the status cannot be read: no section) | `none` | `saved` |
// `switched-off` | `broken-<reason>` (key_invalid, key_no_permission, no_credit, spend_limit).
// `&answer=<outcome>` makes every save and try again fail with that outcome: malformed, admin_key, key_invalid,
// key_no_permission (422), check_unavailable, store_unavailable (503), too_many_checks (429), key_changed (409),
// no_key (404), network (no answer). `&hold=1` holds every save and try again open (the "checking" state).
// The stub keeps state like the server; a pasted key is never kept, only its last four characters.
const ownKeyMode = params.get('ownkey') ?? 'off'
type OwnKey = Record<string, unknown> & { available: boolean }
let ownKey: OwnKey = { available: true, saved: false, presets_offered: ['economy', 'balanced'] }
if (['saved', 'switched-off'].includes(ownKeyMode) || ownKeyMode.startsWith('broken-')) {
  const reason = ownKeyMode.startsWith('broken-') ? ownKeyMode.slice(7) : null
  ownKey = {
    available: true, saved: true, hint: '4f2a', saved_at: '2026-12-16T10:00:00+00:00', enabled: ownKeyMode !== 'switched-off',
    preset: 'balanced', daily_cap: 30, status: reason ? 'not_working' : 'working', status_reason: reason,
    status_at: '2026-12-31T14:02:00+00:00', presets_offered: ['economy', 'balanced'],
  }
}
const OWN_KEY_FAILURES: Record<string, [number, Record<string, string>]> = {
  malformed: [422, { code: 'key_refused', reason: 'malformed' }],
  admin_key: [422, { code: 'key_refused', reason: 'admin_key' }],
  key_invalid: [422, { code: 'key_refused', reason: 'key_invalid' }],
  key_no_permission: [422, { code: 'key_refused', reason: 'key_no_permission' }],
  check_unavailable: [503, { code: 'check_unavailable' }],
  store_unavailable: [503, { code: 'store_unavailable' }],
  too_many_checks: [429, { code: 'too_many_checks' }],
  key_changed: [409, { code: 'key_changed' }],
  no_key: [404, { code: 'no_key' }],
}

function ownKeyAnswer(path: string, method: string, body: Record<string, unknown>): Promise<Response> {
  if (method === 'GET') {
    if (ownKeyMode === 'fail') return Promise.resolve(json({ detail: 'Internal Server Error' }, 500))
    return Promise.resolve(json(ownKeyMode === 'off' ? { available: false } : ownKey))
  }
  const checks = method === 'PUT' || path.endsWith('/check')
  if (checks && params.has('hold')) return new Promise<Response>(() => {})
  const failure = params.get('answer')
  if (checks && failure === 'network') return Promise.reject(new TypeError('Failed to fetch'))
  if (checks && failure && failure in OWN_KEY_FAILURES) {
    const [status, detail] = OWN_KEY_FAILURES[failure]
    return Promise.resolve(json({ detail }, status))
  }
  const now = new Date().toISOString()
  if (method === 'PUT') {
    const hint = String(body.api_key ?? '').slice(-4)
    ownKey = ownKey.saved
      ? { ...ownKey, hint, saved_at: now, status: 'working', status_reason: null, status_at: now }
      : { available: true, saved: true, hint, saved_at: now, enabled: true, preset: 'balanced', daily_cap: 30,
          status: 'working', status_reason: null, status_at: now, presets_offered: ['economy', 'balanced'] }
  } else if (method === 'PATCH') {
    ownKey = { ...ownKey, ...body }
  } else if (path.endsWith('/check')) {
    ownKey = { ...ownKey, status: 'working', status_reason: null, status_at: now }
  } else if (method === 'DELETE') {
    ownKey = { available: true, saved: false, presets_offered: ['economy', 'balanced'] }
    return Promise.resolve(json({ saved: false }))
  }
  return Promise.resolve(json(ownKey))
}

// ---- fetch stub ----
const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  // the real client prefixes every route with /api (#151); fixtures are keyed by the bare path
  const path = new URL(url, location.origin).pathname.replace(/^\/api(?=\/)/, '')
  // let font/asset/HMR requests pass through to the real dev server
  if (!path.match(/^\/(to-read|pitches|history|analysis|conversations|chat|books|availability|me)/)) return realFetch(input as RequestInfo, init)
  const body = typeof init?.body === 'string' ? JSON.parse(init.body) : {}
  // The To Read stub keeps state, so a GET after an action agrees with what the action returned.
  if (path === '/to-read' && init?.method !== 'POST')
    return Promise.resolve(json({
      reading: toRead.filter((e) => e.state === 'reading'),
      saved: toRead.filter((e) => e.state === 'saved'),
    }))
  if (path === '/to-read' && body.pitch_id) {
    // Save on a chat row. `?savefail=1` answers 500 (the row's error state); `?saveslow=1`
    // never answers (the row stays on "Saving…").
    if (params.has('savefail')) return Promise.resolve(json({ detail: 'Internal Server Error' }, 500))
    if (params.has('saveslow')) return new Promise<Response>(() => {})
    const book = chatBooks.find((b) => b.pitch_id === body.pitch_id)
    if (!book) return Promise.resolve(json({ detail: 'That recommendation could not be found.' }, 404))
    const saved = entry({
      id: `t-${body.pitch_id}`, work_id: book.work_id, title: book.title, authors: book.authors, genres: [],
      series: 'series' in book ? book.series : undefined,
      created_at: new Date().toISOString(),
    })
    toRead = [saved, ...toRead.filter((e) => e.id !== saved.id)]
    return Promise.resolve(json(saved))
  }
  const verdict = path.match(/^\/pitches\/([^/]+)\/(dismiss|undismiss)$/)
  if (verdict)
    return Promise.resolve(json({ pitch_id: verdict[1], state: verdict[2] === 'dismiss' ? 'dismissed' : 'none' }))
  if (path === '/to-read') {
    // a title containing "nowhere" exercises the could-not-find-it message
    if (String(body.title ?? '').toLowerCase().includes('nowhere'))
      return Promise.resolve(json({ detail: "We couldn't find that book. Check the title and author." }, 422))
    const added = entry({
      id: `t${Date.now()}`, work_id: `w${Date.now()}`, title: body.title, authors: [body.author], genres: [],
      source: 'reader', created_at: new Date().toISOString(),
    })
    toRead = [added, ...toRead]
    return Promise.resolve(json(added))
  }
  const move = path.match(/^\/to-read\/([^/]+)\/(start|put-back|remove|restore|finish)$/)
  if (move) {
    const current = toRead.find((e) => e.id === move[1])
    if (!current) return Promise.resolve(json({ detail: 'That book is not on your list.' }, 404))
    const next = {
      start: { state: 'reading', format: body.format, started_at: new Date().toISOString() },
      'put-back': { state: 'saved', started_at: null },
      remove: { state: 'removed' },
      restore: { state: current.started_at ? 'reading' : 'saved' },
      finish: { state: 'finished' },
    }[move[2]]
    const updated = { ...current, ...next }
    toRead = toRead.map((e) => (e.id === move[1] ? updated : e))
    return Promise.resolve(json(move[2] === 'finish'
      ? { entry: updated, history_id: `h${Date.now()}`, read_number: 1, already_logged: false }
      : updated))
  }
  if (path === '/history/unrated') {
    const ask = new URL(url, location.origin).searchParams
    return Promise.resolve(json(shelf.ask(Number(ask.get('limit') ?? 20), Number(ask.get('offset') ?? 0), ask.get('skipped') === 'true')))
  }
  const entryPath = path.match(/^\/history\/([^/]+)(\/skip-rating)?$/)
  if (entryPath && init?.method === 'DELETE') {
    shelf.remove(entryPath[1])
    return Promise.resolve(json({ id: entryPath[1], deleted: true }))
  }
  if (entryPath?.[2]) return saved(() => json({ id: entryPath[1], skipped: shelf.skip(entryPath[1]) }))
  if (entryPath) return saved(() => json(shelf.rate(entryPath[1], body.rating ?? null)))
  if (path === '/history') {
    // Like the server: every whitespace-separated term must be in the title, an author name or a series.
    // (The server also compares a number of a series as a number: its "#1" does not find "#15".)
    const terms = (new URL(url, location.origin).searchParams.get('q') ?? '').toLowerCase().split(/\s+/).filter(Boolean)
    return Promise.resolve(json(shelf.rows.filter((h) =>
      terms.every((t) =>
        [h.title, ...h.authors, ...(h.series ?? []).map((s) => (s.number === null ? s.name : `${s.name} #${s.number}`))].some(
          (text) => text.toLowerCase().includes(t),
        )))))
  }
  if (path === '/analysis') {
    const answer = json(analysisFor(params.get('reader')))
    const slow = Number(params.get('slow') ?? 0)
    return slow > 0 ? new Promise<Response>((r) => setTimeout(() => r(answer), slow)) : Promise.resolve(answer)
  }
  if (path === '/conversations/current') return Promise.resolve(json(currentConversation))
  if (path === '/chat' && params.has('turn')) return Promise.resolve(chatStream(params.get('turn')!, body))
  // fixture badges and links (the real endpoint queries OverDrive, which a no-backend harness cannot)
  if (path === '/availability') return Promise.resolve(json(availability))
  if (path === '/me/libraries') return Promise.resolve(json({ libraries: [{ slug: 'kcls', name: 'King County Library System' }] }))
  if (path.startsWith('/me/claude-key')) return ownKeyAnswer(path, init?.method ?? 'GET', body)
  // other POST mutations (add / new conversation) — benign OK so the UI doesn't error
  return Promise.resolve(json({ ok: true }))
}

applyTheme(resolveInitialTheme())

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AuthProvider>
      {/* `#/history` (any route) opens the harness there; the default is the To Read tab */}
      <MemoryRouter initialEntries={[location.hash.slice(1) || '/to-read']}>
        <Routes>
          <Route element={<AppShell />}>
            <Route index element={<ChatView />} />
            <Route path="history" element={<HistoryView />} />
            <Route path="history/rate" element={<RateView />} />
            <Route path="history/:id/edit" element={<HistoryEditView />} />
            <Route path="to-read" element={<ToReadView />} />
            <Route path="analysis" element={<AnalysisView />} />
            <Route path="add" element={<AddBookView />} />
            <Route path="import" element={<ImportView />} />
            <Route path="settings" element={<SettingsView />} />
            <Route path="settings/claude-key" element={<SettingsView section="claude-key" />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </AuthProvider>
  </StrictMode>,
)
