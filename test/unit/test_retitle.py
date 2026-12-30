"""The plan, the report and the gate of the retitle (GH #300, ADR-129), without a database.

Each case is one way the tool could give a book another book's title, take a line off a reader's card, or apply
something nobody reviewed. The operator's round trip against Postgres is test/integration/test_retitle_db.py.
Real books; made-up ones where a case needs an exact shape."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.enrichment import alternative_titles
from agentic_librarian.etl import retitle as rt
from agentic_librarian.etl.merge_repair import DriftError, PlanError, RepairRefusedError, ReportError
from agentic_librarian.series.display import LinkRow
from agentic_librarian.series.names import series_key

YARROS, SANDERSON = "Rebecca Yarros", "Brandon Sanderson"


def uid(n: int) -> UUID:
    return UUID(int=n)


def link(name: str, position=None, end=None, *, aliases=(), compilation=False) -> LinkRow:
    return LinkRow(
        uid(0),
        uid(sum(map(ord, name))),
        name,
        series_key(name),
        list(aliases),
        5,
        None if position is None else Decimal(position),
        None if end is None else Decimal(end),
        compilation or end is not None,
    )


def book(title: str, *links: LinkRow, by=(YARROS,), others=()) -> tuple[rt.WorkRow, tuple[LinkRow, ...]]:
    return rt.WorkRow(title, tuple(by), tuple(sorted({*by, *others}))), links


def catalog(*books, readers=()) -> rt.Catalog:
    """The books under the ids 1, 2, ..."""
    works = {uid(n): work for n, (work, _links) in enumerate(books, start=1)}
    links = {uid(n): tuple(found) for n, (_work, found) in enumerate(books, start=1)}
    return rt.Catalog(works, links, tuple(readers))


def by_hand(n: int, title: str, reason: str = "the owner says so") -> rt.Correction:
    return rt.Correction(uid(n), title, reason)


def changes(plan: rt.Plan) -> dict[int, tuple[str, str]]:
    return {change.work_id.int: (change.kind, change.new) for change in plan.changes}


def left(plan: rt.Plan) -> dict[int, str]:
    return {item.work_id.int: item.reason for item in plan.left_alone}


def applied(plan: rt.Plan) -> rt.Catalog:
    """The catalog as an apply leaves it."""
    new = {change.work_id: change.new for change in plan.changes}
    works = {w: replace(work, title=new.get(w, work.title)) for w, work in plan.catalog.works.items()}
    return replace(plan.catalog, works=works)


WING = book("Fourth Wing (The Empyrean, #1)", link("The Empyrean", "1"))


# --- what is changed --------------------------------------------------------------------------------------


def test_a_label_goes_a_space_goes_and_a_title_by_hand_comes():
    plan = rt.plan_retitle(
        catalog(
            WING,
            book("Outlander ", by=["Diana Gabaldon"]),
            book("Mistborn", link("Mistborn Era 1", "1"), by=[SANDERSON]),
            book("Terms and  Conditions  (Dreamland Billionaires, #2)", link("Dreamland Billionaires", "2")),
            book("Project Hail Mary", by=["Andy Weir"]),
        ),
        [by_hand(3, "The Final Empire", "stored under its series")],
    )

    assert changes(plan) == {
        1: (rt.DROP_LABEL, "Fourth Wing"),
        2: (rt.TRIM, "Outlander"),
        3: (rt.SET_TITLE, "The Final Empire"),
        4: (rt.DROP_LABEL, "Terms and Conditions"),
    }
    assert plan.left_alone == []
    (wing,) = [change for change in plan.changes if change.work_id == uid(1)]
    assert wing.said_by == ("The Empyrean #1",)
    assert wing.why == "the label says The Empyrean #1, and so do the links"
    assert [change.why for change in plan.changes if change.kind == rt.SET_TITLE] == ["stored under its series"]


@pytest.mark.parametrize(
    ("title", "links", "kind", "new"),
    [
        ("A ​Court of Silver Flames (A Court of Thorns and Roses, #5)", [link("A Court of Thorns and Roses", "5")],
         rt.DROP_LABEL, "A Court of Silver Flames"),
        ("﻿Outlander", [], rt.TRIM, "Outlander"),
        ("Out​lander ", [], rt.TRIM, "Outlander"),
        # Other format characters are left: some scripts need them.
        ("Out‍lander", [], None, None),
    ],
)  # fmt: skip
def test_a_zero_width_space_and_a_byte_order_mark_go_with_every_kind(title, links, kind, new):
    plan = rt.plan_retitle(catalog(book(title, *links)))
    assert changes(plan) == ({} if kind is None else {1: (kind, new)})


def test_a_title_by_hand_loses_them_too():
    (line,) = rt.parse_corrections(f"title {uid(1)} The ​Final Empire﻿  # why")
    assert line.title == "The Final Empire"


def test_the_table_shows_an_invisible_character_as_a_space_is_shown():
    plan = rt.plan_retitle(catalog(book("The ​Crown of Gilded Bones (Blood and Ash, #3)", link("Blood and Ash", "3"))))
    listed = rt.reading_list(plan, **SAID)
    assert "| The ¤Crown of Gilded Bones (Blood and Ash, #3) | The Crown of Gilded Bones |" in listed
    assert "¤" in listed.split("## Changes")[0]


def test_every_series_the_label_names_is_shown_with_the_link_that_says_it():
    guards = book(
        "Guards! Guards! (Discworld, #8; City Watch, #1)",
        link("Discworld", "8"),
        link("The Watch", "1", aliases=["city watch"]),
        link("Discworld Reading Order", "3"),
    )
    (change,) = rt.plan_retitle(catalog(guards)).changes
    assert change.said_by == ("Discworld #8", "The Watch #1")


def test_what_an_apply_leaves_plans_nothing():
    lines = [by_hand(2, "The Final Empire"), by_hand(3, "Archer's Voice")]
    first = rt.plan_retitle(
        catalog(
            WING,
            book("Mistborn", link("Mistborn Era 1", "1"), by=[SANDERSON]),
            book("Archer's Voice (Pelion Lake, #1)", link("Where Love Meets Destiny", "1"), by=["Mia Sheridan"]),
            book("Beneath (Conform, #0)", link("Conform", "0.5"), by=["Ariel Sullivan"]),
            book("Outlander ", by=["Diana Gabaldon"]),
        ),
        lines,
    )
    assert len(first.changes) == 4

    again = rt.plan_retitle(applied(first), lines)

    assert again.operations() == [] and again.changes == []
    assert again.in_force == lines
    assert left(again) == left(first) == {4: rt.AT_ANOTHER_PLACE}


# --- what is not -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "links", "reason", "detail"),
    [
        ("Saga (Saga, #2)", [link("Saga", "2")], rt.NAMES_ANOTHER_BOOK, "linked to Saga #2"),
        ("Mistborn (Mistborn Trilogy, #2)", [link("Mistborn", "2")], rt.NAMES_ANOTHER_BOOK,
         "the label says Mistborn Trilogy #2"),
        ("Guards! Guards! (Discworld; City Watch, #1)", [link("City Watch", "1")], rt.NOT_READ_WHOLE,
         "linked to City Watch #1"),
        ("Archer's Voice (Pelion Lake, #1)", [link("Where Love Meets Destiny", "1")], rt.NOT_IN_THE_SERIES,
         "the label says Pelion Lake #1; linked to Where Love Meets Destiny #1"),
        ("Beneath (Conform, #0)", [link("Conform", "0.5")], rt.AT_ANOTHER_PLACE,
         "the label says Conform #0; linked to Conform #0.5"),
        ("Fourth Wing (The Empyrean, #1)", [link("The Empyrean")], rt.AT_ANOTHER_PLACE,
         "the label says The Empyrean #1; linked to The Empyrean"),
        ("Fourth Wing (The Empyrean, #1)", [], rt.NOT_IN_THE_SERIES, "the label says The Empyrean #1; linked to no series"),
        ("The Camel Club (Camel Club, #1)", [link("The Camel Club", "1", compilation=True)], rt.AT_ANOTHER_PLACE,
         "the label says Camel Club #1; linked to The Camel Club #1 (a set)"),
        ("Ignite the Infernos, Syphon #2", [link("Secret of the Syphon", "2")], rt.HASH_ONLY, "no series label"),
    ],
)  # fmt: skip
def test_a_title_with_a_label_or_a_hash_that_stays_is_listed_with_the_reason(title, links, reason, detail):
    plan = rt.plan_retitle(catalog(book(title, *links)))
    assert plan.changes == []
    (item,) = plan.left_alone
    assert (item.reason, item.detail) == (reason, detail)
    assert reason in rt.REASONS


def test_a_space_goes_from_a_title_whose_label_stays_and_both_are_said():
    plan = rt.plan_retitle(catalog(book("Archer's Voice  (Pelion Lake, #1)", link("Where Love Meets Destiny", "1"))))
    assert changes(plan) == {1: (rt.TRIM, "Archer's Voice (Pelion Lake, #1)")}
    assert left(plan) == {1: rt.NOT_IN_THE_SERIES}


def test_a_title_another_work_of_the_author_has_is_left_and_the_pair_listed():
    plan = rt.plan_retitle(catalog(WING, book("Fourth Wing", by=["REBECCA  YARROS"])))
    assert plan.changes == []
    (item,) = plan.left_alone
    assert (item.reason, item.wanted, item.others) == (rt.TITLE_TAKEN, "Fourth Wing", (uid(2),))
    assert "'Fourth Wing'" in item.detail and str(uid(2)) in item.detail
    assert [[work["work_id"] for work in pair] for pair in rt.possible_duplicates(plan)] == [[str(uid(1)), str(uid(2))]]


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(book("The Fourth Wing"), id="an article apart"),
        pytest.param(book("Fourth Wing: A Novel"), id="a kind of book apart"),
        pytest.param(book("Fourth Wing (Another Series, #4)", link("Another Series", "4")), id="under another label"),
        pytest.param(book("fourth wing", by=["Someone Else"], others=[YARROS]), id="credited in another role"),
    ],
)
def test_the_same_title_is_the_lookups_rule_and_not_the_same_letters(other):
    plan = rt.plan_retitle(catalog(WING, other))
    assert left(plan)[1] == rt.TITLE_TAKEN
    assert 1 not in changes(plan)


def test_two_labelled_works_that_would_become_one_title_both_keep_their_labels():
    """Two sets of one series. Each alone would be "Omnibus"."""
    sets = [
        book(f"Omnibus (Sword of Truth, #{a}-{b})", link("Sword of Truth", a, b), by=["Terry Goodkind"])
        for a, b in (("1", "3"), ("4", "6"))
    ]
    plan = rt.plan_retitle(catalog(*sets))
    assert plan.changes == [] and left(plan) == {1: rt.TITLE_TAKEN, 2: rt.TITLE_TAKEN}
    assert len(rt.possible_duplicates(plan)) == 1


def test_a_title_another_work_gets_in_the_same_plan_is_taken_too():
    """ "X: Stories (S, #1)" and "X (T, #1)" share no title today; "X: Stories" and "X" are one to the lookup."""
    plan = rt.plan_retitle(
        catalog(book("X: Stories (S Tales, #1)", link("S Tales", "1")), book("X (T Tales, #1)", link("T Tales", "1")))
    )
    assert left(plan) == {1: rt.TITLE_TAKEN, 2: rt.TITLE_TAKEN}


def test_a_title_is_taken_until_its_holder_has_really_lost_it():
    """The bare work is to get another title by hand, and a card holds that change back: both would be "Rosewater"."""
    labelled = book("Rosewater (Wormwood, #1)", link("Wormwood", "1"), by=["Tade Thompson"])
    holder = book("Rosewater", by=["Tade Thompson"])
    cards = [reader("Rosewater", reads=[(2, "Rosewater", 5)])]
    plan = rt.plan_retitle(catalog(labelled, holder, readers=cards), [by_hand(2, "The Rosewater Insurrection")])
    assert plan.changes == [] and left(plan) == {1: rt.TITLE_TAKEN, 2: rt.LOSES_A_LINE}


def test_the_same_title_by_another_author_is_another_book():
    plan = rt.plan_retitle(catalog(WING, book("Fourth Wing", by=["Somebody Else"])))
    assert changes(plan) == {1: (rt.DROP_LABEL, "Fourth Wing")}


def test_a_work_nobody_is_credited_on_and_a_title_of_spaces_are_left():
    nobody = (rt.WorkRow("Fourth Wing (The Empyrean, #1)"), (link("The Empyrean", "1"),))
    plan = rt.plan_retitle(catalog(nobody, book("  ")))
    assert plan.changes == [] and left(plan) == {1: rt.NO_CONTRIBUTOR, 2: rt.EMPTY}


# --- by hand -----------------------------------------------------------------------------------------------


def test_a_book_in_the_file_is_changed_by_its_line_alone():
    """The owner's word goes before the rule, also when it says that a label is to stay."""
    kept = by_hand(1, "Fourth Wing (The Empyrean, #1)")
    plan = rt.plan_retitle(catalog(WING), [kept])
    assert (plan.changes, plan.left_alone, plan.in_force) == ([], [], [kept])


