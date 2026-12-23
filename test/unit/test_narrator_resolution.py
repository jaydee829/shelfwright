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


# --- authors: a stricter rule than the lookup's, and only when one row answers to it (GH #285) -----

# The four author-row pairs prod held (issue #285's count of 2026-12-23).
PROD_PAIRS = [
    ("C.G. Drews", "CG Drews"),
    ("L. J. Andrews", "LJ Andrews"),
    ("T. L. Greylock", "TL Greylock"),
    ("Ursula K. LeGuin", "Ursula K. Le Guin"),
]


@pytest.mark.parametrize(("one", "other"), [*PROD_PAIRS, ("Kobna Holdbrook-Smith", "Kobna Holdbrook Smith")])
def test_a_new_book_by_an_author_spelled_another_way_reuses_the_one_existing_row(one, other):
    """A new book by "CG Drews" made a second author row beside "C.G. Drews": persist matched
    author rows by case only."""
    for stored, incoming in ((one, other), (other, one)):
        session = _FakeSession(rows=[(B, "Mara Ellison"), (A, stored)])

        found = persist.find_person(session, Author, incoming)

        assert found.id == A
        assert session.got == [(Author, A)]
        assert session.reads == 1


@pytest.mark.parametrize(
    ("one", "other"),
    [
        # PR #306 review: the lookup's fold made each of these one author, and persist shares
        # an author row with no review. Initials written together must be written in capitals.
        ("J. O. Walton", "Jo Walton"),
        ("A.L. Ewing", "Al Ewing"),
        ("A. Li Smith", "Ali Smith"),
        ("C.G. Drews", "Cg Drews"),
        ("C.G. Drews", "cg drews"),
        ("O'Brien Marsh", "OBrien Marsh"),
        # No accent or mark is removed: another spelling, or another name altogether in scripts
        # where the mark is part of the word.
        ("Renée Ostrander", "Renee Ostrander"),
        ("राम", "रीमा"),
        ("かとう", "がとう"),
        # Another initial, another order, another word, a suffix.
        ("C.G. Drews", "C.J. Drews"),
        ("C.G. Drews", "G.C. Drews"),
        ("C.G. Drews", "C.G. Drewes"),
        ("C.G. Drews", "C.G. Drews Jr."),
        ("C.G. Drews", "Drews, C.G."),
        # Letters regrouped across a word boundary are not one name.
        ("Ab Cole", "A Bcole"),
        ("De La Cruz", "Del Acruz"),
    ],
)
def test_a_name_that_is_not_the_stored_one_respaced_is_a_new_author(one, other):
    assert not persist.same_author_spelling(one, other)
    assert not persist.same_author_spelling(other, one)
    for stored, incoming in ((one, other), (other, one)):
        session = _FakeSession(rows=[(A, stored)])

        assert persist.find_person(session, Author, incoming) is None
        assert session.got == []


@pytest.mark.parametrize(
    ("one", "other"),
    [
        *PROD_PAIRS,
        ("De La Cruz", "Dela Cruz"),
        ("de la cruz", "DeLaCruz"),
        ("Mc Carthy", "McCarthy"),
        ("J.R.R. Vance", "JRR Vance"),
    ],
)
def test_the_same_letters_respaced_are_one_spelling(one, other):
    assert persist.same_author_spelling(one, other)
    assert persist.same_author_spelling(other, one)


@pytest.mark.parametrize("incoming", ["", "   ", "---"])
def test_a_name_with_no_words_names_no_author(incoming):
    session = _FakeSession(rows=[(A, "C.G. Drews"), (B, "---")])

    assert persist.find_person(session, Author, incoming) is None
    assert session.got == []


def test_an_author_spelled_as_stored_is_found_without_reading_every_name():
    exact = SimpleNamespace(id=B)
    session = _FakeSession(exact=exact, rows=[(A, "CG Drews")])

    assert persist.find_person(session, Author, "C.G. Drews") is exact
    assert session.reads == 0


def test_two_rows_that_answer_to_one_spelling_are_never_guessed_between():
    """Both "C.G. Drews" and "CG Drews" exist: a third spelling gets its own row, as before,
    and the reviewed author repair decides."""
    session = _FakeSession(rows=[(A, "C.G. Drews"), (B, "CG Drews")])

    assert persist.find_person(session, Author, "C. G. Drews") is None
    assert session.got == []


def test_the_author_row_rule_is_stricter_than_the_lookups_fold():
    """The lookup's fold (`two_phase._author_key`) also needs the title to match; this rule
    attaches a credit on the name alone, so it equates less (PR #306 review)."""
    from agentic_librarian.enrichment import two_phase

    for one, other in (("Renée Ostrander", "Renee Ostrander"), ("J. O. Walton", "Jo Walton")):
        assert two_phase._author_key(one) == two_phase._author_key(other)
        assert not persist.same_author_spelling(one, other)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("JO WALTON", "J. O. Walton"),
        ("ALI SMITH", "A. Li Smith"),
        ("HOMER", "H. Omer"),
        ("AL EWING", "A.L. Ewing"),
        # Initials in a name written all in capitals cannot be told from a word: a miss, a
        # second author row, as on main.
        ("CG DREWS", "C.G. Drews"),
        ("CG DREWS", "C. G. DREWS"),
    ],
)
def test_a_name_written_all_in_capitals_is_no_evidence_of_initials(one, other):
    """PR #306 second review: "the one word is written in capitals" was read off the word
    alone, so a name shouted in capitals (an import, a catalog record) passed for initials and
    "JO WALTON" was credited to the row of "J. O. Walton". Capitals say "initials" only in a
    name that also holds a lower-case letter."""
    assert not persist.same_author_spelling(one, other)
    assert not persist.same_author_spelling(other, one)
    assert persist.find_person(_FakeSession(rows=[(A, other)]), Author, one) is None


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("LEIGH BARDUGO", "Leigh Bardugo"),  # case alone: the old rule, which runs first
        ("LEIGH BARDUGO", "Leigh  Bardugo."),
        ("CG Drews", "C.G. Drews"),
        ("CG Drews", "C. G. DREWS"),
        ("URSULA K. LEGUIN", "Ursula K. Le Guin"),  # words of several letters, together or apart
    ],
)
def test_capitals_do_not_stop_the_spellings_the_rule_already_took(one, other):
    assert persist.same_author_spelling(one, other)
    assert persist.same_author_spelling(other, one)


def test_narrators_keep_their_own_rule_words_in_order():
    """Unchanged (ADR-091): a narrator's initials written together are another narrator to
    persist; the narrator repair reviews those."""
    session = _FakeSession(rows=[(A, "C.G. Drews")])

    assert persist.find_person(session, Narrator, "CG Drews", same_person=True) is None
