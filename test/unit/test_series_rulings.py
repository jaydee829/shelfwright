"""GH #300: the owner's rulings on series, planned by the links backfill (ADR-110), without a
database or a network.

The rulings share the corrections file and its gate (`--corrections`, the dry run, the
reviewed report, the SHA-256-pinned apply). Each case here is one way a ruling could change
the wrong row, be undone by the next run, or be applied after the database moved under it.
The four kinds are the owner's own cases from the backfill's review, told here with invented
books:

1. a book whose sources did not agree, with no series row yet (`link`);
2. the owner's name for a series whose sources name it differently (`name`);
3. two rows that are one series (`merge`);
4. a row that is not a series for this catalog's purposes (`not_a_series`).

CI executes the dry-run -> apply round trip against Postgres in test_series_rulings_db.py."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid5

import pytest

from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.etl.merge_repair import PlanError, RepairRefusedError, ReportError
from agentic_librarian.series import service
from agentic_librarian.series.names import HARDCOVER, OPERATOR, TITLE_LABEL
from agentic_librarian.series.service import SeriesRow

WRITER, OTHER_WRITER = "Rhea Calloway", "Tomas Brandvold"
EARLY = datetime(2026, 1, 1, tzinfo=UTC)


def uid(n: int) -> str:
    return str(UUID(int=n))


def sid(n: int) -> str:
    """A stored series row's id (kept apart from the works' ids)."""
    return str(UUID(int=1000 + n))


def ruled_id(work_id: str, key: str, n: int = 0) -> str:
    """The id the plan gives the series row a `link` ruling creates."""
    return str(uuid5(sb._NEW_SERIES_NAMESPACE, f"ruling:{work_id}:{key}:{n}"))


def work(title: str, *authors: str) -> sb.WorkRow:
    return sb.WorkRow(title, tuple(sorted(authors or (WRITER,))))


def row(
    n: int,
    name: str,
    key: str,
    hardcover_id: int | None = None,
    *,
    aliases=(),
    alias_hc=(),
    owner_named=False,
    not_a_series=False,
) -> SeriesRow:
    return SeriesRow(
        UUID(sid(n)),
        name,
        key,
        tuple(aliases),
        hardcover_id,
        frozenset(),
        EARLY,
        tuple(alias_hc),
        owner_named,
        not_a_series,
    )


def stored(n: int, position, *, source=HARDCOVER, agreed_with=None, end=None) -> sb.LinkRow:
    place = None if position is None else Decimal(str(position))
    return sb.LinkRow(
        UUID(sid(n)),
        place,
        None if end is None else Decimal(str(end)),
        None if position is None else (f"{position}-{end}" if end is not None else str(position)),
        end is not None,
        source,
        agreed_with,
    )


def raw(series_id: int, name: str, position) -> dict:
    return {
        "series_id": series_id,
        "name": name,
        "position": position,
        "details": None if position is None else str(position),
        "compilation": False,
        "featured": False,
        "books_count": None,
        "primary_books_count": None,
        "is_completed": None,
    }


def found(*links: dict, author: str = WRITER, book_id: int = 9000) -> sb.HardcoverAnswer:
    return sb.HardcoverAnswer(
        sb.FOUND,
        asked_author=author,
        credits_asked=(author,),
        book_id=book_id,
        record_title="",
        series_links=tuple(links),
        asked_at="2026-12-25T12:00:00+00:00",
        contributors=(author,),
    )


def no_record(author: str = WRITER) -> sb.HardcoverAnswer:
    return sb.HardcoverAnswer(sb.NO_RECORD, credits_asked=(author,), asked_at="2026-12-25T12:00:00+00:00")


def no_series_at_open_library(author: str = WRITER) -> sb.OpenLibraryAnswer:
    return sb.OpenLibraryAnswer(
        sb.FOUND,
        asked_author=author,
        record={"work_key": "/works/OL1W", "work": [], "editions": []},
        subjects=("Fiction",),
        asked_at="2026-12-25T12:05:00+00:00",
    )


def answer(work_id: str, row_: sb.WorkRow, hardcover: sb.HardcoverAnswer, second=None) -> sb.Answer:
    return sb.Answer(work_id, row_.title, row_.authors, hardcover, second)


def link_ruling(work_id: str, hardcover: int | None, place: str, name: str) -> sb.Ruling:
    return sb.Ruling(sb.LINK_RULING, "-" if hardcover is None else f"hardcover:{hardcover}", work_id, place, name)


def name_ruling(ref: str, name: str) -> sb.Ruling:
    return sb.Ruling(sb.NAME_RULING, ref, name=name)


def merge_ruling(ref: str, into: str) -> sb.Ruling:
    return sb.Ruling(sb.MERGE_RULING, ref, into=into)


def not_a_series(ref: str) -> sb.Ruling:
    return sb.Ruling(sb.NOT_A_SERIES_RULING, ref)


def rulings_only(works, series=(), links=None, *rulings, corrections=()) -> sb.Plan:
    """A `--corrections-only` plan: no source is asked."""
    return sb.plan_backfill(
        sb.Catalog(works, tuple(series), links or {}),
        sb.PlanInputs((), tuple(corrections), sb.CORRECTIONS_ONLY, tuple(rulings)),
    )


def with_answers(works, answers: dict, series=(), links=None, rulings=(), corrections=()) -> sb.Plan:
    recorded = tuple(
        answer(work_id, works[work_id], *(given if isinstance(given, tuple) else (given,)))
        for work_id, given in answers.items()
    )
    return sb.plan_backfill(
        sb.Catalog(works, tuple(series), links or {}), sb.PlanInputs(recorded, tuple(corrections), sb.LINKS, rulings)
    )


def again(plan: sb.Plan) -> sb.Plan:
    """The same inputs planned against the catalog the plan leaves: what the next run sees."""
    return sb.plan_backfill(plan.after, plan.inputs)


def rows_after(plan: sb.Plan) -> dict[str, SeriesRow]:
    return {str(r.id): r for r in plan.after.series}


def kinds(plan: sb.Plan) -> list[str]:
    return [token[0] for token in plan.operations()]


def ops(plan: sb.Plan, name: str) -> list[tuple]:
    return [token for token in plan.operations() if token[0] == name]


def entries(plan: sb.Plan) -> list[str]:
    return [entry["operation"] for entry in plan.sections["rulings"]]


# --- reading the file ------------------------------------------------------------------------------


def test_the_operator_file_holds_rulings_beside_corrections_and_prints_each_line_back():
    content = f"""
    # Oath of Ash and Crown of Ash: the owner read both covers (2026-12-25)
    link {uid(1).upper()} hardcover:04521 1 Ember Vow Duet
    link {uid(2)} hardcover:4521 2   Ember   Vow Duet
    link {uid(3)} - 1-3 Tide Tales
    name hardcover:8800 The Glass Coast
    merge {sid(1)} into hardcover:7001
    MERGE hardcover:4199 INTO {sid(2).upper()}
    not_a_series hardcover:6100
    set {uid(4)} {sid(2)} 2
    remove {uid(5)} {sid(2)}
    """

    corrections, rulings = sb.parse_operator_file(content)

    assert corrections == (sb.Correction(sb.SET, uid(4), sid(2), "2"), sb.Correction(sb.REMOVE, uid(5), sid(2)))
    assert rulings == (
        sb.Ruling(sb.LINK_RULING, "hardcover:4521", uid(1), "1", "Ember Vow Duet"),
        sb.Ruling(sb.LINK_RULING, "hardcover:4521", uid(2), "2", "Ember Vow Duet"),
        sb.Ruling(sb.LINK_RULING, "-", uid(3), "1-3", "Tide Tales"),
        sb.Ruling(sb.NAME_RULING, "hardcover:8800", name="The Glass Coast"),
        sb.Ruling(sb.MERGE_RULING, sid(1), into="hardcover:7001"),
        sb.Ruling(sb.MERGE_RULING, "hardcover:4199", into=sid(2)),
        sb.Ruling(sb.NOT_A_SERIES_RULING, "hardcover:6100"),
    )
    assert [ruling.line() for ruling in rulings] == [
        f"link {uid(1)} hardcover:4521 1 Ember Vow Duet",
        f"link {uid(2)} hardcover:4521 2 Ember Vow Duet",
        f"link {uid(3)} - 1-3 Tide Tales",
        "name hardcover:8800 The Glass Coast",
        f"merge {sid(1)} into hardcover:7001",
        f"merge hardcover:4199 into {sid(2)}",
        "not_a_series hardcover:6100",
    ]
    # Every line it prints is a line it reads as the same ruling.
    assert sb.parse_operator_file("\n".join(r.line() for r in rulings))[1] == rulings


@pytest.mark.parametrize(
    "line",
    [
        f"link {uid(1)} 4521 1 Ember Vow Duet",  # a bare number could be a position: say hardcover:
        f"link {uid(1)} hardcover:x 1 Ember Vow Duet",
        f"link {uid(1)} hardcover:0 1 Ember Vow Duet",
        f"link {uid(1)} - 1",  # no name
        f"link {uid(1)} - two Ember Vow Duet",
        f"link {uid(1)} - 3-1 Ember Vow Duet",
        "link not-a-uuid - 1 Ember Vow Duet",
        "name hardcover:8800",
        f"name {sid(1)}",
        "name 8800 The Glass Coast",
        f"merge {sid(1)} {sid(2)}",
        f"merge {sid(1)} into",
        f"merge {sid(1)} onto {sid(2)}",
        f"merge {sid(1)} into {sid(1)}",
        "merge hardcover:4199 into hardcover:4199",
        "not_a_series",
        "not_a_series hardcover:6100 BookShots",
        f"rename {sid(1)} The Glass Coast",
        f"link {uid(1)} - 1 Ember Vow Duet\nlink {uid(1)} - 1 Ember Vow Duet",
    ],
)
def test_a_rulings_line_the_parser_does_not_read_refuses(line):
    with pytest.raises(PlanError):
        sb.parse_operator_file(line)


def test_the_corrections_reader_refuses_a_file_with_rulings_rather_than_drop_them():
    with pytest.raises(PlanError, match="ruling"):
        sb.parse_corrections_file("not_a_series hardcover:6100")


# --- 1. a book whose sources did not agree, and no series row exists yet --------------------------


def _ember_vow():
    return {uid(1): work("Oath of Ash (Ember Vow, #1)"), uid(2): work("Crown of Ash (Ember Vow, #2)")}


def test_a_link_ruling_creates_the_series_row_under_hardcovers_id_and_links_both_books():
    works = _ember_vow()
    rulings = (link_ruling(uid(1), 4521, "1", "Ember Vow Duet"), link_ruling(uid(2), 4521, "2", "Ember Vow Duet"))

    plan = rulings_only(works, (), None, *rulings)

    created = ruled_id(uid(1), "ember vow duet")
    assert plan.operations() == sorted(
        [
            ("create_ruled_series", created, "4521|ember vow duet|Ember Vow Duet"),
            (
                "add_operator_link",
                uid(1),
                created,
                "4521|ember vow duet|Ember Vow Duet",
                "1|-|1|single|operator|-",
                f"Oath of Ash (Ember Vow, #1)|{WRITER}",
            ),
            (
                "add_operator_link",
                uid(2),
                created,
                "4521|ember vow duet|Ember Vow Duet",
                "2|-|2|single|operator|-",
                f"Crown of Ash (Ember Vow, #2)|{WRITER}",
            ),
        ]
    )
    (new,) = plan.after.series
    # The owner's name, Hardcover's id: a later Hardcover answer for 4521 joins this row.
    assert (str(new.id), new.name, new.match_key, new.hardcover_series_id, new.owner_named, new.not_a_series) == (
        created,
        "Ember Vow Duet",
        "ember vow duet",
        4521,
        True,
        False,
    )
    assert plan.after.links == {
        uid(1): (sb.LinkRow(UUID(created), Decimal(1), None, "1", False, OPERATOR, None),),
        uid(2): (sb.LinkRow(UUID(created), Decimal(2), None, "2", False, OPERATOR, None),),
    }
    first, second = plan.sections["rulings"]
    assert first == {
        "line": f"link {uid(1)} hardcover:4521 1 Ember Vow Duet",
        "kind": "link",
        "work_id": uid(1),
        "title": "Oath of Ash (Ember Vow, #1)",
        "authors": [WRITER],
        "series_id": created,
        "series": "Ember Vow Duet",
        "hardcover_series_id": 4521,
        "name_in_file": "Ember Vow Duet",
        "new_series": True,
        "before": None,
        "after": sb.LinkRow(UUID(created), Decimal(1), None, "1", False, OPERATOR, None).to_json(),
        "via_merged_id": False,
        "operation": "add_operator_link",
    }
    assert (second["new_series"], second["operation"]) == (False, "add_operator_link")

    # The next run, with the same file: everything is in force and nothing is planned.
    later = again(plan)
    assert later.operations() == []
    assert entries(later) == ["already_in_force", "already_in_force"]


def test_a_later_dry_run_never_undoes_the_ruling_whatever_the_sources_now_say():
    """The vote left the books with nothing (`no_two_agree`): the label says "Ember Vow",
    Hardcover "Ember Vow Duet", Open Library neither. The owner ruled. Planned again with the
    same answers, and with answers in which Hardcover now wins outright, nothing changes:
    an operator's link outranks every source (`service.link_rank`)."""
    works = _ember_vow()
    hardcover = {
        uid(1): (found(raw(4521, "Ember Vow Duet", 1)), no_series_at_open_library()),
        uid(2): (found(raw(4521, "Ember Vow Duet", 3), book_id=9001), no_series_at_open_library()),
    }
    rulings = (link_ruling(uid(1), 4521, "1", "Ember Vow Duet"), link_ruling(uid(2), 4521, "2", "Ember Vow Duet"))

    plan = with_answers(works, hardcover, rulings=rulings)

    assert sorted(kinds(plan)) == ["add_operator_link", "add_operator_link", "create_ruled_series"]
    # Book 1 ("Ember Vow" #1 against "Ember Vow Duet" #1) now agrees by the kind-word rule and
    # needs no ruling; book 2 (#2 against #3) is still a dispute nobody settled.
    assert [entry["work_id"] for entry in plan.report_only["no_two_agree"]] == [uid(2)]
    assert again(plan).operations() == []

    # The titles have lost their labels since (ADR-129). The owner's link stands in for the label, so the
    # second book is disputed as before: Hardcover's #3 is shown, and never written over the owner's #2.
    bare = {uid(1): work("Oath of Ash"), uid(2): work("Crown of Ash")}
    after = sb.Catalog(bare, plan.after.series, plan.after.links)
    recorded = tuple(answer(w, bare[w], hardcover[w][0]) for w in bare)
    later = sb.plan_backfill(after, sb.PlanInputs(recorded, (), sb.LINKS, rulings))
    assert later.operations() == []
    (dispute,) = later.report_only["not_settled"]
    assert (dispute["work_id"], dispute["label"]["position"], dispute["hardcover"][0]["position"]) == (uid(2), "2", "3")
    assert later.report_only["stored_link_differs"] == []


