"""GH #300: the title label against Hardcover's links, and the two-of-three vote.

One case per line of the design's "Not a disagreement" list and per row of its two-of-three
table. Every case asserts every stored link and every ruling (CLAUDE.md rule 1)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from agentic_librarian.series import compare
from agentic_librarian.series.compare import (
    ANOTHER_POSITION,
    ANOTHER_SERIES,
    HARDCOVER_OUTVOTED,
    LABEL_OUTVOTED,
    NO_TWO_AGREE,
    NOT_SETTLED,
    SECOND_NAME,
)
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, TITLE_LABEL, SeriesClaim, SeriesLink, series_key


def hc(name: str, position, series_id: int, **more) -> SeriesLink:
    place = None if position is None else Decimal(str(position))
    return SeriesLink(
        name=name,
        key=series_key(name),
        position=place,
        position_text=None if place is None else str(position),
        source=HARDCOVER,
        hardcover_series_id=series_id,
        **more,
    )


def label(name: str, position, end=None) -> SeriesLink:
    return SeriesLink(
        name=name,
        key=series_key(name),
        position=Decimal(str(position)),
        position_end=None if end is None else Decimal(str(end)),
        position_text=str(position) if end is None else f"{position}-{end}",
        is_compilation=end is not None,
        source=TITLE_LABEL,
    )


def claim(name: str, position=None) -> SeriesClaim:
    return SeriesClaim(series_key(name), None if position is None else Decimal(str(position)))


DISCWORLD = hc("Discworld", 8, 1018, main_books_count=41)
CITY_WATCH = hc("Discworld - Ankh-Morpork City Watch", 1, 11094, main_books_count=8)
CRADLE_4 = hc("Cradle", 4, 2001)
PETER_GRANT = hc("Peter Grant", 1, 2002)


def outcomes(plan: compare.SeriesPlan) -> list[tuple[str, str, str]]:
    return [(ruling.dispute.kind, ruling.dispute.label.key, ruling.outcome) for ruling in plan.rulings]


# --- one source only ----------------------------------------------------------------------------


def test_with_no_label_hardcovers_links_are_all_stored():
    plan = compare.plan_links([], [DISCWORLD, CITY_WATCH])
    assert plan.links == (DISCWORLD, CITY_WATCH)
    assert plan.rulings == ()
    assert plan.withheld is False


@pytest.mark.parametrize("hardcover", [None, []])
def test_with_no_answer_from_hardcover_the_label_is_used_alone(hardcover):
    """No record, a refused record, a request that dropped its series part (None), or a record
    that lists no series ([]): each is "no answer", never "in no series"."""
    entries = [label("Discworld", 8), label("City Watch", 1)]
    plan = compare.plan_links(entries, hardcover)
    assert plan.links == tuple(entries)
    assert all(link.source == TITLE_LABEL and link.agreed_with is None for link in plan.links)
    assert plan.rulings == ()


def test_neither_source_has_a_series():
    assert compare.plan_links([], None) == compare.SeriesPlan(links=())


# --- not a disagreement -------------------------------------------------------------------------


def test_the_label_names_one_of_several_series_hardcover_lists():
    """Label "(Discworld, #8)"; Hardcover has Discworld #8 and City Watch #1. Both are stored."""
    plan = compare.plan_links([label("Discworld", 8)], [DISCWORLD, CITY_WATCH])
    assert plan.links == (DISCWORLD, CITY_WATCH)
    assert plan.rulings == ()
    assert compare.find_disputes([label("Discworld", 8)], [DISCWORLD, CITY_WATCH]) == []


def test_names_that_differ_only_by_what_the_key_drops_agree():
    empyrean = hc("The Empyrean", 1, 3001)
    plan = compare.plan_links([label("Empyrean", 1)], [empyrean])
    assert plan.links == (empyrean,)
    assert plan.rulings == ()


def test_hardcover_has_the_series_with_no_position_and_the_label_gives_one():
    """The position is taken, and the stored link says truthfully who gave it: its source is
    the label (PR #317 review). Hardcover's id still says which series it is."""
    unplaced = hc("The Empyrean", None, 3001)
    plan = compare.plan_links([label("The Empyrean", 2)], [unplaced])
    assert plan.links == (replace(unplaced, position=Decimal("2"), position_text="2", source=TITLE_LABEL),)
    assert (plan.links[0].hardcover_series_id, plan.links[0].agreed_with) == (3001, None)
    assert plan.rulings == ()


