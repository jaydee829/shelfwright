"""Whether the reader's message says anything about a format (GH #429, pitches/format_match.py)."""

from __future__ import annotations

import pytest

from agentic_librarian.core.formats import FORMAT_SPELLINGS
from agentic_librarian.pitches.format_match import mentions_format


@pytest.mark.parametrize(
    "message",
    [
        "I'm starting the Kindle version",
        "the audiobook",
        "AUDIOBOOKS",
        "Back to it, audiobooks this time",
        "I'll get the e-book",
        "ebooks only for me",
        "on my e-reader",
        "I'll listen to it on my commute",
        "Listening to it now!",
        "I listened to the first one",
        "she listens on the bus",
        "I grabbed it on Audible",
        "borrowing it on Libby",
        "on my Kobo",
        "on the Nook",
        "Hardback, from the library",
        "hardcovers look nice",
        "paperbacks are cheaper",
        "a trade paperback copy",
        "the print copy",
        "a physical copy",
        "on paper",
        "a hard copy",
        # The model reads which one is meant; the tool only sees that a format was spoken of.
        "Not the audiobook, I'll start it though",
        "I read it on Kindle before, this time the audiobook",
        "No, the audiobook this time",
    ],
)
def test_a_message_that_speaks_of_a_format_mentions_one(message):
    assert mentions_format(message) is True


@pytest.mark.parametrize("spelling", sorted(FORMAT_SPELLINGS))
def test_every_spelling_the_catalog_takes_is_a_format_word(spelling):
    assert mentions_format(f"I'll start the {spelling} version tonight.") is True


@pytest.mark.parametrize(
    "message",
    [
        "I'll start with the first one",
        "Sounds great, I'll read it",
        "",
        "yes",
        "Hörbuch",  # another language is not seen: the reader is asked once, then their answer is taken
        "the first one you said",
        "I'm starting it today",
    ],
)
def test_a_message_without_a_format_word_mentions_none(message):
    assert mentions_format(message) is False


def test_a_format_word_in_the_title_of_the_book_being_started_does_not_count():
    assert mentions_format("I'll start The Audiobook Killer", ["The Audiobook Killer"]) is False
    # Written without its leading article, its series label or its subtitle, it is still the title.
    assert mentions_format("starting audiobook killer tonight", ["The Audiobook Killer (Pod Files, #1)"]) is False
    assert mentions_format("starting The Audiobook Killer", ["The Audiobook Killer: A Mystery"]) is False


def test_a_format_named_beside_the_title_still_counts():
    assert mentions_format("I'll start The Audiobook Killer in paperback", ["The Audiobook Killer"]) is True


def test_any_of_the_titles_given_blanks_itself():
    """The model's title and the catalog's may be spelled apart; each one blanks the reader's copy of it."""
    message = "I'll start The Audiobook Killer"
    assert mentions_format(message, ["The Audio Book Killer", "The Audiobook Killer"]) is False
    assert mentions_format(message, ["The Audio Book Killer"]) is True


def test_a_non_string_mentions_none():
    assert mentions_format(None) is False
    assert mentions_format(["audiobook"]) is False
