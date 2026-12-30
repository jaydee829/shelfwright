"""The model calls that code makes behind ``find_books``, noted and charged (GH #347, ADR-127).

They are no spans of the agent framework, so a run that read its traces alone would leave out most of what the ideas
cost. Real here: ``find_books`` over the made-up world of ``find_books_harness.py``, the helpers down to Google's library
with a fake connection, the app's metering, the recorder, the pricing. Made up: the answers and the usage table, whose
rows are handed to the database layer's own event the way a flush does (executed on Postgres in CI,
``test_evals_helper_calls_db.py``).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from google import genai
from google.genai import types
from sqlalchemy import inspect

from agentic_librarian.agents import gemini_helper, helpers
from agentic_librarian.agents.helpers import HelperAnswer
from agentic_librarian.core import turn_context, usage
from agentic_librarian.db.models import Usage
from agentic_librarian.evals import helper_calls
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig, load_prices, measured_usd, run_cost, step_estimate_usd
from agentic_librarian.evals.constants import DEFAULT_PRICES
from agentic_librarian.evals.records import CaseRecord, ModelCall, StepRecord, ToolCall
from agentic_librarian.evals.usage_check import compare_usage
from test.unit.find_books_harness import SOURCE, THREE, FindBooks, World, vault, web_book
from test.unit.ideas_harness import Library
from test.unit.test_evals_scorers import step

MODEL = "gemini-3.5-flash-lite"
ANALYST_TOKENS, WEB_TOKENS = (8500, 600), (2000, 300)
PRICES = load_prices(DEFAULT_PRICES)
CONFIG = EvalConfig(
    name="ideas",
    models=dict.fromkeys(("librarian", "analyst", "critic", "explorer"), MODEL),
    max_usd=9.0,
    settings={"CHAT_IDEAS": "on", "ANALYST_IDEAS_MODEL": MODEL},
)
CASE = Case.model_validate(
    {"id": "c", "reader": "cosy", "steps": [{"say": "What next?", "expect": {"move": "recommend"}}]}
)


class Rows:
    """The usage table: keeps every row, and tells the database layer's listeners as a flush would."""

    def __init__(self) -> None:
        self.rows: list[Usage] = []

    @contextmanager
    def get_session(self) -> Iterator[Rows]:
        yield self

    def add(self, row: Usage) -> None:
        self.rows.append(row)

    def flush(self) -> None:
        mapper = inspect(Usage)
        mapper.dispatch.after_insert(mapper, None, inspect(self.rows[-1]))

    def totals(self) -> list[tuple[str, int, int, int]]:
        """As ``usage_check.read_usage`` sums them."""
        models = sorted({row.model for row in self.rows})
        by = {m: [r for r in self.rows if r.model == m] for m in models}
        return [(m, sum(r.input_tokens for r in rs), sum(r.output_tokens for r in rs), len(rs)) for m, rs in by.items()]


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Rows:
    made = Rows()
    monkeypatch.setattr(usage, "db_manager", made)
    return made


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """``google(answer)`` answers every request to Google's API: a text, or a status. ``queries`` is what the grounding
    record of a web request lists."""

    def install(
        answer: Callable[[dict], Any],
        queries: tuple[str, ...] = (),
        sized: Callable[[dict], tuple[int, int] | None] = lambda _body: None,
    ) -> None:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            came = answer(body)
            if isinstance(came, int):
                return httpx.Response(
                    came, json={"error": {"code": came, "message": "no", "status": "INVALID_ARGUMENT"}}
                )
            given, written = sized(body) or (WEB_TOKENS if "tools" in body else ANALYST_TOKENS)
            part = {"content": {"parts": [{"text": came}], "role": "model"}, "finishReason": "STOP"}
            if queries and "tools" in body:
                part["groundingMetadata"] = {"webSearchQueries": [*queries]}
            tokens = {"promptTokenCount": given, "candidatesTokenCount": written}
            return httpx.Response(200, json={"candidates": [part], "usageMetadata": tokens, "modelVersion": MODEL})

        connection = httpx.Client(transport=httpx.MockTransport(handle))
        client = genai.Client(api_key="not-a-key", http_options=types.HttpOptions(httpx_client=connection))
        monkeypatch.setattr(gemini_helper, "_client", lambda: client)
        monkeypatch.setattr(helpers, "_registered", lambda _provider: gemini_helper.run)

    return install


