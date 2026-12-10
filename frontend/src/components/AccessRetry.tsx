import './NotInvited.css'

/** "We couldn't find out whether you're allowed in" — shared by the auth gate's access
 *  probe and the request-access status check so a transient failure looks the same at
 *  either step, and never reads as "you were not invited". Rendered inside a
 *  `.notinvited-card`. */
export default function AccessRetry({
  email,
  onRetry,
  onSignOut,
}: {
  email: string | null | undefined
  onRetry: () => void
  onSignOut: () => void
}) {
  return (
    <>
      <h1 className="notinvited-title">
        <span className="notinvited-gilt" aria-hidden="true">✦</span> Couldn't check your access
      </h1>
      <p className="notinvited-body" role="alert">
        Something went wrong reaching Shelfwright. Your sign-in{email ? <> as <strong>{email}</strong></> : null} is
        fine — please try again.
      </p>
      <button type="button" className="btn notinvited-submit notinvited-retry" onClick={onRetry}>
        Try again
      </button>
      <button type="button" className="btn btn--ghost notinvited-signout" onClick={onSignOut}>
        Sign out
      </button>
    </>
  )
}