def test_an_id_less_link_ruling_makes_a_row_the_authors_later_labels_join():
    """A web serial Hardcover does not know. The ruled row has no Hardcover id; the next book
    of the author whose title carries the label joins it by name (R2) instead of making a
    second row."""
    works = {uid(1): work("The Lantern Road"), uid(2): work("The Ferryman's Coin (Tide Tales, #3)")}

    plan = with_answers(
        works,
        {uid(1): no_record(), uid(2): no_record()},
        rulings=(link_ruling(uid(1), None, "2", "Tide Tales"),),
    )

    created = ruled_id(uid(1), "tide tales")
    assert sorted(kinds(plan)) == ["add_operator_link", "create_ruled_series", "link"]
    assert ops(plan, "link") == [("link", uid(2), created, "-|tide tales|Tide Tales", "3|-|3|single|title_label|-")]
    assert [(str(r.id), r.hardcover_series_id, r.owner_named) for r in plan.after.series] == [(created, None, True)]
    assert again(plan).operations() == []


def test_a_link_ruling_to_a_row_that_exists_links_to_it_and_corrects_a_link_the_work_has():
    works = {uid(1): work("Oath of Ash"), uid(2): work("Crown of Ash")}
    series = [row(1, "Ember Vow Duet", "ember vow duet", 4521)]
    links = {uid(2): (stored(1, 3),)}

    plan = rulings_only(
        works,
        series,
        links,
        link_ruling(uid(1), 4521, "1", "Ember Vow Duet"),
        link_ruling(uid(2), 4521, "2", "Ember Vow"),
    )

    assert kinds(plan) == ["add_operator_link", "correct_link"]
    assert ops(plan, "correct_link")[0][4:6] == ("3|-|3|single|hardcover|-", "2|-|2|single|operator|-")
    # The row's name is not changed by a link ruling (that is the name ruling's job); the
    # report shows both, so a mistyped id is visible.
    second = plan.sections["rulings"][1]
    assert (second["series"], second["name_in_file"], second["new_series"]) == ("Ember Vow Duet", "Ember Vow", False)
    assert rows_after(plan)[sid(1)].name == "Ember Vow Duet"


@pytest.mark.parametrize(
    ("ruling", "message"),
    [
        (link_ruling(uid(9), 4521, "1", "Ember Vow Duet"), "no such work"),
        (link_ruling(uid(3), 4521, "1", "Ember Vow Duet"), "no Author credit"),
        (link_ruling(uid(1), 4521, "999999", "Ember Vow Duet"), "out of range"),
        (link_ruling(uid(1), 4521, "1", "!!!"), "no letter or digit"),
        (link_ruling(uid(1), 6100, "1", "QuickReads"), "ruled not a series"),
    ],
)
def test_a_link_ruling_that_cannot_be_planned_refuses_the_whole_plan(ruling, message):
    works = {uid(1): work("Oath of Ash"), uid(3): sb.WorkRow("An Anthology", ())}
    series = [row(6, "QuickReads", "quickreads", 6100, not_a_series=True)]
    with pytest.raises(PlanError, match=message):
        rulings_only(works, series, None, ruling)


# --- 2. the owner's name for a series the sources name differently ----------------------------------


def _glass_coast():
    works = {uid(1): work("Salt and Silver (The Glass Coast, #1)"), uid(2): work("Iron and Ink (The Glass Coast, #2)")}
    series = [row(1, "A Tide of Lies", "tide of lies", 8800)]
    links = {uid(1): (stored(1, 1),)}
    return works, series, links


def test_a_name_ruling_gives_hardcovers_row_the_owners_name_and_keeps_hardcovers_as_an_alias():
    works, series, links = _glass_coast()

    plan = rulings_only(works, series, links, name_ruling("hardcover:8800", "The Glass Coast"))

    assert plan.operations() == [
        (
            "name_series",
            sid(1),
            "8800|tide of lies|A Tide of Lies|-|-|-|-|-",
            "8800|glass coast|The Glass Coast|tide of lies|-|-|owner_named|-",
        )
    ]
    named = rows_after(plan)[sid(1)]
    # Still Hardcover's series (its id), under the owner's name, answering to both names.
    assert (named.name, named.match_key, named.alias_keys, named.hardcover_series_id, named.owner_named) == (
        "The Glass Coast",
        "glass coast",
        ("tide of lies",),
        8800,
        True,
    )
    assert plan.after.links == links  # no link is touched
    assert plan.sections["rulings"] == [
        {
            "line": "name hardcover:8800 The Glass Coast",
            "kind": "name",
            "series_id": sid(1),
            "before": {"name": "A Tide of Lies", "match_key": "tide of lies", "alias_keys": [], "owner_named": False},
            "after": {
                "name": "The Glass Coast",
                "match_key": "glass coast",
                "alias_keys": ["tide of lies"],
                "owner_named": True,
            },
            "operation": "name_series",
        }
    ]
    assert entries(again(plan)) == ["already_in_force"] and again(plan).operations() == []


def test_after_a_name_ruling_hardcover_and_the_label_both_find_the_row_and_neither_renames_it():
    works, series, links = _glass_coast()
    plan = rulings_only(works, series, links, name_ruling("hardcover:8800", "The Glass Coast"))

    # The next full dry run: Hardcover still calls it "A Tide of Lies"; the second book is
    # one Hardcover does not know, so its label decides alone.
    later = sb.plan_backfill(
        plan.after,
        sb.PlanInputs(
            (
                answer(uid(1), works[uid(1)], found(raw(8800, "A Tide of Lies", 1))),
                answer(uid(2), works[uid(2)], no_record()),
            ),
            (),
            sb.LINKS,
            plan.inputs.rulings,
        ),
    )

    assert later.operations() == [
        ("link", uid(2), sid(1), "8800|glass coast|The Glass Coast", "2|-|2|single|title_label|-")
    ]
    assert rows_after(later)[sid(1)].name == "The Glass Coast"
    assert len(later.after.series) == 1


def test_when_no_row_exists_a_link_and_a_name_ruling_in_one_file_create_and_name_it():
    """Case 2 when nothing was stored: the row is created under Hardcover's id and name, then
    takes the owner's name, with Hardcover's as an alias. Kinds are planned in a fixed order
    (link, name, merge, not a series), whatever the order of the lines."""
    works = {uid(1): work("Salt and Silver (The Glass Coast, #1)")}
    rulings = (name_ruling("hardcover:8800", "The Glass Coast"), link_ruling(uid(1), 8800, "1", "A Tide of Lies"))

    plan = rulings_only(works, (), None, *rulings)

    created = ruled_id(uid(1), "tide of lies")
    assert sorted(kinds(plan)) == ["add_operator_link", "create_ruled_series", "name_series"]
    named = rows_after(plan)[created]
    assert (named.name, named.alias_keys, named.hardcover_series_id) == ("The Glass Coast", ("tide of lies",), 8800)
    assert again(plan).operations() == []


# --- 3. two rows that are one series ------------------------------------------------------------------


def _hollow_kings():
    """A label's own id-less row beside Hardcover's row of the duet."""
    works = {
        uid(1): work("Ashen Throne (Hollow Kings, #1)"),
        uid(2): work("Ashen Crown"),
        uid(3): work("Ashen Oath (Hollow Kings, #3)"),
        uid(4): work("A Different Book", OTHER_WRITER),
    }
    series = [
        row(1, "Hollow Kings", "hollow kings"),
        row(2, "Hollow Kings Duet", "hollow kings duet", 7001),
        row(3, "Lighthouse Keepers", "lighthouse keepers", 7300),
    ]
    links = {
        uid(1): (stored(1, 1, source=TITLE_LABEL),),
        uid(2): (stored(2, 2),),
        uid(3): (stored(1, 3, source=TITLE_LABEL), stored(2, 3)),
        uid(4): (stored(3, 1),),
    }
    return works, series, links


