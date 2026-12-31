"""Run one eval message step on the Claude route through the real tracing setup, with a fake Claude API.

The Claude counterpart of ``adk_trace_probe.py`` (item 12 of the chat backend conformance suite, GH #190 slice 7,
S2), run in its own process because tracing is process-wide. Real: ``configure_tracing``, the eval's opener on
``CHAT_PROVIDER=claude`` (``ClaudeChatBackend`` with ``attach_model_facts``), the guarded clients, ADK's
``AnthropicLlm``, runner and AgentTool, the spans, and ``records.calls_from_trace``. Fake: the Claude API at the HTTP
wire (the SDK's own HTTP client factories point at a mock transport: the Librarian asks the Critic once, then answers;
the Critic answers), and the database layer, as in the Gemini probe.

Usage: ``python claude_trace_probe.py <scratch dir>``. Prints one JSON object on its last line, with ``key_seen``:
whether the canary key turned up in the record, the metered rows, or the files under the scratch folder (the trace
store). Log records are not searched here.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

SCRATCH = Path(sys.argv[1])
KEY = "sk-ant-api03-TRACE-PROBE-CANARY-NOT-A-KEY-3d81"
MODEL = "claude-haiku-5-5"
for name in list(os.environ):
    if name.upper().startswith(("ANTHROPIC", "CLAUDE_")):
        del os.environ[name]
os.environ.update(
    {
        "CHAT_PROVIDER": "claude",
        "CLAUDE_CHAT_API_KEY": KEY,
        "CLAUDE_DEFAULT_MODEL": MODEL,
        "LIBRARIAN_MODEL": MODEL,
        "ANALYST_MODEL": MODEL,
        "CRITIC_MODEL": MODEL,
        "CLAUDE_EXPLORER_MODEL": MODEL,
    }
)

# Tracing first, before anything can import ADK (the runner's own rule).
from agentic_librarian.evals import helper_calls, runner, suite  # noqa: E402
from agentic_librarian.evals.tracing import configure_tracing  # noqa: E402

configure_tracing(f"sqlite:///{(SCRATCH / 'mlflow.db').as_posix()}", "claude-probe")

import anthropic  # noqa: E402
import httpx2  # noqa: E402

from agentic_librarian.agents import claude_client, claude_helper, style_tags  # noqa: E402
from agentic_librarian.chat import transcript  # noqa: E402
from agentic_librarian.core import usage  # noqa: E402
from agentic_librarian.evals.cases import Case  # noqa: E402
from agentic_librarian.evals.config import EvalConfig, ModelPrice, Prices  # noqa: E402
from agentic_librarian.evals.records import CaseRecord, ReaderState  # noqa: E402
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY  # noqa: E402
from test.unit import claude_wire as cw  # noqa: E402

claude_client._PAUSE_SECONDS = 0.0
claude_helper._PAUSE_SECONDS = 0.0
wire = cw.ClaudeWire()
wire.scripts["Librarian"] = [
    cw.message(cw.tool_use_block("toolu_1", "Critic", {"request": "rank these"}), usage=cw.usage(1000, 10)),
    cw.message(cw.text_block("the Librarian answers"), usage=cw.usage(1200, 12)),
]
wire.scripts["Critic"] = [cw.message(cw.text_block("1. Vault"), usage=cw.usage(300, 30))]
transport = httpx2.MockTransport(wire.handle)
anthropic.DefaultAsyncHttpxClient = lambda **_kw: httpx2.AsyncClient(transport=transport, trust_env=False)
anthropic.DefaultHttpxClient = lambda **_kw: httpx2.Client(transport=transport, trust_env=False)
style_tags.load_from_database = lambda: SEED_VOCABULARY

EMPTY: frozenset[str] = frozenset()
CONVERSATION = uuid4()
metered: list[tuple[str, str, str, int, int]] = []


@contextmanager
def fake_session() -> Iterator[str]:
    yield "session"


class FakeUsageSession:
    def add(self, row: Any) -> None:
        self.row = row
        metered.append((row.vendor, row.key_source, row.model, row.input_tokens, row.output_tokens))

    def flush(self) -> None:
        from sqlalchemy import inspect

        from agentic_librarian.db.models import Usage

        inspect(Usage).dispatch.after_insert(inspect(Usage), None, inspect(self.row))


class FakeUsageManager:
    @contextmanager
    def get_session(self) -> Iterator[FakeUsageSession]:
        yield FakeUsageSession()


runner._session = fake_session
runner.clone_reader = lambda session, template_user_id, *, shift_days, label: uuid4()
runner.reader_state = lambda session, user_id, *, today: ReaderState(EMPTY, EMPTY, EMPTY, EMPTY, EMPTY, EMPTY)
runner.picks_for_turn = lambda session, user_id, turn_id: ()
transcript.get_or_create_active_conversation = lambda: transcript.TurnContext(conversation_id=CONVERSATION, history=[])
transcript.thread_note = lambda conversation_id, today: ""
transcript.thread_items = lambda conversation_id: []
transcript.append_message = lambda *args, **kwargs: None
transcript.turn_recommendations = lambda turn_id: []
usage.db_manager = FakeUsageManager()
runner._profile_tropes = lambda user_id: ("War",)

case = Case.model_validate({"id": "probe", "reader": "cosy", "steps": [{"say": "hello", "expect": {"move": "answer"}}]})
probe_config = EvalConfig(
    name="claude-probe", models=dict.fromkeys(("librarian", "analyst", "critic", "explorer"), MODEL), max_usd=1.0
)
price = ModelPrice(
    input_per_million_usd=1.0,
    output_per_million_usd=1.0,
    cached_input_per_million_usd=0.1,
    cache_write_per_million_usd=1.25,
    source="probe",
    read_on=date.today(),
)
probe_prices = Prices(
    models={MODEL: price}, search_per_1000_usd=1.0, search_source="probe", search_read_on=date.today()
)
predict_fn, records = suite._predict_fn(
    {"probe": case},
    {"cosy": UUID(int=1)},
    0,
    date.today(),
    suite._RunControl(budget_usd=1e9),
    probe_config,
    probe_prices,
)
with helper_calls.recording_helper_calls():
    record = CaseRecord.from_dict(predict_fn("probe"))

stored = b"".join(path.read_bytes() for path in SCRATCH.rglob("*") if path.is_file())
out = {
    "record": record.to_dict(),
    "metered": metered,
    "sent": [s.agent for s in wire.sent],
    # The control: the key was on the wire, so a search for it below would find it where it leaked.
    "key_on_wire": bool(wire.sent) and all(s.headers["authorization"] == f"Bearer {KEY}" for s in wire.sent),
}
text = json.dumps(out, default=str)
out["key_seen"] = KEY in text or KEY.encode() in stored
print(json.dumps(out, default=str))
