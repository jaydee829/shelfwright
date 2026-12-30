"""The trope clean-up's move without a database (GH #377, ADR-135 amendment): a genre-named row's justified links
are added to a properly named trope and the row is then removed as the clean-up removes one. Parsing the two
files, every refusal, the report's per-link operations, drift at apply, and the undo's choice of links.
The real command-line round trip against Postgres is in test/integration/test_trope_cleanup_moves_db.py."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from agentic_librarian.etl import trope_cleanup as tc
from agentic_librarian.etl.merge_repair import DriftError, PlanError, RepairRefusedError, ReportError
from agentic_librarian.trope_vocab import service

GENERATED = "2026-12-30T12:00:00+00:00"
DATABASE = "localhost:5432/test"


class Shelf:
    """A catalog whose links carry their text, as a move plan reads them."""

    def __init__(self) -> None:
        self.tropes: dict[UUID, tc.TropeFacts] = {}
        self.works: dict[UUID, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        self.titles: dict[UUID, str] = {}
        self.details: list[tc.LinkDetail] = []

    def works_with(self, count: int, *, genres=(), moods=(), prefix="Book") -> list[UUID]:
        ids = []
        for _n in range(count):
            work_id = uuid4()
            self.works[work_id] = (tuple(genres), tuple(moods))
            self.titles[work_id] = f"{prefix} {len(self.titles) + 1:03d}"
            ids.append(work_id)
        return ids

    def trope(self, name: str, *, status="approved", description="d", embedded=True) -> UUID:
        trope_id = uuid4()
        self.tropes[trope_id] = tc.TropeFacts(trope_id, name, status, None, description, embedded)
        return trope_id

    def link(self, trope_id: UUID, work_ids, *, why: str | None = "It happens in the book.", score=0.8) -> None:
        for work_id in work_ids:
            self.details.append(tc.LinkDetail(trope_id, work_id, score, why, self.titles[work_id]))

    def unlink(self, trope_id: UUID, work_id: UUID) -> None:
        self.details = [d for d in self.details if (d.trope_id, d.work_id) != (trope_id, work_id)]

    def catalog(self) -> tc.Catalog:
        links = [(d.trope_id, d.work_id, d.justification is not None) for d in self.details]
        details: dict[UUID, list[tc.LinkDetail]] = {}
        for d in self.details:
            details.setdefault(d.trope_id, []).append(d)
        return tc.Catalog(dict(self.tropes), dict(self.works), links, {k: tuple(v) for k, v in details.items()})


def _dystopian() -> tuple[Shelf, dict[str, UUID], list[UUID]]:
    """ "Dystopian" holds three justified links, one blank and one unjustified; a genre on ten works."""
    shelf = Shelf()
    works = shelf.works_with(10, genres=["Dystopian", "Science Fiction"])
    other = shelf.works_with(3, genres=["Thriller", "Science Fiction"])
    ids = {"Dystopian": shelf.trope("Dystopian", description="An oppressive, controlled society.")}
    ids["Found Family"] = shelf.trope("Found Family")
    shelf.link(ids["Dystopian"], works[:2], why="The state watches every citizen.")
    shelf.link(ids["Dystopian"], other[:1], why="A council rules the domes.", score=0.6)
    shelf.link(ids["Dystopian"], works[2:3], why="   ")
    shelf.link(ids["Dystopian"], works[3:4], why=None)
    shelf.link(ids["Found Family"], works + other)
    return shelf, ids, works + other


def _inputs(text: str, leave: str = "", min_works: int = 10) -> dict:
    return tc.moves_inputs(tc.parse_moves(text), tc.parse_leave(leave), min_works)


def _plan(shelf: Shelf, text: str = "Dystopian => Oppressive Society", leave: str = "") -> tc.Plan:
    return tc.make_plan(shelf.catalog(), _inputs(text, leave))


# --- the two files --------------------------------------------------------------------------------------


def test_the_moves_file_reads_source_target_and_an_optional_description_and_skips_comments():
    text = "# the owner's three\n\nSlow Paced => Slow-Burn Romance\nDystopian=>Oppressive Society | A state that rules every life.\n"
    assert tc.parse_moves(text) == (
        {"source": "Slow Paced", "target": "Slow-Burn Romance", "description": None},
        {"source": "Dystopian", "target": "Oppressive Society", "description": "A state that rules every life."},
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("Dystopian -> Oppressive Society", "line 1: not 'Source name => Target name'", id="no-arrow"),
        pytest.param("Dystopian => A => B", "line 1: more than one '=>'", id="two-arrows"),
        pytest.param(" => Oppressive Society", "line 1: no source name", id="no-source"),
        pytest.param("Dystopian =>  | words", "line 1: no target name", id="no-target"),
        pytest.param("Dystopian => Oppressive Society |  ", "line 1: an empty description", id="empty-description"),
        pytest.param("Dystopian => X\nDystopian => X", "line 2: the same as line 1", id="duplicate-line"),
        pytest.param("# nothing yet\n", "names no move", id="empty"),
    ],
)
def test_a_malformed_moves_file_refuses_and_names_the_line(text, message):
    with pytest.raises(PlanError, match=message):
        tc.parse_moves(text)


def test_every_malformed_line_is_named_at_once():
    with pytest.raises(PlanError) as refused:
        tc.parse_moves("a -> b\nc => d => e\n")
    assert "line 1" in str(refused.value) and "line 2" in str(refused.value)


def test_the_leave_file_takes_a_tab_or_a_bar_between_the_source_and_the_work():
    first, second = uuid4(), uuid4()
    assert tc.parse_leave(f"# struck by the owner\nDystopian\t{first}\nSlow Paced | {second}\n") == (
        {"source": "Dystopian", "work_id": str(first)},
        {"source": "Slow Paced", "work_id": str(second)},
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("Dystopian", "line 1: not 'source name<TAB or |>work id'", id="no-separator"),
        pytest.param("Dystopian | not-a-uuid", "line 1: 'not-a-uuid' is not a work id", id="not-a-uuid"),
        pytest.param("Dystopian | {w}\nDystopian\t{w}", "line 2: the same as line 1", id="twice"),
    ],
)
def test_a_malformed_leave_file_refuses(text, message):
    with pytest.raises(PlanError, match=message):
        tc.parse_leave(text.replace("{w}", str(UUID(int=5))))


# --- what the catalog refuses ---------------------------------------------------------------------------


def _refused(shelf: Shelf, text: str, leave: str = "") -> str:
    with pytest.raises(PlanError) as refused:
        _plan(shelf, text, leave)
    return str(refused.value)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("Dystopain => Oppressive Society", "no trope is named 'Dystopain'", id="unknown-source"),
        pytest.param("dystopian => Oppressive Society", "differs from 'Dystopian'", id="source-case-only"),
        pytest.param("Gone Word => Oppressive Society", "'Gone Word' is rejected", id="source-not-approved"),
        pytest.param("Dystopian => Old Name", "target 'Old Name' is rejected", id="target-rejected"),
        pytest.param("Dystopian => Waiting Name", "target 'Waiting Name' is proposed", id="target-proposed"),
        pytest.param("Dystopian => Science Fiction", "a genre or mood on 13 works", id="target-is-a-genre"),
        pytest.param("Dystopian => DYSTOPIAN!", "the same as its source", id="target-is-the-source"),
        pytest.param("Dystopian => found family", "differs from the existing trope 'Found Family'", id="near-existing"),
        pytest.param("Dystopian => oppressive society", "is not a clean trope name", id="shape-lowercase"),
        pytest.param("Dystopian => Oppressive  Society", "is not a clean trope name", id="shape-spaces"),
        pytest.param("Dystopian => Found Family | new words", "already exists", id="description-for-existing"),
        pytest.param(
            "Dystopian => Oppressive Society\nSlow Paced => Oppressive society!",
            "the same target as move 1 spelled another way",
            id="two-spellings-of-one-target",
        ),
        pytest.param(
            "Dystopian => Slow Paced\nSlow Paced => Slow-Burn Romance", "is itself moved by move 2", id="a-chain"
        ),
        pytest.param(
            "Dystopian => Oppressive Society\nDystopian => Controlled State", "listed twice", id="source-twice"
        ),
    ],
)
def test_a_move_the_catalog_cannot_take_refuses_the_whole_plan(text, message):
    shelf, ids, works = _dystopian()
    shelf.trope("Gone Word", status="rejected")
    shelf.trope("Old Name", status="rejected")
    shelf.trope("Waiting Name", status="proposed")
    shelf.link(shelf.trope("Slow Paced"), works[:1])
    assert message in _refused(shelf, text)


def test_every_problem_of_a_plan_is_named_at_once():
    shelf, _ids, _works = _dystopian()
    message = _refused(shelf, "Dystopain => Oppressive Society\nFound Family => Science Fiction")
    assert "no trope is named 'Dystopain'" in message and "a genre or mood on 13 works" in message


def test_a_leave_line_for_a_work_the_source_does_not_link_refuses():
    shelf, _ids, works = _dystopian()
    stranger = shelf.works_with(1)[0]
    message = _refused(shelf, "Dystopian => Oppressive Society", f"Dystopian | {stranger}\nRomance | {works[0]}")
    assert f"'Dystopian' links no work {stranger}" in message
    assert "'Romance' is not a source of the moves file" in message


def test_a_source_without_an_embedding_is_refused_because_its_undo_would_need_one():
    shelf, ids, _works = _dystopian()
    old = shelf.tropes[ids["Dystopian"]]
    shelf.tropes[old.id] = tc.TropeFacts(old.id, old.name, old.status, None, old.description, False)
    assert "no embedding" in _refused(shelf, "Dystopian => Oppressive Society")


# --- the plan's rows ------------------------------------------------------------------------------------


def test_a_move_plans_every_justified_link_and_leaves_the_rest_with_why():
    shelf, ids, works = _dystopian()
    plan = _plan(shelf)
    (row,) = plan.rows
    assert (row.operation, row.trope_id, row.name, row.links, row.justified_links) == (
        "remove",
        str(ids["Dystopian"]),
        "Dystopian",
        5,
        4,  # the stored rule (justification IS NOT NULL) counts the blank one; the move does not
    )
    assert plan.targets == [
        {
            "name": "Oppressive Society",
            "trope_id": None,
            "new": True,
            "status": None,
            "description": "An oppressive, controlled society.",
            "has_embedding": False,
            "links": 0,
        }
    ]
    by_work = {UUID(link["work_id"]): link for link in plan.links}
    assert len(plan.links) == 5
    moved = {w for w, link in by_work.items() if link["action"] == "move"}
    assert moved == {works[0], works[1], works[10]}
    assert by_work[works[2]]["why"] == by_work[works[3]]["why"] == "unjustified"
    council = by_work[works[10]]
    assert council == {
        "action": "move",
        "why": None,
        "work_id": str(works[10]),
        "title": shelf.titles[works[10]],
        "source_trope_id": str(ids["Dystopian"]),
        "source_name": "Dystopian",
        "target_trope_id": None,
        "target_name": "Oppressive Society",
        "justification": "A council rules the domes.",
        "relevance_score": 0.6,
    }


def test_the_owners_leave_list_and_a_work_already_on_an_existing_target_stay_behind():
    shelf, ids, works = _dystopian()
    target = shelf.trope("Oppressive Society", description="Already here.")
    shelf.link(target, works[1:2], why="Its own words.")
    plan = _plan(shelf, "Dystopian => Oppressive Society", f"Dystopian\t{works[0]}")
    by_work = {UUID(link["work_id"]): link for link in plan.links}
    assert by_work[works[0]]["why"] == "on_the_leave_list"
    assert by_work[works[1]]["why"] == "already_on_the_target"
    assert [w for w, link in by_work.items() if link["action"] == "move"] == [works[10]]
    assert by_work[works[10]]["target_trope_id"] == str(target)
    assert plan.targets == [
        {
            "name": "Oppressive Society",
            "trope_id": str(target),
            "new": False,
            "status": "approved",
            "description": "Already here.",
            "has_embedding": True,
            "links": 1,
        }
    ]


def test_two_sources_into_one_target_move_a_shared_work_once():
    shelf, ids, works = _dystopian()
    slow = shelf.trope("Slow Paced")
    shelf.link(slow, works[:1], why="Society crushes the lovers slowly.")
    plan = _plan(shelf, "Dystopian => Oppressive Society\nSlow Paced => Oppressive Society")
    on_first = [link for link in plan.links if link["work_id"] == str(works[0])]
    assert sorted((link["source_name"], link["action"], link["why"]) for link in on_first) == [
        ("Dystopian", "move", None),
        ("Slow Paced", "leave", "already_moved_here_by_this_plan"),
    ]


def test_the_description_given_for_a_new_target_wins_over_the_sources():
    shelf, _ids, _works = _dystopian()
    plan = _plan(shelf, "Dystopian => Oppressive Society | A state that rules every life.")
    assert plan.targets[0]["description"] == "A state that rules every life."


def test_works_left_bare_count_the_moved_links_as_present():
    shelf = Shelf()
    works = shelf.works_with(3, genres=["Dystopian"])
    dystopian = shelf.trope("Dystopian")
    shelf.link(dystopian, works[:2], why="Watched.")
    shelf.link(dystopian, works[2:], why=None)
    plan = _plan(shelf)
    # The two justified links land on the new trope; the third work had only the unjustified link.
    assert plan.left_without_trope == (str(works[2]),)


# --- the report -----------------------------------------------------------------------------------------


def _report(shelf: Shelf, text: str = "Dystopian => Oppressive Society", leave: str = "") -> tc.Report:
    plan = _plan(shelf, text, leave)
    return tc.parse_report(tc.serialize_report(plan, generated_at=GENERATED, database=DATABASE))


def test_a_move_report_reads_back_with_its_targets_and_links():
    shelf, _ids, _works = _dystopian()
    plan = _plan(shelf)
    text = tc.serialize_report(plan, generated_at=GENERATED, database=DATABASE)
    payload = json.loads(text)
    assert payload["inputs"]["rule"] == "moves" and payload["summary"]["links_moved"] == 3
    assert payload["summary"]["links_left"] == 2 and payload["summary"]["new_targets"] == 1
    report = tc.parse_report(text)
    assert list(report.targets) == plan.targets and list(report.links) == plan.links


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda p: p["links"][0].update(justification="Edited."), id="a-justification"),
        pytest.param(lambda p: p["links"][0].update(action="leave"), id="an-action"),
        pytest.param(lambda p: p["targets"][0].update(name="Other Name"), id="a-target"),
        pytest.param(lambda p: p["links"].pop(), id="a-link-dropped"),
        pytest.param(lambda p: p["inputs"]["leave"].append({"source": "Dystopian", "work_id": "x"}), id="leave"),
    ],
)
def test_an_edited_move_report_is_refused(change):
    shelf, _ids, _works = _dystopian()
    payload = json.loads(tc.serialize_report(_plan(shelf), generated_at=GENERATED, database=DATABASE))
    change(payload)
    with pytest.raises(ReportError, match="edited after it was written"):
        tc.parse_report(json.dumps(payload))


def test_a_link_with_an_unknown_action_is_refused_even_with_its_fingerprint_recomputed():
    shelf, _ids, _works = _dystopian()
    payload = json.loads(tc.serialize_report(_plan(shelf), generated_at=GENERATED, database=DATABASE))
    payload["links"][0]["action"] = "delete"
    rows = [tc.Row.from_json(r) for r in payload["rows"]]
    payload["fingerprint"] = tc.fingerprint(
        payload["inputs"], rows, payload["works_left_without_an_approved_trope"], payload["targets"], payload["links"]
    )
    with pytest.raises(ReportError, match="action 'delete'"):
        tc.parse_report(json.dumps(payload))


def test_a_removal_reports_fingerprint_is_what_it_was_before_moves_existed():
    """The 37 removed on production are undone by their report: its fingerprint must still verify."""
    shelf, _ids, _works = _dystopian()
    plan = tc.make_plan(shelf.catalog(), tc.list_inputs(("Dystopian",)))
    payload = json.loads(tc.serialize_report(plan, generated_at=GENERATED, database=DATABASE))
    assert "targets" not in payload and "links" not in payload
    import hashlib

    canonical = json.dumps(
        {
            "inputs": payload["inputs"],
            "rows": payload["rows"],
            "works_left_without_an_approved_trope": payload["works_left_without_an_approved_trope"],
        },
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
    )
    assert payload["fingerprint"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_the_table_lists_every_link_with_its_book_and_justification():
    shelf, ids, works = _dystopian()
    plan = _plan(shelf, "Dystopian => Oppressive Society", f"Dystopian\t{works[1]}")
    text = tc.reading_list(plan, generated_at=GENERATED, database=DATABASE, report_sha256="f" * 64)
    assert f"Report SHA-256: `{'f' * 64}`" in text.splitlines()[2]
    assert (
        f"| Dystopian | Oppressive Society (new) | {shelf.titles[works[0]]} | The state watches every citizen. | move |"
        in text
    )
    assert (
        f"| {shelf.titles[works[1]]} | The state watches every citizen. | leave | on the leave list | {works[1]} |"
        in text
    )
    assert "| leave | unjustified |" in text
    assert "Works left with no approved trope: 0" in text


# --- drift at apply -------------------------------------------------------------------------------------


def _drift(report: tc.Report, shelf: Shelf) -> str:
    with pytest.raises(DriftError) as refused:
        tc.check_apply(report, shelf.catalog())
    return str(refused.value)


def test_the_catalog_as_planned_is_no_drift():
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    assert [row.name for row in tc.check_apply(report, shelf.catalog())] == ["Dystopian"]


def test_a_link_added_to_the_source_since_the_plan_is_drift():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    shelf.link(ids["Dystopian"], works[5:6], why="A new import's words.")
    message = _drift(report, shelf)
    assert f"link now planned, not in the report: 'Dystopian' on {works[5]}" in message


def test_a_link_gone_since_the_plan_is_drift():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    shelf.unlink(ids["Dystopian"], works[0])
    assert f"link in the report, gone now: 'Dystopian' on {works[0]}" in _drift(report, shelf)


def test_a_justification_edited_since_the_plan_is_drift():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    shelf.unlink(ids["Dystopian"], works[0])
    shelf.link(ids["Dystopian"], works[:1], why="Rewritten words.")
    message = _drift(report, shelf)
    assert "justification: 'The state watches every citizen.' -> 'Rewritten words.'" in message


def test_the_target_created_by_someone_else_since_the_plan_is_drift():
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    shelf.trope("Oppressive Society")
    message = _drift(report, shelf)
    assert "target 'Oppressive Society'" in message and "new: True -> False" in message


def test_an_existing_target_changed_or_linked_since_the_plan_is_drift():
    shelf, _ids, works = _dystopian()
    target = shelf.trope("Oppressive Society", description="Already here.")
    report = _report(shelf)
    shelf.link(target, works[0:1], why="Its own words.")
    message = _drift(report, shelf)
    assert "links: 0 -> 1" in message and "already_on_the_target" in message


def test_the_source_renamed_since_the_plan_is_drift():
    shelf, ids, _works = _dystopian()
    report = _report(shelf)
    old = shelf.tropes[ids["Dystopian"]]
    shelf.tropes[old.id] = tc.TropeFacts(old.id, "Dystopia", old.status, None, old.description, True)
    assert "the inputs no longer resolve" in _drift(report, shelf)


# --- undo -----------------------------------------------------------------------------------------------


def _applied(report: tc.Report, shelf: Shelf) -> tuple[dict[UUID, tuple[str, str, str]], UUID]:
    """The catalog as the apply leaves it: the new target, the moved links, the source removed."""
    target_id = shelf.trope("Oppressive Society", description=report.targets[0]["description"])
    for link in report.links:
        if link["action"] == "move":
            shelf.link(target_id, [UUID(link["work_id"])], why=link["justification"], score=link["relevance_score"])
    last: dict[UUID, tuple[str, str, str]] = {}
    for row in report.rows:
        old = shelf.tropes[UUID(row.trope_id)]
        shelf.tropes[old.id] = tc.TropeFacts(old.id, old.name, "rejected", None, old.description, True)
        last[old.id] = ("remove", "owner", tc.removal_reason(report))
    last[target_id] = ("accept", "owner", tc.creation_reason(report))
    return last, target_id


def test_the_undo_takes_back_exactly_the_moved_links_and_the_target_it_created():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    plan = tc.check_undo_moves(report, shelf.catalog(), last)
    assert [row.name for row in plan.sources] == ["Dystopian"]
    assert sorted(UUID(link["work_id"]) for link in plan.links) == sorted([works[0], works[1], works[10]])
    assert all(link["target_trope_id"] == str(target_id) for link in plan.links)
    assert plan.targets_removed == [("Oppressive Society", str(target_id))]
    assert plan.targets_kept == [] and plan.left == []


def test_the_undo_never_takes_a_link_the_target_gained_since_and_then_keeps_the_target():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    shelf.link(target_id, works[7:8], why="A scout's own words, later.")
    plan = tc.check_undo_moves(report, shelf.catalog(), last)
    assert works[7] not in {UUID(link["work_id"]) for link in plan.links} and len(plan.links) == 3
    assert plan.targets_removed == []
    assert plan.targets_kept == [("Oppressive Society", str(target_id), "it holds 1 links this undo does not take")]


def test_the_undo_leaves_a_moved_link_whose_text_changed_and_says_so():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    shelf.unlink(target_id, works[0])
    shelf.link(target_id, works[:1], why="Edited by hand.")
    plan = tc.check_undo_moves(report, shelf.catalog(), last)
    assert works[0] not in {UUID(link["work_id"]) for link in plan.links}
    assert any(str(works[0]) in what and "changed since the apply" in why for what, why in plan.left)
    assert plan.targets_removed == []  # it still holds the edited link


def test_the_undo_leaves_a_move_whose_source_was_accepted_by_hand():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    last, _target_id = _applied(report, shelf)
    last[ids["Dystopian"]] = ("accept", "owner", "Back by hand.")
    with pytest.raises(RepairRefusedError, match="nothing of the report can be undone"):
        tc.check_undo_moves(report, shelf.catalog(), last)


def test_the_undo_leaves_a_target_whose_last_decision_is_not_this_reports_creation():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    last[target_id] = ("accept", "owner", "Someone else's accept.")
    with pytest.raises(RepairRefusedError, match="not this report's creation"):
        tc.check_undo_moves(report, shelf.catalog(), last)


def test_the_undo_cross_checks_the_applied_record_and_refuses_one_that_differs():
    shelf, ids, works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    record = tc.applied_moves_record(report, {"Oppressive Society": target_id})
    assert tc.check_undo_moves(report, shelf.catalog(), last, record).links
    bad = dict(record, targets_created=[{"name": "Oppressive Society", "trope_id": str(uuid4())}])
    with pytest.raises(RepairRefusedError, match="applied record"):
        tc.check_undo_moves(report, shelf.catalog(), last, bad)
    fewer = dict(record, links_added=record["links_added"][1:])
    with pytest.raises(RepairRefusedError, match="applied record"):
        tc.check_undo_moves(report, shelf.catalog(), last, fewer)


def test_the_undo_of_an_existing_target_removes_only_the_links_and_keeps_the_target():
    shelf, ids, works = _dystopian()
    target = shelf.trope("Oppressive Society", description="Already here.")
    shelf.link(target, works[5:6], why="Its own words.")
    report = _report(shelf)
    for link in report.links:
        if link["action"] == "move":
            shelf.link(target, [UUID(link["work_id"])], why=link["justification"], score=link["relevance_score"])
    old = shelf.tropes[ids["Dystopian"]]
    shelf.tropes[old.id] = tc.TropeFacts(old.id, old.name, "rejected", None, old.description, True)
    last = {old.id: ("remove", "owner", tc.removal_reason(report))}
    plan = tc.check_undo_moves(report, shelf.catalog(), last)
    assert len(plan.links) == 3 and works[5] not in {UUID(link["work_id"]) for link in plan.links}
    assert plan.targets_removed == [] and plan.targets_kept == []


def test_the_reasons_name_the_report_and_fit_the_log():
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    for reason in (tc.removal_reason(report), tc.creation_reason(report), tc.undo_reason(report)):
        assert f"report {report.fingerprint[:16]}" in reason and len(reason) <= service.REASON_MAX
    assert len({tc.removal_reason(report), tc.creation_reason(report)}) == 2


# --- the apply: the embedding before any lock, and the order of statements --------------------------------


class _Result:
    def __init__(self, statement: str = "") -> None:
        self.statement = statement

    def scalar(self):
        return "on" if "transaction_read_only" in self.statement else True

    def scalar_one(self):
        return datetime(2026, 12, 30, tzinfo=UTC)


class _RecordingSession:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def execute(self, statement, params=None):
        self.events.append(" ".join(str(statement).split()))
        return _Result(self.events[-1])

    def rollback(self) -> None:
        self.events.append("ROLLBACK")


class _RecordingManager:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)

    @contextmanager
    def get_session(self):
        self.events.append("SESSION")
        yield _RecordingSession(self.events)
        self.events.append("COMMIT")


_APPLY = ["apply", "--report", "r.json", "--expect-report-sha256", "a" * 64, "--backup-id", "1797247701269"]


def _wire(monkeypatch, events: list[str]) -> tc.Report:
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    monkeypatch.setattr(tc, "_reviewed", lambda db_manager, args: (report, "a" * 64))
    monkeypatch.setattr(tc, "_refuse_taken", lambda where: None)
    monkeypatch.setattr(tc, "load_catalog", lambda session: events.append("LOAD") or shelf.catalog())
    monkeypatch.setattr(tc, "add_details", lambda session, catalog, inputs: catalog)
    monkeypatch.setattr(tc, "load_link_rows", lambda session: events.append("LINKS") or set())
    monkeypatch.setattr(
        tc,
        "_create_targets",
        lambda session, report, embeddings: events.append("CREATE") or {"Oppressive Society": uuid4()},
    )
    monkeypatch.setattr(tc, "_add_links", lambda session, report, ids: events.append("ADD"))
    monkeypatch.setattr(tc.service, "remove", lambda session, trope_id, reason: events.append("REMOVE"))
    monkeypatch.setattr(tc, "_read_back_moves", lambda *args: events.append("READ BACK"))
    monkeypatch.setattr(tc, "_record", lambda where, payload: events.append("RECORD"))
    return report


def test_the_apply_embeds_the_new_target_before_the_session_then_locks_writes_and_reads_back(monkeypatch, capsys):
    events: list[str] = []
    _wire(monkeypatch, events)
    monkeypatch.setattr(
        tc, "embed_name", lambda name: events.append(f"EMBED {name}") or [0.1] * service.EMBEDDING_DIMENSIONS
    )
    assert tc.main(_APPLY, db_manager=_RecordingManager(events)) == 0

    def at(predicate) -> int:
        return next(i for i, event in enumerate(events) if predicate(event))

    embed = at(lambda e: e == "EMBED Oppressive Society")
    tool = at(lambda e: "trope-cleanup-apply" in e)
    decisions = at(lambda e: e.startswith("SELECT pg_advisory_xact_lock("))
    tables = at(lambda e: e.startswith("LOCK TABLE"))
    assert embed < at(lambda e: e == "SESSION") < tool < decisions < tables < at(lambda e: e == "LOAD")
    assert events[-7:] == ["LINKS", "CREATE", "ADD", "REMOVE", "READ BACK", "COMMIT", "RECORD"]
    assert "APPLIED, and read back as written" in capsys.readouterr().out


@pytest.mark.parametrize(
    "embedder",
    [
        pytest.param(lambda name: (_ for _ in ()).throw(ValueError("GEMINI_API_KEY is not set")), id="no-key"),
        pytest.param(lambda name: [0.1] * 3, id="wrong-size"),
    ],
)
def test_an_embedding_that_cannot_be_made_refuses_before_any_session(monkeypatch, capsys, embedder):
    events: list[str] = []
    _wire(monkeypatch, events)
    monkeypatch.setattr(tc, "embed_name", embedder)
    assert tc.main(_APPLY, db_manager=_RecordingManager(events)) == 1
    out = capsys.readouterr().out
    assert "REFUSED" in out and "Oppressive Society" in out and "nothing was changed" in out
    assert "SESSION" not in events


def test_an_existing_target_needs_no_embedding(monkeypatch):
    shelf, _ids, _works = _dystopian()
    shelf.trope("Oppressive Society")
    report = _report(shelf)
    monkeypatch.setattr(tc, "embed_name", lambda name: pytest.fail("no call for an existing target"))
    assert tc.embed_new_targets(report) == {}


# --- the command line -----------------------------------------------------------------------------------


def test_plan_takes_moves_alone_and_leave_only_with_moves(tmp_path, capsys):
    with pytest.raises(SystemExit):
        tc.build_parser().parse_args(["plan", "--report", "r.json", "--moves", "m", "--list", "l"])
    leave = tmp_path / "leave.txt"
    leave.write_text("", encoding="utf-8")
    listed = tmp_path / "list.txt"
    listed.write_text("Dystopian\n", encoding="utf-8")

    class NoDatabase:
        engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)

        def get_session(self):  # pragma: no cover - must not be reached
            raise AssertionError("a refused plan opened a session")

    argv = ["plan", "--list", str(listed), "--leave", str(leave), "--report", str(tmp_path / "p.json")]
    assert tc.main(argv, db_manager=NoDatabase()) == 1
    assert "--leave goes with --moves" in capsys.readouterr().out


# --- PostgreSQL statements (executed in test_trope_cleanup_moves_db.py) ----------------------------------


def test_the_undo_deletes_exactly_the_named_pairs():
    from sqlalchemy.dialects import postgresql

    sql = str(tc.delete_links_statement([(uuid4(), uuid4()), (uuid4(), uuid4())]).compile(dialect=postgresql.dialect()))
    assert sql.startswith("DELETE FROM work_tropes WHERE (work_tropes.work_id, work_tropes.trope_id) IN (")
    assert "__[POSTCOMPILE_param_1]" in sql or "%(param_1" in sql


def test_the_details_query_reads_score_text_and_title_of_the_named_tropes_only():
    from sqlalchemy.dialects import postgresql

    sql = " ".join(str(tc.link_details_select([uuid4()]).compile(dialect=postgresql.dialect())).split())
    assert sql.startswith(
        "SELECT work_tropes.trope_id, work_tropes.work_id, work_tropes.relevance_score, work_tropes.justification, "
        "works.title FROM work_tropes JOIN works ON works.id = work_tropes.work_id WHERE work_tropes.trope_id IN"
    )


@pytest.mark.parametrize(("works", "refused"), [(10, True), (9, False)])
def test_a_target_is_refused_from_the_threshold_on_exactly_as_the_rule_selects(works, refused):
    shelf, _ids, _works = _dystopian()
    shelf.works_with(works, moods=["Bleak"])
    if refused:
        assert "a genre or mood on 10 works" in _refused(shelf, "Dystopian => Bleak")
    else:
        assert _plan(shelf, "Dystopian => Bleak").targets[0]["name"] == "Bleak"


# --- review of #406: a source given by its id is checked as the trope it resolves to ------------------------


def test_a_source_given_by_id_that_moves_into_itself_is_refused():
    shelf, _ids, works = _dystopian()
    slow = shelf.trope("Slow Paced")
    shelf.link(slow, works[:1])
    message = _refused(shelf, f"{slow} => Slow Paced")
    assert "move 1: target 'Slow Paced' is the same as its source after folding" in message


def test_a_chain_into_a_source_given_by_id_is_refused():
    shelf, _ids, works = _dystopian()
    slow = shelf.trope("Slow Paced")
    shelf.link(slow, works[:1])
    message = _refused(shelf, f"{slow} => Slow-Burn Romance\nDystopian => Slow Paced")
    assert "move 2: target 'Slow Paced' is itself moved by move 1" in message


def test_a_source_given_by_id_shows_its_name_and_takes_a_leave_line_by_name():
    shelf, ids, works = _dystopian()
    plan = _plan(shelf, f"{ids['Dystopian']} => Oppressive Society", f"Dystopian\t{works[0]}")
    assert {link["source_name"] for link in plan.links} == {"Dystopian"}
    struck = next(link for link in plan.links if link["work_id"] == str(works[0]))
    assert struck["why"] == "on_the_leave_list"
    text = tc.reading_list(plan, generated_at=GENERATED, database=DATABASE, report_sha256="f" * 64)
    assert str(ids["Dystopian"]) not in [cell.strip() for line in text.splitlines() for cell in line.split("|")[1:2]]


def test_the_undo_keeps_a_created_target_that_another_trope_aliases():
    """Review of #406: an alias into the target since the apply points a row at it; retiring it would strand that row."""
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    spelling = uuid4()
    shelf.tropes[spelling] = tc.TropeFacts(spelling, "Oppresive Society", "rejected", target_id, None, True)
    plan = tc.check_undo_moves(report, shelf.catalog(), last)
    assert len(plan.links) == 3 and plan.targets_removed == []
    assert plan.targets_kept == [("Oppressive Society", str(target_id), "1 other tropes are aliases of it")]


