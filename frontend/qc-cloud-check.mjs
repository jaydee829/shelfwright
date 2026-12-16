// No-word-dropped check for the Analysis word clouds (GH #265), run against the QC harness.
// Loads qc.html?reader=<shape>#/analysis at each viewport width, waits for both clouds to
// settle, and compares the words drawn with the words the cloud was given (its aria-label).
// Exits 1 if any cloud dropped a word. See docs/frontend-visual-qc.md.
//
//   npm i --no-save playwright && npx playwright install chromium   # once; not a dependency
//   npm run dev -- --port 5180 --strictPort                         # in another shell
//   BASE=http://localhost:5180/qc.html node qc-cloud-check.mjs [runs]
//
// Env: BASE (default http://localhost:5173/qc.html), WIDTHS (default 360,390,412),
// SHAPES (default runaway,flat,long), SIZES=1 to print each word's size by rank ("v" = vertical).
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://localhost:5173/qc.html'
const RUNS = Number(process.argv[2] || 3)
const WIDTHS = (process.env.WIDTHS || '360,390,412').split(',').map(Number)
const SHAPES = (process.env.SHAPES || 'runaway,flat,long').split(',')

// What both clouds show once they have stopped changing.
async function readClouds(page) {
  let last = ''
  let stable = 0
  let clouds = []
  for (let i = 0; i < 60 && stable < 4; i++) {
    await page.waitForTimeout(250)
    clouds = await page.$$eval('.word-cloud', (els) =>
      els.map((c) => {
        const total = Number((c.getAttribute('aria-label') || '').match(/of (\d+) word/)?.[1] ?? 0)
        const svg = c.querySelector('svg')
        const texts = svg ? [...svg.querySelectorAll('text')] : []
        return {
          total,
          box: svg ? `${svg.getAttribute('width')}x${svg.getAttribute('height')}` : '',
          size: Object.fromEntries(texts.map((t) => [t.textContent, Math.round(parseFloat(t.style.fontSize))])),
          rotate: Object.fromEntries(texts.map((t) => [t.textContent, /rotate\((-?\d+)/.exec(t.getAttribute('transform'))?.[1]])),
        }
      }),
    )
    const key = JSON.stringify(clouds.map((c) => Object.keys(c.size).length))
    stable = key === last ? stable + 1 : 0
    last = key
  }
  return clouds
}

const browser = await chromium.launch()
const errors = []
let dropped = 0
let layouts = 0
for (const width of WIDTHS) {
  const page = await browser.newPage({ viewport: { width, height: 900 } })
  page.on('pageerror', (e) => errors.push(e.message))
  for (const shape of SHAPES) {
    for (let run = 0; run < RUNS; run++) {
      await page.goto(`${BASE}?reader=${shape}#/analysis`, { waitUntil: 'networkidle' })
      await page.waitForSelector('.word-cloud svg', { timeout: 15000 })
      const clouds = await readClouds(page)
      // rank order, as the cloud preprocesses names (a leading article is dropped)
      const data = await page.evaluate(() => fetch('/api/analysis').then((r) => r.json()))
      const ranks = [data.top_tropes, data.style_cloud].map((list) =>
        [...list].sort((a, b) => b.count - a.count).map((w) => w.name.replace(/^(the|a|an)\s+/i, '')),
      )
      clouds.forEach((c, i) => {
        layouts++
        const placed = Object.keys(c.size).length
        const missing = ranks[i].map((n, r) => (c.size[n] === undefined ? `#${r + 1}` : null)).filter(Boolean)
        if (placed < c.total) dropped++
        const what = i === 0 ? 'tropes' : 'styles'
        console.log(`${width}px ${shape} ${what} run${run} cloud=${c.box} placed ${placed}/${c.total}` +
          (placed < c.total ? ` DROPPED ${missing.join(',')}` : ''))
        if (process.env.SIZES)
          console.log('   sizes ' + ranks[i].map((n) => (c.size[n] ?? '-') + (c.rotate[n] === '90' ? 'v' : '')).join(', '))
      })
    }
  }
  await page.close()
}
await browser.close()
if (errors.length) console.log('PAGE_ERRORS', JSON.stringify(errors))
console.log(dropped ? `FAIL: ${dropped} of ${layouts} cloud layouts dropped a word` : `PASS: every word placed in ${layouts} cloud layouts`)
process.exit(dropped || errors.length ? 1 : 0)
