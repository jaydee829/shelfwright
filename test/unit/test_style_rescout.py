"""The re-scout tool without a database (etl/style_rescout.py): what a plan selects, what a
report must look like to be applied, the budget arithmetic, and how the apply loop behaves
when the budget runs out or the provider fails. The loop is driven with a fake
`scout_entity`; the real one runs in test/integration/test_style_rescout_db.py."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import style_rescout as sr
from agentic_librarian.style_vocab import prompt_store, research, settings
from agentic_librarian.style_vocab.pipeline import WORST_CASE_CALLS, WORST_CASE_GROUNDED_CALLS, CallCounts

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
INTERVALS = settings.Intervals(thin_recent_days=30, thin_older_days=180, search_failed_days=7, recent_work_years=1)


def _record(
    *,
    days_ago: float,
    thin=False,
    outcome="tagged",
    reason=None,
    failed_days_ago=None,
    failure=None,
    research_version=None,
) -> sr.RecordState:
    return sr.RecordState(
        scouted_at=NOW - timedelta(days=days_ago),
        outcome=outcome,
        outcome_reason=reason,
        thin=thin,
        last_failed_at=None if failed_days_ago is None else NOW - timedelta(days=failed_days_ago),
        last_failure_reason=failure,
        research_version=research_version,
    )


@pytest.mark.parametrize(
    ("record", "recent", "expected"),
    [
        (None, False, sr.NEVER_SCOUTED),
        (_record(days_ago=400), False, None),  # tagged, not thin: never due
        (_record(days_ago=31, thin=True), True, sr.THIN_DUE),
        (_record(days_ago=29, thin=True), True, None),
        (_record(days_ago=31, thin=True), False, None),  # an older work waits 180 days
        (_record(days_ago=181, thin=True), False, sr.THIN_DUE),
        (
            _record(days_ago=8, thin=True, outcome="not_enough_evidence", reason="search did not fire"),
            False,
            sr.FAILED_DUE,
        ),
        (_record(days_ago=6, thin=True, outcome="not_enough_evidence", reason="search did not fire"), False, None),
        # Not verified is thin, not a failed search: it waits the thin interval.
        (_record(days_ago=8, thin=True, outcome="not_enough_evidence", reason="not verified"), False, None),
        (_record(days_ago=181, thin=True, outcome="not_enough_evidence", reason="not verified"), False, sr.THIN_DUE),
        # A thin entity whose LATEST attempt failed outright is retried on the failed
        # interval, counted from the failure.
        (_record(days_ago=300, thin=True, failed_days_ago=8, failure="provider outage: 503"), False, sr.FAILED_DUE),
        (_record(days_ago=300, thin=True, failed_days_ago=8, failure="search did not fire"), False, sr.FAILED_DUE),
        (_record(days_ago=300, thin=True, failed_days_ago=2, failure="provider outage: 503"), False, None),
        # A re-scout that found too little evidence again is not a failed search: the thin
        # interval, counted from that attempt (else a book with no reviews is paid for weekly).
        (_record(days_ago=300, thin=True, failed_days_ago=8, failure="not verified"), False, None),
        (_record(days_ago=300, thin=True, failed_days_ago=181, failure="no sources"), False, sr.THIN_DUE),
        (_record(days_ago=300, thin=True, failed_days_ago=31, failure="evidence gave no tags"), True, sr.THIN_DUE),
        # Tagged and not thin: never due, even when an explicit re-scout of it failed.
        (_record(days_ago=300, failed_days_ago=8, failure="provider outage: 503"), False, None),
        (_record(days_ago=300, failed_days_ago=400, failure="not verified"), False, None),
        # A first scout that raised (service.record_scout_failure) is failed, not thin.
        (
            _record(
                days_ago=8,
                thin=True,
                outcome="not_enough_evidence",
                reason="ValueError: blocked",
                failed_days_ago=8,
                failure="ValueError: blocked",
            ),
            False,
            sr.FAILED_DUE,
        ),
        (_record(days_ago=8, thin=True, outcome="not_enough_evidence", reason="evidence gave no tags"), False, None),
        # A failure older than the stored scout is history, not the latest attempt.
        (_record(days_ago=2, thin=True, failed_days_ago=30, failure="provider outage: 503"), False, None),
    ],
)
def test_due_reason(record, recent, expected):
    assert sr.due_reason(record, now=NOW, intervals=INTERVALS, recent=recent) == expected


def _candidates() -> list[sr.Candidate]:
    def ids(prefix: str, n: int) -> list[UUID]:
        return [UUID(f"{prefix}0000000-0000-4000-8000-{i:012d}") for i in range(n)]

    out = [sr.Candidate("works", i, f"Work {n}", None) for n, i in enumerate(ids("a", 4))]
    out += [sr.Candidate("authors", i, f"Author {n}", None) for n, i in enumerate(ids("b", 2))]
    out += [sr.Candidate("editions", ids("c", 1)[0], "Work 0", _record(days_ago=200, thin=True))]
    out += [sr.Candidate("narrators", ids("d", 1)[0], "Narrator 0", _record(days_ago=1))]
    return out


def test_selection_lists_every_due_entity_with_its_reason_and_interleaves_the_kinds():
    selected = sr.select_entities(_candidates(), now=NOW, intervals=INTERVALS)
    assert [(e.kind, e.reason) for e in selected] == [
        ("works", "never_scouted"),
        ("authors", "never_scouted"),
        ("editions", "thin_due"),
        ("works", "never_scouted"),
        ("authors", "never_scouted"),
        ("works", "never_scouted"),
        ("works", "never_scouted"),
    ]
    assert [e.id for e in selected if e.kind == "works"] == sorted(e.id for e in selected if e.kind == "works")


def test_selection_only_reasons_and_limit():
    assert {e.kind for e in sr.select_entities(_candidates(), now=NOW, intervals=INTERVALS, only=["authors"])} == {
        "authors"
    }
    due = sr.select_entities(_candidates(), now=NOW, intervals=INTERVALS, reasons=sr.SWEEP_REASONS)
    assert [(e.kind, e.reason) for e in due] == [("editions", "thin_due")]
    limited = sr.select_entities(_candidates(), now=NOW, intervals=INTERVALS, limit=3)
    assert [e.kind for e in limited] == ["works", "authors", "editions"]


def test_explicit_ids_select_exactly_those_whatever_their_record_says():
    narrator = next(c for c in _candidates() if c.kind == "narrators")
    work = next(c for c in _candidates() if c.kind == "works")
    selected = sr.select_entities(
        _candidates(), now=NOW, intervals=INTERVALS, explicit=[("narrators", narrator.id), ("works", work.id)]
    )
    assert {(e.kind, e.id, e.reason) for e in selected} == {
        ("narrators", str(narrator.id), "explicit"),
        ("works", str(work.id), "explicit"),
    }


def test_an_explicit_id_that_is_not_a_scoutable_entity_is_refused():
    with pytest.raises(sr.RescoutRefusedError, match="not scoutable"):
        sr.select_entities(_candidates(), now=NOW, intervals=INTERVALS, explicit=[("works", uuid4())])


# --- thin entities scouted with an older research prompt (GH #214) ---------------------------------

_CURRENT = {"works": 1, "authors": 1, "narrators": 2, "editions": 2}


def _uuid(n: int) -> UUID:
    return UUID(f"e0000000-0000-4000-8000-{n:012d}")


def _prompt_candidates() -> list[sr.Candidate]:
    return [
        # Thin, scouted yesterday with research v1: due for the new prompt, whatever the interval.
        sr.Candidate("narrators", _uuid(1), "Older prompt", _record(days_ago=1, thin=True, research_version=1)),
        sr.Candidate("narrators", _uuid(2), "Current prompt", _record(days_ago=1, thin=True, research_version=2)),
        sr.Candidate("narrators", _uuid(3), "Not thin", _record(days_ago=1, research_version=1)),
        sr.Candidate("narrators", _uuid(4), "Never scouted", None),
        # No version recorded (written before ADR-079): older than any version.
        sr.Candidate("editions", _uuid(5), "Unrecorded", _record(days_ago=1, thin=True)),
        sr.Candidate(
            "editions",
            _uuid(6),
            "No evidence",
            _record(days_ago=1, thin=True, outcome="not_enough_evidence", reason="not verified", research_version=1),
        ),
        # A record from a newer checkout than this one is not older.
        sr.Candidate("editions", _uuid(7), "Newer prompt", _record(days_ago=1, thin=True, research_version=3)),
        sr.Candidate("works", _uuid(8), "A thin work", _record(days_ago=1, thin=True, research_version=0)),
    ]


def test_thin_older_prompt_selects_thin_entities_whose_research_prompt_is_older_than_the_checkouts():
    selected = sr.select_entities(
        _prompt_candidates(),
        now=NOW,
        intervals=INTERVALS,
        only=["narrators", "editions"],
        reasons=[sr.THIN_OLDER_PROMPT],
        research_versions=_CURRENT,
    )
    assert [(e.kind, e.label, e.reason) for e in selected] == [
        ("editions", "Unrecorded", "thin_older_prompt"),
        ("narrators", "Older prompt", "thin_older_prompt"),
        ("editions", "No evidence", "thin_older_prompt"),
    ]


@pytest.mark.parametrize(
    ("record", "listed"),
    [
        # Its latest attempt failed outright 2 days ago: inside the 7-day failed backoff.
        (_record(days_ago=300, thin=True, failed_days_ago=2, failure="search did not fire", research_version=1), False),
        (
            _record(days_ago=300, thin=True, failed_days_ago=2, failure="provider outage: 503", research_version=1),
            False,
        ),
        (
            _record(
                days_ago=2, thin=True, outcome="not_enough_evidence", reason="search did not fire", research_version=1
            ),
            False,
        ),
        # The backoff has elapsed: listed, though the 180-day thin interval has not.
        (_record(days_ago=300, thin=True, failed_days_ago=8, failure="search did not fire", research_version=1), True),
        (
            _record(
                days_ago=8, thin=True, outcome="not_enough_evidence", reason="search did not fire", research_version=1
            ),
            True,
        ),
        # Too little evidence is not a failure: no backoff applies, listed the next day.
        (_record(days_ago=300, thin=True, failed_days_ago=1, failure="not verified", research_version=1), True),
    ],
)
def test_thin_older_prompt_respects_the_failed_search_backoff(record, listed):
    selected = sr.select_entities(
        [sr.Candidate("narrators", _uuid(10), "Narrator", record)],
        now=NOW,
        intervals=INTERVALS,
        reasons=[sr.THIN_OLDER_PROMPT],
        research_versions=_CURRENT,
    )
    assert [e.reason for e in selected] == (["thin_older_prompt"] if listed else [])


def test_a_structural_reason_asked_for_wins_over_thin_older_prompt():
    candidates = [sr.Candidate("editions", _uuid(9), "Long thin", _record(days_ago=200, thin=True, research_version=1))]
    both = sr.select_entities(
        candidates,
        now=NOW,
        intervals=INTERVALS,
        reasons=[sr.THIN_DUE, sr.THIN_OLDER_PROMPT],
        research_versions=_CURRENT,
    )
    assert [e.reason for e in both] == ["thin_due"]
    only_prompt = sr.select_entities(
        candidates, now=NOW, intervals=INTERVALS, reasons=[sr.THIN_OLDER_PROMPT], research_versions=_CURRENT
    )
    assert [e.reason for e in only_prompt] == ["thin_older_prompt"]


def test_thin_older_prompt_is_opt_in_and_never_part_of_the_sweep():
    """A default plan and the unattended sweep select exactly what they did before."""
    default = sr.select_entities(_prompt_candidates(), now=NOW, intervals=INTERVALS, research_versions=_CURRENT)
    assert {e.reason for e in default} == {"never_scouted"}
    assert sr.THIN_OLDER_PROMPT not in sr.STRUCTURAL_REASONS + sr.SWEEP_REASONS
    args = sr.build_parser().parse_args(["--report", "r.json"])
    assert args.reasons == list(sr.STRUCTURAL_REASONS)
    args = sr.build_parser().parse_args(
        ["--report", "r.json", "--only", "narrators", "editions", "--reasons", "thin_older_prompt"]
    )
    assert (args.only, args.reasons) == (["narrators", "editions"], ["thin_older_prompt"])


def test_the_default_research_versions_are_the_checkouts_prompt_files():
    assert sr.current_research_versions() == {
        kind: prompt_store.load(research.RESEARCH_PROMPTS[entity]).version for kind, entity in sr.KINDS.items()
    }


@pytest.mark.parametrize(("stored", "expected"), [("2", 2), (None, None), ("x", None), ("0", None)])
def test_a_stored_research_version_is_read_as_a_positive_integer_or_none(stored, expected):
    assert sr.parse_research_version(stored) == expected


def test_a_report_with_thin_older_prompt_entities_round_trips():
    entities = (sr.PlannedEntity("narrators", str(uuid4()), sr.THIN_OLDER_PROMPT, "A Narrator"),)
    report = sr.Report(NOW.isoformat(), "localhost:5432/test", entities, {"only": ["narrators"]})
    assert sr.parse_report(sr.serialize_report(report)) == report


def test_ids_file_parsing():
    a, b = uuid4(), uuid4()
    text = f"# pilot\nwork:{a}\n\n  narrators: {b}  # second\n"
    assert sr.parse_ids_file(text) == [("works", a), ("narrators", b)]
    with pytest.raises(sr.RescoutRefusedError, match="line 1"):
        sr.parse_ids_file("works:not-a-uuid")
    with pytest.raises(sr.RescoutRefusedError, match="unknown kind"):
        sr.parse_ids_file(f"books:{a}")


# --- report -----------------------------------------------------------------------------------------


def _report(n: int = 3) -> sr.Report:
    entities = tuple(sr.PlannedEntity("works", str(uuid4()), "never_scouted", f"Work {i}") for i in range(n))
    return sr.Report(NOW.isoformat(), "localhost:5432/test", entities, {"only": ["works"]})


def test_a_report_round_trips():
    report = _report()
    parsed = sr.parse_report(sr.serialize_report(report))
    assert parsed == report
    payload = json.loads(sr.serialize_report(report))
    assert payload["summary"] == {
        "entities": 3,
        "by_kind": {"works": 3, "authors": 0, "editions": 0, "narrators": 0},
        "by_reason": {"never_scouted": 3, "failed_due": 0, "thin_due": 0, "thin_older_prompt": 0, "explicit": 0},
    }
    assert payload["estimate"]["worst_case"]["calls"] == 3 * WORST_CASE_CALLS
    assert payload["estimate"]["worst_case"]["grounded_calls"] == 3 * WORST_CASE_GROUNDED_CALLS
    assert payload["estimate"]["typical"]["calls_by_phase"] == {"research": 3, "classify": 9, "probe": 3, "memory": 3}


def _edited(mutate) -> str:
    payload = json.loads(sr.serialize_report(_report()))
    mutate(payload)
    return json.dumps(payload)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p["entities"].pop(), "summary.entities"),
        (lambda p: (p["entities"].pop(), p["summary"].update(entities=2)), "edited"),
        (lambda p: p["entities"][0].update(id=str(uuid4())), "edited"),
        (lambda p: p["entities"][0].update(kind="authors"), "edited"),
        (lambda p: p["entities"][0].update(reason="explicit"), "edited"),
        (lambda p: p["entities"].reverse(), "edited"),
        (lambda p: p["entities"].append(dict(p["entities"][0])), "more than once"),
        (lambda p: p["entities"][0].update(id="NOT-A-UUID"), "not a UUID"),
        (lambda p: p["entities"][0].update(kind="books"), "unknown kind"),
        (lambda p: p.update(tool="isbn-repair-145"), "not a style re-scout report"),
        (lambda p: p.update(format_version=2), "format version"),
        (lambda p: p.update(generated_at="2026-12-12T12:00:00"), "time zone"),
    ],
)
def test_an_edited_or_foreign_report_is_refused(mutate, message):
    with pytest.raises(sr.ReportError, match=message):
        sr.parse_report(_edited(mutate))


def test_editing_only_a_label_is_not_a_change_to_what_is_scouted():
    parsed = sr.parse_report(_edited(lambda p: p["entities"][0].update(label="A corrected title")))
    assert parsed.entities[0].label == "A corrected title"


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini-2.5-flash", (settings.PROMPT, 35.0, 1500, settings.DAY)),
        ("gemini-2.5-flash-lite", (settings.PROMPT, 35.0, 1500, settings.DAY)),
        ("gemini-3-flash-preview", (settings.QUERY, 14.0, 5000, settings.MONTH)),
        ("gemini-3.8-flash", (settings.QUERY, 14.0, 5000, settings.MONTH)),
        ("gemini-4-hydrogen", (settings.QUERY, 14.0, 5000, settings.MONTH)),
    ],
)
def test_grounding_is_billed_per_prompt_on_2_5_and_per_query_from_3_on(model, expected):
    assert settings.grounding_billing(model) == expected


def test_cost_assumptions_follow_the_configured_models(monkeypatch):
    monkeypatch.setenv("STYLE_RESEARCH_MODEL", "gemini-3-flash-preview")
    monkeypatch.setenv("STYLE_CLASSIFY_MODEL", "gemini-2.5-flash-lite")
    cost = settings.cost_assumptions()
    assert (cost.grounding_unit, cost.grounding_price_per_1000, cost.grounding_free_units) == (
        settings.QUERY,
        14.0,
        5000,
    )
    assert (cost.research_input_per_million, cost.research_output_per_million) == (0.50, 3.00)
    assert (cost.classify_input_per_million, cost.classify_output_per_million) == (0.10, 0.40)
    monkeypatch.setenv("STYLE_COST_GROUNDING_PER_1000", "20")
    assert settings.cost_assumptions().grounding_price_per_1000 == 20.0


def test_the_estimate_bills_one_unit_per_research_call_when_billing_is_per_prompt():
    cost = settings.CostAssumptions(
        grounding_unit=settings.PROMPT, grounding_price_per_1000=35.0, grounding_free_units=1500
    )
    typical = sr.estimate(2000, cost)["typical"]
    assert typical["billed_grounding_units_assumed"] == 2000
    assert typical["grounding_usd_no_free_allowance"] == 70.0
    assert typical["grounding_usd_after_one_free_period"] == 17.5
    assert (typical["free_periods_to_cover"], typical["free_period"]) == (2, settings.DAY)


def test_the_estimate_multiplies_out_its_stated_assumptions():
    cost = settings.CostAssumptions(
        grounding_unit=settings.QUERY,
        grounding_price_per_1000=14.0,
        grounding_free_units=5000,
        grounding_free_period=settings.MONTH,
        queries_per_research_call=3.0,
        research_input_per_million=1.0,
        research_output_per_million=2.0,
        classify_input_per_million=1.0,
        classify_output_per_million=2.0,
        research_input_tokens=1000,
        research_output_tokens=1000,
        classify_input_tokens=1000,
        classify_output_tokens=100,
    )
    typical = sr.estimate(2000, cost)["typical"]
    assert typical["billed_grounding_units_assumed"] == 6000
    assert typical["grounding_usd_no_free_allowance"] == 84.0
    assert typical["grounding_usd_after_one_free_period"] == 14.0
    assert (typical["free_periods_to_cover"], typical["free_period"]) == (2, settings.MONTH)
    # 2000 research x (1000 + 2000) + 10000 ungrounded x (1000 + 200) micro-dollars
    assert typical["tokens_usd"] == 18.0
    assert typical["total_usd_no_free_allowance"] == 102.0


def test_candidate_statements_name_their_columns_and_exclude_what_cannot_be_scouted():
    sql = {
        kind: str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for kind, statement in sr.candidate_statements().items()
    }
    assert set(sql) == set(sr.KINDS)
    for text in sql.values():
        # EXISTS (SELECT * ...) reads no column; nothing else may select a whole row.
        assert "*" not in text.replace("EXISTS (SELECT *", "EXISTS (SELECT")
        assert "LEFT OUTER JOIN style_scout_records" in text
    assert "work_contributors.role = 'Author'" in sql["works"]
    assert "editions.format = 'audiobook'" in sql["editions"]
    assert "edition_narrators.narrator_id = narrators.id" in sql["narrators"]
    assert "work_contributors.author_id = authors.id" in sql["authors"]
    # Each kind reads its own research prompt's version, by name (GH #214).
    for kind, entity in sr.KINDS.items():
        assert f"style_scout_records.prompt_versions ->> '{research.RESEARCH_PROMPTS[entity]}'" in sql[kind]


# --- prompt versions (ADR-079) ----------------------------------------------------------------------


def test_the_report_and_the_dry_run_state_the_prompt_versions_the_run_will_use():
    report = _report()
    payload = json.loads(sr.serialize_report(report))
    assert payload["settings"]["prompt_versions"] == prompt_store.current_versions()
    assert sr.parse_report(sr.serialize_report(report)) == report
    summary = sr.format_plan_summary(report)
    expected = ", ".join(f"{name} v{version}" for name, version in prompt_store.current_versions().items())
    assert f"Prompt versions: {expected}" in summary


@pytest.mark.parametrize(
    ("entity", "key"),
    [("works", "research_work"), ("authors", "research_author"), ("narrators", "research_narrator")],
)
def test_the_research_version_count_reads_the_kinds_own_key_and_groups_in_a_subquery(entity, key):
    """Grouping by `prompt_versions ->> %(param)s` directly would bind the key twice, and
    Postgres refuses a GROUP BY whose expression differs from the select's by a parameter."""
    statement = sr.research_version_counts(sr.KINDS[entity])
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert f"style_scout_records.prompt_versions ->> '{key}'" in sql
    assert f"style_scout_records.{entity[:-1]}_id IS NOT NULL" in sql
    assert "GROUP BY anon_1.version" in sql