def test_a_file_saved_with_a_byte_order_mark_reads_as_without_one():
    """Review of #406: Windows editors save a BOM; it must not become part of the first source's name."""
    work = uuid4()
    assert tc.parse_moves("﻿Dystopian => Oppressive Society\n")[0]["source"] == "Dystopian"
    assert tc.parse_leave(f"﻿Dystopian\t{work}\n") == ({"source": "Dystopian", "work_id": str(work)},)


# --- review of #406: what the surviving mutations showed untested ---------------------------------------------


def test_the_undo_leaves_a_moved_link_whose_score_alone_changed_and_says_so():
    shelf, _ids, works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    shelf.unlink(target_id, works[10])
    shelf.link(target_id, works[10:11], why="A council rules the domes.", score=0.9)
    plan = tc.check_undo_moves(report, shelf.catalog(), last)
    assert works[10] not in {UUID(link["work_id"]) for link in plan.links} and len(plan.links) == 2
    assert any(str(works[10]) in what and "relevance_score: 0.6 -> 0.9" in why for what, why in plan.left)


def test_the_apply_counts_a_moved_link_as_keeping_its_work_off_the_bare_list():
    """A work whose only real trope is the genre row: the move keeps it covered, at plan and at apply alike."""
    shelf = Shelf()
    works = shelf.works_with(2, genres=["Dystopian"])
    dystopian = shelf.trope("Dystopian")
    shelf.link(dystopian, works, why="Watched.")
    report = _report(shelf)
    assert report.left_without_trope == ()
    assert [row.name for row in tc.check_apply(report, shelf.catalog())] == ["Dystopian"]


