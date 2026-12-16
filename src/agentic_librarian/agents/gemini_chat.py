"""The Gemini chat backend: today's ADK path, unchanged, behind the chat backend contract.

Gemini's models stay environment-driven: they are read when the agent mesh is built, not
here. Nothing wraps ADK, so this backend raises what ADK raises today.
"""

from __future__ import annotations

from collections.abc import Callable

from google.adk.runners import Runner

from agentic_librarian.agents import runtime
from agentic_librarian.agents.runtime import LibrarianConversation
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, TurnRequest


class GeminiChatBackend:
    """Opens a Librarian conversation on the ADK agent mesh, on the app's Gemini key."""

    name = "gemini"

    def __init__(self, *, build_runner: Callable[[], Runner] | None = None) -> None:
        """Creates the backend.

        Args:
            build_runner: Builds the ADK runner; defaults to ``runtime.build_runner``.
        """
        self._build_runner = build_runner

    async def open(self, request: TurnRequest) -> LibrarianConversation:
        """Opens a conversation for the request.

        Args:
            request: The turn to open; its route must be ``GEMINI_APP_ROUTE``.

        Returns:
            The open conversation.

        Raises:
            ValueError: If the route is not ``GEMINI_APP_ROUTE``.
        """
        if request.route != GEMINI_APP_ROUTE:
            raise ValueError(f"the gemini backend cannot serve route {request.route!r}")
        # Looked up on the module at call time because the golden tests and the eval patch these names.
        runner = (self._build_runner or runtime.build_runner)()
        return await runtime.astart_conversation(
            user_id=request.user_id,
            runner=runner,
            session_id=request.session_id,
            history=request.history,
            on_event=request.on_event,
        )