def test_one_position_written_two_ways_agrees():
    assert compare.plan_links([label("Cradle", "4")], [hc("Cradle", 4.0, 2001)]).rulings == ()
    omnibus = hc("Dune", 1, 4001, position_end=Decimal("3"), is_compilation=True)
    plan = compare.plan_links([label("Dune", 1, 3)], [omnibus])
    assert plan.links == (omnibus,)
    assert plan.rulings == ()


# --- the two disputes ---------------------------------------------------------------------------


def test_another_position_is_a_dispute():
    (dispute,) = compare.find_disputes([label("Cradle", 3)], [CRADLE_4, DISCWORLD])
    assert (dispute.kind, dispute.label.key, dispute.hardcover) == (ANOTHER_POSITION, "cradle", (CRADLE_4,))


def test_a_single_volume_against_a_range_from_the_same_start_is_a_dispute():
    """Book 1 and the omnibus 1-3 are two different volumes."""
    omnibus = hc("Dune", 1, 4001, position_end=Decimal("3"), is_compilation=True)
    (dispute,) = compare.find_disputes([label("Dune", 1)], [omnibus])
    assert dispute.kind == ANOTHER_POSITION


def test_another_series_is_a_dispute_against_all_of_hardcovers_links():
    (dispute,) = compare.find_disputes([label("Rivers of London", 1)], [PETER_GRANT])
    assert (dispute.kind, dispute.label.key, dispute.hardcover) == (ANOTHER_SERIES, "rivers of london", (PETER_GRANT,))


# --- two of three: another position -------------------------------------------------------------


def test_position_dispute_open_library_sides_with_hardcover():
    plan = compare.plan_links([label("Cradle", 3)], [CRADLE_4], (claim("Cradle", 4),))
    assert plan.links == (CRADLE_4,)
    assert outcomes(plan) == [(ANOTHER_POSITION, "cradle", LABEL_OUTVOTED)]
    assert plan.withheld is False


def test_position_dispute_open_library_sides_with_the_label():
    """All of Hardcover's links, but this series at the label's position: the label is the
    link's source, Open Library the source that agreed, and Hardcover's id still says which
    series it is."""
    plan = compare.plan_links([label("Cradle", 3)], [CRADLE_4, DISCWORLD], (claim("Cradle Series", 3),))
    assert plan.links == (
        replace(CRADLE_4, position=Decimal("3"), position_text="3", source=TITLE_LABEL, agreed_with=OPEN_LIBRARY),
        DISCWORLD,
    )
    assert plan.links[0].hardcover_series_id == 2001
    assert outcomes(plan) == [(ANOTHER_POSITION, "cradle", HARDCOVER_OUTVOTED)]


@pytest.mark.parametrize(
    "claims",
    [
        (),  # Open Library holds the book and lists no series
        (claim("Cradle", 7),),  # a third position
        (claim("Cradle"),),  # the series with no position: a subject cannot settle a position
        (claim("Sacred Beasts", 3),),  # another series at the label's number
        (claim("Cradle", 3), claim("Cradle", 4)),  # its editions say both
    ],
)
def test_position_dispute_no_two_agree_stores_nothing_for_the_book(claims):
    """None of the book's links, Hardcover's undisputed ones included."""
    plan = compare.plan_links([label("Cradle", 3)], [CRADLE_4, DISCWORLD], claims)
    assert plan.links == ()
    assert outcomes(plan) == [(ANOTHER_POSITION, "cradle", NO_TWO_AGREE)]
    assert plan.withheld is True


def test_open_librarys_single_number_never_corroborates_a_range():
    """Open Library gives one number. Label "#1-3" (an omnibus), Hardcover #2, Open Library #1:
    nobody said "1 to 3" but the label, so the range must not be stored as settled
    (PR #317 review). No two agree."""
    omnibus_label = label("Dune", 1, 3)
    plan = compare.plan_links([omnibus_label], [hc("Dune", 2, 4001)], (claim("Dune", 1),))

    assert plan.links == ()
    assert outcomes(plan) == [(ANOTHER_POSITION, "dune", NO_TWO_AGREE)]


