"""The per-conversation store of Interactions API ids the eval chains the Librarian with."""

from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from agentic_librarian.chat.interactions import (
    INTERACTIONS_API_SETTING,
    InMemoryInteractionStore,
    InteractionStore,
    interaction_store,
)


def test_store_round_trip_and_threads() -> None:
    store = InMemoryInteractionStore()
    assert isinstance(store, InteractionStore)
    assert store.get("conv-a") is None

    store.put("conv-a", "int-1")
    store.put("conv-a", "int-2")
    assert store.get("conv-a") == "int-2"

    def chain(conversation: int) -> list[str | None]:
        seen = []
        for turn in range(200):
            store.put(f"c{conversation}", f"c{conversation}-t{turn}")
            seen.append(store.get(f"c{conversation}"))
        return seen

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(chain, range(8)))
    for conversation, seen in enumerate(results):
        assert seen == [f"c{conversation}-t{turn}" for turn in range(200)]
        assert store.get(f"c{conversation}") == f"c{conversation}-t199"


def test_two_conversations_never_see_each_others_ids() -> None:
    store = InMemoryInteractionStore()
    store.put("case-1-repeat-1", "int-a")
    assert store.get("case-1-repeat-2") is None
    store.put("case-1-repeat-2", "int-b")
    assert (store.get("case-1-repeat-1"), store.get("case-1-repeat-2")) == ("int-a", "int-b")


def test_the_process_has_one_store() -> None:
    assert interaction_store() is interaction_store()
    assert isinstance(interaction_store(), InMemoryInteractionStore)


def test_the_setting_is_the_one_the_eval_knows() -> None:
    from agentic_librarian.evals.constants import AMBIENT_SETTINGS

    assert INTERACTIONS_API_SETTING == "CHAT_INTERACTIONS_API"
    assert INTERACTIONS_API_SETTING in AMBIENT_SETTINGS


def test_importing_the_store_loads_no_adk_and_no_agents() -> None:
    code = (
        "import sys\n"
        "import agentic_librarian.chat.interactions\n"
        "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents')))\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_permission_is_off_until_given_in_code_and_can_be_withdrawn() -> None:
    from agentic_librarian.chat import interactions

    interactions.forbid_interactions_api()
    try:
        assert interactions.interactions_api_allowed() is False
        interactions.allow_interactions_api()
        assert interactions.interactions_api_allowed() is True
    finally:
        interactions.forbid_interactions_api()
    assert interactions.interactions_api_allowed() is False


def test_a_fresh_process_has_no_permission() -> None:
    code = (
        "import sys\n"
        "from agentic_librarian.chat.interactions import interactions_api_allowed\n"
        "sys.exit(1 if interactions_api_allowed() else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_isolation_a_test_that_grants_the_permission() -> None:
    from agentic_librarian.chat import interactions

    interactions.allow_interactions_api()
    assert interactions.interactions_api_allowed() is True


def test_isolation_the_next_test_starts_without_it() -> None:
    """Collected after the test above: without conftest's autouse withdrawal it would see the
    permission that test left granted."""
    from agentic_librarian.chat import interactions

    assert interactions.interactions_api_allowed() is False
