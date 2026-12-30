"""GH #373 slice 1, ADR-136: "also titled", the owner's way to give a book an alternative title, inside the rename
tool (`etl/retitle.py`), without a database.

Each case is one way the tool could let a request find the wrong book, or apply something nobody reviewed. A wrong
alternative title attaches readers' books to the wrong work, and no tool moves them back: so the tool refuses what it
can tell by structure, and the owner reads the rest. The operator's round trip against Postgres is
test/integration/test_alternative_titles_db.py (CI). Real books; made-up ones where a case needs an exact shape."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.enrichment import alternative_titles, two_phase
from agentic_librarian.etl import retitle as rt
from agentic_librarian.etl.merge_repair import DriftError, PlanError, RepairRefusedError, ReportError
from test.unit.test_retitle import SAID, SANDERSON, book, by_hand, catalog, left, link, uid

SHA = "a" * 64
MISTBORN = book("Mistborn", link("Mistborn Era 1", "1"), by=[SANDERSON])
LINES = (
    rt.AlsoTitle(uid(1), "The Final Empire", "its title in the US and in most editions"),
    rt.AlsoTitle(uid(1), "Mistborn: The Final Empire", "the title of the reissues"),
)


def also(n: int, title: str, reason: str = "the owner says so") -> rt.AlsoTitle:
    return rt.AlsoTitle(uid(n), title, reason)


def planned(plan: rt.Plan) -> list[tuple[int, str, str]]:
    return [(c.work_id.int, c.kind, c.new) for c in plan.changes]


def with_alternatives(cat: rt.Catalog, **held: tuple[str, ...]) -> rt.Catalog:
    """`held`: work number (as "w2") to its alternative titles."""
    return replace(cat, alternatives={uid(int(key[1:])): titles for key, titles in held.items()})


# --- the plan -----------------------------------------------------------------------------------------------------


def test_mistborn_gets_its_two_other_titles_and_keeps_the_one_it_shows():
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)

    assert planned(plan) == [(1, rt.ALSO_TITLED, "Mistborn: The Final Empire"), (1, rt.ALSO_TITLED, "The Final Empire")]
    assert {change.old for change in plan.changes} == {"Mistborn"}  # the shown title stays
    assert plan.left_alone == [] and plan.in_force == []
    assert {change.why for change in plan.changes} == {line.reason for line in LINES}
    assert all(change.flags == () for change in plan.changes)


def test_a_title_that_is_also_the_name_of_its_series_is_allowed_and_flagged():
    """ "Mistborn" is both: the owner sees it in the report and decides."""
    empire = book("The Final Empire", link("Mistborn", "1"), by=[SANDERSON])
    (change,) = rt.plan_retitle(catalog(empire), also=[also(1, "Mistborn")]).changes
    assert (change.kind, change.new) == (rt.ALSO_TITLED, "Mistborn")
    assert change.flags == ("also the name of its series Mistborn",)


def test_what_an_apply_leaves_plans_nothing():
    first = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    after = with_alternatives(catalog(MISTBORN), w1=tuple(line.title for line in LINES))
    again = rt.plan_retitle(after, also=LINES)
    assert again.operations() == [] and again.left_alone == []
    assert again.in_force == list(LINES)
    assert len(first.operations()) == 2


def test_the_same_title_by_another_author_is_another_book():
    plan = rt.plan_retitle(catalog(MISTBORN, book("The Final Empire", by=["Somebody Else"])), also=LINES[:1])
    assert planned(plan) == [(1, rt.ALSO_TITLED, "The Final Empire")]


# --- what is refused, each with its reason ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("books", "held", "line", "reason"),
    [
        pytest.param([book("The Final Empire", by=[SANDERSON])], {}, "The Final Empire", rt.TITLE_TAKEN,
                     id="another work of the author has it as its stored title"),
        pytest.param([book("The Final Empire (Mistborn, #1)", by=[SANDERSON])], {}, "The Final Empire", rt.TITLE_TAKEN,
                     id="another work has it by the lookup's rule"),
        pytest.param([book("Elantris", by=[SANDERSON])], {"w2": ("The Final Empire",)}, "The Final Empire",
                     rt.TITLE_TAKEN, id="another work of the author has it as an alternative title"),
        pytest.param([book("Elantris", by=["Someone"], others=[SANDERSON])], {"w2": ("the final empire",)},
                     "The Final Empire", rt.TITLE_TAKEN, id="credited in another role"),
        pytest.param([], {}, "Mistborn Boxed Set", rt.DERIVATIVE, id="a set word"),
        pytest.param([], {}, "Mistborn: The Graphic Novel", rt.DERIVATIVE, id="an adaptation"),
        pytest.param([], {}, "The Mistborn Omnibus", rt.DERIVATIVE, id="an omnibus"),
        pytest.param([], {}, "The Final Empire, Part One", rt.DERIVATIVE, id="a part word"),
        pytest.param([], {}, "The Final Empire (Mistborn, #1)", rt.SERIES_LABEL, id="a series label"),
        pytest.param([], {}, "Mistborn 1: The Final Empire", rt.NUMBERS, id="a number the stored title has not"),
        pytest.param([], {}, "The Final Empire (1 of 3)", rt.DERIVATIVE, id="one of three parts"),
        pytest.param([], {}, "ミストボーン", rt.SCRIPT, id="letters from another script"),
        pytest.param([], {}, "Μistborn", rt.SCRIPT, id="a Greek capital that looks Latin"),
        pytest.param([], {}, "MISTBORN!", rt.ALREADY_FOUND, id="the stored title after folding"),
        pytest.param([], {}, "The Mistborn", rt.ALREADY_FOUND, id="the stored title with an article"),
        pytest.param([], {}, "Mistborn: A Novel", rt.ALREADY_FOUND, id="the lookup's rule finds it already"),
        pytest.param([], {"w1": ("The Final Empire",)}, "The Final Empire: A Novel", rt.ALREADY_FOUND,
                     id="one of its alternative titles finds it already"),
    ],
)  # fmt: skip
def test_a_title_the_tool_can_tell_is_wrong_is_refused_and_counted(books, held, line, reason):
    plan = rt.plan_retitle(with_alternatives(catalog(MISTBORN, *books), **held), also=[also(1, line)])
    assert plan.changes == []
    (item,) = [item for item in plan.left_alone if item.work_id == uid(1)]
    assert (item.reason, item.wanted, item.by_hand) == (reason, line, True)
    assert reason in rt.REASONS
    assert rt.summarize(plan)["corrections"] == {"lines": 1, "already_in_force": 0, "not_planned": 1}


def test_a_title_another_work_gets_in_the_same_list_is_refused_for_both():
    plan = rt.plan_retitle(
        catalog(MISTBORN, book("Elantris", by=[SANDERSON])),
        also=[also(1, "The Final Empire"), also(2, "The Final Empire!")],
    )
    assert plan.changes == [] and left(plan) == {1: rt.TITLE_TAKEN, 2: rt.TITLE_TAKEN}
    assert len(rt.possible_duplicates(plan)) == 1


def test_the_name_of_a_series_the_book_is_a_later_volume_of_is_refused():
    """It would send a request for volume 1 to volume 2, as a title by hand would (`NOT_ITS_TITLE`)."""
    well = book("The Well of Ascension", link("Mistborn", "2"), by=[SANDERSON])
    assert left(rt.plan_retitle(catalog(well), also=[also(1, "Mistborn")])) == {1: rt.NOT_ITS_TITLE}


def test_a_work_nobody_is_credited_on_is_refused():
    nobody = (rt.WorkRow("Mistborn"), ())
    assert left(rt.plan_retitle(catalog(nobody), also=[also(1, "The Final Empire")])) == {1: rt.NO_CONTRIBUTOR}


def test_a_line_about_a_work_that_does_not_exist_refuses_the_plan():
    with pytest.raises(PlanError, match=str(uid(9))):
        rt.plan_retitle(catalog(MISTBORN), also=[also(9, "The Final Empire")])


def test_a_work_with_a_title_line_and_an_also_line_refuses_the_plan():
    """Renaming a book and adding a title to it are two reports, until a rename keeps its old title (slice 3)."""
    with pytest.raises(PlanError, match="two reports"):
        rt.plan_retitle(catalog(MISTBORN), [by_hand(1, "The Final Empire")], [also(1, "Mistborn: The Final Empire")])


def test_also_lines_refuse_the_plan_where_the_table_is_not_there():
    with pytest.raises(PlanError, match=alternative_titles.MIGRATION):
        rt.plan_retitle(replace(catalog(MISTBORN), alternatives_readable=False), also=LINES)
    # Without such a line the tool plans as it did before the migration.
    assert rt.plan_retitle(replace(catalog(MISTBORN), alternatives_readable=False)).changes == []


def test_a_rename_may_not_take_a_title_another_work_answers_to_as_an_alternative_title():
    """One rule everywhere: the existing operations count alternative titles as titles too."""
    labelled = book("The Final Empire (Mistborn, #1)", link("Mistborn", "1"), by=[SANDERSON])
    cat = with_alternatives(catalog(MISTBORN, labelled), w1=("The Final Empire",))
    plan = rt.plan_retitle(cat)
    assert left(plan) == {2: rt.TITLE_TAKEN} and plan.changes == []
    assert rt.plan_retitle(catalog(MISTBORN, labelled)).changes  # without it, the label goes


# --- another work's title in part, an omnibus, a volume in words (PR #402 review) ----------------------------------
#
# The lookup never cuts a subtitle, so `title_taken` alone let "The Well of Ascension" be added to "Mistborn" while
# "Mistborn: The Well of Ascension" is stored: after the apply every request for volume 2 would attach to volume 1.


def _refusal(plan: rt.Plan, n: int = 1) -> rt.LeftAlone:
    (item,) = [item for item in plan.left_alone if item.work_id == uid(n)]
    return item


@pytest.mark.parametrize(
    ("stored", "other", "held", "line"),
    [
        pytest.param("Mistborn", "Mistborn: The Well of Ascension", {}, "The Well of Ascension",
                     id="the part after another work's colon"),
        pytest.param("Mistborn", "Mistborn - The Well of Ascension", {}, "The Well of Ascension",
                     id="the part after another work's spaced dash"),
        pytest.param("Mistborn", "The Well of Ascension: Mistborn Book Two", {}, "The Well of Ascension",
                     id="the part before another work's colon"),
        pytest.param("Mistborn", "Mistborn: Secret History", {}, "Secret History", id="a novella's subtitle"),
        pytest.param("Mistborn", "The Well of Ascension", {}, "Mistborn: The Well of Ascension",
                     id="a part of the line is another work's whole title"),
        pytest.param("Mistborn", "Elantris", {"w2": ("Mistborn: The Hero of Ages",)}, "The Hero of Ages",
                     id="a part of another work's alternative title"),
        pytest.param("Mistborn", "Mistborn: The Well of Ascension (Mistborn, #2)", {}, "The Well of Ascension",
                     id="another work's title with its series cut"),
        pytest.param("Mistborn", "Mistborn: The Well of Ascension", {}, "The Well of Ascension: A Novel",
                     id="the line with a kind label the lookup drops"),
        pytest.param("Mistborn", "The Well of Ascension: A Novel", {}, "Mistborn: The Well of Ascension",
                     id="another work's title with a kind label the lookup drops"),
    ],
)  # fmt: skip
def test_a_title_that_is_part_of_another_works_title_is_refused_naming_it(stored, other, held, line):
    cat = with_alternatives(catalog(book(stored, by=[SANDERSON]), book(other, by=[SANDERSON])), **held)
    item = _refusal(rt.plan_retitle(cat, also=[also(1, line)]))
    assert item.reason == rt.PART_OF_ANOTHER and item.others == (uid(2),)
    assert str(uid(2)) in item.detail


@pytest.mark.parametrize(
    ("stored", "line"),
    [
        pytest.param("Mistborn: The Final Empire", "The Final Empire", id="the book's own subtitle"),
        pytest.param("The Final Empire", "Mistborn: The Final Empire", id="the book's title under its series"),
        pytest.param("Mistborn", "Mistborn: The Final Empire", id="Mistborn, as the owner's list has it"),
    ],
)
def test_the_books_own_parts_stay_allowed_beside_another_volume(stored, line):
    others = [book("Mistborn: The Well of Ascension", by=[SANDERSON]), book("The Hero of Ages", by=[SANDERSON])]
    (change,) = rt.plan_retitle(catalog(book(stored, by=[SANDERSON]), *others), also=[also(1, line)]).changes
    assert (change.kind, change.new, change.flags) == (rt.ALSO_TITLED, line, ())


@pytest.mark.parametrize(
    "line",
    [
        "The Mistborn Trilogy",
        "Mistborn Duology",
        "The Mistborn Quartet",
        "The Complete Mistborn",
        "The Mistborn Collection",
        "Collected Mistborn",
        "A Mistborn Anthology",
        "The Mistborn Saga",
        "Mistborn Box Set",
        "Mistborn Boxed Set",
        "Mistborn Omnibus",
        "Mistborn Books 1-3",
    ],
)
def test_a_word_of_a_set_of_books_is_refused(line):
    assert _refusal(rt.plan_retitle(catalog(MISTBORN), also=[also(1, line)])).reason == rt.DERIVATIVE


def test_a_set_word_the_stored_title_carries_is_no_reason():
    collected = book("The Collected Stories", by=["Grace Paley"])
    (change,) = rt.plan_retitle(catalog(collected), also=[also(1, "The Collected Stories of Grace Paley")]).changes
    assert change.new == "The Collected Stories of Grace Paley"


# What a volume said in words or in roman numerals does (each line one case):
#
# | Stored    | Line                                   | Links of the book | Another work         | Outcome            |
# |-----------|----------------------------------------|-------------------|----------------------|--------------------|
# | Mistborn  | Mistborn II                            | none              | none                 | refused, numbers   |
# | Mistborn  | Mistborn, Volume One                   | none              | none                 | refused, numbers   |
# | Mistborn  | Mistborn Book Two                      | Mistborn #1       | none                 | refused, numbers   |
# | Mistborn  | Mistborn Book One: The Final Empire    | none              | none                 | refused, numbers   |
# | Mistborn  | Mistborn Book One: The Final Empire    | Mistborn #1       | none                 | planned, flagged   |
# | Mistborn  | The Final Empire: Book One of Mistborn | none              | none                 | planned, flagged   |
# | Mistborn  | The Final Empire: Book One of Mistborn | Mistborn #1       | none                 | planned, flagged   |
# | Mistborn  | The Final Empire: Book One of Mistborn | Mistborn #2       | none                 | refused, numbers   |
# | Mistborn  | The Final Empire: Book One of Mistborn | none              | linked as Mistborn #1| refused, numbers   |
#
# A volume in words is the book's own only where its links say that place, or, with nothing stored to say
# otherwise, where it is written as a place in a series ("Book One of Mistborn"); then the owner reads a flag.
VOLUME_CASES = [
    ("Mistborn II", (), None, rt.NUMBERS),
    ("Mistborn, Volume One", (), None, rt.NUMBERS),
    ("Mistborn Book Two", (link("Mistborn", "1"),), None, rt.NUMBERS),
    ("Mistborn Book One: The Final Empire", (), None, rt.NUMBERS),
    ("Mistborn Book One: The Final Empire", (link("Mistborn", "1"),), None, "flagged"),
    ("The Final Empire: Book One of Mistborn", (), None, "flagged"),
    ("The Final Empire: Book One of Mistborn", (link("Mistborn", "1"),), None, "flagged"),
    ("The Final Empire: Book One of Mistborn", (link("Mistborn", "2"),), None, rt.NUMBERS),
    ("The Final Empire: Book One of Mistborn", (), link("Mistborn", "1"), rt.NUMBERS),
]


@pytest.mark.parametrize(("line", "links", "other_at", "outcome"), VOLUME_CASES)
def test_a_volume_in_words_or_roman_numerals_is_a_number(line, links, other_at, outcome):
    books = [book("Mistborn", *links, by=[SANDERSON])]
    if other_at is not None:
        books.append(book("The Well of Ascension", other_at, by=[SANDERSON]))
    plan = rt.plan_retitle(catalog(*books), also=[also(1, line)])
    if outcome == "flagged":
        (change,) = plan.changes
        assert change.new == line and any("volume 1" in flag for flag in change.flags)
    else:
        assert plan.changes == [] and _refusal(plan).reason == outcome


def test_a_volume_number_the_stored_title_carries_is_no_reason():
    rocky = book("Rocky II", by=["Sylvester Stallone"])
    assert rt.plan_retitle(catalog(rocky), also=[also(1, "Rocky II: The Novel")]).changes
    # And a lone "I" is a word, not a number.
    robot = book("I, Robot", by=["Isaac Asimov"])
    assert rt.plan_retitle(catalog(robot), also=[also(1, "I, Robot: The Stories")]).changes


# --- the file ----------------------------------------------------------------------------------------------------


def test_the_file_holds_title_lines_and_also_lines():
    content = f"""