def test_a_single_volume_both_other_sources_give_beats_hardcovers_range():
    """Label "#1", Hardcover the omnibus 1-3, Open Library #1: two say the single volume."""
    omnibus = hc("Dune", 1, 4001, position_end=Decimal("3"), is_compilation=True)
    plan = compare.plan_links([label("Dune", 1)], [omnibus], (claim("Dune", 1),))

    assert plan.links == (
        replace(
            omnibus,
            position_end=None,
            is_compilation=False,
            source=TITLE_LABEL,
            agreed_with=OPEN_LIBRARY,
        ),
    )
    assert outcomes(plan) == [(ANOTHER_POSITION, "dune", HARDCOVER_OUTVOTED)]


def test_a_labels_range_is_outvoted_by_two_single_volumes():
    single = hc("Dune", 1, 4001)
    plan = compare.plan_links([label("Dune", 1, 3)], [single], (claim("Dune", 1),))

    assert plan.links == (single,)
    assert outcomes(plan) == [(ANOTHER_POSITION, "dune", LABEL_OUTVOTED)]


@pytest.mark.parametrize(
    ("claims", "outcome"),
    [
        ((claim("Dune", 1),), NO_TWO_AGREE),  # a number: not the label's range, and not Hardcover's series
        ((claim("Dune"),), SECOND_NAME),  # the series alone: it confirms the series, and says nothing of the place
        ((claim("Peter Grant", 1),), LABEL_OUTVOTED),
    ],
)
def test_in_a_series_dispute_a_number_supports_only_a_single_volume_at_that_number(claims, outcome):
    plan = compare.plan_links([label("Dune", 1, 3)], [PETER_GRANT], claims)

    assert outcomes(plan) == [(ANOTHER_SERIES, "dune", outcome)]
    omnibus = hc("Peter Grant", 1, 2002, position_end=Decimal("2"), is_compilation=True)
    # And the other way: Hardcover's range is not corroborated by Open Library's single number.
    other = compare.plan_links([label("Rivers of London", 1)], [omnibus], (claim("Peter Grant", 1),))
    assert outcomes(other) == [(ANOTHER_SERIES, "rivers of london", NO_TWO_AGREE)]


# Hardcover marks a link as a compilation and gives no range the code can read.
UNRANGED_OMNIBUS = hc("Dune", 1, 4001, is_compilation=True)


def test_a_single_volume_label_disagrees_with_a_compilation_that_starts_at_its_number():
    """Book 1 and a boxed set that starts at book 1 are two different volumes, with or
    without a readable range (PR #317 review): stored unquestioned, the omnibus link would
    later block a works merge that is right."""
    (dispute,) = compare.find_disputes([label("Dune", 1)], [UNRANGED_OMNIBUS])
    assert dispute.kind == ANOTHER_POSITION

    assert compare.plan_links([label("Dune", 1)], [UNRANGED_OMNIBUS], None).links == ()
    # Open Library's single number backs the single volume, never the compilation.
    settled = compare.plan_links([label("Dune", 1)], [UNRANGED_OMNIBUS], (claim("Dune", 1),))
    assert outcomes(settled) == [(ANOTHER_POSITION, "dune", HARDCOVER_OUTVOTED)]
    assert settled.links == (
        replace(UNRANGED_OMNIBUS, is_compilation=False, source=TITLE_LABEL, agreed_with=OPEN_LIBRARY),
    )


def test_a_labels_range_agrees_with_a_compilation_at_its_start_and_gives_it_the_range():
    """Both say "a compilation starting at 1"; only the label says where it ends."""
    plan = compare.plan_links([label("Dune", 1, 3)], [UNRANGED_OMNIBUS])

    assert plan.rulings == ()
    # The stored range is the label's statement, so the label is its source.
    assert plan.links == (
        replace(UNRANGED_OMNIBUS, position_end=Decimal("3"), position_text="1-3", source=TITLE_LABEL),
    )


def test_a_number_never_corroborates_a_compilation_in_a_series_dispute():
    plan = compare.plan_links([label("Arrakis Tales", 1)], [UNRANGED_OMNIBUS], (claim("Dune", 1),))

    assert outcomes(plan) == [(ANOTHER_SERIES, "arrakis tales", NO_TWO_AGREE)]