@pytest.mark.parametrize(
    ("links", "reason"),
    [
        ([link("The Mistborn Saga", "2")], rt.NOT_ITS_TITLE),
        ([link("Era 1", "1", "3", aliases=["mistborn"])], rt.NOT_ITS_TITLE),
        ([link("Mistborn")], rt.NOT_ITS_TITLE),  # nothing says that it is volume 1
        ([link("Mistborn", "1")], None),
        ([link("The Cosmere", "3")], None),
    ],
)
def test_a_title_by_hand_may_not_name_volume_one_of_a_series_the_book_is_further_on_in(links, reason):
    plan = rt.plan_retitle(catalog(book("The Well of Ascension", *links, by=[SANDERSON])), [by_hand(1, "Mistborn")])
    assert left(plan).get(1) == reason
    assert changes(plan) == ({} if reason else {1: (rt.SET_TITLE, "Mistborn")})
    assert all(item.by_hand for item in plan.left_alone)


def test_a_title_by_hand_that_is_taken_is_left_and_counted():
    plan = rt.plan_retitle(
        catalog(book("Mistborn", by=[SANDERSON]), book("The Final Empire (Mistborn, #1)", by=[SANDERSON])),
        [by_hand(1, "The Final Empire")],
    )
    assert left(plan)[1] == rt.TITLE_TAKEN
    assert rt.summarize(plan)["corrections"] == {"lines": 1, "already_in_force": 0, "not_planned": 1}