# Mistborn, 2026-12-30
also {uid(1)} The Final Empire  # its title in the US
  also {str(uid(1)).upper()}   Mistborn:  The Final Empire # the reissues
title {uid(2)} C# in Depth  # a title may hold a # of its own
also {uid(3)} C# in Depth, Second Edition  # so may an alternative one
"""
    lines = rt.parse_lines(content)
    assert lines.corrections == (rt.Correction(uid(2), "C# in Depth", "a title may hold a # of its own"),)
    assert lines.also == (
        also(1, "The Final Empire", "its title in the US"),
        also(1, "Mistborn: The Final Empire", "the reissues"),
        also(3, "C# in Depth, Second Edition", "so may an alternative one"),
    )


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(f"also {uid(1)} The Final Empire  # why\nalso {uid(1)} the  final empire!  # again",
                     id="the same title listed twice"),
        pytest.param(f"also {uid(1)} The Final Empire", id="no reason"),
        pytest.param(f"also {uid(1)}  # no title", id="no title"),
        pytest.param(f"also {uid(1)} {'x' * 501}  # too long", id="too long"),
        pytest.param("also not-a-uuid The Final Empire  # why", id="not a work id"),
    ],
)  # fmt: skip
def test_an_also_line_the_file_cannot_mean_refuses(content):
    with pytest.raises(PlanError):
        rt.parse_lines(content)


def test_the_old_reader_of_the_file_refuses_an_also_line_rather_than_drop_it():
    with pytest.raises(PlanError, match="also"):
        rt.parse_corrections(f"also {uid(1)} The Final Empire  # why")


# --- the report ---------------------------------------------------------------------------------------------------


def _mistborn_plan() -> rt.Plan:
    return rt.plan_retitle(catalog(MISTBORN, book("Outlander ", by=["Diana Gabaldon"])), also=LINES)


def test_the_report_says_what_is_added_and_round_trips():
    plan = _mistborn_plan()
    text = rt.serialize_report(plan, **SAID)
    payload = json.loads(text)
    assert payload["summary"]["by_kind"] == {"drop_label": 0, "trim": 1, "set_title": 0, "also_titled": 2}
    assert payload["summary"]["corrections"] == {"lines": 2, "already_in_force": 0, "not_planned": 0}
    assert payload["inputs"]["also"] == [line.to_json() for line in LINES]
    (empire,) = [c for c in payload["changes"] if c["new_title"] == "The Final Empire"]
    assert empire == {
        "kind": "also_titled",
        "work_id": str(uid(1)),
        "old_title": "Mistborn",
        "new_title": "The Final Empire",
        "authors": [SANDERSON],
        "series_links_that_say_it": [],
        "why": "its title in the US and in most editions",
        "flags": [],
    }
    report = rt.parse_report(text)
    assert list(report.operations) == plan.operations()
    assert report.also == LINES and report.corrections == ()
    assert "user" not in text and "rating" not in text


def test_a_report_without_also_lines_is_written_as_before_and_old_reports_still_read():
    """The hash covers the inputs: an `also` key on every report would have broken the pin of every report written
    before #373, and so its undo."""
    plan = rt.plan_retitle(catalog(book("Outlander ", by=["Diana Gabaldon"])))
    payload = json.loads(rt.serialize_report(plan, **SAID))
    assert payload["inputs"] == {"corrections": []}
    assert rt.parse_report(json.dumps(payload)).also == ()


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r["inputs"]["also"][0].__setitem__(1, "Another Title"),
        lambda r: r["inputs"]["also"].pop(),
        lambda r: r["inputs"]["also"].append(["one"]),
        lambda r: r["operations"].append(list(r["operations"][0])),
        lambda r: next(op for op in r["operations"] if op[0] == "also_titled").__setitem__(3, "Elantris"),
    ],
)
def test_a_report_whose_also_lines_or_operations_were_edited_is_refused(edit):
    payload = json.loads(rt.serialize_report(_mistborn_plan(), **SAID))
    edit(payload)
    with pytest.raises(ReportError):
        rt.parse_report(json.dumps(payload))