@pytest.fixture
def look(monkeypatch: pytest.MonkeyPatch, table: Rows) -> FindBooks:
    return FindBooks(monkeypatch)


def world() -> World:
    """One book of ours for the first idea, and one on the web for the second."""
    return World(
        Library([vault(genres=("Thriller",))]),
        THREE,
        web={"siege story": [web_book("Walls")]},
        sources={"Walls": SOURCE},
    )


def answers(body: dict) -> str:
    """The Analyst's ideas, and one book for the idea of a siege."""
    if "tools" not in body:
        return THREE.model_dump_json()
    asked = body["contents"][0]["parts"][0]["text"]
    books = [web_book("Walls").model_dump()] if "siege story" in asked else []
    return json.dumps({"books": books})


def searched(recorder: helper_calls.HelperCallRecorder, turn_id: str, result: dict) -> StepRecord:
    """The step as the runner records it: its trace holds the Librarian's two calls and the tool's."""
    call = ToolCall("Librarian", "find_books", "FunctionTool", {"request": "x"}, result)
    librarian = ModelCall("Librarian", MODEL, MODEL, 1000, 50, None)
    traced = replace(step(1, turn_id=turn_id), tool_calls=(call,), model_calls=(librarian, librarian))
    return helper_calls.with_helper_calls(traced, recorder.take(turn_id))


def one_turn(
    look: FindBooks, google, meanwhile: Callable[[], None] = lambda: None, queries: tuple[str, ...] = ()
) -> tuple[StepRecord, dict]:
    """One search with the recorder in place, as in a run; ``meanwhile`` happens in the turn, beside it."""
    from agentic_librarian.ideas.cycle import find_books

    with look.turn(world()):
        google(answers, queries)  # in place first: the recorder stands before whatever answers
        with helper_calls.recording_helper_calls() as recorder:
            result = find_books("Something tense.", avoid=["romance"])
            meanwhile()
            return searched(recorder, str(turn_context.get_turn()[1]), result), result


# --- what a search costs ----------------------------------------------------------------------------------------------


def test_a_search_for_books_costs_four_calls_that_no_trace_holds(look, google, table) -> None:
    """The point of the whole module: without them the run would be charged for the Librarian alone."""
    done, _result = one_turn(look, google)

    behind = [call for call in done.model_calls if call.behind is not None]
    assert [(call.agent, call.behind, call.assumed) for call in behind] == [
        ("Analyst", "find_books", False),
        *[("Explorer", "find_books", False)] * 3,
    ]
    assert {(call.model, call.model_version) for call in behind} == {(MODEL, MODEL)}
    assert [(call.input_tokens, call.output_tokens) for call in behind] == [ANALYST_TOKENS, *[WEB_TOKENS] * 3]

    traced = replace(done, model_calls=tuple(call for call in done.model_calls if call.behind is None))
    whole, part = (measured_usd([CaseRecord("c", "cosy", (s,))], PRICES) for s in (done, traced))
    tokens = (8500 + 3 * 2000) * 0.30 / 1e6 + (600 + 3 * 300) * 2.50 / 1e6
    searches = 3 * 2 * 14.0 / 1000  # each web request is billed two
    assert whole - part == pytest.approx(tokens + searches)
    assert whole > 20 * part  # what a run would have missed
    assert run_cost([CaseRecord("c", "cosy", (done,))], {"c": CASE}, CONFIG, PRICES).usd == pytest.approx(whole)