def test_a_line_about_a_work_that_does_not_exist_refuses_the_plan():
    with pytest.raises(PlanError, match=str(uid(9))):
        rt.plan_retitle(catalog(WING), [by_hand(9, "Anything")])


def test_the_corrections_file_is_read_line_by_line():
    content = f"""
# titles by hand, 2026-12-29
title {uid(1)} The Final Empire  # stored as "Mistborn", its series
  title {str(uid(2)).upper()}   C# in   Depth # a title may hold a # of its own
"""
    assert rt.parse_corrections(content) == (
        rt.Correction(uid(1), "The Final Empire", 'stored as "Mistborn", its series'),
        rt.Correction(uid(2), "C# in Depth", "a title may hold a # of its own"),
    )


@pytest.mark.parametrize(
    "line",
    [
        f"title {uid(1)} The Final Empire",  # no reason
        f"title {uid(1)}  # no title",
        f"set {uid(1)} The Final Empire  # another word",
        "title not-a-uuid The Final Empire  # why",
        f"title {uid(1)} {'x' * 501}  # too long",
        f"title {uid(1)} One  # why\ntitle {uid(1)} Two  # why",
    ],
)
def test_a_line_the_file_cannot_mean_refuses(line):
    with pytest.raises(PlanError):
        rt.parse_corrections(line)


