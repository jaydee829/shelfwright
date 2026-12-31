import type { AnsweredBy } from '../api/client'
import { isAnsweredBy, replyModelText } from '../lib/replyModel'
import './ReplyModelLabel.css'

/** The small line under a chat reply that says which model answered. Lifted from the approved
 *  mock-up (PR #275); renders nothing for a reply without `answered_by`, which is every reply a
 *  reader off the Claude allow-list ever gets. */
export default function ReplyModelLabel({ answeredBy }: { answeredBy: AnsweredBy | undefined }) {
  if (!isAnsweredBy(answeredBy)) return null
  const text = replyModelText(answeredBy)
  if (!text) return null
  return <p className="reply-label">{text}</p>
}