def test_the_apply_summary_counts_records_by_research_prompt_version():
    row = {
        "records": 5,
        "tagged": 4,
        "not_enough_evidence": 1,
        "thin": 1,
        "last_attempt_failed": 0,
        "fields_from_evidence": 20,
        "fields_from_memory": 3,
        "fields_empty": 40,
        "research_prompt_versions": {"1": 2, "2": 1, "unrecorded": 2},
    }
    coverage = {"by_kind": {"works": row}, "proposed_tags_in_vocabulary": 0}
    summary = sr.format_apply_summary(sr.ApplyResult(), sr.Budget(10, 10), coverage)
    assert "    research_work: v1 2, v2 1, before versioning 2" in summary


# --- budget -----------------------------------------------------------------------------------------


def _calls(grounded: int, ungrounded: int) -> CallCounts:
    calls = CallCounts()
    calls.add("research", grounded)
    calls.add("classify", ungrounded)
    return calls


def test_budget_reserves_the_worst_case_of_every_subject_in_flight():
    budget = sr.Budget(max_calls=2 * WORST_CASE_CALLS, max_grounded_calls=100)
    assert budget.can_start()
    budget.start()
    assert budget.can_start()
    budget.start()
    assert not budget.can_start()  # two worst cases are reserved; a third does not fit
    budget.finish(_calls(1, 5))  # it used 6 of its 8
    assert not budget.can_start()  # 6 used + 8 reserved + 8 more > 16
    budget.finish(_calls(1, 1))
    assert (budget.used_calls, budget.used_grounded, budget.in_flight) == (8, 2, 0)
    assert budget.can_start()  # 8 used + 8 = 16