# --- the "because you loved X" lines of the readers' cards -----------------------------------------------------


def reader(*named, reads=(), on_list=()) -> rt.CardReader:
    return rt.CardReader(list(named), [(uid(w), title, rating) for w, title, rating in reads],
                         [(uid(w), title) for w, title in on_list])  # fmt: skip


def test_a_line_finds_its_book_under_the_bare_title_whichever_way_it_was_named():
    labelled, bare = "Fourth Wing (The Empyrean, #1)", "Fourth Wing"
    cards = [
        reader(labelled, bare, "A Book They Never Read", reads=[(1, labelled, 5)]),
        reader(bare, on_list=[(1, labelled)]),
        reader(labelled, reads=[(1, labelled, 2)]),  # they liked it no more: no line, before or after
    ]
    plan = rt.plan_retitle(catalog(WING, readers=cards))
    assert changes(plan) == {1: (rt.DROP_LABEL, bare)}
    assert plan.lines == rt.CardLines(cards=5, before=3, after=3, lost=0)


def test_a_title_by_hand_that_would_take_a_line_off_a_card_is_not_planned():
    mistborn = book("Mistborn", link("Mistborn Era 1", "1"), by=[SANDERSON])
    cards = [reader("Mistborn", reads=[(2, "Mistborn", 5), (1, WING[0].title, 4)])]
    plan = rt.plan_retitle(catalog(WING, mistborn, readers=cards), [by_hand(2, "The Final Empire")])
    assert changes(plan) == {1: (rt.DROP_LABEL, "Fourth Wing")}
    assert left(plan) == {2: rt.LOSES_A_LINE}
    assert (plan.lines.before, plan.lines.after, plan.lines.lost) == (1, 1, 0)
    # Nothing about a reader is in what is said of it.
    assert "a card" in plan.left_alone[0].detail


