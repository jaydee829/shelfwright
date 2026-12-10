import '@testing-library/jest-dom'
import { retryPolicy } from '../lib/retry'

// Automatic retries back off for real in the app; tests must not wait on wall-clock time.
retryPolicy.delayMs = 0