def _after_apply(shelf: Shelf, report: tc.Report) -> tuple[tc.Catalog, set, tc.Catalog, dict[str, UUID]]:
    """(the catalog before, its links, the catalog as a correct apply leaves it, the created ids)."""
    before = shelf.catalog()
    links = {(d.trope_id, d.work_id, d.relevance_score, d.justification) for d in shelf.details}
    _last, target_id = _applied(report, shelf)
    return before, links, shelf.catalog(), {"Oppressive Society": target_id}


def _read_back(monkeypatch, report, before, links, after, created, after_links=None):
    ids = {"Oppressive Society": created["Oppressive Society"]}
    expected = links | tc._added_rows(report, ids)
    monkeypatch.setattr(tc, "load_catalog", lambda session: after)
    monkeypatch.setattr(
        tc, "load_link_rows", lambda session: expected if after_links is None else after_links(expected)
    )
    tc._read_back_moves(object(), report, before, links, created)


def test_the_move_read_back_passes_what_a_correct_apply_leaves(monkeypatch):
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    _read_back(monkeypatch, report, *_after_apply(shelf, report))


def test_the_move_read_back_refuses_a_link_missing(monkeypatch):
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    with pytest.raises(RepairRefusedError, match=r"the links \(0 not expected, 1 missing\)"):
        _read_back(
            monkeypatch, report, *_after_apply(shelf, report), after_links=lambda rows: set(sorted(rows, key=str)[1:])
        )