@pytest.mark.parametrize(
    "their_rating", [pytest.param(1, id="the line would go"), pytest.param(4, id="the line stays")]
)
def test_a_line_that_would_name_another_book_of_that_title_counts_as_lost(their_rating):
    """Two books called Legacy, by two authors: the line means the bare one, and bare they would be two."""
    ours = book("Legacy", by=["Nora Roberts"])
    theirs = book("Legacy (Night Shifters, #4)", link("Night Shifters", "4"), by=["Ellen Connor"])
    cards = [reader("Legacy", reads=[(2, theirs[0].title, their_rating), (1, "Legacy", 5)])]
    plan = rt.plan_retitle(catalog(ours, theirs, readers=cards))
    assert plan.changes == [] and left(plan) == {2: rt.LOSES_A_LINE}
    assert (plan.lines.before, plan.lines.after) == (1, 1)
    # Somebody who has not read the other one loses nothing.
    assert changes(rt.plan_retitle(catalog(ours, theirs, readers=[reader("Legacy", reads=[(1, "Legacy", 5)])])))


def test_a_title_by_hand_that_would_draw_a_line_to_itself_is_not_planned():
    ours, theirs = book("Legacy", by=["Nora Roberts"]), book("Night Shifters 4", by=["Ellen Connor"])
    cards = [reader("Legacy", reads=[(2, "Night Shifters 4", 4), (1, "Legacy", 5)])]
    plan = rt.plan_retitle(catalog(ours, theirs, readers=cards), [by_hand(2, "Legacy")])
    assert plan.changes == [] and left(plan) == {2: rt.LOSES_A_LINE}


def test_a_book_that_only_gave_the_line_its_rating_is_not_renamed_either():
    """Two books called Legacy are judged together: one is named, the other's five stars say "loved"."""
    unrated, loved = book("Legacy", by=["Nora Roberts"]), book("Legacy", by=["Ellen Connor"])
    cards = [reader("Legacy", reads=[(1, "Legacy", None), (2, "Legacy", 5)])]
    plan = rt.plan_retitle(catalog(unrated, loved, readers=cards), [by_hand(2, "The Legacy of Night")])
    assert plan.changes == [] and left(plan) == {2: rt.LOSES_A_LINE}


# --- the report -------------------------------------------------------------------------------------------------


def _plan() -> rt.Plan:
    cards = [reader("Fourth Wing", reads=[(1, WING[0].title, 5)])]
    return rt.plan_retitle(
        catalog(
            WING,
            book("Outlander ", by=["Diana Gabaldon"]),
            book("Mistborn", link("Mistborn Era 1", "1"), by=[SANDERSON]),
            book("Archer's Voice | Draft (Pelion Lake, #1)", by=["Mia Sheridan"]),
            readers=cards,
        ),
        [by_hand(3, "The Final Empire", "its series' name")],
    )


SAID = {"generated_at": "2026-12-29T10:00:00+00:00", "database": "localhost:5432/catalog"}


def test_the_report_round_trips_and_says_all_that_a_reviewer_needs():
    plan = _plan()
    text = rt.serialize_report(plan, **SAID)
    payload = json.loads(text)

    assert payload["summary"] == {
        "works": 4,
        "operations": 3,
        "by_kind": {"drop_label": 1, "trim": 1, "set_title": 1, "also_titled": 0},
        "left_alone": {rt.NOT_IN_THE_SERIES: 1},
        "corrections": {"lines": 1, "already_in_force": 0, "not_planned": 0},
        "because_lines": {"cards_that_name_a_book": 1, "shown_before": 1, "shown_after": 1, "lost": 0},
    }
    assert payload["changes"][0] == {
        "kind": "drop_label",
        "work_id": str(uid(1)),
        "old_title": "Fourth Wing (The Empyrean, #1)",
        "new_title": "Fourth Wing",
        "authors": [YARROS],
        "series_links_that_say_it": ["The Empyrean #1"],
        "why": "the label says The Empyrean #1, and so do the links",
    }
    assert payload["left_alone"][0]["reason"] == rt.NOT_IN_THE_SERIES
    report = rt.parse_report(text)
    assert list(report.operations) == plan.operations()
    assert report.corrections == plan.corrections
    # A table and hash of catalog data: a reader is a number in it.
    assert "user" not in text and "rating" not in text