def test_the_list_to_read_shows_the_added_titles_and_the_flag():
    """A made-up second book by another author, stored under its own title and linked as volume 1 of a series."""
    other = book("The Ember Crown", link("Ashfall", "1"), by=["Mara Ellison"])
    plan = rt.plan_retitle(catalog(MISTBORN, other), also=[*LINES, also(2, "Ashfall")])
    listed = rt.reading_list(plan, **SAID)
    section = listed.split("## Also found under")[1].split("## ")[0]
    assert (
        f"| Mistborn | The Final Empire | {SANDERSON} | its title in the US and in most editions |  | {uid(1)} |"
        in section
    )
    assert (
        "| The Ember Crown | Ashfall | Mara Ellison | the owner says so | also the name of its series Ashfall |"
        in section
    )
    assert "## Changes" in listed
    assert "The Final Empire" not in listed.split("## Changes")[1].split("## Also found under")[0]


def test_the_dry_run_summary_prints_every_title_added():
    out = rt.format_summary(_mistborn_plan(), "localhost:5432/catalog")
    assert "  [also_titled] 'Mistborn' also as 'The Final Empire'" in out
    assert "also_titled: 2" in out


# --- the gate ------------------------------------------------------------------------------------------------------


class _Session:
    """A catalog's titles, credits and alternative titles; answers the locks and what the apply and the undo send."""

    def __init__(self, cat: rt.Catalog, *, rows=(), table=True, refuses=(), short=False):
        self.titles = {w: work.title for w, work in cat.works.items()}
        self.credits = {w: work.contributors for w, work in cat.works.items()}
        self.rows = {(w, key): (title, sha) for w, key, title, sha in rows}
        self.table, self.refuses, self.short = table, refuses, short
        self.log: list[str] = []
        self.keys: list[str] = []
        self.inserted: list[dict] = []
        self.info = {alternative_titles.READABLE: table}

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        if "pg_try_advisory_xact_lock" in sql:
            self.log.append(f"try {params['namespace']}")
            return SimpleNamespace(scalar=lambda: params["namespace"] not in self.refuses)
        if "pg_advisory_xact_lock" in sql:
            self.log.append("creation lock")
            self.keys.append(params["k"])
            return None
        if sql.startswith(("SET LOCAL", "LOCK TABLE")):
            self.log.append(sql)
            return None
        compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
        if sql.startswith("INSERT INTO work_alternative_titles"):
            self.log.append("insert")
            done = []
            for row in _insert_rows(statement):
                self.inserted.append(row)
                if not self.short or not done:
                    self.rows[(row["work_id"], row["title_key"])] = (row["title"], row["report_sha256"])
                    done.append((row["work_id"], row["title_key"]))
            return SimpleNamespace(all=lambda: done)
        if sql.startswith("DELETE FROM work_alternative_titles"):
            self.log.append("delete")
            wanted = list(compiled.params.values())
            gone = []
            for work_id, title, sha in zip(*[iter(wanted)] * 3, strict=True):
                for (row_work, key), (row_title, row_sha) in list(self.rows.items()):
                    if (row_work, row_title, row_sha) == (work_id, title, sha):
                        del self.rows[(row_work, key)]
                        gone.append((work_id, title))
            return SimpleNamespace(all=lambda: gone)
        if "FROM work_alternative_titles" in sql:
            self.log.append("read back")
            rows = [(w, title, key, sha) for (w, key), (title, sha) in self.rows.items()]
            return SimpleNamespace(all=lambda: rows)
        if "FROM work_contributors" in sql and "work_contributors.work_id IN" in sql:
            self.log.append("credits")
            asked = set(compiled.params.values())
            rows = [(w, name) for w, names in self.credits.items() if w in asked for name in names]
            return SimpleNamespace(all=lambda: rows, __iter__=lambda: iter(rows))
        if sql.startswith("UPDATE works"):
            self.log.append("write")
            values = list(statement.compile(dialect=postgresql.dialect()).params.values())
            done = []
            for work_id, was, becomes in zip(*[iter(values)] * 3, strict=True):
                if self.titles.get(work_id) == was:
                    self.titles[work_id] = becomes
                    done.append((work_id,))
            return SimpleNamespace(all=lambda: done)
        self.log.append("titles")
        return SimpleNamespace(all=lambda: list(self.titles.items()))


