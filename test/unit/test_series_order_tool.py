"""GH #300: the order report (etl/series_order.py), without a database.

The plan is pure: a catalog of series rows and the recorded answers in, tagged tokens and the
report's lists out. Each realistic failure has a case: a decision made by the wrong decider, an
owner decision overwritten, a failed request read as "no verdict", a stopped run that asks (and
pays) again, a report edited after review, a plan that does not settle once applied. The
command-line round trip against Postgres is test/integration/test_series_order_db.py."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentic_librarian.etl import series_order as so
from agentic_librarian.etl.merge_repair import PlanError, RepairRefusedError, ReportError
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts.metadata_scout import HardcoverScout
from agentic_librarian.scouts.series_order_scout import Volume
from agentic_librarian.series import order
from agentic_librarian.series.order import (
    DATA,
    DOES_NOT_MATTER,
    MATTERS,
    OWNER,
    SCOUT,
    UNIVERSE_LIST,
    UNSURE,
    ScoutAnswer,
    SeriesBooks,
)

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "series_order_live"
ASKED_AT = "2026-12-26T10:00:00+00:00"

DISCWORLD, CITY_WATCH, POIROT, LABEL_ONLY, ELDERLINGS = (UUID(int=n) for n in (1, 2, 3, 4, 5))


def _recorded_books(name: str) -> SeriesBooks:
    raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return order.series_books_of(raw["hardcover_response"]["data"]["series"][0])


def _state(series_id: UUID, name: str, hardcover_id: int | None, **more) -> so.SeriesState:
    values = {
        "id": series_id,
        "name": name,
        "hardcover_series_id": hardcover_id,
        "alias_hardcover_ids": (),
        "not_a_series": False,
        "order_matters": True,
        "decided_by": None,
        "reason": None,
        "evidence": None,
        "works": (so.WorkInSeries(UUID(int=100 + series_id.int), f"A book of {name}", Decimal(1), "1", False),),
        "authors": ("An Author",),
    }
    values.update(more)
    return so.SeriesState(**values)


def _catalog(*states: so.SeriesState) -> so.Catalog:
    return so.Catalog({str(state.id): state for state in states})


def _found(name: str) -> so.HardcoverSeriesAnswer:
    return so.HardcoverSeriesAnswer(so.FOUND, _recorded_books(name), "", ASKED_AT)


def _scout(answer: str | None, reason: str = "A reason.") -> so.ScoutRecord:
    if answer is None:
        return so.ScoutRecord(so.NO_VALID_ANSWER, None, "q", "the answer was outside the shape", ASKED_AT)
    return so.ScoutRecord(
        so.VALID,
        ScoutAnswer(answer, reason, {"model": "fake", "prompt_version": 1, "asked_at": ASKED_AT}),
        "q",
        "",
        ASKED_AT,
    )


def _answers(state: so.SeriesState, hardcover: so.HardcoverSeriesAnswer | None, scout: so.ScoutRecord):
    return so.SeriesAnswers(str(state.id), state.hardcover_series_id, state.name, hardcover, scout)


DISCWORLD_ROW = _state(DISCWORLD, "Discworld", 1018)
CITY_WATCH_ROW = _state(CITY_WATCH, "Discworld - Ankh-Morpork City Watch", 11094)
POIROT_ROW = _state(POIROT, "Hercule Poirot", 1157)
LABEL_ROW = _state(LABEL_ONLY, "Tide Tales", None)
ELDERLINGS_ROW = _state(ELDERLINGS, "The Realm of the Elderlings", 7744)


def _plan(catalog: so.Catalog, *answers: so.SeriesAnswers, rulings=()) -> so.Plan:
    return so.plan_order(catalog, so.PlanInputs(tuple(answers), tuple(rulings)))


def _kinds(plan: so.Plan) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for token in plan.operations():
        found.setdefault(token[0], []).append(token[1])
    return found


# --- the plan: one case per row of the design's table ------------------------------------------------


def test_every_row_of_the_table_becomes_the_operation_it_says():
    catalog = _catalog(DISCWORLD_ROW, CITY_WATCH_ROW, POIROT_ROW, LABEL_ROW, ELDERLINGS_ROW)
    plan = _plan(
        catalog,
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER, "Start anywhere.")),
        _answers(CITY_WATCH_ROW, _found("city_watch"), _scout(MATTERS, "One story.")),
        _answers(POIROT_ROW, _found("hercule_poirot"), _scout(UNSURE, "Not sure.")),
        _answers(LABEL_ROW, None, _scout(DOES_NOT_MATTER, "Standalones.")),
        _answers(ELDERLINGS_ROW, _found("the_realm_of_the_elderlings"), _scout(MATTERS, "Read in order.")),
    )

    steps = {token[1]: payload for token, payload in plan.steps}
    assert _kinds(plan) == {
        so.SET_ORDER: sorted([str(DISCWORLD), str(CITY_WATCH), str(LABEL_ONLY)]),
        so.KEEP_ANSWERS: sorted([str(POIROT), str(ELDERLINGS)]),
    }
    # Discworld: universe list + does not matter -> off, decided by the data rule.
    assert steps[str(DISCWORLD)].order_matters is False and steps[str(DISCWORLD)].decided_by == DATA
    assert steps[str(DISCWORLD)].reason == "40 of 41 main volumes are in smaller series"
    # City Watch: nothing + matters -> on, decided by the scout.
    assert (steps[str(CITY_WATCH)].order_matters, steps[str(CITY_WATCH)].decided_by) == (True, SCOUT)
    assert steps[str(CITY_WATCH)].reason == "One story."
    # No Hardcover id: nothing + does not matter -> off, decided by the scout.
    assert (steps[str(LABEL_ONLY)].order_matters, steps[str(LABEL_ONLY)].decided_by) == (False, SCOUT)
    assert steps[str(LABEL_ONLY)].evidence["data"]["reason"] == "the series has no Hardcover id"
    # Poirot (unsure) and the Elderlings (they disagree): nothing decided, both answers kept.
    for series_id in (POIROT, ELDERLINGS):
        assert steps[str(series_id)].order_matters is None and steps[str(series_id)].decided_by is None
        assert set(steps[str(series_id)].evidence) == {"data", "scout"}

    listed = {entry["series_id"]: entry["why"] for entry in plan.sections["for_owner_ruling"]}
    assert listed == {str(POIROT): order.SCOUT_UNSURE, str(ELDERLINGS): order.DISAGREE}
    off = {entry["series_id"]: entry["decided_by"] for entry in plan.sections["order_does_not_matter"]}
    assert off == {str(DISCWORLD): DATA, str(LABEL_ONLY): SCOUT}
    assert [entry["series_id"] for entry in plan.sections["sample_order_matters"]] == [str(CITY_WATCH)]


def test_the_owner_list_gives_both_answers_and_the_line_to_rule():
    plan = _plan(
        _catalog(ELDERLINGS_ROW),
        _answers(ELDERLINGS_ROW, _found("the_realm_of_the_elderlings"), _scout(MATTERS, "Read in order.")),
    )

    (entry,) = plan.sections["for_owner_ruling"]
    assert entry["data"]["verdict"] == UNIVERSE_LIST
    assert entry["scout"]["answer"] == MATTERS and entry["scout"]["reason"] == "Read in order."
    assert entry["in_force"] == "order matters"
    assert entry["rule_with"] == f'--set-order {ELDERLINGS} on|off "<reason>"'
    assert plan.measures["for_owner_ruling"] == 1


def test_no_valid_answer_and_a_failed_request_plan_nothing_and_are_listed():
    plan = _plan(
        _catalog(DISCWORLD_ROW, CITY_WATCH_ROW, POIROT_ROW),
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(None)),
        _answers(CITY_WATCH_ROW, so.HardcoverSeriesAnswer(so.FAILED, None, "HTTP 503", ASKED_AT), _scout(MATTERS)),
        _answers(POIROT_ROW, _found("hercule_poirot"), so.ScoutRecord(so.FAILED, None, "q", "quota", ASKED_AT)),
    )

    assert plan.operations() == []
    assert [entry["series_id"] for entry in plan.sections["no_valid_answer"]] == [str(DISCWORLD), str(POIROT)]
    assert [entry["series_id"] for entry in plan.sections["hardcover_failed"]] == [str(CITY_WATCH)]


def test_an_id_hardcover_no_longer_knows_gives_no_verdict_not_a_failure():
    plan = _plan(
        _catalog(DISCWORLD_ROW),
        _answers(DISCWORLD_ROW, so.HardcoverSeriesAnswer(so.NO_SERIES, None, "", ASKED_AT), _scout(DOES_NOT_MATTER)),
    )

    ((token, step),) = plan.steps
    assert step.decided_by == SCOUT
    assert step.evidence["data"]["reason"] == "Hardcover returned no series for this id"


def test_an_answer_for_a_hardcover_id_the_row_no_longer_has_is_stale():
    moved = _state(DISCWORLD, "Discworld", 9999)
    plan = _plan(_catalog(moved), _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)))

    assert plan.operations() == []
    assert [entry["series_id"] for entry in plan.sections["stale"]] == [str(DISCWORLD)]


@pytest.mark.parametrize(
    "row",
    [
        _state(DISCWORLD, "Discworld", 1018, decided_by=OWNER, order_matters=True, reason="mine"),
        _state(DISCWORLD, "Discworld", 1018, decided_by=SCOUT, order_matters=True, reason="r"),
        _state(DISCWORLD, "Discworld", 1018, not_a_series=True),
        _state(
            DISCWORLD,
            "Discworld",
            1018,
            evidence={"data": {"verdict": None, "main_volumes": 0, "in_smaller": 0, "reason": "r"}, "scout": {}},
        ),
    ],
    ids=["owner_decided", "model_decided", "not_a_series", "answers_kept"],
)
def test_a_row_decided_or_ruled_out_or_already_answered_is_never_planned_again(row):
    plan = _plan(_catalog(row), _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)))

    assert plan.operations() == []
    assert [entry["series_id"] for entry in plan.sections["not_planned_now"]] == [str(DISCWORLD)]


def test_a_series_deleted_since_it_was_asked_about_is_listed_not_planned():
    plan = _plan(_catalog(), _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)))

    assert plan.operations() == []
    assert [entry["series_id"] for entry in plan.sections["gone"]] == [str(DISCWORLD)]


def test_the_sample_of_order_matters_is_twenty_of_the_scouts_and_the_same_every_time():
    rows = [_state(UUID(int=1000 + n), f"Series {n}", None) for n in range(30)]
    answers = [_answers(row, None, _scout(MATTERS)) for row in rows]

    first = _plan(_catalog(*rows), *answers).sections["sample_order_matters"]
    again = _plan(_catalog(*rows), *reversed(answers)).sections["sample_order_matters"]

    assert len(first) == 20 and first == again
    assert {entry["decided_by"] for entry in first} == {SCOUT}


def test_a_token_carries_the_row_as_reviewed_so_any_change_to_it_is_drift():
    answers = _answers(CITY_WATCH_ROW, _found("city_watch"), _scout(MATTERS))
    before = _plan(_catalog(CITY_WATCH_ROW), answers).operations()

    renamed = _plan(_catalog(_state(CITY_WATCH, "City Watch", 11094)), answers).operations()
    reasoned = _plan(_catalog(CITY_WATCH_ROW), _answers(CITY_WATCH_ROW, _found("city_watch"), _scout(MATTERS, "x")))

    assert before != renamed and before != reasoned.operations()
    (token,) = before
    assert token[0] == so.SET_ORDER and token[3:5] == ("on", SCOUT)


# --- the owner's rulings ----------------------------------------------------------------------------


def test_the_owners_ruling_plans_a_decision_and_keeps_what_the_deciders_said():
    decided = _state(
        DISCWORLD,
        "Discworld",
        1018,
        decided_by=DATA,
        order_matters=False,
        reason="40 of 41",
        evidence={"data": {"verdict": UNIVERSE_LIST}, "scout": {"answer": DOES_NOT_MATTER}},
    )

    plan = _plan(_catalog(decided), rulings=[so.OwnerRuling(str(DISCWORLD), "on", "The witches books matter.")])

    ((token, step),) = plan.steps
    assert token[0] == so.SET_ORDER and token[3:6] == ("on", OWNER, "The witches books matter.")
    assert step.was_decided_by == DATA
    assert step.evidence == {
        "data": {"verdict": UNIVERSE_LIST},
        "scout": {"answer": DOES_NOT_MATTER},
        "owner": {"value": "on", "reason": "The witches books matter."},
    }
    assert plan.measures["owner_reversals_planned"] == 1


def test_a_ruling_already_in_force_plans_nothing():
    ruled = _state(DISCWORLD, "Discworld", 1018, decided_by=OWNER, order_matters=True, reason="Mine.")

    plan = _plan(_catalog(ruled), rulings=[so.OwnerRuling(str(DISCWORLD), "on", "Mine.")])

    assert plan.operations() == []
    assert [entry["series_id"] for entry in plan.sections["rulings_in_force"]] == [str(DISCWORLD)]


def test_the_owners_clear_puts_a_row_back_and_is_in_force_on_a_new_row():
    decided = _state(DISCWORLD, "Discworld", 1018, decided_by=SCOUT, order_matters=False, reason="r", evidence={})

    plan = _plan(_catalog(decided), rulings=[so.OwnerRuling(str(DISCWORLD), "clear", "Ask again.")])
    fresh = _plan(_catalog(DISCWORLD_ROW), rulings=[so.OwnerRuling(str(DISCWORLD), "clear", "Ask again.")])

    assert [token[0] for token in plan.operations()] == [so.CLEAR_ORDER]
    assert fresh.operations() == []


def test_a_ruling_names_a_row_by_hardcover_id_including_one_a_merge_folded_in():
    merged = _state(DISCWORLD, "Discworld", 1018, alias_hardcover_ids=(555,))

    by_own = _plan(_catalog(merged), rulings=[so.OwnerRuling("hardcover:1018", "off", "r")])
    by_alias = _plan(_catalog(merged), rulings=[so.OwnerRuling("hardcover:555", "off", "r")])

    assert by_own.operations() == by_alias.operations()
    assert by_own.operations()[0][1] == str(DISCWORLD)


@pytest.mark.parametrize(
    ("rulings", "message"),
    [
        ([so.OwnerRuling(str(UUID(int=99)), "on", "r")], "no series row"),
        ([so.OwnerRuling("hardcover:4242", "on", "r")], "no series row"),
        ([so.OwnerRuling(str(DISCWORLD), "on", "r"), so.OwnerRuling("hardcover:1018", "off", "r")], "more than once"),
    ],
)
def test_a_ruling_that_cannot_be_planned_refuses(rulings, message):
    with pytest.raises(PlanError, match=message):
        _plan(_catalog(DISCWORLD_ROW), rulings=rulings)


def test_a_ruling_on_a_row_ruled_not_a_series_refuses():
    with pytest.raises(PlanError, match="not a series"):
        _plan(
            _catalog(_state(DISCWORLD, "Discworld", 1018, not_a_series=True)),
            rulings=[so.OwnerRuling(str(DISCWORLD), "off", "r")],
        )


def test_a_series_the_owner_rules_on_is_not_decided_from_its_answers_in_the_same_plan():
    plan = _plan(
        _catalog(DISCWORLD_ROW),
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)),
        rulings=[so.OwnerRuling(str(DISCWORLD), "on", "Mine.")],
    )

    assert [token[4] for token in plan.operations()] == [OWNER]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f"{DISCWORLD} on Read the witches in order",
            so.OwnerRuling(str(DISCWORLD), "on", "Read the witches in order"),
        ),
        ("hardcover:1018 OFF Start anywhere", so.OwnerRuling("hardcover:1018", "off", "Start anywhere")),
        (f"{DISCWORLD} clear Ask again", so.OwnerRuling(str(DISCWORLD), "clear", "Ask again")),
    ],
)
def test_a_rulings_line_reads_series_value_and_reason(line, expected):
    assert so.parse_rulings(f"# the owner's rulings\n\n{line}\n") == (expected,)


@pytest.mark.parametrize(
    "line",
    [f"{DISCWORLD} on", f"{DISCWORLD} maybe because", "1018 on bare numbers read like positions", "not-a-uuid on r"],
)
def test_a_rulings_line_of_the_wrong_shape_refuses(line):
    with pytest.raises(PlanError):
        so.parse_rulings(line)


# --- settle: an applied report planned again plans nothing --------------------------------------------


def test_an_applied_plan_planned_again_plans_nothing_and_the_owners_word_survives_a_later_run():
    catalog = _catalog(DISCWORLD_ROW, CITY_WATCH_ROW, POIROT_ROW, LABEL_ROW, ELDERLINGS_ROW)
    answers = (
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)),
        _answers(CITY_WATCH_ROW, _found("city_watch"), _scout(MATTERS)),
        _answers(POIROT_ROW, _found("hercule_poirot"), _scout(UNSURE)),
        _answers(LABEL_ROW, None, _scout(DOES_NOT_MATTER)),
        _answers(ELDERLINGS_ROW, _found("the_realm_of_the_elderlings"), _scout(MATTERS)),
    )
    plan = _plan(catalog, *answers)

    after = so.catalog_after(catalog, plan)

    assert _plan(after, *answers).operations() == []
    # The owner rules on two of them; then the deciders run again on everything.
    rulings = (so.OwnerRuling(str(ELDERLINGS), "on", "Trilogies in order."), so.OwnerRuling(str(DISCWORLD), "on", "x"))
    ruled = so.catalog_after(after, _plan(after, rulings=rulings))
    assert _plan(ruled, *answers).operations() == []
    assert _plan(ruled, rulings=rulings).operations() == []
    for series_id in (ELDERLINGS, DISCWORLD):
        state = ruled.series[str(series_id)]
        assert (state.decided_by, state.order_matters) == (OWNER, True)
    assert ruled.series[str(ELDERLINGS)].evidence["scout"]["answer"] == MATTERS


def test_the_after_apply_counts_say_where_every_row_ends():
    catalog = _catalog(DISCWORLD_ROW, CITY_WATCH_ROW, POIROT_ROW)
    plan = _plan(
        catalog,
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)),
        _answers(CITY_WATCH_ROW, _found("city_watch"), _scout(MATTERS)),
        _answers(POIROT_ROW, _found("hercule_poirot"), _scout(UNSURE)),
    )

    assert plan.measures["after_apply"] == {
        "series": 3,
        "order_matters_in_force": 2,
        "order_does_not_matter": 1,
        "decided_by": {DATA: 1, SCOUT: 1, OWNER: 0, "nobody": 1},
        "waiting_for_owner": 1,
    }
    assert plan.measures["scout_answers"] == {MATTERS: 1, DOES_NOT_MATTER: 1, UNSURE: 1}
    assert plan.measures["data_verdicts"] == {UNIVERSE_LIST: 1, "nothing": 2}
    assert plan.measures["data_and_scout_disagree"] == 0


# --- pairs of series that share most of their books -------------------------------------------------


def test_two_numberings_of_the_same_books_are_listed_and_an_umbrella_with_its_arc_is_not():
    works = tuple(so.WorkInSeries(UUID(int=500 + n), f"Book {n}", Decimal(n), str(n), False) for n in range(1, 6))
    publication = _state(UUID(int=11), "Narnia (publication order)", 1, works=works)
    story = _state(
        UUID(int=12),
        "Narnia (story order)",
        2,
        works=tuple(so.WorkInSeries(w.work_id, w.title, Decimal(6) - w.position, "x", False) for w in works),
    )
    umbrella = _state(
        UUID(int=13),
        "Umbrella",
        3,
        works=works + tuple(so.WorkInSeries(UUID(int=600 + n), "Other", Decimal(9 + n), "x", False) for n in range(6)),
    )

    pairs = so.shared_books_pairs(_catalog(publication, story, umbrella))

    assert [(entry["first"]["series_id"], entry["second"]["series_id"], entry["shared"]) for entry in pairs] == [
        (str(UUID(int=11)), str(UUID(int=12)), 5)
    ]


# --- the report ------------------------------------------------------------------------------------


def test_the_report_reads_back_and_refuses_an_edit():
    plan = _plan(
        _catalog(DISCWORLD_ROW, POIROT_ROW),
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)),
        _answers(POIROT_ROW, _found("hercule_poirot"), _scout(UNSURE)),
        rulings=[],
    )
    text = so.serialize_report(plan, generated_at=ASKED_AT, database="db", run=None)

    report = so.parse_report(text)

    assert report.inputs == plan.inputs
    assert report.operations == tuple(sorted(plan.operations()))
    edited = json.loads(text)
    edited["inputs"]["answers"][0]["scout"]["answer"]["answer"] = MATTERS
    with pytest.raises(ReportError, match="edited"):
        so.parse_report(json.dumps(edited))
    with pytest.raises(ReportError, match="not a series order report"):
        so.parse_report(json.dumps({**json.loads(text), "tool": "another"}))


# --- asking: the series-side request through the real scout, replayed -----------------------------------


def _replaying_scout(*answers):
    scout = HardcoverScout(api_key="replayed")
    queue = list(answers)
    sent = []

    def make_request(method, url, **kwargs):
        sent.append(kwargs["json"])
        return queue.pop(0)

    scout._make_request = make_request
    return scout, sent


def _recorded_response(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["hardcover_response"]


def _watch(scout):
    return so.series_watch(scout, interval=0, sleep=lambda _s: None, clock=lambda: 0.0)


def test_the_series_side_request_is_the_one_checked_live_and_reads_the_answer():
    scout, sent = _replaying_scout(_recorded_response("discworld"))

    answer = so.ask_hardcover_series(1018, scout, _watch(scout), now=lambda: ASKED_AT)

    assert answer.status == so.FOUND and answer.books == _recorded_books("discworld")
    (body,) = sent
    assert body["variables"] == {"id": 1018}
    assert body["query"] == so.SERIES_QUERY
    for part in ("distinct_on: position", "compilation: {_eq: false}", "canonical_id: {_is_null: true}"):
        assert part in so.SERIES_QUERY


@pytest.mark.parametrize(
    ("response", "status", "detail"),
    [
        ({"data": {"series": []}}, so.NO_SERIES, ""),
        ({"errors": [{"message": "field 'x' not found"}]}, so.FAILED, "field 'x' not found"),
        ({"data": {"series": None}}, so.FAILED, "without a list of series"),
        ({}, so.FAILED, "SourceUnavailableError"),
        ({"data": {"series": [{"id": 1018, "name": "Discworld", "book_series": "no"}]}}, so.FAILED, "no list"),
    ],
)
def test_a_series_request_that_did_not_answer_is_a_failure_never_no_series(response, status, detail):
    scout, _sent = _replaying_scout(response)

    answer = so.ask_hardcover_series(1018, scout, _watch(scout), now=lambda: ASKED_AT)

    assert answer.status == status and detail in answer.detail


# --- asking: the checkpoint, the budget and the usage ------------------------------------------------


class FakeHardcover:
    def __init__(self, answers: dict[int, dict]):
        self.answers = answers
        self.asked: list[int] = []
        self.api_key = "fake"
        self.source_name = "HardcoverScout"

    def _make_request(self, method, url, **kwargs):
        series_id = kwargs["json"]["variables"]["id"]
        self.asked.append(series_id)
        return self.answers[series_id]

    def _graphql(self, query, variables, *, light=False):
        return HardcoverScout._graphql(self, query, variables)


class FakeOrderScout:
    model_name = "fake-model"
    backend = "gemini"
    shape_enforced = True

    def __init__(self, answers: dict[str, ScoutAnswer | None | Exception], *, calls_per_question: int = 1):
        self.answers = answers
        self.asked: list[tuple] = []
        self.calls_per_question = calls_per_question

    def question_key(self, name, authors, volumes):
        return f"{self.backend}|{name}|{','.join(authors)}|{[(v.position, v.title) for v in volumes]}"

    def ask(self, name, authors, volumes):
        self.asked.append((name, tuple(authors), tuple(volumes)))
        # generate_json retries once on an empty or invalid reply: each try is a billed call.
        for _ in range(self.calls_per_question):
            grounded_llm.record_llm_call("gemini", "fake-model", 120, 30)
        given = self.answers[name]
        if isinstance(given, Exception):
            raise given
        return given


def _answer(answer: str) -> ScoutAnswer:
    return ScoutAnswer(answer, "A reason.", {"model": "fake-model", "prompt_version": 1})


def _collect(catalog, hardcover, scout, checkpoint_path, **kwargs):
    checkpoint = so.OrderCheckpoint.open(str(checkpoint_path), "db")
    return so.collect_answers(
        catalog,
        sorted(catalog.series),
        hardcover,
        scout,
        checkpoint,
        interval=0,
        sleep=lambda _s: None,
        **kwargs,
    )


def test_a_stopped_run_resumes_without_asking_or_paying_again(tmp_path, capsys):
    catalog = _catalog(DISCWORLD_ROW, CITY_WATCH_ROW, LABEL_ROW)
    hardcover = FakeHardcover({1018: _recorded_response("discworld"), 11094: _recorded_response("city_watch")})
    scout = FakeOrderScout(
        {
            "Discworld": _answer(DOES_NOT_MATTER),
            "Discworld - Ankh-Morpork City Watch": RuntimeError("quota"),
            "Tide Tales": _answer(MATTERS),
        }
    )

    first, run = _collect(catalog, hardcover, scout, tmp_path / "answers.jsonl", stop_after_failures=1)

    assert run["stopped"] and "quota" in run["stopped"]
    printed = capsys.readouterr().out
    assert "Hardcover requests: 2" in printed and "questions to the scout: 3" in printed
    assert "up to 6 billed model calls" in printed
    scout.answers["Discworld - Ankh-Morpork City Watch"] = _answer(MATTERS)
    hardcover.asked.clear()
    scout.asked.clear()

    answers, run = _collect(catalog, hardcover, scout, tmp_path / "answers.jsonl")

    # Only what was not kept as final: the failed question, and the work never reached.
    assert hardcover.asked == []
    assert [name for name, _a, _v in scout.asked] == ["Discworld - Ankh-Morpork City Watch", "Tide Tales"]
    assert run["hardcover_requests"] == 0 and run["questions_asked"] == 2 and run["billed_model_calls"] == 2
    assert run["answers_reused"] == {"hardcover": 2, "scout": 1}
    assert {a.series_id: a.scout.status for a in answers} == dict.fromkeys(
        map(str, (DISCWORLD, CITY_WATCH, LABEL_ONLY)), so.VALID
    )
    this_run = {"vendor": "gemini", "model": "fake-model", "calls": 2, "input_tokens": 240, "output_tokens": 60}
    paid_earlier = {"vendor": "gemini", "model": "fake-model", "calls": 1, "input_tokens": 120, "output_tokens": 30}
    assert run["usage_this_run"] == [this_run]
    # The reused Discworld answer still states what it cost when it was asked.
    assert run["usage_reused_paid_earlier"] == [paid_earlier]
    assert run["usage_pricing_these_answers"] == [
        {"vendor": "gemini", "model": "fake-model", "calls": 3, "input_tokens": 360, "output_tokens": 90}
    ]
    assert {a.series_id: a.scout.usage for a in answers}[str(DISCWORLD)] == (paid_earlier,)


def test_no_valid_answer_is_asked_again_and_a_changed_question_too(tmp_path):
    catalog = _catalog(LABEL_ROW)
    scout = FakeOrderScout({"Tide Tales": None})
    _collect(catalog, FakeHardcover({}), scout, tmp_path / "a.jsonl")
    scout.answers["Tide Tales"] = _answer(MATTERS)

    _collect(catalog, FakeHardcover({}), scout, tmp_path / "a.jsonl")
    renamed = _catalog(_state(LABEL_ONLY, "Tide Tales Saga", None))
    scout.answers["Tide Tales Saga"] = _answer(MATTERS)
    _collect(renamed, FakeHardcover({}), scout, tmp_path / "a.jsonl")
    _collect(renamed, FakeHardcover({}), scout, tmp_path / "a.jsonl")

    assert [name for name, _a, _v in scout.asked] == ["Tide Tales", "Tide Tales", "Tide Tales Saga"]


def test_the_scout_is_shown_hardcovers_titles_and_positions_and_never_the_verdict(tmp_path):
    scout = FakeOrderScout({"Discworld": _answer(DOES_NOT_MATTER)})

    _collect(_catalog(DISCWORLD_ROW), FakeHardcover({1018: _recorded_response("discworld")}), scout, tmp_path / "a")

    ((name, authors, volumes),) = scout.asked
    assert (name, authors) == ("Discworld", ("An Author",))
    assert volumes[0] == Volume("1", "The Colour Of Magic") and Volume("10.5", "Death and What Comes Next") in volumes
    assert all(isinstance(volume, Volume) for volume in volumes)


def test_a_series_hardcover_does_not_know_is_shown_the_catalogs_titles(tmp_path):
    scout = FakeOrderScout({"Tide Tales": _answer(MATTERS)})

    _collect(_catalog(LABEL_ROW), FakeHardcover({}), scout, tmp_path / "a")

    assert scout.asked[0][2] == (Volume("1", "A book of Tide Tales"),)


def test_the_model_call_budget_stops_the_run_before_it_is_passed(tmp_path):
    rows = [_state(UUID(int=1000 + n), f"Series {n}", None) for n in range(5)]
    scout = FakeOrderScout({row.name: _answer(MATTERS) for row in rows})

    _answers_, run = _collect(_catalog(*rows), FakeHardcover({}), scout, tmp_path / "a", max_model_calls=3)

    # Each question is budgeted at its worst case, two billed calls: 0+2 and 1+2 fit, 2+2 does not.
    assert len(scout.asked) == 2 and "--max-model-calls 3" in run["stopped"]


def test_the_budget_counts_billed_calls_not_questions(tmp_path):
    rows = [_state(UUID(int=1000 + n), f"Series {n}", None) for n in range(5)]
    scout = FakeOrderScout({row.name: _answer(MATTERS) for row in rows}, calls_per_question=2)

    _answers_, run = _collect(_catalog(*rows), FakeHardcover({}), scout, tmp_path / "a", max_model_calls=3)

    assert len(scout.asked) == 1 and run["billed_model_calls"] == 2


def test_a_checkpoint_of_another_tool_is_never_used(tmp_path):
    path = tmp_path / "links.jsonl"
    path.write_text(json.dumps({"tool": "series-links-backfill-300", "checkpoint_version": 1, "database": "db"}) + "\n")

    with pytest.raises(RepairRefusedError, match="not this tool's checkpoint"):
        so.OrderCheckpoint.open(str(path), "db")


# --- the command line ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--apply", "--report", "r.json", "--expect-report-sha256", "a" * 64, "--limit", "3"], "dry-run inputs"),
        (["--report", "r.json", "--rulings-only"], "needs --set-order or --rulings"),
        (["--report", "r.json"], "--checkpoint"),
        (["--report", "r.json", "--checkpoint", "c", "--limit", "0"], ">= 1"),
        (["--report", "r.json", "--set-order", str(DISCWORLD), "maybe", "r", "--rulings-only"], "on, off or clear"),
        (["--report", "r.json", "--checkpoint", "c", "--expect-report-sha256", "a" * 64], "--apply only"),
        (["--settle-check", "--report", "r.json", "--checkpoint", "c"], "--settle-check"),
        (["--apply", "--report", "r.json", "--expect-report-sha256", "a" * 64, "--allow-prompt-json-scout"], "dry-run"),
        (["--report", "r.json", "--checkpoint", "c", "--only", "not-a-uuid"], "not a UUID"),
    ],
)
def test_the_command_line_refuses_arguments_that_do_not_fit(argv, message):
    args = so.build_parser().parse_args(argv)
    with pytest.raises(RepairRefusedError, match=message):
        so.check_arguments(args)


def test_the_catalog_reads_name_their_columns():
    from sqlalchemy.dialects import postgresql

    sql = {name: str(s.compile(dialect=postgresql.dialect())) for name, s in so.catalog_statements().items()}

    assert all("*" not in text for text in sql.values())
    for column in ("series.order_evidence", "series.order_decided_by", "series.not_a_series_at"):
        assert column in sql["series"]
    assert "JOIN works ON works.id = work_series.work_id" in sql["links"]
    assert "work_contributors.role = %(role_1)s" in sql["authors"] and "SELECT DISTINCT" in sql["authors"]


def test_a_recorded_answer_whose_hardcover_id_and_answer_disagree_is_refused():
    good = _answers(DISCWORLD_ROW, _found("discworld"), _scout(MATTERS)).to_json()

    with pytest.raises(ValueError, match="disagree"):
        so.SeriesAnswers.from_json({**good, "hardcover": None})
    with pytest.raises(ValueError, match="disagree"):
        so.SeriesAnswers.from_json({**good, "hardcover_series_id": None})
    assert so.SeriesAnswers.from_json(good) == _answers(DISCWORLD_ROW, _found("discworld"), _scout(MATTERS))


@pytest.mark.parametrize(
    ("scout_said", "value", "reversed_"),
    [(DOES_NOT_MATTER, "on", 1), (MATTERS, "off", 1), (MATTERS, "on", 0), (UNSURE, "on", 0), (UNSURE, "off", 0)],
)
def test_an_owner_reversal_is_counted_only_against_a_definite_scout_answer(scout_said, value, reversed_):
    kept = _state(
        DISCWORLD, "Discworld", 1018, evidence={"data": {"verdict": UNIVERSE_LIST}, "scout": {"answer": scout_said}}
    )

    plan = _plan(_catalog(kept), rulings=[so.OwnerRuling(str(DISCWORLD), value, "Mine.")])

    assert plan.measures["owner_reversals_planned"] == reversed_
    assert plan.measures["owner_reversals_in_force"] == reversed_


# --- the owner's clear asks afresh ------------------------------------------------------------------


def test_after_the_owners_clear_the_kept_answers_are_not_replayed(tmp_path, capsys):
    catalog = _catalog(DISCWORLD_ROW)
    hardcover = FakeHardcover({1018: _recorded_response("discworld")})
    scout = FakeOrderScout({"Discworld": _answer(DOES_NOT_MATTER)})
    answers, _run = _collect(catalog, hardcover, scout, tmp_path / "c.jsonl")
    after = so.catalog_after(catalog, so.plan_order(catalog, so.PlanInputs(answers, ())))
    cleared = so.catalog_after(after, _plan(after, rulings=[so.OwnerRuling(str(DISCWORLD), "clear", "Ask again.")]))
    assert cleared.series[str(DISCWORLD)].needs_asking() and cleared.series[str(DISCWORLD)].cleared_at
    hardcover.asked.clear()
    scout.asked.clear()
    capsys.readouterr()

    again, run = _collect(cleared, hardcover, scout, tmp_path / "c.jsonl")

    assert hardcover.asked == [1018] and len(scout.asked) == 1
    assert "Hardcover requests: 1" in capsys.readouterr().out
    assert run["answers_reused"] == {"hardcover": 0, "scout": 0}
    assert [token[0] for token in _plan(cleared, *again).operations()] == [so.SET_ORDER]
    # Answers recorded before the clear are stale against the cleared row.
    stale = _plan(cleared, *answers)
    assert stale.operations() == [] and [e["series_id"] for e in stale.sections["stale"]] == [str(DISCWORLD)]


# --- the scope: deterministic, named, and never a series with no works -------------------------------


def test_the_scope_is_the_first_n_by_id_or_the_named_series_and_skips_rows_with_no_works():
    rows = [_state(UUID(int=1000 + n), f"Series {n}", None) for n in range(5)]
    empty = _state(UUID(int=999), "No Works", None, works=())
    catalog = _catalog(*rows, empty)

    scope, no_works = so.choose_scope(catalog, limit=2)
    named, _ = so.choose_scope(catalog, only=[str(rows[3].id), str(empty.id)])

    assert scope == [str(rows[0].id), str(rows[1].id)] and no_works == [str(empty.id)]
    assert named == [str(rows[3].id)]
    plan = _plan(catalog)
    assert [e["series_id"] for e in plan.sections["no_works_not_asked"]] == [str(empty.id)]


def test_before_asking_the_run_names_the_series_it_will_ask(tmp_path, capsys):
    scout = FakeOrderScout({"Tide Tales": _answer(MATTERS)})

    _collect(_catalog(LABEL_ROW), FakeHardcover({}), scout, tmp_path / "a")

    assert f"  {LABEL_ONLY} Tide Tales" in capsys.readouterr().out


def test_a_change_to_the_kept_evidence_alone_changes_the_rows_token():
    kept = {"data": {"verdict": None}, "scout": {"answer": UNSURE}}
    first = _state(DISCWORLD, "Discworld", 1018, evidence=kept)
    other = _state(DISCWORLD, "Discworld", 1018, evidence={**kept, "scout": {"answer": MATTERS}})

    assert first.row_state() != other.row_state()


def test_a_kept_row_asked_without_a_hardcover_id_is_asked_again_once_it_has_one():
    kept = {"data": {"verdict": None, "hardcover_series_id": None}, "scout": {"answer": UNSURE}}

    assert not _state(LABEL_ONLY, "Tide Tales", None, evidence=kept).needs_asking()
    assert _state(LABEL_ONLY, "Tide Tales", 4242, evidence=kept).needs_asking()
    decided = _state(LABEL_ONLY, "Tide Tales", 4242, evidence=kept, decided_by=SCOUT)
    assert not decided.needs_asking()


def test_the_settle_check_replans_a_report_and_finds_nothing_once_it_is_applied():
    catalog = _catalog(DISCWORLD_ROW, POIROT_ROW)
    plan = _plan(
        catalog,
        _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)),
        _answers(POIROT_ROW, _found("hercule_poirot"), _scout(UNSURE)),
    )
    report = so.parse_report(so.serialize_report(plan, generated_at=ASKED_AT, database="db"))

    assert len(so.settle_check(catalog, report).left) == 2
    settled = so.settle_check(so.catalog_after(catalog, plan), report)
    assert settled.left == [] and settled.missing == [] and settled.settled


def test_the_settle_check_against_a_database_without_the_reports_rows_is_not_settled():
    catalog = _catalog(DISCWORLD_ROW)
    plan = _plan(catalog, _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)))
    report = so.parse_report(so.serialize_report(plan, generated_at=ASKED_AT, database="db"))

    found = so.settle_check(so.Catalog({}), report)

    assert found.left == [] and not found.settled
    assert [(e["series_id"], e["why"]) for e in found.missing] == [(str(DISCWORLD), "gone")]


def test_the_settle_check_refuses_another_database(monkeypatch, tmp_path, capsys):
    plan = _plan(_catalog(DISCWORLD_ROW), _answers(DISCWORLD_ROW, _found("discworld"), _scout(DOES_NOT_MATTER)))
    path = tmp_path / "r.json"
    path.write_text(so.serialize_report(plan, generated_at=ASKED_AT, database="prod:5432/librarian"), encoding="utf-8")
    monkeypatch.setattr(so, "database_label", lambda engine: "localhost:5432/copy")
    monkeypatch.setattr(so, "_read", lambda manager: so.Catalog({}))
    args = so.build_parser().parse_args(["--settle-check", "--report", str(path)])

    with pytest.raises(RepairRefusedError, match="generated against prod:5432/librarian"):
        so._settle(SimpleNamespace(engine=None), args)


# --- the scout's backend -----------------------------------------------------------------------------


def test_a_scout_whose_backend_does_not_enforce_the_shape_is_refused_unless_allowed(monkeypatch):
    monkeypatch.setenv("AGENT_BACKEND", "claude")
    monkeypatch.setenv("GEMINI_API_KEY", "fake")

    with pytest.raises(RepairRefusedError, match="--allow-prompt-json-scout"):
        so._order_scout(allow_prompt_json=False)
    assert so._order_scout(allow_prompt_json=True).backend == "claude"


# --- the apply's locks -------------------------------------------------------------------------------


class _RecordingSession:
    class _Result:
        def scalar(self):
            return True

        def all(self):
            return []

        def __iter__(self):
            return iter(())

    def __init__(self):
        self.sql: list[str] = []

    def get_bind(self):
        from types import SimpleNamespace

        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def execute(self, statement, *args):
        from sqlalchemy.dialects import postgresql

        self.sql.append(str(statement.compile(dialect=postgresql.dialect())))
        return self._Result()


def test_the_apply_takes_its_locks_in_the_one_order(monkeypatch):
    monkeypatch.setattr(so, "_require_schema", lambda session, outcome: None)
    session = _RecordingSession()
    report = so.Report(ASKED_AT, "db", so.PlanInputs(), ((so.SET_ORDER, str(DISCWORLD), "x"),))

    with pytest.raises(RepairRefusedError):
        so.apply_report(session, report)

    advisory = next(i for i, sql in enumerate(session.sql) if "pg_try_advisory_xact_lock" in sql)
    table = session.sql.index("LOCK TABLE series IN ROW EXCLUSIVE MODE")
    rows = next(i for i, sql in enumerate(session.sql) if "FOR NO KEY UPDATE" in sql)
    assert advisory < table < rows


# --- the announcement before asking is never lower than what the run spends -------------------------


def _announced_covers_spent(run):
    announced = run["announced"]
    assert announced["hardcover_requests"] >= run["hardcover_requests"]
    assert announced["questions"] >= run["questions_asked"]
    assert announced["billed_model_calls_at_most"] >= run["billed_model_calls"]


def test_the_announcement_covers_a_series_that_gained_a_hardcover_id(tmp_path):
    scout = FakeOrderScout({"Discworld": _answer(MATTERS)})
    _collect(_catalog(_state(DISCWORLD, "Discworld", None)), FakeHardcover({}), scout, tmp_path / "a")

    _answers_, run = _collect(
        _catalog(DISCWORLD_ROW), FakeHardcover({1018: _recorded_response("discworld")}), scout, tmp_path / "a"
    )

    assert run["questions_asked"] == 1 and run["announced"]["questions"] == 1
    _announced_covers_spent(run)


def test_the_announcement_covers_a_kept_failed_hardcover_answer(tmp_path):
    scout = FakeOrderScout({"Discworld": _answer(MATTERS)})
    hardcover = FakeHardcover({1018: {"errors": [{"message": "busy"}]}})
    _collect(_catalog(DISCWORLD_ROW), hardcover, scout, tmp_path / "a")
    hardcover.answers[1018] = _recorded_response("discworld")

    _answers_, run = _collect(_catalog(DISCWORLD_ROW), hardcover, scout, tmp_path / "a")

    assert run["hardcover_requests"] == 1 and run["questions_asked"] == 1
    _announced_covers_spent(run)


def test_the_announcement_covers_a_cleared_row(tmp_path):
    scout = FakeOrderScout({"Discworld": _answer(DOES_NOT_MATTER)})
    hardcover = FakeHardcover({1018: _recorded_response("discworld")})
    _collect(_catalog(DISCWORLD_ROW), hardcover, scout, tmp_path / "a")
    cleared = _catalog(_state(DISCWORLD, "Discworld", 1018, evidence={order.CLEARED_AT: "2026-12-26T12:00:00+00:00"}))

    _answers_, run = _collect(cleared, hardcover, scout, tmp_path / "a")

    assert run["hardcover_requests"] == 1 and run["questions_asked"] == 1
    _announced_covers_spent(run)


def test_the_report_states_how_many_series_are_left_to_ask_once_it_is_applied():
    rows = [_state(UUID(int=5000 + n), f"Series {n}", None) for n in range(45)]
    empty = _state(UUID(int=4999), "No Works", None, works=())
    catalog = _catalog(*rows, empty)
    answers = [_answers(row, None, _scout(MATTERS if n % 3 else UNSURE)) for n, row in enumerate(rows[:20])]

    plan = _plan(catalog, *answers)

    # 45 series with works, 20 answered (decided or kept for the owner): 25 left; the row with
    # no work is never asked.
    assert plan.measures["still_to_ask_after_apply"] == 25
    assert "Series still to ask after this report is applied: 25" in so.format_summary(plan, "db", None)


# --- what the task of a new series shares with this tool (enrichment/new_series_order.py) ------------


class _RowsSession:
    """Answers the three reads of `load_catalog` in their order, and keeps their SQL."""

    def __init__(self, *, authors=(), links=(), series=()):
        self._answers = [authors, links, series]
        self.sql: list[str] = []

    def execute(self, statement):
        from sqlalchemy.dialects import postgresql

        self.sql.append(str(statement.compile(dialect=postgresql.dialect())))
        return self._answers[len(self.sql) - 1]


def _series_row(evidence) -> SimpleNamespace:
    return SimpleNamespace(
        id=DISCWORLD,
        name="Discworld",
        hardcover_series_id=1018,
        alias_hardcover_ids=None,
        not_a_series_at=None,
        order_matters=True,
        order_decided_by=None,
        order_reason=None,
        order_evidence=evidence,
    )


def test_the_catalog_of_named_series_reads_only_their_rows():
    session = _RowsSession(series=[_series_row(None)])

    catalog = so.load_catalog(session, [DISCWORLD])

    assert set(catalog.series) == {str(DISCWORLD)}
    authors, links, series = session.sql
    assert "work_series.series_id IN" in authors and "work_series.series_id IN" in links
    assert "series.id IN" in series
    whole = _RowsSession()
    so.load_catalog(whole)
    assert all(" IN (" not in sql for sql in whole.sql)


def test_a_claim_on_a_row_is_no_part_of_the_row_the_plan_reads():
    """A claim taken or left behind between a dry run and its apply is not a decision: the
    reviewed report must still apply, and a ruling must not store the claim with the owner's
    word."""
    kept = {"cleared_at": ASKED_AT}
    claimed = {**kept, order.ASKING: {"token": "t", "at": ASKED_AT}}

    plain = so.load_catalog(_RowsSession(series=[_series_row(kept)])).series[str(DISCWORLD)]
    asking = so.load_catalog(_RowsSession(series=[_series_row(claimed)])).series[str(DISCWORLD)]
    fresh = so.load_catalog(_RowsSession(series=[_series_row(None)])).series[str(DISCWORLD)]
    only_claimed = so.load_catalog(
        _RowsSession(series=[_series_row({order.ASKING: {"token": "t", "at": ASKED_AT}})])
    ).series[str(DISCWORLD)]

    assert asking == plain and asking.row_state() == plain.row_state() and asking.cleared_at == ASKED_AT
    assert only_claimed == fresh and only_claimed.row_state() == fresh.row_state()


def test_one_question_becomes_the_record_a_plan_reads():
    volumes = [Volume("1", "Guards! Guards!")]
    scout = FakeOrderScout({"Discworld": _answer(DOES_NOT_MATTER)})

    record = so.ask_scout(scout, DISCWORLD_ROW, volumes, question="q", asked_by=so.NEW_SERIES_TASK, now=lambda: "then")

    assert scout.asked == [("Discworld", ("An Author",), tuple(volumes))]
    assert (record.status, record.question_sha256, record.asked_at, record.usage) == (so.VALID, "q", "then", ())
    assert record.answer.answer == DOES_NOT_MATTER and record.answer.reason == "A reason."
    assert dict(record.answer.evidence) == {
        "model": "fake-model",
        "prompt_version": 1,
        "asked_at": "then",
        "asked_by": so.NEW_SERIES_TASK,
    }


@pytest.mark.parametrize(
    ("given", "status", "detail"),
    [(None, so.NO_VALID_ANSWER, "no valid answer"), (RuntimeError("quota"), so.FAILED, "RuntimeError: quota")],
)
def test_a_question_with_no_usable_reply_is_a_record_without_an_answer(given, status, detail):
    record = so.ask_scout(FakeOrderScout({"Discworld": given}), DISCWORLD_ROW, [], question="q")

    assert (record.status, record.answer, record.detail) == (status, None, detail)


def test_the_report_lists_what_the_new_series_tasks_decided_for_the_owner_to_strike():
    """No report was reviewed before such a decision, so the next one must show it (the
    design's "the decisions made since the last report by lookups")."""

    def decided(series_id, name, *, matters, at, asked_by=so.NEW_SERIES_TASK, **more):
        scout = {"answer": MATTERS if matters else DOES_NOT_MATTER, "reason": "r", "asked_at": at}
        if asked_by:
            scout["asked_by"] = asked_by
        return _state(
            series_id,
            name,
            None,
            **{"decided_by": SCOUT, "order_matters": matters, "reason": "r", "evidence": {"scout": scout}, **more},
        )

    older = decided(DISCWORLD, "Older", matters=False, at="2026-12-28T10:00:00+00:00")
    newer = decided(CITY_WATCH, "Newer", matters=True, at="2026-12-29T10:00:00+00:00")
    by_report = decided(POIROT, "From a report", matters=False, at=ASKED_AT, asked_by=None)
    ruled = decided(ELDERLINGS, "Ruled since", matters=False, at=ASKED_AT, decided_by=OWNER)

    section = _plan(_catalog(older, newer, by_report, ruled)).sections["decided_by_new_series_tasks"]

    assert [(e["series_id"], e["order_matters"], e["decided_by"], e["reason"], e["asked_at"]) for e in section] == [
        (str(CITY_WATCH), True, SCOUT, "r", "2026-12-29T10:00:00+00:00"),
        (str(DISCWORLD), False, SCOUT, "r", "2026-12-28T10:00:00+00:00"),
    ]
