"""performance_type_tags — four audiobook production categories join the closed
`performance_type` list, and Dual Narration's definition says "two" (GH #72, ADR-085).

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-13 00:00:00.000000

DATA ONLY; no table or constraint changes. Owner decision of 2026-12-13: `performance_type`
is closed to proposals, like a scale, so the list must already hold every production
category the industry uses. Four were missing:

* Multicast: three or more narrators share the book, without a voice for each character
  (anthologies, books with three or more viewpoints).
* Dramatized: the book adapted into a script and performed as an audio drama.
* AI Narration: a synthetic or AI-generated voice.
* Abridged: a shortened text.

Dual Narration ("Narrators split sections by viewpoint.") becomes "Two narrators split
sections by viewpoint.", so it no longer overlaps Multicast. The field's maximum (an
application setting, `style_vocab/vocabulary.py`) goes from 3 to 4 in the same PR.

The four rows are inserted `approved`, decided by `seed`, with deterministic ids from the
same namespace as migration a7b8c9d0e1f2's seed. If a scout has already PROPOSED one of
them (same field and match key), that row is approved in place, so its links become visible;
a row someone already rejected is left as it is (the owner's decision stands; re-approve by
hand). Like a7b8c9d0e1f2 the values are written out here, not imported, and
test/unit/test_style_tags_migration.py checks that a7b8c9d0e1f2 plus this revision equal the
vocabulary module.

Downgrade restores the old definition and deletes the four tags, but refuses while any link
or decision points at one of them: that would discard scouted data. A proposed row that the
upgrade approved in place is put back to proposed instead of deleted.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "d0e1f2a3b4c5"
down_revision: str | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED_NAMESPACE = uuid.UUID("5f0c1f0e-7b1d-4a57-9f6b-2d1c3e4a5b6c")  # a7b8c9d0e1f2's
ENTITY = "edition"
FIELD = "performance_type"

# Appended after the six seeded tags, in this order.
TAGS: tuple[tuple[str, str], ...] = (
    ("Multicast", "Three or more narrators share the book, without a voice for each character."),
    ("Dramatized", "The book adapted into a script and performed as an audio drama."),
    ("AI Narration", "A synthetic or AI-generated voice."),
    ("Abridged", "A shortened version of the text."),
)
# (name, old definition, new definition)
DEFINITION_CHANGES: tuple[tuple[str, str, str], ...] = (
    ("Dual Narration", "Narrators split sections by viewpoint.", "Two narrators split sections by viewpoint."),
)
REASON = "seed vocabulary: performance_type completed and closed (ADR-085)"


def match_key(name: str) -> str:
    return name.lower().replace("-", " ")


def tag_id(name: str) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, f"{ENTITY}|{FIELD}|{match_key(name)}")


def apply_seed(bind: sa.Connection, now: datetime | None = None) -> None:
    """Insert (or approve a proposed) row for each new tag and rewrite the changed
    definitions. Also called by the test suite's per-test reset after a7b8c9d0e1f2's seed."""
    now = now or datetime.now(UTC)
    for name, definition in TAGS:
        bind.execute(
            sa.text(
                """
                INSERT INTO style_vocabulary
                    (id, entity, field, kind, name, match_key, definition, scale_position, status,
                     decided_by, decided_at, reason, created_at)
                VALUES (:id, :entity, :field, 'tags', :name, :key, :definition, NULL, 'approved',
                        'seed', :now, :reason, :now)
                ON CONFLICT (entity, field, match_key) DO UPDATE
                    SET status = 'approved', name = EXCLUDED.name, definition = EXCLUDED.definition,
                        decided_by = 'seed', decided_at = EXCLUDED.decided_at, reason = EXCLUDED.reason
                    WHERE style_vocabulary.status = 'proposed'
                """
            ),
            {
                "id": tag_id(name),
                "entity": ENTITY,
                "field": FIELD,
                "name": name,
                "key": match_key(name),
                "definition": definition,
                "now": now,
                "reason": REASON,
            },
        )
    for name, _old, new in DEFINITION_CHANGES:
        bind.execute(
            sa.text("UPDATE style_vocabulary SET definition = :new WHERE entity = :e AND field = :f AND name = :n"),
            {"new": new, "e": ENTITY, "f": FIELD, "n": name},
        )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    apply_seed(op.get_bind())


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    keys = [match_key(name) for name, _definition in TAGS]
    ids = [
        row.id
        for row in bind.execute(
            sa.text("SELECT id FROM style_vocabulary WHERE entity = :e AND field = :f AND match_key = ANY(:keys)"),
            {"e": ENTITY, "f": FIELD, "keys": keys},
        )
    ]
    # A proposed row this revision approved in place keeps its own (random) id: put it back
    # to proposed rather than delete what a scout created.
    in_place = [row_id for row_id in ids if row_id not in {tag_id(name) for name, _d in TAGS}]
    ids = [row_id for row_id in ids if row_id not in in_place]
    if in_place:
        bind.execute(
            sa.text(
                "UPDATE style_vocabulary SET status = 'proposed', definition = NULL, decided_by = NULL,"
                " decided_at = NULL, reason = NULL WHERE id = ANY(:ids) AND reason = :reason"
            ),
            {"ids": in_place, "reason": REASON},
        )
    if ids:
        held = bind.execute(
            sa.text(
                "SELECT (SELECT count(*) FROM edition_style_tags WHERE vocabulary_id = ANY(:ids))"
                " + (SELECT count(*) FROM style_vocabulary_decisions"
                "    WHERE vocabulary_id = ANY(:ids) OR alias_to = ANY(:ids))"
                " + (SELECT count(*) FROM style_vocabulary WHERE alias_to = ANY(:ids))"
            ),
            {"ids": ids},
        ).scalar()
        if held:
            raise RuntimeError(
                f"refusing to downgrade: {held} link(s), decision(s) or alias(es) point at the performance_type "
                "tags this revision added; deleting them would discard scouted data"
            )
        bind.execute(sa.text("DELETE FROM style_vocabulary WHERE id = ANY(:ids)"), {"ids": ids})
    for name, old, _new in DEFINITION_CHANGES:
        bind.execute(
            sa.text("UPDATE style_vocabulary SET definition = :old WHERE entity = :e AND field = :f AND name = :n"),
            {"old": old, "e": ENTITY, "f": FIELD, "n": name},
        )