def _insert_rows(statement) -> list[dict]:
    """The rows of a multi-row INSERT, from its parameters (`work_id_m0`, `title_m0`, ...)."""
    params = statement.compile(dialect=postgresql.dialect()).params
    count = sum(name.startswith("work_id_m") for name in params)
    return [{column: params[f"{column}_m{index}"] for column in alternative_titles.COLUMNS} for index in range(count)]


@pytest.fixture
def gate(monkeypatch):
    """`run(now, reviewed, session)`: an apply of a reviewed plan's report against another catalog."""
    monkeypatch.setattr(rt, "_require_schema", lambda _session: None)
    monkeypatch.setattr(rt, "load_readers", lambda _session: [])

    def run(now: rt.Catalog, reviewed: rt.Plan, session: _Session | None = None, *, sha: str = SHA):
        session = session or _Session(now)
        monkeypatch.setattr(rt, "load_catalog", lambda s: s.log.append("plan") or now)
        report = replace(rt.parse_report(rt.serialize_report(reviewed, **SAID)), sha256=sha, location="r.json")
        return rt.apply_report(session, report), session

    return run


def test_apply_takes_the_creation_locks_of_every_title_and_name_before_the_tables_then_plans_then_writes(gate):
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    _done, session = gate(plan.catalog, plan)

    assert [entry.split()[0] for entry in session.log] == (
        ["SET", "SET", "try", "try", "credits"] + ["creation"] * len(session.keys) + ["LOCK", "plan", "insert", "read"]
    )
    expected = alternative_titles.creation_lock_keys([line.title for line in LINES], [SANDERSON])
    assert session.keys == expected == sorted(set(expected))
    request = two_phase._creation_lock_keys("The Final Empire (Mistborn, #1)", "brandon sanderson")
    assert set(request) & set(session.keys)
    assert "work_series, work_alternative_titles IN SHARE ROW EXCLUSIVE MODE" in session.log[-4]
    assert {(row["work_id"], row["title"], row["source"], row["reason"]) for row in session.inserted} == {
        (uid(1), line.title, alternative_titles.OWNER_LIST, line.reason) for line in LINES
    }
    assert {(row["report_sha256"], row["report_location"]) for row in session.inserted} == {(SHA, "r.json")}
    assert {row["title_key"] for row in session.inserted} == {"final empire", "mistborn the final empire"}