def test_two_hardcover_series_under_one_key_are_never_both_moved_to_the_labels_position():
    """Label "(Mistborn, #4)"; Hardcover gives "Mistborn" at #1 and "The Mistborn Saga" at #5,
    which fold to one key; Open Library says "Mistborn #4". Nothing says WHICH of the two the
    label and Open Library mean, and one ruling rewrote both to #4 (PR #317 review). Where
    the vote would rewrite Hardcover's links and several series share the key, no two agree."""
    first, second = hc("Mistborn", 1, 1), hc("The Mistborn Saga", 5, 2)
    assert first.key == second.key == "mistborn"

    for claims in ((claim("Mistborn", 4),), ()):
        plan = compare.plan_links([label("Mistborn", 4)], [first, second], claims)
        assert plan.links == ()
        assert outcomes(plan) == [(ANOTHER_POSITION, "mistborn", NO_TWO_AGREE)]
    # A label that agrees with one of the two is no dispute: both are stored as Hardcover gives them.
    assert compare.plan_links([label("Mistborn", 5)], [first, second]).links == (first, second)


def test_several_hardcover_series_under_one_key_are_still_stored_when_the_label_is_outvoted():
    """Label "(Discworld, #8)"; Hardcover lists two series named "Discworld", both at #9; Open
    Library says "Discworld #9". The label is outvoted and Hardcover's links are stored as
    Hardcover gives them: nothing is rewritten, so several series under the key are no reason
    to withhold them (review of the fix round: they were withheld as "no two agree")."""
    first, second = hc("Discworld", 9, 1), hc("Discworld", 9, 2)

    plan = compare.plan_links([label("Discworld", 8)], [first, second], (claim("Discworld", 9),))

    assert outcomes(plan) == [(ANOTHER_POSITION, "discworld", LABEL_OUTVOTED)]
    assert plan.links == (first, second)
    # Open Library backing one of two different positions outvotes the label just the same.
    mistborn = hc("Mistborn", 1, 1), hc("The Mistborn Saga", 5, 2)
    for number in (1, 5):
        outvoted = compare.plan_links([label("Mistborn", 4)], mistborn, (claim("Mistborn", number),))
        assert (outvoted.links, outcomes(outvoted)) == (mistborn, [(ANOTHER_POSITION, "mistborn", LABEL_OUTVOTED)])
    # With no answer from Open Library it is not settled, as for one series.
    assert outcomes(compare.plan_links([label("Discworld", 8)], [first, second], None)) == [
        (ANOTHER_POSITION, "discworld", NOT_SETTLED)
    ]


def test_an_unplaced_compilation_on_hardcovers_side_of_a_series_dispute_is_still_hardcovers_series():
    """Label "(Xanth, #1)"; Hardcover lists only "Yonder", a compilation with no position; Open
    Library says "Yonder #1". Hardcover gives no position to compare, so Open Library naming
    its series is two of three for Yonder: the label is outvoted and Hardcover's link is stored
    as Hardcover gives it (review of the fix round: the rule that a number never backs an
    unplaced compilation, written for position disputes, reached this one and nothing was
    stored)."""
    yonder = hc("Yonder", None, 7001, is_compilation=True)

    plan = compare.plan_links([label("Xanth", 1)], [yonder], (claim("Yonder", 1),))

    assert outcomes(plan) == [(ANOTHER_SERIES, "xanth", LABEL_OUTVOTED)]
    assert plan.links == (yonder,)


def test_open_library_naming_hardcovers_series_at_another_position_agrees_with_neither():
    """The design's table: "one of Hardcover's series (at Hardcover's position, when it gives
    one)". Label "(Rivers of London, #1)", Hardcover "Peter Grant #1", Open Library "Peter Grant
    #3": Open Library agrees with the label on nothing and with Hardcover on the series but
    not the place, so no two agree and nothing is stored for the book."""
    plan = compare.plan_links([label("Rivers of London", 1)], [PETER_GRANT], (claim("Peter Grant", 3),))

    assert outcomes(plan) == [(ANOTHER_SERIES, "rivers of london", NO_TWO_AGREE)]
    assert plan.links == ()
    assert plan.withheld is True