def test_the_grounded_budget_stops_a_subject_even_when_total_calls_remain():
    budget = sr.Budget(max_calls=1000, max_grounded_calls=WORST_CASE_GROUNDED_CALLS + 1)
    budget.start()
    budget.finish(_calls(2, 5))
    assert not budget.can_start()  # 2 used + 3 worst case > 4


# --- the apply loop, with a fake scout_entity ---------------------------------------------------------


@pytest.fixture
def loop(monkeypatch):
    """apply_report with the database out of the picture: the lock is granted, profiles are
    not recomputed, and `scout_entity` is whatever the test installs."""
    manager = MagicMock()
    connection = manager.engine.connect.return_value.execution_options.return_value
    connection.execute.return_value.scalar.return_value = True
    monkeypatch.setattr(sr, "recompute_profiles", lambda db_manager, authors: 0)
    sleeps: list[float] = []

    def run(report, behaviour, budget, **kwargs):
        lock = threading.Lock()
        seen: list[str] = []

        def fake_scout_entity(db_manager, scout, planned, *, since):
            with lock:
                seen.append(planned.id)
                attempt = seen.count(planned.id)
            return behaviour(planned, attempt)

        monkeypatch.setattr(sr, "scout_entity", fake_scout_entity)
        result = sr.apply_report(
            manager, report, object(), budget, min_interval=0, outage_pause=5, sleep=sleeps.append, **kwargs
        )
        return result, seen

    run.sleeps = sleeps
    run.connection = connection
    return run