def test_a_web_request_that_ran_more_than_two_searches_is_charged_for_them(look, google, table) -> None:
    """The app logs how many the grounding record lists (core/search_log). Google leaves uncited ones out of that
    record, so fewer than two are still billed as two."""

    def billed(*queries: str) -> tuple[list[int | None], float]:
        done, _result = one_turn(look, google, queries=queries)
        web = [call for call in done.model_calls if call.agent == "Explorer"]
        return [call.search_queries for call in web], measured_usd([CaseRecord("c", "cosy", (done,))], PRICES)

    one, usual = billed("a")
    five, dearer = billed(*"abcde")
    assert one == [1] * 3 and five == [5] * 3
    assert dearer - usual == pytest.approx(3 * (5 - 2) * 14.0 / 1000)


def test_a_search_that_somebody_else_logs_is_not_the_helpers(table) -> None:
    from agentic_librarian.core import search_log

    def log(queries: int) -> None:
        search_log.log_grounded_search(
            requested_model=MODEL, model_version=None, search_queries=queries, grounding_record="present", caller="x"
        )

    def run(_request: Any) -> HelperAnswer:
        table.add(Usage(model=MODEL, input_tokens=10, output_tokens=1))
        table.flush()
        beside = threading.Thread(target=log, args=(9,))  # a scout of another case, meanwhile
        beside.start()
        beside.join()
        log(4)
        return HelperAnswer(problem="cut_off")

    with helper_calls.recording_helper_calls() as recorder:
        log(9)
        turn_id = _ask(recorder, run, helper="Explorer")
        log(9)
    assert [call.search_queries for call in _costs(recorder, turn_id)] == [4]


def test_nothing_is_counted_twice_and_the_usage_table_agrees_both_ways(look, google, table) -> None:
    """The agent framework's own calls write usage rows too, on the same model and in the same conversation."""

    def the_librarians_own() -> None:
        for _ in range(2):  # as the metering plugin writes them
            table.add(Usage(model=MODEL, input_tokens=1000, output_tokens=50))
            table.flush()

    done, _result = one_turn(look, google, the_librarians_own)

    records = [CaseRecord("c", "cosy", (done,))]
    assert len(done.model_calls) == len(table.rows) == 6
    found = compare_usage(table.totals(), records, 0)
    assert (found.over_traced, found.under_traced) == ({}, {})
    # Counted twice, or not at all: the end-of-run check says so.
    twice = [CaseRecord("c", "cosy", (replace(done, model_calls=(*done.model_calls, *done.model_calls[2:])),))]
    assert set(compare_usage(table.totals(), twice, 0).under_traced) == {MODEL}
    missing = [CaseRecord("c", "cosy", (replace(done, model_calls=done.model_calls[:2]),))]
    assert set(compare_usage(table.totals(), missing, 0).over_traced) == {MODEL}


def test_what_the_helpers_answered_stands_under_the_search_that_asked(look, google) -> None:
    done, _result = one_turn(look, google)

    (search,) = done.tool_calls
    analyst, *web = search.helpers
    assert analyst.answer == THREE.model_dump(mode="json") and analyst.problem is None
    assert sorted(len(call.answer["books"]) for call in web) == [0, 0, 1]
    assert all(call.seconds >= 0 for call in search.helpers)
    again = CaseRecord.from_dict(json.loads(json.dumps(CaseRecord("c", "cosy", (done,)).to_dict())))
    assert again.steps == (done,)


def test_the_answer_to_the_librarian_is_the_same_with_and_without_the_recorder(look, google) -> None:
    from agentic_librarian.ideas.cycle import find_books

    _done, noted = one_turn(look, google)
    with look.turn(world()):
        google(answers)
        plain = find_books("Something tense.", avoid=["romance"])

    assert noted == plain


# --- answers that are late, bad or missing ----------------------------------------------------------------------------


def _ask(recorder: helper_calls.HelperCallRecorder, run: Callable[[Any], Any], turn_id=None, helper="Analyst"):
    """Ask one question in a turn of its own, in this thread."""
    from agentic_librarian.agents.helpers import HelperRequest
    from agentic_librarian.ideas.answer import Brainstorm

    turn_id = turn_id or uuid4()
    request = HelperRequest(helper=helper, model=MODEL, instructions="i", text="t", answer=Brainstorm)
    with turn_context.as_turn(uuid4(), turn_id), suppress(RuntimeError):
        recorder.noting(run)(request)
    return str(turn_id)