def test_a_merge_moves_every_link_keeps_one_where_both_agree_and_removes_the_merged_row():
    works, series, links = _hollow_kings()

    plan = rulings_only(works, series, links, merge_ruling(sid(1), sid(2)))

    assert plan.operations() == sorted(
        [
            ("merge_move_link", uid(1), sid(1), sid(2), "1|-|1|single|title_label|-"),
            ("merge_drop_link", uid(3), sid(1), sid(2), "3|-|3|single|title_label|-", "3|-|3|single|hardcover|-"),
            (
                "merge_series",
                sid(1),
                "-|hollow kings|Hollow Kings|-|-|-|-|-",
                sid(2),
                "7001|hollow kings duet|Hollow Kings Duet|-|-|-|-|-",
                f"7001|hollow kings duet|Hollow Kings Duet|hollow kings|-|{sid(1)}|-|-",
            ),
        ]
    )
    after = rows_after(plan)
    assert set(after) == {sid(2), sid(3)}  # the merged row is gone; nothing else is
    assert after[sid(2)].alias_keys == ("hollow kings",)
    assert after[sid(3)] == replace(series[2], author_keys=frozenset())
    assert plan.after.links == {
        uid(1): (replace(stored(1, 1, source=TITLE_LABEL), series_id=UUID(sid(2))),),
        uid(2): (stored(2, 2),),
        uid(3): (stored(2, 3),),
        uid(4): (stored(3, 1),),  # another author's series: untouched
    }
    (entry,) = plan.sections["rulings"]
    assert entry["operation"] == "merge_series"
    assert entry["merged"] == {
        "series_id": sid(1),
        "name": "Hollow Kings",
        "match_key": "hollow kings",
        "alias_keys": [],
        "hardcover_series_id": None,
        "alias_hardcover_ids": [],
    }
    assert entry["survivor_after"]["alias_keys"] == ["hollow kings"]
    assert [(e["work_id"], e["operation"]) for e in entry["links"]] == [(uid(1), "move"), (uid(3), "drop")]
    assert entry["links"][1]["merged_link"]["source"] == TITLE_LABEL
    assert entry["links"][1]["surviving_link"]["source"] == HARDCOVER


def test_after_a_merge_the_merged_rows_name_joins_the_survivor_and_no_row_comes_back():
    works, series, links = _hollow_kings()
    plan = rulings_only(works, series, links, merge_ruling(sid(1), sid(2)))
    works = {**works, uid(5): work("Ashen Ghosts (Hollow Kings, #4)")}

    later = sb.plan_backfill(
        sb.Catalog(works, plan.after.series, plan.after.links),
        sb.PlanInputs((answer(uid(5), works[uid(5)], no_record()),), (), sb.LINKS, ()),
    )

    # A label of the merged row's name now finds the survivor (its alias), not a new row.
    assert later.operations() == [
        ("link", uid(5), sid(2), "7001|hollow kings duet|Hollow Kings Duet", "4|-|4|single|title_label|-")
    ]


def test_a_merge_line_naming_a_row_by_its_id_is_in_force_once_the_row_is_gone():
    works, series, links = _hollow_kings()
    plan = rulings_only(works, series, links, merge_ruling(sid(1), sid(2)))

    assert again(plan).operations() == [] and entries(again(plan)) == ["merge_in_force"]


def test_two_hardcover_rows_of_one_series_merge_and_the_merged_id_finds_the_survivor_from_then_on():
    """Hardcover keeps two rows named "The Falcon Trilogy" (ids 4100 and 4199)."""
    works = {uid(1): work("The Falcon's Flight"), uid(2): work("The Falcon's Fall"), uid(3): work("The Falcon's End")}
    series = [row(1, "The Falcon Trilogy", "falcon", 4100), row(2, "The Falcon Trilogy", "falcon", 4199)]
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2),)}
    ruling = merge_ruling("hardcover:4199", "hardcover:4100")

    plan = rulings_only(works, series, links, ruling)

    assert kinds(plan) == ["merge_move_link", "merge_series"]
    survivor = rows_after(plan)[sid(1)]
    assert (survivor.hardcover_series_id, survivor.alias_hardcover_ids, survivor.alias_keys) == (4100, (4199,), ())
    # In force from then on (the merged row is named by its Hardcover id).
    assert again(plan).operations() == [] and entries(again(plan)) == ["merge_in_force"]

    # The next dry run: Hardcover files the third book under the merged id.
    later = sb.plan_backfill(
        plan.after,
        sb.PlanInputs(
            (answer(uid(3), works[uid(3)], found(raw(4199, "The Falcon Trilogy", 3), book_id=9003)),),
            (),
            sb.LINKS,
            (ruling,),
        ),
    )
    assert later.operations() == [
        ("link", uid(3), sid(1), "4100|falcon|The Falcon Trilogy", "3|-|3|single|hardcover|-")
    ]
    assert len(later.after.series) == 1


def test_three_rows_merge_into_one_and_a_survivor_without_an_id_takes_the_merged_rows():
    """ "Iron Star Saga", "Iron Star" and "Copper Moon" are one series stored three times; the
    owner keeps the label's id-less row "Iron Star" and folds both Hardcover rows into it."""
    works = {uid(n): work(f"Iron Star Book {n}") for n in (1, 2, 3)}
    series = [
        row(1, "Iron Star", "iron star"),
        row(2, "Iron Star Saga", "iron star", 5001, aliases=("iron star saga",)),
        row(3, "Copper Moon", "copper moon", 5003),
    ]
    links = {uid(1): (stored(1, 1, source=TITLE_LABEL),), uid(2): (stored(2, 2),), uid(3): (stored(3, 4),)}
    rulings = (merge_ruling("hardcover:5001", sid(1)), merge_ruling("hardcover:5003", sid(1)))

    plan = rulings_only(works, series, links, *rulings)

    survivor = rows_after(plan)[sid(1)]
    assert set(rows_after(plan)) == {sid(1)}
    # It had no Hardcover id: it takes the first merged row's as its own. Both stay recorded
    # as ids a merge brought in, so a line naming either reaches it through the merge.
    assert (survivor.hardcover_series_id, survivor.alias_hardcover_ids) == (5001, (5001, 5003))
    assert survivor.alias_keys == ("iron star saga", "copper moon")
    assert {link.series_id for links_ in plan.after.links.values() for link in links_} == {UUID(sid(1))}
    assert entries(again(plan)) == ["merge_in_force", "merge_in_force"]


def test_a_merged_link_that_outranks_the_survivors_replaces_it():
    works = {uid(1): work("Ashen Throne")}
    series = [row(1, "Hollow Kings", "hollow kings"), row(2, "Hollow Kings Duet", "hollow kings duet", 7001)]
    links = {uid(1): (stored(1, 1, source=OPERATOR), stored(2, 1))}

    plan = rulings_only(works, series, links, merge_ruling(sid(1), sid(2)))

    assert ops(plan, "merge_replace_link") == [
        ("merge_replace_link", uid(1), sid(1), sid(2), "1|-|1|single|operator|-", "1|-|1|single|hardcover|-")
    ]
    assert plan.after.links[uid(1)] == (replace(stored(1, 1, source=OPERATOR), series_id=UUID(sid(2))),)


def test_a_work_at_different_positions_of_the_two_rows_blocks_that_merge_and_nothing_of_it_is_planned():
    works, series, links = _hollow_kings()
    links = {**links, uid(3): (stored(1, 3, source=TITLE_LABEL), stored(2, 2))}
    rulings = (merge_ruling(sid(1), sid(2)), name_ruling(sid(3), "The Lighthouse Keepers"))

    plan = rulings_only(works, series, links, *rulings)

    # The other ruling in the file is planned; the merge is not, and is listed.
    assert kinds(plan) == ["name_series"]
    assert entries(plan) == ["name_series", "merge_blocked"]
    (blocked,) = plan.report_only["merges_blocked"]
    assert blocked["line"] == f"merge {sid(1)} into {sid(2)}"
    assert blocked["conflicts"] == [
        {
            "work_id": uid(3),
            "title": "Ashen Oath (Hollow Kings, #3)",
            "merged_link": stored(1, 3, source=TITLE_LABEL).to_json(),
            "surviving_link": stored(2, 2).to_json(),
        }
    ]
    assert "different positions" in blocked["reason"]
    assert set(rows_after(plan)) == {sid(1), sid(2), sid(3)}


@pytest.mark.parametrize(
    ("ruling", "message"),
    [
        (merge_ruling(sid(9), sid(2)), "no such series row"),
        (merge_ruling("hardcover:9999", sid(2)), "no series row holds Hardcover id 9999"),
        (merge_ruling(sid(2), "hardcover:7001"), "into itself"),
    ],
)
def test_a_merge_that_cannot_be_planned_refuses(ruling, message):
    works, series, links = _hollow_kings()
    with pytest.raises(PlanError, match=message):
        rulings_only(works, series, links, ruling)


def test_a_merge_with_a_row_ruled_not_a_series_is_blocked():
    works, series, links = _hollow_kings()
    series = [*series[:2], replace(series[2], not_a_series=True)]
    links = {key: value for key, value in links.items() if key != uid(4)}

    plan = rulings_only(works, series, links, merge_ruling(sid(3), sid(2)))

    assert plan.operations() == []
    assert "ruled not a series" in plan.report_only["merges_blocked"][0]["reason"]


# --- 4. a row that is not a series for this catalog ---------------------------------------------------


def _quickreads():
    works = {
        uid(1): work("A Short Thriller"),
        uid(2): work("Another Short Thriller (QuickReads, #4)"),
        uid(3): work("Night Harbour"),
    }
    series = [row(6, "QuickReads", "quickreads", 6100), row(7, "Harbour Nights", "harbour nights", 6200)]
    links = {uid(1): (stored(6, 12),), uid(2): (stored(6, 4, source=TITLE_LABEL),), uid(3): (stored(7, 1),)}
    return works, series, links


def test_not_a_series_removes_every_link_to_the_row_and_marks_it_and_nothing_else():
    works, series, links = _quickreads()

    plan = rulings_only(works, series, links, not_a_series("hardcover:6100"))

    assert plan.operations() == sorted(
        [
            ("unlink_not_a_series", uid(1), sid(6), "6100|quickreads|QuickReads", "12|-|12|single|hardcover|-"),
            ("unlink_not_a_series", uid(2), sid(6), "6100|quickreads|QuickReads", "4|-|4|single|title_label|-"),
            ("not_a_series", sid(6), "6100|quickreads|QuickReads|-|-|-|-|-"),
        ]
    )
    after = rows_after(plan)
    # The row stays, so its Hardcover id and names are still recognised.
    assert after[sid(6)].not_a_series is True and after[sid(6)].hardcover_series_id == 6100
    assert after[sid(7)] == replace(series[1], author_keys=frozenset())
    assert plan.after.links == {uid(3): (stored(7, 1),)}
    (entry,) = plan.sections["rulings"]
    # Every removed link in full: what an undo puts back.
    assert entry["links_removed"] == [
        {"work_id": uid(1), "title": "A Short Thriller", **stored(6, 12).to_json()},
        {"work_id": uid(2), "title": "Another Short Thriller (QuickReads, #4)", **stored(6, 4, source=TITLE_LABEL).to_json()},
    ]  # fmt: skip
    assert entries(again(plan)) == ["already_in_force"] and again(plan).operations() == []