def test_a_compilation_hardcover_gives_no_position_for_is_not_filled_from_a_single_volume_label():
    """Hardcover: the series, marked a compilation, no position. Label: "#1", a single volume.
    "No position" is not agreement about the kind of volume: filled from the label it became
    an undisputed compilation at #1 (PR #317 review). It is a dispute; Open Library's single
    number backs the label and never the compilation."""
    unplaced_omnibus = hc("Dune", None, 4001, is_compilation=True)

    (dispute,) = compare.find_disputes([label("Dune", 1)], [unplaced_omnibus])
    assert dispute.kind == ANOTHER_POSITION
    assert compare.plan_links([label("Dune", 1)], [unplaced_omnibus], None).links == ()
    assert outcomes(compare.plan_links([label("Dune", 1)], [unplaced_omnibus], ())) == [
        (ANOTHER_POSITION, "dune", NO_TWO_AGREE)
    ]
    settled = compare.plan_links([label("Dune", 1)], [unplaced_omnibus], (claim("Dune", 1),))
    assert outcomes(settled) == [(ANOTHER_POSITION, "dune", HARDCOVER_OUTVOTED)]
    assert settled.links == (
        replace(
            unplaced_omnibus,
            position=Decimal("1"),
            position_text="1",
            is_compilation=False,
            source=TITLE_LABEL,
            agreed_with=OPEN_LIBRARY,
        ),
    )


def test_an_unplaced_compilation_takes_the_place_of_a_label_that_is_a_compilation_too():
    unplaced_omnibus = hc("Dune", None, 4001, is_compilation=True)
    plan = compare.plan_links([label("Dune", 1, 3)], [unplaced_omnibus])

    assert plan.rulings == ()
    assert plan.links == (
        replace(
            unplaced_omnibus,
            position=Decimal("1"),
            position_end=Decimal("3"),
            position_text="1-3",
            source=TITLE_LABEL,
        ),
    )


def test_an_unplaced_single_volume_disagrees_with_a_label_that_is_a_range():
    """And the other way round: Hardcover says a single volume (no position), the label an
    omnibus. Open Library's number cannot back the range, so the label is outvoted or nothing
    is stored; the range is never stored on the label's word alone."""
    unplaced = hc("Dune", None, 4001)
    assert [d.kind for d in compare.find_disputes([label("Dune", 1, 3)], [unplaced])] == [ANOTHER_POSITION]
    assert compare.plan_links([label("Dune", 1, 3)], [unplaced], ()).links == ()
    outvoted = compare.plan_links([label("Dune", 1, 3)], [unplaced], (claim("Dune", 1),))
    assert (outvoted.links, outcomes(outvoted)) == ((unplaced,), [(ANOTHER_POSITION, "dune", LABEL_OUTVOTED)])


# --- two of three: another series ---------------------------------------------------------------


@pytest.mark.parametrize("claims", [(claim("Peter Grant", 1),), (claim("Peter Grant"),)])
def test_series_dispute_open_library_names_hardcovers_series(claims):
    plan = compare.plan_links([label("Rivers of London", 1)], [PETER_GRANT], claims)
    assert plan.links == (PETER_GRANT,)
    assert outcomes(plan) == [(ANOTHER_SERIES, "rivers of london", LABEL_OUTVOTED)]


@pytest.mark.parametrize("claims", [(claim("Rivers of London", 1),), (claim("Rivers of London"),)])
def test_series_dispute_open_library_names_the_labels_series(claims):
    """Nothing contradicts Hardcover (a book can be in several series), so both are stored,
    and the report line is where a second name for one series is seen."""
    entry = label("Rivers of London", 1)
    plan = compare.plan_links([entry], [PETER_GRANT], claims)
    assert plan.links == (PETER_GRANT, replace(entry, agreed_with=OPEN_LIBRARY))
    assert plan.links[1].hardcover_series_id is None
    assert outcomes(plan) == [(ANOTHER_SERIES, "rivers of london", SECOND_NAME)]
    assert plan.withheld is False


def test_series_dispute_open_library_names_both_series():
    entry = label("City Watch", 1)
    plan = compare.plan_links([entry], [DISCWORLD, CITY_WATCH], (claim("Discworld", 8), claim("City Watch", 1)))
    assert plan.links == (DISCWORLD, CITY_WATCH, replace(entry, agreed_with=OPEN_LIBRARY))
    assert outcomes(plan) == [(ANOTHER_SERIES, "city watch", SECOND_NAME)]


