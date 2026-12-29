import AuthorStyleCompare from '../components/AuthorStyleCompare'
import DataCredit from '../components/DataCredit'
import GenreMoodBars from '../components/GenreMoodBars'
import LoadError from '../components/LoadError'
import ProportionBar from '../components/ProportionBar'
import WordCloud from '../components/WordCloud'
import { getAnalysis, type Ranked } from '../api/client'
import { useLoad } from '../lib/useLoad'
import './AnalysisView.css'

function RankedList({ title, items }: { title: string; items: Ranked[] }) {
  return (
    <div className="ranked">
      <h3>{title}</h3>
      {items.length === 0 ? (
        <p className="muted">No data yet.</p>
      ) : (
        <ul>
          {items.map((it) => (
            <li key={it.name}>
              <span>{it.name}</span>
              <span className="count">{it.count}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// The server's floor when it names no minimum (GH #257).
const SIGNATURE_FLOOR = 3

const onBooks = (n: number) => `on ${n} of your book${n === 1 ? '' : 's'}`

function SignatureTropes({
  items,
  minBooks,
  booksRead,
  rated,
}: {
  items: Ranked[]
  minBooks: number
  booksRead: number
  rated: boolean
}) {
  if (items.length === 0) {
    return (
      <p className="muted">
        {booksRead === 0 ? 'No data yet.' : `No trope is on ${minBooks} or more of your books yet.`}
      </p>
    )
  }
  return (
    <>
      <p className="muted">
        The tropes that most set your reading apart from the catalog,
        {rated ? ' weighted by your ratings where you gave them,' : ''} each on at least {minBooks} of your books.
        Larger words rank higher.
      </p>
      <WordCloud items={items} ranking="Most distinctive" noun="trope" describeCount={onBooks} />
    </>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="analysis-section">
      <h3 className="section-title">{title}</h3>
      {children}
    </section>
  )
}

export default function AnalysisView() {
  const { data, failed, retry } = useLoad(getAnalysis)

  if (failed) return <LoadError what="your analysis" onRetry={retry} />
  if (data === null) return <p>Loading…</p>

  return (
    <div className="analysis">
      <h2>Analysis</h2>

      <Section title="Your reading">
        <div className="snapshot-grid">
          <div className="stat"><span className="stat-num">{data.snapshot.total_read}</span><span>books read</span></div>
          <div className="stat"><span className="stat-num">{data.snapshot.read_this_year}</span><span>this year</span></div>
          <div className="stat"><span className="stat-num">{data.snapshot.average_rating ?? '—'}</span><span>avg rating</span></div>
          <div className="stat"><span className="stat-num">{data.snapshot.distinct_authors}</span><span>authors</span></div>
        </div>
        <ProportionBar items={data.snapshot.formats} />
      </Section>

      <Section title="The shape of your reading">
        <AuthorStyleCompare radar={data.style_radar} authorStyles={data.author_radars} />
      </Section>

      <Section title="Your signature tropes">
        <SignatureTropes
          items={data.top_tropes}
          minBooks={data.signature_min_books ?? SIGNATURE_FLOOR}
          booksRead={data.snapshot.total_read}
          rated={data.snapshot.average_rating !== null}
        />
      </Section>

      <Section title="Genre & mood">
        <div className="two-col">
          <GenreMoodBars title="Genres" items={data.genres} />
          <GenreMoodBars title="Moods" items={data.moods} />
        </div>
      </Section>

      {data.style_cloud && data.style_cloud.length > 0 && (
        <Section title="Your style">
          <WordCloud items={data.style_cloud} />
        </Section>
      )}

      <Section title="Authors & narrators">
        <div className="two-col">
          <RankedList title="Authors" items={data.authors} />
          <RankedList title="Narrators" items={data.narrators} />
        </div>
      </Section>

      <DataCredit />
    </div>
  )
}