def test_after_not_a_series_neither_hardcover_nor_a_label_brings_a_link_back_and_both_are_listed():
    works, series, links = _quickreads()
    plan = rulings_only(works, series, links, not_a_series(sid(6)))
    works = {**works, uid(4): work("A Third Short Thriller (QuickReads, #9)")}

    later = sb.plan_backfill(
        sb.Catalog(works, plan.after.series, plan.after.links),
        sb.PlanInputs(
            (
                answer(uid(1), works[uid(1)], found(raw(6100, "QuickReads", 12), raw(6300, "Detective Mara", 2))),
                answer(uid(2), works[uid(2)], no_record()),
                answer(uid(4), works[uid(4)], no_record()),
            ),
            (),
            sb.LINKS,
            plan.inputs.rulings,
        ),
    )

    # The dismissed row has a Hardcover id, so it holds back Hardcover's link by that id and
    # nothing by name (the review of PR #329): the book's other series is written, and the two
    # labels make one id-less "QuickReads" row of their own, which a dismissal of THAT row (by
    # its name) would hold back from then on.
    assert {(e["work_id"], e["series"]) for e in later.report_only["held_back_not_a_series"]} == {
        (uid(1), "QuickReads")
    }
    assert sorted((token[0], token[1]) for token in later.operations() if token[0] == "link") == [
        ("link", uid(1)),
        ("link", uid(2)),
        ("link", uid(4)),
    ]
    label_rows = [r for r in later.after.series if r.match_key == "quickreads" and not r.not_a_series]
    assert [(r.hardcover_series_id, r.not_a_series) for r in label_rows] == [(None, False)]
    # Dismissed by name, that row then holds the next label back.
    dismissed = sb.plan_backfill(
        later.after,
        sb.PlanInputs((), (), sb.CORRECTIONS_ONLY, (*plan.inputs.rulings, not_a_series(str(label_rows[0].id)))),
    )
    works = {**works, uid(5): work("A Fourth Short Thriller (QuickReads, #10)")}
    after = sb.plan_backfill(
        sb.Catalog(works, dismissed.after.series, dismissed.after.links),
        sb.PlanInputs((answer(uid(5), works[uid(5)], no_record()),), (), sb.LINKS, ()),
    )
    assert after.operations() == []
    assert [e["work_id"] for e in after.report_only["held_back_not_a_series"]] == [uid(5)]


def test_a_file_that_links_a_work_to_a_series_and_rules_it_not_a_series_refuses():
    works, series, links = _quickreads()
    with pytest.raises(PlanError, match="not a series"):
        rulings_only(
            works,
            series,
            links,
            not_a_series(sid(6)),
            corrections=(sb.Correction(sb.SET, uid(3), sid(6), "1"),),
        )
    with pytest.raises(PlanError, match="not a series"):
        rulings_only(works, series, links, link_ruling(uid(3), 6100, "1", "QuickReads"), not_a_series(sid(6)))


def test_a_correction_to_a_row_already_ruled_not_a_series_refuses():
    works, series, links = _quickreads()
    series = [replace(series[0], not_a_series=True), series[1]]
    links = {uid(3): links[uid(3)]}
    with pytest.raises(PlanError, match="ruled not a series"):
        rulings_only(works, series, links, corrections=(sb.Correction(sb.SET, uid(1), sid(6), "1"),))


# --- the report and the gate --------------------------------------------------------------------------


EVERY_KIND = (
    link_ruling(uid(6), 4521, "1", "Ember Vow Duet"),
    name_ruling("hardcover:7300", "The Lighthouse Keepers"),
    merge_ruling(sid(1), "hardcover:7001"),
    not_a_series("hardcover:6100"),
)


def _catalog_of_every_kind() -> sb.Catalog:
    works, series, links = _hollow_kings()
    works = {**works, uid(6): work("Oath of Ash (Ember Vow, #1)")}
    series = [*series, row(6, "QuickReads", "quickreads", 6100)]
    links = {**links, uid(2): (stored(2, 2), stored(6, 3))}
    return sb.Catalog(works, tuple(series), links)


def _every_kind() -> sb.Plan:
    return sb.plan_backfill(_catalog_of_every_kind(), sb.PlanInputs((), (), sb.CORRECTIONS_ONLY, EVERY_KIND))


def test_the_report_round_trips_with_the_rulings_and_its_hash_covers_them():
    plan = _every_kind()
    text = sb.serialize_report(plan, generated_at="2026-12-25T12:00:00+00:00", database="db:5432/x")
    payload = json.loads(text)

    report = sb.parse_report(text)

    assert report.inputs == plan.inputs
    assert list(report.operations) == plan.operations()
    assert payload["format_version"] == 2
    assert payload["inputs"]["rulings"] == [ruling.to_json() for ruling in plan.inputs.rulings]
    assert payload["summary"]["by_operation"] == {
        **dict.fromkeys(sb.OPERATIONS, 0),
        "create_ruled_series": 1,
        "add_operator_link": 1,
        "name_series": 1,
        "merge_move_link": 1,
        "merge_drop_link": 1,
        "merge_series": 1,
        "unlink_not_a_series": 1,
        "not_a_series": 1,
    }
    assert payload["summary"]["rulings"] == 4
    assert set(payload["report_only"]) == set(payload["classes"]["report_only"])
    assert [entry["kind"] for entry in payload["rulings"]] == ["link", "name", "merge", "not_a_series"]

    # A ruling edited after the report was written is refused, like an answer or a correction.
    edited = json.loads(text)
    edited["inputs"]["rulings"][1][4] = "The Lightkeepers"
    with pytest.raises(ReportError, match="hash"):
        sb.parse_report(json.dumps(edited))
    older = json.loads(text)
    older["format_version"] = 1
    with pytest.raises(ReportError, match="version"):
        sb.parse_report(json.dumps(older))


def _with_link(catalog: sb.Catalog, work_id: str, link: sb.LinkRow) -> sb.Catalog:
    return replace(catalog, links={**catalog.links, work_id: (*catalog.links.get(work_id, ()), link)})


def _renamed(catalog: sb.Catalog, n: int, name: str) -> sb.Catalog:
    return replace(catalog, series=tuple(replace(r, name=name) if str(r.id) == sid(n) else r for r in catalog.series))


@pytest.mark.parametrize(
    ("change", "gone", "added"),
    [
        (lambda c: _with_link(c, uid(6), stored(1, 5, source=TITLE_LABEL)), None, "merge_move_link"),
        (lambda c: _renamed(c, 2, "The Hollow Kings Duet"), "merge_series", "merge_series"),
        (lambda c: _renamed(c, 3, "Lighthouse Keepers (UK)"), "name_series", "name_series"),
        (lambda c: _with_link(c, uid(6), stored(6, 1)), None, "unlink_not_a_series"),
        (
            lambda c: replace(c, series=(*c.series, row(8, "Ember Vow Duet", "ember vow duet", 4521))),
            "create_ruled_series",
            None,
        ),
        (
            lambda c: replace(
                c,
                series=tuple(replace(r, merged_ids=(UUID(int=99),)) if str(r.id) == sid(2) else r for r in c.series),
            ),
            "merge_series",
            "merge_series",
        ),
    ],
    ids=[
        "a_link_to_the_merged_row_was_written",
        "the_survivor_was_renamed",
        "the_named_row_was_renamed",
        "a_link_to_the_ruled_out_row_was_written",
        "a_book_added_since_stored_the_ruled_series",
        "the_survivor_absorbed_another_row",
    ],
)
def test_anything_a_ruling_names_that_changed_after_the_review_changes_its_tokens(change, gone, added):
    """The apply re-plans from the database as it is and refuses unless the tokens are the
    reviewed ones in both directions (`apply_report`); so each change must change a token."""
    reviewed = set(_every_kind().operations())

    fresh = set(sb.plan_backfill(change(_catalog_of_every_kind()), _every_kind().inputs).operations())

    assert fresh != reviewed
    if gone:
        assert gone in {token[0] for token in reviewed - fresh}
    if added:
        assert added in {token[0] for token in fresh - reviewed}


class _Session:
    def get_bind(self):
        return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()

    def execute(self, statement, params=None):
        return type("Result", (), {"scalar": lambda self: True})()


def test_the_rulings_are_executed_through_the_writer_in_the_plans_order_one_row_each(monkeypatch):
    plan = _every_kind()
    calls: list[tuple] = []
    for name in (
        "delete_link",
        "correct_link",
        "add_link",
        "create_ruled_series",
        "rename_series",
        "repoint_link",
        "delete_series",
        "absorb_series",
        "mark_not_a_series",
    ):
        monkeypatch.setattr(service, name, lambda *a, _name=name, **k: calls.append((_name, a[1:], k)) or 1)

    counts = sb.execute_plan(_Session(), plan)

    assert [call[0] for call in calls] == [
        "create_ruled_series",
        "add_link",
        "rename_series",
        "repoint_link",  # Ashen Throne's label link moves to the duet's row
        "delete_link",  # Ashen Oath's label link is dropped: the duet's row holds the same place
        "delete_series",
        "absorb_series",
        "delete_link",  # the QuickReads link of Ashen Crown
        "mark_not_a_series",
    ]
    created = calls[0][1]
    assert (created[1], created[2], created[3]) == ("Ember Vow Duet", "ember vow duet", 4521)
    assert calls[2][2]["was"] == ("Lighthouse Keepers", "lighthouse keepers")
    assert calls[3][2] == {"work_id": UUID(uid(1)), "from_series": UUID(sid(1)), "to_series": UUID(sid(2))}
    assert calls[5][1] == (UUID(sid(1)),)
    assert calls[6][2] == {
        "was_hardcover_series_id": 7001,
        "hardcover_series_id": 7001,
        "alias_keys": ("hollow kings",),
        "alias_hardcover_ids": (),
        "merged_series_ids": (UUID(sid(1)),),
    }
    assert calls[8][1] == (UUID(sid(6)),)
    assert counts["merge_series"] == 1 and counts["not_a_series"] == 1


def test_a_ruling_statement_that_changes_no_row_refuses(monkeypatch):
    plan = rulings_only(*_quickreads(), not_a_series(sid(6)))
    monkeypatch.setattr(service, "delete_link", lambda *a, **k: 1)
    monkeypatch.setattr(service, "mark_not_a_series", lambda *a, **k: 0)
    with pytest.raises(RepairRefusedError, match="changed 0 rows, not 1"):
        sb.execute_plan(_Session(), plan)


# --- an umbrella and its arc are never merged (the owner's review, 2026-12-25) ------------------------


def _ash_kingdom():
    """An umbrella series and one of its arcs, as Hardcover models them: "Ash Kingdom Saga"
    holds books 1 to 5, its arc "Ash Kingdom" books 1 to 3, under two Hardcover ids. Both keys
    fold to "ash kingdom"."""
    works = {uid(n): work(f"Ash Kingdom Book {n}") for n in range(1, 6)}
    series = [row(1, "Ash Kingdom Saga", "ash kingdom", 5001), row(2, "Ash Kingdom", "ash kingdom", 5002)]
    links = {uid(n): (stored(1, n), *((stored(2, n),) if n <= 3 else ())) for n in range(1, 6)}
    return works, series, links


def test_a_merge_of_two_hardcover_rows_that_share_a_book_is_blocked_as_an_umbrella_and_its_arc():
    works, series, links = _ash_kingdom()

    plan = rulings_only(works, series, links, merge_ruling("hardcover:5002", "hardcover:5001"))

    assert plan.operations() == []
    (blocked,) = plan.report_only["merges_blocked"]
    assert "umbrella" in blocked["reason"]
    assert set(rows_after(plan)) == {sid(1), sid(2)}


