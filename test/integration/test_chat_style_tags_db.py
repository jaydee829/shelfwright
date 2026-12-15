"""The chat agents' style tags against a real migrated database (GH #220): with the vocabulary the
migrations seed, the Analyst is told exactly what it was told before; an accepted tag appears and
a removed one disappears; a database without the vocabulary table falls back to the seed.

No model call is made: the instruction text is read, never sent."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import text, update

from agentic_librarian.agents import prompts, style_tags
from agentic_librarian.agents.style_tags import ApprovedVocabularyCache
from agentic_librarian.db.models import StyleVocabularyTag
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity

pytestmark = pytest.mark.db_integration

T1 = datetime(2027, 1, 12, 9, 0, tzinfo=UTC)


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setattr(server, "db_manager", m)
    yield m
    m.engine.dispose()


def _tone(instruction: str) -> list[str]:
    line = next(line.strip() for line in instruction.splitlines() if line.strip().startswith("tone: "))
    return line.split(": ", 1)[1].split(", ")


def test_the_migrated_vocabulary_gives_the_analyst_the_unchanged_instruction(manager):
    cache = ApprovedVocabularyCache(style_tags.load_from_database)
    assert prompts.analyst_instruction(cache.refresh()) == prompts.ANALYST_INSTRUCTION
    assert cache.current() is not SEED_VOCABULARY  # it came from the database


def test_an_accepted_tag_reaches_the_analyst_and_a_removed_one_leaves(manager):
    cache = ApprovedVocabularyCache(style_tags.load_from_database)
    before = _tone(prompts.analyst_instruction(cache.refresh()))
    assert "Grim" in before and "Wistful" not in before

    with manager.get_session() as session:
        session.add(
            StyleVocabularyTag(
                entity="book",
                field="tone",
                kind="tags",
                name="Wistful",
                match_key="wistful",
                status="approved",
                definition="Gently longing.",
                decided_by="discriminator",
                created_at=T1,
            )
        )
        session.execute(
            update(StyleVocabularyTag)
            .where(StyleVocabularyTag.entity == "book", StyleVocabularyTag.name == "Grim")
            .values(status="rejected")
        )

    assert _tone(prompts.analyst_instruction(cache.refresh())) == before  # still cached
    cache.reset()
    after = _tone(prompts.analyst_instruction(cache.refresh()))
    assert after == [*[n for n in before if n != "Grim"], "Wistful"]
    assert after == list(cache.current().get(Entity.WORK, "tone").approved_names)


def test_a_database_without_the_vocabulary_table_falls_back_to_the_seed(db_url, monkeypatch, caplog):
    """The pre-migration schema (CLAUDE.md rule 11): an empty schema first on the search path,
    so the vocabulary table does not exist for this connection."""
    admin = DatabaseManager(db_url)
    with admin.engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS pre_style_vocabulary"))
    separator = "&" if "?" in db_url else "?"
    bare = DatabaseManager(f"{db_url}{separator}options=-csearch_path%3Dpre_style_vocabulary")
    monkeypatch.setattr(server, "db_manager", bare)
    try:
        cache = ApprovedVocabularyCache(style_tags.load_from_database)
        with caplog.at_level("WARNING", logger=style_tags.__name__):
            assert cache.refresh() is SEED_VOCABULARY
        assert prompts.analyst_instruction(cache.current()) == prompts.ANALYST_INSTRUCTION
        assert any("could not load the approved style tags" in r.getMessage() for r in caplog.records)
    finally:
        bare.engine.dispose()
        with admin.engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS pre_style_vocabulary CASCADE"))
        admin.engine.dispose()