def test_apply_takes_the_creation_locks_of_every_credited_name(gate):
    """A co-credited book: a request may name either contributor, so the apply waits on the keys of both."""
    cowritten = book("Mistborn", by=[SANDERSON, "Isaac Stewart"])
    plan = rt.plan_retitle(catalog(cowritten), also=LINES[:1])
    _done, session = gate(plan.catalog, plan)
    second = two_phase._creation_lock_keys("The Final Empire", "Isaac Stewart")
    assert set(second) <= set(session.keys)
    assert set(two_phase._creation_lock_keys("The Final Empire", SANDERSON)) <= set(session.keys)
    assert session.keys == alternative_titles.creation_lock_keys(["The Final Empire"], [SANDERSON, "Isaac Stewart"])


def test_apply_without_also_lines_takes_no_creation_lock_and_reads_no_credit(gate):
    plan = rt.plan_retitle(catalog(MISTBORN, book("Outlander ", by=["Diana Gabaldon"])))
    _done, session = gate(plan.catalog, plan)
    assert session.keys == [] and "credits" not in session.log and "insert" not in session.log


def test_before_the_migration_the_existing_operations_lock_and_apply_as_they_did(gate):
    """CLAUDE.md rule 11: no table of alternative titles, no line about one; the tables locked are the old ones."""
    plan = rt.plan_retitle(replace(catalog(book("Outlander ", by=["Diana Gabaldon"])), alternatives_readable=False))
    _done, session = gate(plan.catalog, plan, _Session(plan.catalog, table=False))
    (locked,) = [entry for entry in session.log if entry.startswith("LOCK")]
    assert locked.endswith("authors, works, work_contributors, series, work_series IN SHARE ROW EXCLUSIVE MODE")
    assert "read back" not in session.log and "insert" not in session.log


