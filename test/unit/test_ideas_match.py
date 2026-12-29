"""The rule of a good match and its order (GH #347, ADR-122). Pure."""

from __future__ import annotations

from uuid import UUID

import pytest

from agentic_librarian.ideas.match import Likeness, best_first, nearest_first

ELEMENTS = [UUID(int=n) for n in range(1, 4)]


def _like(
    n: int, shared: int, kind: str = "unknown", *, far: float = 0.25, not_known: tuple[str, ...] = ()
) -> Likeness:
    """Book ``n``, carrying ``shared`` of the three elements, the others ``far`` away."""
    distances = {element: 0.0 if place < shared else far for place, element in enumerate(ELEMENTS)}
    return Likeness(UUID(int=n), frozenset(ELEMENTS[:shared]), distances, kind, not_known)


@pytest.mark.parametrize(
    ("shared", "kind", "good"),
    [
        (2, "unknown", True),
        (2, "broadly", True),
        (3, "same", True),
        (1, "same", True),
        (1, "broadly", False),  # half of the catalog is "Fantasy"
        (1, "unknown", False),
        (0, "same", False),  # the kind alone is no idea
        (3, "other", False),
    ],
)
def test_two_of_the_four_things_an_idea_says(shared: int, kind: str, good: bool) -> None:
    assert _like(1, shared, kind).is_good is good


def test_what_nobody_has_noted_is_no_good_match_however_much_it_shares() -> None:
    assert not _like(1, 3, "same", not_known=("something light",)).is_good


def test_best_first_goes_by_what_they_have_then_by_how_near_the_rest_comes() -> None:
    books = [
        _like(1, 1, "same", far=0.1),
        _like(2, 2, "unknown", far=0.3),
        _like(3, 2, "unknown", far=0.2),
        _like(4, 2, "same", far=0.3),
        _like(5, 3, "broadly"),
        _like(6, 3, "same"),
    ]

    # Two elements before one and the kind, and the kind breaks no tie among equals but adds to what they have.
    assert [book.work_id.int for book in best_first(books)] == [6, 5, 4, 3, 2, 1]


def test_equal_books_keep_one_order_whatever_order_they_came_in() -> None:
    books = [_like(n, 2) for n in (3, 1, 2)]

    assert [b.work_id.int for b in best_first(books)] == [b.work_id.int for b in best_first(books[::-1])] == [1, 2, 3]


def test_nearest_first_goes_by_what_is_known_of_the_wishes_then_by_the_kind_and_names_no_match() -> None:
    books = [
        _like(1, 1, "unknown", far=0.1),
        _like(2, 1, "broadly", far=0.3),
        _like(3, 1, "broadly", far=0.2),
        _like(4, 1, "other", far=0.0),
        _like(5, 2, "unknown"),
        _like(6, 2, "same", not_known=("light",)),
    ]

    assert [book.work_id.int for book in nearest_first(books)] == [3, 2, 1, 6]


def test_an_element_that_cannot_be_measured_is_far_away() -> None:
    unmeasured = Likeness(
        UUID(int=1), frozenset(ELEMENTS[:2]), {**dict.fromkeys(ELEMENTS[:2], 0.0), ELEMENTS[2]: None}, "unknown"
    )

    assert unmeasured.distance == pytest.approx(1 / 3)
    assert best_first([unmeasured, _like(2, 2)])[0].work_id.int == 2
