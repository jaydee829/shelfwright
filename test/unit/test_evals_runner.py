"""The case runner, with a fake conversation (no model) and a fake session layer.

``run_case`` drives the real ``chat.turn.plan_turn`` / ``run_turn``; only the transcript's
database calls, the reader copy, the state reads and the press handlers are replaced, so
these tests see the same turn driver the web chat uses. Nothing here opens a database or
calls a model; the run-suite tests point MLflow at a throwaway sqlite store.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentic_librarian.chat import transcript
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import current_user_id
from agentic_librarian.evals import runner
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig, SpendLedger
from agentic_librarian.evals.guard import NotAnEvalDatabaseError
from agentic_librarian.evals.records import CaseRecord, Pick, ReaderState
from agentic_librarian.evals.snapshot import Manifest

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
            raise RuntimeError("template user is gone")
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
    async def open_conversation(self, *, user_id: str, session_id: str, history: list[dict], on_event: Any) -> Any:
        app = self

        class Conversation:
            async def asend(self, message: str) -> str:
                app.sent.append((user_id, message))
                app.turn_users.append(current_user_id.get())
                if app.fail_on_send == len(app.sent):
                    raise RuntimeError("model unavailable")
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
        agent.set_attributes({"gen_ai.agent.name": "Librarian"})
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
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", fake.get_or_create_active_conversation)
    monkeypatch.setattr(transcript, "thread_note", lambda conversation_id: "")
    monkeypatch.setattr(transcript, "append_message", fake.append_message)
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: [])
    monkeypatch.setattr(to_read_api, "add_to_read", fake.add_to_read)
    monkeypatch.setattr(pitches_api, "dismiss", fake.dismiss)
    return fake


def _case(*steps: dict, case_id: str = "case-one", reader: str = "cosy") -> Case:
    return Case.model_validate({"id": case_id, "reader": reader, "steps": list(steps)})


def _say(text: str, move: str = "recommend") -> dict:
    return {"say": text, "expect": {"move": move}}


def _run(app: FakeApp, case: Case) -> CaseRecord:
    return runner.run_case(
        case,
        template_users={case.reader: TEMPLATE_USER},
        shift_days=SHIFT,
        today=TODAY,
        open_conversation=app.open_conversation,
    )


# --- run_case ---------------------------------------------------------------------------------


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
    trace = mlflow.get_trace(mlflow.get_last_active_trace_id(), flush=True)
    assert trace.info.tags["case_id"] == "case-one"
    assert trace.info.tags["conversation_id"] == str(app.conversations[app.clone_ids[0]])


def test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps(tmp_path: Path) -> None:
    """The premise of measured cost, without a model: real tracing setup, real opener and mesh,
    real ADK runner and AgentTool, fake models (test/data/evals/adk_trace_probe.py)."""
    import json

    probe = Path(__file__).resolve().parents[1] / "data" / "evals" / "adk_trace_probe.py"
    done = subprocess.run(
        [sys.executable, str(probe), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"},
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])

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
    # The usage metering the web chat runs saw the nested call too.
    assert result["metered"] == [
        ["fake-librarian-001", 1000, 10],
        ["fake-critic-001", 300, 30],
        ["fake-librarian-001", 1000, 10],
    ]


# --- process-wide patches and helpers ---------------------------------------------------------


def test_enrichment_queue_is_replaced_by_a_recorder_that_reports_success() -> None:
    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.mcp import server as mcp_server

    originals = (mcp_server.enqueue_enrichment, to_read_api.enqueue_enrichment)
    with pytest.raises(RuntimeError, match="boom"), runner.recording_enrichment() as recorder:
        assert mcp_server.enqueue_enrichment is recorder
        assert to_read_api.enqueue_enrichment is recorder
        assert recorder("work-1", user_id="user-1") is True
        assert to_read_api.enqueue_enrichment("work-2", user_id=None) is True
        assert recorder.calls == [("work-1", "user-1"), ("work-2", None)]
        raise RuntimeError("boom")
    assert (mcp_server.enqueue_enrichment, to_read_api.enqueue_enrichment) == originals


def test_run_database_swaps_every_manager_and_restores_them_even_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    modules = [importlib.import_module(name) for name in runner.DB_MANAGER_MODULES]
    before = [m.db_manager for m in modules]
    run_url = "postgresql://u:p@localhost:5432/eval_run_x"

    disposed: list[bool] = []
    with pytest.raises(RuntimeError, match="boom"), runner.run_database(run_url) as manager:
        # Built before any case thread can race to build its own (and never dispose it).
        engine = manager._engine
        assert engine is not None
        monkeypatch.setattr(engine, "dispose", lambda: disposed.append(True))
        assert {id(m.db_manager) for m in modules} == {id(manager)}
        assert manager.engine is engine and manager.engine.url.database == "eval_run_x"
        assert manager.engine.hide_parameters is True and not manager.engine.echo
        assert os.environ["DATABASE_URL"] == run_url
        raise RuntimeError("boom")

    assert [m.db_manager for m in modules] == before
    assert os.environ["DATABASE_URL"] == DEV_URL
    assert disposed == [True]


def test_every_module_level_database_manager_is_swapped() -> None:
    src = Path(runner.__file__).resolve().parents[1]
    found = {
        ".".join(path.relative_to(src.parent).with_suffix("").parts)
        for path in src.rglob("*.py")
        if "def set_db_manager" in path.read_text(encoding="utf-8")
    }
    assert found == set(runner.DB_MANAGER_MODULES)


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


def test_prompt_fingerprints_name_each_prompt_by_its_sha256() -> None:
    import hashlib

    fingerprints = runner.prompt_fingerprints({"librarian": "be kind", "critic": "rank"})
    assert fingerprints == {
        "prompt_sha256.critic": hashlib.sha256(b"rank").hexdigest(),
        "prompt_sha256.librarian": hashlib.sha256(b"be kind").hexdigest(),
    }
    assert runner.prompt_fingerprints({"librarian": "be kind "}) != {
        "prompt_sha256.librarian": fingerprints["prompt_sha256.librarian"]
    }


def test_chat_prompts_cover_every_mesh_agent() -> None:
    assert set(runner.chat_prompts()) == {"librarian", "analyst", "critic", "explorer"}


def test_importing_runner_and_config_loads_no_adk() -> None:
    code = (
        "import sys\n"
        "import agentic_librarian.evals.runner, agentic_librarian.evals.config\n"
        "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents')))\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


# --- run_suite --------------------------------------------------------------------------------


def _config() -> EvalConfig:
    return EvalConfig(
        name="test",
        models={"librarian": "m", "analyst": "m", "critic": "m", "explorer": "m"},
        repeats=2,
        workers=1,
        max_usd=5.0,
    )


def _prices_file(tmp_path: Path) -> Path:
    path = tmp_path / "prices.toml"
    path.write_text(
        'search_per_1000_usd = 14.0\nsearch_source = "https://x.invalid"\nsearch_read_on = 2026-12-15\n'
        '[models."m"]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\n'
        'source = "https://x.invalid"\nread_on = 2026-12-15\n',
        encoding="utf-8",
    )
    return path


def _forbid(name: str) -> Any:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be called")

    return fail


def test_runner_refuses_a_non_eval_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setenv("LIBRARIAN_MODEL", "before")
    for name in ("clone_reader", "open_eval_conversation", "configure_tracing", "create_run_database", "run_database"):
        monkeypatch.setattr(runner, name, _forbid(name))
    cases = [_case(_say("one"))]

    # A template that is the dev database is refused before anything else happens.
    with pytest.raises(NotAnEvalDatabaseError):
        runner.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="agentic_librarian",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )

    # So is a run database that turns out to be the dev database, before the managers move.
    calls: list[tuple[str, bool]] = []
    real_guard = runner.assert_eval_database

    def url_checks_only(url: str, *, connect: bool = True) -> None:
        calls.append((url, connect))
        real_guard(url, connect=False)

    dropped: list[str] = []
    monkeypatch.setattr(runner, "assert_eval_database", url_checks_only)
    monkeypatch.setattr(runner, "_template_readers", lambda url, readers: ({"cosy": TEMPLATE_USER}, date(2031, 3, 1)))
    monkeypatch.setattr(runner, "configure_tracing", lambda uri, experiment: "1")
    monkeypatch.setattr(runner, "create_run_database", lambda admin, template, run_id: DEV_URL)
    monkeypatch.setattr(runner, "drop_run_database", lambda admin, name: dropped.append(name))
    monkeypatch.setattr(runner, "read_manifest", lambda url: _manifest())

    with pytest.raises(NotAnEvalDatabaseError):
        runner.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )
    assert calls[-1] == (DEV_URL, True)
    assert os.environ["DATABASE_URL"] == DEV_URL
    assert os.environ["LIBRARIAN_MODEL"] == "before"
    # The database this repeat asked for is dropped; a name read back from a URL never is.
    assert len(dropped) == 1 and dropped[0].startswith("eval_run_")


def _manifest() -> Manifest:
    return Manifest(
        snapshot_id="20261215",
        taken_at="t",
        prod_alembic_revision="r",
        catalog_row_counts={},
        tables=(),
        columns={},
        absent_tables=(),
    )


def test_run_suite_refuses_when_a_template_reader_is_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(
        runner, "_template_reader_ids", lambda url, emails: {"eval-template+cosy@example.invalid": TEMPLATE_USER}
    )
    monkeypatch.setattr(runner, "_seeded_on", lambda url: date(2031, 3, 1))
    monkeypatch.setattr(runner, "configure_tracing", _forbid("configure_tracing"))
    cases = [
        _case(_say("one")),
        _case(_say("two"), case_id="b", reader="hard_sf"),
        _case(_say("x"), case_id="c", reader="zz"),
    ]

    with pytest.raises(runner.MissingTemplateReaderError, match="hard_sf, zz"):
        runner.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )


def test_run_suite_refuses_over_budget_before_tracing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agentic_librarian.evals.config import OverBudgetError

    monkeypatch.setattr(runner, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(runner, "_template_readers", lambda url, readers: ({"cosy": TEMPLATE_USER}, date(2031, 3, 1)))
    monkeypatch.setattr(runner, "read_manifest", lambda url: _manifest())
    monkeypatch.setattr(runner, "configure_tracing", _forbid("configure_tracing"))
    ledger = SpendLedger(tmp_path / "spend.json")
    ledger.add(59.99, "earlier", date.today())

    with pytest.raises(OverBudgetError):
        runner.run_suite(
            _config(),
            [_case(_say("one"))],
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=ledger,
        )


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


class Suite:
    """run_suite with every database step and the case runner faked; MLflow is real (sqlite)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: str) -> None:
        import mlflow

        from agentic_librarian.api import to_read as to_read_api

        self.created: list[str] = []
        self.dropped: list[str] = []
        self.seen: list[dict] = []
        self.order: list[str] = []
        self.ledger = SpendLedger(tmp_path / "spend.json")
        self.tokens_per_case = 1_000_000
        self.turn_without_calls = False
        self.store = store
        self.tmp_path = tmp_path
        self.experiment = "runner-test"

        def configure(uri: str, experiment: str) -> str:
            self.order.append("configure_tracing")
            # As configure_tracing does: without it evaluate pre-runs predict_fn once (a paid turn).
            os.environ["MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION"] = "true"
            mlflow.set_tracking_uri(store)
            return mlflow.set_experiment(experiment).experiment_id

        real_prompts = runner.chat_prompts

        def chat_prompts() -> dict[str, str]:
            self.order.append("chat_prompts")
            return real_prompts()

        def fake_run_case(case: Case, **kwargs: Any) -> CaseRecord:
            from agentic_librarian.evals.records import ModelCall

            self.order.append("run_case")
            self.seen.append(
                {
                    "case": case.id,
                    **kwargs,
                    "database": os.environ["DATABASE_URL"],
                    "model": os.environ["LIBRARIAN_MODEL"],
                    "explorer_model": os.environ["GROUNDING_MODEL"],
                    "enqueue_is_recorder": isinstance(to_read_api.enqueue_enrichment, runner.EnrichmentRecorder),
                }
            )
            step = replace(runner._errored_step(case, "unused"), error=None, turn_id=str(uuid4()))
            if not self.turn_without_calls:
                step = replace(step, model_calls=(ModelCall("Librarian", "m", None, self.tokens_per_case, 0, None),))
            return CaseRecord(case_id=case.id, reader=case.reader, steps=(step,))

        monkeypatch.setattr(runner, "assert_eval_database", lambda url, *, connect=True: None)
        monkeypatch.setattr(
            runner, "_template_readers", lambda url, readers: ({"cosy": TEMPLATE_USER}, date.today().replace(day=1))
        )
        monkeypatch.setattr(runner, "read_manifest", lambda url: _manifest())
        monkeypatch.setattr(runner, "configure_tracing", configure)
        monkeypatch.setattr(runner, "chat_prompts", chat_prompts)
        monkeypatch.setattr(
            runner,
            "create_run_database",
            lambda admin, template, run_id: (
                self.created.append(run_id) or f"postgresql://u:p@localhost:5432/eval_run_{run_id}"
            ),
        )
        monkeypatch.setattr(runner, "drop_run_database", lambda admin, name: self.dropped.append(name))
        monkeypatch.setattr(runner, "run_case", fake_run_case)
        monkeypatch.setattr(runner, "_git_state", lambda: ("abc123", False))

    def run(self, cases: list[Case], ledger: SpendLedger | None = None) -> list[str]:
        return runner.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri=self.store,
            experiment=self.experiment,
            prices_path=_prices_file(self.tmp_path),
            ledger=ledger or self.ledger,
        )

    def runs(self) -> list[Any]:
        import mlflow

        experiment = mlflow.get_experiment_by_name(self.experiment)
        return mlflow.search_runs([experiment.experiment_id], output_format="list")


