# Frontend Visual QC Harness

A **dev-only** way to eyeball the real frontend views with realistic data — **no backend, no
Firebase, no database** — and to capture headless screenshots (which an AI agent can read back).
Built during the "Visual Identity v2" work; reuse it for any future design/visual change.

> Dev tooling only. `qc.html` is **not** a production build entry (Vite builds `index.html`), and
> the dummy `.env.local` is gitignored. Nothing here ships.

## What's in the repo

- **`frontend/qc.html`** — a standalone Vite entry (parallel to `index.html`).
- **`frontend/qc.tsx`** — the harness: it stubs `window.fetch` with fixture data, then renders the
  **real** `AppShell` + every view inside a `MemoryRouter`. Because `fetch` is stubbed, the real API
  client just reads the fixtures; no auth/token is needed. Update the fixtures at the top of this
  file to exercise different states (genres, read-status, tropes, ratings, chat messages, …).

## 1. One-time setup

The dev server needs a `.env.local` with the `VITE_FIREBASE_*` keys (otherwise `firebase.ts`'s
`getAuth()` throws and the page is blank). The harness stubs `fetch`, so **dummy values are fine** —
you do not need a real Firebase project:

```bash
# frontend/.env.local  (gitignored)
VITE_FIREBASE_API_KEY=AIzaSyDUMMY-local-qc-not-a-real-key-000000
VITE_FIREBASE_AUTH_DOMAIN=demo-local.firebaseapp.com
VITE_FIREBASE_PROJECT_ID=demo-local
VITE_FIREBASE_APP_ID=1:000000000000:web:0000000000000000000000
```

## 2. Look at it in your browser

```bash
cd frontend
npm run dev
# open http://localhost:5173/qc.html
```

It opens on **To Read**. Use the nav to move between views and the 🌙/☀ button (top bar) to
toggle light/dark. "New" markers mean new since the last visit, so a first visit shows none; to
see one, load the page once, then add a book (or seed `localStorage['seen:toread']` as below).

URL switches, for screenshots and for states the nav cannot reach:

