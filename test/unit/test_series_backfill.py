"""GH #300: the links backfill's plan, without a database or a network (ADR-105).

The plan is pure: a catalog as `load_catalog` reads it and the recorded answers go in, and
the operations (as tokens), the reviewer's sections and the catalog the operations leave
come out. Each case here is one way the tool could write another book's series, write
something the vote did not decide, or fail to notice that the database moved under a
reviewed report. The statements are compiled for Postgres and inspected (CLAUDE.md rule 4);
CI executes the whole dry-run -> apply round trip in test_series_backfill_db.py.

The books are well-known published ones, or made up where a case needs an exact shape."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.etl.merge_repair import PlanError, ReportError
from agentic_librarian.series import compare, names, service, stored_title
from agentic_librarian.series.display import LinkRow
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, OPERATOR, TITLE_LABEL
from agentic_librarian.series.service import SeriesRow

WIGHT, PRATCHETT, AARONOVITCH = "Will Wight", "Terry Pratchett", "Ben Aaronovitch"
EARLY = datetime(2026, 1, 1, tzinfo=UTC)


def uid(n: int) -> str:
    return str(UUID(int=n))


def new_series(work_id: str, n: int = 0) -> str:
    """The id the plan gives the n-th series row a work's links create."""
    return str(uuid5(sb._NEW_SERIES_NAMESPACE, f"{work_id}:{n}"))


def raw(series_id: int, name: str, position, *, details=None, compilation=False, count=None) -> dict:
    """One series link as `HardcoverScout` returns it."""
    return {
        "series_id": series_id,
        "name": name,
        "position": position,
        "details": (None if position is None else str(position)) if details is None else details,
        "compilation": compilation,
        "featured": False,
        "books_count": count,
        "primary_books_count": count,
        "is_completed": None,
    }


CRADLE = (2001, "Cradle")
DISCWORLD = (1018, "Discworld")
CITY_WATCH = (11094, "Discworld - Ankh-Morpork City Watch")
PETER_GRANT = (3001, "Peter Grant")


def found(*links: dict, book_id: int = 9000, author: str = WIGHT, title: str = "") -> sb.HardcoverAnswer:
    return sb.HardcoverAnswer(
        sb.FOUND,
        asked_author=author,
        credits_asked=(author,),
        book_id=book_id,
        record_title=title,
        series_links=tuple(links),
        asked_at="2026-12-24T12:00:00+00:00",
        contributors=(author,),
    )


def not_found(status: str = sb.NO_RECORD, detail: str = "") -> sb.HardcoverAnswer:
    return sb.HardcoverAnswer(status, credits_asked=(WIGHT,), detail=detail, asked_at="2026-12-24T12:00:00+00:00")


def open_library(
    *, work=(), editions=(), subjects=None, status=sb.FOUND, failed=0, author=WIGHT
) -> sb.OpenLibraryAnswer:
    record = None
    if status == sb.FOUND:
        record = {
            "work_key": "/works/OL1W",
            "work": [{"name": name, "position": position} for name, position in work],
            "editions": None if editions is None else list(editions),
        }
    return sb.OpenLibraryAnswer(
        status,
        asked_author=author,
        record=record,
        subjects=None if subjects is None else tuple(subjects),
        failed_requests=failed,
        asked_at="2026-12-24T12:05:00+00:00",
    )


def catalog(works: dict[str, sb.WorkRow], series=(), links=None) -> sb.Catalog:
    return sb.Catalog(works, tuple(series), links or {})


def answer(work_id: str, work: sb.WorkRow, hardcover: sb.HardcoverAnswer, second=None) -> sb.Answer:
    return sb.Answer(work_id, work.title, work.authors, hardcover, second)


def plan_for(works: dict[str, sb.WorkRow], answers: dict[str, tuple], *, series=(), links=None, corrections=()):
    """Plan a catalog of `works` with one recorded answer each: {work id: (hardcover, open library)}."""
    recorded = tuple(
        answer(work_id, works[work_id], *(given if isinstance(given, tuple) else (given,)))
        for work_id, given in answers.items()
    )
    return sb.plan_backfill(catalog(works, series, links), sb.PlanInputs(recorded, tuple(corrections)))


def stored(series_id: str, position=None, *, source=HARDCOVER, end=None, agreed_with=None, text=None) -> sb.LinkRow:
    place = None if position is None else Decimal(str(position))
    return sb.LinkRow(
        UUID(series_id),
        place,
        None if end is None else Decimal(str(end)),
        text if text is not None else (None if position is None else str(position)),
        end is not None,
        source,
        agreed_with,
    )


def row(series_id: str, name: str, key: str, hardcover_id=None, aliases=()) -> SeriesRow:
    return SeriesRow(UUID(series_id), name, key, tuple(aliases), hardcover_id, frozenset(), EARLY)


def ops(plan: sb.Plan, name: str) -> list[tuple]:
    return [token for token in plan.operations() if token[0] == name]


# --- Hardcover's links, where nothing disagrees --------------------------------------------------------