def test_an_apply_needs_the_reports_pin_to_record_where_a_title_came_from(gate):
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    session = _Session(plan.catalog)
    with pytest.raises(RepairRefusedError, match="SHA-256"):
        gate(plan.catalog, plan, session, sha="")
    assert "insert" not in session.log


@pytest.mark.parametrize(
    "moved",
    [
        pytest.param(lambda c: replace(c, works={**c.works, uid(7): book("The Final Empire", by=[SANDERSON])[0]}),
                     id="another work of the author takes the title"),
        pytest.param(lambda c: with_alternatives(replace(c, works={**c.works, uid(7): book("Elantris", by=[SANDERSON])[0]}),
                                                 w7=("The Final Empire",)),
                     id="another work takes it as an alternative title"),
        pytest.param(lambda c: with_alternatives(c, w1=("The Final Empire",)), id="the work has it already"),
        pytest.param(lambda c: replace(c, works={uid(1): replace(c.works[uid(1)], title="Mistborn Trilogy")}),
                     id="the stored title changed"),
        pytest.param(lambda c: replace(c, works={uid(1): replace(c.works[uid(1)], contributors=("Someone",))}),
                     id="the credits changed"),
        pytest.param(lambda c: replace(c, links={uid(1): (link("Mistborn", "1"),)}), id="the links changed"),
        pytest.param(lambda c: replace(c, works={}), id="the work is gone"),
    ],
)  # fmt: skip
def test_apply_refuses_on_any_drift_and_adds_nothing(gate, moved):
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    session = _Session(plan.catalog)
    with pytest.raises(RepairRefusedError):
        gate(moved(plan.catalog), plan, session)
    assert "insert" not in session.log and session.rows == {}