def test_the_move_read_back_refuses_another_trope_changed(monkeypatch):
    shelf, ids, _works = _dystopian()
    report = _report(shelf)
    before, links, after, created = _after_apply(shelf, report)
    family = after.tropes[ids["Found Family"]]
    tropes = dict(after.tropes)
    tropes[family.id] = tc.TropeFacts(family.id, family.name, "rejected", None, family.description, True)
    with pytest.raises(RepairRefusedError, match="other tropes"):
        _read_back(monkeypatch, report, before, links, replace(after, tropes=tropes), created)


class _DeleteResult(_Result):
    def __init__(self, statement: str, rowcount: int) -> None:
        super().__init__(statement)
        self.rowcount = rowcount


class _UndoSession(_RecordingSession):
    def __init__(self, events: list[str], rowcount: int | None) -> None:
        super().__init__(events)
        self.rowcount = rowcount

    def execute(self, statement, params=None):
        self.events.append(" ".join(str(statement).split()))
        if self.events[-1].startswith("DELETE"):
            return _DeleteResult(self.events[-1], self.rowcount)
        return _Result(self.events[-1])


def _undo_wired(monkeypatch, events: list[str], rowcount: int | None = None):
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    last, target_id = _applied(report, shelf)
    applied = shelf.catalog()
    links = {(d.trope_id, d.work_id, d.relevance_score, d.justification) for d in shelf.details}
    taken = {row for row in links if row[0] == target_id}
    tropes = dict(applied.tropes)
    for trope_id, status in ((UUID(report.rows[0].trope_id), "approved"), (target_id, "rejected")):
        old = tropes[trope_id]
        tropes[trope_id] = tc.TropeFacts(old.id, old.name, status, None, old.description, True)
    catalogs = iter([applied, replace(applied, tropes=tropes)])
    link_reads = iter([links, links - taken])
    monkeypatch.setattr(tc, "load_catalog", lambda session: events.append("LOAD") or next(catalogs))
    monkeypatch.setattr(tc, "add_details", lambda session, catalog, inputs: catalog)
    monkeypatch.setattr(tc, "load_last_decisions", lambda session, ids: last)
    monkeypatch.setattr(tc, "load_link_rows", lambda session: next(link_reads))
    monkeypatch.setattr(tc.service, "remove", lambda session, trope_id, reason: events.append("REMOVE TARGET"))
    monkeypatch.setattr(tc.service, "decide", lambda session, trope_id, *a, **k: events.append("ACCEPT"))
    return report, _UndoSession(events, len(taken) if rowcount is None else rowcount)