# --- undoing a dismissal ------------------------------------------------------------------------------


def test_restore_undoes_not_a_series_and_the_next_dry_run_plans_the_sources_links_again():
    works, series, links = _quickreads()
    dismissed = rulings_only(works, series, links, not_a_series(sid(6)))

    restored = sb.plan_backfill(
        dismissed.after, sb.PlanInputs((), (), sb.CORRECTIONS_ONLY, (sb.Ruling(sb.RESTORE_RULING, sid(6)),))
    )

    assert restored.operations() == [("restore_series", sid(6), "6100|quickreads|QuickReads|-|-|-|-|not_a_series")]
    assert rows_after(restored)[sid(6)].not_a_series is False
    # The removed links are not put back by the ruling; Hardcover's answer plans them again.
    later = sb.plan_backfill(
        restored.after,
        sb.PlanInputs((answer(uid(1), works[uid(1)], found(raw(6100, "QuickReads", 12))),), (), sb.LINKS, ()),
    )
    assert later.operations() == [("link", uid(1), sid(6), "6100|quickreads|QuickReads", "12|-|12|single|hardcover|-")]
    assert entries(again(restored)) == ["already_in_force"]


def test_restore_and_not_a_series_of_one_row_in_one_file_refuse():
    works, series, links = _quickreads()
    with pytest.raises(PlanError, match="restores"):
        rulings_only(works, series, links, not_a_series(sid(6)), sb.Ruling(sb.RESTORE_RULING, "hardcover:6100"))


def test_restore_is_read_from_the_file():
    assert sb.parse_operator_file("restore hardcover:6100")[1] == (sb.Ruling(sb.RESTORE_RULING, "hardcover:6100"),)


# --- report-only lists for the owner's rulings (nothing is planned from them) ----------------------------


def _candidates_catalog():
    works = {
        uid(1): work("The Fallen Gate"),
        uid(2): work("The Fallen Crown"),
        uid(3): work("Sinners (Sinners, #1)"),
        uid(4): work("Saints"),
        uid(5): work("The Shadow Road", OTHER_WRITER),
        uid(6): work("Night Shadow"),
        uid(7): work("Bright Duet One"),
        uid(8): work("Bright Two"),
    }
    series = [
        row(1, "The Fallen", "fallen", 3101),
        row(2, "The Fallen", "fallen", 3102),
        row(3, "Sinners", "sinners"),
        row(4, "Sinners Duet", "sinners duet", 3200),
        row(5, "The Shadow Series", "shadow", 3300),
        row(6, "The Shadow", "shadow"),
        row(7, "Bright Duet", "bright duet", 3401),
        row(8, "Bright", "bright", 3402),
    ]
    links = {
        uid(1): (stored(1, 1),),
        uid(2): (stored(2, 3),),
        uid(3): (stored(3, 1, source=TITLE_LABEL),),
        uid(4): (stored(4, 2),),
        uid(5): (stored(5, 1),),
        uid(6): (stored(6, 1, source=TITLE_LABEL),),
        uid(7): (stored(7, 1),),
        uid(8): (stored(8, 2),),
    }
    return works, series, links


def test_rows_that_look_like_one_series_are_listed_for_the_owner_and_nothing_is_planned():
    works, series, links = _candidates_catalog()
    ash_works, ash_series, ash_links = _ash_kingdom()

    plan = rulings_only(works, series, links)
    umbrella = rulings_only(ash_works, ash_series, ash_links)

    assert plan.operations() == []
    found_pairs = {
        (entry["rule"], tuple(sorted(r["name"] for r in entry["rows"])))
        for entry in plan.report_only["merge_candidates"]
    }
    assert found_pairs == {
        ("same_name", ("The Fallen", "The Fallen")),  # one author, two Hardcover ids, no book in common
        ("name_with_kind_word", ("Sinners", "Sinners Duet")),  # a label's own row beside Hardcover's
    }
    # Each pair carries the line that would merge it, ready for the file.
    assert {entry["ruling"] for entry in plan.report_only["merge_candidates"]} == {
        "merge hardcover:3102 into hardcover:3101",  # a tie in works: the lower row id stays
        f"merge {sid(3)} into hardcover:3200",  # the row Hardcover does not know goes into its row
    }
    fallen = next(e for e in plan.report_only["merge_candidates"] if e["rule"] == "same_name")
    assert fallen["rows"][0] == {
        "series_id": sid(1),
        "name": "The Fallen",
        "hardcover_series_id": 3101,
        "authors": [WRITER],
        "works": 1,
        "shares_works_with": [],
    }
    # Not listed: "The Shadow" and "The Shadow Series" are two authors' series; "Bright" and
    # "Bright Duet" are two Hardcover rows (the kind-word rule is for a row Hardcover does not
    # know); and an umbrella beside its arc shares books under two Hardcover ids.
    assert umbrella.report_only["merge_candidates"] == []


def test_rows_that_may_not_be_series_are_listed_in_groups_for_the_owner_and_nothing_is_planned():
    works = {
        uid(1): work("A Short Thriller"),
        uid(2): work("Another Short Thriller"),
        uid(3): work("Cold Harbour"),
        uid(4): work("Warm Harbour"),
        uid(5): work("Lost Harbour"),
        uid(6): work("Some Book"),
    }
    series = [
        row(1, "QuickReads", "quickreads", 6100),
        row(2, "Harbour Mysteries", "harbour mysteries", 6200),
        row(3, "Harbour Mysteries (Chronological)", "harbour mysteries chronological", 6201),
        row(4, "Reading Order of Nothing", "reading order of nothing", 6300),
        row(5, "An Emptied Row", "an emptied row"),
        row(6, "Mixed Places", "mixed places", 6400),
    ]
    links = {
        uid(1): (stored(1, None), stored(6, 1)),
        uid(2): (stored(1, None), stored(6, None)),
        uid(3): (stored(2, 1), stored(3, 2)),
        uid(4): (stored(2, 2), stored(3, 1)),
        uid(5): (stored(2, 3),),
        uid(6): (stored(4, 1),),
    }

    plan = rulings_only(works, series, links)

    assert plan.operations() == []
    listed = {(entry["series"], entry["reason"]) for entry in plan.report_only["dismissal_candidates"]}
    assert listed == {
        ("QuickReads", "no_position"),
        ("Harbour Mysteries (Chronological)", "alternate_order"),
        ("An Emptied Row", "no_work"),
    }
    chronological = next(e for e in plan.report_only["dismissal_candidates"] if e["reason"] == "alternate_order")
    assert (chronological["other_series"], chronological["shared_works"], chronological["works"]) == (
        "Harbour Mysteries",
        2,
        2,
    )
    assert chronological["shares_works_with"] == [{"series_id": sid(2), "name": "Harbour Mysteries", "shared_works": 2}]
    assert chronological["authors"] == [WRITER]
    # Each entry carries the line that would dismiss it, ready for the file.
    assert {e["series"]: e["ruling"] for e in plan.report_only["dismissal_candidates"]} == {
        "QuickReads": "not_a_series hardcover:6100",
        "Harbour Mysteries (Chronological)": "not_a_series hardcover:6201",
        "An Emptied Row": f"not_a_series {sid(5)}",
    }
    # A dismissed row is not listed again.
    dismissed = rulings_only(works, series, links, not_a_series(sid(1)))
    assert "QuickReads" not in {e["series"] for e in dismissed.report_only["dismissal_candidates"]}


def test_a_link_ruling_stands_in_for_the_works_own_label_so_no_second_row_is_made():
    """The owner ruled "Ember Vow Duet" for a book labelled "(Ember Vow, #1)". If Hardcover
    later has no record of it, the label alone would be planned as a row of its own beside
    the ruled one. The ruling is the owner's word on that book's label: it is held back."""
    works = _ember_vow()
    rulings = (link_ruling(uid(1), 4521, "1", "Ember Vow Duet"), link_ruling(uid(2), 4521, "2", "Ember Vow Duet"))
    applied = rulings_only(works, (), None, *rulings)

    later = sb.plan_backfill(
        applied.after,
        sb.PlanInputs(tuple(answer(w, works[w], no_record()) for w in works), (), sb.LINKS, rulings),
    )

    assert later.operations() == []
    assert len(later.after.series) == 1
    assert {e["work_id"] for e in later.report_only["suppressed_by_correction"]} == {uid(1), uid(2)}


# --- the narrow kind-word rule, through the backfill: no row is renamed or joined by it ------------------


def test_a_label_differing_from_hardcover_by_a_kind_word_stores_hardcovers_link_and_joins_no_rows():
    """Two existing rows of one author ("Sinners", a label's own; "Sinners Duet", Hardcover's)
    and another author's "Sinners". A new book labelled "(Sinners, #3)" that Hardcover files
    under "Sinners Duet" #3: no dispute, Hardcover's link only; the rows stay as they were
    (merging them is the owner's ruling, and the pair stays listed for it)."""
    works = {
        uid(1): work("First Sin (Sinners, #1)"),
        uid(2): work("Second Sin"),
        uid(3): work("Third Sin (Sinners, #3)"),
        uid(4): work("A Stranger's Sins (Sinners, #1)", OTHER_WRITER),
    }
    series = [
        row(1, "Sinners", "sinners"),
        row(2, "Sinners Duet", "sinners duet", 3200),
        row(3, "Sinners", "sinners"),
    ]
    links = {
        uid(1): (stored(1, 1, source=TITLE_LABEL),),
        uid(2): (stored(2, 2),),
        uid(4): (stored(3, 1, source=TITLE_LABEL),),
    }

    plan = with_answers(works, {uid(3): found(raw(3200, "Sinners Duet", 3))}, series, links)

    assert plan.operations() == [("link", uid(3), sid(2), "3200|sinners duet|Sinners Duet", "3|-|3|single|hardcover|-")]
    assert plan.sections["disputes"] == []
    assert {str(r.id): (r.name, r.match_key, r.alias_keys) for r in plan.after.series} == {
        sid(1): ("Sinners", "sinners", ()),
        sid(2): ("Sinners Duet", "sinners duet", ()),
        sid(3): ("Sinners", "sinners", ()),
    }
    # The other author's row is never offered with this author's.
    assert [entry["ruling"] for entry in plan.report_only["merge_candidates"]] == [
        f"merge {sid(1)} into hardcover:3200"
    ]


# --- the independent review of PR #329 --------------------------------------------------------------------


def test_what_the_report_says_of_a_link_is_what_the_apply_writes_beside_a_dismissed_row():
    """Item 1, the reviewer's shape: Hardcover's "The Condor Trilogy" (100) dismissed, the
    author's live "Condor" (300) holding book 1, and book 3 known only by its label. The
    report must not list the label as held back while the plan links it, and the backfill
    decides as the live path does (a dismissed Hardcover row never blocks by name)."""
    works = {uid(1): work("Six Days (Condor, #1)"), uid(3): work("Last Days (Condor, #3)")}
    series = [row(1, "The Condor Trilogy", "condor", 100, not_a_series=True), row(2, "Condor", "condor", 300)]
    links = {uid(1): (stored(2, 1),)}

    plan = with_answers(works, {uid(3): no_record()}, series, links)

    assert plan.operations() == [("link", uid(3), sid(2), "300|condor|Condor", "3|-|3|single|title_label|-")]
    assert plan.report_only["held_back_not_a_series"] == []
    (entry,) = plan.sections["works_linked"]
    assert [link["operation"] for link in entry["links"]] == ["link"]