- `qc.html#/history` (any route after `#`) opens the harness on that view; `qc.html#/` is Chat.
- `qc.html?empty=1` starts with an empty To Read list (the "Nothing saved yet" panel).
- `qc.html?reader=tagged#/analysis` shows Analysis for a reader whose books carry style tags
  (GH #72): the radar from scale positions, and a style cloud of vocabulary tags (hyphenated,
  multi-word, "Single POV"). Without the switch the fixture is a reader with legacy styles.
  In "Compare with your top authors", two authors have no shape, each with its own note
  when picked: Susanna Clarke (too few tagged books) and the invented Tamsin Rooke (four
  tagged books, but only one with a Warmth tag and two with a Humor tag; GH #267).
- `qc.html?reader=heavy#/analysis` shows a long-time reader (GH #255) at the sizes the API
  sends: 10 tropes and 20 style tags, with long names. The trope counts have one runaway trope
  and nine close together (200, 70, 60, … 45); `?reader=even` has the same names with an even
  slope (60 down to 16). Add `&slow=800` to answer `/analysis` 800 ms late, so the clouds mount
  after the page has rendered.
- `qc.html?reader=runaway|flat|long#/analysis` are the three count shapes of the
  no-word-dropped check (GH #265), each 10 tropes and 20 style tags: one leader far ahead,
  every count within 20% of the largest, and several labels of 30+ characters. The fixtures
  live in `src/test/cloudShapes.ts`, shared with the unit tests.
- `qc.html?ownkey=<state>#/settings` is the Settings page (the tab was "Libraries" until #192): the Libraries section,
  then the "Your own Claude key" section, on a stub of the key routes that keeps state like the server (a pasted key is
  never kept, only its last four characters). `#/settings/claude-key` is the key section's own address: the page opens
  scrolled to it, with the focus on its heading.
  `ownkey=off` (the feature is off) and `ownkey=fail` (the status cannot be read) show Libraries alone; `none`, `saved`,
  `switched-off` and `broken-<reason>` (`key_invalid`, `key_no_permission`, `no_credit`, `spend_limit`) are the saved
  states. `&answer=<outcome>` makes every save and Try again fail with that outcome (`malformed`, `admin_key`,
  `key_invalid`, `key_no_permission`, `check_unavailable`, `store_unavailable`, `too_many_checks`, `key_changed`,
  `no_key`, `network`); `&hold=1` holds them open (the "Checking…" state).
- `qc.html?saveslow=1#/` makes Save on a chat row never answer (the row stays on "Saving…").
- `qc.html?savefail=1#/` makes Save on a chat row fail (the "Couldn't save. Try again." line).

**The series line** (GH #300): `qc.html?series=1` is another made-up reader, whose books show every form of it, on every
page: `#/history`, `#/to-read`, `#/` (chat), `#/history/rate`, and Edit from a row's menu. The fixtures are in
`src/test/seriesShelf.ts`: one series, two, the smallest and largest of three, "#2.5", "#1-3", a series without a
number, long names (*European Travel for the Monstrous Gentlewoman*, *The Lightning Thief*: look at 360px), a book in no
series (*Project Hail Mary*, *Circe*: no gap), and a title that keeps its label (*Cross Kill (BookShots, #1)*).
`&rated=2&skipped=1` and `&ratefail=1` (below) work here too. Without the switch no answer holds a series, as from a server older than the client.

**Rating past books** (GH #334) needs `?ratings=many`: a History of 22 made-up reads, most without a
rating, two books read twice. Routes: `#/history` (the line above the books) and `#/history/rate`.

- `&rated=6&skipped=1` answers the first books beforehand: a reader who comes back. `&rated=12&skipped=1`
  leaves four, to reach the end quickly.
- `&ratefail=1` drops the connection on the first save ("Not saved."), `&rategone=1` answers it as if the
  entry had been deleted, `&rateslow=4000` answers every save that late ("Saving…").
- `&empty=1` leaves out the books in progress, so the first row is one with stars.

The stub keeps state and orders the books as the server does (`src/test/ratingShelf.ts`). Check that the
stars do not move from one book to the next, also when a save fails: go through every book of `?ratings=many` and
`?series=1` and compare the top of `.quick-panel .rate` (plus `scrollY`), at 360x640, 360x840, 360x841, 390x667, 390x844,
768x1024, 1280x640, 1280x720 and 1280x800. The heights in `RateView.css` come from that; a card's own need is its height
with `min-height: 0`.

**Chat** opens on a conversation whose two replies carry book rows in every state a reply can load
with: undecided (Not for me / Save), On your list, Reading now, Finished and Not for me
with Undo, including one long title beside the two choices and one beside a state label. The
`/pitches/*` and Save-by-pitch stubs answer like the server, so tapping Save shows "Saved" with
Undo, Undo returns the row to undecided, and a saved book then appears on the To Read tab.

`qc.html?chat=long#/` repeats that conversation to 38 messages (the page scrolls; use it to check
anything pinned in the thread, such as the message bar with New chat above the phone tab bar) `?chat=short` is two plain messages and `?chat=empty` has none. `?chat=dormant` opens the blank chat that offers to continue a conversation last active yesterday (GH #264; press Continue to load it), and `?chat=expired` the blank chat with nothing to continue. The
page, not the thread, is the scroll container: scroll with `scrollTo({ top, behavior: 'instant' })`.

**Who answered a reply** (GH #190): `qc.html?chat=labels#/` is a conversation with a plain reply (no label, as every
reader off the Claude allow-list sees), a Claude reply, and a reply the reader chose the standard model for (ADR-148);
`&key=reader` makes the Claude label one for the reader's own key (#192), and each stop one on the reader's own key (the error frame's `key_source: "reader"`: the block's words for that key, with Open Settings where it applies; `&kind=daily_cap` or `key_unread` are the stops at routing), and `&model=<id>` gives it another model id (a long unknown id checks that the label wraps on a narrow phone). `&turn=` decides what a sent message streams back:
`offer` stops the first send as Claude does before any tool (`&kind=`, default `key_invalid`) with the offer of the
standard model, and a press on either button then finishes with the reply and its label (`&hold=1` holds that turn
open after one step: the block while sending); `stopped` is a failure after a tool (no offer); `claude` finishes with a
Claude reply and its label; and `errors` ends each send with the next typed failure (every kind, then an unknown one),
so eleven sends show every failure sentence. Without `turn` a send gets the stub's old benign answer.

The To Read stub **keeps state**: Start reading, Put back, Remove, Undo, Finished and Add a book
all answer like the server and a later reload of the list agrees with them. The fixtures cover
every source (chat / reader / import) and both list states, including an imported
currently-reading book with no format (its Finished step asks for one) and a just-added book with
no tropes ("Enriching…"). Adding a book whose title contains `nowhere` returns the 422
"We couldn't find that book…" message.

The fixtures also cover every "why this rec" state (#68): *Project Hail Mary* ("Because you
loved" + two highlighted chips), *The Left Hand of Darkness* ("Because you read" + one),
*Jonathan Strange & Mr Norrell* (three highlighted chips, no line), *A Memory Called Empire*
(a very long because-title: capture it at 360px wide and check it stops at two lines with an
ellipsis, inside the card),
*The Fifth Season* (a line, no highlight), and *The Remains of the Day* / *Aurora* with no
because-data, which must look as they did before. Highlighted chips come first in `tropes`,
as the server sends them. Check the highlight in **both** themes (violet on light, teal on
dark), and that a phone shows three chips with the highlighted ones among them.

## 3. Headless screenshots (for an agent, or batch capture)

This is what lets an AI agent close the loop: drive the harness with Playwright, screenshot every
view in both themes, and read the PNGs.

```bash
cd frontend
npm i -D playwright          # not a committed dep — install on demand
npx playwright install chromium
node qc-shot.mjs             # create this file from the block below
```

`frontend/qc-shot.mjs` (kept out of git so it never touches `tsc`/CI; recreate as needed):

```js
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const URL = 'http://localhost:5173/qc.html'
const OUT = process.env.OUT || 'C:/Users/<you>/AppData/Local/Temp/qc-shots'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
// width >= 768 so the desktop nav rail (not the mobile bottom bar) is used
const page = await browser.newPage({ viewport: { width: 900, height: 1300 }, deviceScaleFactor: 2 })
const errors = []
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
page.on('pageerror', (e) => errors.push('PAGEERROR: ' + e.message))

await page.goto(URL, { waitUntil: 'networkidle' })
await page.waitForSelector('.toread-card', { timeout: 15000 })

const nav = (label) => page.locator('.nav .nav-item', { hasText: label }).click()
const shoot = async (name) => { await page.waitForTimeout(350); await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true }) }
async function setTheme(t) {
  const cur = await page.evaluate(() => document.documentElement.dataset.theme)
  if (cur !== t) { await page.locator('.theme-toggle').click(); await page.waitForTimeout(250) }
}

const views = [
  { name: 'toread', go: () => nav('To Read'), wait: '.toread-card' },
  { name: 'history', go: () => nav('History'), wait: '.history-row' },
  { name: 'analysis', go: () => nav('Analysis'), wait: 'h2' },
  { name: 'chat', go: () => nav('Chat'), wait: 'h2' },
  { name: 'add', go: () => nav('Add'), wait: 'form' },
]
for (const v of views) {
  await v.go()
  await page.waitForSelector(v.wait, { timeout: 15000 }).catch(() => {})
  await setTheme('light'); await shoot(`${v.name}-light`)
  await setTheme('dark'); await shoot(`${v.name}-dark`)
  await setTheme('light')
}
console.log('CONSOLE_ERRORS', JSON.stringify(errors))
await browser.close()
```

### No word dropped from the word clouds (GH #265)

d3-cloud silently leaves out a word it cannot place, and a screenshot does not show what is
missing. `frontend/qc-cloud-check.mjs` (committed; Playwright stays uninstalled) loads each
count shape at 360, 390 and 412 px wide, waits for both clouds to settle, and compares the
words drawn with the words given (the cloud's `aria-label`), and checks every word lies inside
the visible svg (a phone cloud is trimmed to its words' height). It exits 1 if any word is
missing or clipped, and names them.

```bash
cd frontend
npm i --no-save playwright && npx playwright install chromium   # once
npm run dev -- --port 5180 --strictPort                         # another shell
BASE=http://localhost:5180/qc.html node qc-cloud-check.mjs 5    # 5 loads per shape and width
```

`WIDTHS=1280` checks a desktop, `SHAPES=heavy,even,tagged` the other readers, and `SIZES=1`
prints each word's size in rank order (`v` = drawn vertically). Run it after any change to
`wordCloudLayout.ts`, the cloud's CSS width or the font. The unit tests check the same
property on a browserless model of d3-cloud (`src/test/cloudPacker.ts`), which is stricter
than the real layout and is evidence, not proof.

### Inspect computed styles (debugging a CSS issue)

```js
const info = await page.locator('.history-tropes .chip').first().evaluate((n) => {
  const cs = getComputedStyle(n)
  return { cls: n.className, background: cs.backgroundColor, boxShadow: cs.boxShadow, borderRadius: cs.borderRadius }
})
console.log(info)
```

### Quick A/B of a colour without editing source

Inject a stylesheet override at runtime, screenshot, repeat — no commits:

```js
await page.addStyleTag({ content: `.history-tropes .chip:not(.history-genre){ background:#e1c2ae!important; color:#6e271d!important }` })
await page.locator('.history-list').screenshot({ path: `${OUT}/variant.png` })
```

## Gotchas

- **Blank page** → missing/empty `.env.local` (Firebase `getAuth()` throws). Add the dummy values above.
- **Styles must load in the app's order** → `src/main.tsx` imports `index.css` after the components, so
  `primitives.css` wins over a component's rule of the same weight. `qc.tsx` imports it last for the same
  reason. Until 2026-12-28 it came first there, and the pictures of the rating card showed an edge and
  spacing the live app never had (#334; the owner chose to keep the live look). A component that means
  to restyle a primitive needs both classes (`.book-card.quick-card`).
- **`@import`ed CSS doesn't hot-reload** → editing `index.css` tokens or `styles/primitives.css` may
  need a hard reload (Ctrl+Shift+R); a fresh Playwright load always reflects the latest.
- **Nav click intercepted** → use viewport width ≥ 768 (below that the nav is a fixed bottom bar).
- **Stale fixtures** → if a view's data shape changes, update the fixtures in `qc.tsx`.
- **Stuck on "Loading…" / JSON parse error, or 404s in the console** → the `fetch` stub in `qc.tsx`
  must cover every route the view calls. It strips the `/api` prefix (#151) before matching, so
  fixtures are keyed by the bare path; a new endpoint needs adding to the match regex too
  (e.g. `/availability` returns `{}`, otherwise each Picks load logs two 404s).
- **Narrow-viewport top bar** → below 768px the support heart and theme toggle render as bare
  glyphs; capture at 390/375/360 to check the title and "Sign out" stay on one line.
- **Six tabs on a phone** → the bottom bar holds six tabs; at 360px each gets 60px. Capture
  `.nav` at 360 wide and check no label wraps or is clipped (`.nav-label` is `nowrap`, `.nav-item`
  has `min-width: 0`). A page that clips can still *look* tidy, so also assert
  `document.documentElement.scrollWidth <= clientWidth`.
- **A bar across the middle of a `fullPage` screenshot** → the top bar and the phone tab bar are
  sticky/fixed, and a full-page capture taken after any scroll stitches them in mid-image. For a
  whole-list image, set the viewport as tall as the page
  (`page.setViewportSize({ width, height: document.documentElement.scrollHeight })`), scroll to 0
  and take a plain viewport screenshot.
- **Inline steps on a card** → open the step (click Start reading / Finished / ✓ I read this), then
  `scrollIntoView({ block: 'center' })` on `.finish-step` before the viewport screenshot.
- **Screenshots show no "New" marker** → a fresh browser context is a first visit, which marks
  nothing. Seed `localStorage['seen:toread']` with the ids to treat as already seen
  (`context.addInitScript`); every other entry is then New.