def test_the_list_to_read_has_one_line_a_book_and_shows_a_space_that_goes():
    listed = rt.reading_list(_plan(), **SAID).splitlines()
    rows = [line for line in listed if line.startswith("| ") and str(uid(0))[:20] in line]
    # The changes by title, then what is left alone.
    assert [row.split(" | ")[:2] for row in rows] == [
        ["| Fourth Wing (The Empyrean, #1)", "Fourth Wing"],
        ["| Mistborn", "The Final Empire"],
        ["| Outlander␣", "Outlander"],
        [r"| Archer's Voice \| Draft (Pelion Lake, #1)", r"Archer's Voice \| Draft"],
    ]
    assert any("its series' name" in row for row in rows)


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.update(tool="another-tool"),
        lambda r: r.update(format_version=2),
        lambda r: r["operations"][0].__setitem__(3, "Another Title"),
        lambda r: r["operations"].pop(),
        lambda r: r["operations"].append(r["operations"][0]),
        lambda r: r["operations"][0].__setitem__(0, "rename"),
        lambda r: r["operations"][0].__setitem__(1, "not-a-uuid"),
        lambda r: r["inputs"]["corrections"][0].__setitem__(1, "Another Title"),
        lambda r: r["inputs"].update(corrections=[["one"]]),
        lambda r: r.pop("summary"),
    ],
)
def test_a_report_that_is_not_this_tools_or_was_altered_is_refused(edit):
    payload = json.loads(rt.serialize_report(_plan(), **SAID))
    edit(payload)
    with pytest.raises(ReportError):
        rt.parse_report(json.dumps(payload))


# --- the gate ------------------------------------------------------------------------------------------------------


class _Session:
    """Holds a catalog of titles; answers the locks, and what `_write` sends and reads back. A database without the
    table of alternative titles (GH #373): the title operations as they ran before it; test_retitle_also.py has the
    rest."""

    def __init__(self, titles: dict[UUID, str], *, refuses=(), loses=()):
        self.titles, self.refuses, self.loses = dict(titles), refuses, loses
        self.log: list[str] = []
        self.info = {alternative_titles.READABLE: False}

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        if "pg_try_advisory_xact_lock" in sql:
            self.log.append(f"try {params['namespace']}")
            return SimpleNamespace(scalar=lambda: params["namespace"] not in self.refuses)
        if sql.startswith(("SET LOCAL", "LOCK TABLE")):
            self.log.append(sql)
            return None
        if sql.startswith("UPDATE works"):
            self.log.append("write")
            values = list(statement.compile(dialect=postgresql.dialect()).params.values())
            done = []
            for work_id, was, becomes in zip(*[iter(values)] * 3, strict=True):
                if self.titles.get(work_id) == was:
                    done.append((work_id,))
                    if work_id not in self.loses:
                        self.titles[work_id] = becomes
            return SimpleNamespace(all=lambda: done)
        self.log.append("read back")
        return SimpleNamespace(all=lambda: list(self.titles.items()))


@pytest.fixture
def gate(monkeypatch):
    """`run(now, reviewed, session)`: an apply of a reviewed plan's report against another catalog."""
    monkeypatch.setattr(rt, "_require_schema", lambda _session: None)

    def run(now: rt.Catalog, reviewed: rt.Plan, session: _Session | None = None, *, lines_after=None):
        session = session or _Session({w: work.title for w, work in now.works.items()})
        monkeypatch.setattr(rt, "load_catalog", lambda s: s.log.append("plan") or now)
        after = lines_after if lines_after is not None else [
            reader_._replace(reads=[(w, session.titles[w], r) for w, _t, r in reader_.reads]) for reader_ in now.readers
        ]  # fmt: skip
        monkeypatch.setattr(rt, "load_readers", lambda s: after)
        return rt.apply_report(session, rt.parse_report(rt.serialize_report(reviewed, **SAID))), session

    return run


def test_apply_locks_then_plans_then_writes_then_reads_back(gate):
    plan = _plan()
    done, session = gate(plan.catalog, plan)
    assert session.titles == {
        uid(1): "Fourth Wing",
        uid(2): "Outlander",
        uid(3): "The Final Empire",
        uid(4): "Archer's Voice | Draft (Pelion Lake, #1)",
    }
    assert [entry.split()[0] for entry in session.log] == ["SET", "SET", "try", "try", "LOCK", "plan", "write", "read"]
    assert "authors, works, work_contributors, series, work_series IN SHARE ROW EXCLUSIVE MODE" in session.log[4]
    assert done.lines.after == 1