def test_a_link_ruling_then_a_merge_of_its_row_plans_in_a_full_links_run_and_stays_in_force():
    """Item 2: `link` to Hardcover 500, then `merge hardcover:500 into <id-less row>`, with
    recorded answers. The first version crashed here (KeyError), after every source had been
    asked."""
    works = {uid(1): work("Book (Glass, #1)"), uid(2): work("Other (Glassy, #2)")}
    series = [row(1, "Glass Saga", "glass", 500), row(2, "Glassy", "glassy")]
    links = {uid(2): (stored(2, 2, source=TITLE_LABEL),)}
    rulings = (link_ruling(uid(1), 500, "1", "Glass Saga"), merge_ruling("hardcover:500", sid(2)))

    plan = with_answers(works, {uid(1): no_record()}, series, links, rulings=rulings)

    assert sorted(kinds(plan)) == ["add_operator_link", "merge_move_link", "merge_series"]
    survivor = rows_after(plan)[sid(2)]
    assert (survivor.hardcover_series_id, survivor.merged_ids) == (500, (UUID(sid(1)),))
    assert again(plan).operations() == []
    # The label "Glass" is the ruled series but for a kind word: it stands in, after the merge too.
    assert {e["work_id"] for e in again(plan).report_only["suppressed_by_correction"]} == {uid(1)}


def test_the_files_early_check_plans_every_line_as_the_full_run_will():
    """Item 2: the check made before any source is asked is the full run's own planning of
    the corrections and rulings, in the run's scope."""
    works = {uid(1): work("Book (Glass, #1)")}
    catalog = sb.Catalog(works, (row(1, "Glass Saga", "glass", 500),), {})
    sb.check_operator_file(catalog, (), (link_ruling(uid(1), 500, "1", "Glass Saga"),), sb.LINKS)
    with pytest.raises(PlanError, match="no series row holds Hardcover id 9"):
        sb.check_operator_file(catalog, (), (name_ruling("hardcover:9", "X"),), sb.LINKS)


def test_a_dismissal_never_blocks_an_operators_link_ruling_to_another_row():
    """Item 3: after "The Condor Trilogy" (100) is dismissed, a `link` to Hardcover's new
    "Condor Saga" (555) for another author's book is planned; a `link` to row 100 itself is
    refused."""
    works = {uid(1): work("Some Book", OTHER_WRITER)}
    dismissed = row(1, "The Condor Trilogy", "condor", 100, not_a_series=True)

    plan = rulings_only(works, [dismissed], None, link_ruling(uid(1), 555, "1", "Condor Saga"))

    assert sorted(kinds(plan)) == ["add_operator_link", "create_ruled_series"]
    with pytest.raises(PlanError, match="ruled not a series"):
        rulings_only(works, [dismissed], None, link_ruling(uid(1), 100, "1", "The Condor Trilogy"))


def test_each_dismissal_says_what_it_will_hold_back_and_which_rows_share_its_name():
    works = {uid(1): work("A Short Thriller"), uid(2): work("Night Harbour")}
    series = [
        row(1, "The Condor Trilogy", "condor", 100),
        row(2, "Condor", "condor", 300),
        row(3, "In a Nutshell", "in a nutshell"),
        row(4, "Nutshell", "nutshell", 400),
    ]
    links = {uid(1): (stored(1, 1), stored(3, None)), uid(2): (stored(2, 1),)}

    plan = rulings_only(works, series, links, not_a_series("hardcover:100"), not_a_series(sid(3)))

    first, second = plan.sections["rulings"]
    assert [r["name"] for r in first["related_rows"]] == ["Condor"]
    assert first["holds_back"] == (
        "From now on a link carrying Hardcover series id 100 is held back; nothing is held back by name."
    )
    assert second["related_rows"] == []
    assert second["holds_back"] == (
        "From now on a link named 'In a Nutshell' (case and spacing ignored), from any author's book, is held "
        "back, unless it would join a live row of that name of the book's author (for a Hardcover link, a row "
        "without a Hardcover id of its own)."
    )


def test_a_name_or_dismissal_line_through_a_merged_hardcover_id_is_superseded_not_moved():
    """Item 4: `name hardcover:8800` was applied, then 8800 was merged into 9000. The
    standing `name` line must not rename the survivor; a `not_a_series hardcover:10` written
    after `merge hardcover:10 into hardcover:20` must not dismiss row 20."""
    works = {uid(1): work("A1"), uid(2): work("B1")}
    series = [row(1, "A Tide of Lies", "tide of lies", 8800), row(2, "Tide", "tide", 9000)]
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2),)}
    named = rulings_only(works, series, links, name_ruling("hardcover:8800", "The Glass Coast"))
    merged = sb.plan_backfill(
        named.after,
        sb.PlanInputs(
            (),
            (),
            sb.CORRECTIONS_ONLY,
            (name_ruling("hardcover:8800", "The Glass Coast"), merge_ruling("hardcover:8800", "hardcover:9000")),
        ),
    )
    later = again(merged)

    assert later.operations() == []
    assert rows_after(later)[sid(2)].name == "Tide"
    assert [e["operation"] for e in later.sections["rulings"]] == ["superseded_by_merge", "merge_in_force"]

    dismissed = sb.plan_backfill(
        merged.after,
        sb.PlanInputs(
            (), (), sb.CORRECTIONS_ONLY, (not_a_series("hardcover:8800"), restore_ruling("hardcover:8800"))[:1]
        ),
    )
    assert dismissed.operations() == [] and entries(dismissed) == ["superseded_by_merge"]


def restore_ruling(ref: str) -> sb.Ruling:
    return sb.Ruling(sb.RESTORE_RULING, ref)


def test_a_link_through_a_merged_hardcover_id_goes_to_the_survivor_and_the_report_says_so():
    works = {uid(1): work("A1"), uid(2): work("B1"), uid(3): work("C1")}
    series = [row(2, "Tide", "tide", 9000, alias_hc=(8800,))]
    links = {uid(2): (stored(2, 2),)}

    plan = rulings_only(works, series, links, link_ruling(uid(3), 8800, "3", "A Tide of Lies"))

    (entry,) = plan.sections["rulings"]
    assert (entry["series_id"], entry["via_merged_id"]) == (sid(2), True)
    assert "merged" in entry["note"]


@pytest.mark.parametrize(
    "rulings",
    [
        (merge_ruling("hardcover:10", "hardcover:20"), merge_ruling("hardcover:20", "hardcover:10")),
        (merge_ruling("hardcover:10", "hardcover:20"), merge_ruling(sid(2), "hardcover:10")),
    ],
)
def test_merges_that_contradict_each_other_refuse_the_file(rulings):
    works = {uid(1): work("A1"), uid(2): work("B1")}
    series = [row(1, "Fallen", "fallen", 10), row(2, "The Fallen", "fallen", 20)]
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2),)}
    with pytest.raises(PlanError, match="merge"):
        rulings_only(works, series, links, *rulings)


def test_a_merge_line_naming_a_row_by_its_id_stays_in_force_after_the_merge():
    """Item 5: the line `merge_candidates` proposes for a row Hardcover does not know names it
    by its row id. Applied, then the same file passed again: in force, not a refusal."""
    works = {uid(1): work("A1"), uid(2): work("B1")}
    series = [row(1, "Sinners", "sinners"), row(2, "Sinners Duet", "sinners duet", 20)]
    links = {uid(1): (stored(1, 1, source=TITLE_LABEL),), uid(2): (stored(2, 2),)}
    (proposed,) = rulings_only(works, series, links).report_only["merge_candidates"]
    _corrections, rulings = sb.parse_operator_file(proposed["ruling"])

    applied = rulings_only(works, series, links, *rulings)
    later = again(applied)

    assert later.operations() == [] and entries(later) == ["merge_in_force"]
    assert rows_after(applied)[sid(2)].merged_ids == (UUID(sid(1)),)
    # A `set` naming the merged row by its id names the survivor, and says so; a `remove` of
    # the merged row is superseded (it said nothing about the survivor) and plans nothing.
    setting = sb.plan_backfill(
        applied.after, sb.PlanInputs((), (sb.Correction(sb.SET, uid(1), sid(1), "3"),), sb.CORRECTIONS_ONLY, rulings)
    )
    assert setting.operations()[0][:3] == ("correct_link", uid(1), sid(2))
    assert setting.sections["corrections"][0]["via_merged_row"] == sid(1)
    removal = sb.plan_backfill(
        applied.after, sb.PlanInputs((), (sb.Correction(sb.REMOVE, uid(1), sid(1)),), sb.CORRECTIONS_ONLY, rulings)
    )
    assert removal.operations() == []
    assert [(e["operation"], e["series_id"]) for e in removal.sections["corrections"]] == [
        ("superseded_by_merge", sid(2))
    ]
    assert removal.after.links[uid(1)] == applied.after.links[uid(1)]


def test_a_link_ruling_holds_back_only_the_label_of_its_own_series_and_names_it():
    """Item 6: a title labelled with two series; the owner ruled the first. The second is
    linked as always; only the first is held back, under its own name. A later run without
    the corrections file holds it back too: the stand-in is the owner's stored link."""
    works = {uid(1): work("Thing (Alpha, #2; Beta, #5)")}

    plan = with_answers(works, {uid(1): no_record()}, rulings=(link_ruling(uid(1), None, "2", "Alpha Duet"),))

    created = ruled_id(uid(1), "alpha duet")
    assert sorted(kinds(plan)) == ["add_operator_link", "create_ruled_series", "create_series", "link"]
    assert sorted(r.name for r in plan.after.series) == ["Alpha Duet", "Beta"]
    assert plan.report_only["suppressed_by_correction"] == [
        {
            "work_id": uid(1),
            "title": "Thing (Alpha, #2; Beta, #5)",
            "series_id": created,
            "series": "Alpha Duet",
            "label": "Alpha",
        }
    ]
    without_file = sb.plan_backfill(plan.after, replace(plan.inputs, rulings=()))
    assert without_file.operations() == []


def test_a_name_that_another_row_of_the_same_author_already_answers_to_refuses():
    """Item 8: two rows of one author with one key is what a merge is for."""
    works = {uid(1): work("A1"), uid(2): work("B1")}
    series = [row(1, "A Tide of Lies", "tide of lies", 8800), row(2, "Tide", "tide", 9000)]
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2),)}
    with pytest.raises(PlanError, match="merge"):
        rulings_only(works, series, links, name_ruling("hardcover:9000", "A Tide of Lies"))


# --- the second independent review of PR #329 ---------------------------------------------------------------


@pytest.mark.parametrize("the_foo_first", [True, False], ids=["the_foo_first", "foo_first"])
def test_the_report_and_the_plan_agree_on_a_held_back_name_whatever_the_order_of_hardcovers_series(the_foo_first):
    """A: a dismissed id-less "Foo"; Hardcover files the book under "The Foo" (556) and "Foo"
    (555), both of key "foo". The first version listed "Foo" as held back and, in one order,
    still created and linked a "Foo" row for 555. Held back in both orders, and the next run
    with the same file plans nothing."""
    works = {uid(1): work("Book One")}
    series = [row(1, "Foo", "foo", None, not_a_series=True)]
    listed = [raw(556, "The Foo", 1), raw(555, "Foo", 2)]
    if not the_foo_first:
        listed.reverse()

    plan = with_answers(works, {uid(1): found(*listed)}, series)

    (created,) = plan.sections["series_created"]
    assert (created["name"], created["hardcover_series_id"]) == ("The Foo", 556)
    assert plan.operations() == sorted(
        [
            ("create_series", created["series_id"], "556|foo|The Foo", "-"),
            ("link", uid(1), created["series_id"], "556|foo|The Foo", "1|-|1|single|hardcover|-"),
        ]
    )
    assert plan.report_only["held_back_not_a_series"] == [
        {"work_id": uid(1), "title": "Book One", "series_id": sid(1), "series": "Foo"}
    ]
    (linked,) = plan.sections["works_linked"]
    assert sorted(link["operation"] for link in linked["links"]) == ["link", "not_a_series"]
    assert {r.hardcover_series_id for r in plan.after.series} == {None, 556}
    assert again(plan).operations() == []
    assert again(plan).report_only["held_back_not_a_series"] == plan.report_only["held_back_not_a_series"]


