"""Where the eval keeps each conversation's newest Interactions API id (GH #193, decision 2).

With ``CHAT_INTERACTIONS_API`` set to ``on`` the Librarian's model calls go through Gemini's
Interactions API, which can continue a conversation from an interaction Google stores. A
turn opens a fresh ADK session, so the id of the previous turn's last Librarian interaction
has to be kept between turns: here, in this process's memory only. Nothing is written to
the database and the web chat never uses this; turning the switch on for real readers is a
separate decision, which is why the variable is ignored unless the process also called
``allow_interactions_api`` (the eval's opener does).

Only the standard library is imported, like ``chat/backend.py``, so the evaluation harness
can use the store without loading ADK or the agents.
"""

from __future__ import annotations

import threading
from typing import Protocol, runtime_checkable

INTERACTIONS_API_SETTING = "CHAT_INTERACTIONS_API"

# The setting alone must not be enough: on the Interactions API Google keeps what is sent
# (ADK sends no `store` field and cannot set one), and the agent mesh is shared with the web
# chat. So the variable is honoured only in a process that allowed it in code (the eval).
_allowed = threading.Event()


def allow_interactions_api() -> None:
    """Lets this process honour ``CHAT_INTERACTIONS_API``. Called by the eval only."""
    _allowed.set()


def interactions_api_allowed() -> bool:
    """Whether this process may honour ``CHAT_INTERACTIONS_API``; False unless allowed in code."""
    return _allowed.is_set()


def forbid_interactions_api() -> None:
    """Withdraws the permission; for tests, which share one process."""
    _allowed.clear()


@runtime_checkable
class InteractionStore(Protocol):
    """The newest Librarian interaction id of each conversation."""

    def get(self, conversation_id: str) -> str | None:
        """Returns the conversation's newest interaction id, or None when it has none."""
        ...

    def put(self, conversation_id: str, interaction_id: str) -> None:
        """Records the conversation's newest interaction id, replacing any earlier one."""
        ...


class InMemoryInteractionStore:
    """An ``InteractionStore`` held in this process's memory, safe to share between threads.

    Eval cases run on worker threads, each conversation on one thread at a time; the lock
    keeps the dictionary consistent when several cases write at once.
    """

    def __init__(self) -> None:
        """Creates an empty store."""
        self._ids: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, conversation_id: str) -> str | None:
        """Returns the conversation's newest interaction id, or None when it has none.

        Args:
            conversation_id: The conversation.

        Returns:
            The id, or None.
        """
        with self._lock:
            return self._ids.get(conversation_id)

    def put(self, conversation_id: str, interaction_id: str) -> None:
        """Records the conversation's newest interaction id, replacing any earlier one.

        Args:
            conversation_id: The conversation.
            interaction_id: The interaction to continue from on its next turn.
        """
        with self._lock:
            self._ids[conversation_id] = interaction_id


_STORE = InMemoryInteractionStore()


def interaction_store() -> InteractionStore:
    """Returns this process's one store.

    Returns:
        The store every eval turn in this process shares.
    """
    return _STORE