def _ok(planned, calls=(1, 5)):
    return sr.EntityOutcome(planned, sr.SCOUTED, "tagged", _calls(*calls))


def test_the_loop_stops_at_the_budget_and_reports_what_remains(loop):
    report = _report(5)
    budget = sr.Budget(max_calls=2 * WORST_CASE_CALLS + 2, max_grounded_calls=100)
    result, seen = loop(report, lambda planned, attempt: _ok(planned), budget, concurrency=1)

    # Each subject used 6 calls: after two, 12 used + 8 worst case > 18.
    assert seen == [e.id for e in report.entities[:2]]
    assert result.stopped == "budget"
    assert [e.id for e in result.remaining] == [e.id for e in report.entities[2:]]
    assert budget.used_calls == 12 <= budget.max_calls
    assert result.calls.total == 12


@pytest.mark.parametrize("concurrency", [1, 2, 4])
def test_the_budget_is_never_exceeded_whatever_the_concurrency(loop, concurrency):
    report = _report(12)
    budget = sr.Budget(max_calls=40, max_grounded_calls=9)
    result, _seen = loop(report, lambda planned, attempt: _ok(planned, (3, 5)), budget, concurrency=concurrency)

    assert budget.used_calls <= 40
    assert budget.used_grounded <= 9
    assert result.stopped == "budget"
    assert result.count(sr.SCOUTED) + len(result.remaining) == 12
    assert result.count(sr.SCOUTED) == 3  # three subjects use the nine grounded calls