def _merged_glass():
    """Hardcover's "Glass Saga" (500, row 1) merged into "Glassy" (600, row 2): the catalog
    after the merge line `merge hardcover:500 into hardcover:600` was applied."""
    works = {uid(1): work("Book"), uid(2): work("Other")}
    series = [row(1, "Glass Saga", "glass", 500), row(2, "Glassy", "glassy", 600)]
    merge = merge_ruling("hardcover:500", "hardcover:600")
    applied = rulings_only(works, series, {uid(2): (stored(2, 2),)}, merge)
    return applied.after, merge


@pytest.mark.parametrize(
    ("corrections", "rulings", "first", "second"),
    [
        (
            (sb.Correction(sb.SET, uid(1), sid(1), "1"), sb.Correction(sb.SET, uid(1), sid(2), "3")),
            (),
            f"set {uid(1)} {sid(1)} 1",
            f"set {uid(1)} {sid(2)} 3",
        ),
        (
            (sb.Correction(sb.SET, uid(1), sid(1), "1"), sb.Correction(sb.REMOVE, uid(1), sid(2))),
            (),
            f"set {uid(1)} {sid(1)} 1",
            f"remove {uid(1)} {sid(2)}",
        ),
        (
            (),
            (link_ruling(uid(1), 500, "1", "Glass Saga"), link_ruling(uid(1), 600, "2", "Glassy")),
            f"link {uid(1)} hardcover:500 1 Glass Saga",
            f"link {uid(1)} hardcover:600 2 Glassy",
        ),
        (
            (sb.Correction(sb.SET, uid(1), sid(2), "2"),),
            (link_ruling(uid(1), 500, "1", "Glass Saga"),),
            f"set {uid(1)} {sid(2)} 2",
            f"link {uid(1)} hardcover:500 1 Glass Saga",
        ),
    ],
    ids=["two_sets", "set_and_remove", "two_links", "set_and_link"],
)
def test_two_lines_for_one_work_that_reach_one_row_through_a_merge_refuse_the_file(corrections, rulings, first, second):
    """B: after a merge, a standing line naming the merged row and a new line naming the
    survivor, for the same work, are two words on one link. Accepted, they planned opposite
    operations on every run (add then remove; correct to 1 then to 3) and never settled."""
    catalog, merge = _merged_glass()

    with pytest.raises(PlanError) as refused:
        sb.plan_backfill(catalog, sb.PlanInputs((), corrections, sb.CORRECTIONS_ONLY, (merge, *rulings)))

    message = str(refused.value)
    assert first in message and second in message and sid(2) in message
    # The early check refuses the same file before any source is asked.
    with pytest.raises(PlanError, match="more than one line"):
        sb.check_operator_file(catalog, corrections, (merge, *rulings), sb.LINKS)


def test_two_lines_that_meet_on_one_row_once_the_files_own_merge_is_planned_refuse_the_file():
    """B, before the merge is applied: the two `link` lines name two rows, and the same file
    merges one into the other. The next run would refuse; this one does, before anything."""
    works = {uid(1): work("Book"), uid(2): work("Other"), uid(3): work("Third")}
    series = [row(1, "Glass Saga", "glass"), row(2, "Glassy", "glassy", 600)]
    links = {uid(2): (stored(2, 2),), uid(3): (stored(1, 3, source=TITLE_LABEL),)}
    rulings = (
        link_ruling(uid(1), None, "1", "Glass Saga"),
        link_ruling(uid(1), 600, "1", "Glassy"),
        merge_ruling(sid(1), "hardcover:600"),
    )

    with pytest.raises(PlanError, match="more than one line"):
        rulings_only(works, series, links, *rulings)
    # Without the merge the two lines are about two rows, and the file is planned.
    assert sorted(kinds(rulings_only(works, series, links, *rulings[:2]))) == ["add_operator_link"] * 2


def test_a_line_through_a_merged_row_alone_settles_after_one_apply():
    """B's settled form: one line per link, through the merged row's id. One apply, then the
    same file plans nothing."""
    catalog, merge = _merged_glass()
    inputs = sb.PlanInputs((), (sb.Correction(sb.SET, uid(1), sid(1), "1"),), sb.CORRECTIONS_ONLY, (merge,))

    plan = sb.plan_backfill(catalog, inputs)

    assert kinds(plan) == ["add_operator_link"]
    assert plan.sections["corrections"][0]["via_merged_row"] == sid(1)
    assert plan.after.links[uid(1)] == (replace(stored(2, 1, source=OPERATOR), position_text="1"),)
    later = again(plan)
    assert later.operations() == []
    assert [e["operation"] for e in later.sections["corrections"]] == ["already_in_force"]


def _hollow():
    """Hardcover's "Hollow Kings Saga" (500, row 1) and a label's id-less "The Hollow Crown"
    (row 2) of the same author: one series stored twice."""
    works = {uid(1): work("A"), uid(2): work("B")}
    series = [row(1, "Hollow Kings Saga", "hollow kings", 500), row(2, "The Hollow Crown", "hollow crown")]
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2, source=TITLE_LABEL),)}
    return works, series, links


NAME_500 = name_ruling("hardcover:500", "The Hollow Kings")
MERGE_500 = merge_ruling("hardcover:500", sid(2))


def test_a_name_line_through_an_id_the_id_less_survivor_took_settles_in_one_apply():
    """C: `name hardcover:500` was applied, then 500's row is merged into the id-less row 2,
    which takes 500 as its own id. The first version decided "through a merge" by comparing
    500 with the survivor's own id, so the run after the merge renamed the survivor to the
    merged row's name and marked it owner-named. It must plan nothing, from then on."""
    works, series, links = _hollow()
    named = rulings_only(works, series, links, NAME_500)
    assert kinds(named) == ["name_series"]

    merged = sb.plan_backfill(named.after, sb.PlanInputs((), (), sb.CORRECTIONS_ONLY, (NAME_500, MERGE_500)))

    assert kinds(merged) == ["merge_move_link", "merge_series"]
    assert entries(merged) == ["already_in_force", "merge_series"]
    survivor = rows_after(merged)[sid(2)]
    assert (survivor.name, survivor.hardcover_series_id, survivor.owner_named) == ("The Hollow Crown", 500, False)
    # The id it took is recorded as one a merge brought in: what makes the line stable.
    assert (survivor.alias_hardcover_ids, survivor.merged_ids) == ((500,), (UUID(sid(1)),))
    assert survivor.alias_keys == ("hollow kings",)
    later = again(merged)
    assert later.operations() == []
    assert entries(later) == ["superseded_by_merge", "merge_in_force"]
    assert rows_after(later)[sid(2)] == survivor


def test_a_name_and_a_merge_written_together_settle_in_one_apply():
    """C, both lines new in one file: the name is planned on row 1 (kinds run name before
    merge), the merge folds it into row 2, and the same file then plans nothing."""
    works, series, links = _hollow()

    plan = rulings_only(works, series, links, NAME_500, MERGE_500)

    assert kinds(plan) == ["merge_move_link", "merge_series", "name_series"]
    assert rows_after(plan)[sid(2)].name == "The Hollow Crown"
    later = again(plan)
    assert later.operations() == [] and entries(later) == ["superseded_by_merge", "merge_in_force"]


@pytest.mark.parametrize(
    ("ruling", "planned"),
    [
        (not_a_series("hardcover:500"), ["merge_in_force", "superseded_by_merge"]),
        (restore_ruling("hardcover:500"), ["superseded_by_merge", "merge_in_force"]),  # restore runs first
    ],
)
def test_a_dismissal_or_restore_through_an_id_the_survivor_took_is_superseded(ruling, planned):
    works, series, links = _hollow()
    merged = rulings_only(works, series, links, MERGE_500)

    plan = sb.plan_backfill(merged.after, sb.PlanInputs((), (), sb.CORRECTIONS_ONLY, (MERGE_500, ruling)))

    assert plan.operations() == [] and entries(plan) == planned


def test_a_link_through_an_id_the_id_less_survivor_took_says_it_went_through_the_merge():
    works, series, links = _hollow()
    merged = rulings_only(works, series, links, MERGE_500)
    works = {**works, uid(3): work("C")}

    plan = sb.plan_backfill(
        sb.Catalog(works, merged.after.series, merged.after.links),
        sb.PlanInputs((), (), sb.CORRECTIONS_ONLY, (MERGE_500, link_ruling(uid(3), 500, "3", "Hollow Kings Saga"))),
    )

    link_entry = next(e for e in plan.sections["rulings"] if e["kind"] == sb.LINK_RULING)
    assert (link_entry["series_id"], link_entry["via_merged_id"]) == (sid(2), True)
    assert again(plan).operations() == []


@pytest.mark.parametrize(
    ("corrections", "rulings"),
    [
        ((), (link_ruling(uid(1), 500, "1", "Glass Saga"),)),
        ((sb.Correction(sb.SET, uid(1), sid(1), "1"),), ()),
    ],
    ids=["a_link_line", "a_set_line"],
)
def test_a_file_that_links_a_work_to_a_row_it_merges_into_a_row_it_dismisses_refuses(corrections, rulings):
    """D: `link w hardcover:500`, `merge hardcover:500 into hardcover:600` and `not_a_series
    hardcover:600`. The first version took it: the apply added the owner's link, moved it,
    then deleted it, and every later run of the file refused. Refused up front."""
    works = {uid(1): work("Book"), uid(2): work("Other")}
    series = [row(1, "Glass Saga", "glass", 500), row(2, "Glassy", "glassy", 600)]
    rulings = (*rulings, merge_ruling("hardcover:500", "hardcover:600"), not_a_series("hardcover:600"))

    with pytest.raises(PlanError, match="links a work to series row .* and rules it not a series"):
        rulings_only(works, series, {uid(2): (stored(2, 2),)}, *rulings, corrections=corrections)


def test_the_state_of_a_row_in_a_rulings_token_includes_the_rows_merged_into_it():
    """F: `row_state` is what a ruling's token holds of a row; a merge committed since the
    review (the row absorbed another) must change it."""
    plain = row(2, "Glassy", "glassy", 600)
    absorbed = replace(plain, merged_ids=(UUID(sid(1)),))

    assert sb.row_state(plain) == "600|glassy|Glassy|-|-|-|-|-"
    assert sb.row_state(absorbed) == f"600|glassy|Glassy|-|-|{sid(1)}|-|-"


