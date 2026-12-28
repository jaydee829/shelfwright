"""Lift 2 Stage 4: startup consolidates the four lazy DatabaseManager pools into one
shared, lifespan-injected manager (INF-030 companion / Stage 1 review note)."""

import pytest
from fastapi.testclient import TestClient

from agentic_librarian.api import analysis as analysis_mod
from agentic_librarian.api import auth as auth_mod
from agentic_librarian.api import main as main_mod
from agentic_librarian.api import to_read as to_read_mod
from agentic_librarian.chat import transcript as transcript_mod
from agentic_librarian.core import budgets as budgets_mod
from agentic_librarian.core import usage as usage_mod


@pytest.fixture()
def _restore_db_managers():
    """lifespan mutates module globals; snapshot + restore so test order can't leak."""
    saved = (
        main_mod.db_manager,
        auth_mod.db_manager,
        transcript_mod.db_manager,
        usage_mod.db_manager,
        analysis_mod.db_manager,
        budgets_mod.db_manager,
        to_read_mod.db_manager,
    )
    yield
    (
        main_mod.db_manager,
        auth_mod.db_manager,
        transcript_mod.db_manager,
        usage_mod.db_manager,
        analysis_mod.db_manager,
        budgets_mod.db_manager,
        to_read_mod.db_manager,
    ) = saved


def test_startup_consolidates_api_pools(_restore_db_managers):
    # Entering the TestClient context runs the lifespan startup. DatabaseManager() is
    # lazy (no connection until first get_session), so this is offline-safe.
    with TestClient(main_mod.app):
        shared = main_mod.app.state.db_manager
        assert main_mod.db_manager is shared
        assert auth_mod.db_manager is shared
        assert transcript_mod.db_manager is shared
        assert usage_mod.db_manager is shared
        assert analysis_mod.db_manager is shared
        assert budgets_mod.db_manager is shared
        assert to_read_mod.db_manager is shared


def test_startup_starts_loading_the_style_tags_from_the_shared_database(_restore_db_managers, monkeypatch):
    """GH #220 review: the first chat turn should usually find the approved tags cached."""
    from agentic_librarian.agents import style_tags
    from agentic_librarian.mcp import server

    monkeypatch.setattr(server, "db_manager", server.db_manager)  # restored after the lifespan swaps it
    primed_against: list[object] = []
    monkeypatch.setattr(style_tags, "prime", lambda: primed_against.append(server.db_manager))
    with TestClient(main_mod.app):
        assert primed_against == [main_mod.app.state.db_manager]


def test_a_failure_to_start_the_style_tags_load_does_not_stop_startup(_restore_db_managers, monkeypatch, caplog):
    from agentic_librarian.agents import style_tags
    from agentic_librarian.mcp import server

    monkeypatch.setattr(server, "db_manager", server.db_manager)

    def broken() -> None:
        raise RuntimeError("cannot start a thread")

    monkeypatch.setattr(style_tags, "prime", broken)
    with caplog.at_level("WARNING", logger=main_mod.__name__), TestClient(main_mod.app) as client:
        assert client.get("/health").status_code == 200
        assert main_mod.db_manager is main_mod.app.state.db_manager
    assert any("approved style tags" in r.getMessage() for r in caplog.records)
