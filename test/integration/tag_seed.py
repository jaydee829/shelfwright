"""Store style tags for a test entity the way production does, through the one writer
(`style_vocab.service.store_scout`), one scout result per transaction (GH #72; ADR-076)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from agentic_librarian.style_vocab import merge
from agentic_librarian.style_vocab.service import ScoutEvidence, store_scout
from agentic_librarian.style_vocab.vocabulary import Entity

SCOUTED_AT = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


def tag(manager, entity: Entity, entity_id: UUID, evidence: dict[str, list[str]]) -> None:
    """Store ``evidence`` (field -> approved tag names) as one evidence scout of the entity."""
    merged = merge.combine(evidence, {}, None, entity)
    found = ScoutEvidence(
        search_fired=True,
        search_queries=("invented title reviews",),
        research_attempts=1,
        source_count=3,
        verified=True,
        research_note="An invented note.",
    )
    with manager.get_session() as session:
        store_scout(session, entity, entity_id, merged, found, now=SCOUTED_AT)
