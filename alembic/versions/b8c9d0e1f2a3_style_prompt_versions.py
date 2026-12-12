"""style_prompt_versions — each style scout record names the prompt versions that produced
it (GH #14, ADR-079).

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-12 00:00:00.000000

ADDITIVE. One nullable column is added: `style_scout_records.prompt_versions` (JSONB), a
map from prompt file name to the version the scout used, e.g.
`{"research_work": 1, "classify": 1, "probe_work": 1, "memory_classify": 1}`. It names only
the prompts that entity's scout actually sent (a scout with too little evidence names only
its research prompt and any retry instruction).

NO BACKFILL. Rows written before this revision keep NULL, which means "scouted before the
prompts were versioned". Their prompts were the text that became version 1 of every file,
except that rows written before PR #209 used older research prompts: NULL is the honest
value, not 1.

No existing row is read, updated or deleted. A nullable column with no default is a
catalogue-only change in PostgreSQL (no table rewrite); the ACCESS EXCLUSIVE lock it needs
is bounded by the five-second lock timeout.

Rule 11 note: `StyleScoutRecord` gains this column, so loading the entity against a
database that has not run this revision fails. Every operator tool that can run before it
(works merge, contributor dedup, the constraint dedup gate, format cleanup, the style
rollback) reaches `style_scout_records` only through column-explicit statements in
`style_vocab/service.py` (`style_holdings`, `merge_style_tags`, `delete_style_tags`) and
`etl/style_rollback.py`; test/integration/test_style_prompt_versions_db.py runs them
against the schema at `a7b8c9d0e1f2`. The writers (`service.store_scout`,
`service.record_scout_failure`) and the re-scout tool need this revision.

Downgrade drops the column and with it every recorded version.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b8c9d0e1f2a3"
down_revision: str | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "style_scout_records"
COLUMN = "prompt_versions"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(TABLE, sa.Column(COLUMN, postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column(TABLE, COLUMN)