def _with(plan: rt.Plan, n: int, **changed) -> rt.Catalog:
    works = dict(plan.catalog.works)
    works[uid(n)] = replace(works.get(uid(n), rt.WorkRow("", ("A New Author",), ("A New Author",))), **changed)
    return replace(plan.catalog, works=works)


def _linked(plan: rt.Plan, n: int, *links: LinkRow) -> rt.Catalog:
    return replace(plan.catalog, links={**plan.catalog.links, uid(n): links})


@pytest.mark.parametrize(
    "moved",
    [
        pytest.param(lambda p: _with(p, 1, title="Fourth Wing"), id="a title was changed since"),
        pytest.param(lambda p: _with(p, 3, title="Mistborn "), id="a title by hand meets another one"),
        pytest.param(lambda p: _with(p, 1, contributors=("Somebody Else",)), id="another credit"),
        pytest.param(lambda p: _linked(p, 1), id="the link is gone"),
        pytest.param(lambda p: _linked(p, 1, link("The Empyrean", "2")), id="the link says another place"),
        pytest.param(lambda p: _linked(p, 1, link("The Empyrean", "1"), link("Dragons", "4")), id="a link more"),
        pytest.param(lambda p: _linked(p, 1, link("The Empyrean", "1", aliases=["x"])), id="the series was merged"),
        pytest.param(lambda p: _with(p, 9, title="Fourth Wing", contributors=(YARROS,)), id="a competing work came"),
        pytest.param(lambda p: _with(p, 9, title="A New Book "), id="a new book needs a change"),
        pytest.param(lambda p: replace(p.catalog, works={w: b for w, b in p.catalog.works.items() if w != uid(2)}),
                     id="a work is gone"),
        pytest.param(lambda p: replace(p.catalog, works={w: b for w, b in p.catalog.works.items() if w != uid(3)}),
                     id="a work named by hand is gone"),
        pytest.param(lambda p: replace(p.catalog, readers=(reader("Mistborn", reads=[(3, "Mistborn", 5)]),)),
                     id="a card names a book by its present title"),
    ],
)  # fmt: skip
def test_apply_refuses_on_any_drift_and_writes_nothing(gate, moved):
    plan = _plan()
    session = _Session({w: work.title for w, work in plan.catalog.works.items()})
    before = dict(session.titles)
    with pytest.raises(RepairRefusedError):
        gate(moved(plan), plan, session)
    assert session.titles == before and "write" not in session.log


def test_a_pair_that_no_longer_competes_is_drift_too(gate):
    """The other copy was merged away since: the title could be changed now, and nobody has reviewed that."""
    other = book("Fourth Wing")
    plan = rt.plan_retitle(catalog(WING, other))
    with pytest.raises(DriftError, match="now planned, not in the report"):
        gate(catalog(WING), plan)


def test_apply_refuses_when_a_write_does_not_read_back_or_misses_a_row(gate):
    plan = _plan()
    titles = {w: work.title for w, work in plan.catalog.works.items()}
    with pytest.raises(RepairRefusedError, match="do not read back"):
        gate(plan.catalog, plan, _Session(titles, loses=(uid(2),)))
    with pytest.raises(RepairRefusedError, match="2 titles were changed, not 3"):
        gate(plan.catalog, plan, _Session({**titles, uid(2): "Outlander, changed a moment ago"}))


def test_apply_refuses_when_the_cards_show_fewer_lines_than_before(gate):
    plan = _plan()
    with pytest.raises(RepairRefusedError, match="0 'Because you loved' lines after the change and 1 before"):
        gate(plan.catalog, plan, lines_after=[])


@pytest.mark.parametrize("held", [rt.LOCK_NAMESPACE, rt.series_backfill.LOCK_NAMESPACE])
def test_apply_and_undo_refuse_beside_another_apply(gate, held):
    plan = _plan()
    session = _Session({}, refuses=(held,))
    with pytest.raises(RepairRefusedError, match="apply is running"):
        gate(plan.catalog, plan, session, lines_after=[])
    with pytest.raises(RepairRefusedError, match="apply is running"):
        rt.undo_report(session, rt.parse_report(rt.serialize_report(plan, **SAID)))
    assert "write" not in session.log


def test_no_other_tool_uses_this_lock_class():
    from agentic_librarian.etl import series_order

    assert rt.LOCK_NAMESPACE not in (rt.series_backfill.LOCK_NAMESPACE, series_order.LOCK_NAMESPACE)


