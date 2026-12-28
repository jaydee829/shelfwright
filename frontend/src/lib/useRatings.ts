import { createContext, useContext, useSyncExternalStore } from 'react'
import type { RatingState, RatingStore } from './ratingStore'

export interface Ratings {
  store: RatingStore
  /** Say something to a screen reader; the newest text wins. */
  say: (text: string) => void
}

export const RatingsContext = createContext<Ratings | null>(null)

export function useRatings(): Ratings {
  const ratings = useContext(RatingsContext)
  if (!ratings) throw new Error('useRatings must be used within RatingsProvider')
  return ratings
}

/** One entry's rating on its way to the server; undefined when nothing has been done to it.
 *  Renders again only when that entry changes, so a tap does not redraw a long list. */
export function useRating(id: string): RatingState | undefined {
  const { store } = useRatings()
  return useSyncExternalStore(store.subscribe, () => store.get(id))
}

/** Whether this is the entry rated last: the one whose row says "Saved" and offers Undo. */
export function useIsLastRated(id: string): boolean {
  const { store } = useRatings()
  return useSyncExternalStore(store.subscribe, () => store.lastId === id)
}

/** The whole store, for a view that shows more than one entry: renders again on every change. */
export function useRatingStore(): RatingStore {
  const { store } = useRatings()
  useSyncExternalStore(store.subscribe, () => store.version)
  return store
}
