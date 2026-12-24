"""The pure half of "why this rec" validation (GH #68): which of the model's trope names
survive against a work's catalog tropes, and what a rating does to the "because" line.
The half that reads the reader's history is in test/integration/test_pitch_service_db.py."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.pitches import service as pitches

ON_WORK = ["Found Family", "Enemies / Lovers", "Heist", "Slow Burn", "Unreliable Narrator"]


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (["Found Family"], ["Found Family"]),
        # the catalog's spelling is what is kept, whatever the model typed
        (["found family"], ["Found Family"]),
        (["  FOUND   family "], ["Found Family"]),
        (["Enemies / Lovers"], ["Enemies / Lovers"]),
        (["enemies  /  lovers"], ["Enemies / Lovers"]),
        # a paraphrase or a trope the work does not have is dropped, the rest kept
        (["Chosen Family", "Heist"], ["Heist"]),
        (["Enemies/Lovers"], None),
        (["Space Opera"], None),
        # duplicates collapse; the order given is the order kept
        (["Heist", "heist", "Found Family"], ["Heist", "Found Family"]),
        # five given, three kept
        (
            ["Slow Burn", "Heist", "Found Family", "Unreliable Narrator", "Enemies / Lovers"],
            ["Slow Burn", "Heist", "Found Family"],
        ),
        # the cap counts what survived, not what was sent
        (["Nope", "Nor This", "Not Here", "Heist"], ["Heist"]),
        ([], None),
        (None, None),
        # malformed shapes drop the field
        ("Found Family", None),
        ({"name": "Found Family"}, None),
        (7, None),
        # a non-string inside the list is skipped, not fatal
        ([None, 3, ["Heist"], "Heist"], ["Heist"]),
        (["", "   "], None),
    ],
)
def test_validate_because_tropes(given, expected):
    assert pitches.match_because_tropes(given, ON_WORK) == expected


def test_validate_because_tropes_on_a_work_with_no_tropes_is_none():
    assert pitches.match_because_tropes(["Found Family"], []) is None


def test_fifty_tropes_keep_at_most_three():
    assert pitches.MAX_BECAUSE_TROPES == 3
    assert pitches.match_because_tropes(ON_WORK * 10, ON_WORK) == ON_WORK[:3]


@pytest.mark.parametrize(
    ("rating", "kind"),
    [(5, "loved"), (4, "loved"), (3, "read"), (None, "read"), (2, None), (1, None)],
)
def test_because_kind_follows_the_rating(rating, kind):
    """Owner decision 2026-12-10: 4-5 stars "loved", unrated or 3 "read", 1-2 no line."""
    assert pitches.because_kind(rating) == kind


@pytest.mark.parametrize("title", ["Dune\x00", "\x00", "Dune \ud800", "x" * 2000, None, 7, ["Dune"], "", "   "])
def test_a_title_the_database_cannot_take_is_never_looked_up(title):
    """A NUL or lone surrogate makes the driver raise, which would turn one bad field into
    "Nothing was presented" for every pick. No session is touched: None would raise."""
    assert pitches.history_titles(None, user_id=None, titles=[title]) == {}


@pytest.mark.parametrize(
    ("tropes", "title", "expected"),
    [
        (["Heist"], "", True),
        ([], "The Martian", True),
        (["", "Heist"], None, True),
        ([], "", False),
        (None, None, False),
        # blank or malformed values are "sent nothing": they must not wipe stored reasons
        ([], "   ", False),
        (["", "  "], "", False),
        ('["Heist"]', "", False),
        ([None, 3], 7, False),
        ({"a": 1}, ["x"], False),
    ],
)
def test_supplies_because(tropes, title, expected):
    assert pitches.supplies_because(tropes, title) is expected


HITS = {
    "the martian": pitches.HistoryTitle(work_id=None, title="The Martian", rating=5),
    "artemis": pitches.HistoryTitle(work_id=None, title="Artemis", rating=None),
    "randomize": pitches.HistoryTitle(work_id=None, title="Randomize", rating=2),
}


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("The Martian", ("The Martian", "loved")),
        # the catalog's current title is shown, however the stored one is cased
        ("the  MARTIAN", ("The Martian", "loved")),
        ("Artemis", ("Artemis", "read")),
        # rated 1 or 2 since the pitch: the line goes, and so does the title
        ("Randomize", (None, None)),
        # no longer in the reader's history
        ("Project Hail Mary", (None, None)),
        (None, (None, None)),
        ("", (None, None)),
        (["not", "a", "title"], (None, None)),
    ],
)
def test_because_line_is_decided_at_read_time(stored, expected):
    assert pitches.because_line(HITS, stored) == expected


def test_a_saved_book_is_a_reason_worded_saved():
    """Owner decision 2026-12-16: a book on the To Read list echoes a pick like a read one,
    and its rating is not consulted (it has none: it is not in the reader's history)."""
    hits = {"the left hand of darkness": pitches.HistoryTitle(None, "The Left Hand of Darkness", None, saved=True)}
    assert pitches.because_line(hits, "the left hand of DARKNESS") == ("The Left Hand of Darkness", "saved")


def test_a_history_hit_is_never_worded_saved():
    assert not pitches.HistoryTitle(None, "Artemis", None).saved
    assert pitches.because_line(HITS, "Artemis") == ("Artemis", "read")


# --- the reason's title is matched to the reader's books by the lookup's title rule (GH #285) ---
#
# `because_title` stores a catalog title, and it was matched to the reader's history by that
# title, case and whitespace aside. An import stores "Fourth Wing (The Empyrean, #1)" and the
# Librarian says "Fourth Wing": the reason was dropped at pitch time, and a stored reason went
# blank when a works-merge gave the surviving work the labelled title.

ME = UUID("00000000-0000-0000-0000-0000000000aa")
W1, W2, W3 = (UUID(f"00000000-0000-0000-0000-00000000000{n}") for n in (1, 2, 3))
LABELLED = "Fourth Wing (The Empyrean, #1)"


class _Books:
    """A session that answers the history statement with `reads` (work id, title, rating),
    newest read first, and the To Read statement with `listed` (work id, title)."""

    def __init__(self, reads=(), listed=()):
        self.reads, self.listed = list(reads), list(listed)
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return iter(self.listed if "to_read" in str(statement) else self.reads)


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


@pytest.mark.parametrize(
    ("reason", "in_history"),
    [
        ("Fourth Wing", LABELLED),
        (LABELLED, "Fourth Wing"),
        ("fourth  WING", LABELLED),
        # The lookup's fold, not a new one: punctuation and "&" are the title rule's.
        ("Butcher and Blackbird", "Butcher & Blackbird (The Ruinous Love Trilogy, #1)"),
        ("Les Miserables", "Les Misérables"),
        # ... and its one leading article: "Martian" was no reason for "The Martian" before.
        ("Martian", "The Martian"),
    ],
)
def test_a_reason_is_found_in_history_under_the_books_other_spelling(reason, in_history):
    session = _Books(reads=[(W1, in_history, 5)])

    hits = pitches.history_titles(session, user_id=ME, titles=[reason])

    assert hits == {" ".join(reason.lower().split()): pitches.HistoryTitle(W1, in_history, 5)}
    # The line names the book as the catalog holds it now.
    assert pitches.because_line(hits, reason) == (in_history, "loved")
    assert len(session.statements) == 1  # found in history: the list is not read


@pytest.mark.parametrize(
    ("reason", "in_history"),
    [
        ("Mistborn", "Mistborn: Secret History"),
        ("Mistborn: Secret History", "Mistborn"),
        ("Mistborn", "Mistborn: The Final Empire (Mistborn, #1)"),
        (LABELLED, "Fourth Wing (The Empyrean, #2)"),
        ("Fourth Wing", "Fourth Wing 2"),
        ("Wing", LABELLED),
        ("Martians", "The Martian"),
    ],
)
def test_another_book_whose_title_begins_alike_is_not_the_reason(reason, in_history):
    session = _Books(reads=[(W1, in_history, 5)], listed=[(W2, in_history)])

    hits = pitches.history_titles(session, user_id=ME, titles=[reason])

    assert hits == {}
    assert pitches.because_line(hits, reason) == (None, None)


def test_a_kind_label_is_dropped_too_because_the_rule_is_the_lookups():
    """Not asked for on its own: it follows from using the lookup's title rule, which takes
    "X" and "X: A Novel" for one book (and "X: Stories", a named residual of that rule)."""
    session = _Books(reads=[(W1, "First Lie Told: A Novel", 4)])

    assert pitches.history_titles(session, user_id=ME, titles=["First Lie Told"]) == {
        "first lie told": pitches.HistoryTitle(W1, "First Lie Told: A Novel", 4)
    }


def test_a_copy_that_matches_in_full_decides_before_one_that_matches_without_its_label():
    """A bare reason beside two volumes and a bare copy: the bare copy is the book named. The
    low rating of the volume read last is another book's."""
    session = _Books(
        reads=[(W2, "Hollow Tide (Marrow Coast, #2)", 1), (W1, "Hollow Tide", 5), (W3, "Unrelated", 2)],
    )

    assert pitches.history_titles(session, user_id=ME, titles=["hollow tide"]) == {
        "hollow tide": pitches.HistoryTitle(W1, "Hollow Tide", 5)
    }


def test_copies_that_match_alike_are_judged_together_as_before():
    """Unchanged: the most recently read copy is named, and the latest rating that exists
    decides (an unrated re-read does not hide it)."""
    session = _Books(reads=[(W2, LABELLED, None), (W1, LABELLED, 2), (W2, LABELLED, 5)])

    hits = pitches.history_titles(session, user_id=ME, titles=["Fourth Wing"])

    assert hits == {"fourth wing": pitches.HistoryTitle(W2, LABELLED, 2)}
    assert pitches.because_line(hits, "Fourth Wing") == (None, None)


def test_a_reason_not_in_history_is_found_on_the_list_by_the_same_rule():
    session = _Books(reads=[(W3, "Unrelated", 5)], listed=[(W2, LABELLED), (W1, LABELLED)])

    hits = pitches.history_titles(session, user_id=ME, titles=["Fourth Wing", "Unrelated", "Nowhere"])

    assert hits == {
        "unrelated": pitches.HistoryTitle(W3, "Unrelated", 5),
        "fourth wing": pitches.HistoryTitle(W2, LABELLED, None, saved=True),  # the most recently saved
    }
    assert pitches.because_line(hits, "Fourth Wing") == (LABELLED, "saved")
    assert len(session.statements) == 2


def test_history_decides_before_the_list_when_the_book_is_in_both_under_two_spellings():
    session = _Books(reads=[(W1, LABELLED, 1)], listed=[(W2, "Fourth Wing")])

    hits = pitches.history_titles(session, user_id=ME, titles=["Fourth Wing"])

    assert hits == {"fourth wing": pitches.HistoryTitle(W1, LABELLED, 1)}
    assert len(session.statements) == 1


def test_validate_because_stores_the_catalog_title_of_the_book_found_by_the_rule():
    session = _Books(reads=[(W1, LABELLED, 5)])

    kept = pitches.validate_because(session, user_id=ME, work_id=W2, because_tropes=None, because_title="Fourth Wing")
    itself = pitches.validate_because(session, user_id=ME, work_id=W1, because_tropes=None, because_title="Fourth Wing")

    assert kept == (None, LABELLED)
    assert itself == (None, None)  # never the pitched book itself


def test_both_statements_read_only_this_readers_books_and_name_their_columns():
    """Another reader's history can never satisfy a reason: the reader is the statement's own
    filter (executed against two readers in test_pitch_service_db). No title is compared in
    SQL, so nothing the rule accepts is narrowed out; column-explicit (CLAUDE.md rule 11)."""
    reads, listed = _sql(pitches.reader_reads_select(ME)), _sql(pitches.reader_list_select(ME))

    assert reads.startswith("SELECT works.id, works.title, reading_history.user_rating \nFROM works JOIN editions")
    assert "WHERE reading_history.user_id = %(user_id_1)s::UUID ORDER BY" in reads.replace("\n", " ")
    assert "reading_history.date_completed DESC" in reads
    assert listed.startswith("SELECT works.id, works.title \nFROM works JOIN to_read")
    assert "WHERE to_read.user_id = %(user_id_1)s::UUID AND to_read.state IN" in listed.replace("\n", " ")
    assert "to_read.created_at DESC" in listed
    for statement in (reads, listed):
        assert "lower(" not in statement and "LIKE" not in statement