def test_a_rejected_key_stops_the_run_at_once_with_no_retry(loop):
    report = _report(4)

    def behaviour(planned, attempt):
        if planned.id == report.entities[1].id:
            return sr.EntityOutcome(planned, sr.OUTAGE, "403 key rejected", _calls(1, 0), transient=False)
        return _ok(planned)

    result, seen = loop(report, behaviour, sr.Budget(1000, 1000), concurrency=1)

    assert seen == [report.entities[0].id, report.entities[1].id]  # nothing after the outage
    assert result.stopped == sr.OUTAGE
    assert result.stop_detail == "403 key rejected"
    assert [e.id for e in result.remaining] == [e.id for e in report.entities[1:]]
    assert loop.sleeps == []
    assert result.calls.grounded == 2  # the failed call is still counted


def test_a_transient_outage_pauses_once_retries_the_subject_and_carries_on(loop):
    report = _report(3)

    def behaviour(planned, attempt):
        if planned.id == report.entities[0].id and attempt == 1:
            return sr.EntityOutcome(planned, sr.OUTAGE, "429", _calls(1, 0), transient=True)
        return _ok(planned)

    result, seen = loop(report, behaviour, sr.Budget(1000, 1000), concurrency=1)

    assert seen == [report.entities[0].id, report.entities[0].id, report.entities[1].id, report.entities[2].id]
    assert loop.sleeps == [5]
    assert result.stopped is None
    assert result.remaining == []
    assert result.count(sr.SCOUTED) == 3


