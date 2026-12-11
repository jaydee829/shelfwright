import type { ToReadEntry } from '../api/client'

/** A saved, pitched To Read entry; override what a test cares about. */
export function toReadEntry(overrides: Partial<ToReadEntry> = {}): ToReadEntry {
  return {
    id: 'e1',
    work_id: 'w1',
    title: 'Project Hail Mary',
    authors: ['Andy Weir'],
    genres: ['science-fiction'],
    source: 'chat',
    state: 'saved',
    format: null,
    started_at: null,
    created_at: '2026-12-01T10:00:00+00:00',
    justification: 'The same joyful competence you asked for.',
    because_tropes: null,
    because_title: null,
    because_kind: null,
    tropes: ['Lone problem-solver', 'First contact', 'Unlikely friendship', 'Hard science', 'Amnesia'],
    read_status: 'new',
    last_read: null,
    rating: null,
    ...overrides,
  }
}
