import { screen, within } from '@testing-library/react'
import { expect } from 'vitest'

// Hardcover's API terms allow its aggregate data on a public site only "if it's mentioned to be
// Hardcover data" (ADR-131); the other sources are named because their data is shown as well.
export const CREDITED_SOURCES = [
  { name: 'Hardcover', href: 'https://hardcover.app' },
  { name: 'Google Books', href: 'https://books.google.com' },
  { name: 'Open Library', href: 'https://openlibrary.org' },
]

export function expectDataCredit() {
  const line = screen.getByText(/book details, genres and moods come in part from/i)
  for (const { name, href } of CREDITED_SOURCES) {
    const link = within(line).getByRole('link', { name })
    expect(link).toHaveAttribute('href', href)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link.getAttribute('rel')?.split(' ').sort()).toEqual(['noopener', 'noreferrer'])
  }
  expect(within(line).getAllByRole('link')).toHaveLength(CREDITED_SOURCES.length)
  return line
}
