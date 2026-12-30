"""Which format the reader's message names (GH #429, pitches/format_match.py)."""

from __future__ import annotations

import pytest

from agentic_librarian.core.formats import CANONICAL_FORMATS, FORMAT_SPELLINGS
from agentic_librarian.pitches.format_match import named_format


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("I'm starting the Kindle version", "ebook"),
        ("the audiobook", "audiobook"),
        ("I'll get the e-book", "ebook"),
        ("on my e-reader", "ebook"),
        ("I'll listen to it on my commute", "audiobook"),
        ("Listening to it now!", "audiobook"),
        ("I grabbed it on Audible", "audiobook"),
        ("Hardback, from the library", "hardcover"),
        ("a trade paperback copy", "paperback"),
        ("PAPERBACK", "paperback"),
    ],
)
def test_a_message_that_names_one_format_names_it(message, expected):
    assert named_format(message) == expected


@pytest.mark.parametrize(("spelling", "fmt"), sorted(FORMAT_SPELLINGS.items()))
def test_every_spelling_the_catalog_takes_names_its_format_in_a_sentence(spelling, fmt):
    assert named_format(f"I'll start the {spelling} version tonight.") == fmt


@pytest.mark.parametrize(
    "message",
    [
        "I'll start with the first one",
        "Sounds great, I'll read it",
        "",
        "I'm starting it today",
    ],
)
def test_a_message_without_a_format_names_none(message):
    assert named_format(message) is None


@pytest.mark.parametrize(
    "message",
    ["I'll read the print copy", "a physical copy", "I have it on paper", "a hard copy", "the printed edition"],
)
def test_a_word_for_either_printed_format_names_none(message):
    assert named_format(message) is None


@pytest.mark.parametrize(
    "message",
    [
        "not the audiobook",
        "I don't have the ebook",
        "No, the paperback",
        "never the audiobook for this one",
        "Not the audiobook, the paperback",
        "I can't listen to it",
    ],
)
def test_a_negated_format_names_none(message):
    assert named_format(message) is None


@pytest.mark.parametrize(
    "message",
    ["I have the paperback but I'll listen to the audiobook", "ebook or audiobook, not sure", "Kindle and hardcover"],
)
def test_two_formats_name_none(message):
    assert named_format(message) is None


def test_the_same_format_twice_is_one_format():
    assert named_format("The audiobook! Audible has the audiobook on sale") == "audiobook"


def test_a_format_word_in_the_title_of_the_book_being_started_is_not_read():
    assert named_format("I'll start The Audiobook Killer", ["The Audiobook Killer"]) is None
    # Written without its leading article, its series label or its subtitle, it is still the title.
    assert named_format("starting audiobook killer tonight", ["The Audiobook Killer (Pod Files, #1)"]) is None
    assert named_format("starting The Audiobook Killer", ["The Audiobook Killer: A Mystery"]) is None


def test_a_format_named_beside_the_title_still_counts():
    assert named_format("I'll start The Audiobook Killer in paperback", ["The Audiobook Killer"]) == "paperback"


def test_a_non_string_names_none():
    assert named_format(None) is None
    assert named_format(["audiobook"]) is None


def test_every_answer_is_a_canonical_format():
    for message in ("kindle", "audible", "hardback", "softcover", "listen"):
        assert named_format(message) in CANONICAL_FORMATS
