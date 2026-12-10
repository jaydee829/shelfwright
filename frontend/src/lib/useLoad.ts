import { useCallback, useEffect, useState } from 'react'
import { withRetry } from './retry'

export interface Load<T> {
  /** null until the fetch has succeeded — also null while failed. */
  data: T | null
  /** The fetch (and its one automatic retry) failed; render an error with `retry`. */
  failed: boolean
  retry: () => void
  /** Apply a local edit to loaded data. A no-op before a successful load, so a view can
   *  never build state on top of data it does not have. */
  update: (change: (current: T) => T) => void
}

/** A view's initial fetch, resolved to exactly one of loading / data / failed (GH #104).
 *  One automatic retry covers a cold-starting backend; a result that arrives after
 *  unmount or after a newer attempt is dropped.
 *
 *  `fetcher` must be referentially stable (module-level or memoised): a new identity
 *  refetches. */
export function useLoad<T>(fetcher: () => Promise<T>): Load<T> {
  const [state, setState] = useState<{ data: T | null; failed: boolean }>({ data: null, failed: false })
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let live = true
    withRetry(fetcher, { retries: 1, keepGoing: () => live })
      .then((data) => {
        if (live) setState({ data, failed: false })
      })
      .catch(() => {
        if (live) setState({ data: null, failed: true })
      })
    return () => {
      live = false
    }
  }, [fetcher, attempt])

  const retry = useCallback(() => {
    setState({ data: null, failed: false })
    setAttempt((n) => n + 1)
  }, [])

  const update = useCallback((change: (current: T) => T) => {
    setState((s) => (s.data === null ? s : { ...s, data: change(s.data) }))
  }, [])

  return { ...state, retry, update }
}
