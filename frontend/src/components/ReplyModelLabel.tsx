import './ClaudeKeySettings.css'

/** The small line under a chat reply that says which model answered. */
export default function ReplyModelLabel({
  variant,
  model = 'Claude Sonnet 5.5',
  onOpenSettings,
}: {
  variant: 'claude' | 'fallback'
  model?: string
  onOpenSettings?: () => void
}) {
  if (variant === 'claude') return <p className="reply-label">{model}, your key</p>
  return (
    <p className="reply-label">
      Standard model. Your Claude key was not accepted (
      <button type="button" className="reply-label__link" onClick={onOpenSettings}>open Settings</button>).
    </p>
  )
}