@pytest.mark.parametrize(
    "claims",
    [
        (),
        (claim("Folly Files", 1),),  # a series that is neither
        (claim("Rivers of London", 2),),  # the label's series at another position
        (claim("Peter Grant", 3),),  # Hardcover's series at another position
    ],
)
def test_series_dispute_no_two_agree_stores_nothing_for_the_book(claims):
    plan = compare.plan_links([label("Rivers of London", 1)], [PETER_GRANT], claims)
    assert plan.links == ()
    assert outcomes(plan) == [(ANOTHER_SERIES, "rivers of london", NO_TWO_AGREE)]
    assert plan.withheld is True


# --- no answer from Open Library ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "hardcover", "kind"),
    [
        (label("Cradle", 3), [CRADLE_4, DISCWORLD], ANOTHER_POSITION),
        (label("Rivers of London", 1), [PETER_GRANT], ANOTHER_SERIES),
    ],
)
def test_a_failed_open_library_request_is_not_settled_never_no_two_agree(entry, hardcover, kind):
    """`claims=None` is "Open Library did not answer". It must never read as "Open Library
    lists no series": the first leaves the book for the next dry run, the second for the owner."""
    plan = compare.plan_links([entry], hardcover, None)
    assert plan.links == ()
    assert outcomes(plan) == [(kind, entry.key, NOT_SETTLED)]
    assert plan.withheld is True


# --- a label with two entries -------------------------------------------------------------------


def test_one_entry_agrees_and_the_other_series_is_not_settled():
    """The two sources already agree about the book, so Hardcover's other links are stored;
    "nothing for that book" then means "nothing for that series"."""
    plan = compare.plan_links([label("Discworld", 8), label("City Watch", 1)], [DISCWORLD, CITY_WATCH], None)
    assert plan.links == (DISCWORLD, CITY_WATCH)
    assert outcomes(plan) == [(ANOTHER_SERIES, "city watch", NOT_SETTLED)]
    assert plan.withheld is True


def test_one_entry_agrees_and_the_other_position_has_no_two_agreeing():
    cradle, sacred = hc("Cradle", 4, 2001), hc("Sacred Arts", 1, 2003)
    plan = compare.plan_links([label("Cradle", 3), label("Sacred Arts", 1)], [cradle, sacred], ())
    assert plan.links == (sacred,)
    assert outcomes(plan) == [(ANOTHER_POSITION, "cradle", NO_TWO_AGREE)]


def test_both_entries_disputed_and_one_not_settled_stores_nothing():
    plan = compare.plan_links([label("Cradle", 3), label("Sacred Arts", 1)], [CRADLE_4], (claim("Cradle", 3),))
    assert plan.links == ()
    assert outcomes(plan) == [
        (ANOTHER_POSITION, "cradle", HARDCOVER_OUTVOTED),
        (ANOTHER_SERIES, "sacred arts", NO_TWO_AGREE),
    ]


def test_both_entries_disputed_and_both_settled():
    second = label("Sacred Arts", 1)
    plan = compare.plan_links([label("Cradle", 3), second], [CRADLE_4], (claim("Cradle", 3), claim("Sacred Arts", 1)))
    assert plan.links == (
        replace(CRADLE_4, position=Decimal("3"), position_text="3", source=TITLE_LABEL, agreed_with=OPEN_LIBRARY),
        replace(second, agreed_with=OPEN_LIBRARY),
    )
    assert [ruling.outcome for ruling in plan.rulings] == [HARDCOVER_OUTVOTED, SECOND_NAME]
    assert plan.withheld is False


# --- what the fast pass logs ------------------------------------------------------------------------


def test_describe_names_each_ruling_without_any_reader_data():
    plan = compare.plan_links([label("Cradle", 3)], [CRADLE_4], ())
    assert compare.describe(plan) == ["another_position 'Cradle' #3 vs Hardcover 'Cradle' #4: no_two_agree"]
    assert compare.describe(compare.plan_links([], [DISCWORLD])) == []


# --- a later volume titled as its series (PR #319 review) ---------------------------------------------


