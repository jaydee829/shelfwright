"""Selection and summary maths of the grounded-JSON trial (scripts/grounded_json_trial.py)."""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "grounded_json_trial.py"
_spec = importlib.util.spec_from_file_location("grounded_json_trial", _SCRIPT)
trial = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trial)


class _RecordingConn:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, stmt, *args, **kwargs):
        self.statements.append(
            str(stmt.compile(dialect=postgresql.dialect())) if hasattr(stmt, "compile") else str(stmt)
        )
        return self

    def all(self):
        return []

    def __iter__(self):
        return iter([])


def test_selection_sql_is_read_only_and_column_explicit():
    conn = _RecordingConn()
    trial.set_read_only(conn)
    trial.audiobook_editions(conn)
    trial.load_stored_tropes(conn, [])
    trial.sample_work_rows(conn)

    assert conn.statements[0] == "SET TRANSACTION READ ONLY"
    joined = " ".join(conn.statements).upper()
    for verb in ("INSERT", "UPDATE", "DELETE"):
        assert verb not in joined
    assert "SELECT *" not in joined
    assert "TROPES.STATUS" in joined


def _row(variant, **kw):
    base = {
        "variant": variant,
        "searched": True,
        "n_queries": 1,
        "json_valid": True,
        "narrator_verdict": "exact",
        "kind": "audiobook",
    }
    return {**base, **kw}


def test_summary_counts_per_variant():
    rows = [
        _row("a", searched=True, n_queries=2),
        _row("a", searched=False, n_queries=0, narrator_verdict="disjoint"),
        _row("a", searched=True, n_queries=1, json_valid=False, narrator_verdict="missing"),
        _row("a", searched=True, n_queries=3, narrator_verdict="subset"),
        _row("b", searched=True, n_queries=1),
        _row("c", kind="trope", searched=False, n_queries=0, narrator_verdict=None),
    ]
    summary = trial.summarise(rows)

    assert summary["a"]["items"] == 4
    assert summary["a"]["searched_rate"] == pytest.approx(0.75)
    assert summary["a"]["json_valid_rate"] == pytest.approx(0.75)
    assert summary["a"]["mean_searches"] == pytest.approx(1.5)
    # exact + subset count as agreeing; missing is not scored; disjoint is a miss.
    assert summary["a"]["narrator_agreement"] == pytest.approx(2 / 3)
    assert summary["b"]["narrator_agreement"] == pytest.approx(1.0)
    assert summary["c"]["narrator_agreement"] is None
    assert summary["c"]["searched_rate"] == 0.0


def test_trope_overlap_normalises_names():
    stored = ["The Chosen One", "Found Family"]
    found = ["the chosen one", "Found Family (Subverted)", "Unrelated Trope"]
    overlap = trial.trope_overlap(stored, found)
    assert overlap["matched"] == 1
    assert overlap["stored"] == 2
    assert overlap["found"] == 3


def test_variant_prompts_differ_as_specified():
    json_p = trial.build_prompt("prompt_json", "audiobook", "Dune", "Frank Herbert")
    schema_p = trial.build_prompt("schema_search", "audiobook", "Dune", "Frank Herbert")
    exact_p = trial.build_prompt("schema_exact_search", "audiobook", "Dune", "Frank Herbert")
    assert "Return ONLY a raw JSON object" in json_p
    assert "raw JSON" not in schema_p
    assert exact_p.startswith('First run this exact Google search: "Dune Frank Herbert audiobook narrator length"')
    assert exact_p.endswith(schema_p)
    trope_exact = trial.build_prompt("schema_exact_search", "trope", "Dune", "Frank Herbert")
    assert '"Dune Frank Herbert tropes themes"' in trope_exact.splitlines()[0]


def test_variants_flag_defaults_to_all_and_selects_one():
    assert trial.parse_args([]).variants == list(trial.VARIANTS)
    assert trial.parse_args(["--variants", "schema_search"]).variants == ["schema_search"]
    with pytest.raises(SystemExit):
        trial.parse_args(["--variants", "schema_serch"])


