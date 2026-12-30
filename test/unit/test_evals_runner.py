"""The case runner, with a fake conversation (no model) and a fake session layer.

``run_case`` drives the real ``chat.turn.plan_turn`` / ``run_turn``; only the transcript's
database calls, the reader copy, the state reads and the press handlers are replaced, so
these tests see the same turn driver the web chat uses. Nothing here opens a database or
calls a model; the trace tests point MLflow at a throwaway sqlite store.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentic_librarian.chat import transcript
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, TurnRequest
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import current_user_id
from agentic_librarian.evals import runner
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.records import CaseRecord, Pick, ReaderState, Refusal

TODAY = date(2031, 3, 10)
TEMPLATE_USER = UUID("00000000-0000-4000-8000-00000000a001")
SHIFT = 17
DEV_URL = "postgresql://u:p@localhost:5432/agentic_librarian"


def _state(n: int) -> ReaderState:
    empty: frozenset[str] = frozenset()
    return ReaderState(empty, empty, empty, empty, empty, frozenset({f"state-{n}"}))


def _pick(position: int, pitch_id: UUID) -> Pick:
    return Pick(
        pitch_id=str(pitch_id),
        work_id=str(uuid4()),
        title=f"Book {position}",
        position=position,
        state="none",
        justification=None,
        because_tropes=(),
        because_title=None,
        tropes=None,
        styles=None,
        genres=(),
    )


class FakeApp:
    """Records every call the runner makes into the app, and answers like the app would."""

    def __init__(self) -> None:
        self.clones: list[tuple[UUID, int, str]] = []
        self.clone_ids: list[UUID] = []
        self.state_reads: list[UUID] = []
        self.sent: list[tuple[str, str]] = []  # (user id, message)
        self.turn_users: list[UUID | None] = []
        self.stored: list[tuple[UUID, str, str]] = []
        self.picks_by_turn: dict[UUID, tuple[Pick, ...]] = {}
        self.pick_reads: list[tuple[UUID, UUID]] = []
        self.picks_per_send: list[int] = []
        self.fail_on_send: int | None = None
        self.fail_clone = False
        self.error_text: str | None = None
        self.saves: list[tuple[Any, Any]] = []
        self.dismissals: list[tuple[Any, Any]] = []
        self.press_users: list[UUID | None] = []
        self.sessions = 0
        self.conversations: dict[UUID, UUID] = {}
        self.emit_spans = False

    # session layer
    @contextmanager
    def session(self) -> Iterator[str]:
        self.sessions += 1
        yield "session"

    def clone_reader(self, session: Any, template_user_id: UUID, *, shift_days: int, label: str) -> UUID:
        assert session == "session"
        self.clones.append((template_user_id, shift_days, label))
        if self.fail_clone:
            raise RuntimeError(self.error_text or "template user is gone")
        new_id = uuid4()
        self.clone_ids.append(new_id)
        return new_id

    def reader_state(self, session: Any, user_id: UUID, *, today: date) -> ReaderState:
        assert session == "session" and today == TODAY
        self.state_reads.append(user_id)
        return _state(len(self.state_reads))

    def picks_for_turn(self, session: Any, user_id: UUID, turn_id: UUID) -> tuple[Pick, ...]:
        self.pick_reads.append((user_id, turn_id))
        return self.picks_by_turn.get(turn_id, ())

    # transcript (the turn driver's database calls)
    def get_or_create_active_conversation(self) -> transcript.TurnContext:
        user = current_user_id.get()
        assert user is not None
        conversation = self.conversations.setdefault(user, uuid4())
        return transcript.TurnContext(conversation_id=conversation, history=[])

    def append_message(self, conversation_id: UUID, role: str, content: str, turn_id: UUID | None = None) -> None:
        self.stored.append((conversation_id, role, content))

    # the mesh
    async def open_conversation(self, request: TurnRequest) -> Any:
        app = self
        user_id = request.user_id

        class Conversation:
            async def asend(self, message: str) -> str:
                app.sent.append((user_id, message))
                app.turn_users.append(current_user_id.get())
                if app.fail_on_send == len(app.sent):
                    raise RuntimeError(app.error_text or "model unavailable")
                _conversation, turn_id = turn_context.get_turn()
                if app.emit_spans:
                    _emit_adk_like_spans(len(app.sent))
                count = app.picks_per_send[len(app.sent) - 1] if len(app.sent) <= len(app.picks_per_send) else 0
                app.picks_by_turn[turn_id] = tuple(_pick(i, uuid4()) for i in range(count))
                return f"reply {len(app.sent)}"

            def close(self) -> None:
                pass

        return Conversation()

    # press handlers
    def add_to_read(self, req: Any, user: Any) -> dict:
        self.saves.append((req, user))
        self.press_users.append(current_user_id.get())
        return {"id": "entry"}

    def dismiss(self, pitch_id: Any, user: Any) -> dict:
        self.dismissals.append((pitch_id, user))
        self.press_users.append(current_user_id.get())
        return {"pitch_id": str(pitch_id), "state": "dismissed"}


def _emit_adk_like_spans(turn: int) -> None:
    """Spans shaped like ADK's (design spec, "Spike results"), under the current turn span."""
    import mlflow

    with mlflow.start_span(name="invoke_agent Librarian") as agent:
        agent.set_attributes({"gen_ai.agent.name": "Librarian", "gen_ai.operation.name": "invoke_agent"})
        with mlflow.start_span(name="generate_content") as model:
            model.set_attributes(
                {
                    "gen_ai.operation.name": "generate_content",
                    "gen_ai.request.model": "m",
                    "gen_ai.usage.input_tokens": 100 * turn,
                    "gen_ai.usage.output_tokens": 10 * turn,
                }
            )
        with mlflow.start_span(name="execute_tool present_recommendations") as tool:
            tool.set_attributes(
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": "present_recommendations",
                    "gen_ai.tool.type": "FunctionTool",
                    "gen_ai.tool.call.arguments": {"picks": [{"work_id": "w9", "title": "Refused Book"}]},
                    "gen_ai.tool.call.result": {"presented": [], "refused": [{"work_id": "w9", "reason": "cooldown"}]},
                }
            )


@pytest.fixture()
def app(monkeypatch: pytest.MonkeyPatch) -> FakeApp:
    from agentic_librarian.api import pitches as pitches_api
    from agentic_librarian.api import to_read as to_read_api

    fake = FakeApp()
    monkeypatch.setattr(runner, "_session", fake.session)
    monkeypatch.setattr(runner, "clone_reader", fake.clone_reader)
    monkeypatch.setattr(runner, "reader_state", fake.reader_state)
    monkeypatch.setattr(runner, "picks_for_turn", fake.picks_for_turn)
    fake.real_profile_tropes = runner._profile_tropes
    monkeypatch.setattr(runner, "_profile_tropes", lambda user_id: ("Found Family",))
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", fake.get_or_create_active_conversation)
    monkeypatch.setattr(transcript, "thread_note", lambda conversation_id, today: "")
    monkeypatch.setattr(transcript, "append_message", fake.append_message)
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: [])
    monkeypatch.setattr(to_read_api, "add_to_read", fake.add_to_read)
    monkeypatch.setattr(pitches_api, "dismiss", fake.dismiss)
    return fake


