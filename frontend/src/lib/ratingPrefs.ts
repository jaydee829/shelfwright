/** What this browser remembers about rating past books (GH #334). Kept here and not on the
 *  server because losing it costs little: the line shows again, or the first words are repeated. */
const LINE_HIDDEN = 'rating-line-hidden'
const SCREEN_USED = 'rating-screen-used'

function read(key: string): boolean {
  try {
    return localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

function set(key: string): void {
  try {
    localStorage.setItem(key, '1')
  } catch {
    /* storage unavailable (private mode): remembered for this page only */
  }
}

/** The reader turned the line in History into the button beside "Import history". */
export const isRatingLineHidden = () => read(LINE_HIDDEN)
export const rememberRatingLineHidden = () => set(LINE_HIDDEN)

/** The reader has answered about a book on the rating screen before. */
export const hasUsedRatingScreen = () => read(SCREEN_USED)
export const rememberRatingScreenUsed = () => set(SCREEN_USED)