def test_run_trial_asks_only_the_chosen_variants(monkeypatch):
    asked: list[str] = []

    def fake_ask(llm, variant, schema, prompt):
        asked.append(variant)
        return {"data": None, "searched": True, "queries": ["q"], "sources": 0}

    monkeypatch.setattr(trial, "GeminiGroundedLLM", lambda: object())
    monkeypatch.setattr(trial, "HardcoverScout", lambda: object())
    monkeypatch.setattr(trial, "_ask", fake_ask)
    monkeypatch.setattr(trial, "PAUSE_SECONDS", 0)
    items = [{"kind": "trope", "title": "Dune", "author": "Frank Herbert", "stored_tropes": []}]

    rows, stopped = trial.run_trial(items, trial.Counter(), variants=["schema_search"])

    assert asked == ["schema_search"]
    assert [r["variant"] for r in rows] == ["schema_search"]
    assert stopped is None


def test_report_records_the_transport_and_variants(monkeypatch):
    monkeypatch.setenv("GROUNDED_TRANSPORT", "interactions")
    args = trial.parse_args(["--variants", "schema_search", "--seed", "7"])

    plan = {"items": 3, "worst_case_model_calls": 6}

    report = trial.build_report(
        args, trial.Counter(calls=2), {"schema_search": {}}, [], plan=plan, stopped="3 provider failures"
    )

    assert report["transport"] == "interactions"
    assert report["args"] == {
        "editions": 20,
        "works": 10,
        "seed": 7,
        "variants": ["schema_search"],
        "style_research": 0,
    }
    assert report["model_calls"] == {"calls": 2}
    assert report["plan"] == plan
    assert report["model_calls_made"] == 2
    assert report["stopped_early"] == "3 provider failures"
    assert report["summary"] == {"schema_search": {}}
    assert report["items"] == []
    assert report["style_research"] == {"summary": None, "items": []}


# --- guard rails: stop on a provider outage, state the worst case first -----------------------------


def _items(n: int, kind: str = "trope") -> list[dict]:
    return [
        {"kind": kind, "title": f"Book {i}", "author": f"Author {i}", "work_id": i, "stored_tropes": []}
        for i in range(n)
    ]


def _fake_run(monkeypatch, outcomes: list):
    """`_ask` returns or raises the next outcome; returns the list of titles asked about."""
    asked: list[str] = []
    queue = list(outcomes)

    def fake_ask(llm, variant, schema, prompt):
        asked.append(prompt)
        outcome = queue.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return {"data": None, "searched": True, "queries": ["q"], "sources": 0}

    monkeypatch.setattr(trial, "GeminiGroundedLLM", lambda **kw: object())
    monkeypatch.setattr(trial, "HardcoverScout", lambda: object())
    monkeypatch.setattr(trial, "_ask", fake_ask)
    monkeypatch.setattr(trial, "PAUSE_SECONDS", 0)
    return asked


def _outage(status: int = 503):
    from test.genai_fakes import interactions_error

    return interactions_error(status, "overloaded")


def test_three_items_in_a_row_failing_with_a_provider_error_stop_the_run(monkeypatch):
    asked = _fake_run(monkeypatch, [_outage()] * 10)

    rows, stopped = trial.run_trial(_items(6), trial.Counter(), variants=["schema_search"])

    assert len(asked) == 3
    assert len(rows) == 3
    assert stopped is not None and "3 items in a row" in stopped


def test_a_success_resets_the_count_and_other_errors_do_not_count(monkeypatch):
    outcomes = [_outage(), _outage(), None, _outage(), ValueError("bad json"), _outage(), _outage(), None]
    asked = _fake_run(monkeypatch, outcomes)

    rows, stopped = trial.run_trial(_items(8), trial.Counter(), variants=["schema_search"])

    assert len(asked) == 8
    assert stopped is None


def test_an_item_fails_only_when_every_variant_failed_with_a_provider_error(monkeypatch):
    # Each item: first variant an outage, second fine -> never three failed items.
    asked = _fake_run(monkeypatch, [_outage(), None] * 4)
    _rows, stopped = trial.run_trial(_items(4), trial.Counter(), variants=["schema_search", "prompt_json"])
    assert len(asked) == 8
    assert stopped is None


