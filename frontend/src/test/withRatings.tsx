import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import RatingsProvider from '../components/RatingsProvider'

/** What AppShell puts around every view: a router and the shared ratings. */
export function withRatings(initialEntries: Parameters<typeof MemoryRouter>[0]['initialEntries'] = ['/history']) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <MemoryRouter initialEntries={initialEntries}>
        <RatingsProvider>{children}</RatingsProvider>
      </MemoryRouter>
    )
  }
}