def test_the_move_undo_locks_in_order_before_it_reads_or_writes(monkeypatch):
    events: list[str] = []
    report, session = _undo_wired(monkeypatch, events)
    plan = tc.apply_undo_moves(session, report, None)
    assert len(plan.links) == 3 and plan.targets_removed

    def at(predicate) -> int:
        return next(i for i, event in enumerate(events) if predicate(event))

    timeout = at(lambda e: e == "SET LOCAL lock_timeout = '10s'")
    tool = at(lambda e: "trope-cleanup-apply" in e)
    decisions = at(lambda e: e.startswith("SELECT pg_advisory_xact_lock("))
    tables = at(lambda e: e.startswith("LOCK TABLE"))
    load = at(lambda e: e == "LOAD")
    delete_at = at(lambda e: e.startswith("DELETE FROM work_tropes"))
    assert timeout < tool < decisions < tables < load < delete_at < at(lambda e: e == "REMOVE TARGET")
    assert at(lambda e: e == "REMOVE TARGET") < at(lambda e: e == "ACCEPT")


def test_the_move_undo_refuses_when_the_delete_takes_other_than_the_planned_links(monkeypatch):
    events: list[str] = []
    report, session = _undo_wired(monkeypatch, events, rowcount=2)
    with pytest.raises(RepairRefusedError, match="2 links were deleted, not 3"):
        tc.apply_undo_moves(session, report, None)
    assert "ACCEPT" not in events and "REMOVE TARGET" not in events


