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

    def __init__(
        self, *, build_runner: Callable[[], Runner] | None = None, previous_interaction_id: str | None = None
    ) -> None:
        """Creates the backend.

        Args:
            build_runner: Builds the ADK runner. Omitted (the web chat),
                ``runtime.astart_conversation`` warms the style tags and builds the runner
                itself. A caller that passes one (the eval) owns the style-tag load: the
                warm-up does not run.
            previous_interaction_id: The Interactions API interaction the Librarian continues
                from (evaluation only, with ``CHAT_INTERACTIONS_API`` on; GH #193). It is
                Gemini's, so it is this backend's argument, never a ``TurnRequest`` field. The
                web chat never passes it.
        """
        self._build_runner = build_runner
        self._previous_interaction_id = previous_interaction_id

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
        # Without a runner, astart_conversation awaits style_tags.awarm() (GH #220) and
        # genre_list.awarm() (GH #334) before it builds one; building it here would skip both, and
        # readers' Analyst would fall back to the seed tags and genres.
        # runtime.astart_conversation is looked up at call time: tests patch it.
        runner = self._build_runner() if self._build_runner is not None else None
        # Passed only when set, so the web chat's call stays exactly what it was.
        chain = (
            {} if self._previous_interaction_id is None else {"previous_interaction_id": self._previous_interaction_id}
        )
        return await runtime.astart_conversation(
            user_id=request.user_id,
            runner=runner,
            session_id=request.session_id,
            history=request.history,
            on_event=request.on_event,
            **chain,
        )
