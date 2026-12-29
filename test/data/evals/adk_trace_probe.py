"""Run one eval message step through the real tracing setup and the real ADK mesh, with fake models.

Run in its own process by ``test_evals_runner.py`` (tracing setup is process-wide and cannot be
undone). Everything between ``run_case`` and the model is real: ``configure_tracing``, the default
opener (``runtime.build_runner`` with usage metering, ``attach_model_facts``), ADK's runner and
AgentTool, its spans, and ``records.calls_from_trace`` over the open ``case`` trace. What is fake:
every agent's model (``services._gemini`` returns ``FakeLlm``; no network), and the database
layer (the reader copy, reader state, picks, the transcript and the usage rows).

Not covered here: the real Gemini model class (request/response conversion, real usage and
grounding metadata, so the Explorer's search count); the Explorer is never called, so
``record_model_facts`` placed before the Explorer's own callback is shown under a real ADK run
only by the callback-pipeline unit test; the Analyst's output-schema path; a failing model
call; a turn-span count that does not match the message steps against real ADK spans; the
shape of real tool arguments and results on an open trace; parallel cases; and
``mlflow.genai.evaluate`` around ``predict_fn``.

With ``CHAT_IDEAS=on`` in its environment the Librarian looks for books instead: the real ``find_books``
over the made-up world of ``test/unit/find_books_harness.py``, whose helpers go down to Google's library
with a fake connection. Then it covers what no other test does: that the calls behind the tool, and the
record the search leaves, are found under the tool's own span of a trace that is still open.

Phase timings (seconds) are printed in the JSON under ``timings``.

Usage: ``python adk_trace_probe.py <scratch dir>``. Prints one JSON object on its last line.
"""

from __future__ import annotations

import time

STARTED = time.perf_counter()

import json  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
from collections.abc import AsyncGenerator, Iterator  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from datetime import date  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402
from uuid import UUID, uuid4  # noqa: E402

SCRATCH = Path(sys.argv[1])
IDEAS = os.environ.get("CHAT_IDEAS") == "on"
MODELS = {
    "LIBRARIAN_MODEL": "fake-librarian",
    "ANALYST_MODEL": "fake-analyst",
    "CRITIC_MODEL": "fake-critic",
    "GROUNDING_MODEL": "fake-explorer",
}
# Per model: (input tokens, output tokens) of each response.
TOKENS = {"fake-librarian": (1000, 10), "fake-critic": (300, 30)}

timings: dict[str, float] = {}


def lap(name: str, since: float) -> float:
    now = time.perf_counter()
    timings[name] = round(now - since, 2)
    return now


# Tracing first, before anything can import ADK (the runner's own rule).
from agentic_librarian.evals import helper_calls, runner, suite  # noqa: E402
from agentic_librarian.evals.tracing import configure_tracing  # noqa: E402

mark = lap("import_evals", STARTED)
configure_tracing(f"sqlite:///{(SCRATCH / 'mlflow.db').as_posix()}", "adk-probe")
mark = lap("configure_tracing", mark)
os.environ.update(MODELS)

from google.adk.models.base_llm import BaseLlm  # noqa: E402
from google.adk.models.llm_request import LlmRequest  # noqa: E402
from google.adk.models.llm_response import LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402

from agentic_librarian.agents import services  # noqa: E402
from agentic_librarian.chat import transcript  # noqa: E402
from agentic_librarian.core import usage  # noqa: E402
from agentic_librarian.evals.cases import Case  # noqa: E402
from agentic_librarian.evals.config import EvalConfig, ModelPrice, Prices  # noqa: E402
from agentic_librarian.evals.records import CaseRecord, ReaderState  # noqa: E402

mark = lap("import_adk_and_app", mark)

built: list[str] = []
calls: list[str] = []


class FakeLlm(BaseLlm):
    """The Librarian asks the Critic once, or looks for books, then answers; every other agent answers in text."""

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
            name, args = ("Critic", {"request": "rank these"})
            if IDEAS:
                name, args = ("find_books", {"request": "Something tense.", "avoid": ["romance"]})
            part = types.Part(function_call=types.FunctionCall(name=name, args=args))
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


real_create_agent_mesh = services.create_agent_mesh