def test_apply_refuses_when_a_row_does_not_read_back(gate):
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    with pytest.raises(RepairRefusedError, match="1 alternative titles were added, not 2"):
        gate(plan.catalog, plan, _Session(plan.catalog, short=True))


def test_a_title_taken_since_is_drift_in_the_reviewed_direction(gate):
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    taken = replace(plan.catalog, works={**plan.catalog.works, uid(7): book("The Final Empire", by=[SANDERSON])[0]})
    with pytest.raises(DriftError, match="The Final Empire"):
        gate(taken, plan)


def test_undo_removes_exactly_the_titles_that_report_added():
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    report = replace(rt.parse_report(rt.serialize_report(plan, **SAID)), sha256=SHA, location="r.json")
    session = _Session(
        plan.catalog,
        rows=[
            (uid(1), "final empire", "The Final Empire", SHA),
            # Added again since by another report: not this report's to take away.
            (uid(1), "mistborn the final empire", "Mistborn: The Final Empire", "b" * 64),
            (uid(1), "mistborn era one", "Mistborn Era One", SHA),  # not in this report's operations
        ],
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rt, "_require_schema", lambda _session: None)
        undone = rt.undo_report(session, report)

    assert set(session.rows) == {(uid(1), "mistborn the final empire"), (uid(1), "mistborn era one")}
    assert undone.removed == ((uid(1), "The Final Empire"),)
    assert undone.not_removed == ((uid(1), "Mistborn: The Final Empire"),)
    assert "creation lock" not in session.log


