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

    rows = trial.run_trial(items, trial.Counter(), variants=["schema_search"])

    assert asked == ["schema_search"]
    assert [r["variant"] for r in rows] == ["schema_search"]


def test_report_records_the_transport_and_variants(monkeypatch):
    monkeypatch.setenv("GROUNDED_TRANSPORT", "interactions")
    args = trial.parse_args(["--variants", "schema_search", "--seed", "7"])

    report = trial.build_report(args, trial.Counter(calls=2), {"schema_search": {}}, [])

    assert report["transport"] == "interactions"
    assert report["args"] == {"editions": 20, "works": 10, "seed": 7, "variants": ["schema_search"]}
    assert report["model_calls"] == {"calls": 2}
    assert report["summary"] == {"schema_search": {}}
    assert report["items"] == []
