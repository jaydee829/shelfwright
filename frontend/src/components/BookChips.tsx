/** A book's genre and its first tropes, as chips. A book still being analysed has no tropes. */
export default function BookChips({ genre, tropes }: { genre?: string | null; tropes?: string[] }) {
  return (
    <div className="history-tropes">
      {tropes && tropes.length > 0 ? (
        <>
          {genre && <span className="chip history-genre">{genre}</span>}
          {tropes.map((t) => (
            <span key={t} className="chip">{t}</span>
          ))}
        </>
      ) : (
        <span className="history-enriching">Enriching…</span>
      )}
    </div>
  )
}
