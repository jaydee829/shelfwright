"""Run one eval message step through the real tracing setup and the real ADK mesh, with fake models.

Run in its own process by ``test_evals_runner.py`` (tracing setup is process-wide and cannot be
undone). Everything between ``run_case`` and the model is real: ``configure_tracing``, the default
opener (``runtime.build_runner`` with usage metering, ``attach_model_facts``), ADK's runner and
AgentTool, its spans, and ``records.calls_from_trace`` over the open ``case`` trace. What is fake:
every agent's model (``services._gemini`` returns ``FakeLlm``; no network), and the database
layer (the reader copy, reader state, picks, the transcript and the usage rows).

Usage: ``python adk_trace_probe.py <scratch dir>``. Prints one JSON object on its last line.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

SCRATCH = Path(sys.argv[1])
MODELS = {
    "LIBRARIAN_MODEL": "fake-librarian",
    "ANALYST_MODEL": "fake-analyst",
    "CRITIC_MODEL": "fake-critic",
    "GROUNDING_MODEL": "fake-explorer",
}
# Per model: (input tokens, output tokens) of each response.
TOKENS = {"fake-librarian": (1000, 10), "fake-critic": (300, 30)}

# Tracing first, before anything can import ADK (the runner's own rule).
from agentic_librarian.evals import runner, suite  # noqa: E402
from agentic_librarian.evals.tracing import configure_tracing  # noqa: E402

configure_tracing(f"sqlite:///{(SCRATCH / 'mlflow.db').as_posix()}", "adk-probe")
os.environ.update(MODELS)

from google.adk.models.base_llm import BaseLlm  # noqa: E402
from google.adk.models.llm_request import LlmRequest  # noqa: E402
from google.adk.models.llm_response import LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402

from agentic_librarian.agents import services  # noqa: E402
from agentic_librarian.chat import transcript  # noqa: E402
from agentic_librarian.core import usage  # noqa: E402
from agentic_librarian.evals.cases import Case  # noqa: E402
from agentic_librarian.evals.records import CaseRecord, ReaderState  # noqa: E402

built: list[str] = []
calls: list[str] = []


class FakeLlm(BaseLlm):
    """The Librarian asks the Critic once, then answers; every other agent answers in text."""

    @property
    def capabilities(self) -> Any:
        from google.adk.models._capabilities import LlmCapabilities

        return LlmCapabilities(output_schema_and_tools=True)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse]:
        calls.append(self.model)
        answered = any(p.function_response for c in llm_request.contents or [] for p in c.parts or [])
        if self.model == "fake-librarian" and not answered:
            part = types.Part(function_call=types.FunctionCall(name="Critic", args={"request": "rank these"}))
        else:
            part = types.Part(text=f"{self.model} answers")
        input_tokens, output_tokens = TOKENS.get(self.model, (1, 1))
        yield LlmResponse(
            content=types.Content(role="model", parts=[part]),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=input_tokens, candidates_token_count=output_tokens
            ),
            model_version=f"{self.model}-001",
        )


def fake_gemini(model_name: str) -> FakeLlm:
    built.append(model_name)
    return FakeLlm(model=model_name)


services._gemini = fake_gemini

# --- the database layer -------------------------------------------------------------------------

EMPTY: frozenset[str] = frozenset()
CONVERSATION = uuid4()
metered: list[tuple[str, int, int]] = []


@contextmanager
def fake_session() -> Iterator[str]:
    yield "session"


class FakeUsageSession:
    def add(self, row: Any) -> None:
        metered.append((row.model, row.input_tokens, row.output_tokens))

    def flush(self) -> None:
        pass


class FakeUsageManager:
    @contextmanager
    def get_session(self) -> Iterator[FakeUsageSession]:
        yield FakeUsageSession()


runner._session = fake_session
runner.clone_reader = lambda session, template_user_id, *, shift_days, label: uuid4()
runner.reader_state = lambda session, user_id, *, today: ReaderState(EMPTY, EMPTY, EMPTY, EMPTY, EMPTY, EMPTY)
runner.picks_for_turn = lambda session, user_id, turn_id: ()
transcript.get_or_create_active_conversation = lambda: transcript.TurnContext(conversation_id=CONVERSATION, history=[])
transcript.thread_note = lambda conversation_id: ""
transcript.append_message = lambda *args, **kwargs: None
transcript.turn_recommendations = lambda turn_id: []
usage.db_manager = FakeUsageManager()

# --- one case, as run_suite runs it -------------------------------------------------------------

case = Case.model_validate({"id": "probe", "reader": "cosy", "steps": [{"say": "hello", "expect": {"move": "answer"}}]})
predict_fn, records = suite._predict_fn({"probe": case}, {"cosy": UUID(int=1)}, 0, date.today())
record = CaseRecord.from_dict(predict_fn("probe"))
print(json.dumps({"record": record.to_dict(), "built": built, "calls": calls, "metered": metered}))
