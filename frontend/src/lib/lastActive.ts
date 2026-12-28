/** When a dormant conversation was last active, in plain words for the Continue offer (#264):
 *  "from earlier today", "from yesterday", "from 3 days ago". Counts calendar days on the
 *  reader's own clock, so a chat from late last night is "yesterday" even if under a day ago. */
export function lastActiveLabel(iso: string, now: Date = new Date()): string {
  const then = new Date(iso)
  if (Number.isNaN(then.getTime())) return ''
  // Day numbers from local dates via Date.UTC, so a daylight-saving change cannot skew the count.
  const dayNumber = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86_400_000
  const days = dayNumber(now) - dayNumber(then)
  if (days <= 0) return 'from earlier today'
  if (days === 1) return 'from yesterday'
  return `from ${days} days ago`
}