def test_two_lines_that_agree_on_one_link_still_refuse_and_say_to_keep_one():
    """Third review, point 4: an old `set W <merged row> 1` and a new `link W hardcover:<its
    id> 1` reach the same row at the same place. Refused all the same (one word per link),
    and the message names both lines."""
    catalog, merge = _merged_glass()
    corrections = (sb.Correction(sb.SET, uid(1), sid(1), "1"),)
    rulings = (merge, link_ruling(uid(1), 500, "1", "Glass Saga"))

    with pytest.raises(PlanError) as refused:
        sb.plan_backfill(catalog, sb.PlanInputs((), corrections, sb.CORRECTIONS_ONLY, rulings))

    message = str(refused.value)
    assert f"set {uid(1)} {sid(1)} 1" in message and f"link {uid(1)} hardcover:500 1 Glass Saga" in message
    assert "even when the lines agree; keep one" in message


# --- the fourth review of PR #329 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("x_id", "a_id", "place_in_x"),
    [(None, 600, 1), (500, 600, 1), (500, None, 1), (500, 600, 2)],
    ids=["x_idless", "both_ids", "kept_idless", "another_place"],
)
def test_a_remove_from_the_row_a_merge_keeps_wins_over_the_merge(x_id, a_id, place_in_x):
    """1: `remove W A` + `merge X into A`, and W is in X too. The merge moved W's link from X
    back into A, undoing the removal inside one plan, and the next run removed it again. An
    explicit removal from a live kept row wins: the merge drops that link, and says so."""
    works = {uid(1): work("Book 1"), uid(2): work("Book 2"), uid(3): work("Book 3")}
    kept, merged = row(1, "Glassy", "glassy", a_id), row(2, "Glass Saga", "glass saga", x_id)
    links = {uid(1): (stored(1, 1), stored(2, place_in_x)), uid(2): (stored(2, 3),), uid(3): (stored(1, 4),)}
    remove = sb.Correction(sb.REMOVE, uid(1), sid(1))

    plan = rulings_only(works, (kept, merged), links, merge_ruling(sid(2), sid(1)), corrections=(remove,))

    assert sorted(kinds(plan)) == ["merge_drop_link", "merge_move_link", "merge_series", "remove_link"]
    (drop,) = ops(plan, "merge_drop_link")
    assert drop == ("merge_drop_link", uid(1), sid(2), sid(1), stored(2, place_in_x).signature(), "removed_by_file")
    assert uid(1) not in plan.after.links
    assert plan.after.links[uid(2)] == (replace(stored(2, 3), series_id=UUID(sid(1))),)
    (entry,) = plan.sections["rulings"]
    dropped = next(link for link in entry["links"] if link["work_id"] == uid(1))
    assert dropped == {
        "work_id": uid(1),
        "title": "Book 1",
        "operation": "drop",
        "merged_link": stored(2, place_in_x).to_json(),
        "surviving_link": None,
        "dropped_by": remove.line(),
    }
    assert again(plan).operations() == [] and again(again(plan)).operations() == []


def _not_in_glass():
    """W1 is wrongly in "Glass Saga" (500); the owner removes it and merges the row into
    "Glassy" (600). Hardcover still files W1 under 500, now an alias of the kept row."""
    works = {uid(1): work("Wrong Book"), uid(2): work("Glass 3"), uid(3): work("Glassy 4")}
    series = (row(1, "Glass Saga", "glass saga", 500), row(2, "Glassy", "glassy", 600))
    links = {uid(1): (stored(1, 1),), uid(2): (stored(1, 3),), uid(3): (stored(2, 4),)}
    asked = (answer(uid(1), works[uid(1)], found(raw(500, "Glass Saga", 1), book_id=9001)),)
    return sb.Catalog(works, series, links), asked


REMOVE_W1_A = sb.Correction(sb.REMOVE, uid(1), sid(1))
RELINK_NOTE = (
    f"Linked through hardcover:500, which a merge folded into this row; the file's line {REMOVE_W1_A.line()!r} "
    f"names the merged row {sid(1)} and no longer holds anything back. To keep the book out, add "
    f"`remove {uid(1)} {sid(2)}`."
)


@pytest.mark.parametrize("phasing", ["together", "corrections_only_first", "remove_first"])
def test_a_plan_that_relinks_a_removed_book_through_a_merged_id_says_so_before_approval(phasing):
    """2: the behaviour stays (a removal of a merged row is superseded), but the dry run that
    plans `link W1 -> Glassy` connects it to the `remove` line: on the link, under
    `report_only.relinked_after_merge`, and on the removal's own entry."""
    catalog, asked = _not_in_glass()
    merge = merge_ruling(sid(1), sid(2))
    if phasing == "corrections_only_first":
        catalog = rulings_only(catalog.works, catalog.series, catalog.links, merge, corrections=(REMOVE_W1_A,)).after
    elif phasing == "remove_first":
        catalog = sb.plan_backfill(catalog, sb.PlanInputs(asked, (REMOVE_W1_A,), sb.LINKS, ())).after

    plan = sb.plan_backfill(catalog, sb.PlanInputs(asked, (REMOVE_W1_A,), sb.LINKS, (merge,)))

    assert ops(plan, "link") == [("link", uid(1), sid(2), "600|glassy|Glassy", "1|-|1|single|hardcover|-")]
    assert plan.report_only["relinked_after_merge"] == [
        {
            "work_id": uid(1),
            "title": "Wrong Book",
            "series_id": sid(2),
            "series": "Glassy",
            "merged_row": sid(1),
            "removed_line": REMOVE_W1_A.line(),
            "arrived_by": "hardcover:500",
            "note": RELINK_NOTE,
        }
    ]
    (linked,) = [e for e in plan.sections["works_linked"] if e["work_id"] == uid(1)]
    (link_entry,) = linked["links"]
    assert (link_entry["operation"], link_entry["series_id"], link_entry["note"]) == ("link", sid(2), RELINK_NOTE)
    (correction,) = plan.sections["corrections"]
    expected = {
        "together": "remove_link",
        "corrections_only_first": "superseded_by_merge",
        "remove_first": "removal_in_force",
    }
    assert correction["operation"] == expected[phasing]
    assert correction["relinked_by_this_plan"] == {
        "series_id": sid(2),
        "series": "Glassy",
        "arrived_by": "hardcover:500",
    }
    assert correction["note"] == RELINK_NOTE
    assert again(plan).operations() == []


def test_a_superseded_remove_says_the_sources_may_now_link_the_book_and_how_to_keep_it_out():
    catalog, _asked = _not_in_glass()
    merge = merge_ruling(sid(1), sid(2))
    applied = rulings_only(catalog.works, catalog.series, catalog.links, merge, corrections=(REMOVE_W1_A,))

    later = again(applied)

    (entry,) = later.sections["corrections"]
    assert entry == {
        "line": REMOVE_W1_A.line(),
        "work_id": uid(1),
        "title": "Wrong Book",
        "series_id": sid(2),
        "series": "Glassy",
        "via_merged_row": sid(1),
        "operation": "superseded_by_merge",
        "note": (
            f"This line names its row through an id a merge folded into series row {sid(2)} ('Glassy'); it plans "
            f"nothing and holds nothing back. The sources may now link this book to that row. To keep it out, add "
            f"`remove {uid(1)} {sid(2)}`."
        ),
    }
    assert later.report_only["relinked_after_merge"] == []


def test_the_runbooks_remedy_works_in_one_file_with_the_merge():
    """3: `remove W A` + `remove W B` + `merge A into B` in one file was refused by the
    duplicate check. The removal of A is superseded once A is merged, so it is no second word
    on B: planned, W ends in neither row, the sources cannot relink it, and it settles."""
    catalog, asked = _not_in_glass()
    remove_b = sb.Correction(sb.REMOVE, uid(1), sid(2))
    inputs = sb.PlanInputs(asked, (REMOVE_W1_A, remove_b), sb.LINKS, (merge_ruling(sid(1), sid(2)),))

    plan = sb.plan_backfill(catalog, inputs)

    assert sorted(kinds(plan)) == ["merge_move_link", "merge_series", "remove_link"]
    assert uid(1) not in plan.after.links
    assert [e["operation"] for e in plan.sections["corrections"]] == ["remove_link", "removal_in_force"]
    assert plan.report_only["relinked_after_merge"] == []
    assert [e["work_id"] for e in plan.report_only["suppressed_by_correction"]] == [uid(1)]
    assert again(plan).operations() == []


def _deadly_divine():
    works = {
        uid(5): work("Nectar of the Wicked (Deadly Divine, #1)"),
        uid(6): work("Wrath of the Damned (Deadly Divine, #2)"),
    }
    asked = (
        answer(uid(5), works[uid(5)], found(raw(900, "Deadly Divine", 1), book_id=9005)),
        answer(uid(6), works[uid(6)], found(raw(900, "Deadly Divine", 2), book_id=9006)),
    )
    return works, asked


def test_an_id_less_link_line_for_a_series_hardcover_knows_is_warned_about_in_the_dry_run():
    """4: `link W - 1 Deadly Divine Duet` makes an id-less row; Hardcover files the books under
    "Deadly Divine" (900), and the next links run makes a second row beside it. A warning
    (nothing refused) names Hardcover's series and the line to write instead."""
    works, asked = _deadly_divine()
    lines = (link_ruling(uid(5), None, "1", "Deadly Divine Duet"), link_ruling(uid(6), None, "2", "Deadly Divine Duet"))
    applied = rulings_only(works, (), None, *lines)

    plan = sb.plan_backfill(applied.after, sb.PlanInputs(asked, (), sb.LINKS, lines))

    created = ruled_id(uid(5), "deadly divine duet")
    assert plan.report_only["ruled_series_hardcover_knows"] == [
        {
            "line": lines[0].line(),
            "work_id": uid(5),
            "series_id": created,
            "series": "Deadly Divine Duet",
            "hardcover_series": "Deadly Divine",
            "hardcover_series_id": 900,
            "suggestion": f"link {uid(5)} hardcover:900 1 Deadly Divine Duet",
        },
        {
            "line": lines[1].line(),
            "work_id": uid(6),
            "series_id": created,
            "series": "Deadly Divine Duet",
            "hardcover_series": "Deadly Divine",
            "hardcover_series_id": 900,
            "suggestion": f"link {uid(6)} hardcover:900 2 Deadly Divine Duet",
        },
    ]
    # Written with the Hardcover id, the line settles and nothing is warned about.
    with_id = tuple(replace(line, series="hardcover:900") for line in lines)
    applied = rulings_only(works, (), None, *with_id)
    later = sb.plan_backfill(applied.after, sb.PlanInputs(asked, (), sb.LINKS, with_id))
    assert later.operations() == [] and later.report_only["ruled_series_hardcover_knows"] == []


def test_a_chain_of_merges_written_in_reverse_order_is_planned_in_the_order_it_needs():
    """5: "B into C" written above "A into B" refused (by then B was named through a merge).
    The merge lines are now planned in the order the chain needs, whatever their order."""
    works = {uid(n): work(f"Chain {n}") for n in (1, 2, 3)}
    series = (row(1, "Alpha", "alpha", 100), row(2, "Beta", "beta"), row(3, "Gamma", "gamma", 300))
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2),), uid(3): (stored(3, 3),)}
    rulings = (merge_ruling(sid(2), sid(3)), merge_ruling(sid(1), sid(2)))

    plan = rulings_only(works, series, links, *rulings)

    assert [e["line"] for e in plan.sections["rulings"]] == [rulings[1].line(), rulings[0].line()]
    assert {str(r.id) for r in plan.after.series} == {sid(3)}
    assert rows_after(plan)[sid(3)].merged_ids == (UUID(sid(2)), UUID(sid(1)))
    later = again(plan)
    assert later.operations() == [] and entries(later) == ["merge_in_force", "merge_in_force"]