def _costs(recorder, turn_id, wait=0.0) -> list[ModelCall]:
    found = helper_calls.with_helper_calls(step(1, turn_id=turn_id), recorder.take(turn_id, wait=wait))
    return list(found.model_calls)


def _broken(_request: Any) -> HelperAnswer:
    raise RuntimeError("the connection broke")


@pytest.mark.parametrize(
    ("run", "charged"),
    [
        (lambda _r: HelperAnswer(problem="failed", detail="ServerError 503"), []),
        (_broken, []),
        # Answers that cannot be used are billed like good ones, and rule 3 has a row for each. Without the row
        # they are charged at what such a call is taken to cost.
        (lambda _r: HelperAnswer(problem="wrong_format"), [True]),
        (lambda _r: HelperAnswer(problem="cut_off"), [True]),
        (lambda _r: HelperAnswer(problem="refused"), [True]),
        (lambda _r: HelperAnswer(data=THREE), [True]),
    ],
)
def test_a_call_without_a_usage_row_is_free_only_when_no_answer_came(run, charged) -> None:
    recorder = helper_calls.HelperCallRecorder()

    costs = _costs(recorder, _ask(recorder, run))

    assert [call.assumed for call in costs] == charged
    assert all((call.input_tokens, call.output_tokens) == (9_000, 700) for call in costs)
    # An assumed cost has no row to be held against.
    record = [CaseRecord("c", "cosy", (step(1, model_calls=tuple(costs)),))]
    assert compare_usage([], record, 0).under_traced == {}


def test_a_second_try_that_was_billed_is_charged_as_well(table) -> None:
    """A provider that is billed for two answers writes two rows."""
    recorder = helper_calls.HelperCallRecorder()

    def twice(_request: Any) -> HelperAnswer:
        for _ in range(2):
            table.add(Usage(model=MODEL, input_tokens=10, output_tokens=1))
            table.flush()
        return HelperAnswer(data=THREE)

    with helper_calls.recording_helper_calls():
        turn_id = _ask(recorder, twice)

    assert [(call.input_tokens, call.assumed) for call in _costs(recorder, turn_id)] == [(10, False)] * 2


def test_a_row_written_after_the_answer_belongs_to_whoever_writes_it(table) -> None:
    """The same thread goes on, and may be billed for something else."""
    recorder = helper_calls.HelperCallRecorder()

    with helper_calls.recording_helper_calls():
        turn_id = _ask(recorder, lambda _request: HelperAnswer(problem="failed"))
        table.add(Usage(model="another", input_tokens=5, output_tokens=5))
        table.flush()

    assert _costs(recorder, turn_id) == []


def test_two_searches_of_one_turn_keep_their_helpers_apart(monkeypatch) -> None:
    recorder, turn = helper_calls.HelperCallRecorder(), uuid4()
    for span, helper in (("a", "Analyst"), ("b", "Explorer")):
        monkeypatch.setattr(helper_calls, "_current_span_id", lambda span=span: span)
        _ask(recorder, lambda _request: HelperAnswer(problem="cut_off"), turn, helper)

    calls = tuple(ToolCall("Librarian", "find_books", "F", {}, {}, span_id=span) for span in "ab")
    done = helper_calls.with_helper_calls(replace(step(1), tool_calls=calls), recorder.take(str(turn)))

    assert [[one.helper for one in call.helpers] for call in done.tool_calls] == [["Analyst"], ["Explorer"]]
    assert len(done.model_calls) == 2


