"""ADK/Gemini recommendation backend — wraps the existing SequentialAgent pipeline."""

from __future__ import annotations

import asyncio
import uuid
from uuid import UUID

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from agentic_librarian.agents import genre_list, style_tags
from agentic_librarian.agents.metering import metered_runner, metering_conversation
from agentic_librarian.agents.pipeline import create_recommendation_pipeline
from agentic_librarian.agents.runtime import APP_NAME, _ensure_adk_credentials
from agentic_librarian.agents.runtime import start_conversation as _runtime_start_conversation
from agentic_librarian.chat import brief


class ADKBackend:
    name = "adk"

    def build_runner(self) -> Runner:
        _ensure_adk_credentials()
        return metered_runner(create_recommendation_pipeline(), APP_NAME, InMemorySessionService())

    async def arun(self, prompt: str, user_id: str = "local") -> str:
        # GH #220, #334: the pipeline's Analyst is told the database's style tags, and its genres
        # when genre search is on.
        await asyncio.gather(style_tags.awarm(), genre_list.awarm())
        runner = self.build_runner()
        session_id = uuid.uuid4().hex
        await runner.session_service.create_session(app_name=APP_NAME, user_id=user_id, session_id=session_id)
        # One session for the whole pipeline: today's date, which the Explorer needs, reaches all three.
        content = types.Content(role="user", parts=[types.Part(text=brief.with_facts(brief.EXPLORER, prompt))])
        # The runner's UsageMeteringPlugin writes one row per model call; the rows keep the
        # session id as their conversation id, as this pipeline always has.
        with metering_conversation(UUID(session_id)):
            async for _event in runner.run_async(user_id=user_id, session_id=session_id, new_message=content):
                pass
        session = await runner.session_service.get_session(app_name=APP_NAME, user_id=user_id, session_id=session_id)
        return session.state.get("recommendation") or "(no recommendation)"

    def run_recommendation(self, prompt: str, user_id: str = "local") -> str:
        return asyncio.run(self.arun(prompt, user_id))

    def start_conversation(self, user_id: str = "local", on_event=None, runner=None):
        """Multi-turn conversational Librarian (the mesh dispatcher, ADR-036/ADR-045).
        `runner` is injectable for tests; default builds the mesh runner."""
        return _runtime_start_conversation(user_id=user_id, runner=runner, on_event=on_event)