def test_an_outage_that_outlasts_the_pause_stops_the_run_without_spending_on_other_subjects(loop):
    report = _report(4)

    def behaviour(planned, attempt):
        return sr.EntityOutcome(planned, sr.OUTAGE, "503 overloaded", _calls(1, 0), transient=True)

    result, seen = loop(report, behaviour, sr.Budget(1000, 1000), concurrency=1)

    # The first subject, once more after the pause, and nothing else.
    assert seen == [report.entities[0].id, report.entities[0].id]
    assert loop.sleeps == [5]
    assert result.stopped == sr.OUTAGE
    assert [e.id for e in result.remaining] == [e.id for e in report.entities]
    assert result.outcomes == []


def test_a_failing_closing_recompute_still_returns_the_paid_runs_tally(loop, monkeypatch):
    def boom(db_manager, authors):
        raise RuntimeError("connection lost")

    monkeypatch.setattr(sr, "recompute_profiles", boom)
    report = _report(2)
    result, _seen = loop(report, lambda planned, attempt: _ok(planned), sr.Budget(1000, 1000))

    assert result.count(sr.SCOUTED) == 2 and result.calls.total == 12
    assert result.recompute_error == "RuntimeError: connection lost"
    summary = sr.format_apply_summary(result, sr.Budget(1000, 1000), {"by_kind": {}, "proposed_tags_in_vocabulary": 0})
    assert "the closing recompute failed (RuntimeError: connection lost)" in summary
    assert "Calls: 12 of 1000" in summary


# --- missed searches (the edition-retry experiment, ADR-080) -------------------------------------------


def _miss(attempt, record, answer_format, redirects=0):
    from agentic_librarian.style_vocab.research import MissedSearch

    return MissedSearch(attempt, record, answer_format, redirects, 0, 500)


def _outcome(kind, misses):
    planned = sr.PlannedEntity(kind, str(uuid4()), "never_scouted")
    return sr.EntityOutcome(planned, sr.SCOUTED, "tagged", _calls(1, 0), missed_attempts=tuple(misses))


def _missed_result():
    return sr.ApplyResult(
        outcomes=[
            # The pilot's case: the first call had no record, the retry searched.
            _outcome("editions", [_miss(1, "absent", "lines")]),
            _outcome("editions", [_miss(1, "absent", "fenced_json", 3), _miss(2, "empty", "prose")]),
            _outcome("editions", []),
            _outcome("works", [_miss(1, "empty", "lines")]),
            _outcome("works", []),
            _outcome("authors", []),
        ]
    )


def test_missed_searches_are_tallied_by_kind():
    tally = sr.missed_search_tally(_missed_result())
    assert tally == {
        "editions": {
            "entities": 2,
            "missed_attempts": 3,
            "record_absent": 2,
            "record_empty": 1,
            "record_unreported": 0,
            "with_redirect_links": 1,
            "by_answer_format": {"fenced_json": 1, "lines": 1, "prose": 1},
        },
        "works": {
            "entities": 1,
            "missed_attempts": 1,
            "record_absent": 0,
            "record_empty": 1,
            "record_unreported": 0,
            "with_redirect_links": 0,
            "by_answer_format": {"lines": 1},
        },
    }