@pytest.fixture()
def suite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mlflow_store: str) -> Suite:
    return Suite(monkeypatch, tmp_path, mlflow_store)


TWO_CASES = [_case(_say("one"), case_id="a"), _case(_say("two"), case_id="b")]


def test_run_suite_runs_every_repeat_logs_the_run_and_restores_the_process(
    monkeypatch: pytest.MonkeyPatch, suite: Suite
) -> None:
    import importlib

    import mlflow

    from agentic_librarian.api import to_read as to_read_api

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setenv("LIBRARIAN_MODEL", "before")
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    modules = [importlib.import_module(name) for name in runner.DB_MANAGER_MODULES]
    managers_before = [m.db_manager for m in modules]
    enqueue_before = to_read_api.enqueue_enrichment

    run_ids = suite.run(TWO_CASES)

    assert len(run_ids) == 2 and len(set(run_ids)) == 2
    assert len(suite.created) == 2 and suite.dropped == [f"eval_run_{r}" for r in suite.created]
    seen = suite.seen
    assert sorted(s["case"] for s in seen) == ["a", "a", "b", "b"]
    assert {s["database"] for s in seen} == {f"postgresql://u:p@localhost:5432/eval_run_{r}" for r in suite.created}
    assert all(s["model"] == "m" and s["explorer_model"] == "m" and s["enqueue_is_recorder"] for s in seen)
    assert all(s["template_users"] == {"cosy": TEMPLATE_USER} and s["today"] == date.today() for s in seen)
    assert {s["shift_days"] for s in seen} == {(date.today() - date.today().replace(day=1)).days}
    # Tracing is set up before the prompts (which import the mesh) and before any case.
    assert suite.order[0] == "configure_tracing" and suite.order[1] == "chat_prompts"

    run = mlflow.get_run(run_ids[0])
    params = run.data.params
    assert params["config.name"] == "test" and params["models.librarian"] == "m"
    assert params["git_revision"] == "abc123" and params["git_dirty"] == "False"
    assert params["snapshot_id"] == "20261215" and params["today"] == date.today().isoformat()
    assert len(params["case_set_hash"]) == 64
    assert {k for k in params if k.startswith("prompt_sha256.")} == {
        f"prompt_sha256.{a}" for a in ("librarian", "analyst", "critic", "explorer")
    }
    # Two cases at 1M input tokens of a $1/M model, per repeat.
    assert run.data.metrics["measured_usd"] == pytest.approx(2.0)
    assert run.data.metrics["unmeasured_message_steps"] == 0
    assert suite.ledger.month_total(date.today()) == pytest.approx(4.0)

    assert [m.db_manager for m in modules] == managers_before
    assert os.environ["DATABASE_URL"] == DEV_URL and os.environ["LIBRARIAN_MODEL"] == "before"
    assert "GROUNDING_MODEL" not in os.environ
    assert to_read_api.enqueue_enrichment is enqueue_before