def test_the_apply_adds_only_the_moved_links_never_one_on_the_leave_list():
    shelf, ids, works = _dystopian()
    report = _report(shelf, "Dystopian => Oppressive Society", f"Dystopian\t{works[0]}")
    target = uuid4()
    assert {row[1] for row in tc._added_rows(report, {"Oppressive Society": target})} == {works[1], works[10]}


class _InsertResult(_Result):
    def scalar_one(self):
        return UUID(int=99)


def test_a_new_target_is_approved_through_the_service_so_its_creation_is_logged(monkeypatch):
    shelf, _ids, _works = _dystopian()
    report = _report(shelf)
    decided: list[tuple] = []
    session = SimpleNamespace(execute=lambda statement, params=None: _InsertResult(str(statement)))
    monkeypatch.setattr(
        tc.service, "decide", lambda session, trope_id, decision, **kw: decided.append((trope_id, decision, kw))
    )
    created = tc._create_targets(session, report, {"Oppressive Society": [0.1] * service.EMBEDDING_DIMENSIONS})
    assert created == {"Oppressive Society": UUID(int=99)}
    assert decided == [
        (UUID(int=99), "accept", {"decided_by": "owner", "reason": tc.creation_reason(report)}),
    ]


# --- review of b7dc6774: a source id in another case or without hyphens is the same source ------------------


