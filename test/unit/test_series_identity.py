"""GH #300: when two works' series links say they are one book (series/identity.py; pure)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from agentic_librarian.series import identity
from agentic_librarian.series.names import HARDCOVER, TITLE_LABEL
from agentic_librarian.series.service import LinkPlace

DISCWORLD, CITY_WATCH, OTHER = UUID(int=3), UUID(int=2), UUID(int=1)


def place(position=None, end=None, compilation=False, source=HARDCOVER) -> LinkPlace:
    return LinkPlace(
        None if position is None else Decimal(str(position)),
        None if end is None else Decimal(str(end)),
        compilation,
        source,
    )


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (place(1), True),
        (place("41.00"), True),
        (place(0), False),  # a prequel
        (place(0.5), False),  # two different novellas are often both at one half position
        (place(1.5), False),
        (place(), False),  # in the series, place unknown
        (place(1, 3, True), False),  # an omnibus sits at the position of its first book
        (place(1, None, True), False),  # a compilation whose range the source did not give
        (place(1, 2), False),
    ],
)
def test_a_main_volume_is_one_book_at_a_whole_position_from_one(link, expected):
    assert identity.is_main_volume(link) is expected


def test_the_same_main_volume_of_one_series_is_one_place():
    assert identity.same_volumes({DISCWORLD: place(8)}, {DISCWORLD: place("8.00", source=TITLE_LABEL)}) == [DISCWORLD]


def test_every_series_in_which_they_share_a_volume_is_named_in_one_order():
    first = {DISCWORLD: place(8), CITY_WATCH: place(1)}

    assert identity.same_volumes(first, dict(reversed(first.items()))) == [CITY_WATCH, DISCWORLD]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param({DISCWORLD: place(8)}, {CITY_WATCH: place(8)}, id="the same number of two series"),
        pytest.param({DISCWORLD: place(8)}, {DISCWORLD: place(15)}, id="two volumes"),
        pytest.param({DISCWORLD: place(1.5)}, {DISCWORLD: place(1.5)}, id="two novellas at one half position"),
        pytest.param({DISCWORLD: place(1, 3, True)}, {DISCWORLD: place(1, 3, True)}, id="two omnibuses"),
        pytest.param({DISCWORLD: place(1)}, {DISCWORLD: place(1, 3, True)}, id="a book and the omnibus that opens on it"),
        pytest.param({DISCWORLD: place(8)}, {DISCWORLD: place()}, id="one place is not known"),
        pytest.param({DISCWORLD: place(8)}, {}, id="one is in no series"),
        # Live: Ender's Game and Earth Unaware are both "The Enderverse" #1, and #1 and #13 of
        # its publication order.
        pytest.param(
            {DISCWORLD: place(1), OTHER: place(1)}, {DISCWORLD: place(1), OTHER: place(13)}, id="apart in another series"
        ),
        pytest.param(
            {DISCWORLD: place(1), OTHER: place()},
            {DISCWORLD: place(1), OTHER: place(None, None, True)},
            id="a compilation beside a single volume elsewhere",
        ),
    ],
)  # fmt: skip
def test_anything_else_is_not_one_place(first, second):
    assert identity.same_volumes(first, second) == []
    assert identity.same_volumes(second, first) == []


def test_a_series_only_one_of_them_is_in_says_nothing_against_them():
    assert identity.same_volumes({DISCWORLD: place(8), CITY_WATCH: place(1)}, {DISCWORLD: place(8)}) == [DISCWORLD]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("The Way of Kings, Part 1", True),
        ("The Way of Kings Part Two", True),
        ("The Way of Kings, Pt. II", True),
        ("The Eye of the World, Part 1 of 2: From The Two Rivers", True),
        ("The Way of Kings (3 of 5)", True),
        ("The Way of Kings", False),
        ("Part of Your World", False),
        ("The Name of the Wind, Book 1", False),
        ("Catch-22", False),
        (None, False),
    ],
)
def test_a_title_that_says_it_is_a_part_of_a_book(title, expected):
    assert identity.names_a_part(title) is expected