def test_turns_with_no_recorded_model_calls_are_charged_and_stop_the_run(
    suite: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    from agentic_librarian.evals.config import load_prices, step_estimate_usd

    suite.turn_without_calls = True

    with pytest.raises(runner.UnmeasuredCallsError, match="a, b"):
        suite.run(TWO_CASES)

    # Repeat 1 finished, was cleaned up and charged; repeat 2 never started.
    assert len(suite.created) == 1 and len(suite.dropped) == 1
    assert sorted(s["case"] for s in suite.seen) == ["a", "b"]
    prices = load_prices(_prices_file(suite.tmp_path))
    estimate = sum(step_estimate_usd(c.steps[0], _config(), prices) for c in TWO_CASES)
    assert estimate > 0
    assert suite.ledger.month_total(date.today()) == pytest.approx(estimate)
    (run,) = suite.runs()
    assert run.data.metrics["unmeasured_message_steps"] == 2
    assert run.data.metrics["measured_usd"] == pytest.approx(estimate)
    assert any("a, b" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records)


def test_a_repeat_that_overruns_its_estimate_stops_the_next(suite: Suite) -> None:
    from agentic_librarian.evals.config import OverBudgetError

    suite.tokens_per_case = 4_900_000  # $4.90 a case against a $5 cap

    with pytest.raises(OverBudgetError, match="already spent by this run"):
        suite.run(TWO_CASES)

    assert len(suite.created) == 1 and len(suite.dropped) == 1
    assert suite.ledger.month_total(date.today()) == pytest.approx(9.8)


class _BrokenLedger(SpendLedger):
    def add(self, usd: float, run: str, today: date) -> None:
        from agentic_librarian.evals.config import LedgerError

        raise LedgerError("disk full")


def test_a_ledger_failure_does_not_hide_the_evaluations_own_error(
    monkeypatch: pytest.MonkeyPatch, suite: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    def broken_evaluate(**kwargs: Any) -> None:
        raise RuntimeError("evaluate broke")

    monkeypatch.setattr(mlflow.genai, "evaluate", broken_evaluate)

    with pytest.raises(RuntimeError, match="evaluate broke"):
        suite.run(TWO_CASES, ledger=_BrokenLedger(suite.tmp_path / "spend.json"))

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert any("could not record" in r.getMessage() and "$0.00" in r.getMessage() for r in errors)
    assert len(suite.dropped) == 1


def test_a_ledger_failure_is_raised_when_nothing_else_failed(suite: Suite) -> None:
    from agentic_librarian.evals.config import LedgerError

    with pytest.raises(LedgerError, match="disk full"):
        suite.run(TWO_CASES, ledger=_BrokenLedger(suite.tmp_path / "spend.json"))
    assert len(suite.created) == 1 and len(suite.dropped) == 1


def test_run_suite_refuses_an_empty_case_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("assert_eval_database", "_template_readers", "create_run_database", "configure_tracing"):
        monkeypatch.setattr(runner, name, _forbid(name))
    with pytest.raises(ValueError, match="no cases"):
        runner.run_suite(
            _config(),
            [],
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )


def test_tracing_is_configured_before_anything_loads_adk_or_the_agents(tmp_path: Path) -> None:
    # A fresh process: this one has long since imported ADK through other tests.
    code = """
import sys
from datetime import date
from pathlib import Path
from agentic_librarian.evals import runner
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig, SpendLedger

class Reached(Exception):
    pass

def configure(uri, experiment):
    loaded = sorted(m for m in sys.modules if m.startswith(("google.adk", "agentic_librarian.agents")))
    if loaded:
        print("loaded before tracing:", loaded)
        sys.exit(3)
    raise Reached

runner.assert_eval_database = lambda url, connect=True: None
runner._template_readers = lambda url, readers: ({"cosy": None}, date.today())
runner.read_manifest = lambda url: type("M", (), {"snapshot_id": "x"})()
runner.configure_tracing = configure
case = Case.model_validate({"id": "a", "reader": "cosy", "steps": [{"say": "hi", "expect": {"move": "answer"}}]})
config = EvalConfig(name="t", models=dict.fromkeys(("librarian", "analyst", "critic", "explorer"), "m"), max_usd=5.0)
try:
    runner.run_suite(config, [case], admin_url="postgresql://u:p@localhost/postgres", template="eval_base_x",
                     tracking_uri="sqlite:///unused.db", experiment="e", prices_path=Path(sys.argv[1]),
                     ledger=SpendLedger(Path(sys.argv[2])))
except Reached:
    sys.exit(0)
sys.exit(4)
"""
    done = subprocess.run(
        [sys.executable, "-c", code, str(_prices_file(tmp_path)), str(tmp_path / "spend.json")],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
