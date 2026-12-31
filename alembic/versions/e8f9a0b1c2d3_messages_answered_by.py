"""messages_answered_by — who answered a stored reply, when it was not a plain Gemini turn (GH #190 slice 7, S4, ADR-146).

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
Create Date: 2026-12-31 00:00:00.000000

ADDITIVE ONLY. Four nullable text columns on `messages`, with no default, no index and no constraint; no row is read,
written or moved.

`provider` (`anthropic` or `gemini`), `model` (the Librarian's model), `key_source` (`app`; `reader` with #192) and
`fallback_reason` (the kind a turn fell back for, or the reason an allow-listed account got Gemini) are written only on
the assistant message of a turn that was not a plain Gemini turn: a turn on the web's Claude route, a turn that fell
back to Gemini, or an allow-listed account's turn answered on Gemini because Claude was not set up. NULL in all four is
a plain Gemini turn: every reader's today, and every message stored before this revision.

Rule 11 (code that runs against the schema BEFORE this revision): the model maps the four columns `deferred` (an
entity load names none of them) with `server_default=FetchedValue()` and the mapper's `eager_defaults` off, as
`usage`'s counts (d7e8f9a0b1c2): an INSERT that does not set them names none of them, and `transcript.append_message`
sets them only for such a turn. The one read of them (`transcript._answered_by`) is column-explicit, in a session of
its own, and gives up quietly when they are missing. test/integration/test_messages_answered_by_db.py runs a plain
Gemini turn's writes and reads on the schema before this revision, and the previous image's INSERT after it.

Locks: ADD COLUMN of a nullable column without a default changes the catalog only on Postgres (16 in production: no
table rewrite, no scan), under ACCESS EXCLUSIVE on `messages` for the moment of each statement; the five-second lock
timeout makes a long transaction holding `messages` fail the migration instead of queueing chat turns behind it. One
transaction: a failure changes nothing.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy. The startup guard refuses the new code on a database
without this revision; between the migration and the deploy the previous revision serves and never names the columns.

Downgrade drops the four columns and what they hold; every message's text, role, turn and time stay.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e8f9a0b1c2d3"
down_revision: str | None = "d7e8f9a0b1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("messages", sa.Column("provider", sa.String(), nullable=True))
    op.add_column("messages", sa.Column("model", sa.String(), nullable=True))
    op.add_column("messages", sa.Column("key_source", sa.String(), nullable=True))
    op.add_column("messages", sa.Column("fallback_reason", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "fallback_reason")
    op.drop_column("messages", "key_source")
    op.drop_column("messages", "model")
    op.drop_column("messages", "provider")
