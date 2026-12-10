import LineIcon from './LineIcon'
import './LoadError.css'

/** The shared "this view's data didn't load" state (GH #104): what failed, and a way back. */
export default function LoadError({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <div className="load-error" role="alert">
      <LineIcon name="retry" size={40} className="load-error-seal" />
      <h2 className="load-error-title">Couldn't load {what}</h2>
      <p className="load-error-body">Shelfwright didn't answer. Check your connection and try again.</p>
      <button type="button" className="btn" onClick={onRetry}>
        Try again
      </button>
    </div>
  )
}