class _DetailSession:
    """Answers `link_details_select` from a shelf, for the trope ids the statement asked for."""

    def __init__(self, shelf: Shelf, monkeypatch) -> None:
        self.shelf, self.asked = shelf, []
        monkeypatch.setattr(tc, "link_details_select", lambda ids: self.asked.append(set(ids)) or "details")

    def execute(self, statement, params=None):
        wanted = self.asked[-1]
        return [
            (d.trope_id, d.work_id, d.relevance_score, d.justification, d.title)
            for d in self.shelf.details
            if d.trope_id in wanted
        ]


def _id_forms(trope_id: UUID) -> list[str]:
    return [str(trope_id), str(trope_id).upper(), trope_id.hex, trope_id.hex.upper()]


def _plan_from_db(shelf: Shelf, monkeypatch, moves: str, leave: str = "") -> tc.Plan:
    inputs = _inputs(moves, leave)
    bare = replace(shelf.catalog(), details={})
    return tc.make_plan(tc.add_details(_DetailSession(shelf, monkeypatch), bare, inputs), inputs)


def _without_entries(plan: tc.Plan) -> tuple:
    return [row.facts() for row in plan.rows], plan.targets, plan.links, plan.left_without_trope


@pytest.mark.parametrize("form", range(4), ids=["lower", "upper", "hex", "hex-upper"])
def test_a_source_by_id_in_any_spelling_plans_what_the_source_by_name_plans(monkeypatch, form):
    shelf, ids, works = _dystopian()
    by_name = _plan_from_db(shelf, monkeypatch, "Dystopian => Oppressive Society")
    entry = _id_forms(ids["Dystopian"])[form]
    by_id = _plan_from_db(shelf, monkeypatch, f"{entry} => Oppressive Society")
    assert sum(link["action"] == "move" for link in by_id.links) == 3
    assert _without_entries(by_id) == _without_entries(by_name)
    assert by_id.inputs["moves"][0]["source"] == entry  # the entry as written; the rows and links name the trope


