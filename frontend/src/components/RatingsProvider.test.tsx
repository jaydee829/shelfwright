import { act, render, screen } from '@testing-library/react'
import { StrictMode, useEffect } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../auth/firebase', () => ({ getIdToken: vi.fn().mockResolvedValue(null) }))

import { useRatings } from '../lib/useRatings'
import RatingsProvider from './RatingsProvider'

let say: (text: string) => void
function Voice() {
  const ratings = useRatings()
  useEffect(() => {
    say = ratings.say
  }, [ratings])
  return null
}
const app = (
  <MemoryRouter>
    <RatingsProvider>
      <Voice />
    </RatingsProvider>
  </MemoryRouter>
)

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

// The words are spoken a moment later, by a timer. One that outlives the page sets the state of a
// component that is gone, and in a test it fires when there is no window any more.
describe('RatingsProvider: its voice', () => {
  it('leaves no timer running when the page goes', () => {
    const { unmount } = render(app)
    act(() => say('Saltglass: 4 stars, saved.'))
    expect(vi.getTimerCount()).toBe(1)
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('starts none for a save that is answered after the page has gone', () => {
    const { unmount } = render(app)
    unmount()
    say('Saltglass: 4 stars, saved.')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('still speaks when React mounts it twice, as it does in development', () => {
    render(<StrictMode>{app}</StrictMode>)
    act(() => say('Saltglass: 4 stars, saved.'))
    act(() => vi.runAllTimers())
    expect(screen.getByTestId('said')).toHaveTextContent('Saltglass: 4 stars, saved.')
  })
})
