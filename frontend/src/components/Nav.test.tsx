import { readFileSync } from 'node:fs'
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { MemoryRouter } from 'react-router'
import Nav from './Nav'

describe('Nav', () => {
  it.each([
    ['Chat', '/'],
    ['History', '/history'],
    ['To Read', '/to-read'],
    ['Analysis', '/analysis'],
    ['Add', '/add'],
    ['Libraries', '/settings'],
  ])('links the %s tab to %s', (name, href) => {
    render(<Nav />, { wrapper: MemoryRouter })
    expect(screen.getByRole('link', { name })).toHaveAttribute('href', href)
  })

  it('has exactly six tabs, To Read third, and no Picks tab', () => {
    render(<Nav />, { wrapper: MemoryRouter })
    const labels = screen.getAllByRole('link').map((a) => a.textContent)
    expect(labels).toEqual(['Chat', 'History', 'To Read', 'Analysis', 'Add', 'Libraries'])
  })

  it('draws the To Read tab with the bookmark glyph', () => {
    render(<Nav />, { wrapper: MemoryRouter })
    const path = screen.getByRole('link', { name: 'To Read' }).querySelector('svg path')
    expect(path?.getAttribute('d')).toMatch(/^M7\.5 4\.5 h9/)
  })

  // jsdom does no layout, so the six-tabs-at-360px fit is checked in the QC screenshots;
  // this pins the two rules that fit depends on.
  it('keeps labels on one line and lets tabs shrink to their share of a phone', () => {
    const css = readFileSync('src/components/Nav.css', 'utf8')
    expect(css).toMatch(/\.nav-label\s*\{[^}]*white-space:\s*nowrap/)
    expect(css).toMatch(/\.nav-item\s*\{[^}]*min-width:\s*0/)
  })
})