def test_undo_removes_its_rows_by_the_title_written_even_when_the_fold_has_changed_since():
    """The undo matched on a key it folded again: had `fold_title` changed between the apply and the undo, nothing would
    have been removed and the undo would have said "not this report's" (PR #402 review). It matches on the title as
    the report wrote it."""
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES[:1])
    report = replace(rt.parse_report(rt.serialize_report(plan, **SAID)), sha256=SHA, location="r.json")
    session = _Session(plan.catalog, rows=[(uid(1), "the fold of an older day", "The Final Empire", SHA)])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rt, "_require_schema", lambda _session: None)
        undone = rt.undo_report(session, report)
    assert session.rows == {}
    assert (undone.removed, undone.not_removed) == (((uid(1), "The Final Empire"),), ())


def test_undo_of_also_lines_refuses_where_the_table_is_not_there():
    plan = rt.plan_retitle(catalog(MISTBORN), also=LINES)
    report = replace(rt.parse_report(rt.serialize_report(plan, **SAID)), sha256=SHA, location="r.json")
    session = _Session(plan.catalog, table=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rt, "_require_schema", lambda _session: None)
        with pytest.raises(RepairRefusedError, match=alternative_titles.MIGRATION):
            rt.undo_report(session, report)
    assert "delete" not in session.log


# --- the statements (executed in CI) ----------------------------------------------------------------------------


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
    return " ".join(str(compiled).split())


def test_the_insert_names_its_columns_and_returns_what_it_added():
    row = alternative_titles.NewTitle(uid(1), "The Final Empire", "final empire", "why", SHA, "r.json")
    sql = _sql(alternative_titles.insert_statement([row]))
    assert sql.startswith(
        "INSERT INTO work_alternative_titles (work_id, title, title_key, source, reason, report_sha256, "
        "report_location) VALUES ("
    )
    assert sql.endswith("RETURNING work_alternative_titles.work_id, work_alternative_titles.title_key")
    assert "ON CONFLICT" not in sql  # a row that is there already is a fault, and rolls the apply back


def test_the_delete_names_the_report_that_added_the_row():
    sql = _sql(alternative_titles.delete_statement([(uid(1), "The Final Empire", SHA)]))
    assert sql == (
        "DELETE FROM work_alternative_titles WHERE (work_alternative_titles.work_id, work_alternative_titles.title, "
        "work_alternative_titles.report_sha256) IN ((%(param_1_1_1)s, %(param_1_1_2)s, %(param_1_1_3)s)) "
        "RETURNING work_alternative_titles.work_id, work_alternative_titles.title"
    )


def test_the_credits_read_for_the_locks_names_its_columns():
    assert _sql(rt.credited_names_select([uid(1)])) == (
        "SELECT work_contributors.work_id, authors.name FROM work_contributors "
        "JOIN authors ON authors.id = work_contributors.author_id "
        "WHERE work_contributors.work_id IN (%(work_id_1_1)s::UUID)"
    )


def test_the_read_back_names_its_columns():
    assert _sql(alternative_titles.rows_select([uid(1)])) == (
        "SELECT work_alternative_titles.work_id, work_alternative_titles.title, work_alternative_titles.title_key, "
        "work_alternative_titles.report_sha256 FROM work_alternative_titles "
        "WHERE work_alternative_titles.work_id IN (%(work_id_1_1)s::UUID)"
    )