def test_undo_gives_back_only_the_titles_that_are_still_the_ones_it_wrote(gate):
    plan = _plan()
    _done, session = gate(plan.catalog, plan)
    session.titles[uid(3)] = "Mistborn: The Final Empire"  # changed by somebody since

    undone = rt.undo_report(session, rt.parse_report(rt.serialize_report(plan, **SAID)))

    assert session.titles[uid(1)] == "Fourth Wing (The Empyrean, #1)"
    assert session.titles[uid(2)] == "Outlander "
    assert session.titles[uid(3)] == "Mistborn: The Final Empire"
    assert set(undone.given_back) == {uid(1), uid(2)}
    assert undone.left == ((uid(3), "Mistborn: The Final Empire"),)

    again = rt.undo_report(session, rt.parse_report(rt.serialize_report(plan, **SAID)))
    assert (again.given_back, set(again.had_it)) == ((), {uid(1), uid(2)})


def test_undo_does_not_give_back_a_title_another_work_of_the_author_has_taken_since(gate, monkeypatch):
    """A book renamed by hand is no longer found under its old name: the next request for "Mistborn" stores a new work
    "Mistborn". Given back, the old title would make two "Mistborn"s of one author."""
    plan = _plan()
    _done, session = gate(plan.catalog, plan)
    session.titles[uid(9)] = "mistborn"
    works = {w: replace(work, title=session.titles[w]) for w, work in plan.catalog.works.items()}
    works[uid(9)] = rt.WorkRow("mistborn", (SANDERSON,), (SANDERSON,))
    monkeypatch.setattr(rt, "load_catalog", lambda _s: replace(plan.catalog, works=works))

    undone = rt.undo_report(session, rt.parse_report(rt.serialize_report(plan, **SAID)))

    assert session.titles[uid(3)] == "The Final Empire"
    assert (session.titles[uid(1)], session.titles[uid(2)]) == ("Fourth Wing (The Empyrean, #1)", "Outlander ")
    assert set(undone.given_back) == {uid(1), uid(2)} and undone.left == ()
    assert undone.taken == ((uid(3), "Mistborn", (uid(9),)),)


# --- the statements (executed in CI) ----------------------------------------------------------------------------------


def _sql(statement) -> str:
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


def test_the_update_names_the_title_it_replaces_and_nothing_else_is_written():
    sql = _sql(rt.update_titles_statement([(uid(1), "Outlander ", "Outlander")]))
    assert sql.startswith("UPDATE works SET title=wanted.becomes FROM (VALUES (")
    assert sql.endswith("WHERE works.id = wanted.id AND works.title = wanted.was RETURNING works.id")


def test_the_reads_name_their_columns():
    assert _sql(rt.titles_select()) == "SELECT works.id, works.title FROM works"
    assert _sql(rt.credits_select()).startswith(
        "SELECT work_contributors.work_id, authors.name, work_contributors.role FROM"
    )
    assert _sql(rt.cards_select()) == (
        "SELECT suggestions.user_id, suggestions.because_title FROM suggestions "
        "WHERE suggestions.because_title IS NOT NULL"
    )


# --- the command line ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ["--apply"],
        ["--undo"],
        ["--apply", "--corrections", "c.txt", "--expect-report-sha256", "0" * 64],
        ["--undo", "--corrections", "c.txt", "--expect-report-sha256", "0" * 64],
        ["--expect-report-sha256", "0" * 64],
        ["--accept-report-database", "prod"],
    ],
)
def test_arguments_that_contradict_the_mode_refuse_before_a_session_is_opened(monkeypatch, tmp_path, capsys, args):
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)
    manager = SimpleNamespace(engine=engine, get_session=lambda: pytest.fail("opened a session"))
    monkeypatch.setattr(rt, "DatabaseManager", lambda: manager)
    assert rt.main(["--report", str(tmp_path / "r.json"), *args]) == 1
    assert capsys.readouterr().out.startswith("REFUSED: ")


def test_a_report_name_that_is_taken_refuses_before_the_catalog_is_read(monkeypatch, tmp_path, capsys):
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)
    manager = SimpleNamespace(engine=engine, get_session=lambda: pytest.fail("opened a session"))
    monkeypatch.setattr(rt, "DatabaseManager", lambda: manager)
    for taken in ("r.json", "r.md"):
        (tmp_path / taken).write_text("an earlier one", encoding="utf-8")
        assert rt.main(["--report", str(tmp_path / "r.json")]) == 1
        assert "already exists" in capsys.readouterr().out
        assert (tmp_path / taken).read_text(encoding="utf-8") == "an earlier one"
        (tmp_path / taken).unlink()