def test_the_plan_counts_runnable_items_and_the_worst_case_calls():
    items = _items(3) + [{"kind": "trope", "title": "No author", "author": None}]
    plan = trial.plan_calls(items, ["prompt_json", "schema_search", "schema_exact_search"], style_research=4)
    # prompt_json is one call; each schema variant can retry once; style research is one call each.
    assert plan == {"items": 3, "worst_case_model_calls": 3 * (1 + 2 + 2) + 4, "style_research_calls": 4}


def test_main_prints_the_plan_before_any_model_call(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user@db.example:5432/x")
    monkeypatch.setattr(trial, "select_items", lambda *a: _items(2))
    seen: list[str] = []

    def fake_run(items, tokens, variants, **kwargs):
        seen.append(capsys.readouterr().out)
        return [], None

    monkeypatch.setattr(trial, "run_trial", fake_run)
    monkeypatch.setattr(trial, "run_style_research", lambda *a, **k: ([], None))
    out = tmp_path / "r.json"

    assert trial.main(["--variants", "schema_search", "--out", str(out)]) == 0

    assert "Plan: 2 items, at most 4 model calls" in seen[0]
    import json

    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["plan"] == {"items": 2, "worst_case_model_calls": 4, "style_research_calls": 0}
    assert report["model_calls_made"] == 0


# --- --style-research: does a style research note still carry sources on this transport? ---------


def test_style_research_works_are_distinct_works_with_an_author():
    items = [
        {"kind": "trope", "title": "A", "author": "X", "authors": ["X", "Y"], "work_id": 1},
        {"kind": "trope", "title": "B", "author": None, "authors": [], "work_id": 2},
        {"kind": "audiobook", "title": "A", "author": "X", "authors": ["X", "Y"], "work_id": 1},
        {"kind": "audiobook", "title": "C", "author": "Z", "authors": ["Z"], "work_id": 3},
    ]
    assert trial.choose_style_works(items, 5) == [
        {"work_id": 1, "title": "A", "authors": ["X", "Y"]},
        {"work_id": 3, "title": "C", "authors": ["Z"]},
    ]
    assert len(trial.choose_style_works(items, 1)) == 1
    assert trial.choose_style_works(items, 0) == []


def test_style_research_sends_the_scouts_own_prompt_and_records_the_evidence_verdict():
    from agentic_librarian.scouts.grounded_llm import GroundedAnswer
    from agentic_librarian.style_vocab import research

    note = "The prose is lean.\nVERIFIED: true\nSOURCES: 2\n"
    answers = [
        GroundedAnswer(note, ("q1", "q2"), ("https://a", "https://b"), "present"),
        GroundedAnswer(note, ("q1", "q2"), (), "present"),
        GroundedAnswer(note, (), (), "empty"),
    ]
    prompts: list[str] = []

    class Provider:
        def generate_with_grounding(self, prompt):
            prompts.append(prompt)
            return answers.pop(0)

    works = [{"work_id": i, "title": f"T{i}", "authors": ["A", "B"]} for i in range(3)]
    rows, stopped = trial.run_style_research(Provider(), works)

    assert prompts == [research.build_work_research_prompt(f"T{i}", ["A", "B"]) for i in range(3)]
    assert stopped is None
    assert [(r["searched"], r["n_queries"], r["n_sources"], r["shortfall"], r["enough_evidence"]) for r in rows] == [
        (True, 2, 2, None, True),
        (True, 2, 0, research.NO_SOURCES, False),
        (False, 0, 0, research.SEARCH_DID_NOT_FIRE, False),
    ]
    summary = trial.summarise_style_research(rows)
    assert summary == {
        "calls": 3,
        "searched_rate": 2 / 3,
        "with_sources_rate": 1 / 3,
        "enough_evidence_rate": 1 / 3,
        "shortfalls": {research.NO_SOURCES: 1, research.SEARCH_DID_NOT_FIRE: 1},
    }


def test_style_research_stops_after_three_provider_failures_in_a_row():
    class Down:
        calls = 0

        def generate_with_grounding(self, prompt):
            Down.calls += 1
            raise _outage(429)

    works = [{"work_id": i, "title": f"T{i}", "authors": ["A"]} for i in range(6)]
    rows, stopped = trial.run_style_research(Down(), works)
    assert Down.calls == 3
    assert [r["error"].split(":")[0] for r in rows] == ["RateLimitError"] * 3
    assert stopped is not None