def test_a_late_answer_is_waited_for_and_charged_and_one_that_never_comes_is_charged_too(table) -> None:
    """The reader's turn went on without it, and it is billed all the same."""
    recorder, go = helper_calls.HelperCallRecorder(), threading.Event()

    def slow(_request: Any) -> HelperAnswer:
        go.wait(20)
        table.add(Usage(model=MODEL, input_tokens=77, output_tokens=7))
        table.flush()
        return HelperAnswer(data=THREE)

    turn_id = uuid4()
    with helper_calls.recording_helper_calls():
        thread = threading.Thread(target=_ask, args=(recorder, slow, turn_id))
        thread.start()
        while not recorder._asked:
            pass
        threading.Timer(0.2, go.set).start()
        came = _costs(recorder, str(turn_id), wait=20.0)
        thread.join()
    assert [(call.input_tokens, call.assumed) for call in came] == [(77, False)]

    go.clear()
    other = uuid4()
    thread = threading.Thread(target=_ask, args=(recorder, slow, other))
    thread.start()
    while not recorder._asked:
        pass
    done = helper_calls.with_helper_calls(
        replace(step(1, turn_id=str(other)), tool_calls=(ToolCall("Librarian", "find_books", "F", {}, {}),)),
        recorder.take(str(other), wait=0.05),
    )
    go.set()
    thread.join()
    assert [call.assumed for call in done.model_calls] == [True]
    assert done.tool_calls[0].helpers[0].problem == "still under way when the case ended"


