"""The owner's ten pairs: fair, blind, made-up readers only, and no answer lost (GH #347, ADR-127).

The page itself was looked at in a browser with invented books. These tests hold what a look cannot: that nothing in it
says which side a set is from, and that an answer is read against the pairs it was given for.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentic_librarian.evals import cli, pairs
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.pairs import (
    Answers,
    choose_pairs,
    paths,
    portrait_of,
    result,
    result_lines,
    serve,
    write_key,
)
from agentic_librarian.evals.pairs_page import page
from agentic_librarian.evals.personas import load_personas
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.evals.report import CaseResult, RepeatResult
from test.unit.test_evals_scorers import pick, say, step

REPO = Path(__file__).resolve().parents[2]
PERSONAS = load_personas(REPO / "evals" / "personas")
READERS = sorted(PERSONAS)[:4]


def _side(side: str, cases: list[Case], repeats: int = 2, **more: Any) -> list[RepeatResult]:
    found = []
    for repeat in range(repeats):
        results = []
        for case in cases:
            book = pick(
                f"{side}-{case.id}-{repeat}",
                title=f"Title {side}{repeat} {case.id}",
                description="About it.",
                justification="Fits.",
                **more,
            )
            record = CaseRecord(case.id, case.reader, (step(1, text=f"Ask {case.id}", picks=(book,)),))
            results.append(CaseResult(case=case, record=record, scores={}, trace_id="t"))
        found.append(RepeatResult(f"run-{side}-{repeat}", {}, {}, tuple(results), experiment_id="1"))
    return found


def _cases(n: int, *, open_from: int = 0) -> list[Case]:
    return [
        Case(id=f"case-{i:02}", reader=READERS[i % 4], tags=["open_request"] if i >= open_from else [], steps=[say()])
        for i in range(n)
    ]


def _changed(side: list[RepeatResult], change: Any) -> list[RepeatResult]:
    return [replace(repeat, cases=tuple(change(r) for r in repeat.cases)) for repeat in side]


# --- which pairs ----------------------------------------------------------------------------------------------------------


def test_the_same_seed_gives_the_same_pairs_and_the_sides_are_half_and_half() -> None:
    base, candidate = _side("base", _cases(16)), _side("candidate", _cases(16))

    first = choose_pairs(base, candidate, PERSONAS)

    assert first == choose_pairs(base, candidate, PERSONAS)
    assert first != choose_pairs(base, candidate, PERSONAS, seed=1)
    assert len(first) == 10 and Counter(pair.a_is for pair in first) == {"base": 5, "candidate": 5}
    assert len({tuple(p.a_is for p in choose_pairs(base, candidate, PERSONAS, seed=s)) for s in range(6)}) > 1
    for pair in first:
        ours, theirs = (pair.a, pair.b) if pair.a_is == "base" else (pair.b, pair.a)
        assert ours[0].title.startswith("Title base") and theirs[0].title.startswith("Title candidate")
        assert pair.message == f"Ask {pair.case_id}" and pair.case_id in ours[0].title
        assert pair.portrait == portrait_of(PERSONAS[pair.reader])
    # Each reader is seen about as often as the others, and a side's repeat is drawn, not the first one.
    assert max(Counter(p.reader for p in first).values()) <= 3
    assert {p.a[0].title.split()[1][-1] for p in first} == {"0", "1"}


def test_the_cases_of_the_first_look_are_kept_out_since_somebody_has_read_them() -> None:
    cases = _cases(4)
    looked = [
        case.model_copy(update={"tags": [*case.tags, "ideas_look"]}) if n < 2 else case for n, case in enumerate(cases)
    ]
    chosen = choose_pairs(_side("base", looked), _side("candidate", looked), PERSONAS)
    assert {pair.case_id for pair in chosen} == {"case-02", "case-03"}


def test_answers_without_a_book_are_counted_for_each_side() -> None:
    """A pair is drawn from the answers that have books. A side that gives none half of the time would be judged by its
    better half, and nobody would know (review of PR #367)."""
    real = Case(id="theirs", reader="reader_a", tags=["open_request"], steps=[say()])
    looked = Case(id="looked", reader=READERS[0], tags=["ideas_look"], steps=[say()])
    cases = [*_cases(3), real, looked]

    def without(*case_ids: str) -> Any:
        def change(r: CaseResult) -> CaseResult:
            if r.case.id not in case_ids:
                return r
            return replace(r, record=replace(r.record, steps=(replace(r.record.steps[0], picks=()),)))

        return change

    base = _side("base", cases, repeats=2)
    candidate = _changed(_side("candidate", cases, repeats=2), without("case-00", "case-02", "theirs", "looked"))
    lost = [replace(repeat, cases=tuple(replace(r, record=None) for r in repeat.cases)) for repeat in base[:1]]

    assert pairs.answers_without_books(base) == (0, 6) and pairs.answers_without_books(candidate) == (4, 6)
    assert pairs.answers_without_books([*lost, base[1]]) == (3, 6)


def test_open_requests_come_first() -> None:
    cases = _cases(8, open_from=4)
    chosen = choose_pairs(_side("base", cases), _side("candidate", cases), PERSONAS, n=4)
    assert {pair.case_id for pair in chosen} == {"case-04", "case-05", "case-06", "case-07"}


def test_the_readers_take_turns_so_that_one_with_many_cases_does_not_fill_the_page() -> None:
    cases = [case if n < 3 else case.model_copy(update={"reader": READERS[3]}) for n, case in enumerate(_cases(12))]
    chosen = choose_pairs(_side("base", cases), _side("candidate", cases), PERSONAS, n=4)
    assert {pair.reader for pair in chosen} == set(READERS)


def test_a_real_reader_is_never_shown_and_neither_is_a_pair_with_nothing_to_choose() -> None:
    real = Case(id="theirs", reader="reader_a", tags=["open_request"], steps=[say()])
    cases = [*_cases(3), real]
    base, candidate = _side("base", cases), _side("candidate", cases)

    def same_books(r: CaseResult) -> CaseResult:
        if r.case.id != "case-00":
            return r
        return replace(r, record=replace(r.record, steps=(replace(r.record.steps[0], picks=(pick("same"),)),)))

    def failed(r: CaseResult) -> CaseResult:
        if r.case.id != "case-01":
            return r
        return replace(r, record=replace(r.record, steps=(replace(r.record.steps[0], error="boom"),)))

    chosen = choose_pairs(
        _changed(base, same_books),
        _changed(_changed(candidate, same_books), failed),
        {**PERSONAS, "reader_a": PERSONAS[READERS[0]]},
    )
    assert [pair.case_id for pair in chosen] == ["case-02"]
    with pytest.raises(EvalInputError, match="no request of a made-up reader"):
        choose_pairs(_side("base", [real]), _side("candidate", [real]), PERSONAS)


def test_the_portrait_says_who_they_are_and_which_books_say_it_best() -> None:
    who = portrait_of(PERSONAS["thriller_no_romance"])
    persona = PERSONAS["thriller_no_romance"]
    ratings = {f"{entry.title} by {entry.author}": entry.rating for entry in persona.history}
    assert who.likes == tuple(persona.likes) and who.dislikes == tuple(persona.dislikes)
    assert 0 < len(who.loved) <= 5 and all(ratings[title] >= 4 for title in who.loved)
    assert all(ratings[title] <= 2 for title in who.disliked_books)


# --- the page ---------------------------------------------------------------------------------------------------------------


def _two(**more: Any) -> list[pairs.Pair]:
    cases = _cases(2)
    return choose_pairs(_side("base", cases, 1, **more), _side("candidate", cases, 1, **more), PERSONAS)


def test_nothing_on_the_page_says_which_side_a_set_is_from() -> None:
    """Not a name, not the case, not an answer: whoever reads the source finds A and B."""
    shown = [
        replace(p, message="Ask", a=(replace(p.a[0], title="One"),), b=(replace(p.b[0], title="Two"),)) for p in _two()
    ]
    html = page(shown, {"1": {"choice": "A", "note": "n", "at": "2026"}}, "x-answers.json")
    for telling in ("candidate", "base", "find_books", "CHAT_IDEAS", "case-0", *READERS):
        assert telling not in html.replace("baseline", ""), telling  # a word of the style sheet
    turned = [replace(p, a_is="base" if p.a_is == "candidate" else "candidate") for p in shown]
    assert page(turned, {"1": {"choice": "A", "note": "n", "at": "2026"}}, "x-answers.json") == html
    assert "a_is" not in repr(shown[0])  # nor a log line that prints a pair


def test_every_pair_shows_what_a_choice_needs() -> None:
    (one, _other) = _two(year=1999)
    html = page([one], {}, "x-answers.json")
    for text in (
        "Ask case-",
        one.a[0].title,
        one.b[0].title,
        "1999",
        "About it.",
        "Fits.",
        "Which set would you rather be offered?",
    ):
        assert text in html, text
    assert all(
        text in html
        for text in (one.portrait.loved[0].split(" by ")[-1], "No difference", "Put yourself in their place")
    )
    bare = replace(one, a=(replace(one.a[0], description="", reason="", authors=(), year=None, read_before=True),))
    html = page([bare], {}, "x-answers.json")
    assert "We have no description of this book." in html and "The Librarian gave no reason." in html
    assert "Author not known" in html and "This reader has read it before" in html


def test_what_a_book_or_a_note_holds_cannot_become_part_of_the_page() -> None:
    (one, _other) = _two()
    evil = "</script><script>alert(1)</script>"
    book = replace(one.a[0], title=evil, authors=(evil,), description=evil * 30, reason=evil)
    html = page([replace(one, message=evil, a=(book,))], {"1": {"choice": "A", "note": evil}}, "x")
    assert "<script>alert" not in html and html.count("</script>") == 2


def test_a_long_description_is_folded_and_none_of_it_lost() -> None:
    (one, _other) = _two()
    words = [f"word{n}" for n in range(200)]
    html = page([replace(one, a=(replace(one.a[0], description=" ".join(words)),))], {}, "x")
    assert "<summary>Read the rest</summary>" in html
    assert all(f"{word} " in html or f"{word}<" in html for word in words)


# --- the answers and the key --------------------------------------------------------------------------------------------------


def test_an_answer_is_saved_at_once_and_a_second_one_takes_its_place(tmp_path: Path) -> None:
    path = tmp_path / "new" / "x-answers.json"
    answers = Answers(path, pairs=2, key="k1")
    answers.give(1, "A", "  two\nlines ")
    answers.give(1, "B", None)
    answers.give(2, "same", "x" * 5000)

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert {n: (a["choice"], a["note"][:5]) for n, a in stored["answers"].items()} == {
        "1": ("B", ""),
        "2": ("same", "xxxxx"),
    }
    assert len(stored["answers"]["2"]["note"]) == pairs.MAX_NOTE_CHARS
    assert Answers(path, pairs=2, key="k1").given() == answers.given()  # going on later
    assert not list(path.parent.glob("*.tmp"))


@pytest.mark.parametrize(
    ("number", "choice"), [(0, "A"), (3, "A"), ("1", "A"), (True, "A"), (None, "A"), (1, "C"), (1, None)]
)
def test_an_answer_to_nothing_is_refused_and_saves_nothing(number: Any, choice: Any, tmp_path: Path) -> None:
    answers = Answers(tmp_path / "x.json", pairs=2, key="k1")
    with pytest.raises(EvalInputError):
        answers.give(number, choice, "")
    assert not (tmp_path / "x.json").exists() and answers.given() == {}


def test_answers_are_never_read_against_other_pairs(tmp_path: Path) -> None:
    """The gate: the same command opens the same pairs; anything else is refused, not mixed up."""
    _, key = paths("x", tmp_path)
    shown = _two()
    first = write_key(key, shown, {"seed": 0})
    assert write_key(key, shown, {"seed": 0}) == first
    before = key.read_bytes()
    turned = [replace(p, a=p.b, b=p.a, a_is="base" if p.a_is == "candidate" else "candidate") for p in shown]
    for other, about in ((turned, {"seed": 0}), (shown[:1], {"seed": 0}), (shown, {"seed": 1})):
        with pytest.raises(EvalInputError, match="other pairs"):
            write_key(key, other, about)
    assert key.read_bytes() == before


def test_a_save_that_arrives_late_never_undoes_a_newer_choice(tmp_path: Path) -> None:
    """The page saves at each click, and the server answers in threads: A then B can arrive as B then A (review of PR
    #367). The page numbers its saves, and an older number is ignored."""
    answers = Answers(tmp_path / "x.json", pairs=2, key="k1")
    assert answers.give(1, "B", "", order=2) is True
    assert answers.give(1, "A", "", order=1) is False
    assert answers.given()["1"]["choice"] == "B"
    assert answers.give(1, "same", "", order=3) is True and answers.give(2, "A", "", order=1) is True
    assert Answers(tmp_path / "x.json", pairs=2, key="k1").give(1, "A", "", order=2) is False  # also after a restart
    html = page(_two(), {}, "x")
    assert "order: ++sent" in html and "if (order !== latest[pair]) return true;" in html
    # A second click on Next while the first save is on its way moves one pair, not two (review of PR #367).
    assert "function move(by)" in html and "if (await save() && at === from) show(from + by);" in html


def test_old_answers_never_count_under_new_pairs(tmp_path: Path) -> None:
    """The message of a refused key says to remove that file. Whoever left the answers beside it had them counted for
    pairs that nobody had shown him (review of PR #367)."""
    answers_path, key_path = paths("x", tmp_path)
    shown = _two()
    first = write_key(key_path, shown, {"seed": 0})
    Answers(answers_path, len(shown), first).give(1, "A", "old")
    assert result(answers_path, key_path).open == 1
    before = answers_path.read_bytes()

    key_path.unlink()
    turned = [replace(p, a=p.b, b=p.a, a_is="base" if p.a_is == "candidate" else "candidate") for p in shown]
    second = write_key(key_path, turned, {"seed": 5})

    assert second != first
    with pytest.raises(EvalInputError, match="other pairs"):
        result(answers_path, key_path)
    with pytest.raises(EvalInputError, match="other pairs"):
        Answers(answers_path, len(turned), second)
    unmarked = json.loads(before)
    del unmarked["key"]
    answers_path.write_text(json.dumps(unmarked), encoding="utf-8")
    with pytest.raises(EvalInputError, match="other pairs"):
        result(answers_path, key_path)


def test_the_result_gives_each_choice_to_its_side(tmp_path: Path) -> None:
    cases = _cases(4)
    shown = choose_pairs(_side("base", cases), _side("candidate", cases), PERSONAS)
    answers_path, key_path = paths("x", tmp_path)
    without = {"base": [0, 8], "candidate": [3, 8]}
    answers = Answers(answers_path, len(shown), write_key(key_path, shown, {"answers_without_books": without}))
    # He takes the new set twice, whichever letter it has, and sees no difference once.
    for number in (1, 2):
        answers.give(number, "A" if shown[number - 1].a_is == "candidate" else "B", "better" if number == 1 else "")
    answers.give(3, "same", "")

    found = result(answers_path, key_path)

    assert (found.pairs, found.candidate, found.base, found.same, found.open) == (4, 2, 0, 1, 1)
    assert [side for _c, _r, side, _n in found.by_case] == ["candidate", "candidate", "same"]
    text = "\n".join(result_lines(found))
    assert "the new set in 2, today's in 0; no difference in 1; 1 not answered" in text
    assert "Answers without a single book, which no pair can show: 3 of 8 of the new side's, 0 of 8 of today's." in text
    assert "at least 6 of 10" in text and f'- {shown[0].case_id} ({shown[0].reader}): the new set. "better"' in text
    answers.give(3, "A" if shown[2].a_is == "base" else "B", "")
    assert result(answers_path, key_path).base == 1
    with pytest.raises(EvalInputError, match="does not exist"):
        result(tmp_path / "other.json", key_path)


# --- the server ---------------------------------------------------------------------------------------------------------------


@pytest.fixture
def served(tmp_path: Path):
    shown = _two()
    server, address = serve(shown, Answers(tmp_path / "x-answers.json", len(shown), "k1"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.server_address[0] == "127.0.0.1"  # no other machine in the house can open it
    yield address, tmp_path / "x-answers.json"
    server.shutdown()
    server.server_close()


def _ask(address: str, sent: Any = None) -> tuple[int, str]:
    data = None if sent is None else sent if isinstance(sent, bytes) else json.dumps(sent).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(address, data=data), timeout=10) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_the_page_is_on_this_machine_alone_and_saves_what_it_is_sent(served) -> None:
    address, path = served
    assert address.startswith("http://127.0.0.1:")
    assert "Which set would you rather be offered?" in _ask(address)[1]

    assert _ask(address + "answer", {"pair": 2, "choice": "B", "note": "yes"}) == (200, "saved")
    # A save sent earlier, arriving now, changes nothing.
    assert _ask(address + "answer", {"pair": 1, "choice": "B", "note": "", "order": 5})[0] == 200
    assert _ask(address + "answer", {"pair": 1, "choice": "A", "note": "", "order": 4})[0] == 200
    assert json.loads(path.read_text(encoding="utf-8"))["answers"]["1"]["choice"] == "B"
    assert json.loads(path.read_text(encoding="utf-8"))["answers"]["2"]["choice"] == "B"
    assert '"2": {"choice": "B", "note": "yes", "order": 0}' in _ask(address)[1]  # a page opened again goes on

    for bad in ({"pair": 9, "choice": "B"}, {"pair": 1, "choice": "base"}, b"not json", ["a"]):
        assert _ask(address + "answer", bad)[0] == 400, bad
    root = address.rsplit("/", 2)[0]
    assert _ask(root + "/")[0] == 404 and _ask(root + "/guess/answer", {"pair": 1, "choice": "A"})[0] == 404
    assert set(json.loads(path.read_text(encoding="utf-8"))["answers"]) == {"1", "2"}


# --- the command --------------------------------------------------------------------------------------------------------------


def test_the_command_makes_the_page_from_a_comparison_and_reads_the_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """As the owner's operator runs it: the page, an answer, the page again, the result."""
    from agentic_librarian.evals import compare

    cases = _cases(12)
    from agentic_librarian.evals.suite import _files_sha256

    today = {"personas_sha256": _files_sha256(list((REPO / "evals" / "personas").glob("*.toml")))}
    runs = {
        f"{side}-{n}": replace(one, params=today)
        for side in ("base", "candidate")
        for n, one in enumerate(_side(side, cases))
    }
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    monkeypatch.setattr(compare, "_read", lambda run_id, _judging: runs[run_id])
    monkeypatch.setattr(compare, "check_like_for_like", lambda *_sides: None)
    asked: list[tuple[str, str | None]] = []

    def find(name: str, candidate_config: str | None = None) -> tuple[list[str], list[str]]:
        asked.append((name, candidate_config))
        return ["base-0", "base-1"], ["candidate-0", "candidate-1"]

    monkeypatch.setattr(compare, "find_comparison_runs", find)
    seen: list[int] = []

    def until_closed(self: Any) -> None:
        seen.append(self.server_address[1])
        raise KeyboardInterrupt

    monkeypatch.setattr(pairs.ThreadingHTTPServer, "serve_forever", until_closed)
    command = ["pairs", "--comparison", "ideas-1", "--candidate-config", "ideas", "--pairs-dir", str(tmp_path)]

    assert cli.main(command) == 0
    out = capsys.readouterr().out
    assert "0 of 48 answers had no book and are in no pair" in out
    assert "10 pairs" in out and "http://127.0.0.1:" in out and "ideas-1-answers.json" in out
    assert "case-" not in out and "set A" not in out  # nothing about which is which
    answers_path, key_path = paths("ideas-1", tmp_path)
    key = json.loads(key_path.read_text(encoding="utf-8"))
    assert key["about"]["candidate"] == ["candidate-0", "candidate-1"] and len(key["pairs"]) == 10
    letter = "A" if key["pairs"][0]["a_is"] == "candidate" else "B"
    Answers(answers_path, 10, pairs.digest_of(key_path)).give(1, letter, "")

    assert cli.main(command) == 0  # opened again: the same pairs, with the answer still there
    assert cli.main([*command, "--result"]) == 0
    assert "the new set in 1, today's in 0; no difference in 0; 9 not answered" in capsys.readouterr().out
    assert asked == [("ideas-1", "ideas")] * 2 and len(seen) == 2
    assert cli.main([*command, "--seed", "7"]) != 0  # other pairs under the same name


def test_the_pairs_are_refused_when_the_persona_files_changed_since_the_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The portrait is drawn from today's files. Changed since the run, it would show a reader the books were not
    chosen for (review of PR #367). The same switch as `judge` and `label` lets it through."""
    from agentic_librarian.evals import compare
    from agentic_librarian.evals.suite import _files_sha256

    cases = _cases(4)
    today = _files_sha256(list((REPO / "evals" / "personas").glob("*.toml")))
    for digest, allowed, code in (("0" * 64, False, 1), ("0" * 64, True, 0), (today, False, 0)):
        runs = {
            f"{side}-{n}": replace(one, params={"personas_sha256": digest})
            for side in ("base", "candidate")
            for n, one in enumerate(_side(side, cases))
        }
        monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
        monkeypatch.setattr(compare, "_read", lambda run_id, _judging, runs=runs: runs[run_id])
        monkeypatch.setattr(compare, "check_like_for_like", lambda *_sides: None)
        monkeypatch.setattr(
            compare, "find_comparison_runs", lambda name, candidate_config=None: (["base-0"], ["candidate-0"])
        )
        monkeypatch.setattr(
            pairs.ThreadingHTTPServer, "serve_forever", lambda self: (_ for _ in ()).throw(KeyboardInterrupt)
        )
        name = f"p{digest[:2]}-{str(allowed).lower()}"
        command = ["pairs", "--comparison", "x", "--name", name, "--pairs-dir", str(tmp_path)]
        assert cli.main([*command, *(["--allow-changed-personas"] if allowed else [])]) == code, (digest[:4], allowed)
    assert "persona files changed" in capsys.readouterr().err
