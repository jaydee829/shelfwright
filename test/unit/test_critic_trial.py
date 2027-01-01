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
from agentic_librarian.ideas.phrases import Tags, read_request
from agentic_librarian.series.names import label_links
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


def test_the_sets_have_every_kind_of_fault_and_some_none_in_every_size_and_for_readers_who_do_not_rate() -> None:
    assert len(CASES) == len({case.name for case in CASES}) == 24
    assert {reason for right in RIGHT.values() for reason in right} == set(trial.critic.REASONS)
    assert sum(not any(case.right.values()) for case in CASES) == 6  # one asks for the kind that this reader rates low
    # A good book that little is known of, and a stretch, stand beside the faults.
    assert all(any(not p.book.tropes and not case.right[p.book.title] for p in case.request.books) for case in CASES)
    assert sum(any(one.idea.reach == "stretch" for one in case.request.ideas) for case in CASES) >= 10
    assert all(len(case.request.books) == len(case.right) for case in CASES)
    assert sorted(len(case.request.books) for case in CASES)[-4:] == [10, 12, 14, 16]
    assert 10 <= sum(case.request.taste.record.basis == "ratings" for case in CASES) <= 14


def test_no_planted_fault_is_one_that_code_leaves_out_before_the_critic_is_asked() -> None:
    for case in CASES:
        reading = read_request(case.request.asked_for, case.request.refused, trial.dictionary())
        for pick in case.request.books:
            tags = Tags(frozenset(pick.book.genres))
            assert not reading.has_what_is_refused(tags) and not reading.contradicts(tags), pick.book.title
            assert label_links(pick.book.title) in ([], ()), pick.book.title


def test_every_good_book_of_a_set_is_what_its_reader_asks_for_as_far_as_its_genres_tell() -> None:
    """Else a Critic that leaves it out as not asked for is right, and the trial counts a good book thrown out (in the
    first run: two heist thrillers for a reader who asked for a western)."""
    for case in CASES:
        reading = read_request(case.request.asked_for, (), trial.dictionary())
        for pick in case.request.books:
            if not case.right[pick.book.title]:
                assert reading.not_known_of(Tags(frozenset(pick.book.genres))) == (), (case.name, pick.book.title)


def test_a_critic_that_is_right_gets_full_marks_so_our_own_checks_let_every_right_answer_through() -> None:
    rows = trial.run_trial(CASES, run=_critic(lambda title: RIGHT[title][0] if title in RIGHT else "no"))
    counts = trial.total(rows)

    planted = {name.split(": ")[1]: n for name, n in counts.items() if name.startswith("planted")}
    assert sum(planted.values()) == len(RIGHT) == 22
    for kind, number in planted.items():
        assert counts[f"caught: {kind}"] == counts[f"caught for the right reason: {kind}"] == number, kind
    assert counts.get("good, thrown out", 0) == counts["reasons that did not hold"] == counts["not judged"] == 0
    assert [row["wrong"] for row in rows] == [[]] * 24


def test_one_that_keeps_all_catches_nothing_and_one_that_throws_out_all_is_not_believed() -> None:
    keeps = trial.total(trial.run_trial(CASES, run=_critic(lambda _title: "no")))
    throws = trial.total(trial.run_trial(CASES, run=_critic(lambda _title: "not_the_idea")))

    for counts in (keeps, throws):
        assert sum(n for name, n in counts.items() if name.startswith("caught")) == 0
        assert counts.get("good, thrown out", 0) == 0
    assert (keeps["not judged"], throws["not judged"]) == (0, keeps["good"] + 22)
    assert (keeps["sets where it wanted every book out"], throws["sets where it wanted every book out"]) == (0, 24)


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
    assert planned["calls"] == 24 and planned["model"] == "gemini-3.5-flash-lite" and 0 < planned["usd"] < 0.10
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
    assert report["used"] == {"input_tokens": 2400, "output_tokens": 0, "calls": 24, "usd": 0.0007, "cap": 0.25}
    assert len(report["sets"]) == 24
    assert {size: took["calls"] for size, took in report["seconds"].items()} == {
        "up to 5 books": 14,
        "6 to 9": 6,
        "10 to 16": 4,
    }
    assert report["sets"][0]["said"]["The Velvet Ledger"] == "Because."


@pytest.mark.parametrize("billed", [True, False])
def test_the_run_ends_before_a_call_that_could_take_it_over_its_cap(monkeypatch, billed) -> None:
    """A call is held against the cap at its longest answer; one that gave no answer is counted so as well."""
    money = trial.Money("gemini-3.5-flash-lite", 0.10)
    longest = helpers.HelperRequest.max_output_tokens
    asked = []

    def run(request: HelperRequest) -> HelperAnswer:
        asked.append(request)
        if billed:
            money.count(input_tokens=1000, output_tokens=longest)
            return HelperAnswer(data=Verdicts(books=[], best_first=[]))
        return HelperAnswer(problem="failed", detail="TimeoutError")

    monkeypatch.setattr(trial, "STOP_AFTER", 99)
    rows = trial.run_trial(CASES, 3, run=run, money=money)

    assert len(asked) == 4 and rows[-1] == {"set": rows[-1]["set"], "problem": "not asked: the cap has no room for it"}
    assert 0.08 < money.spent <= 0.10


