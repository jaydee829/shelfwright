"""usage_cache_and_search_counts — what a Claude call reads from and writes to the prompt cache, and its searches
(GH #190 slice 3 step 6, ADR-139).

Revision ID: d7e8f9a0b1c2
Revises: b4c5d6e7f8a9
Create Date: 2026-12-30 00:00:00.000000

ADDITIVE ONLY. Three nullable integer columns on `usage`, with no default, no index and no constraint; no row is
read, written or moved.

`input_tokens` keeps counting every input token, cached or not (the spec, "Usage rows when the reader's key pays").
The new columns say how many of them were read from the prompt cache (`cache_read_input_tokens`, a tenth of the input
price) and written to it (`cache_creation_input_tokens`, a quarter more), and how many web searches the call ran
(`web_search_requests`, billed per search). NULL means not reported: every Gemini row, every row written before this
revision, and a Claude response that carried no such count.

Rule 11 (code that runs against the schema BEFORE this revision): the model maps the three columns `deferred` (an
entity load names none of them) with `server_default=FetchedValue()` and the mapper's `eager_defaults` off, as
`Work.metadata_source`: without FetchedValue the ORM renders NULL for every unset nullable column, so deferral alone
would still name them in every INSERT. `core.usage.record_llm_call` sets them only when it is given a count, so a
Gemini row's INSERT names none of them. Only a Claude row (the eval-only Claude route) names them.
test/integration/test_usage_cache_columns_db.py writes a Gemini row of the new code on the schema before this
revision, and a row of the previous image on the schema after it.

Locks: ADD COLUMN of a nullable column without a default changes the catalog only (no table rewrite, no scan), under
ACCESS EXCLUSIVE on `usage` for the moment of each statement; the five-second lock timeout makes a long transaction
holding `usage` fail the migration instead of queueing chat turns behind it. One transaction: a failure changes nothing.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy. The startup guard refuses the new code on a database
without this revision; between the migration and the deploy the previous revision serves and never names the columns.

Downgrade drops the three columns and the counts in them; `input_tokens` and the rest of each row stay.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d7e8f9a0b1c2"
down_revision: str | None = "b4c5d6e7f8a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("usage", sa.Column("cache_read_input_tokens", sa.Integer(), nullable=True))
    op.add_column("usage", sa.Column("cache_creation_input_tokens", sa.Integer(), nullable=True))
    op.add_column("usage", sa.Column("web_search_requests", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("usage", "web_search_requests")
    op.drop_column("usage", "cache_creation_input_tokens")
    op.drop_column("usage", "cache_read_input_tokens")