def test_two_volumes_of_one_series_share_one_new_row_and_every_field_is_in_the_report():
    works = {uid(1): sb.WorkRow("Unsouled", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith", (WIGHT,))}
    plan = plan_for(
        works,
        {
            uid(1): found(raw(*CRADLE, 1, count=12), book_id=501, title="Unsouled"),
            uid(2): found(raw(*CRADLE, 2, count=12), book_id=502, title="Soulsmith"),
        },
    )
    cradle = new_series(uid(1))

    assert plan.operations() == [
        ("create_series", cradle, "2001|cradle|Cradle", "12"),
        ("link", uid(1), cradle, "2001|cradle|Cradle", "1|-|1|single|hardcover|-"),
        ("link", uid(2), cradle, "2001|cradle|Cradle", "2|-|2|single|hardcover|-"),
    ]
    assert plan.sections["series_created"] == [
        {
            "series_id": cradle,
            "name": "Cradle",
            "match_key": "cradle",
            "hardcover_series_id": 2001,
            "main_books_count": 12,
            "first_work": {"work_id": uid(1), "title": "Unsouled"},
        }
    ]
    assert plan.sections["works_linked"][0] == {
        "work_id": uid(1),
        "title": "Unsouled",
        "authors": [WIGHT],
        "class": sb.HARDCOVER_LINKS,
        "hardcover": {
            "status": "found",
            "book_id": 501,
            "record_title": "Unsouled",
            "asked_author": WIGHT,
            "contributors": [WIGHT],
        },
        "links": [
            {
                "series_id": cradle,
                "series": "Cradle",
                "hardcover_series_id": 2001,
                "new_series": True,
                "position": "1",
                "position_end": None,
                "position_text": "1",
                "is_compilation": False,
                "source": HARDCOVER,
                "agreed_with": None,
                "operation": "link",
            }
        ],
        "style_note": None,
    }
    assert [entry["work_id"] for entry in plan.sections["works_linked"]] == [uid(1), uid(2)]
    assert plan.by_class[sb.HARDCOVER_LINKS] == 2
    assert sum(plan.by_class.values()) == 2
    assert plan.measures == {
        "works_with_a_link": 2,
        "works_in_more_than_one_series": 0,
        "works_linked_from_a_label_only": 0,
        "links": 2,
        "links_by_source": {"hardcover": 2},
        "series_rows": 1,
        "series_rows_hardcover_knows": 1,
        "series_rows_not_a_series": 0,
    }
    assert sb.summarize(plan)["operations"] == 3
    # Nothing was disputed, so nothing is listed for anyone.
    assert all(not items for items in plan.report_only.values())


def test_a_book_in_a_series_and_its_sub_series_gets_both_links_and_the_label_does_not_dispute_them():
    """The label names one of several series Hardcover lists: not a disagreement."""
    works = {uid(1): sb.WorkRow("Guards! Guards! (Discworld, #8)", (PRATCHETT,))}
    plan = plan_for(works, {uid(1): found(raw(*DISCWORLD, 8, count=41), raw(*CITY_WATCH, 1, count=8))})

    assert [token[0] for token in plan.operations()] == ["create_series", "create_series", "link", "link"]
    assert [
        (link["series"], link["position"], link["source"]) for link in plan.sections["works_linked"][0]["links"]
    ] == [
        ("Discworld", "8", HARDCOVER),
        ("Discworld - Ankh-Morpork City Watch", "1", HARDCOVER),
    ]
    assert plan.sections["disputes"] == []
    assert plan.by_class[sb.HARDCOVER_LINKS] == 1
    assert plan.measures["works_in_more_than_one_series"] == 1


def test_a_second_plan_from_the_catalog_the_first_one_leaves_plans_nothing():
    works = {
        uid(1): sb.WorkRow("Unsouled (Cradle, #1)", (WIGHT,)),
        uid(2): sb.WorkRow("Guards! Guards!", (PRATCHETT,)),
        uid(3): sb.WorkRow("A Web Serial (Tide Tales, #2)", ("Mara Ellison",)),
    }
    answers = (
        answer(uid(1), works[uid(1)], found(raw(*CRADLE, 1))),
        answer(uid(2), works[uid(2)], found(raw(*DISCWORLD, 8), raw(*CITY_WATCH, 1), author=PRATCHETT)),
        answer(uid(3), works[uid(3)], not_found()),
    )
    first = sb.plan_backfill(catalog(works), sb.PlanInputs(answers))
    assert len(first.operations()) == 8  # four series rows and four links

    second = sb.plan_backfill(first.after, sb.PlanInputs(answers))

    assert second.operations() == []
    assert second.sections["works_linked"] == []
    assert second.measures == first.measures


def test_new_series_ids_are_the_same_on_every_plan_and_never_an_existing_rows():
    works = {uid(1): sb.WorkRow("Unsouled", (WIGHT,))}
    answers = {uid(1): found(raw(*CRADLE, 1), raw(2002, "Sacred Arts", 1))}
    first, again = plan_for(works, answers), plan_for(works, answers)
    assert first.operations() == again.operations()
    assert {token[1] for token in ops(first, "create_series")} == {new_series(uid(1), 0), new_series(uid(1), 1)}

    # A row that already has the id the plan would mint (left by an earlier run) is passed over.
    taken = row(new_series(uid(1), 0), "Something Else", "something else", 7)
    plan = plan_for(works, answers, series=[taken])
    assert {token[1] for token in ops(plan, "create_series")} == {new_series(uid(1), 1), new_series(uid(1), 2)}


def test_a_label_is_linked_to_the_hardcover_row_its_authors_later_book_joins_whatever_the_work_ids():
    """A shared world: one Hardcover series with books by two authors. The label-only work
    comes first by id. Planned work by work it would get an id-less row of its own, because
    no book of its author is in the Hardcover row yet; the Hardcover-identified links of
    EVERY work are planned first, so the label finds the row."""
    works = {
        uid(1): sb.WorkRow("A Side Story (Shared World, #2)", ("Second Author",)),  # Hardcover does not know it
        uid(2): sb.WorkRow("The Opener", ("First Author",)),
        uid(3): sb.WorkRow("The Closer", ("Second Author",)),
    }
    answers = (
        answer(uid(1), works[uid(1)], not_found()),
        answer(uid(2), works[uid(2)], found(raw(6001, "Shared World", 1), book_id=1, author="First Author")),
        answer(uid(3), works[uid(3)], found(raw(6001, "Shared World", 3), book_id=3, author="Second Author")),
    )
    plan = sb.plan_backfill(catalog(works), sb.PlanInputs(answers))
    shared = new_series(uid(2))

    assert ops(plan, "create_series") == [("create_series", shared, "6001|shared world|Shared World", "-")]
    assert [(token[1], token[2], token[4]) for token in ops(plan, "link")] == [
        (uid(1), shared, "2|-|2|single|title_label|-"),
        (uid(2), shared, "1|-|1|single|hardcover|-"),
        (uid(3), shared, "3|-|3|single|hardcover|-"),
    ]
    # The apply executes in the plan's order: the row exists before the label is linked to it.
    assert [work_id for work_id, _operations in plan.writes] == [uid(2), uid(3), uid(1)]
    assert sb.plan_backfill(plan.after, sb.PlanInputs(answers)).operations() == []


def test_a_work_already_linked_under_a_key_is_not_linked_to_a_second_row_of_that_key():
    """The writer picks among the rows of one key by who else is linked to them, and that
    changes as other works are linked. A work that holds a link to a row of the label's key
    is in that series already: a later dry run must not link it to another row as well."""
    own, hardcovers = uid(70), uid(71)
    works = {
        uid(1): sb.WorkRow("A Side Story (Shared World, #2)", ("Second Author",)),
        uid(3): sb.WorkRow("The Closer", ("Second Author",)),
    }
    series = [row(own, "Shared World", "shared world"), row(hardcovers, "Shared World", "shared world", 6001)]
    links = {uid(1): (stored(own, 2, source=TITLE_LABEL),), uid(3): (stored(hardcovers, 3),)}
    answers = (
        answer(uid(1), works[uid(1)], not_found()),
        answer(uid(3), works[uid(3)], found(raw(6001, "Shared World", 3), book_id=3, author="Second Author")),
    )

    plan = sb.plan_backfill(catalog(works, series, links), sb.PlanInputs(answers))

    assert plan.operations() == []
    assert plan.after.links == links


def _random_catalog(seed: int) -> tuple[dict[str, sb.WorkRow], sb.PlanInputs]:
    """A made-up catalog and its recorded answers: few authors and few series names, so that
    co-authors, shared series, labels that disagree and every status meet often."""
    import random

    rng = random.Random(seed)
    authors = ["Will Wight", "Terry Pratchett", "Ben Aaronovitch", "Mara Ellison", "N. K. Jemisin"]
    hardcover_series = [
        (2001, "Cradle"),
        (2002, "The Cradle Series"),  # a second Hardcover series under the key "cradle"
        (1018, "Discworld"),
        (3001, "Peter Grant"),
        (3002, "Rivers of London"),
        (4001, "The Broken Earth"),
        (5001, "Tide Tales"),
    ]
    labels = ["Cradle", "The Cradle Series", "Discworld", "City Watch", "Rivers of London", "Tide Tales", "Saga"]
    works: dict[str, sb.WorkRow] = {}
    answers: list[sb.Answer] = []
    for n in range(1, rng.randint(3, 30)):
        title = f"Book {n}"
        if rng.random() < 0.5:
            entries = "; ".join(
                f"{rng.choice(labels)}, #{rng.choice(['1', '2', '3', '0.5', '1-3'])}"
                for _ in range(rng.choice([1, 1, 2]))
            )
            title += f" ({entries})"
        credited = tuple(sorted(rng.sample(authors, rng.choice([0, 1, 1, 1, 2]))))
        works[uid(n)] = sb.WorkRow(title, credited)
        if not credited or rng.random() < 0.1:
            continue
        status = rng.choice([sb.FOUND] * 6 + [sb.NO_RECORD, sb.REFUSED, sb.AMBIGUOUS, sb.FAILED])
        links = None
        if status == sb.FOUND:
            links = tuple(
                raw(*rng.choice(hardcover_series), rng.choice([None, 1, 2, 3, 0.5]))
                for _ in range(rng.choice([0, 1, 1, 2, 3]))
            )
        first = sb.HardcoverAnswer(
            status, asked_author=credited[0] if status == sb.FOUND else "", credits_asked=credited, series_links=links
        )
        second = None
        if rng.random() < 0.6:
            found_there = rng.random() < 0.7
            second = sb.OpenLibraryAnswer(
                sb.FOUND if found_there else rng.choice([sb.NO_RECORD, sb.REFUSED, sb.FAILED]),
                asked_author=first.asked_author,
                record={
                    "work_key": "/works/OL1W",
                    "work": [{"name": rng.choice(labels), "position": rng.choice([None, "1", "2", "3"])}][
                        : rng.choice([0, 1])
                    ],
                    "editions": rng.choice([None, [], [f"{rng.choice(labels)} #{rng.choice([1, 2, 3])}"]]),
                }
                if found_there
                else None,
                subjects=rng.choice([None, (), (f"series:{rng.choice(labels)}",)]) if found_there else None,
            )
        answers.append(sb.Answer(uid(n), title, credited, first, second))
    return works, sb.PlanInputs(tuple(answers))


@pytest.mark.parametrize("seed", range(60))
def test_on_any_catalog_a_second_plan_plans_nothing_and_no_failed_work_is_linked(seed):
    """What must hold whatever the catalog: applying a plan and planning again changes
    nothing (so a dry run after an apply is empty, and a refused apply costs one cheap dry
    run), every operation is named once, and a work whose request failed has no link."""
    works, inputs = _random_catalog(seed)

    first = sb.plan_backfill(catalog(works), inputs)
    again = sb.plan_backfill(first.after, inputs)

    assert again.operations() == []
    assert again.measures == first.measures
    assert len(set(first.operations())) == len(first.operations())
    failed = {recorded.work_id for recorded in inputs.answers if recorded.hardcover.status == sb.FAILED}
    assert not failed & set(first.after.links)
    report = sb.parse_report(sb.serialize_report(first, generated_at="t", database="d"))
    assert list(report.operations) == first.operations()
    # At most one link per work and series, and every link is to a row that exists.
    rows = {series.id for series in first.after.series}
    for held in first.after.links.values():
        assert len({link.series_id for link in held}) == len(held)
        assert {link.series_id for link in held} <= rows


def _shape(result: sb.Catalog) -> tuple[dict, dict]:
    """A planned catalog without its ids: each title's links (series key, Hardcover id,
    position, source, who agreed), and how many rows there are of each key and Hardcover id."""
    rows = {series.id: series for series in result.series}
    by_title = {
        result.works[work_id].title: sorted(
            (
                rows[link.series_id].match_key,
                rows[link.series_id].hardcover_series_id or 0,
                str(link.position),
                link.source,
                link.agreed_with or "",
            )
            for link in held
        )
        for work_id, held in result.links.items()
    }
    counts: dict[tuple, int] = {}
    for series in result.series:
        key = (series.match_key, series.hardcover_series_id or 0)
        counts[key] = counts.get(key, 0) + 1
    return by_title, counts


def _as_read_back(result: sb.Catalog, rng) -> sb.Catalog:
    """The catalog an apply leaves, as a later read finds it: every row has a `created_at`,
    and rows and links come back in no particular order."""
    rows = [replace(series, created_at=series.created_at or EARLY) for series in result.series]
    rng.shuffle(rows)
    links = {work_id: tuple(rng.sample(list(held), len(held))) for work_id, held in result.links.items()}
    return sb.Catalog(dict(result.works), tuple(rows), links)


@pytest.mark.parametrize("order", [(1, 2, 3), (2, 1, 3), (3, 2, 1), (3, 1, 2)])
def test_two_label_only_works_join_the_hardcover_row_whatever_their_ids(order):
    """PR #319 review. A side story by B and a crossover by A and B, neither on Hardcover;
    A's opener is, in series 6001. The crossover finds the row through A; once it is there
    the row holds a book by B, so the side story belongs to it too. Planned in id order, the
    side story got a row of its own whenever its id came before the crossover's."""
    side, crossover, opener = (uid(n) for n in order)
    works = {
        side: sb.WorkRow("A Side Story (Shared World, #2)", ("Second Author",)),
        crossover: sb.WorkRow("The Crossover (Shared World, #3)", ("First Author", "Second Author")),
        opener: sb.WorkRow("The Opener", ("First Author",)),
    }
    inputs = sb.PlanInputs(
        (
            answer(side, works[side], not_found()),
            answer(crossover, works[crossover], not_found()),
            answer(opener, works[opener], found(raw(6001, "Shared World", 1), author="First Author")),
        )
    )

    plan = sb.plan_backfill(catalog(works), inputs)

    assert len(ops(plan, "create_series")) == 1
    assert _shape(plan.after) == (
        {
            "A Side Story (Shared World, #2)": [("shared world", 6001, "2.00", TITLE_LABEL, "")],
            "The Crossover (Shared World, #3)": [("shared world", 6001, "3.00", TITLE_LABEL, "")],
            "The Opener": [("shared world", 6001, "1.00", HARDCOVER, "")],
        },
        {("shared world", 6001): 1},
    )
    assert plan.report_only["same_key_rows"] == []
    import random

    assert sb.plan_backfill(_as_read_back(plan.after, random.Random(1)), inputs).operations() == []


def test_a_label_that_could_be_either_of_two_hardcover_series_of_its_name_is_not_linked():
    """One author, two Hardcover series whose names fold to one key ("Mistborn" and "The
    Mistborn Saga"), and a work Hardcover does not know whose label says "(Mistborn, #3.5)".
    The writer would take whichever row is older; for a row made in this very run that is
    whichever work has the lower id. Nothing says which series the label means, so the work
    is not linked and is listed with both."""
    works = {
        uid(1): sb.WorkRow("The Final Empire", ("Brandon Sanderson",)),
        uid(2): sb.WorkRow("The Alloy of Law", ("Brandon Sanderson",)),
        uid(3): sb.WorkRow("Secret History (Mistborn, #3.5)", ("Brandon Sanderson",)),
    }
    inputs = sb.PlanInputs(
        (
            answer(uid(1), works[uid(1)], found(raw(7001, "Mistborn", 1), author="Brandon Sanderson")),
            answer(uid(2), works[uid(2)], found(raw(7002, "The Mistborn Saga", 4), author="Brandon Sanderson")),
            answer(uid(3), works[uid(3)], not_found()),
        )
    )

    plan = sb.plan_backfill(catalog(works), inputs)

    assert [token[1] for token in ops(plan, "link")] == [uid(1), uid(2)]
    assert uid(3) not in plan.after.links
    first, second = new_series(uid(1)), new_series(uid(2))
    assert plan.report_only["label_between_series"] == [
        {
            "work_id": uid(3),
            "title": "Secret History (Mistborn, #3.5)",
            "label": {
                "series": "Mistborn",
                "hardcover_series_id": None,
                "position": "3.5",
                "position_end": None,
                "is_compilation": False,
            },
            "candidates": sorted(
                [
                    {"series_id": first, "name": "Mistborn", "hardcover_series_id": 7001},
                    {"series_id": second, "name": "The Mistborn Saga", "hardcover_series_id": 7002},
                ],
                key=lambda row: row["series_id"],
            ),
            "linked_to": None,
        }
    ]
    import random

    assert sb.plan_backfill(_as_read_back(plan.after, random.Random(3)), inputs).operations() == []


@pytest.mark.parametrize("seed", range(60))
def test_on_any_catalog_the_result_does_not_depend_on_the_works_ids(seed):
    """The same books and answers under reversed work ids: the same links for every title
    and the same number of series rows of each name."""
    works, inputs = _random_catalog(seed)
    renumbered = {uid(n): uid(len(works) + 2 - n) for n in range(1, len(works) + 2)}
    works_reversed = {renumbered[work_id]: work for work_id, work in works.items()}
    answers_reversed = tuple(replace(recorded, work_id=renumbered[recorded.work_id]) for recorded in inputs.answers)

    forward = sb.plan_backfill(catalog(works), inputs)
    backward = sb.plan_backfill(catalog(works_reversed), sb.PlanInputs(answers_reversed))

    assert _shape(forward.after) == _shape(backward.after)


@pytest.mark.parametrize("seed", range(60))
def test_a_trial_applied_first_then_the_full_run_then_nothing_whatever_order_the_rows_are_read_in(seed):
    """The operator's real sequence, from a catalog that is NOT empty: a `--limit` trial is
    applied, then the full run, then a dry run that must plan nothing. Each plan is made from
    the catalog as a read returns it (rows and links in any order, `created_at` set), and the
    plan must not depend on that order: the dry run and the apply read separately."""
    import random

    rng = random.Random(seed)
    works, inputs = _random_catalog(seed)
    asked = sorted(recorded.work_id for recorded in inputs.answers)
    first_half = set(asked[: len(asked) // 2])
    trial = sb.plan_backfill(
        catalog(works), sb.PlanInputs(tuple(recorded for recorded in inputs.answers if recorded.work_id in first_half))
    )
    after_trial = _as_read_back(trial.after, rng)

    full = sb.plan_backfill(after_trial, inputs)
    same_rows_another_order = sb.plan_backfill(_as_read_back(trial.after, random.Random(seed + 1000)), inputs)

    assert same_rows_another_order.operations() == full.operations()
    assert sb.plan_backfill(_as_read_back(full.after, rng), inputs).operations() == []
    for held in full.after.links.values():
        assert len({link.series_id for link in held}) == len(held)


def test_rows_of_one_name_that_share_an_author_are_listed_for_the_series_merge():
    """What the plan cannot join it lists. Two rows called "Tide Tales", neither known to
    Hardcover, each holding a book by the same author: one series stored twice (an earlier
    run made the second before anything tied the two together). A work linked to one is not
    linked to the other; the pair is for the series merge."""
    existing, own = uid(70), uid(71)
    works = {
        uid(1): sb.WorkRow("First (Tide Tales, #1)", ("Mara Ellison",)),
        uid(2): sb.WorkRow("Second (Tide Tales, #2)", ("Someone Else",)),
        uid(3): sb.WorkRow("Third (Tide Tales, #3)", ("Mara Ellison", "Someone Else")),
    }
    series = [row(existing, "Tide Tales", "tide tales"), row(own, "Tide Tales", "tide tales")]
    links = {uid(2): (stored(existing, 2, source=TITLE_LABEL),), uid(3): (stored(own, 3, source=TITLE_LABEL),)}
    inputs = sb.PlanInputs(tuple(answer(work_id, work, not_found()) for work_id, work in works.items()))

    plan = sb.plan_backfill(catalog(works, series, links), inputs)

    # The first work joins the row of that name that holds a book of its author.
    assert [(token[0], token[1], token[2]) for token in plan.operations()] == [("link", uid(1), own)]
    assert plan.report_only["same_key_rows"] == [
        {
            "match_key": "tide tales",
            "shared_authors": ["someoneelse"],
            "rows": [
                {"series_id": existing, "name": "Tide Tales", "hardcover_series_id": None, "works": 1},
                {"series_id": own, "name": "Tide Tales", "hardcover_series_id": None, "works": 2},
            ],
        }
    ]
    # Two rows Hardcover both knows are two series by its word, and are not listed.
    known = [row(existing, "Tide Tales", "tide tales", 5001), row(own, "Tide Tales", "tide tales", 5002)]
    assert sb.plan_backfill(catalog(works, known, links), inputs).report_only["same_key_rows"] == []


def test_a_report_says_whether_it_may_be_applied_before_a_full_run():
    """A `--limit` trial the owner wants to APPLY first. A link that carries a Hardcover
    series id lands on the same row whenever it is written. A link without one (a label's)
    is placed by what the catalog holds at that moment, so applied early it can end up
    somewhere a full run would not have put it. The report says which kind it holds."""
    works = {
        uid(1): sb.WorkRow("Unsouled", (WIGHT,)),
        uid(2): sb.WorkRow("A Web Serial (Tide Tales, #2)", ("Mara Ellison",)),
        uid(3): sb.WorkRow("Midnight Riot (Rivers of London, #1)", (AARONOVITCH,)),
    }
    hardcover_only = (answer(uid(1), works[uid(1)], found(raw(*CRADLE, 1))),)
    label_only = (*hardcover_only, answer(uid(2), works[uid(2)], not_found()))
    second_name = (
        *hardcover_only,
        answer(
            uid(3),
            works[uid(3)],
            found(raw(*PETER_GRANT, 1), author=AARONOVITCH),
            open_library(work=[("Rivers of London", "1")], author=AARONOVITCH),
        ),
    )

    safe = sb.plan_backfill(catalog(works), sb.PlanInputs(hardcover_only))
    assert sb.summarize(safe)["before_a_full_run"] == {"safe_to_apply": True, "why": SAFE_TO_APPLY}
    assert f"Safe to apply before a full run: yes ({SAFE_TO_APPLY})" in sb.format_summary(safe, "db", None)

    from_a_label = sb.plan_backfill(catalog(works), sb.PlanInputs(label_only))
    assert sb.summarize(from_a_label)["before_a_full_run"] == {
        "safe_to_apply": False,
        "why": "1 link(s) the vote decided on carry no Hardcover series id (1 work(s) linked from a label alone, 0 "
        "label(s) stored as a second name; a link that is already stored is counted, though it plans nothing): "
        "where such a link lands depends on what the catalog holds when it is written",
    }
    assert "Safe to apply before a full run: NO (1 link(s) the vote decided on carry no Hardcover series id" in (
        sb.format_summary(from_a_label, "db", None)
    )
    named_twice = sb.plan_backfill(catalog(works), sb.PlanInputs(second_name))
    assert sb.summarize(named_twice)["before_a_full_run"]["safe_to_apply"] is False
    assert (
        "0 work(s) linked from a label alone, 1 label(s) stored as a second name"
        in (sb.summarize(named_twice)["before_a_full_run"]["why"])
    )

    corrections_only = sb.plan_backfill(catalog(works), sb.PlanInputs((), (), sb.CORRECTIONS_ONLY))
    assert sb.summarize(corrections_only)["before_a_full_run"] is None


SAFE_TO_APPLY = "every link in this plan carries a Hardcover series id, and no work in it will be asked about again"


def test_a_trial_holding_a_work_that_will_be_asked_again_is_not_safe_to_apply_first():
    """Independent review of PR #320. A link WITH a Hardcover id adopts its author's id-less
    row of that key when no row has the id yet, and which series gets there first depends
    on the order. A trial is safe only as a prefix in id order whose answers are FINAL:
    here work 1's request failed, so work 2 ("The Cradle Series") adopts the label's row
    that work 1 ("Cradle") takes in one run."""
    works = {
        uid(1): sb.WorkRow("Unsouled", (WIGHT,)),
        uid(2): sb.WorkRow("Soulsmith", (WIGHT,)),
        uid(9): sb.WorkRow("Ghostwater (Cradle, #5)", (WIGHT,)),
    }
    label_row = uid(70)  # id-less: the live path linked work 9 from its label
    start = catalog(works, [row(label_row, "Cradle", "cradle")], {uid(9): (stored(label_row, 5, source=TITLE_LABEL),)})
    final = (
        answer(uid(1), works[uid(1)], found(raw(2001, "Cradle", 1), book_id=1)),
        answer(uid(2), works[uid(2)], found(raw(2002, "The Cradle Series", 2), book_id=2)),
        answer(uid(9), works[uid(9)], not_found()),
    )
    failed = answer(uid(1), works[uid(1)], sb.HardcoverAnswer(sb.FAILED, credits_asked=(WIGHT,), detail="timeout"))
    import random

    def then_the_full_run(trial: sb.Plan) -> tuple:
        return _shape(sb.plan_backfill(_as_read_back(trial.after, random.Random(1)), sb.PlanInputs(final)).after)

    one_run = _shape(sb.plan_backfill(start, sb.PlanInputs(final)).after)
    trial = sb.plan_backfill(start, sb.PlanInputs((failed, final[1])))

    assert [token[0] for token in trial.operations()] == ["adopt_series", "link"]
    assert then_the_full_run(trial) != one_run  # what the report must not call safe
    assert sb.before_a_full_run(trial) == {
        "safe_to_apply": False,
        "why": "1 work(s) in this plan will be asked about again (1 hardcover_failed, 0 stale_answer, 0 "
        "not_settled, 0 more whose Open Library answer is asked again): a later answer can change which series "
        "takes a row that has no Hardcover id",
    }
    # The same works with final answers: safe, and it is.
    answered = sb.plan_backfill(start, sb.PlanInputs(final[:2]))
    assert sb.before_a_full_run(answered) == {"safe_to_apply": True, "why": SAFE_TO_APPLY}
    assert then_the_full_run(answered) == one_run


def test_a_stale_answer_or_an_unsettled_dispute_also_makes_a_trial_unsafe_and_both_reasons_are_given():
    retitled = {uid(1): sb.WorkRow("Unsouled", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith (Cradle, #2)", (WIGHT,))}
    stale = sb.plan_backfill(
        catalog(retitled),
        sb.PlanInputs(
            (
                answer(uid(1), retitled[uid(1)], found(raw(*CRADLE, 1))),
                sb.Answer(uid(2), "Soulsmith", (WIGHT,), found(raw(*CRADLE, 2))),
            )
        ),
    )
    assert stale.by_class[sb.STALE_ANSWER] == 1
    assert sb.before_a_full_run(stale) == {
        "safe_to_apply": False,
        "why": "1 work(s) in this plan will be asked about again (0 hardcover_failed, 1 stale_answer, 0 "
        "not_settled, 0 more whose Open Library answer is asked again): a later answer can change which series "
        "takes a row that has no Hardcover id",
    }

    disputed = {uid(1): sb.WorkRow(UNSOULED_AS_3, (WIGHT,)), uid(2): sb.WorkRow("A Serial (Tide Tales, #2)", (WIGHT,))}
    unsettled = plan_for(disputed, {uid(1): (found(raw(*CRADLE, 4)), None), uid(2): not_found()})
    assert [entry["outcome"] for entry in unsettled.sections["disputes"]] == [compare.NOT_SETTLED]
    assert sb.before_a_full_run(unsettled) == {
        "safe_to_apply": False,
        "why": "1 link(s) the vote decided on carry no Hardcover series id (1 work(s) linked from a label alone, 0 "
        "label(s) stored as a second name; a link that is already stored is counted, though it plans nothing): "
        "where such a link lands depends on what the catalog holds when it is written; and 1 work(s) in this plan "
        "will be asked about again (0 hardcover_failed, 0 stale_answer, 1 not_settled, 0 more whose Open Library "
        "answer is asked again): a later answer can change which series takes a row that has no Hardcover id",
    }


def test_an_open_library_answer_the_next_run_asks_again_makes_a_trial_unsafe_whatever_the_outcome():
    """Codex review of PR #320. "Final" is what the checkpoint will not ask again, not an
    outcome: Open Library named the series with no position while its editions request
    failed, so the dispute reads `no_two_agree` today; the next run reads the editions
    ("Cradle, Volume 3"), the outcome becomes `hardcover_outvoted` and a link is planned."""
    works = {uid(1): sb.WorkRow(UNSOULED_AS_3, (WIGHT,))}
    half_read = open_library(work=[("Cradle", None)], editions=None, failed=1)
    read = open_library(work=[("Cradle", None)], editions=["Cradle, Volume 3"])

    today = plan_for(works, {uid(1): (found(raw(*CRADLE, 4)), half_read)})
    later = plan_for(works, {uid(1): (found(raw(*CRADLE, 4)), read)})

    assert [entry["outcome"] for entry in today.sections["disputes"]] == [compare.NO_TWO_AGREE]
    assert today.operations() == []
    assert [entry["outcome"] for entry in later.sections["disputes"]] == [compare.HARDCOVER_OUTVOTED]
    assert len(ops(later, "link")) == 1
    assert sb.before_a_full_run(today) == {
        "safe_to_apply": False,
        "why": "1 work(s) in this plan will be asked about again (0 hardcover_failed, 0 stale_answer, 0 "
        "not_settled, 1 more whose Open Library answer is asked again): a later answer can change which series "
        "takes a row that has no Hardcover id",
    }
    assert sb.before_a_full_run(later) == {"safe_to_apply": True, "why": SAFE_TO_APPLY}


@pytest.mark.parametrize(
    ("second", "final"),
    [
        (open_library(work=[("Cradle", "4")]), True),
        (open_library(status=sb.NO_RECORD), True),  # an answer: Open Library has no such book
        (open_library(work=[("Cradle", None)], editions=None, failed=1), False),
        (open_library(status=sb.FAILED, failed=1), False),
        (open_library(work=[("Cradle", "4")], author="Another Credit"), False),
        (None, False),
    ],
    ids=["read", "no_record", "a_request_failed", "failed", "asked_under_another_credit", "not_asked"],
)
def test_the_checkpoint_and_the_report_agree_on_which_open_library_answer_is_final(second, final, tmp_path):
    """One rule (`open_library_is_final`): what the checkpoint will not ask again is what the
    report calls final."""
    work = sb.WorkRow(UNSOULED_AS_3, (WIGHT,))
    hardcover = found(raw(*CRADLE, 4))
    assert sb.open_library_is_final(answer(uid(1), work, hardcover, second)) is final

    checkpoint = sb.Checkpoint.open(str(tmp_path / "answers.jsonl"), "db")
    if second is not None:
        checkpoint.add_open_library(uid(1), work, second)
    assert (checkpoint.open_library(uid(1), work, hardcover) is not None) is final


def test_a_label_link_that_is_already_stored_is_counted_and_the_reason_says_so():
    """It plans no operation, and the report still says NO: the count is of the links the
    vote decided on, and the reason names that."""
    works = {uid(9): sb.WorkRow("Ghostwater (Cradle, #5)", (WIGHT,))}
    held = uid(70)
    plan = plan_for(
        works,
        {uid(9): not_found()},
        series=[row(held, "Cradle", "cradle")],
        links={uid(9): (stored(held, 5, source=TITLE_LABEL),)},
    )

    assert plan.operations() == []
    assert sb.before_a_full_run(plan)["safe_to_apply"] is False
    assert "a link that is already stored is counted, though it plans nothing" in sb.before_a_full_run(plan)["why"]


def test_a_link_without_a_hardcover_id_makes_a_report_unsafe_whatever_class_its_work_is_in():
    """Review of PR #320. The classes are how the operator reads the rule; the count of
    decided id-less links is what the rule is about. Today the two cannot disagree (a link
    lacks an id only for a label-only work or a second name), and the report does not
    depend on that staying true."""
    plan = sb.Plan(sb.PlanInputs(), by_class={sb.LABEL_ONLY: 0, sb.HARDCOVER_LINKS: 1}, id_less_links=1)
    assert sb.before_a_full_run(plan)["safe_to_apply"] is False
    assert sb.before_a_full_run(sb.Plan(sb.PlanInputs(), by_class={sb.HARDCOVER_LINKS: 1}))["safe_to_apply"] is True

    for seed in range(120):
        works, inputs = _random_catalog(seed)
        plan = sb.plan_backfill(catalog(works), inputs)
        by_class = plan.by_class[sb.LABEL_ONLY] + sum(
            1 for entry in plan.sections["disputes"] if entry["outcome"] == "possible_second_name"
        )
        assert bool(by_class) == bool(plan.id_less_links), seed


def _linked_one_at_a_time(works: dict[str, sb.WorkRow], inputs: sb.PlanInputs, rng, share: float) -> sb.Catalog:
    """The catalog as the live write path leaves it: a share of the works linked earlier,
    one work at a time in no particular order, each row created a minute after the last."""
    current = catalog(works)
    chosen = [one for one in inputs.answers if rng.random() < share]
    rng.shuffle(chosen)
    for minute, one in enumerate(chosen):
        after = sb.plan_backfill(current, sb.PlanInputs((one,))).after
        rows = [replace(s, created_at=s.created_at or EARLY + timedelta(minutes=minute + 1)) for s in after.series]
        current = sb.Catalog(dict(after.works), tuple(rows), dict(after.links))
    return current


@pytest.mark.parametrize("linked_earlier", [0.0, 0.3], ids=["empty_series_catalog", "some_linked_by_the_live_path"])
def test_a_trial_the_report_calls_safe_applied_first_gives_what_one_run_gives(linked_earlier):
    """The rule above, measured: over seeded catalogs, a trial of the first works by id that
    the report calls safe, applied, then the full run WITH THE SAME ANSWERS, ends exactly
    where one full run ends. From an empty series catalog, and from one where a simulated
    live path linked three works in ten first. (Few trials are safe: most of these catalogs
    hold a label-only work, a failed request or an unsettled dispute early on.)"""
    import random

    safe_trials = 0
    for seed in range(400):
        rng = random.Random(seed)
        works, inputs = _random_catalog(seed)
        start = _linked_one_at_a_time(works, inputs, rng, linked_earlier) if linked_earlier else catalog(works)
        first_works = set(sorted(works)[: rng.randint(1, max(1, len(works) // 2))])
        trial = sb.plan_backfill(start, sb.PlanInputs(tuple(a for a in inputs.answers if a.work_id in first_works)))
        if not trial.tokens or not sb.summarize(trial)["before_a_full_run"]["safe_to_apply"]:
            continue
        safe_trials += 1
        # What the report's reason claims: no new row and no link is without a Hardcover id.
        assert [op for op in ops(trial, "create_series") if op[2].startswith("-|")] == [], seed
        assert [op for op in ops(trial, "link") if op[3].startswith("-|")] == [], seed
        one_run = sb.plan_backfill(start, inputs)
        staged = sb.plan_backfill(_as_read_back(trial.after, rng), inputs)
        assert _shape(staged.after) == _shape(one_run.after), seed
    assert safe_trials >= 20  # the property is not vacuous


def test_a_label_already_linked_to_one_of_two_hardcover_series_of_its_name_is_still_listed():
    """PR #319's second review. The label was linked while the author had ONE Hardcover series
    of that name (an applied trial, or the live path). Now there are two. The link is left as
    it is, and without this the later reports said nothing about it."""
    cradle, cradle_series = uid(70), uid(71)
    works = {
        uid(1): sb.WorkRow("Unsouled", (WIGHT,)),
        uid(2): sb.WorkRow("Soulsmith", (WIGHT,)),
        uid(6): sb.WorkRow("Book 6 (The Cradle Series, #3)", (WIGHT,)),
    }
    series = [row(cradle, "Cradle", "cradle", 2001), row(cradle_series, "The Cradle Series", "cradle", 2002)]
    links = {
        uid(1): (stored(cradle, 1),),
        uid(2): (stored(cradle_series, 2),),
        uid(6): (stored(cradle_series, 3, source=TITLE_LABEL),),
    }
    inputs = sb.PlanInputs(
        (
            answer(uid(1), works[uid(1)], found(raw(2001, "Cradle", 1))),
            answer(uid(2), works[uid(2)], found(raw(2002, "The Cradle Series", 2))),
            answer(uid(6), works[uid(6)], not_found()),
        )
    )

    plan = sb.plan_backfill(catalog(works, series, links), inputs)

    assert plan.operations() == []
    assert plan.after.links[uid(6)] == links[uid(6)]
    assert plan.report_only["label_between_series"] == [
        {
            "work_id": uid(6),
            "title": "Book 6 (The Cradle Series, #3)",
            "label": {
                "series": "The Cradle Series",
                "hardcover_series_id": None,
                "position": "3",
                "position_end": None,
                "is_compilation": False,
            },
            "candidates": [
                {"series_id": cradle, "name": "Cradle", "hardcover_series_id": 2001},
                {"series_id": cradle_series, "name": "The Cradle Series", "hardcover_series_id": 2002},
            ],
            "linked_to": cradle_series,
        }
    ]
    # A label never linked carries the same key, with nothing in it.
    fresh = sb.plan_backfill(catalog(works, series, {uid(1): links[uid(1)], uid(2): links[uid(2)]}), inputs)
    assert [entry["linked_to"] for entry in fresh.report_only["label_between_series"]] == [None]


@pytest.mark.parametrize(
    ("title", "record_title", "held_back"),
    [
        # The bracket is part of the book's real title: Hardcover's record carries it too.
        ("We Are Legion (We Are Bob)", "We Are Legion (We Are Bob)", False),
        ("We Are Legion (We Are Bob)", "we are legion: (we are bob)", False),
        # The record is the base title's: nothing says it is this book.
        ("Dune (Graphic Novel)", "Dune", True),
        ("Saga (Volume 2)", "Saga", True),
        ("We Are Legion (We Are Bob)", "We Are Legion", True),
        ("We Are Legion (We Are Bob)", "", True),
    ],
)
def test_a_bracket_that_is_part_of_the_records_own_title_does_not_hold_the_work_back(title, record_title, held_back):
    works = {uid(1): sb.WorkRow(title, (WIGHT,))}
    plan = plan_for(works, {uid(1): found(raw(*CRADLE, 1), title=record_title)})

    assert plan.by_class[sb.BRACKET_NOT_READ] == (1 if held_back else 0)
    assert plan.by_class[sb.HARDCOVER_LINKS] == (0 if held_back else 1)
    assert len(ops(plan, "link")) == (0 if held_back else 1)


def test_an_adopted_rows_alias_keys_are_in_the_report_as_they_were():
    """Undoing an adoption needs the row as it was. The new alias keys are not always "the old
    ones plus the old key": when the row already answered to the new key through an alias,
    that alias is dropped."""
    series_id = uid(70)
    works = {uid(1): sb.WorkRow("Unsouled", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith (Sacred Arts, #2)", (WIGHT,))}
    plan = plan_for(
        works,
        {uid(1): found(raw(*CRADLE, 1))},
        series=[row(series_id, "Sacred Arts", "sacred arts", aliases=("cradle", "path of twin stars"))],
        links={uid(2): (stored(series_id, 2, source=TITLE_LABEL),)},
    )

    [adopted] = plan.sections["series_adopted"]
    assert adopted["was"] == {
        "name": "Sacred Arts",
        "match_key": "sacred arts",
        "alias_keys": ["cradle", "path of twin stars"],
    }
    assert adopted["becomes"]["alias_keys"] == ["path of twin stars", "sacred arts"]
    # Report only: the token is what it was.
    assert ops(plan, "adopt_series") == [
        (
            "adopt_series",
            series_id,
            "-|sacred arts|Sacred Arts",
            "2001|cradle|Cradle",
            "path of twin stars,sacred arts",
            "-",
        )
    ]


# --- which book: what Hardcover does not know ------------------------------------------------------


@pytest.mark.parametrize(
    ("hardcover", "listed_as"),
    [
        (not_found(sb.NO_RECORD), "no_record"),
        (not_found(sb.REFUSED, "Will Wight: title: it is another book's"), "refused"),
        (not_found(sb.AMBIGUOUS, "the credits lead to different books"), "ambiguous"),
        (found(), None),  # an accepted record that lists no series: no answer, not "in none"
    ],
    ids=["no_record", "refused", "ambiguous", "found_without_series"],
)
def test_a_work_hardcover_does_not_know_is_linked_from_its_own_label_only(hardcover, listed_as):
    works = {uid(1): sb.WorkRow("Unsouled (Cradle, #1)", (WIGHT,))}
    plan = plan_for(works, {uid(1): hardcover})
    cradle = new_series(uid(1))

    assert plan.operations() == [
        ("create_series", cradle, "-|cradle|Cradle", "-"),
        ("link", uid(1), cradle, "-|cradle|Cradle", "1|-|1|single|title_label|-"),
    ]
    assert plan.by_class[sb.LABEL_ONLY] == 1
    assert plan.measures["works_linked_from_a_label_only"] == 1
    assert plan.measures["series_rows_hardcover_knows"] == 0
    listed = plan.report_only["hardcover_not_found"]
    if listed_as is None:
        assert listed == []
    else:
        assert listed == [
            {
                "work_id": uid(1),
                "title": "Unsouled (Cradle, #1)",
                "authors": [WIGHT],
                "status": listed_as,
                "detail": hardcover.detail,
                "label_used": True,
                **({"note": sb.AMBIGUOUS_NOTE} if listed_as == "ambiguous" else {}),
            }
        ]


@pytest.mark.parametrize("status", [sb.NO_RECORD, sb.REFUSED, sb.AMBIGUOUS])
def test_a_work_hardcover_does_not_know_with_a_bare_title_is_listed_and_never_linked(status):
    works = {uid(1): sb.WorkRow("An Unknown Web Serial", (WIGHT,))}
    plan = plan_for(works, {uid(1): not_found(status, "why")})

    assert plan.operations() == []
    assert plan.by_class[sb.NOT_FOUND_NO_LABEL] == 1
    assert [(e["work_id"], e["status"], e["label_used"]) for e in plan.report_only["hardcover_not_found"]] == [
        (uid(1), status, False)
    ]
    assert plan.measures["works_with_a_link"] == 0


def test_a_record_with_no_series_and_a_bare_title_is_only_counted():
    works = {uid(1): sb.WorkRow("Piranesi", ("Susanna Clarke",))}
    plan = plan_for(works, {uid(1): found(author="Susanna Clarke")})

    assert plan.operations() == []
    assert plan.by_class[sb.NO_SERIES_KNOWN] == 1
    assert all(not items for items in plan.report_only.values())


@pytest.mark.parametrize(
    ("title", "bracket"),
    [
        ("Saga (Volume 2)", "(Volume 2)"),
        ("Dune (Graphic Novel)", "(Graphic Novel)"),
        ("Mistborn (Omnibus)", "(Omnibus)"),
        ("Saga (Book #2)", "(Book #2)"),
        ("A Trilogy [1].", "[1]."),
        ("We Are Legion (We Are Bob)", "(We Are Bob)"),
    ],
)
@pytest.mark.parametrize("status", [sb.FOUND, sb.NO_RECORD])
def test_a_title_ending_in_a_bracket_the_label_reader_cannot_read_is_never_linked(title, bracket, status):
    """PR #319 review. The title match drops a trailing bracket, so "Saga (Volume 2)" is
    answered with the record of "Saga", volume 1, and nothing disputes it: the bracket is not
    a label the reader reads. Such a work is never linked; the record that was found is
    shown to the owner. ("We Are Legion (We Are Bob)" is caught too: a bracket that IS part
    of the title cannot be told from one that is not.)"""
    works = {uid(1): sb.WorkRow(title, (WIGHT,))}
    hardcover = found(raw(*CRADLE, 1), book_id=501, title="Saga") if status == sb.FOUND else not_found()

    plan = plan_for(works, {uid(1): hardcover})

    assert plan.operations() == []
    assert plan.by_class == {**dict.fromkeys(sb.WORK_CLASSES, 0), sb.BRACKET_NOT_READ: 1}
    assert plan.report_only["title_bracket_not_read"] == [
        {
            "work_id": uid(1),
            "title": title,
            "bracket": bracket,
            "hardcover": {
                "status": status,
                "book_id": 501 if status == sb.FOUND else None,
                "record_title": "Saga" if status == sb.FOUND else "",
                "asked_author": WIGHT if status == sb.FOUND else "",
                "contributors": [WIGHT] if status == sb.FOUND else [],
            },
            "hardcover_series": [{"series": "Cradle", "position": "1"}] if status == sb.FOUND else [],
        }
    ]
    assert plan.report_only["hardcover_not_found"] == []
    assert plan.measures["works_with_a_link"] == 0


@pytest.mark.parametrize("title", ["Unsouled (Cradle, #1)", "Unsouled", "Unsouled (Cradle, #1; Sacred Arts, #1)"])
def test_a_readable_label_or_no_bracket_is_not_that_class(title):
    works = {uid(1): sb.WorkRow(title, (WIGHT,))}
    plan = plan_for(works, {uid(1): found(raw(*CRADLE, 1))})
    assert plan.by_class[sb.BRACKET_NOT_READ] == 0
    assert plan.report_only["title_bracket_not_read"] == []
    assert ops(plan, "link") != []


def test_every_outvoted_label_is_listed_with_what_each_source_said():
    """An outvoted label is the one outcome where a stored fact contradicts the reader's own
    file, so each is listed for the owner to read before approving."""
    works = {uid(1): sb.WorkRow(UNSOULED_AS_3, (WIGHT,)), uid(2): sb.WorkRow("Soulsmith", (WIGHT,))}
    plan = plan_for(
        works,
        {uid(1): (found(raw(*CRADLE, 4)), open_library(work=[("Cradle", "4")])), uid(2): found(raw(*CRADLE, 2))},
    )

    [outvoted] = plan.report_only["label_outvoted"]
    assert outvoted == plan.sections["disputes"][0]
    assert (outvoted["work_id"], outvoted["title"], outvoted["outcome"]) == (uid(1), UNSOULED_AS_3, "label_outvoted")
    assert (outvoted["label"]["position"], outvoted["hardcover"][0]["position"]) == ("3", "4")
    assert outvoted["open_library_claims"] == [{"key": "cradle", "position": "4"}]


def test_an_ambiguous_work_says_that_a_correction_cannot_create_its_series():
    works = {uid(1): sb.WorkRow("Good Omens", ("Neil Gaiman", "Terry Pratchett"))}
    ambiguous = sb.HardcoverAnswer(
        sb.AMBIGUOUS, credits_asked=works[uid(1)].authors, detail="the credits lead to different books"
    )
    plan = sb.plan_backfill(catalog(works), sb.PlanInputs((answer(uid(1), works[uid(1)], ambiguous),)))
    [listed] = plan.report_only["hardcover_not_found"]
    assert listed["note"] == sb.AMBIGUOUS_NOTE
    assert "correction" in sb.AMBIGUOUS_NOTE and "series row" in sb.AMBIGUOUS_NOTE


def test_a_failed_request_is_never_read_as_no_series_not_even_the_label_is_used():
    """A failure says nothing about the book. Read as "Hardcover has no record" it would let
    the label alone link the work, hiding a disagreement Hardcover would have raised."""
    works = {uid(1): sb.WorkRow("Unsouled (Cradle, #1)", (WIGHT,))}
    failed = sb.HardcoverAnswer(sb.FAILED, credits_asked=(WIGHT,), detail="SourceUnavailableError: no answer")
    plan = plan_for(works, {uid(1): failed})

    assert plan.operations() == []
    assert plan.by_class == {**dict.fromkeys(sb.WORK_CLASSES, 0), sb.HARDCOVER_FAILED: 1}
    assert plan.report_only["hardcover_failed"] == [
        {"work_id": uid(1), "title": "Unsouled (Cradle, #1)", "detail": "SourceUnavailableError: no answer"}
    ]
    assert plan.report_only["hardcover_not_found"] == []
    assert plan.measures["works_with_a_link"] == 0


def test_works_not_asked_about_stale_or_without_an_author_plan_nothing():
    works = {
        uid(1): sb.WorkRow("Unsouled (Cradle, #1)", (WIGHT,)),  # no answer recorded
        uid(2): sb.WorkRow("Soulsmith (Cradle, #2)", (WIGHT,)),  # retitled since it was asked
        uid(3): sb.WorkRow("Blackflame (Cradle, #3)", (WIGHT, "A New Credit")),  # a credit was added
        uid(4): sb.WorkRow("An Anthology (Tide Tales, #1)", ()),  # no Author credit
    }
    recorded = (
        sb.Answer(uid(2), "Soulsmith", (WIGHT,), found(raw(*CRADLE, 2))),
        sb.Answer(uid(3), "Blackflame (Cradle, #3)", (WIGHT,), found(raw(*CRADLE, 3))),
        sb.Answer(uid(9), "A Deleted Work", (WIGHT,), found(raw(*CRADLE, 9))),
    )
    plan = sb.plan_backfill(catalog(works), sb.PlanInputs(recorded))

    assert plan.operations() == []
    assert plan.by_class[sb.NOT_ASKED] == 1
    assert plan.by_class[sb.STALE_ANSWER] == 3
    assert plan.by_class[sb.NO_AUTHOR_CREDIT] == 1
    assert plan.report_only["not_asked"] == [uid(1)]
    assert [(e["work_id"], e["reason"]) for e in plan.report_only["stale_answers"]] == [
        (uid(2), "the title or the Author credits changed since it was asked"),
        (uid(3), "the title or the Author credits changed since it was asked"),
        (uid(9), "the work is gone"),
    ]
    assert plan.report_only["no_author_credit"] == [{"work_id": uid(4), "title": "An Anthology (Tide Tales, #1)"}]


# --- the vote, from the recorded answers ----------------------------------------------------------------

UNSOULED_AS_3 = "Unsouled (Cradle, #3)"


@pytest.mark.parametrize(
    ("second", "outcome", "links"),
    [
        # Open Library sides with Hardcover: all of Hardcover's links, as given.
        (open_library(work=[("Cradle", "4")]), compare.LABEL_OUTVOTED, [("4|-|4|single|hardcover|-")]),
        # Open Library sides with the label: Hardcover's series at the label's position.
        (
            open_library(editions=["Cradle, Volume 3"]),
            compare.HARDCOVER_OUTVOTED,
            [("3|-|3|single|title_label|open_library")],
        ),
        # Open Library holds the book and lists no series: no two agree, nothing stored.
        (open_library(), compare.NO_TWO_AGREE, []),
        # No answer of any kind: not settled, nothing stored.
        (None, compare.NOT_SETTLED, []),
        (open_library(status=sb.FAILED, failed=1), compare.NOT_SETTLED, []),
        (open_library(status=sb.NO_RECORD), compare.NOT_SETTLED, []),
        (open_library(status=sb.REFUSED), compare.NOT_SETTLED, []),
        # The work has no link and its editions could not be read: no answer, not "no series".
        (open_library(editions=None, failed=1), compare.NOT_SETTLED, []),
    ],
    ids=[
        "label_outvoted",
        "hardcover_outvoted",
        "no_two_agree",
        "not_asked",
        "failed",
        "no_record",
        "refused",
        "editions_not_read",
    ],
)
def test_a_disputed_position_is_stored_as_two_of_three_decide_or_not_at_all(second, outcome, links):
    works = {uid(1): sb.WorkRow(UNSOULED_AS_3, (WIGHT,))}
    plan = plan_for(works, {uid(1): (found(raw(*CRADLE, 4)), second)})

    assert [token[4] for token in ops(plan, "link")] == links
    assert len(ops(plan, "create_series")) == len(links)
    assert plan.by_class[sb.DISPUTED] == 1
    [dispute] = plan.sections["disputes"]
    assert (dispute["work_id"], dispute["kind"], dispute["outcome"]) == (uid(1), compare.ANOTHER_POSITION, outcome)
    assert dispute["label"] == {
        "series": "Cradle",
        "hardcover_series_id": None,
        "position": "3",
        "position_end": None,
        "is_compilation": False,
    }
    assert [(place["series"], place["position"]) for place in dispute["hardcover"]] == [("Cradle", "4")]
    assert plan.report_only["no_two_agree"] == ([dispute] if outcome == compare.NO_TWO_AGREE else [])
    assert plan.report_only["not_settled"] == ([dispute] if outcome == compare.NOT_SETTLED else [])
    assert sb.summarize(plan)["disputes_by_outcome"] == {outcome: 1}


@pytest.mark.parametrize(
    ("second", "why"),
    [
        (None, "not_asked"),
        (open_library(status=sb.FAILED, failed=1), "failed"),
        (open_library(status=sb.NO_RECORD), "no_record"),
        (open_library(status=sb.REFUSED), "refused"),
        (open_library(editions=None, failed=1), "failed"),
    ],
)
def test_a_dispute_that_was_not_settled_says_whether_asking_again_can_help(second, why):
    works = {uid(1): sb.WorkRow(UNSOULED_AS_3, (WIGHT,))}
    plan = plan_for(works, {uid(1): (found(raw(*CRADLE, 4)), second)})
    assert [entry["open_library"] for entry in plan.report_only["not_settled"]] == [why]


def test_a_label_naming_another_series_is_stored_beside_hardcovers_only_when_open_library_backs_it():
    works = {uid(1): sb.WorkRow("Midnight Riot (Rivers of London, #1)", (AARONOVITCH,))}
    hardcover = found(raw(*PETER_GRANT, 1), author=AARONOVITCH)

    backed = plan_for(works, {uid(1): (hardcover, open_library(work=[("Rivers of London", "1")]))})
    assert [token[4] for token in ops(backed, "link")] == [
        "1|-|1|single|hardcover|-",
        "1|-|1|single|title_label|open_library",
    ]
    assert [d["outcome"] for d in backed.sections["disputes"]] == [compare.SECOND_NAME]
    assert backed.measures["links_by_source"] == {"hardcover": 1, f"{TITLE_LABEL}+{OPEN_LIBRARY}": 1}

    outvoted = plan_for(works, {uid(1): (hardcover, open_library(work=[("Peter Grant", "1")]))})
    assert [token[4] for token in ops(outvoted, "link")] == ["1|-|1|single|hardcover|-"]
    assert [d["outcome"] for d in outvoted.sections["disputes"]] == [compare.LABEL_OUTVOTED]


def test_subjects_the_vote_wants_and_did_not_get_leave_the_dispute_open():
    """Open Library's record is silent on both series, so its subjects are the one thing that
    could settle it. Not read (the request failed) is "no answer", never "no series"."""
    works = {uid(1): sb.WorkRow("Midnight Riot (Rivers of London, #1)", (AARONOVITCH,))}
    hardcover = found(raw(*PETER_GRANT, 1), author=AARONOVITCH)

    unread = plan_for(works, {uid(1): (hardcover, open_library(subjects=None, failed=1))})
    assert unread.operations() == []
    assert [d["outcome"] for d in unread.sections["disputes"]] == [compare.NOT_SETTLED]

    read = plan_for(works, {uid(1): (hardcover, open_library(subjects=["Fiction", "series:Rivers of London"]))})
    assert [d["outcome"] for d in read.sections["disputes"]] == [compare.SECOND_NAME]

    nothing_there = plan_for(works, {uid(1): (hardcover, open_library(subjects=["Fiction"]))})
    assert [d["outcome"] for d in nothing_there.sections["disputes"]] == [compare.NO_TWO_AGREE]
    assert nothing_there.operations() == []


def test_open_library_is_wanted_only_for_a_work_whose_label_disagrees():
    as_3 = names.label_links(UNSOULED_AS_3)
    assert sb.is_disputed(as_3, found(raw(*CRADLE, 4))) is True
    assert sb.is_disputed(names.label_links("Unsouled (Cradle, #1)"), found(raw(*CRADLE, 1))) is False
    assert sb.is_disputed(names.label_links("Unsouled"), found(raw(*CRADLE, 4))) is False
    # No Hardcover links: nothing to disagree with (the label is used alone).
    assert sb.is_disputed(as_3, found()) is False
    assert sb.is_disputed(as_3, not_found()) is False


# --- a title that has lost its label since (ADR-129) ------------------------------------------------------


def _bare(result: sb.Catalog) -> tuple[sb.Catalog, set[str]]:
    """The catalog as the retitle leaves it, and the works it changed: by the rule every title is changed by."""
    works, changed = dict(result.works), set()
    for work_id, work in result.works.items():
        links = [
            LinkRow(UUID(work_id), row.id, row.name, row.match_key, row.alias_keys, None, *link.place)
            for link in result.links.get(work_id, ())
            for row in [result.rows[link.series_id]]
            if not row.not_a_series
        ]
        if (bare := stored_title.bare_title(work.title, links)) is not None:
            works[work_id] = replace(work, title=bare)
            changed.add(work_id)
    return sb.Catalog(works, result.series, result.links), changed


def _asked_now(inputs: sb.PlanInputs, now: sb.Catalog) -> sb.PlanInputs:
    return replace(inputs, answers=tuple(replace(a, title=now.works[a.work_id].title) for a in inputs.answers))


def _says(plan: sb.Plan) -> dict:
    """All that a plan decides and lists, less the wording of titles and series names."""
    lists = ("no_two_agree", "label_outvoted", "not_settled", "stored_link_differs", "hardcover_not_found",
             "label_between_series", "suppressed_by_correction", "held_back_not_a_series")  # fmt: skip
    return {
        "operations": plan.operations(),
        "classes": plan.by_class,
        "measures": plan.measures,
        "id_less_links": plan.id_less_links,
        "disputes": sorted((d["work_id"], d["kind"], d["outcome"]) for d in plan.sections["disputes"]),
        "lists": {name: sorted(str(entry["work_id"]) for entry in plan.report_only[name]) for name in lists},
        "before_a_full_run": sb.before_a_full_run(plan),
    }


def _rule_on_open_disputes(plan: sb.Plan) -> tuple[sb.Ruling, ...]:
    """The owner takes the label's word wherever no two sources agreed, as he did in December 2026."""
    rulings = []
    for dispute in plan.report_only["no_two_agree"] + plan.report_only["not_settled"]:
        label = dispute["label"]
        place = label["position"] + (f"-{label['position_end']}" if label["position_end"] else "")
        rulings.append(sb.Ruling(sb.LINK_RULING, "-", dispute["work_id"], place, label["series"]))
    return tuple({(r.work_id, names.series_key(r.name)): r for r in rulings}.values())


@pytest.mark.parametrize("seed", range(80))
def test_a_dry_run_plans_the_same_before_and_after_the_retitle(seed):
    works, inputs = _random_catalog(seed)
    first = sb.plan_backfill(catalog(works), inputs)
    ruled = sb.plan_backfill(first.after, replace(inputs, rulings=_rule_on_open_disputes(first)))
    stored_now = ruled.after

    before = sb.plan_backfill(stored_now, inputs)
    bare, _changed = _bare(stored_now)
    after = sb.plan_backfill(bare, _asked_now(inputs, bare))

    assert before.operations() == []
    assert _says(after) == _says(before)
    assert after.after.links == stored_now.links


def test_the_random_catalogs_retitle_every_kind_of_link():
    """The test above is about nothing unless labels go that the owner, a vote and the label alone decided."""
    sources = set()
    for seed in range(80):
        works, inputs = _random_catalog(seed)
        first = sb.plan_backfill(catalog(works), inputs)
        now = sb.plan_backfill(first.after, replace(inputs, rulings=_rule_on_open_disputes(first))).after
        for work_id in _bare(now)[1]:
            sources |= {(link.source, link.agreed_with) for link in now.links[work_id]}
    assert {(HARDCOVER, None), (TITLE_LABEL, None), (TITLE_LABEL, OPEN_LIBRARY), (OPERATOR, None)} <= sources


def test_a_book_the_owner_ruled_on_gets_no_link_of_hardcovers_because_its_label_is_gone():
    """The label said The Fallen #4, Hardcover another series, and no two agreed: nothing of Hardcover's was
    stored, and the owner took the label's word. Bare, the book looked undisputed."""
    fallen = uid(60)
    series, links = [row(fallen, "The Fallen", "fallen", 10765)], {uid(1): (stored(fallen, 4, source=OPERATOR),)}
    hardcover = found(raw(7001, "Mafia Queens", 2), raw(7002, "Mafia Universe", 9), author=WIGHT)
    second = open_library(editions=[], subjects=())

    plans = [
        plan_for({uid(1): sb.WorkRow(title, (WIGHT,))}, {uid(1): (hardcover, second)}, series=series, links=links)
        for title in ("When She Loves (The Fallen, #4)", "When She Loves")
    ]

    for plan in plans:
        assert plan.operations() == []
        assert plan.after.links == links
        assert [entry["work_id"] for entry in plan.report_only["no_two_agree"]] == [uid(1)]
    assert _says(plans[0]) == _says(plans[1])


def test_a_series_the_owner_named_is_known_by_hardcovers_id_when_the_label_is_read_back():
    """The row's key is the owner's name; Hardcover's own differs. That is no dispute."""
    era = uid(60)
    series = [row(era, "Mistborn Era 2", "mistborn era 2", 5001, ["mistborn saga wax and wayne"])]
    hardcover = found(raw(5001, "Wax & Wayne", 1), raw(5002, "The Cosmere", 8))
    works = {uid(1): sb.WorkRow("The Alloy of Law", (WIGHT,))}
    links = {uid(1): (stored(era, 1, source=OPERATOR),)}

    plan = plan_for(works, {uid(1): hardcover}, series=series, links=links)

    assert plan.sections["disputes"] == []
    assert [token[0] for token in plan.operations()] == ["create_series", "link"]  # The Cosmere


@pytest.mark.parametrize(
    "link",
    [
        pytest.param(stored(uid(60), 3), id="Hardcover's own word"),
        pytest.param(stored(uid(60), None, source=OPERATOR), id="in the series, place unknown"),
    ],
)
def test_a_link_that_never_was_a_labels_word_is_not_read_as_one(link):
    now = catalog(
        {uid(1): sb.WorkRow("Blackflame", (WIGHT,))}, [row(uid(60), "Cradle", "cradle", 2001)], {uid(1): (link,)}
    )
    assert sb.label_of(now, uid(1), None) == []


def test_a_label_the_title_still_has_goes_before_what_the_links_say():
    now = catalog(
        {uid(1): sb.WorkRow("Beneath (Conform, #0)", (WIGHT,))},
        [row(uid(60), "Conform", "conform", 226055)],
        {uid(1): (stored(uid(60), "0.5", source=OPERATOR),)},
    )
    assert [entry.position for entry in sb.label_of(now, uid(1), None)] == [Decimal(0)]


def test_a_ruling_of_the_same_run_is_not_yet_the_labels_word():
    """A book that never had a label, ruled into a series and linked by Hardcover to another in one run: the
    ruling adds a link and takes none away, as before."""
    works = {uid(1): sb.WorkRow("Oath of Ash", (WIGHT,))}
    ruling = sb.Ruling(sb.LINK_RULING, "-", uid(1), "1", "Ember Vow")
    recorded = (answer(uid(1), works[uid(1)], found(raw(7001, "Ash Cycle", 4))),)
    plan = sb.plan_backfill(catalog(works), sb.PlanInputs(recorded, rulings=(ruling,)))
    assert len(plan.after.links[uid(1)]) == 2


# --- what is already stored -----------------------------------------------------------------------------


def test_an_authors_id_less_row_is_adopted_and_the_label_link_on_it_upgraded():
    """A series first stored from a label and now met in Hardcover stays one row (R4)."""
    series_id = uid(70)
    works = {uid(1): sb.WorkRow("Unsouled (Cradle, #1)", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith", (WIGHT,))}
    plan = plan_for(
        works,
        {uid(1): found(raw(*CRADLE, 1, count=12)), uid(2): found(raw(*CRADLE, 2, count=12))},
        series=[row(series_id, "Cradle Series", "cradle")],
        links={uid(1): (stored(series_id, 1, source=TITLE_LABEL),)},
    )

    assert plan.operations() == [
        ("adopt_series", series_id, "-|cradle|Cradle Series", "2001|cradle|Cradle", "", "12"),
        ("link", uid(2), series_id, "2001|cradle|Cradle", "2|-|2|single|hardcover|-"),
        (
            "upgrade_link",
            uid(1),
            series_id,
            "2001|cradle|Cradle",
            "1|-|1|single|title_label|-",
            "1|-|1|single|hardcover|-",
        ),
    ]
    assert plan.sections["series_adopted"] == [
        {
            "series_id": series_id,
            "was": {"name": "Cradle Series", "match_key": "cradle", "alias_keys": []},
            "becomes": {
                "name": "Cradle",
                "match_key": "cradle",
                "alias_keys": [],
                "hardcover_series_id": 2001,
                "main_books_count": 12,
            },
            "by_work": {"work_id": uid(1), "title": "Unsouled (Cradle, #1)"},
        }
    ]
    assert [link["operation"] for link in plan.sections["works_linked"][0]["links"]] == ["upgrade_link"]


def test_a_series_name_never_matches_across_authors():
    series_id = uid(70)
    works = {
        uid(1): sb.WorkRow("A Book (Legacy, #1)", ("First Author",)),
        uid(2): sb.WorkRow("Another Book (Legacy, #1)", ("Second Author",)),
    }
    plan = plan_for(
        works,
        {uid(2): not_found()},
        series=[row(series_id, "Legacy", "legacy")],
        links={uid(1): (stored(series_id, 1, source=TITLE_LABEL),)},
    )
    [created] = ops(plan, "create_series")
    assert created[1] != series_id
    assert [token[2] for token in ops(plan, "link")] == [created[1]]


def test_a_stored_link_at_another_place_is_reported_and_never_changed():
    series_id = uid(70)
    works = {uid(1): sb.WorkRow("Soulsmith", (WIGHT,))}
    plan = plan_for(
        works,
        {uid(1): found(raw(*CRADLE, 2))},
        series=[row(series_id, "Cradle", "cradle", 2001)],
        links={uid(1): (stored(series_id, 3),)},
    )

    assert plan.operations() == []
    assert plan.sections["works_linked"] == []
    assert plan.report_only["stored_link_differs"] == [
        {
            "work_id": uid(1),
            "title": "Soulsmith",
            "series_id": series_id,
            "series": "Cradle",
            "stored": stored(series_id, 3).to_json(),
            "sources_say": stored(series_id, 2).to_json(),
        }
    ]


@pytest.mark.parametrize(
    "held",
    [stored(uid(70), 2, source=OPERATOR), stored(uid(70), 2, source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)],
    ids=["operator", "settled"],
)
def test_a_link_the_operator_wrote_or_a_vote_settled_is_left_alone(held):
    works = {uid(1): sb.WorkRow("Soulsmith", (WIGHT,))}
    plan = plan_for(
        works,
        {uid(1): found(raw(*CRADLE, 2))},
        series=[row(uid(70), "Cradle", "cradle", 2001)],
        links={uid(1): (held,)},
    )
    assert plan.operations() == []
    assert plan.after.links[uid(1)] == (held,)


def test_positions_compilations_and_unplaced_links_are_listed_for_the_reviewer():
    works = {
        uid(1): sb.WorkRow("The Lord of the Rings", ("J.R.R. Tolkien",)),
        uid(2): sb.WorkRow("The Silmarillion", ("J.R.R. Tolkien",)),
    }
    plan = plan_for(
        works,
        {
            uid(1): found(raw(4001, "The Lord of the Rings", 1, details="1-3", compilation=True)),
            uid(2): found(raw(4002, "Middle-earth", None)),
        },
    )

    assert [token[4] for token in ops(plan, "link")] == [
        "1|3|1-3|compilation|hardcover|-",
        "-|-|-|single|hardcover|-",
    ]
    assert [(e["work_id"], e["position"], e["position_end"]) for e in plan.report_only["compilations"]] == [
        (uid(1), "1", "3")
    ]
    assert [e["work_id"] for e in plan.report_only["links_without_position"]] == [uid(2)]


# --- the lists that catch a wrong match ---------------------------------------------------------------


def test_works_that_resolve_to_one_hardcover_book_are_listed_together():
    works = {
        uid(1): sb.WorkRow("Rivers of London", (AARONOVITCH,)),
        uid(2): sb.WorkRow("Midnight Riot", (AARONOVITCH,)),
        uid(3): sb.WorkRow("Moon Over Soho", (AARONOVITCH,)),
    }
    plan = plan_for(
        works,
        {
            uid(1): found(raw(*PETER_GRANT, 1), book_id=700, author=AARONOVITCH),
            uid(2): found(raw(*PETER_GRANT, 1), book_id=700, author=AARONOVITCH),
            uid(3): found(raw(*PETER_GRANT, 2), book_id=701, author=AARONOVITCH),
        },
    )

    assert plan.report_only["same_hardcover_book"] == [
        {
            "hardcover_book_id": 700,
            "works": [{"work_id": uid(1), "title": "Rivers of London"}, {"work_id": uid(2), "title": "Midnight Riot"}],
        }
    ]
    # They also sit at one main-volume position of one series, with a shared author.
    [candidates] = plan.report_only["same_position_candidates"]
    assert (candidates["series"], candidates["position"]) == ("Peter Grant", "1")
    assert [w["work_id"] for w in candidates["works"]] == [uid(1), uid(2)]


def test_same_position_candidates_leave_out_novellas_compilations_other_authors_and_pairs_apart_elsewhere():
    works = {
        uid(1): sb.WorkRow("A", ("One Author",)),
        uid(2): sb.WorkRow("B", ("One Author",)),  # at 1.5 with uid(1)'s twin: a novella, not a main volume
        uid(3): sb.WorkRow("C", ("One Author",)),
        uid(4): sb.WorkRow("D", ("Another Author",)),  # same place, no shared author
        uid(5): sb.WorkRow("E", ("One Author",)),  # same place in one series, apart in another
        uid(6): sb.WorkRow("F", ("One Author",)),
    }
    plan = plan_for(
        works,
        {
            uid(1): found(raw(5001, "Halves", 1.5), book_id=1, author="One Author"),
            uid(2): found(raw(5001, "Halves", 1.5), book_id=2, author="One Author"),
            uid(3): found(raw(5002, "Mixed", 2), book_id=3, author="One Author"),
            uid(4): found(raw(5002, "Mixed", 2), book_id=4, author="Another Author"),
            uid(5): found(raw(5003, "Two Lists", 1), raw(5004, "Other List", 1), book_id=5, author="One Author"),
            uid(6): found(raw(5003, "Two Lists", 1), raw(5004, "Other List", 7), book_id=6, author="One Author"),
        },
    )
    assert plan.report_only["same_position_candidates"] == []


@pytest.mark.parametrize(
    ("title", "marker"),
    [
        ("Cupcakes, Trinkets, and Other Deadly Magic, Dowser #1", "#1"),
        ("Cress (Lunar Chronicles Book 3)", "Book 3"),
        ("Dungeon Crawler Carl Book 4", "Book 4"),
        ("Saga, Vol. 2", "Vol. 2"),
        ("Saga (Book #2)", "#2"),
        ("The Wandering Inn: Volume One", "Volume One"),
        ("A Trilogy [1]", "[1]"),
        # A label the reader DOES read is not "unread", and a number in a title is not a marker.
        ("Unsouled (Cradle, #1)", None),
        ("Cupcakes, Trinkets, and Other Deadly Magic (Dowser, #1)", None),
        ("Catch-22", None),
        ("Fahrenheit 451", None),
        ("The 5th Wave", None),
        ("Station Eleven", None),
        ("The Book of the New Sun", None),
        ("We Are Legion (We Are Bob)", None),
        (None, None),
        ("x" * 600 + " #1", None),
    ],
)
def test_titles_that_carry_a_series_the_label_reader_does_not_read(title, marker):
    assert sb.unread_series_marker(title) == marker


def test_unread_label_forms_are_listed_and_no_link_is_planned_from_them():
    works = {uid(1): sb.WorkRow("Cupcakes, Trinkets, and Other Deadly Magic, Dowser #1", ("Meghan Ciana Doidge",))}
    plan = plan_for(works, {uid(1): not_found(sb.REFUSED, "title: it is another book's")})

    assert plan.operations() == []
    assert plan.report_only["unread_label_forms"] == [
        {"work_id": uid(1), "title": "Cupcakes, Trinkets, and Other Deadly Magic, Dowser #1", "marker": "#1"}
    ]


@pytest.mark.parametrize(
    ("note", "check"),
    [
        (sb.NoteSeries("The Cradle Series", Decimal("1")), "agrees"),
        (sb.NoteSeries("Cradle", None), "agrees"),
        (sb.NoteSeries("Cradle", Decimal("4")), "position_differs"),
        (sb.NoteSeries("The Traveler's Gate", Decimal("1")), "says_otherwise"),
        (sb.NoteSeries(None), "says_standalone"),
    ],
)
def test_the_style_scouts_note_is_shown_beside_the_links_and_changes_no_operation(note, check):
    works = {uid(1): sb.WorkRow("Unsouled", (WIGHT,))}
    inputs = sb.PlanInputs((answer(uid(1), works[uid(1)], found(raw(*CRADLE, 1))),))
    without = sb.plan_backfill(catalog(works), inputs)

    plan = sb.plan_backfill(catalog(works), inputs, notes={uid(1): note})

    assert plan.operations() == without.operations()
    assert plan.sections["works_linked"][0]["style_note"]["check"] == check
    assert [e["check"] for e in plan.report_only["style_note_says_otherwise"]] == ([] if check == "agrees" else [check])


# --- corrections -----------------------------------------------------------------------------------------

SERIES, OTHER_SERIES = uid(70), uid(71)


def _two_volumes():
    works = {uid(1): sb.WorkRow("Soulsmith", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith (Cradle, #2)", (WIGHT,))}
    series = [row(SERIES, "Cradle", "cradle", 2001), row(OTHER_SERIES, "Sacred Arts", "sacred arts", 2002)]
    links = {uid(1): (stored(SERIES, 3),), uid(2): (stored(SERIES, 2),)}
    return works, series, links


def _corrections_only(works, series, links, *corrections) -> sb.Plan:
    return sb.plan_backfill(catalog(works, series, links), sb.PlanInputs((), tuple(corrections), sb.CORRECTIONS_ONLY))


def test_a_set_rewrites_the_stored_link_as_the_operators_and_the_token_carries_both():
    works, series, links = _two_volumes()
    plan = _corrections_only(works, series, links, sb.Correction(sb.SET, uid(1), SERIES, "2"))

    assert plan.operations() == [
        (
            "correct_link",
            uid(1),
            SERIES,
            "2001|cradle|Cradle",
            "3|-|3|single|hardcover|-",
            "2|-|2|single|operator|-",
            "Soulsmith|Will Wight",
        )
    ]
    assert plan.sections["corrections"] == [
        {
            "line": f"set {uid(1)} {SERIES} 2",
            "work_id": uid(1),
            "title": "Soulsmith",
            "authors": [WIGHT],
            "series_id": SERIES,
            "series": "Cradle",
            "before": stored(SERIES, 3).to_json(),
            "after": stored(SERIES, 2, source=OPERATOR).to_json(),
            "operation": "correct_link",
        }
    ]
    assert plan.after.links[uid(1)] == (stored(SERIES, 2, source=OPERATOR),)
    assert plan.after.links[uid(2)] == links[uid(2)]  # no other link is touched
    # Corrections-only: no work is asked about, classified or listed as not asked.
    assert sum(plan.by_class.values()) == 0
    assert plan.report_only["not_asked"] == []
    # Planned again once applied, it is in force and plans nothing.
    again = sb.plan_backfill(plan.after, plan.inputs)
    assert again.operations() == []
    assert [entry["operation"] for entry in again.sections["corrections"]] == ["already_in_force"]


@pytest.mark.parametrize(
    ("place", "compilation", "signature"),
    [
        ("2.5", False, "2.5|-|2.5|single|operator|-"),
        ("1-3", True, "1|3|1-3|compilation|operator|-"),
        ("3", True, "3|-|3|compilation|operator|-"),
        ("-", False, "-|-|-|single|operator|-"),
        ("-", True, "-|-|-|compilation|operator|-"),
    ],
)
def test_a_set_adds_the_operators_link_where_the_work_has_none(place, compilation, signature):
    works, series, links = _two_volumes()
    plan = _corrections_only(works, series, links, sb.Correction(sb.SET, uid(1), OTHER_SERIES, place, compilation))

    assert plan.operations() == [
        ("add_operator_link", uid(1), OTHER_SERIES, "2002|sacred arts|Sacred Arts", signature, "Soulsmith|Will Wight")
    ]
    assert plan.sections["corrections"][0]["before"] is None
    assert len(plan.after.links[uid(1)]) == 2


def test_a_remove_deletes_the_link_and_the_links_plan_does_not_write_it_again():
    works, series, links = _two_volumes()
    removal = sb.Correction(sb.REMOVE, uid(1), SERIES)
    recorded = (
        answer(uid(1), works[uid(1)], found(raw(*CRADLE, 3), raw(2002, "Sacred Arts", 1))),
        answer(uid(2), works[uid(2)], found(raw(*CRADLE, 2))),
    )

    plan = sb.plan_backfill(catalog(works, series, links), sb.PlanInputs(recorded, (removal,)))

    assert ops(plan, "remove_link") == [
        ("remove_link", uid(1), SERIES, "2001|cradle|Cradle", "3|-|3|single|hardcover|-", "Soulsmith|Will Wight")
    ]
    # Hardcover still lists Cradle for the work; the removal holds, and its other series is linked.
    assert [(token[1], token[2]) for token in ops(plan, "link")] == [(uid(1), OTHER_SERIES)]
    assert plan.report_only["suppressed_by_correction"] == [
        {"work_id": uid(1), "title": "Soulsmith", "series_id": SERIES, "series": "Cradle", "label": "Cradle"}
    ]
    assert [link["operation"] for link in plan.sections["works_linked"][0]["links"]] == [
        "suppressed_by_correction",
        "link",
    ]
    assert SERIES not in {str(link.series_id) for link in plan.after.links[uid(1)]}

    # With the same file, the next plan removes nothing and still does not bring the link back.
    again = sb.plan_backfill(plan.after, plan.inputs)
    assert again.operations() == []
    assert [entry["operation"] for entry in again.sections["corrections"]] == ["removal_in_force"]


def test_a_removed_label_link_does_not_come_back_as_a_new_series_row():
    """The row holds no other book of the author once the link is gone, so by the writer's
    rule the label would no longer match it and would create a second row."""
    works = {uid(1): sb.WorkRow("A Web Serial (Tide Tales, #2)", ("Mara Ellison",))}
    series = [row(SERIES, "Tide Tales", "tide tales")]
    links = {uid(1): (stored(SERIES, 2, source=TITLE_LABEL),)}
    inputs = sb.PlanInputs((answer(uid(1), works[uid(1)], not_found()),), (sb.Correction(sb.REMOVE, uid(1), SERIES),))

    plan = sb.plan_backfill(catalog(works, series, links), inputs)

    assert [token[0] for token in plan.operations()] == ["remove_link"]
    assert sb.plan_backfill(plan.after, inputs).operations() == []


def test_a_link_the_operator_set_is_not_touched_by_the_links_plan_in_the_same_report():
    works, series, links = _two_volumes()
    recorded = (answer(uid(1), works[uid(1)], found(raw(*CRADLE, 3))),)
    plan = sb.plan_backfill(
        catalog(works, series, links), sb.PlanInputs(recorded, (sb.Correction(sb.SET, uid(1), SERIES, "2"),))
    )
    assert [token[0] for token in plan.operations()] == ["correct_link"]
    assert plan.after.links[uid(1)] == (stored(SERIES, 2, source=OPERATOR),)
    # What the sources say is still shown, as a difference from what is now stored.
    assert [e["series_id"] for e in plan.report_only["stored_link_differs"]] == [SERIES]


@pytest.mark.parametrize(
    ("correction", "message"),
    [
        (sb.Correction(sb.SET, uid(9), SERIES, "2"), "no such work"),
        (sb.Correction(sb.SET, uid(1), uid(99), "2"), "no such series row"),
        (sb.Correction("rename", uid(1), SERIES, "2"), "the action must be"),
        (sb.Correction(sb.SET, uid(1), SERIES, "two"), "the place must be"),
        (sb.Correction(sb.SET, uid(1), SERIES, "3-1", True), "a range must end after it starts"),
        (sb.Correction(sb.SET, uid(1), SERIES, "999999"), "out of range"),
    ],
)
def test_a_correction_that_cannot_be_planned_refuses_the_whole_plan(correction, message):
    works, series, links = _two_volumes()
    with pytest.raises(PlanError, match=message):
        _corrections_only(works, series, links, correction)


def test_a_work_and_series_named_twice_refuse():
    works, series, links = _two_volumes()
    with pytest.raises(PlanError, match="more than once"):
        _corrections_only(
            works, series, links, sb.Correction(sb.SET, uid(1), SERIES, "2"), sb.Correction(sb.REMOVE, uid(1), SERIES)
        )


def test_the_corrections_file_is_read_line_by_line():
    content = f"""
    # Soulsmith is book 2 (checked on the publisher's page)
    set {uid(1).upper()} {SERIES} 2
    set {uid(1)} {OTHER_SERIES} 1-3   # the omnibus
    set {uid(2)} {OTHER_SERIES} 3 compilation
    set {uid(3)} {OTHER_SERIES} -
    REMOVE {uid(2)} {SERIES}
    """
    assert sb.parse_corrections_file(content) == (
        sb.Correction(sb.SET, uid(1), SERIES, "2", False),
        sb.Correction(sb.SET, uid(1), OTHER_SERIES, "1-3", True),
        sb.Correction(sb.SET, uid(2), OTHER_SERIES, "3", True),
        sb.Correction(sb.SET, uid(3), OTHER_SERIES, "-", False),
        sb.Correction(sb.REMOVE, uid(2), SERIES),
    )
    # Every line it accepts is the line the report prints back.
    assert [item.line() for item in sb.parse_corrections_file(content)][1:3] == [
        f"set {uid(1)} {OTHER_SERIES} 1-3",
        f"set {uid(2)} {OTHER_SERIES} 3 compilation",
    ]


@pytest.mark.parametrize(
    "line",
    [
        f"set {uid(1)} {SERIES}",
        f"set {uid(1)} {SERIES} two",
        f"set {uid(1)} {SERIES} 2 omnibus",
        f"remove {uid(1)}",
        f"delete {uid(1)} {SERIES}",
        f"set not-a-uuid {SERIES} 2",
        f"set {uid(1)} {SERIES} 2\nremove {uid(1)} {SERIES}",
    ],
)
def test_a_corrections_line_the_parser_does_not_read_refuses(line):
    with pytest.raises(PlanError):
        sb.parse_corrections_file(line)


# --- drift: what changed under a reviewed report changes its tokens -------------------------------------


def _reviewed():
    works = {uid(1): sb.WorkRow("Unsouled", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith", (WIGHT,))}
    series = [row(SERIES, "Cradle", "cradle", 2001)]
    inputs = sb.PlanInputs(
        (
            answer(uid(1), works[uid(1)], found(raw(*CRADLE, 1))),
            answer(uid(2), works[uid(2)], found(raw(*CRADLE, 2))),
        )
    )
    return works, series, inputs, set(sb.plan_backfill(catalog(works, series), inputs).operations())


def test_the_reviewed_plan_links_both_works_to_the_stored_row():
    _works, _series, _inputs, reviewed = _reviewed()
    assert reviewed == {
        ("link", uid(1), SERIES, "2001|cradle|Cradle", "1|-|1|single|hardcover|-"),
        ("link", uid(2), SERIES, "2001|cradle|Cradle", "2|-|2|single|hardcover|-"),
    }


def test_a_link_written_since_the_review_is_drift():
    works, series, inputs, reviewed = _reviewed()
    now = set(sb.plan_backfill(catalog(works, series, {uid(1): (stored(SERIES, 1),)}), inputs).operations())
    assert reviewed - now == {("link", uid(1), SERIES, "2001|cradle|Cradle", "1|-|1|single|hardcover|-")}
    assert now - reviewed == set()


def test_a_series_renamed_since_the_review_is_drift():
    works, _series, inputs, reviewed = _reviewed()
    now = set(sb.plan_backfill(catalog(works, [row(SERIES, "The Cradle Saga", "cradle", 2001)]), inputs).operations())
    assert now - reviewed == {
        ("link", uid(1), SERIES, "2001|cradle|The Cradle Saga", "1|-|1|single|hardcover|-"),
        ("link", uid(2), SERIES, "2001|cradle|The Cradle Saga", "2|-|2|single|hardcover|-"),
    }
    assert len(reviewed - now) == 2


def test_a_work_deleted_or_retitled_since_the_review_is_drift():
    works, series, inputs, reviewed = _reviewed()
    deleted = {uid(1): works[uid(1)]}
    retitled = {**works, uid(2): sb.WorkRow("Soulsmith (Cradle, #2)", (WIGHT,))}
    for changed in (deleted, retitled):
        now = set(sb.plan_backfill(catalog(changed, series), inputs).operations())
        assert reviewed - now == {("link", uid(2), SERIES, "2001|cradle|Cradle", "2|-|2|single|hardcover|-")}


def test_an_operation_that_flips_from_a_creation_to_an_adoption_is_drift():
    """Reviewed: Hardcover's series gets a new row. Since then an import stored the same
    author's label for it as an id-less row: the plan now adopts that row instead."""
    works = {uid(1): sb.WorkRow("Unsouled", (WIGHT,)), uid(2): sb.WorkRow("Soulsmith (Cradle, #2)", (WIGHT,))}
    inputs = sb.PlanInputs((answer(uid(1), works[uid(1)], found(raw(*CRADLE, 1))),))
    reviewed = set(sb.plan_backfill(catalog(works), inputs).operations())
    assert {token[0] for token in reviewed} == {"create_series", "link"}

    since = catalog(works, [row(SERIES, "Cradle", "cradle")], {uid(2): (stored(SERIES, 2, source=TITLE_LABEL),)})
    now = set(sb.plan_backfill(since, inputs).operations())

    assert {token[0] for token in now} == {"adopt_series", "link"}
    assert reviewed & now == set()


def test_a_link_changed_under_a_reviewed_correction_is_drift():
    works, series, links = _two_volumes()
    correction = sb.Correction(sb.SET, uid(1), SERIES, "2")
    reviewed = set(_corrections_only(works, series, links, correction).operations())

    moved = {**links, uid(1): (stored(SERIES, 4),)}
    now = set(_corrections_only(works, series, moved, correction).operations())

    assert reviewed != now
    assert {token[4] for token in now} == {"4|-|4|single|hardcover|-"}


@pytest.mark.parametrize(
    "changed",
    [sb.WorkRow("Blackflame", (WIGHT,)), sb.WorkRow("Soulsmith", (WIGHT, "A New Credit")), sb.WorkRow("Soulsmith", ())],
    ids=["retitled", "a_credit_added", "its_credit_removed"],
)
@pytest.mark.parametrize(
    "correction",
    [
        sb.Correction(sb.SET, uid(1), SERIES, "2"),
        sb.Correction(sb.SET, uid(1), OTHER_SERIES, "1"),
        sb.Correction(sb.REMOVE, uid(1), SERIES),
    ],
    ids=["correct", "add", "remove"],
)
def test_a_work_retitled_or_recredited_under_a_reviewed_correction_is_drift(correction, changed):
    """A corrections-only report carries no recorded answer, so nothing else would notice
    that the work the owner read about is no longer that work (PR #319 review)."""
    works, series, links = _two_volumes()
    reviewed = set(_corrections_only(works, series, links, correction).operations())

    now = set(_corrections_only({**works, uid(1): changed}, series, links, correction).operations())

    assert len(reviewed) == len(now) == 1
    assert reviewed & now == set()
    assert next(iter(reviewed))[-1] == "Soulsmith|Will Wight"


# --- the report ------------------------------------------------------------------------------------------


def _sample_plan() -> sb.Plan:
    works = {
        uid(1): sb.WorkRow(UNSOULED_AS_3, (WIGHT,)),
        uid(2): sb.WorkRow("Guards! Guards!", (PRATCHETT,)),
        uid(3): sb.WorkRow("Soulsmith", (WIGHT,)),
    }
    series = [row(SERIES, "Cradle", "cradle", 2001)]
    links = {uid(3): (stored(SERIES, 3),)}
    recorded = (
        answer(uid(1), works[uid(1)], found(raw(*CRADLE, 4)), open_library(editions=["Cradle, Volume 3"])),
        answer(uid(2), works[uid(2)], found(raw(*DISCWORLD, 8), raw(*CITY_WATCH, 1), author=PRATCHETT)),
    )
    corrections = (sb.Correction(sb.SET, uid(3), SERIES, "2"),)
    return sb.plan_backfill(catalog(works, series, links), sb.PlanInputs(recorded, corrections))


def test_the_report_round_trips_and_its_hash_covers_the_answers_and_the_corrections():
    plan = _sample_plan()
    run = {"hardcover_requests": 4, "open_library_requests": 2, "answers_reused": 0}
    text = sb.serialize_report(plan, generated_at="2026-12-24T12:00:00+00:00", database="db:5432/x", run=run)
    payload = json.loads(text)

    report = sb.parse_report(text)

    assert report.inputs == plan.inputs
    assert list(report.operations) == plan.operations()
    assert (report.generated_at, report.database) == ("2026-12-24T12:00:00+00:00", "db:5432/x")
    assert payload["summary"]["operations"] == len(plan.operations()) == 6
    assert payload["summary"]["by_operation"] == {
        "create_series": 2,
        "adopt_series": 0,
        "link": 3,
        "upgrade_link": 0,
        "correct_link": 1,
        "add_operator_link": 0,
        "remove_link": 0,
        **dict.fromkeys(sb.OPERATIONS[7:], 0),
    }
    assert payload["summary"]["run"] == run
    assert payload["summary"]["hardcover_answers"] == {
        "found": 2,
        "no_record": 0,
        "refused": 0,
        "ambiguous": 0,
        "failed": 0,
    }
    assert payload["summary"]["disputes_by_outcome"] == {compare.HARDCOVER_OUTVOTED: 1}
    # The report explains its own classes, and every class and list it uses is explained.
    assert set(sb.WORK_CLASSES) <= set(payload["classes"])
    assert set(payload["report_only"]) == set(payload["classes"]["report_only"])
    # Every recorded answer is in the inputs, as asked.
    assert [a["work_id"] for a in payload["inputs"]["answers"]] == [uid(1), uid(2)]
    assert payload["inputs"]["answers"][0]["open_library"]["record"]["editions"] == ["Cradle, Volume 3"]
    assert payload["inputs"]["corrections"] == [["set", uid(3), SERIES, "2", False]]


def _edited(change) -> str:
    payload = json.loads(sb.serialize_report(_sample_plan(), generated_at="t", database="d"))
    change(payload)
    return json.dumps(payload)


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p["inputs"]["answers"][0]["hardcover"]["series_links"][0].update(position=3),
        lambda p: p["inputs"]["answers"][0]["open_library"]["record"].update(editions=[]),
        lambda p: p["inputs"]["answers"][0].update(title="Unsouled"),
        lambda p: p["inputs"]["corrections"][0].__setitem__(3, "5"),
        lambda p: p["inputs"].update(scope=sb.CORRECTIONS_ONLY),
        lambda p: p["operations"].pop(),
        lambda p: p["operations"][0].__setitem__(1, uid(9)),
        lambda p: p.update(tool="narrator-repair-193-236"),
        lambda p: p.update(format_version=1),
        lambda p: p["inputs"]["answers"][0]["hardcover"].update(status="found?"),
        lambda p: p["inputs"]["answers"][0]["hardcover"].update(series_links=None),
    ],
    ids=[
        "an_answers_position",
        "open_librarys_editions",
        "the_title_asked",
        "a_corrections_place",
        "the_scope",
        "an_operation_removed",
        "an_operations_row",
        "another_tools_report",
        "another_version",
        "an_unknown_status",
        "a_found_record_without_links",
    ],
)
def test_a_report_that_is_not_this_tools_or_was_altered_is_refused(edit):
    with pytest.raises(ReportError):
        sb.parse_report(_edited(edit))


def test_a_report_only_section_edited_does_not_change_what_an_apply_consumes():
    """The bytes are pinned by --expect-report-sha256; the plan hash covers what is executed."""
    text = _edited(lambda p: p["report_only"]["not_asked"].append(uid(5)))
    assert list(sb.parse_report(text).operations) == _sample_plan().operations()


def test_the_report_holds_catalog_data_only():
    """Whatever a scout returns beside its series links (a description, a cover, anything a
    later scout adds) stays out of the recorded answers."""
    noisy = {**raw(*CRADLE, 1), "description": "x" * 50, "reader_note": "private", "nested": {"a": 1}}
    kept = sb._recorded_links([noisy, "not a link"])
    assert kept == [raw(*CRADLE, 1)]
    record = sb._recorded_open_library(
        {"work_key": "/works/OL1W", "work": [{"name": "Cradle", "position": "1", "x": 1}], "editions": ["a", 5], "y": 2}
    )
    assert record == {"work_key": "/works/OL1W", "work": [{"name": "Cradle", "position": "1"}], "editions": ["a"]}


# --- the statements and the gate (compiled for Postgres; executed in CI) ----------------------------------


def _sql(statement) -> str:
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


@pytest.mark.parametrize("name", ["works", "authors", "series", "links"])
def test_catalog_reads_name_their_columns(name):
    sql = _sql(sb.catalog_statements()[name])
    assert "*" not in sql
    # Nothing a plan does not need: no sometimes-filled column can decide anything (rule 7).
    for column in ("deep_enriched_at", "metadata_source", "description", "order_matters", "order_decided_by"):
        assert column not in sql


def test_the_catalog_reads_are_these():
    statements = sb.catalog_statements()
    assert _sql(statements["works"]) == "SELECT works.id, works.title FROM works"
    assert _sql(statements["authors"]) == (
        "SELECT work_contributors.work_id, authors.name FROM work_contributors JOIN authors "
        "ON authors.id = work_contributors.author_id WHERE work_contributors.role = %(role_1)s"
    )
    assert _sql(statements["series"]) == (
        "SELECT series.id, series.name, series.match_key, series.alias_keys, series.hardcover_series_id, "
        "series.created_at, series.alias_hardcover_ids, series.owner_named_at, series.not_a_series_at, "
        "series.merged_series_ids FROM series"
    )
    assert _sql(statements["links"]) == (
        "SELECT work_series.work_id, work_series.series_id, work_series.position, work_series.position_end, "
        "work_series.position_text, work_series.is_compilation, work_series.source, work_series.agreed_with "
        "FROM work_series"
    )
    assert _sql(sb.notes_statement()) == (
        "SELECT style_scout_records.work_id, style_scout_records.research_note FROM style_scout_records "
        "WHERE style_scout_records.work_id IS NOT NULL AND style_scout_records.research_note IS NOT NULL"
    )


def test_the_apply_locks_both_tables_against_writers_under_its_own_lock_class():
    assert str(sb.LOCK_TABLES) == "LOCK TABLE series, work_series IN SHARE ROW EXCLUSIVE MODE"
    assert "pg_try_advisory_xact_lock(:namespace, hashtext('series-links-backfill-apply'))" in str(sb.TOOL_LOCK)
    assert sb.LOCK_NAMESPACE not in (72, 85, 163, 173, 203, 204, 236, service.SERIES_LOCK_NAMESPACE)


class _Session:
    """Answers the apply's gate statements; anything else is a write and is recorded."""

    def __init__(self, *, tool_lock: bool = True):
        self.tool_lock = tool_lock
        self.statements: list[str] = []

    def get_bind(self):
        return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        lock = self.tool_lock
        return type("Result", (), {"scalar": lambda self: lock})()


def _apply_with(monkeypatch, now: sb.Catalog, report: sb.Report, session=None):
    calls: list[tuple] = []
    monkeypatch.setattr(service, "tables_exist", lambda session: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda session: True)
    monkeypatch.setattr(sb, "load_catalog", lambda session: now)
    monkeypatch.setattr(
        service,
        "apply_planned_writes",
        lambda session, writes: calls.append(("writes", list(writes))) or service.WriteResult(),
    )
    for name in ("delete_link", "correct_link", "add_link"):
        monkeypatch.setattr(service, name, lambda *a, _name=name, **k: calls.append((_name, a[1:], k)) or 1)
    return sb.apply_report(session or _Session(), report), calls


def _reviewed_report() -> tuple[sb.Catalog, sb.Report]:
    works, series, inputs, reviewed = _reviewed()
    return catalog(works, series), sb.Report("t", "d", inputs, tuple(sorted(reviewed)))


def test_apply_takes_its_locks_before_it_plans_and_executes_the_reviewed_operations(monkeypatch):
    before, report = _reviewed_report()
    session = _Session()
    handed: list = []
    monkeypatch.setattr(
        service,
        "apply_planned_writes",
        lambda session, writes: (
            handed.extend(writes)
            or service.WriteResult(links_added=sum(len(operations) for _work, operations in writes))
        ),
    )
    monkeypatch.setattr(service, "tables_exist", lambda session: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda session: True)
    order: list[str] = []
    monkeypatch.setattr(sb, "load_catalog", lambda s: order.append("plan") or before)
    session.execute = lambda statement, params=None, _inner=session.execute: (
        order.append(str(statement)),
        _inner(statement, params),
    )[1]

    plan, counts = sb.apply_report(session, report)

    # A stalled operator connection must not hold the lock: an idle transaction is ended.
    assert str(sb.IDLE_TIMEOUT) == "SET LOCAL idle_in_transaction_session_timeout = '60s'"
    assert order == [str(merge_lock_timeout()), str(sb.IDLE_TIMEOUT), str(sb.TOOL_LOCK), str(sb.LOCK_TABLES), "plan"]
    assert counts["link"] == 2
    # Every work's operations reach the writer in ONE call (a few statements under the lock).
    assert [(str(work_id), len(operations)) for work_id, operations in handed] == [(uid(1), 1), (uid(2), 1)]
    assert [work_id for work_id, _ops in plan.writes] == [uid(1), uid(2)]


def merge_lock_timeout():
    from agentic_librarian.etl.merge_repair import LOCK_TIMEOUT

    return LOCK_TIMEOUT


def test_apply_refuses_when_the_plan_made_now_is_not_the_reviewed_one_and_writes_nothing(monkeypatch):
    from agentic_librarian.etl.merge_repair import DriftError

    before, report = _reviewed_report()
    drifted = sb.Catalog(before.works, before.series, {uid(1): (stored(SERIES, 1),)})

    with pytest.raises(DriftError) as refusal:
        _apply_with(monkeypatch, drifted, report)

    assert "in the report, no longer planned: ['link', '" + uid(1) in str(refusal.value)
    # And in the other direction: an operation the report never showed.
    fewer = sb.Report("t", "d", report.inputs, report.operations[:1])
    with pytest.raises(DriftError, match="now planned, not in the report"):
        _apply_with(monkeypatch, before, fewer)


def test_apply_refuses_when_a_write_did_not_do_exactly_what_was_planned(monkeypatch):
    from agentic_librarian.etl.merge_repair import RepairRefusedError

    before, report = _reviewed_report()
    monkeypatch.setattr(service, "tables_exist", lambda session: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda session: True)
    monkeypatch.setattr(sb, "load_catalog", lambda session: before)
    # The writer met a link another transaction stored first and kept that one.
    monkeypatch.setattr(
        service,
        "apply_planned_writes",
        lambda session, writes: service.WriteResult(links_added=1, links_lost_to_a_race=1),
    )
    with pytest.raises(RepairRefusedError, match="not the planned"):
        sb.apply_report(_Session(), report)


def test_apply_refuses_beside_another_apply_and_without_the_tables(monkeypatch):
    from agentic_librarian.etl.merge_repair import RepairRefusedError

    before, report = _reviewed_report()
    with pytest.raises(RepairRefusedError, match="another series links backfill apply is running"):
        _apply_with(monkeypatch, before, report, _Session(tool_lock=False))

    monkeypatch.setattr(service, "tables_exist", lambda session: False)
    monkeypatch.setattr(sb, "load_catalog", lambda session: pytest.fail("planned without the tables"))
    session = _Session()
    with pytest.raises(RepairRefusedError, match="e1f2a3b4c5d6"):
        sb.apply_report(session, report)
    assert str(sb.LOCK_TABLES) not in session.statements


def test_corrections_are_executed_through_the_writer_one_row_each(monkeypatch):
    works, series, links = _two_volumes()
    corrections = (
        sb.Correction(sb.SET, uid(1), SERIES, "2"),
        sb.Correction(sb.SET, uid(1), OTHER_SERIES, "1"),
        sb.Correction(sb.REMOVE, uid(2), SERIES),
    )
    inputs = sb.PlanInputs((), corrections, sb.CORRECTIONS_ONLY)
    now = catalog(works, series, links)
    reviewed = tuple(sb.plan_backfill(now, inputs).operations())

    (_plan, counts), calls = _apply_with(monkeypatch, now, sb.Report("t", "d", inputs, reviewed))

    assert counts == {**dict.fromkeys(sb.OPERATIONS, 0), "correct_link": 1, "add_operator_link": 1, "remove_link": 1}
    assert [call[0] for call in calls] == ["correct_link", "add_link", "delete_link"]
    corrected = calls[0][1]
    assert (corrected[0], corrected[1]) == (UUID(uid(1)), UUID(SERIES))
    assert (corrected[2].position, corrected[2].source, corrected[2].agreed_with) == (Decimal("2"), OPERATOR, None)
    assert calls[2][2] == {"work_id": UUID(uid(2)), "series_id": UUID(SERIES)}


def test_a_correction_that_changes_no_row_refuses(monkeypatch):
    from agentic_librarian.etl.merge_repair import RepairRefusedError

    works, series, links = _two_volumes()
    inputs = sb.PlanInputs((), (sb.Correction(sb.REMOVE, uid(2), SERIES),), sb.CORRECTIONS_ONLY)
    now = catalog(works, series, links)
    plan = sb.plan_backfill(now, inputs)
    monkeypatch.setattr(service, "delete_link", lambda *a, **k: 0)
    with pytest.raises(RepairRefusedError, match="changed 0 rows, not 1"):
        sb.execute_plan(_Session(), plan)


def test_a_plan_keeps_no_reference_to_the_catalog_it_was_made_from():
    """The apply plans from a fresh read; a plan that mutated its inputs would hide drift."""
    works, series, links = _two_volumes()
    before = catalog(works, series, links)
    snapshot = replace(before)
    sb.plan_backfill(before, sb.PlanInputs((), (sb.Correction(sb.SET, uid(1), SERIES, "2"),), sb.CORRECTIONS_ONLY))
    assert before == snapshot
    assert before.links[uid(1)] == (stored(SERIES, 3),)
