/** Mutable so the test setup can zero the backoff; production code never writes it. */
export const retryPolicy = { delayMs: 800 }

/** Worth a second attempt: a network/token failure (no HTTP status) or a 5xx. A 4xx is the
 *  server's considered answer — repeating the request cannot change it. Duck-typed on
 *  `status` rather than `instanceof ApiError` so it holds when a test mocks the client.
 *
 *  Known cost: a bug that throws inside a fetcher (no status either) is retried before it
 *  surfaces. Accepted — telling it apart from a token-refresh or fetch failure would mean
 *  enumerating error classes from two libraries, and the retries are bounded reads. */
export function isTransient(err: unknown): boolean {
  const status = (err as { status?: unknown } | null)?.status
  return typeof status !== 'number' || status >= 500
}

interface RetryOptions {
  /** Extra attempts after the first. */
  retries: number
  /** Checked after each backoff; false abandons the retry and rethrows. */
  keepGoing?: () => boolean
}

/** Run `fn`, retrying transient failures with exponential backoff. Only for idempotent reads. */
export async function withRetry<T>(fn: () => Promise<T>, { retries, keepGoing }: RetryOptions): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await fn()
    } catch (err) {
      if (attempt >= retries || !isTransient(err)) throw err
      await new Promise((resolve) => setTimeout(resolve, retryPolicy.delayMs * 2 ** attempt))
      if (keepGoing && !keepGoing()) throw err
    }
  }
}