@pytest.mark.parametrize(
    "claims",
    [None, (), (claim("Saga", 1),), (claim("Saga", 2),), (claim("Saga"),)],
    ids=["no_answer", "no_series", "backs_hardcover", "backs_the_label", "series_only"],
)
def test_a_later_volume_titled_as_its_series_is_never_settled_by_sources_searched_without_the_label(claims):
    """ "Saga (Saga, #2)": the label is the only thing that says which volume it is. Every
    source is searched for the title without its label, "Saga", and finds volume 1, so their
    agreement on position 1 is one mistake made twice, not two voices. Nothing is stored."""
    plan = compare.plan_links([label("Saga", 2)], [hc("Saga", 1, 77)], claims, title="Saga (Saga, #2)")

    assert plan.links == ()
    assert outcomes(plan) == [(ANOTHER_POSITION, "saga", NO_TWO_AGREE)]
    assert plan.withheld is True


def test_an_omnibus_titled_as_its_series_is_not_settled_either():
    plan = compare.plan_links(
        [label("Mistborn", 1, end=3)],
        [hc("Mistborn", 1, 88)],
        (claim("Mistborn", 1),),
        title="Mistborn (Mistborn, #1-3)",
    )
    assert plan.links == ()
    assert outcomes(plan) == [(ANOTHER_POSITION, "mistborn", NO_TWO_AGREE)]


@pytest.mark.parametrize(
    ("title", "entry", "hardcover", "claims", "outcome"),
    [
        # The first volume: searched without its label it IS the book the sources find.
        ("Saga (Saga, #1)", label("Saga", 1), hc("Saga", 2, 77), (claim("Saga", 2),), LABEL_OUTVOTED),
        # A title that is not the series' name: the sources were asked for this very book.
        ("Blackflame (Cradle, #4)", label("Cradle", 4), hc("Cradle", 3, 2001), (claim("Cradle", 3),), LABEL_OUTVOTED),
        (
            "Blackflame (Cradle, #4)",
            label("Cradle", 4),
            hc("Cradle", 3, 2001),
            (claim("Cradle", 4),),
            HARDCOVER_OUTVOTED,
        ),
        # An article and a kind word do not make it another name: "The Saga Series (Saga, #2)".
        (
            "The Cradle Series (Cradle, #2)",
            label("Cradle", 2),
            hc("Cradle", 1, 2001),
            (claim("Cradle", 1),),
            NO_TWO_AGREE,
        ),
        # No title given (a caller that has none): the vote as it always was.
        (None, label("Saga", 2), hc("Saga", 1, 77), (claim("Saga", 1),), LABEL_OUTVOTED),
    ],
    ids=["first_volume", "another_title_outvoted", "another_title_backed", "folded_name", "no_title"],
)
def test_the_rule_touches_only_a_later_volume_whose_title_is_its_series_name(title, entry, hardcover, claims, outcome):
    plan = compare.plan_links([entry], [hardcover], claims, title=title)
    assert [ruling.outcome for ruling in plan.rulings] == [outcome]


def test_a_series_named_like_the_title_that_hardcover_does_not_list_is_still_voted_on():
    """The rule is about a disputed POSITION. "Another series" keeps its vote: whether the
    book is in a series of that name does not depend on which volume the search found."""
    plan = compare.plan_links(
        [label("Saga", 2)], [hc("Image Comics Presents", 5, 99)], (claim("Saga", 2),), title="Saga (Saga, #2)"
    )
    assert [ruling.outcome for ruling in plan.rulings] == [SECOND_NAME]


# --- which Open Library subjects the vote needs (shared by the fast pass and the backfill) ----------


def _record(work=(), editions=(), key="/works/OL1W"):
    return {"work_key": key, "work": [{"name": n, "position": p} for n, p in work], "editions": list(editions)}


def test_subjects_are_wanted_only_for_another_series_nothing_bears_on():
    entry = label("Rivers of London", 1)
    # The label names a series Hardcover does not list and Open Library's record is silent.
    assert compare.subjects_wanted([entry], [PETER_GRANT], _record()) == "/works/OL1W"
    # A claim about the label's series, or about one of Hardcover's, already speaks to it.
    assert compare.subjects_wanted([entry], [PETER_GRANT], _record(work=[("Rivers of London", 1)])) is None
    assert compare.subjects_wanted([entry], [PETER_GRANT], _record(editions=["Peter Grant #1"])) is None
    # Junk edition text is not Open Library speaking to the dispute.
    assert compare.subjects_wanted([entry], [PETER_GRANT], _record(editions=["Painted Edges Paperback"])) == (
        "/works/OL1W"
    )


