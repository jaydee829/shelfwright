import './DataCredit.css'

// Hardcover's API terms allow its aggregate data (genres and moods are combined from its readers'
// tags) on a public site only "if it's mentioned to be Hardcover data" (ADR-131). Google Books and
// Open Library are the catalog's other sources whose details a reader sees.
function Source({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  )
}

export default function DataCredit() {
  return (
    <p className="data-credit">
      Book details, genres and moods come in part from{' '}
      <Source href="https://hardcover.app">Hardcover</Source>,{' '}
      <Source href="https://books.google.com">Google Books</Source> and{' '}
      <Source href="https://openlibrary.org">Open Library</Source>.
    </p>
  )
}