def test_the_apply_summary_prints_the_missed_search_tally():
    summary = sr.format_apply_summary(
        _missed_result(), sr.Budget(1000, 1000), {"by_kind": {}, "proposed_tags_in_vocabulary": 0}
    )
    assert "Missed searches (research calls with no search record), by kind:" in summary
    assert (
        "  editions: 3 missed calls in 2 entities; record absent 2, empty 1, unreported 0; "
        "with redirect links 1; answers fenced_json 1, lines 1, prose 1"
    ) in summary
    assert (
        "  works: 1 missed calls in 1 entities; record absent 0, empty 1, unreported 0; "
        "with redirect links 0; answers lines 1"
    ) in summary
    assert "authors:" not in summary.split("Missed searches", 1)[1].split("\n\n", 1)[0]


def test_a_run_with_no_missed_search_says_so():
    result = sr.ApplyResult(outcomes=[_outcome("works", []), _outcome("editions", [])])
    assert sr.missed_search_tally(result) == {}
    summary = sr.format_apply_summary(result, sr.Budget(1000, 1000), {"by_kind": {}, "proposed_tags_in_vocabulary": 0})
    assert "Missed searches (research calls with no search record): none" in summary


@pytest.mark.parametrize(
    ("misses", "suffix"),
    [
        ([], ""),
        ([_miss(1, "absent", "lines")], "  missed search: call 1 record absent, lines, 0 redirect links"),
        (
            [_miss(1, "absent", "fenced_json", 3), _miss(2, "empty", "prose")],
            "  missed search: call 1 record absent, fenced_json, 3 redirect links;"
            " call 2 record empty, prose, 0 redirect links",
        ),
    ],
)
def test_each_entitys_progress_line_names_its_missed_searches(misses, suffix):
    outcome = _outcome("editions", misses)
    assert sr.format_outcome_line(outcome) == f"  scouted       {outcome.entity.key}  tagged{suffix}"


@pytest.mark.parametrize("behaviour", [None, "no_search"])
def test_scouting_an_entity_carries_the_research_notes_missed_searches(monkeypatch, behaviour):
    from agentic_librarian.style_vocab import service
    from agentic_librarian.style_vocab.pipeline import Subject
    from test.style_fakes import NO_SEARCH_MISSES, FakeScout

    monkeypatch.setattr(
        sr, "load_subject", lambda session, entity, entity_id: Subject(entity, entity_id, title="Book", authors=("A",))
    )
    monkeypatch.setattr(sr, "_attempted_since", lambda *a: False)
    monkeypatch.setattr(sr, "_authors_touched", lambda *a: ())
    monkeypatch.setattr(service, "store_scout", lambda session, *a, **k: service.StoreResult("tagged"))
    scout = FakeScout({"Book": behaviour} if behaviour else {})

    outcome = sr.scout_entity(
        _CountingManager(), scout, sr.PlannedEntity("works", str(uuid4()), "never_scouted"), since=NOW
    )

    assert outcome.status == sr.SCOUTED
    assert outcome.missed_attempts == (NO_SEARCH_MISSES if behaviour else ())


def test_failed_and_skipped_entities_do_not_stop_the_run(loop):
    report = _report(3)
    statuses = {report.entities[0].id: sr.FAILED, report.entities[1].id: sr.MISSING, report.entities[2].id: sr.SCOUTED}

    def behaviour(planned, attempt):
        return sr.EntityOutcome(planned, statuses[planned.id], "", _calls(1, 0))

    result, _seen = loop(report, behaviour, sr.Budget(1000, 1000))
    assert result.stopped is None
    assert sorted(o.status for o in result.outcomes) == sorted([sr.FAILED, sr.MISSING, sr.SCOUTED])


class _CountingManager:
    """A db_manager whose sessions only count how many are open."""

    def __init__(self):
        self.open = 0

    def get_session(self):
        manager = self

        class _Session:
            def __enter__(self):
                manager.open += 1
                return MagicMock()

            def __exit__(self, *exc):
                manager.open -= 1
                return False

        return _Session()


@pytest.mark.parametrize("behaviour", [None, "not_verified", ValueError("blocked response")])
def test_no_session_is_open_during_any_scout_call_of_the_rescout(monkeypatch, behaviour):
    """The #94 rule for the re-scout: names are read and the session closes, the scout runs
    with none, then a new short transaction stores (or notes the failure)."""
    from agentic_librarian.style_vocab import service
    from agentic_librarian.style_vocab.pipeline import Subject
    from agentic_librarian.style_vocab.vocabulary import Entity
    from test.style_fakes import FakeScout

    work_id = uuid4()
    monkeypatch.setattr(
        sr, "load_subject", lambda session, entity, entity_id: Subject(entity, entity_id, title="Book", authors=("A",))
    )
    monkeypatch.setattr(sr, "_attempted_since", lambda *a: False)
    monkeypatch.setattr(sr, "_authors_touched", lambda *a: ())
    stores: list[int] = []
    manager = _CountingManager()
    monkeypatch.setattr(
        service, "store_scout", lambda session, *a, **k: stores.append(manager.open) or service.StoreResult("tagged")
    )
    monkeypatch.setattr(service, "record_scout_failure", lambda session, *a, **k: stores.append(manager.open) or True)
    open_during_calls: list[int] = []
    scout = FakeScout(
        {"Book": behaviour} if behaviour else {}, on_call=lambda m, k: open_during_calls.append(manager.open)
    )

    outcome = sr.scout_entity(manager, scout, sr.PlannedEntity("works", str(work_id), "never_scouted"), since=NOW)

    assert open_during_calls and max(open_during_calls) == 0  # THE assertion
    assert stores == [1]  # one store or failure note, in a session of its own
    assert manager.open == 0
    assert outcome.status == (sr.FAILED if isinstance(behaviour, Exception) else sr.SCOUTED)
    assert Entity.WORK is sr.KINDS["works"]


