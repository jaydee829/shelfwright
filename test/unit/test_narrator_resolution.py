"""GH #236: an incoming narrator name resolves to the existing Narrator row of the same person.

Persist matched on exact `lower(name)`, so "Kobna Holdbrook-Smith" (Hardcover) and "Kobna
Holdbrook Smith" (a model, or a reader's CSV) became two rows. The rule is the name's words in
order, ignoring case, accents and punctuation (`narrators.name_words`): stricter than the
scouts' `person_key`, a set of words, which would merge "R. R. Smith" into "R. Smith"."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest

from agentic_librarian.db.models import Author, Narrator
from agentic_librarian.etl import persist
from agentic_librarian.scouts.narrators import same_person_id

A = UUID("00000000-0000-0000-0000-00000000000a")
B = UUID("00000000-0000-0000-0000-00000000000b")
C = UUID("00000000-0000-0000-0000-00000000000c")


@pytest.mark.parametrize(
    ("incoming", "stored"),
    [
        ("Kobna Holdbrook Smith", "Kobna Holdbrook-Smith"),
        ("Kobna Holdbrook-Smith", "Kobna Holdbrook Smith"),
        ("kobna holdbrook-smith", "Kobna Holdbrook-Smith"),
        ("Jose Garcia", "José García"),
        ("José García", "Jose Garcia"),
        ("J.R.R. Tolkien", "J. R. R. Tolkien"),
        ("Steven  Pacey", "Steven Pacey"),
        ("Kobna Holdbrook–Smith", "Kobna Holdbrook-Smith"),
    ],
)
def test_a_spelling_of_the_same_name_resolves_to_the_stored_row(incoming, stored):
    assert same_person_id(incoming, [(A, stored)]) == A


@pytest.mark.parametrize(
    ("incoming", "stored"),
    [
        # Persist attaches a credit silently, so only the same words in the same order resolve:
        # a set of words would make each of these pairs one person (review of PR #237).
        ("R. R. Smith", "R. Smith"),
        ("J. J. Abrams", "J. Abrams"),
        ("Dan Dan", "Dan"),
        ("Lee James", "James Lee"),
        ("Smith, Jane", "Jane Smith"),
        # Two people who share a last name are two narrators.
        ("Jane Holdbrook-Smith", "Kobna Holdbrook-Smith"),
        ("Stephen Briggs", "Stephen Fry"),
        ("Ray Porter", "Rae Porter"),
        # One name a part of the other is not the same name (no initials or containment rule).
        ("Kobna Smith", "Kobna Holdbrook-Smith"),
        ("Tim Gerard Reynolds", "Tim Reynolds"),
    ],
)
def test_different_people_never_resolve_to_each_other(incoming, stored):
    assert same_person_id(incoming, [(A, stored)]) is None


def test_the_exact_name_wins_over_another_spelling():
    rows = [(A, "Kobna Holdbrook Smith"), (B, "Kobna Holdbrook-Smith")]

    assert same_person_id("kobna holdbrook-smith", rows) == B


def test_several_spellings_already_stored_resolve_the_same_way_every_time():
    # Before the merge tool runs, two rows can hold one person; always pick the same one.
    rows = [(C, "Kobna Holdbrook Smith"), (A, "KOBNA HOLDBROOK-SMITH."), (B, "Kobna  Holdbrook Smith")]

    assert same_person_id("Kobna Holdbrook–Smith", rows) == A
    assert same_person_id("Kobna Holdbrook–Smith", list(reversed(rows))) == A


@pytest.mark.parametrize("incoming", ["", "   ", "---"])
def test_a_name_with_no_words_matches_no_person(incoming):
    assert same_person_id(incoming, [(B, "Kobna Holdbrook-Smith"), (C, "")]) is None


# --- persist uses it for narrators only -----------------------------------------------------------


class _FakeQuery:
    def __init__(self, first):
        self._first = first

    def filter(self, *_args):
        return self

    def first(self):
        return self._first


class _FakeSession:
    """Answers the exact lower(name) query with `exact`, the (id, name) read with `rows`."""

    def __init__(self, *, exact=None, rows=()):
        self.exact = exact
        self.rows = list(rows)
        self.reads = 0
        self.got = []

    def query(self, _model):
        return _FakeQuery(self.exact)

    def execute(self, _statement):
        self.reads += 1
        return [SimpleNamespace(id=row_id, name=name) for row_id, name in self.rows]

    def get(self, model, row_id):
        self.got.append((model, row_id))
        return SimpleNamespace(id=row_id, model=model)


def test_persist_resolves_a_narrator_spelling_to_the_existing_row():
    session = _FakeSession(rows=[(A, "Kobna Holdbrook-Smith"), (B, "Jane Holdbrook-Smith")])

    found = persist.find_person(session, Narrator, "Kobna Holdbrook Smith", same_person=True)

    assert found.id == A
    assert session.got == [(Narrator, A)]


def test_persist_reads_the_names_only_when_the_exact_name_misses():
    exact = SimpleNamespace(id=B)
    session = _FakeSession(exact=exact, rows=[(A, "Kobna Holdbrook Smith")])

    assert persist.find_person(session, Narrator, "Kobna Holdbrook-Smith", same_person=True) is exact
    assert session.reads == 0


def test_persist_finds_no_narrator_for_a_new_person():
    session = _FakeSession(rows=[(A, "Kobna Holdbrook-Smith")])

    assert persist.find_person(session, Narrator, "Jane Holdbrook-Smith", same_person=True) is None
    assert session.got == []


# --- authors: the catalog lookup's fold, and only when one row answers to it (GH #285) -------------


@pytest.mark.parametrize(
    ("stored", "incoming"),
    [
        ("C.G. Drewe", "CG Drewe"),
        ("CG Drewe", "C. G. Drewe"),
        ("L. J. Arden", "LJ Arden"),
        ("Odile K. Le Marchant", "Odile K. LeMarchant"),
        ("Renée Ostrander", "Renee Ostrander"),
        ("Kobna Holdbrook-Smith", "Kobna Holdbrook Smith"),
    ],
)
def test_a_new_book_by_an_author_spelled_another_way_reuses_the_one_existing_row(stored, incoming):
    """A new book by "CG Drews" made a second author row beside "C.G. Drews": persist matched
    author rows by case only, while the lookup already treated the two as one author."""
    session = _FakeSession(rows=[(B, "Mara Ellison"), (A, stored)])

    found = persist.find_person(session, Author, incoming)

    assert found.id == A
    assert session.got == [(Author, A)]
    assert session.reads == 1


def test_an_author_spelled_as_stored_is_found_without_reading_every_name():
    exact = SimpleNamespace(id=B)
    session = _FakeSession(exact=exact, rows=[(A, "CG Drewe")])

    assert persist.find_person(session, Author, "C.G. Drewe") is exact
    assert session.reads == 0


def test_two_rows_that_answer_to_one_spelling_are_never_guessed_between():
    """Both "C.G. Drewe" and "CG Drewe" exist: a third spelling gets its own row, as before,
    and the reviewed author repair decides."""
    session = _FakeSession(rows=[(A, "C.G. Drewe"), (B, "CG Drewe")])

    assert persist.find_person(session, Author, "C. G. Drewe") is None
    assert session.got == []


@pytest.mark.parametrize(
    "incoming",
    [
        "C.J. Drewe",  # another initial
        "G.C. Drewe",  # the same letters in another order
        "C.G. Drewes",
        "C.G. Drewe Jr.",
        "Drewe, C.G.",  # word order is the repair's to judge
        "",
        "   ",
        "---",
    ],
)
def test_a_name_that_does_not_fold_to_the_stored_one_is_a_new_author(incoming):
    session = _FakeSession(rows=[(A, "C.G. Drewe")])

    assert persist.find_person(session, Author, incoming) is None
    assert session.got == []


def test_the_author_fold_is_the_catalog_lookups(monkeypatch):
    from agentic_librarian.enrichment import two_phase

    session = _FakeSession(rows=[(A, "C.G. Drewe")])
    assert persist.find_person(session, Author, "CG Drewe").id == A

    monkeypatch.setattr(two_phase, "_author_key", lambda name: name)
    assert persist.find_person(_FakeSession(rows=[(A, "C.G. Drewe")]), Author, "CG Drewe") is None


def test_narrators_keep_their_own_rule_words_in_order():
    """Unchanged (ADR-091): a narrator's initials written together are another narrator to
    persist; the narrator repair reviews those."""
    session = _FakeSession(rows=[(A, "C.G. Drewe")])

    assert persist.find_person(session, Narrator, "CG Drewe", same_person=True) is None
