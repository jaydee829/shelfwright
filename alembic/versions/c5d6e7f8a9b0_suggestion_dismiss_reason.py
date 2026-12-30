"""suggestion_dismiss_reason — one optional reason with a Not for me (GH #372, ADR-138).

Revision ID: c5d6e7f8a9b0
Revises: a3b4c5d6e7f8
Create Date: 2026-12-30 00:00:00.000000

ADDITIVE ONLY. Two nullable columns on `suggestions`, no default, and four CHECK constraints on them. No row is read,
written or moved; no index. NULL means "no reason given", which is what every existing dismissal says, so there is
nothing to backfill.

- `dismiss_reason` (text): 'kind' (not my kind of book), 'one_thing' (something about this one) or 'read_elsewhere'
  (I've read it).
- `dismiss_about` (jsonb), for 'one_thing' only: {"what": trope | author | narrator | length, "name": ...}.

The CHECKs: the reason is one of the three; a reason exists only on a 'Dismissed' row (a take-back that forgot to
clear it fails instead of leaving a stale reason); `dismiss_about` is there exactly when the reason is 'one_thing';
and its shape. A CHECK passes on NULL, so the conditions never compare an operand that can be NULL. Every existing
row has both columns NULL and passes all four, so the validating scan finds nothing; `suggestions` is small.

The values are written out here, not imported: a migration describes the schema at one point in history.
test_dismiss_reason_migration.py fails if the model's constants move away from them.

Rule 11 (tools that run against the schema BEFORE this revision): the model maps both columns `deferred`, so an entity
load of Suggestions does not select them, and the works merge and the dedup gate load pitches only through
`_SUGGESTION_PRE_STATE` (load_only). An ORM INSERT of a pitch does name them, so the app needs this revision.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy. The startup guard refuses the new code on a database
without this revision. Between the migration and the deploy the previous revision serves on columns it never reads,
and it never writes a status change on a row that has a reason (none can exist before the new code).

Downgrade drops the constraints and the columns: the reasons are lost, the dismissals stay.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c5d6e7f8a9b0"
down_revision: str | None = "a3b4c5d6e7f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REASONS = ("kind", "one_thing", "read_elsewhere")
ABOUT_KINDS = ("trope", "author", "narrator", "length")
CHECKS = {
    "ck_suggestions_dismiss_reason": "dismiss_reason IS NULL OR dismiss_reason IN ('kind', 'one_thing', 'read_elsewhere')",
    "ck_suggestions_dismiss_reason_only_dismissed": "dismiss_reason IS NULL OR status = 'Dismissed'",
    "ck_suggestions_dismiss_about_with_one_thing": (
        "(dismiss_about IS NOT NULL) = (dismiss_reason IS NOT DISTINCT FROM 'one_thing')"
    ),
    "ck_suggestions_dismiss_about_shape": (
        "dismiss_about IS NULL OR ("
        "jsonb_typeof(dismiss_about) = 'object'"
        " AND COALESCE(dismiss_about ->> 'what', '') IN ('trope', 'author', 'narrator', 'length')"
        " AND COALESCE(jsonb_typeof(dismiss_about -> 'name'), '') = 'string'"
        " AND COALESCE(btrim(dismiss_about ->> 'name'), '') <> '')"
    ),
}


def upgrade() -> None:
    # The chat and the Librarian's tools read `suggestions` on every turn. If a long transaction holds it, fail fast
    # rather than queue every reader behind this ALTER; the operator runs it again.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("suggestions", sa.Column("dismiss_reason", sa.Text(), nullable=True))
    op.add_column("suggestions", sa.Column("dismiss_about", postgresql.JSONB(), nullable=True))
    for name, condition in CHECKS.items():
        op.create_check_constraint(name, "suggestions", condition)


def downgrade() -> None:
    for name in reversed(CHECKS):
        op.drop_constraint(name, "suggestions", type_="check")
    op.drop_column("suggestions", "dismiss_about")
    op.drop_column("suggestions", "dismiss_reason")
