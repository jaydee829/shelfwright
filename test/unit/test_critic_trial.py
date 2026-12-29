"""The sets and the counts of the Critic's trial (scripts/critic_trial.py, GH #360). No model is asked here either."""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from agentic_librarian.agents import gemini_helper, helpers
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.ideas.critic import Judged, Verdicts
from test.unit.find_books_harness import told_books

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "critic_trial.py"
_spec = importlib.util.spec_from_file_location("critic_trial", _SCRIPT)
trial = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trial)

CASES = trial.cases()
RIGHT = {title: right for case in CASES for title, right in case.right.items() if right}
ENTRY = {"refused": "R1", "not_asked": "A1"}


def _critic(verdict: Callable[[str], str]) -> Callable[[HelperRequest], HelperAnswer]:
    """A made-up provider whose Critic says ``verdict(title)`` of every book, and ranks as it was told."""

    def run(request: HelperRequest) -> HelperAnswer:
        said = {label: verdict(title) for title, label in told_books(request.text).items()}
        judged = [
            Judged(book=label, check="", leave_out=word, entry=ENTRY.get(word, ""), why_it_suits="Because.")
            for label, word in said.items()
        ]
        return HelperAnswer(data=Verdicts(books=judged, best_first=[label for label, w in said.items() if w == "no"]))

    return run


def test_there_are_twenty_sets_with_every_kind_of_fault_and_some_without_any() -> None:
    assert len(CASES) == len({case.name for case in CASES}) == 20
    assert {reason for right in RIGHT.values() for reason in right} == set(trial.critic.REASONS)
    assert sum(not any(case.right.values()) for case in CASES) == 5  # the reader asks for the kind they rate low
    # A good book that little is known of, and a stretch, stand beside the faults.
    assert all(any(not p.book.tropes and not case.right[p.book.title] for p in case.request.books) for case in CASES)
    assert sum(any(one.idea.reach == "stretch" for one in case.request.ideas) for case in CASES) >= 10
    assert all(len(case.request.books) == len(case.right) for case in CASES)


def test_a_critic_that_is_right_gets_full_marks_so_our_own_checks_let_every_right_answer_through() -> None:
    rows = trial.run_trial(CASES, run=_critic(lambda title: RIGHT[title][0] if title in RIGHT else "no"))
    counts = trial.total(rows)

    planted = {name.split(": ")[1]: n for name, n in counts.items() if name.startswith("planted")}
    assert sum(planted.values()) == len(RIGHT) == 18
    for kind, number in planted.items():
        assert counts[f"caught: {kind}"] == counts[f"caught for the right reason: {kind}"] == number, kind
    assert counts.get("good, thrown out", 0) == counts["reasons that did not hold"] == counts["not judged"] == 0
    assert [row["wrong"] for row in rows] == [[]] * 20


def test_one_that_keeps_all_catches_nothing_and_one_that_throws_out_all_is_not_believed() -> None:
    keeps = trial.total(trial.run_trial(CASES, run=_critic(lambda _title: "no")))
    throws = trial.total(trial.run_trial(CASES, run=_critic(lambda _title: "not_the_idea")))

    for counts in (keeps, throws):
        assert sum(n for name, n in counts.items() if name.startswith("caught")) == 0
        assert counts.get("good, thrown out", 0) == 0
    assert (keeps["not judged"], throws["not judged"]) == (0, keeps["good"] + 18)


def test_good_books_thrown_out_are_counted_by_what_a_cautious_critic_loses_first() -> None:
    case = next(case for case in CASES if case.name == "nothing wrong, open")
    webs_stretch = {"The Slow Bed"}

    (row,) = trial.run_trial([case], run=_critic(lambda t: "not_the_idea" if t in webs_stretch else "no"))

    assert row["wrong"] == ["The Slow Bed: not_the_idea"]
    counts = row["counts"]
    assert (counts["good"], counts["good, thrown out"]) == (6, 1)
    assert counts["good, thrown out: the web's"] == counts["good, thrown out: of a stretch"] == 1
    assert counts["ideas with ours and the web's kept"] == counts["ranked as they were told"] == 2
    assert counts["the web's ranked first of the two"] == 0  # both are close ideas, where ours are told first


def test_it_stops_after_three_calls_without_an_answer() -> None:
    asked = []

    rows = trial.run_trial(CASES, run=lambda request: asked.append(1) or HelperAnswer(problem="failed", detail="503"))

    assert len(asked) == len(rows) == 3 and trial.total(rows) == {"calls without a usable answer": 3}


def test_without_run_nobody_is_asked_and_the_price_is_told(monkeypatch, capsys) -> None:
    monkeypatch.setattr(helpers, "_registered", lambda _provider: pytest.fail("a model was asked"))

    assert trial.main([]) == 0

    planned = json.loads(capsys.readouterr().out.split("Plan, estimated: ")[1])
    assert planned["calls"] == 20 and planned["model"] == "gemini-3.5-flash-lite" and 0 < planned["usd"] < 0.10
    assert trial.plan(CASES, "gemini-3.5-flash-lite", 3)["usd"] == pytest.approx(3 * planned["usd"], abs=0.002)
    assert trial.plan(CASES, "a model without a price")["usd"] is None


def test_a_run_writes_its_report_and_no_usage_row(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setattr(gemini_helper, "record_llm_call", gemini_helper.record_llm_call)  # put back afterwards
    judge = _critic(lambda title: RIGHT[title][0] if title in RIGHT else "no")

    def provider(request: HelperRequest) -> HelperAnswer:
        gemini_helper.record_llm_call(vendor="gemini", model=request.model, input_tokens=100, output_tokens=None)
        return judge(request)

    monkeypatch.setattr(helpers, "_registered", lambda _provider: provider)

    assert trial.main(["--run", "--out", str(tmp_path / "trial.json")]) == 0

    report = json.loads((tmp_path / "trial.json").read_text(encoding="utf-8"))
    assert report["used"] == {"input_tokens": 2000, "output_tokens": 0, "calls": 20} and len(report["sets"]) == 20
    assert report["sets"][0]["said"]["The Velvet Ledger"] == "Because."