def test_a_second_apply_is_refused_while_another_holds_the_lock(loop):
    loop.connection.execute.return_value.scalar.return_value = False
    with pytest.raises(sr.RescoutRefusedError, match="another style re-scout apply is running"):
        loop(_report(1), lambda planned, attempt: _ok(planned), sr.Budget(1000, 1000))
    loop.connection.close.assert_called_once()


# --- reports in Cloud Storage and the approval pin (Cloud Run jobs) ------------------------------------


@pytest.mark.parametrize(
    ("value", "now", "expected"),
    [
        (
            "gs://b/style-rescout/sweep-{stamp}.json",
            datetime(2026, 12, 14, 8, 30, 5, 123456, tzinfo=UTC),
            "gs://b/style-rescout/sweep-20261214T083005Z.json",
        ),
        # A plan's time is stamped in UTC whatever zone it is expressed in.
        (
            "data/reports/{stamp}.json",
            datetime(2026, 12, 14, 0, 30, tzinfo=timezone(timedelta(hours=-8))),
            "data/reports/20261214T083000Z.json",
        ),
        ("data/reports/fixed.json", datetime(2026, 12, 14, tzinfo=UTC), "data/reports/fixed.json"),
    ],
)
def test_a_plan_location_stamps_the_plans_utc_time(value, now, expected):
    assert sr.plan_location(value, now) == expected


SHA = "a" * 64


@pytest.mark.parametrize(
    ("expected", "required", "refusal"),
    [
        (None, False, None),  # an operator's shell: no pin, as before
        (SHA, False, None),
        (SHA.upper(), True, None),
        (f"  {SHA}\n", True, None),  # pasted with whitespace
        (None, True, "no approved SHA-256 is set"),
        ("unapproved", True, "not a SHA-256"),  # the job before the owner approves a report
        ("", True, "not a SHA-256"),  # a pin blanked by hand is not "no pin"
        ("b" * 64, True, "the file changed since it was approved"),
        ("b" * 64, False, "the file changed since it was approved"),
    ],
)
def test_the_report_pin(expected, required, refusal):
    if refusal is None:
        sr.check_report_pin(SHA, expected, required=required)
    else:
        with pytest.raises(sr.RescoutRefusedError, match=refusal):
            sr.check_report_pin(SHA, expected, required=required)


@pytest.mark.parametrize(
    ("target", "report_database", "accepted", "outcome"),
    [
        ("h:5432/db", "h:5432/db", None, None),
        ("h:5432/db", "h:5432/db", "other", None),
        ("/cloudsql/p:r:i/db", "localhost:5433/db", "localhost:5433/db", "NOTE"),
        ("/cloudsql/p:r:i/db", "localhost:5433/db", None, "REFUSED"),
        ("/cloudsql/p:r:i/db", "localhost:5433/db", "localhost:5433/other", "REFUSED"),
        ("/cloudsql/p:r:i/db", "localhost:5433/db", "", "REFUSED"),
    ],
)
def test_a_report_from_another_address_needs_that_address_named(target, report_database, accepted, outcome):
    if outcome == "REFUSED":
        with pytest.raises(sr.RescoutRefusedError, match=f"--accept-report-database '{report_database}'"):
            sr.check_database(target, report_database, accepted)
        return
    note = sr.check_database(target, report_database, accepted)
    assert (note is not None) == (outcome == "NOTE")
    if note:
        assert report_database in note and target in note


@pytest.mark.parametrize(
    ("url", "label"),
    [
        ("postgresql://u:secret@localhost:5433/agentic_librarian", "localhost:5433/agentic_librarian"),
        (
            "postgresql+psycopg2://u:secret@/agentic_librarian?host=/cloudsql/proj:us-central1:librarian-sql",
            "/cloudsql/proj:us-central1:librarian-sql/agentic_librarian",
        ),
    ],
)
def test_the_database_label_names_the_socket_and_never_the_credentials(url, label):
    from sqlalchemy import create_engine

    engine = create_engine(url)
    try:
        assert sr.database_label(engine) == label
        assert "secret" not in sr.database_label(engine) and "u:" not in sr.database_label(engine)
    finally:
        engine.dispose()


def test_the_tool_runs_as_a_module_the_way_the_cloud_run_job_starts_it():
    """The production image has the installed package and no scripts/ directory."""
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, "-m", "agentic_librarian.etl.style_rescout", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert "--expect-report-sha256" in done.stdout and "--require-report-sha256" in done.stdout