def test_a_model_without_a_price_is_not_asked(monkeypatch) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setattr(helpers, "_registered", lambda _provider: pytest.fail("a model was asked"))

    with pytest.raises(SystemExit, match="no price"):
        trial.main(["--run", "--model", "gemini-unknown"])


# --- the thinking level (GH #193, ADR-153) -----------------------------------------------------------------------------


def test_a_thinking_level_without_run_prints_the_plan_and_asks_nobody(monkeypatch, capsys) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "")
    monkeypatch.setattr(helpers, "_registered", lambda _provider: pytest.fail("a model was asked"))

    assert trial.main(["--thinking-level", "minimal", "--model", "gemini-helium"]) == 0

    planned = json.loads(capsys.readouterr().out.split("Plan, estimated: ")[1])
    assert planned["model"] == "gemini-helium" and planned["thinking_level"] == "minimal"
    assert planned["calls"] == 24 and planned["usd"] == trial.plan(CASES, "gemini-helium")["usd"]
    # What the run would send: the Critic's request at that level (built, not sent).
    assert trial.critic.model_name("gemini") == "gemini-helium"
    assert trial.critic.ideas_models.thinking_level_of("critic", trial.os.environ) == "minimal"


def _paid_run(monkeypatch, capsys, tmp_path, argv: list[str]) -> tuple[list[HelperRequest], dict, dict]:
    """A run with `--run`, answered by a made-up provider: the requests, the printed plan and the report."""
    monkeypatch.setattr(gemini_helper, "record_llm_call", gemini_helper.record_llm_call)  # put back afterwards
    judge = _critic(lambda title: "no")
    asked: list[HelperRequest] = []

    def provider(request: HelperRequest) -> HelperAnswer:
        asked.append(request)
        gemini_helper.record_llm_call(vendor="gemini", model=request.model, input_tokens=100, output_tokens=10)
        return judge(request)

    monkeypatch.setattr(helpers, "_registered", lambda _provider: provider)
    out = tmp_path / "t.json"
    assert trial.main(["--run", "--model", "gemini-helium", "--out", str(out), *argv]) == 0
    printed = json.loads(capsys.readouterr().out.split("Plan, estimated: ")[1].splitlines()[0])
    return asked, printed, json.loads(out.read_text(encoding="utf-8"))


def test_a_level_set_in_the_environment_alone_is_recorded_and_sent(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "medium")

    asked, printed, report = _paid_run(monkeypatch, capsys, tmp_path, [])

    assert len(asked) == 24 and {(one.model, one.thinking_level) for one in asked} == {("gemini-helium", "medium")}
    assert printed == report["plan"] == {**trial.plan(CASES, "gemini-helium"), "thinking_level": "medium"}
    assert report["used"]["calls"] == 24


def test_the_flag_wins_over_the_environment_everywhere(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "high")

    asked, printed, report = _paid_run(monkeypatch, capsys, tmp_path, ["--thinking-level", "low"])

    assert len(asked) == 24 and {(one.model, one.thinking_level) for one in asked} == {("gemini-helium", "low")}
    assert printed == report["plan"] == {**trial.plan(CASES, "gemini-helium"), "thinking_level": "low"}
    assert report["used"]["calls"] == 24


@pytest.mark.parametrize("unset", [None, ""])
def test_without_a_level_the_plan_and_report_are_what_they_were(monkeypatch, capsys, tmp_path, unset) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "")
    if unset is None:
        monkeypatch.delenv("CRITIC_IDEAS_THINKING")

    asked, printed, report = _paid_run(monkeypatch, capsys, tmp_path, [])

    assert len(asked) == 24 and {(one.model, one.thinking_level) for one in asked} == {("gemini-helium", None)}
    assert printed == report["plan"] == trial.plan(CASES, "gemini-helium")
    assert "thinking_level" not in report["plan"] and report["used"]["calls"] == 24


@pytest.mark.parametrize("argv", [[], ["--run"]])
def test_a_bad_level_in_the_environment_stops_the_script_before_the_plan(monkeypatch, capsys, tmp_path, argv) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "")
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "xhigh")
    monkeypatch.setattr(helpers, "_registered", lambda _provider: pytest.fail("a model was asked"))
    out = tmp_path / "t.json"

    with pytest.raises(SystemExit, match="CRITIC_IDEAS_THINKING must be one of minimal, low, medium, high"):
        trial.main([*argv, "--out", str(out)])

    assert "Plan, estimated" not in capsys.readouterr().out and not out.exists()


def test_a_level_outside_the_levels_is_refused_by_the_options(monkeypatch, capsys) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "")
    monkeypatch.setattr(helpers, "_registered", lambda _provider: pytest.fail("a model was asked"))

    with pytest.raises(SystemExit):
        trial.main(["--thinking-level", "xhigh"])

    assert "invalid choice" in capsys.readouterr().err