def test_the_questions_of_two_turns_at_once_do_not_mix() -> None:
    """Cases run side by side."""
    recorder, together = helper_calls.HelperCallRecorder(), threading.Barrier(2)

    def run(_request: Any) -> HelperAnswer:
        together.wait(10)
        return HelperAnswer(problem="cut_off")

    turns = [uuid4(), uuid4()]
    threads = [
        threading.Thread(target=_ask, args=(recorder, run, turn, helper))
        for turn, helper in zip(turns, ("Analyst", "Explorer"), strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert [[asked.helper for asked in recorder.take(str(turn))] for turn in turns] == [["Analyst"], ["Explorer"]]
    assert recorder.take(str(turns[0])) == []  # taken once


# --- the run around it ------------------------------------------------------------------------------------------------


def test_a_turn_with_nothing_but_calls_behind_a_tool_is_a_turn_whose_trace_was_lost() -> None:
    """The calls behind the tool are no sign that tracing works. The step is charged its estimate, not less."""
    behind = ModelCall("Explorer", MODEL, MODEL, 2000, 300, None, behind="find_books")
    lost = CaseRecord("c", "cosy", (step(1, model_calls=(behind,)),))

    cost = run_cost([lost], {"c": CASE}, CONFIG, PRICES)

    assert cost.untraced_steps == 1
    assert cost.usd == pytest.approx(step_estimate_usd(CASE.steps[0], CONFIG, PRICES))


def test_the_recorder_is_there_for_a_run_and_gone_after_it(monkeypatch) -> None:
    from sqlalchemy import event

    from agentic_librarian.core import search_log

    before, emit = helpers._registered, search_log._emit
    assert helper_calls.recorder() is None
    with helper_calls.recording_helper_calls() as recorder:
        assert helper_calls.recorder() is recorder and helpers._registered is not before
        assert event.contains(Usage, "after_insert", helper_calls._note_usage)
    assert helper_calls.recorder() is None and helpers._registered is before and search_log._emit is emit
    assert not event.contains(Usage, "after_insert", helper_calls._note_usage)

    # While a case is under way its calls must still be noted.
    try:
        with helper_calls.recording_helper_calls(held=lambda: True) as recorder:
            pass
        assert helper_calls.recorder() is recorder
    finally:
        helpers._registered, search_log._emit = before, emit
        event.remove(Usage, "after_insert", helper_calls._note_usage)
        monkeypatch.setattr(helper_calls, "_recorder", None)


def test_a_run_does_not_start_when_the_app_has_lost_the_place_the_recorder_stands_at(monkeypatch) -> None:
    """Silently noting nothing would leave the cost out."""
    monkeypatch.delattr(helpers, "_registered")
    with pytest.raises(AttributeError, match="_registered"), helper_calls.recording_helper_calls():
        pytest.fail("the run began")


# --- the Critic's step (GH #360, ADR-130) ------------------------------------------------------------------------------

CRITIC_TOKENS = (3_300, 500)


def test_the_critics_call_is_charged_at_the_size_its_usage_row_says(look, google, table, monkeypatch) -> None:
    """A fifth call behind the tool. Its row says what it cost; it is never taken at an assumed size when the row is
    there, and it counts in the run's cost and the usage check like the others."""
    from agentic_librarian.ideas.cycle import find_books

    monkeypatch.setenv("CHAT_IDEAS", "on")
    monkeypatch.setenv("CHAT_CYCLE_CRITIC", "on")

    def is_the_critic(body: dict) -> bool:
        return "tools" not in body and "\nREFUSED\n" in body["contents"][0]["parts"][0]["text"]

    def with_a_critic(body: dict) -> str:
        return json.dumps({"books": [], "best_first": []}) if is_the_critic(body) else answers(body)

    with look.turn(world()):
        google(with_a_critic, sized=lambda body: CRITIC_TOKENS if is_the_critic(body) else None)
        with helper_calls.recording_helper_calls() as recorder:
            result = find_books("Something tense.", avoid=["romance"])
            done = searched(recorder, str(turn_context.get_turn()[1]), result)

    behind = [call for call in done.model_calls if call.behind is not None]
    assert [call.agent for call in behind].count("Critic") == 1
    (critic,) = [call for call in behind if call.agent == "Critic"]
    assert (critic.assumed, critic.model, critic.search_queries) == (False, MODEL, None)
    assert (critic.input_tokens, critic.output_tokens) == CRITIC_TOKENS
    (search,) = done.tool_calls
    assert [helper.helper for helper in search.helpers].count("Critic") == 1
    critic_config = CONFIG.model_copy(
        update={"settings": {**CONFIG.settings, "CHAT_CYCLE_CRITIC": "on", "CRITIC_IDEAS_MODEL": MODEL}}
    )
    records = [CaseRecord("c", "cosy", (done,))]
    assert run_cost(records, {"c": CASE}, critic_config, PRICES).usd == pytest.approx(measured_usd(records, PRICES))
    # The table holds the helpers' rows alone here (the Librarian's two traced calls wrote none), and agrees with them.
    helpers_alone = [CaseRecord("c", "cosy", (replace(done, model_calls=tuple(behind)),))]
    found = compare_usage(table.totals(), helpers_alone, 0)
    assert (found.over_traced, found.under_traced) == ({}, {}) and len(table.rows) == 5


def test_a_critics_call_without_a_usage_row_is_charged_at_the_critics_size_not_the_analysts() -> None:
    recorder = helper_calls.HelperCallRecorder()

    (cost,) = _costs(recorder, _ask(recorder, lambda _r: HelperAnswer(problem="wrong_format"), helper="Critic"))

    assert cost.assumed and cost.agent == "Critic"
    assert (cost.input_tokens, cost.output_tokens) == (3_400, 670)


def test_a_question_asked_with_its_own_run_is_noted_too() -> None:
    """The Claude Explorer hands `helpers.ask` its run itself (GH #190): the recorder notes that question as it notes
    a registered provider's, so its cost is charged and the usage table agrees (Codex, PR #425)."""
    turn_id = uuid4()

    def run(request):
        return HelperAnswer(data=None, problem="failed", detail="offline")

    request = helpers.HelperRequest(
        helper="Explorer", model="claude-haiku-5-5", instructions="i", text="t", answer=Case
    )
    before = helpers.observe_explicit
    with helper_calls.recording_helper_calls() as recorder, turn_context.as_turn(uuid4(), turn_id):
        helpers.ask(request, provider="claude", run=run)
        taken = recorder.take(str(turn_id), wait=1.0)

    assert [(one.helper, one.model, one.problem) for one in taken] == [("Explorer", "claude-haiku-5-5", "failed")]
    assert helpers.observe_explicit is before  # put back afterwards
