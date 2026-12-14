"""scripts/web_fallback_trial.py: the operator's read-only live trial of the web identification
(GH #201, ADR-084). Driven here with a fake searcher: what it records per title (the raw
grounding sources above all), the hard stop at --max-searches, and that the API key is read
from the environment only and never printed or written."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentic_librarian.scouts import web_identify as wi

REPO = Path(__file__).resolve().parents[2]
SECRET = "test-key-that-must-never-appear"


@pytest.fixture(scope="module")
def trial():
    spec = importlib.util.spec_from_file_location(
        "web_fallback_trial_under_test", REPO / "scripts" / "web_fallback_trial.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


NOTE = "The Way of Kings is a 2010 epic fantasy novel by Brandon Sanderson.\nVERIFIED: true"
EXTRACTION = '{"found": true, "title": "The Way of Kings", "author": "Brandon Sanderson", "first_published_year": 2010}'
REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"


class Searcher:
    def __init__(self):
        self.searches = 0
        self.extractions = 0

    def search(self, prompt):
        self.searches += 1
        return wi.WebEvidence(
            text=NOTE,
            queries=("The Wey of Kings Brandon Sandersen",),
            sources=(
                wi.WebSource(REDIRECT + "a", "goodreads.com", title="goodreads.com", sdk_domain=None),
                wi.WebSource(REDIRECT + "b", None, title="The Way of Kings - Wikipedia", sdk_domain=None),
            ),
            record="present",
        )

    def extract(self, prompt):
        self.extractions += 1
        return EXTRACTION


CASES = [
    {"title": "The Wey of Kings", "author": "Brandon Sandersen", "kind": "misspelled_famous"},
    {"title": "Second", "author": "Someone", "kind": "control"},
    {"title": "Third", "author": "Someone Else", "kind": "made_up"},
]


def _write(tmp_path, cases) -> Path:
    path = tmp_path / "titles.json"
    path.write_text(json.dumps(cases), encoding="utf-8")
    return path


def test_each_title_records_the_raw_sources_the_derived_domains_and_both_verdicts(trial, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", SECRET)
    searcher = Searcher()
    out = tmp_path / "result.json"

    code = trial.main(
        ["--input", str(_write(tmp_path, CASES[:1])), "--out", str(out)], searcher_factory=lambda: searcher
    )

    assert code == 0
    (row,) = json.loads(out.read_text(encoding="utf-8"))["results"]
    assert row["typed"] == {"title": "The Wey of Kings", "author": "Brandon Sandersen", "kind": "misspelled_famous"}
    assert row["identified"] is True and row["not_identified_because"] == []
    assert row["verified"] is False  # one site only: the second source's title is not a hostname
    assert row["not_verified_because"]
    assert row["corrected"] == {"title": "The Way of Kings", "author": "Brandon Sanderson"}
    assert row["queries"] == ["The Wey of Kings Brandon Sandersen"]
    assert row["raw_sources"] == [
        {"uri": REDIRECT + "a", "title": "goodreads.com", "sdk_domain": None, "derived_domain": "goodreads.com"},
        {"uri": REDIRECT + "b", "title": "The Way of Kings - Wikipedia", "sdk_domain": None, "derived_domain": None},
    ]
    assert (row["domains"], row["book_domains"]) == (["goodreads.com"], ["goodreads.com"])
    assert row["grounding_record"] == "present"
    assert row["research_note"] == NOTE
    assert row["extraction_raw"] == EXTRACTION
    assert row["record"] == {
        "found": True,
        "title": "The Way of Kings",
        "author": "Brandon Sanderson",
        "year": 2010,
        "genres": [],
        "description": "",
    }
    printed = capsys.readouterr().out
    assert "The Wey of Kings" in printed and "goodreads.com" in printed and "The Way of Kings - Wikipedia" in printed


def test_a_hard_stop_at_max_searches(trial, tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", SECRET)
    searcher = Searcher()
    out = tmp_path / "result.json"

    trial.main(
        ["--input", str(_write(tmp_path, CASES)), "--out", str(out), "--max-searches", "2"],
        searcher_factory=lambda: searcher,
    )

    results = json.loads(out.read_text(encoding="utf-8"))["results"]
    assert (searcher.searches, searcher.extractions) == (2, 2)
    assert [r.get("skipped") for r in results] == [None, None, "max searches reached (2)"]
    assert json.loads(out.read_text(encoding="utf-8"))["searches_used"] == 2


def test_the_default_stop_is_six(trial):
    assert trial.DEFAULT_MAX_SEARCHES == 6


def test_the_key_is_never_printed_or_written(trial, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", SECRET)
    out = tmp_path / "result.json"

    trial.main(["--input", str(_write(tmp_path, CASES[:1])), "--out", str(out)], searcher_factory=Searcher)

    captured = capsys.readouterr()
    assert SECRET not in captured.out and SECRET not in captured.err
    assert SECRET not in out.read_text(encoding="utf-8")


def test_without_a_key_it_stops_before_any_call(trial, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_SEARCH_API_KEY", raising=False)
    calls = []

    code = trial.main(
        ["--input", str(_write(tmp_path, CASES[:1])), "--out", str(tmp_path / "r.json")],
        searcher_factory=lambda: calls.append("built") or Searcher(),
    )

    assert code == 2 and calls == []
    err = capsys.readouterr().err
    assert "GEMINI_API_KEY" in err and "GOOGLE_SEARCH_API_KEY" in err
    assert not (tmp_path / "r.json").exists()


def test_the_gemini_key_alone_is_enough(trial, tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_SEARCH_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    searcher = Searcher()

    code = trial.main(
        ["--input", str(_write(tmp_path, CASES[:1])), "--out", str(tmp_path / "r.json")],
        searcher_factory=lambda: searcher,
    )

    assert code == 0 and searcher.searches == 1


def test_a_search_that_raises_is_recorded_and_counts(trial, tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", SECRET)

    class Failing(Searcher):
        def search(self, prompt):
            self.searches += 1
            raise RuntimeError("429 RESOURCE_EXHAUSTED")

    searcher = Failing()
    out = tmp_path / "result.json"
    trial.main(
        ["--input", str(_write(tmp_path, CASES[:2])), "--out", str(out), "--max-searches", "1"],
        searcher_factory=lambda: searcher,
    )

    results = json.loads(out.read_text(encoding="utf-8"))["results"]
    assert results[0]["error"] == "RuntimeError: 429 RESOURCE_EXHAUSTED"
    assert results[1]["skipped"] == "max searches reached (1)"
    assert searcher.searches == 1


def test_it_touches_no_database_or_catalog(trial):
    source = (REPO / "scripts" / "web_fallback_trial.py").read_text(encoding="utf-8")
    imports = [line for line in source.splitlines() if line.startswith(("import ", "from "))]
    assert [line for line in imports if "agentic_librarian" in line] == [
        "from agentic_librarian.scouts import web_identify"
    ]
    for forbidden in ("enrichment", "two_phase", "DatabaseManager", "get_session", "ScoutManager", "reserve("):
        assert forbidden not in source


def test_the_provider_keeps_each_chunks_raw_title_and_domain():
    chunk = SimpleNamespace(web=SimpleNamespace(uri=REDIRECT + "x", title="Goodreads.com", domain="isfdb.org"))

    (source,) = wi.sources_of([chunk])

    assert source == wi.WebSource(REDIRECT + "x", "isfdb.org", title="Goodreads.com", sdk_domain="isfdb.org")


def test_the_trial_records_the_attempts_and_counts_the_retry_against_the_stop(trial, tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", SECRET)
    unrecorded = wi.WebEvidence(text="From memory.", queries=(), sources=(), record="absent")

    class MissThenHit(Searcher):
        def search(self, prompt):
            self.calls = getattr(self, "calls", 0) + 1
            if self.calls % 2 == 1:
                self.searches += 1
                return unrecorded
            return super().search(prompt)  # counts the search itself

    searcher = MissThenHit()
    out = tmp_path / "result.json"
    trial.main(
        ["--input", str(_write(tmp_path, CASES[:2])), "--out", str(out), "--max-searches", "3"],
        searcher_factory=lambda: searcher,
    )

    payload = json.loads(out.read_text(encoding="utf-8"))
    first, second = payload["results"]
    assert first["attempts"] == 2 and first["identified"] is True
    # The second title gets its first search (the 3rd of 3) but no retry: the stop holds.
    assert second["attempts"] == 1 and second["grounding_record"] == "absent"
    assert payload["searches_used"] == 3 == searcher.searches
