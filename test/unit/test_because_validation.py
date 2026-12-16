"""The pure half of "why this rec" validation (GH #68): which of the model's trope names
survive against a work's catalog tropes, and what a rating does to the "because" line.
The half that reads the reader's history is in test/integration/test_pitch_service_db.py."""

from __future__ import annotations

import pytest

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