def _case(*steps: dict, case_id: str = "case-one", reader: str = "cosy") -> Case:
    return Case.model_validate({"id": case_id, "reader": reader, "steps": list(steps)})


def _say(text: str, move: str = "recommend") -> dict:
    return {"say": text, "expect": {"move": move}}


def _run(app: FakeApp, case: Case, **more: Any) -> CaseRecord:
    return runner.run_case(
        case,
        template_users={case.reader: TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=app.open_conversation,
        **more,
    )


def _own_source(**settings: str) -> dict[str, str]:
    """The environment of a new Python process that imports the ``src`` beside this test, and the test package.
    pytest's own path setting does not reach one: in a git worktree it would import the source of the checkout
    the venv was installed from."""
    root = Path(__file__).resolve().parents[2]
    return {**os.environ, **settings, "PYTHONPATH": os.pathsep.join([str(root / "src"), str(root)])}


# --- run_case ---------------------------------------------------------------------------------


def test_a_book_is_from_outside_when_the_catalog_lacked_it_before_the_run(app: FakeApp, monkeypatch) -> None:
    """A book that another case of the run brought in is in the run's catalog by then, and from outside all the same."""
    ours, brought_in = _pick(0, uuid4()), _pick(1, uuid4())
    monkeypatch.setattr(runner, "picks_for_turn", lambda *_args: (ours, brought_in))

    def held(**more: Any) -> list[bool | None]:
        return [pick.held_before for pick in _run(app, _case(_say("one")), **more).steps[0].picks]

    assert held(catalog=frozenset({ours.work_id})) == [True, False]
    assert held() == [None, None]  # not known is not "from outside"


def test_the_readers_profile_is_noted_with_or_without_the_switch_and_its_loss_costs_no_case(
    app: FakeApp, monkeypatch
) -> None:
    """Both sides of the comparison are held against one profile, read as the reader of the case."""
    from agentic_librarian.mcp import server

    for name in ("CHAT_READER_PROFILE", "CHAT_IDEAS"):
        monkeypatch.delenv(name, raising=False)
    asked: list[UUID | None] = []

    def profile() -> dict[str, Any]:
        asked.append(current_user_id.get())
        return {"tropes": [{"trope": "War"}, {"trope": "The Heist"}]}

    monkeypatch.setattr(runner, "_profile_tropes", app.real_profile_tropes)
    monkeypatch.setattr(server, "get_reader_profile", profile)
    done = _run(app, _case(_say("one"), _say("two")))
    assert done.profile_tropes == ("War", "The Heist")
    assert len(asked) == 1 and asked[0] not in (None, TEMPLATE_USER)  # once, when the case begins, as its own reader

    monkeypatch.setattr(server, "get_reader_profile", lambda: {"error": "no"})
    lost = _run(app, _case(_say("one")))
    assert lost.profile_tropes is None and lost.steps[0].error is None


def test_each_case_gets_a_fresh_reader(app: FakeApp) -> None:
    caller = (current_user_id.get(), turn_context.get_turn())
    first = _run(app, _case(_say("one"), _say("two", "answer"), case_id="first"))
    second = _run(app, _case(_say("three"), case_id="second"))

    assert app.clones == [(TEMPLATE_USER, SHIFT, "first"), (TEMPLATE_USER, SHIFT, "second")]
    first_user, second_user = app.clone_ids
    assert first_user != second_user
    # Every later call is the copy's: the mesh, the transcript, the state and pick reads.
    assert [u for u, _m in app.sent] == [str(first_user), str(first_user), str(second_user)]
    assert app.turn_users == [first_user, first_user, second_user]
    assert app.state_reads == [first_user] * 4 + [second_user] * 2
    assert [u for u, _t in app.pick_reads] == [first_user, first_user, second_user]
    assert set(app.conversations) == {first_user, second_user}
    assert (first.case_id, first.reader, second.case_id) == ("first", "cosy", "second")
    # The reader's own text is what is stored; the turn ran with the reader's identity.
    assert [(role, text) for _c, role, text in app.stored[:2]] == [("user", "one"), ("assistant", "reply 1")]
    # The copy's identity does not leak into the caller's context.
    assert (current_user_id.get(), turn_context.get_turn()) == caller


def test_press_save_calls_the_apps_handler_with_the_pick_at_that_position(app: FakeApp) -> None:
    from agentic_librarian.api.auth import AuthenticatedUser
    from agentic_librarian.api.to_read import AddToReadRequest

    app.picks_per_send = [3, 2]
    record = _run(
        app,
        _case(
            _say("recommend please"),
            _say("more", "answer"),
            {"press": "save", "pick": 2, "of_step": 1},
            {"press": "not_for_me", "pick": 3},
        ),
    )

    user = app.clone_ids[0]
    first_turn_picks = record.steps[0].picks
    assert len(first_turn_picks) == 3
    ((req, saved_by),) = app.saves
    assert req == AddToReadRequest(pitch_id=UUID(first_turn_picks[1].pitch_id))
    assert isinstance(saved_by, AuthenticatedUser) and saved_by.id == user
    ((pitch_id, dismissed_by),) = app.dismissals
    assert pitch_id == UUID(first_turn_picks[2].pitch_id)  # the latest recommend step is step 1
    assert dismissed_by.id == user
    assert app.press_users == [user, user]

    save, not_for_me = record.steps[2], record.steps[3]
    assert (save.kind, save.index, save.applicable, save.error, save.turn_id) == ("press", 3, True, None, None)
    assert (not_for_me.kind, not_for_me.index, not_for_me.applicable) == ("press", 4, True)
    assert save.picks == () and save.model_calls == () and save.reply is None
    assert len(app.sent) == 2  # a press calls no model


def test_press_on_missing_pick_is_not_applicable(app: FakeApp) -> None:
    app.picks_per_send = [2]
    record = _run(app, _case(_say("recommend please"), {"press": "save", "pick": 3}, _say("thanks", "answer")))

    press = record.steps[1]
    assert (press.kind, press.applicable, press.error) == ("press", False, None)
    assert app.saves == [] and app.dismissals == []
    # Not an error: the case goes on.
    assert len(record.steps) == 3 and record.steps[2].reply == "reply 2"


def test_case_error_is_recorded_and_suite_continues(app: FakeApp) -> None:
    app.fail_on_send = 2
    case = _case(_say("one"), _say("two", "answer"), _say("three", "answer"), {"press": "save", "pick": 1})

    record = _run(app, case)

    # One record per attempted step, numbered from 1 as of_step and pick are: a prefix of the case.
    assert [s.index for s in record.steps] == [1, 2]
    assert [s.kind for s in record.steps] == ["message", "message"]
    assert record.steps[0].error is None and record.steps[0].reply == "reply 1"
    failed = record.steps[1]
    assert failed.error is not None and "model unavailable" in failed.error
    assert failed.reply is None and failed.picks == () and failed.text == "two"
    # The turn was planned and sent, so it has a turn id: its cost is charged even with no calls seen.
    assert failed.turn_id is not None
    # Nothing was stored for the failed turn (run_turn stores only after a reply).
    assert [text for _c, _r, text in app.stored] == ["one", "reply 1"]
    assert len(app.sent) == 2

    # The next case runs normally.
    app.fail_on_send = None
    assert _run(app, _case(_say("again"), case_id="next")).steps[0].error is None


def test_clone_failure_is_an_errored_case_on_a_synthetic_first_step(app: FakeApp) -> None:
    app.fail_clone = True
    record = _run(app, _case(_say("one"), _say("two", "answer")))

    (step,) = record.steps
    assert (step.index, step.kind, step.text) == (1, "message", "one")
    assert step.error is not None and "template user is gone" in step.error
    assert step.state_before == runner.EMPTY_STATE == step.state_after
    assert app.sent == [] and app.state_reads == []


def test_state_is_read_before_and_after_each_step(app: FakeApp) -> None:
    app.picks_per_send = [1]
    record = _run(app, _case(_say("one"), {"press": "save", "pick": 1}, _say("two", "answer")))

    assert [(s.state_before, s.state_after) for s in record.steps] == [
        (_state(1), _state(2)),
        (_state(3), _state(4)),
        (_state(5), _state(6)),
    ]
    assert all(s.seconds >= 0 for s in record.steps)


def test_a_stop_before_the_case_copies_no_reader_and_runs_no_step(app: FakeApp) -> None:
    from agentic_librarian.evals.records import NOT_RUN

    record = runner.run_case(
        _case(_say("one"), {"press": "save", "pick": 1}),
        template_users={"cosy": TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=app.open_conversation,
        stop=lambda: "the run was stopped",
    )

    assert app.clones == [] and app.sent == [] and app.state_reads == [] and app.saves == []
    assert [(s.index, s.kind, s.error, s.error_kind, s.turn_id) for s in record.steps] == [
        (1, "message", "not run: the run was stopped", NOT_RUN, None),
        (2, "press", "not run: the run was stopped", NOT_RUN, None),
    ]


def test_a_stop_mid_case_finishes_the_step_under_way_and_runs_no_more(app: FakeApp) -> None:
    from agentic_librarian.evals.records import NOT_RUN

    asked: list[int] = []

    def stop() -> str | None:
        asked.append(len(app.sent))
        return "the run was stopped" if app.sent else None

    app.picks_per_send = [1]
    record = runner.run_case(
        _case(_say("one"), {"press": "save", "pick": 1}, _say("two", "answer")),
        template_users={"cosy": TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=app.open_conversation,
        stop=stop,
    )

    assert len(app.sent) == 1 and app.saves == []
    first, press, last = record.steps
    assert first.error is None and first.reply == "reply 1"
    assert (press.error_kind, last.error_kind) == (NOT_RUN, NOT_RUN)
    # Asked before the copy and before each step it reached.
    assert asked == [0, 0, 1]


def test_a_turn_past_its_timeout_is_an_errored_step_and_ends_the_case(app: FakeApp) -> None:
    import asyncio

    from agentic_librarian.evals.records import TIMED_OUT

    async def never_answers(request: TurnRequest) -> Any:
        class Conversation:
            async def asend(self, message: str) -> str:
                await asyncio.Event().wait()
                return "unreachable"

            def close(self) -> None:
                pass

        return Conversation()

    record = runner.run_case(
        _case(_say("one"), _say("two", "answer")),
        template_users={"cosy": TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=never_answers,
        turn_timeout=0.05,
    )

    (step,) = record.steps
    assert step.error_kind == TIMED_OUT and step.turn_id is not None
    assert step.error is not None and "timeout" in step.error


def test_a_timeout_raised_inside_the_turn_is_not_the_turns_own_timeout(app: FakeApp) -> None:
    from agentic_librarian.evals.records import FAILED_BEFORE_MODEL_CALL

    async def opener(request: TurnRequest) -> Any:
        class Conversation:
            async def asend(self, message: str) -> str:
                raise TimeoutError("an HTTP read timed out")

            def close(self) -> None:
                pass

        return Conversation()

    record = runner.run_case(
        _case(_say("one")),
        template_users={"cosy": TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=opener,
        turn_timeout=60,
    )
    assert record.steps[0].error_kind == FAILED_BEFORE_MODEL_CALL


def test_a_turn_that_hits_the_model_call_ceiling_is_recorded_as_such(app: FakeApp) -> None:
    from google.adk.agents.invocation_context import LlmCallsLimitExceededError

    from agentic_librarian.evals.records import CALL_CEILING

    async def runaway(request: TurnRequest) -> Any:
        class Conversation:
            async def asend(self, message: str) -> str:
                raise LlmCallsLimitExceededError("Max number of llm calls limit of `60` exceeded")

            def close(self) -> None:
                pass

        return Conversation()

    record = runner.run_case(
        _case(_say("one")),
        template_users={"cosy": TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=runaway,
    )
    assert record.steps[0].error_kind == CALL_CEILING


def test_the_baseline_ceiling_reaches_adk_through_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.adk.agents.run_config import RunConfig

    from agentic_librarian.evals.config import apply_config, load_config

    config = load_config(Path(__file__).resolve().parents[2] / "evals" / "configs" / "baseline.toml")
    assert config.settings["ADK_MAX_LLM_CALLS"] == "60"
    monkeypatch.setenv("ADK_MAX_LLM_CALLS", "")
    for setting in ("LIBRARIAN_MODEL", "ANALYST_MODEL", "CRITIC_MODEL", "GROUNDING_MODEL", "WEB_FALLBACK_MODE"):
        monkeypatch.setenv(setting, "")
    apply_config(config)
    # runtime.LibrarianConversation passes no RunConfig, so ADK builds the default one per
    # run, and AgentTool hands the caller's to each nested run.
    assert RunConfig().max_llm_calls == 60


def test_unknown_reader_is_an_errored_case(app: FakeApp) -> None:
    record = runner.run_case(
        _case(_say("one"), reader="nobody"),
        template_users={},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=app.open_conversation,
    )
    assert "nobody" in (record.steps[0].error or "")
    assert app.clones == []


def test_refusals_get_the_catalogs_names_and_keep_the_models_when_those_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = Case.model_validate({"id": "c", "reader": "cosy", "steps": [{"say": "x", "expect": {"move": "answer"}}] * 2})
    sent = Refusal("The Model's Label", "later_volume", work_id="w")
    steps = [runner._step_record(case, 0), runner._step_record(case, 1, refusals=(sent,))]
    named = replace(sent, catalog_title="Its Title", authors=("Its Author",))
    asked: list[Any] = []
    opened: list[int] = []
    monkeypatch.setattr(runner, "_session", lambda: opened.append(1) or nullcontext("session"))
    monkeypatch.setattr(runner, "with_refused_books", lambda *a: asked.append(a) or (named,))

    assert [s.refusals for s in runner._with_refused_books("c", steps)] == [(), (named,)]
    assert asked == [("session", (sent,))]
    assert runner._with_refused_books("c", steps[:1]) == steps[:1] and len(opened) == 1  # nothing refused: no session

    def broken(*_: Any) -> Any:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(runner, "with_refused_books", broken)
    assert runner._with_refused_books("c", steps) == steps


def test_calls_and_refusals_come_from_the_cases_trace(app: FakeApp, mlflow_store: str) -> None:
    import mlflow

    mlflow.set_tracking_uri(mlflow_store)
    mlflow.set_experiment("runner-trace")
    app.emit_spans = True
    app.picks_per_send = [1, 0]
    case = _case(_say("one"), {"press": "save", "pick": 1}, _say("two", "answer"))

    @mlflow.trace(name="case", span_type="CHAIN")
    def predict() -> CaseRecord:
        return _run(app, case)

    record = predict()

    first, press, second = record.steps
    assert [(c.agent, c.input_tokens, c.output_tokens) for c in first.model_calls] == [("Librarian", 100, 10)]
    assert [(c.agent, c.input_tokens) for c in second.model_calls] == [("Librarian", 200)]
    assert [c.name for c in first.tool_calls] == ["present_recommendations"]
    assert [(r.title, r.reason) for r in first.refusals] == [("Refused Book", "cooldown")]
    assert press.model_calls == () and press.tool_calls == ()
    # GH #347: each message step knows when it began and the agent's run in its turn; a press has no run.
    for message in (first, second):
        (run,) = message.agent_runs
        assert run.agent == "Librarian" and run.last_model_ended_ns <= run.ended_ns
        assert message.started_ns is not None and message.started_ns <= run.started_ns
    # A coarse clock (Windows) can give the press and the next step one value.
    assert press.agent_runs == () and first.started_ns <= press.started_ns <= second.started_ns
    trace = mlflow.get_trace(mlflow.get_last_active_trace_id(), flush=True)
    assert trace.info.tags["case_id"] == "case-one"
    assert trace.info.tags["conversation_id"] == str(app.conversations[app.clone_ids[0]])


def test_an_evicted_trace_errors_every_message_step_never_reads_as_no_calls(
    app: FakeApp, mlflow_store: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager as cm

    import mlflow
    from mlflow.tracing.trace_manager import InMemoryTraceManager

    from agentic_librarian.evals.records import TRACE_UNREADABLE

    mlflow.set_tracking_uri(mlflow_store)
    mlflow.set_experiment("runner-evicted")
    app.emit_spans = True
    app.picks_per_send = [1]

    original = InMemoryTraceManager.get_trace

    @cm
    def evicted_for_the_reader(self: Any, trace_id: str) -> Iterator[Any]:
        # Only the runner's read finds it gone; MLflow's own bookkeeping still sees the trace.
        if sys._getframe(2).f_code.co_name == "_calls_by_turn":
            yield None
        else:
            with original(self, trace_id) as trace:
                yield trace

    monkeypatch.setattr(InMemoryTraceManager, "get_trace", evicted_for_the_reader)

    @mlflow.trace(name="case", span_type="CHAIN")
    def predict() -> CaseRecord:
        return _run(app, _case(_say("one"), {"press": "save", "pick": 1}, _say("two", "answer")))

    first, press, second = predict().steps
    for step in (first, second):
        assert step.error_kind == TRACE_UNREADABLE and step.tool_calls == () and step.model_calls == ()
        assert "no longer holds" in (step.error or "")
    assert press.error is None


def test_a_trace_that_raises_on_read_is_unreadable(
    app: FakeApp, mlflow_store: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mlflow

    from agentic_librarian.evals.records import TRACE_UNREADABLE

    mlflow.set_tracking_uri(mlflow_store)
    mlflow.set_experiment("runner-unreadable")

    def broken(trace: Any) -> Any:
        raise KeyError("span")

    monkeypatch.setattr(runner, "calls_from_trace", broken)

    @mlflow.trace(name="case", span_type="CHAIN")
    def predict() -> CaseRecord:
        return _run(app, _case(_say("one")))

    (step,) = predict().steps
    assert step.error_kind == TRACE_UNREADABLE and step.reply == "reply 1"


def _probe(tmp_path: Path, **settings: str) -> dict[str, Any]:
    """One message step through the real tracing setup, the real opener and mesh and the real ADK runner, with fake
    models, in a process of its own (test/data/evals/adk_trace_probe.py)."""
    import json

    probe = Path(__file__).resolve().parents[1] / "data" / "evals" / "adk_trace_probe.py"
    done = subprocess.run(
        [sys.executable, str(probe), str(tmp_path)],
        capture_output=True,
        text=True,
        # Measured 56-105 s on the dev host (most of it importing the app and MLflow's store
        # set-up, and it varies with load); three times the slowest, rounded up.
        timeout=360,
        env=_own_source(MLFLOW_DISABLE_AGENT_HINT="1", **settings),
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_search_for_books_reaches_the_case_with_its_record_its_helpers_and_what_they_cost(tmp_path: Path) -> None:
    """``find_books`` asks its helpers outside the framework. The calls, their answers and the search's own record have to
    be found under the tool's span of a trace that is still open: only real spans can show that."""
    result = _probe(tmp_path, CHAT_IDEAS="on")

    (step,) = CaseRecord.from_dict(result["record"]).steps
    assert step.error is None and step.reply == "fake-librarian answers"
    (search,) = step.tool_calls
    assert (search.agent, search.name, search.args["avoid"]) == ("Librarian", "find_books", ["romance"])
    assert [book["title"] for book in search.result["books"]] == ["Vault", "Walls"]
    # The record in counts and seconds, from the span.
    assert [idea["web_named"] for idea in search.did["ideas"]] == [0, 1, 0]
    assert search.did["books"]["from_web_alone"] == 1 and search.did["seconds"]["whole"] > 0
    # The four questions behind it, each under this search.
    assert [helper.helper for helper in search.helpers] == ["Analyst", "Explorer", "Explorer", "Explorer"]
    assert len(search.helpers[0].answer["ideas"]) == 3
    # The Librarian's calls come from the trace and the others from the usage rows, each once.
    lite = "gemini-3.5-flash-lite"
    librarian = ("Librarian", None, "fake-librarian-001", 1000, 10)
    assert [(c.agent, c.behind, c.model_version, c.input_tokens, c.output_tokens) for c in step.model_calls] == [
        librarian,
        librarian,
        ("Analyst", "find_books", lite, 8500, 600),
        *[("Explorer", "find_books", lite, 2000, 300)] * 3,
    ]
    assert sorted(result["metered"]) == sorted(
        [c.model_version, c.input_tokens, c.output_tokens] for c in step.model_calls
    )
    assert step.today is not None


def test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps(tmp_path: Path) -> None:
    """The premise of measured cost, without a model."""
    result = _probe(tmp_path, CHAT_IDEAS="off")

    # Every agent was built on the fake, so nothing could reach a real model.
    assert sorted(result["built"]) == ["fake-analyst", "fake-critic", "fake-explorer", "fake-librarian"]
    assert result["calls"] == ["fake-librarian", "fake-critic", "fake-librarian"]
    (step,) = CaseRecord.from_dict(result["record"]).steps
    assert step.error is None and step.reply == "fake-librarian answers"
    assert [(c.agent, c.model, c.model_version, c.input_tokens, c.output_tokens) for c in step.model_calls] == [
        ("Librarian", "fake-librarian", "fake-librarian-001", 1000, 10),
        ("Critic", "fake-critic", "fake-critic-001", 300, 30),
        ("Librarian", "fake-librarian", "fake-librarian-001", 1000, 10),
    ]
    # No grounding record on these responses: unknown, not zero.
    assert {c.search_queries for c in step.model_calls} == {None}
    assert [(c.agent, c.name, c.tool_type) for c in step.tool_calls] == [("Librarian", "Critic", "AgentTool")]
    # GH #347: the real ADK path times each call and how long the app's plugins held it (the eval's clock plugin
    # runs first, in the nested Critic run too), and records the agents' runs and the step's start.
    assert all(c.started_ns <= c.ended_ns for c in step.model_calls)
    assert all(c.after_model_work_ns is not None and c.after_model_work_ns >= 0 for c in step.model_calls)
    assert {r.agent for r in step.agent_runs} == {"Librarian", "Critic"}
    assert all(r.last_model_ended_ns is not None and r.last_model_ended_ns <= r.ended_ns for r in step.agent_runs)
    assert step.started_ns is not None and step.started_ns <= min(c.started_ns for c in step.model_calls)
    # The usage metering the web chat runs saw the nested call too.
    assert result["metered"] == [
        ["fake-librarian-001", 1000, 10],
        ["fake-critic-001", 300, 30],
        ["fake-librarian-001", 1000, 10],
    ]


def test_record_model_facts_is_on_every_agent_and_the_explorers_own_callback_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from google.adk.utils._callback_pipeline import _run_callbacks, _stop_on_truthy

    from agentic_librarian.agents import services
    from agentic_librarian.evals.tracing import record_model_facts

    mesh = services.create_agent_mesh()
    agents = runner.attach_model_facts(mesh["librarian"])

    assert {a.name for a in agents} == {"Librarian", "Analyst", "Explorer", "Critic"}
    for name in ("librarian", "analyst", "critic"):
        assert mesh[name].canonical_after_model_callbacks == [record_model_facts]
    explorer = mesh["explorer"]
    # First: ADK stops at the first callback returning a response, and record_model_facts never
    # returns one, so first it always runs and never blocks the Explorer's own.
    assert explorer.canonical_after_model_callbacks == [record_model_facts, services._log_explorer_search]
    # Attaching twice adds nothing.
    runner.attach_model_facts(mesh["librarian"])
    assert explorer.canonical_after_model_callbacks == [record_model_facts, services._log_explorer_search]

    logged: list[dict] = []
    monkeypatch.setattr(services, "log_grounded_search", lambda **kw: logged.append(kw))
    response = SimpleNamespace(grounding_metadata=None, model_version="m-1", partial=False)

    def run_callbacks() -> Any:
        return asyncio.run(
            _run_callbacks(
                explorer.canonical_after_model_callbacks, _stop_on_truthy, callback_context=None, llm_response=response
            )
        )

    assert run_callbacks() is None
    assert len(logged) == 1 and logged[0]["caller"] == "adk.explorer"
    # Same order with a probe in record_model_facts' place: it runs, and so does the logger after it.
    facts: list[Any] = []
    monkeypatch.setattr(
        explorer,
        "after_model_callback",
        [lambda callback_context, llm_response: facts.append(llm_response), services._log_explorer_search],
    )
    assert run_callbacks() is None
    assert facts == [response] and len(logged) == 2


def test_importing_runner_suite_and_config_loads_no_adk() -> None:
    code = (
        "import sys\n"
        "import agentic_librarian.evals.runner, agentic_librarian.evals.suite, agentic_librarian.evals.config\n"
        "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents')))\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=_own_source())
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture()
def mlflow_store(tmp_path: Path) -> Iterator[str]:
    """A throwaway tracking store, with MLflow's process-wide tracking settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    uri = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    try:
        yield uri
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


# --- what reaches the terminal during `librarian-eval run` -----------------------------------

TERMINAL_MARKER = "MARKER-TITLE-RUNNER-3e9d"


@pytest.fixture()
def run_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from agentic_librarian.evals import cli

    monkeypatch.setattr(cli, "LOG_DIR", tmp_path / "logs")
    return tmp_path / "logs"


def _only_log_file(directory: Path) -> str:
    (path,) = directory.glob("*.log")
    return path.read_text(encoding="utf-8")


def test_a_failed_turn_shows_the_case_and_type_on_the_terminal_and_the_text_only_in_the_log(
    app: FakeApp, run_log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    app.fail_on_send = 1
    app.error_text = f"the Explorer could not find {TERMINAL_MARKER}"
    with cli.run_logging("t"):
        record = _run(app, _case(_say("one"), case_id="case-marker"))

    assert record.steps[0].error is not None and TERMINAL_MARKER in record.steps[0].error
    out = capsys.readouterr()
    assert TERMINAL_MARKER not in out.out + out.err
    assert "case-marker step 1 failed (RuntimeError)" in out.err
    assert TERMINAL_MARKER in _only_log_file(run_log)


def test_a_failed_clone_shows_the_case_and_type_on_the_terminal_and_the_text_only_in_the_log(
    app: FakeApp, run_log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    app.fail_clone = True
    app.error_text = f"user row quoting {TERMINAL_MARKER}"
    with cli.run_logging("t"):
        _run(app, _case(_say("one"), case_id="case-clone"))

    out = capsys.readouterr()
    assert TERMINAL_MARKER not in out.out + out.err
    assert "case-clone: could not copy the reader (RuntimeError)" in out.err
    assert TERMINAL_MARKER in _only_log_file(run_log)


# --- the opener's style tags (GH #220) ---------------------------------------------------------


def _analyst_instruction_of(conversation: object) -> str:
    from google.adk.tools.agent_tool import AgentTool

    root = conversation._runner.agent  # type: ignore[attr-defined]
    return next(t.agent for t in root.tools if isinstance(t, AgentTool) and t.agent.name == "Analyst").instruction


def _open(runner_module: object) -> object:
    import asyncio

    request = TurnRequest(user_id="u", session_id="s", history=[], on_event=None, route=GEMINI_APP_ROUTE)
    return asyncio.run(runner_module.open_eval_conversation(request))  # type: ignore[attr-defined]


def test_the_eval_opener_gives_the_analyst_the_run_databases_style_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Passing a runner skips the web path's warm-up, so the opener must load the tags itself."""
    from agentic_librarian.agents import prompts, style_tags
    from test.unit.test_chat_style_tags import _changed

    vocabulary = _changed()
    monkeypatch.setattr(style_tags, "load_from_database", lambda: vocabulary)

    text = _analyst_instruction_of(_open(runner))

    assert text == prompts.analyst_instruction(vocabulary)
    assert text != prompts.ANALYST_INSTRUCTION and "Wistful" in text


def test_a_failed_style_tag_load_stops_the_eval_opener_instead_of_building_a_seed_analyst(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentic_librarian.agents import runtime, style_tags

    def broken() -> None:
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(style_tags, "load_from_database", broken)
    built: list[object] = []
    monkeypatch.setattr(runtime, "build_runner", lambda *a, **k: built.append(1))

    with pytest.raises(ConnectionError):
        _open(runner)
    assert built == []


def test_a_vocabulary_with_no_approved_book_tag_also_stops_the_eval_opener(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.agents import style_tags
    from agentic_librarian.style_vocab.service import vocabulary_from_rows

    monkeypatch.setattr(style_tags, "load_from_database", lambda: vocabulary_from_rows([]))

    with pytest.raises(ValueError, match="no approved book style tag"):
        _open(runner)


# --- the opener's genre list (GH #334) ---------------------------------------------------------


@pytest.fixture
def genres_on(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Genre search on, over a made-up catalog a test can change: ``genres`` is what a load finds
    (an exception is raised), ``database`` what the cache belongs to, ``loads`` how many ran."""
    import logging

    from agentic_librarian.agents import genre_list, style_tags
    from agentic_librarian.agents.loaded_cache import LoadedCache
    from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY

    monkeypatch.setattr(style_tags, "load_from_database", lambda: SEED_VOCABULARY)
    monkeypatch.setenv("CHAT_READER_PROFILE", "on")
    monkeypatch.setenv("CHAT_GENRE_SEARCH", "on")
    catalog: dict[str, Any] = {"database": object(), "genres": ("Cryptids", "History"), "loads": 0}

    def load() -> tuple[str, ...]:
        catalog["loads"] += 1
        if isinstance(catalog["genres"], Exception):
            raise catalog["genres"]
        return catalog["genres"]

    cache = LoadedCache(
        load,
        seed=genre_list.SEED_GENRES,
        check=genre_list.require_genres,
        what="genres",
        size=len,
        log=logging.getLogger(__name__),
        source=lambda: catalog["database"],
    )
    monkeypatch.setattr(genre_list, "_CACHE", cache)
    monkeypatch.setattr(genre_list, "load_from_database", load)
    return catalog


def _analyst_text(genres: tuple[str, ...]) -> str:
    from agentic_librarian.agents import prompts

    return prompts.analyst_instruction(reader_profile=True, genre_tags=genres)


def test_with_genre_search_on_the_eval_opener_gives_the_analyst_the_run_databases_genres(
    genres_on: dict[str, Any],
) -> None:
    text = _analyst_instruction_of(_open(runner))

    assert text == _analyst_text(("Cryptids", "History")) and "Cryptids, History" in text
    assert genres_on["loads"] == 1


@pytest.mark.parametrize(
    ("answer", "error"),
    [(ConnectionError("database unreachable"), ConnectionError), ((), ValueError)],
    ids=["unreachable", "no genre on enough works"],
)
def test_a_genre_list_that_does_not_load_stops_the_eval_opener_instead_of_using_the_seed(
    genres_on: dict[str, Any], monkeypatch: pytest.MonkeyPatch, answer: object, error: type[Exception]
) -> None:
    from agentic_librarian.agents import runtime

    genres_on["genres"] = answer
    built: list[object] = []
    monkeypatch.setattr(runtime, "build_runner", lambda *a, **k: built.append(1))

    with pytest.raises(error):
        _open(runner)
    assert built == []


def test_the_genre_list_stays_the_one_the_run_began_with_and_another_database_gets_its_own(
    genres_on: dict[str, Any],
) -> None:
    """A case can add a book to the run database, and a genre on its fifth work joins the list.
    The suite records the Analyst's text once, from the template, so a run keeps one list."""
    first = _analyst_instruction_of(_open(runner))
    genres_on["genres"] = ("Cryptids", "Heists", "History")
    second = _analyst_instruction_of(_open(runner))

    assert first == second == _analyst_text(("Cryptids", "History")) and genres_on["loads"] == 1

    genres_on["database"] = object()  # the next repeat's copy
    assert _analyst_instruction_of(_open(runner)) == _analyst_text(("Cryptids", "Heists", "History"))
    assert genres_on["loads"] == 2


def test_two_first_turns_at_once_load_one_list_between_them(genres_on: dict[str, Any]) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from agentic_librarian.agents import genre_list

    slow = genre_list.load_from_database
    started = threading.Barrier(2, timeout=30)

    def at_once(_: int) -> None:
        started.wait()
        runner._load_genre_list()

    def load() -> tuple[str, ...]:
        time.sleep(0.05)  # long enough for the other thread to find nothing cached
        return slow()

    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr(genre_list, "load_from_database", load)
        list(pool.map(at_once, range(2)))
        runner._load_genre_list()

    assert genres_on["loads"] == 1


@pytest.mark.parametrize(("profile", "genres"), [("on", None), (None, "on"), (None, None)])
def test_without_genre_search_the_eval_opener_never_reads_the_genre_list(
    genres_on: dict[str, Any], monkeypatch: pytest.MonkeyPatch, profile: str | None, genres: str | None
) -> None:
    from agentic_librarian.agents import prompts

    for name, value in (("CHAT_READER_PROFILE", profile), ("CHAT_GENRE_SEARCH", genres)):
        monkeypatch.delenv(name) if value is None else monkeypatch.setenv(name, value)

    text = _analyst_instruction_of(_open(runner))

    assert genres_on["loads"] == 0
    assert text == prompts.analyst_instruction(reader_profile=profile == "on")


# --- the opener's catalog names (GH #347) --------------------------------------------------------


@pytest.fixture
def ideas_on(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Ideas on, over a made-up catalog a test can change, as ``genres_on`` is."""
    import logging
    from uuid import UUID

    from agentic_librarian.agents import style_tags
    from agentic_librarian.agents.loaded_cache import LoadedCache
    from agentic_librarian.ideas import names
    from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY

    monkeypatch.setattr(style_tags, "load_from_database", lambda: SEED_VOCABULARY)
    for name, value in (("CHAT_READER_PROFILE", "on"), ("CHAT_IDEAS", "on"), ("ANALYST_IDEAS_MODEL", "m")):
        monkeypatch.setenv(name, value)

    def catalog_of(*tropes: str) -> names.CatalogNames:
        return names.CatalogNames(
            {name: UUID(int=n) for n, name in enumerate(tropes, start=1)}, dict.fromkeys(tropes, 3), {}, {}, 9
        )

    catalog: dict[str, Any] = {"database": object(), "names": catalog_of("Heist"), "loads": 0, "of": catalog_of}

    def load() -> names.CatalogNames:
        catalog["loads"] += 1
        if isinstance(catalog["names"], Exception):
            raise catalog["names"]
        return catalog["names"]

    cache = LoadedCache(
        load,
        seed=names.NO_NAMES,
        check=names.require_tropes,
        what="names",
        size=lambda found: len(found.listed),
        log=logging.getLogger(__name__),
        source=lambda: catalog["database"],
    )
    monkeypatch.setattr(names, "_CACHE", cache)
    monkeypatch.setattr(names, "database_manager", lambda: catalog["database"])
    monkeypatch.setattr(names, "load_from_database", load)
    monkeypatch.setattr(runner, "_names_loaded", None)
    return catalog


def test_with_ideas_on_a_run_keeps_the_names_its_database_began_with(ideas_on: dict[str, Any]) -> None:
    """The list is part of the Analyst's text, and the run recorded one. A case can add a book in the middle."""
    from agentic_librarian.ideas import names

    _open(runner)
    first = names.for_turn()
    ideas_on["names"] = ideas_on["of"]("Heist", "Siege")
    _open(runner)

    assert set(first.tropes) == set(names.for_turn().tropes) == {"Heist"} and ideas_on["loads"] == 1
    ideas_on["database"] = object()  # the next repeat's copy
    _open(runner)
    assert set(names.for_turn().tropes) == {"Heist", "Siege"} and ideas_on["loads"] == 2


@pytest.mark.parametrize("empty", [False, True], ids=["unreachable", "no trope"])
def test_names_that_do_not_load_stop_the_eval_opener_instead_of_a_search_without_ideas(
    ideas_on: dict[str, Any], monkeypatch: pytest.MonkeyPatch, empty: bool
) -> None:
    from agentic_librarian.agents import runtime

    ideas_on["names"] = ideas_on["of"]() if empty else ConnectionError("database unreachable")
    built: list[object] = []
    monkeypatch.setattr(runtime, "build_runner", lambda *a, **k: built.append(1))

    with pytest.raises(ValueError if empty else ConnectionError):
        _open(runner)
    assert built == []


def test_without_ideas_the_eval_opener_never_reads_the_names(
    ideas_on: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHAT_IDEAS")
    _open(runner)
    assert ideas_on["loads"] == 0


def test_the_eval_opener_opens_through_the_gemini_backend_with_model_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The eval opens its turn through the Gemini backend with its own runner: the strict
    vocabulary load first, then the runner with model facts attached, and never the web
    path's bounded warm-up (it falls back to the seed, which a measurement must not)."""
    import asyncio
    from types import SimpleNamespace

    from google.adk.agents import LlmAgent

    from agentic_librarian.agents import runtime, style_tags
    from agentic_librarian.evals.tracing import record_model_facts

    order: list[str] = []
    fake_runner = SimpleNamespace(agent=LlmAgent.model_construct(name="Librarian", tools=[]))

    def build_runner() -> Any:
        order.append("runner built")
        return fake_runner

    async def warm(*args: Any, **kwargs: Any) -> None:
        order.append("vocabulary warmed")

    calls: list[dict] = []
    returned = object()

    async def spy(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return returned

    monkeypatch.setattr(style_tags, "load_strict", lambda: order.append("vocabulary loaded strictly"))
    monkeypatch.setattr(style_tags, "awarm", warm)
    monkeypatch.setattr(runtime, "build_runner", build_runner)
    monkeypatch.setattr(runtime, "astart_conversation", spy)

    def on_event(kind: str, detail: str) -> None:
        return None

    request = TurnRequest(
        user_id="u",
        session_id="ab12",
        history=[{"role": "user", "content": "x"}],
        on_event=on_event,
        route=GEMINI_APP_ROUTE,
    )
    conversation = asyncio.run(runner.open_eval_conversation(request))

    assert conversation is returned
    assert order == ["vocabulary loaded strictly", "runner built"]
    assert calls == [
        {
            "user_id": request.user_id,
            "runner": fake_runner,
            "session_id": request.session_id,
            "history": request.history,
            "on_event": request.on_event,
        }
    ]
    assert fake_runner.agent.canonical_after_model_callbacks[0] is record_model_facts


# --- the Interactions API switch (Task 11) ------------------------------------------------------


class _ChainingRunner:
    """Stands in for ADK's runner: each turn appends the Librarian's events to the session the
    way ADK does (the model-response events carry the response's interaction id) and records
    what the session held when the turn began."""

    def __init__(self, ids: list[str], fail: bool = False) -> None:
        from google.adk.agents import LlmAgent
        from google.adk.sessions import InMemorySessionService

        self.agent = LlmAgent.model_construct(name="Librarian", tools=[])
        self.session_service = InMemorySessionService()
        self.seen_at_start: list[Any] = []
        self._ids = ids
        self._fail = fail

    async def run_async(self, user_id: str, session_id: str, new_message: Any) -> Any:
        from google.adk.events import Event
        from google.genai import types

        from agentic_librarian.agents.runtime import APP_NAME

        session = await self.session_service.get_session(app_name=APP_NAME, user_id=user_id, session_id=session_id)
        self.seen_at_start = list(session.events)
        if self._fail:
            raise RuntimeError("model unavailable")

        def text(value: str) -> types.Content:
            return types.Content(role="model", parts=[types.Part(text=value)])

        appended = [
            Event(author="user", content=new_message),
            Event(author="Librarian", content=text("calling a tool"), interaction_id=self._ids[0]),
            # A tool result: authored by the agent, carrying no interaction id.
            Event(author="Librarian", content=text("tool result")),
            Event(author="Librarian", content=text("the reply"), interaction_id=self._ids[1]),
            # An event outside the root branch is never one the Librarian chains from.
            Event(author="Librarian", content=text("elsewhere"), interaction_id="other-branch", branch="x"),
        ]
        for event in appended:
            await self.session_service.append_event(session, event)
        yield appended[3]


@pytest.fixture
def chaining(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The opener with the switch on, a fresh store, and runners built from a queue."""
    from agentic_librarian.agents import runtime, style_tags
    from agentic_librarian.chat import interactions

    monkeypatch.setenv("CHAT_INTERACTIONS_API", "on")
    monkeypatch.setattr(style_tags, "load_strict", lambda: None)
    store = interactions.InMemoryInteractionStore()
    monkeypatch.setattr(interactions, "interaction_store", lambda: store)
    runners: list[_ChainingRunner] = []
    monkeypatch.setattr(runtime, "build_runner", lambda: runners.pop(0))
    interactions.forbid_interactions_api()
    yield store, runners
    interactions.forbid_interactions_api()


def _chained_turn(conversation_id: str, history: list[dict], message: str = "more") -> str:
    import asyncio

    request = TurnRequest(
        user_id="u", session_id=conversation_id, history=history, on_event=None, route=GEMINI_APP_ROUTE
    )

    async def turn() -> str:
        conversation = await runner.open_eval_conversation(request)
        try:
            return await conversation.asend(message)
        finally:
            conversation.close()

    return asyncio.run(turn())


def test_with_interactions_on_each_turn_chains_from_the_previous_turns_newest_librarian_id(chaining: Any) -> None:
    store, runners = chaining
    first, second = _ChainingRunner(["a1", "a2"]), _ChainingRunner(["a3", "a4"])
    runners.extend([first, second])

    assert _chained_turn("conv-a", []) == "the reply"
    assert store.get("conv-a") == "a2"
    assert first.seen_at_start == []

    history = [{"role": "user", "content": "more"}, {"role": "assistant", "content": "the reply"}]
    _chained_turn("conv-a", history)

    seeded = [(e.author, e.interaction_id) for e in second.seen_at_start]
    assert seeded == [("user", None), ("Librarian", "a2")]
    assert store.get("conv-a") == "a4"


def test_two_conversations_through_the_opener_never_chain_from_each_other(chaining: Any) -> None:
    store, runners = chaining
    a1, b1, a2, b2 = (_ChainingRunner([f"{k}-1", f"{k}-2"]) for k in ("a", "b", "a2", "b2"))
    runners.extend([a1, b1, a2, b2])
    history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]

    _chained_turn("conv-a", [])
    _chained_turn("conv-b", [])
    _chained_turn("conv-a", history)
    _chained_turn("conv-b", history)

    assert [e.interaction_id for e in a2.seen_at_start] == [None, "a-2"]
    assert [e.interaction_id for e in b2.seen_at_start] == [None, "b-2"]
    assert (store.get("conv-a"), store.get("conv-b")) == ("a2-2", "b2-2")


def test_a_failed_turn_stores_no_id(chaining: Any) -> None:
    store, runners = chaining
    store.put("conv-a", "before")
    runners.append(_ChainingRunner(["x", "y"], fail=True))

    with pytest.raises(RuntimeError, match="model unavailable"):
        _chained_turn("conv-a", [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}])
    assert store.get("conv-a") == "before"


def test_with_interactions_off_the_opener_never_touches_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from google.adk.agents import LlmAgent

    from agentic_librarian.agents import runtime, style_tags
    from agentic_librarian.chat import interactions

    monkeypatch.delenv("CHAT_INTERACTIONS_API", raising=False)
    monkeypatch.setattr(style_tags, "load_strict", lambda: None)
    monkeypatch.setattr(interactions, "interaction_store", lambda: pytest.fail("the store must not be used"))
    monkeypatch.setattr(
        runtime, "build_runner", lambda: SimpleNamespace(agent=LlmAgent.model_construct(name="Librarian", tools=[]))
    )
    calls: list[dict] = []
    returned = object()

    async def spy(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return returned

    monkeypatch.setattr(runtime, "astart_conversation", spy)
    request = TurnRequest(user_id="u", session_id="ab12", history=[], on_event=None, route=GEMINI_APP_ROUTE)

    assert asyncio.run(runner.open_eval_conversation(request)) is returned
    assert "previous_interaction_id" not in calls[0]


def test_the_eval_opener_is_what_allows_the_interactions_api(chaining: Any) -> None:
    from agentic_librarian.chat import interactions

    _store, runners = chaining
    runners.append(_ChainingRunner(["a1", "a2"]))
    assert interactions.interactions_api_allowed() is False

    _chained_turn("conv-a", [])

    assert interactions.interactions_api_allowed() is True


def test_a_failed_interaction_is_never_chained_from() -> None:
    """A failed interaction comes back in a 200 response with an error code and an id."""
    from google.adk.events import Event

    events = [
        Event(author="Librarian", interaction_id="good"),
        Event(author="Librarian", interaction_id="failed", error_code="UNKNOWN_ERROR", error_message="boom"),
    ]

    assert runner.newest_librarian_interaction(events, "Librarian") == "good"
    assert runner.newest_librarian_interaction(events[1:], "Librarian") is None


def test_the_eval_mesh_records_each_requests_previous_interaction_id_first() -> None:
    from google.adk.agents import LlmAgent

    from agentic_librarian.evals.tracing import record_request_facts

    def own(callback_context: Any, llm_request: Any) -> None:
        return None

    agent = LlmAgent.model_construct(name="Librarian", tools=[], before_model_callback=own, after_model_callback=None)

    runner.attach_model_facts(agent)
    runner.attach_model_facts(agent)

    assert agent.canonical_before_model_callbacks == [record_request_facts, own]


def test_the_after_model_clock_goes_first_among_the_plugins_once() -> None:
    from types import SimpleNamespace

    from agentic_librarian.evals.tracing import AFTER_MODEL_CLOCK_PLUGIN

    metering = SimpleNamespace(name="usage_metering")
    built = SimpleNamespace(plugin_manager=SimpleNamespace(plugins=[metering]))
    runner.attach_after_model_clock(built)
    runner.attach_after_model_clock(built)
    assert [p.name for p in built.plugin_manager.plugins] == [AFTER_MODEL_CLOCK_PLUGIN, "usage_metering"]