def timed_create_agent_mesh() -> dict:
    started = time.perf_counter()
    mesh = real_create_agent_mesh()
    timings["mesh_build"] = round(timings.get("mesh_build", 0.0) + time.perf_counter() - started, 2)
    return mesh


services.create_agent_mesh = timed_create_agent_mesh
# runtime imported the name before the patch; point it at the timed one too.
from agentic_librarian.agents import runtime  # noqa: E402

runtime.create_agent_mesh = timed_create_agent_mesh

# The eval opener loads the run database's style tags itself (style_tags.load_strict) and raises
# when it cannot; this probe has no database, so it answers with the seed.
from agentic_librarian.agents import style_tags  # noqa: E402
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY  # noqa: E402

style_tags.load_from_database = lambda: SEED_VOCABULARY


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
        self.row = row
        metered.append((row.model, row.input_tokens, row.output_tokens))

    def flush(self) -> None:
        # What a flush tells the database layer's listeners (evals/helper_calls.py).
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
transcript.thread_items = lambda conversation_id: []  # read in its place with CHAT_IDEAS or CHAT_AGENT_BRIEF on
transcript.append_message = lambda *args, **kwargs: None
transcript.turn_recommendations = lambda turn_id: []
usage.db_manager = FakeUsageManager()
runner._profile_tropes = lambda user_id: ("War",)

if IDEAS:
    import httpx  # noqa: E402
    import pytest  # noqa: E402
    from google import genai  # noqa: E402

    from agentic_librarian.agents import gemini_helper, helpers  # noqa: E402
    from agentic_librarian.ideas import names as catalog_names  # noqa: E402
    from test.unit.find_books_harness import SOURCE, THREE, FindBooks, World, vault, web_book  # noqa: E402
    from test.unit.ideas_harness import READER, Library  # noqa: E402

    def google(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        web = "tools" in body
        siege = web and "siege story" in body["contents"][0]["parts"][0]["text"]
        found = json.dumps({"books": [web_book("Walls").model_dump()] if siege else []})
        given, written = (2000, 300) if web else (8500, 600)
        text = found if web else THREE.model_dump_json()
        answer = {"content": {"parts": [{"text": text}], "role": "model"}, "finishReason": "STOP"}
        tokens = {"promptTokenCount": given, "candidatesTokenCount": written}
        model = "gemini-3.5-flash-lite"
        return httpx.Response(200, json={"candidates": [answer], "usageMetadata": tokens, "modelVersion": model})

    connection = httpx.Client(transport=httpx.MockTransport(google))
    client = genai.Client(api_key="not-a-key", http_options=types.HttpOptions(httpx_client=connection))
    world = World(
        Library([vault(genres=("Thriller",))]),
        THREE,
        web={"siege story": [web_book("Walls")]},
        sources={"Walls": SOURCE},
    )
    FindBooks(pytest.MonkeyPatch()).install(world)
    helpers._registered = lambda provider: gemini_helper.run
    gemini_helper._client = lambda: client
    catalog_names.load_from_database = world.library.names
    runner.clone_reader = lambda session, template_user_id, *, shift_days, label: READER

# --- one case, as run_suite runs it -------------------------------------------------------------

case = Case.model_validate({"id": "probe", "reader": "cosy", "steps": [{"say": "hello", "expect": {"move": "answer"}}]})
probe_config = EvalConfig(
    name="probe", models=dict.fromkeys(("librarian", "analyst", "critic", "explorer"), "m"), max_usd=1.0
)
probe_price = ModelPrice(input_per_million_usd=1.0, output_per_million_usd=1.0, source="probe", read_on=date.today())
probe_prices = Prices(
    models={"m": probe_price}, search_per_1000_usd=1.0, search_source="probe", search_read_on=date.today()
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
mark = time.perf_counter()
with helper_calls.recording_helper_calls():
    record = CaseRecord.from_dict(predict_fn("probe"))
mark = lap("case_including_mesh_build", mark)
timings["total_in_process"] = round(time.perf_counter() - STARTED, 2)
print(json.dumps({"record": record.to_dict(), "built": built, "calls": calls, "metered": metered, "timings": timings}))
