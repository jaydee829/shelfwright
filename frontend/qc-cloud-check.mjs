// No-word-dropped check for the Analysis word clouds (GH #265), run against the QC harness.
// Loads qc.html?reader=<shape>#/analysis at each viewport width, waits for both clouds to
// settle, and compares the words drawn with the words the cloud was given (its aria-label),
// and that every word lies inside the visible svg.
// Exits 1 if any cloud dropped or clipped a word. See docs/frontend-visual-qc.md.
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
        // A word drawn partly outside the visible svg (a wrong trim, say) is lost too. The
        // text's box is its font box, taller than its ink: d3-cloud keeps the ink inside the
        // cloud, so a word at the top edge pokes its empty ascent out. Allow 0.35em across
        // the line (measured: up to 6px at 18px) and 1px along it.
        const frame = svg?.getBoundingClientRect()
        const clipped = texts
          .map((t) => {
            const r = t.getBoundingClientRect()
            const em = parseFloat(t.style.fontSize)
            const vertical = /rotate\(90/.test(t.getAttribute('transform') ?? '')
            const slack = { top: vertical ? 1 : 0.35 * em, bottom: vertical ? 1 : 0.35 * em, left: vertical ? 0.35 * em : 1, right: vertical ? 0.35 * em : 1 }
            const over = { top: frame.top - r.top, bottom: r.bottom - frame.bottom, left: frame.left - r.left, right: r.right - frame.right }
            const out = Object.entries(over).filter(([k, v]) => v > slack[k])
            return out.length ? `${t.textContent} (${out.map(([k, v]) => `${k} ${v.toFixed(1)}px`).join(', ')})` : null
          })
          .filter(Boolean)
        return {
          total,
          clipped,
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
        if (placed < c.total || c.clipped.length) dropped++
        const what = i === 0 ? 'tropes' : 'styles'
        console.log(`${width}px ${shape} ${what} run${run} cloud=${c.box} placed ${placed}/${c.total}` +
          (placed < c.total ? ` DROPPED ${missing.join(',')}` : '') +
          (c.clipped.length ? ` CLIPPED ${c.clipped.join(', ')}` : ''))
        if (process.env.SIZES)
          console.log('   sizes ' + ranks[i].map((n) => (c.size[n] ?? '-') + (c.rotate[n] === '90' ? 'v' : '')).join(', '))
      })
    }
  }
  await page.close()
}
await browser.close()
if (errors.length) console.log('PAGE_ERRORS', JSON.stringify(errors))
console.log(dropped ? `FAIL: ${dropped} of ${layouts} cloud layouts dropped or clipped a word` : `PASS: every word placed and visible in ${layouts} cloud layouts`)
process.exit(dropped || errors.length ? 1 : 0)
