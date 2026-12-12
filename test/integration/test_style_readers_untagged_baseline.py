"""With no tagged entity, every reader of style data returns exactly what it returned
before the readers learned about tags (GH #72, #82, #178).

`test/data/style_readers_legacy_baseline.json` was recorded by running this test, with
RECORD_STYLE_READER_BASELINE=1, against the commit before the change (see
`style_reader_baseline.py`). Production holds no tagged entity until the catalog re-scout,
so this is the test that the change is behaviour-neutral on the day it ships."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from agentic_librarian.api import analysis as analysis_mod
from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import StyleScoutRecord, StyleVocabularyTag, WorkStyleTag
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from test.integration.style_reader_baseline import collect_reader_outputs, seed_legacy_catalog

pytestmark = pytest.mark.db_integration

BASELINE = Path(__file__).parent.parent / "data" / "style_readers_legacy_baseline.json"


@pytest.fixture
def manager(db_url, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    m = DatabaseManager(db_url)
    monkeypatch.setattr(api_main, "db_manager", m)
    monkeypatch.setattr(analysis_mod, "db_manager", m)
    monkeypatch.setattr(server, "db_manager", m)
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL),
    )
    yield m
    m.engine.dispose()


def test_with_nothing_tagged_every_reader_returns_the_recorded_legacy_output(manager):
    with manager.get_session() as session:
        works = seed_legacy_catalog(session)

    outputs = json.loads(json.dumps(collect_reader_outputs(TestClient(api_main.app), works)))

    if os.environ.get("RECORD_STYLE_READER_BASELINE"):
        # write_bytes: the recording must have the same line endings on every platform.
        BASELINE.write_bytes((json.dumps(outputs, indent=2, sort_keys=True) + "\n").encode())
        pytest.skip(f"recorded {BASELINE.name}")
    recorded = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert set(outputs) == set(recorded)
    assert outputs == recorded

    # The premise: nothing is tagged, nothing was written to the tag tables, and the
    # readers embedded no vocabulary tag along the way.
    with manager.get_session() as session:
        assert session.execute(select(func.count()).select_from(StyleScoutRecord)).scalar_one() == 0
        assert session.execute(select(func.count()).select_from(WorkStyleTag)).scalar_one() == 0
        embedded = select(func.count()).select_from(StyleVocabularyTag).where(StyleVocabularyTag.embedding.is_not(None))
        assert session.execute(embedded).scalar_one() == 0