@pytest.mark.parametrize("form", range(4), ids=["lower", "upper", "hex", "hex-upper"])
def test_a_leave_line_names_its_source_by_id_in_any_spelling_and_its_work_in_any_case(monkeypatch, form):
    shelf, ids, works = _dystopian()
    entry = _id_forms(ids["Dystopian"])[form]
    plan = _plan_from_db(shelf, monkeypatch, "Dystopian => Oppressive Society", f"{entry}\t{str(works[0]).upper()}")
    struck = next(link for link in plan.links if link["work_id"] == str(works[0]))
    assert struck["why"] == "on_the_leave_list"


def test_the_apply_rebuilds_the_same_plan_for_a_source_by_an_uppercase_id(monkeypatch):
    shelf, ids, works = _dystopian()
    plan = _plan_from_db(shelf, monkeypatch, f"{str(ids['Dystopian']).upper()} => Oppressive Society")
    report = tc.parse_report(tc.serialize_report(plan, generated_at=GENERATED, database=DATABASE))
    rebuilt = tc.add_details(_DetailSession(shelf, monkeypatch), replace(shelf.catalog(), details={}), report.inputs)
    assert [row.name for row in tc.check_apply(report, rebuilt)] == ["Dystopian"]
    assert sum(link["action"] == "move" for link in report.links) == 3


def test_a_plan_whose_links_for_a_source_differ_from_its_stored_count_refuses():
    """The guard for the class of b7dc6774's finding: links read for a source must be every link it has."""
    shelf, ids, _works = _dystopian()
    catalog = shelf.catalog()
    details = dict(catalog.details)
    del details[ids["Dystopian"]]
    with pytest.raises(PlanError, match=r"'Dystopian' .* 5 links stored, 0 read for the move"):
        tc.make_plan(replace(catalog, details=details), _inputs("Dystopian => Oppressive Society"))


def test_the_table_counts_per_source_its_links_the_moved_and_the_left_with_why():
    shelf, ids, works = _dystopian()
    plan = _plan(shelf, "Dystopian => Oppressive Society", f"Dystopian\t{works[0]}")
    text = tc.reading_list(plan, generated_at=GENERATED, database=DATABASE, report_sha256="f" * 64)
    assert "| Dystopian | Oppressive Society | 5 | 4 | 2 | 3: 2 unjustified, 1 on the leave list |" in text
