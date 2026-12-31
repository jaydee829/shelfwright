"""Runtime for the recommendation agent mesh: host the Librarian in an ADK Runner
and expose a multi-turn conversation API (ADR-035 Spec 1, ADR-036)."""

import asyncio
import logging
import os
import uuid

from google.adk.events import Event
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from agentic_librarian.agents import genre_list, style_tags
from agentic_librarian.agents.backends import get_backend
from agentic_librarian.agents.metering import metered_runner, metering_conversation
from agentic_librarian.agents.services import create_agent_mesh
from agentic_librarian.core.api_keys import GEMINI_KEY_ENV, gemini_api_key

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

APP_NAME = "agentic_librarian"

logger = logging.getLogger(__name__)

_warned_key_mismatch = False


def _ensure_adk_credentials() -> None:
    """Make sure ADK's Gemini model finds a key. ADK builds its genai client from the
    environment, and google-genai reads GOOGLE_API_KEY, then GEMINI_API_KEY (warning on every
    client when both are set). So GEMINI_API_KEY is left to google-genai, and GOOGLE_API_KEY is
    filled from the pre-split GOOGLE_SEARCH_API_KEY only when neither is set (GH #193)."""
    global _warned_key_mismatch
    google_key = os.environ.get("GOOGLE_API_KEY")
    gemini_key = os.environ.get(GEMINI_KEY_ENV)
    if google_key and gemini_key and google_key != gemini_key and not _warned_key_mismatch:
        _warned_key_mismatch = True
        logger.warning("GOOGLE_API_KEY and GEMINI_API_KEY hold different keys; google-genai and ADK use GOOGLE_API_KEY")
    if google_key or gemini_key:
        return
    fallback = gemini_api_key()
    if fallback:
        os.environ["GOOGLE_API_KEY"] = fallback


def build_runner() -> Runner:
    """Build a Runner hosting the Librarian (root of the agent mesh)."""
    _ensure_adk_credentials()
    mesh = create_agent_mesh()
    return metered_runner(mesh["librarian"], APP_NAME, InMemorySessionService())


# The reply when the Librarian's final answer has no text.
NO_RESPONSE = "(no response)"


class LibrarianConversation:
    """A multi-turn conversation with the Librarian. Reusing one session across
    sends is what gives the agent conversational memory (ADR-036)."""

    def __init__(self, runner: Runner, user_id: str, session_id: str, on_event=None, run_config=None):
        self._runner = runner
        # A RunConfig for every send (the Claude web route's model-call ceiling, GH #190 slice 7); None, as the Gemini
        # path has always run, sends none and ADK takes its default.
        self._run_config = run_config
        self.user_id = user_id
        self.session_id = session_id
        try:
            self.conversation_id = uuid.UUID(session_id)  # session ids are uuid4().hex
        except (ValueError, AttributeError):
            # A manufactured id would look joinable but join to nothing — NULL is the
            # honest encoding for "unknown" (T8 review). Production always passes hex
            # ids (astart_conversation); this is reachable only by hand-built callers.
            logger.warning("session_id %r is not a UUID; usage rows will have NULL conversation_id", session_id)
            self.conversation_id = None
        # Optional visibility hook (ADR-045): on_event(kind, detail) for ("tool", name) /
        # ("agent", author). Duck-typed event introspection so unit-test fakes keep working.
        self.on_event = on_event

    async def asend(self, message: str) -> str:
        content = types.Content(role="user", parts=[types.Part(text=message)])
        final = ""
        last_author = None
        # Usage is metered by the runner's UsageMeteringPlugin (agents/metering), which also
        # sees the sub-agents' calls inside their AgentTool runners; this loop must not meter.
        with metering_conversation(self.conversation_id):
            config = {} if self._run_config is None else {"run_config": self._run_config}
            async for event in self._runner.run_async(
                user_id=self.user_id, session_id=self.session_id, new_message=content, **config
            ):
                if self.on_event:
                    author = getattr(event, "author", None)
                    if author and author != last_author:
                        self.on_event("agent", author)
                        last_author = author
                    get_calls = getattr(event, "get_function_calls", None)
                    for fc in (get_calls() if callable(get_calls) else []) or []:
                        name = getattr(fc, "name", None)
                        if name:
                            self.on_event("tool", name)
                if event.is_final_response() and event.content and event.content.parts:
                    # A thought part is the model's thinking (Claude's thinking blocks; Gemini's only with
                    # include_thoughts, which nothing sets): never the reader's reply (GH #190).
                    parts_text = [p.text for p in event.content.parts if p.text and not p.thought]
                    if parts_text:
                        final = "".join(parts_text)
        return final or NO_RESPONSE

    def send(self, message: str) -> str:
        return asyncio.run(self.asend(message))

    def close(self) -> None:
        """No session resources to release (InMemorySessionService); exists for
        BackendConversation conformance (ADR-045)."""