def test_subjects_are_never_wanted_for_a_disputed_position_or_without_a_dispute():
    # A subject names a series and cannot settle a position.
    assert compare.subjects_wanted([label("Cradle", 3)], [CRADLE_4], _record()) is None
    assert compare.subjects_wanted([label("Discworld", 8)], [DISCWORLD, CITY_WATCH], _record()) is None
    assert compare.subjects_wanted([], [DISCWORLD], _record()) is None
    assert compare.subjects_wanted([label("Cradle", 3)], None, _record()) is None
    # No record, or one that gave no answer: the source is not asked again.
    assert compare.subjects_wanted([label("Rivers of London", 1)], [PETER_GRANT], None) is None


# --- a trailing kind word, for one book's own label against Hardcover (the owner, 2026-12-25) ------------


def test_a_label_and_hardcover_that_differ_only_by_a_trailing_kind_word_at_one_position_agree():
    """ "Sinners, #1" on the book, "Sinners Duet" #1 at Hardcover: no dispute, no Open Library
    request, and Hardcover's link under Hardcover's name is what is stored."""
    duet = hc("Sinners Duet", 1, 3200)

    assert compare.find_disputes([label("Sinners", 1)], [duet]) == []
    assert compare.plan_links([label("Sinners", 1)], [duet]) == compare.SeriesPlan((duet,))


@pytest.mark.parametrize("word", ["Duet", "Duology", "Trilogy", "Quartet", "Saga", "Series"])
def test_each_trailing_kind_word_counts_either_way_round(word):
    assert compare.find_disputes([label("Ember Vow", 2)], [hc(f"Ember Vow {word}", 2, 4521)]) == []
    assert compare.find_disputes([label(f"Ember Vow {word}", 2)], [hc("Ember Vow", 2, 4521)]) == []


@pytest.mark.parametrize(
    ("entry", "link"),
    [
        (label("Sinners", 2), hc("Sinners Duet", 1, 3200)),  # another position
        (label("Sinners", 0), hc("Sinners Duet", "0.5", 3200)),  # compatible is not equal: the owner ruled 0.5
        (label("Sinners", 1, 2), hc("Sinners Duet", 1, 3200)),  # a compilation beside a single volume
        (label("Sinners", 1), hc("Sinners Duet", None, 3200)),  # no position to agree on
        (label("Saints", 1), hc("Sinners Duet", 1, 3200)),  # another name altogether
        (label("Sinners Club", 1), hc("Sinners Duet", 1, 3200)),  # "club" is not a kind word
    ],
)
def test_the_kind_word_rule_needs_the_same_position_and_nothing_but_the_word(entry, link):
    (dispute,) = compare.find_disputes([entry], [link])
    assert dispute.kind == ANOTHER_SERIES


def test_the_kind_word_rule_never_reaches_past_the_books_own_label():
    """Hardcover lists an umbrella and its arc for the book; the label names the arc with a
    word less. The arc's link agrees; both of Hardcover's links are stored as Hardcover gives
    them; nothing is renamed and nothing is joined."""
    arc, umbrella = hc("Ember Vow Duet", 1, 4521), hc("Ember Universe", 4, 4600)

    plan = compare.plan_links([label("Ember Vow", 1)], [arc, umbrella])

    assert plan == compare.SeriesPlan((arc, umbrella))


@pytest.mark.parametrize(
    ("entry", "link"),
    [
        (label("Sinners", 1), hc("Sinners Saga", None, 3200)),  # the key already folds "Saga": no position agrees
        (label("Sinners Trilogy", 1), hc("Sinners", None, 3200)),
        (label("Sinners", 2), hc("The Sinners Series", 2, 3200)),
    ],
)
def test_pairs_whose_keys_already_match_keep_the_old_rule_and_still_agree(entry, link):
    """The kind-word rule is asked only when the keys differ. The key already drops a
    trailing Series, Saga, Trilogy, Duology or Quartet, so in practice the rule adds "Duet"
    and stacked words ("Saga Series"); a pair that agreed before (equal keys, a position on
    one side only) still agrees."""
    assert compare.find_disputes([entry], [link]) == []


def test_stacked_kind_words_agree_at_one_position():
    assert compare.find_disputes([label("Ember", 1)], [hc("Ember Saga Series", 1, 4600)]) == []
