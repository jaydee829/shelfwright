import { useEffect, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { skipRating, updateHistory } from '../api/client'
import { RatingStore, type RatingApi } from '../lib/ratingStore'
import { RatingsContext, type Ratings } from '../lib/useRatings'
import { STAR_HELP_ID } from './StarRating'

// keepalive: a reader who rates a book and closes the page at once has still rated it.
const API: RatingApi = {
  save: (id, rating, signal) => updateHistory(id, { rating }, { signal, keepalive: true }),
  skip: (id, signal) => skipRating(id, { signal, keepalive: true }),
}

/** A screen reader announces a live region only when its text changes, so the same words twice
 *  ("4 stars, saved") need an empty moment between them. */
const EMPTY_MOMENT_MS = 60

/** Puts the newest text in the live region after an empty moment, for as long as the page is there: a save
 *  can be answered after it has gone, and then there is nobody left to tell. */
class Voice {
  #speak: (text: string) => void
  #timer: ReturnType<typeof setTimeout> | undefined
  #isOn = true

  constructor(speak: (text: string) => void) {
    this.#speak = speak
  }

  /** On from the start, and again after the unmount that React makes in development as a check. */
  on(): void {
    this.#isOn = true
  }

  off(): void {
    this.#isOn = false
    clearTimeout(this.#timer)
  }

  say = (text: string): void => {
    if (!this.#isOn) return
    clearTimeout(this.#timer)
    this.#speak('')
    this.#timer = setTimeout(() => this.#speak(text), EMPTY_MOMENT_MS)
  }
}

/** Holds the ratings on their way to the server while the reader is signed in, and the few things
 *  every group of stars on the page shares: the help text, the "not saved" pattern and the voice. */
export default function RatingsProvider({ children }: { children: ReactNode }) {
  const [spoken, setSpoken] = useState('')
  const [voice] = useState(() => new Voice(setSpoken))
  const [ratings] = useState<Ratings>(() => ({ store: new RatingStore(API, voice.say), say: voice.say }))
  useEffect(() => {
    voice.on()
    return () => voice.off()
  }, [voice])

  // "You rated 3 books" belongs to the way back from the rating screen, not to a later visit.
  const { pathname } = useLocation()
  const rating = pathname === '/history' || pathname === '/history/rate'
  useEffect(() => {
    if (!rating) ratings.store.setVisitRated(0)
  }, [rating, ratings])

  // A book deleted elsewhere is named on one visit to History, not again on the next.
  useEffect(() => {
    if (pathname === '/history') return () => ratings.store.told()
  }, [pathname, ratings])

  return (
    <RatingsContext value={ratings}>
      {children}
      <p className="sr-only" id={STAR_HELP_ID}>
        Arrow keys move between the stars. Space or Enter chooses a rating, or press 1 to 5. Press the chosen star
        again to clear it.
      </p>
      <div className="sr-only" role="status" aria-live="polite" data-testid="said">
        {spoken}
      </div>
      <svg width="0" height="0" aria-hidden="true" style={{ position: 'absolute' }}>
        <defs>
          <pattern id="star-hatch" width="2.8" height="2.8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect className="star-hatch" width="1" height="2.8" />
          </pattern>
        </defs>
      </svg>
    </RatingsContext>
  )
}