async def astart_conversation(
    user_id: str = "local",
    runner: Runner | None = None,
    on_event=None,
    session_id: str | None = None,
    history: list[dict] | None = None,
    *,
    previous_interaction_id: str | None = None,
    run_config=None,
) -> LibrarianConversation:
    """Open a conversation. `session_id` lets the caller pin the ADK session id to a
    stored conversation id (so usage rows line up). `history` (oldest first, each
    {'role': 'user'|'assistant', 'content': str}) is seeded into the session as events
    so the mesh has prior context WITHOUT re-running earlier turns (Lift 2).

    `previous_interaction_id` (evaluation only, with CHAT_INTERACTIONS_API on; GH #193) is put
    on the last seeded Librarian reply. ADK 2.14.1 continues an Interactions API conversation
    from the newest session event authored by the agent that carries an interaction id
    (flows/llm_flows/context/_interactions.py; read in ADK's source, not run against the API),
    and then sends only the current turn instead of the seeded history. With no seeded reply
    to carry it, the id is dropped and the whole history is sent as without it."""
    if runner is None:
        # GH #220: load the approved style tags off the loop before the sync mesh build reads them;
        # with genre search on, the genre list too (GH #334). Together, so one bound covers both.
        await asyncio.gather(style_tags.awarm(), genre_list.awarm())
        runner = build_runner()
    session_id = session_id or uuid.uuid4().hex
    session = await runner.session_service.create_session(app_name=APP_NAME, user_id=user_id, session_id=session_id)
    turns = history or []
    chained_reply = None
    if previous_interaction_id is not None:
        chained_reply = max((i for i, turn in enumerate(turns) if turn["role"] != "user"), default=None)
        if chained_reply is None:
            logger.warning("no earlier Librarian reply to carry the previous interaction id; sending the full history")
    # ADK compares an event's author with the running agent's name exactly, and hands any
    # other author's reply to the model as a quoted block from "another agent" inside a user
    # message. So the earlier replies carry the root agent's own name, read from the runner
    # so the two cannot drift apart (GH #271).
    for index, turn in enumerate(turns):
        role = "user" if turn["role"] == "user" else "model"
        author = "user" if turn["role"] == "user" else runner.agent.name
        content = types.Content(role=role, parts=[types.Part(text=turn["content"])])
        chain = {"interaction_id": previous_interaction_id} if index == chained_reply else {}
        await runner.session_service.append_event(session, Event(author=author, content=content, **chain))
    return LibrarianConversation(runner, user_id, session_id, on_event=on_event, run_config=run_config)


def start_conversation(
    user_id: str = "local",
    runner: Runner | None = None,
    on_event=None,
    session_id: str | None = None,
    history: list[dict] | None = None,
) -> LibrarianConversation:
    return asyncio.run(
        astart_conversation(user_id=user_id, runner=runner, on_event=on_event, session_id=session_id, history=history)
    )


def run_recommendation(prompt: str, user_id: str = "local") -> str:
    """One-shot recommendation via the configured backend (AGENT_BACKEND)."""
    return get_backend().run_recommendation(prompt, user_id)
