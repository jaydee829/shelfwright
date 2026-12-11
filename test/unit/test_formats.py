"""The four-format vocabulary and its one normaliser (GH #81)."""

from __future__ import annotations

import pytest

from agentic_librarian.core.formats import (
    CANONICAL_FORMATS,
    UnknownFormatError,
    canonical_format,
    require_format,
)


def test_the_vocabulary_is_exactly_four_formats():
    assert CANONICAL_FORMATS == ("ebook", "audiobook", "paperback", "hardcover")


@pytest.mark.parametrize("fmt", CANONICAL_FORMATS)
def test_a_canonical_format_maps_to_itself(fmt):
    assert canonical_format(fmt) == fmt


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        # The non-canonical values in production on 2026-12-11.
        ("e-book", "ebook"),
        ("trade paperback", "paperback"),
        ("mass market paperback", "paperback"),
        ("audio drama", "audiobook"),
        # Goodreads bindings the CSV import already collapsed.
        ("Kindle Edition", "ebook"),
        ("kindle", "ebook"),
        ("Hardback", "hardcover"),
        ("Audio CD", "audiobook"),
        ("Audible Audio", "audiobook"),
        ("audio", "audiobook"),
        ("Mass Market Paperback", "paperback"),
        # Other spellings of the same four things.
        ("E-Book", "ebook"),
        ("e book", "ebook"),
        ("epub", "ebook"),
        ("audio book", "audiobook"),
        ("Audio Cassette", "audiobook"),
        ("MP3 CD", "audiobook"),
        ("softcover", "paperback"),
        ("Soft Cover", "paperback"),
        ("mass-market paperback", "paperback"),
        ("hard cover", "hardcover"),
        ("Leatherbound", "hardcover"),
        ("leather bound", "hardcover"),
        ("Library Binding", "hardcover"),
        # Case, padding and separators never matter.
        ("  EBOOK  ", "ebook"),
        ("Trade\tPaperback", "paperback"),
        ("trade_paperback", "paperback"),
        ("AUDIOBOOK", "audiobook"),
    ],
)
def test_a_known_variant_collapses_to_its_canonical_format(variant, expected):
    assert canonical_format(variant) == expected


@pytest.mark.parametrize(
    "value",
    ["", "   ", "Unknown", "graphic novel", "board book", "paperbacks and ebooks", "ebook, audiobook", None, 7, True],
)
def test_an_unrecognised_value_has_no_canonical_format(value):
    assert canonical_format(value) is None


def test_every_variant_resolves_inside_the_vocabulary():
    from agentic_librarian.core import formats

    assert set(formats._VARIANTS.values()) == set(CANONICAL_FORMATS)
    # A key that is not in folded form could never be looked up.
    assert all(formats._fold(key) == key for key in formats._VARIANTS)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("e-book", "ebook"), ("Trade Paperback", "paperback"), ("hardcover", "hardcover"), (" AUDIO CD ", "audiobook")],
)
def test_require_format_returns_the_canonical_format(value, expected):
    assert require_format(value) == expected


@pytest.mark.parametrize("value", ["Unknown", " Graphic Novel ", "", "   ", None, 7, True, ["ebook"]])
def test_require_format_refuses_anything_outside_the_vocabulary(value):
    with pytest.raises(UnknownFormatError) as excinfo:
        require_format(value)

    assert str(excinfo.value) == f"format must be one of ebook, audiobook, paperback, hardcover; got {value!r}"
    assert excinfo.value.value == value
    # Callers that already catch ValueError for bad input keep working.
    assert isinstance(excinfo.value, ValueError)
