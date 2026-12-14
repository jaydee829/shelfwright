"""Startup migration guard (ADR-058, GH #92).

Compares the database's alembic_version to the migration head shipped in the image.
Called from the FastAPI lifespan: a BEHIND schema raises, the container exits, the new
Cloud Run revision never becomes ready, and traffic keeps serving from the previous
revision — deploy-time enforcement without handing CI any database credentials.

An UNREACHABLE database only logs a warning: a transient DB blip must not kill
scale-from-zero cold starts (DB health has its own signals), and the in-runner
docker smoke test (deploy.yml) boots with a bogus DATABASE_URL on purpose.

A DB **ahead** of this image's migration head (a revision unknown to this image) also
only warns and continues: the operational runbook migrates prod BEFORE merging/deploying,
so during the window between `alembic upgrade head` and the new revision going ready, the
OLD revision's cold starts see a newer schema and must keep serving rather than
crash-loop. The same tolerance lets an image roll back after a migration without
requiring MIGRATION_GUARD=off. Only a schema that is BEHIND a *known* revision (not the
head) fails startup.

POST-DEPLOY migrations (ADR-086). A migration module that sets ``POST_DEPLOY = True``
declares that the code shipped with it does not need it: it only removes or archives what
that code no longer touches, so the code is deployed first and the migration applied after
(the reverse order would leave the old code querying what had just been removed). The guard
accepts a database that is behind the head by post-deploy migrations only: when the head
and its ancestors down to some revision R are all post-deploy, a database at any of them
or at R itself serves, with a warning naming what is still to apply. A post-deploy
migration that is not at the top of history counts like any other.
"""

import logging
import os

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

logger = logging.getLogger(__name__)

_OFF_VALUES = {"off", "0", "false"}


class MigrationMismatchError(RuntimeError):
    """The database schema version does not match the code's migration head."""


def expected_head(config_path: str = "alembic.ini") -> str:
    """The single migration head shipped with this code. Multiple or zero heads is a
    packaging/branching bug and must fail startup loudly (the runner smoke test then
    catches e.g. a forgotten Dockerfile COPY of alembic/)."""
    script = ScriptDirectory.from_config(Config(config_path))
    heads = script.get_heads()
    if len(heads) != 1:
        raise MigrationMismatchError(f"expected exactly one alembic head, found {heads!r}")
    return heads[0]


def post_deploy_tolerance(script: ScriptDirectory, head: str) -> dict[str, list[str]]:
    """Database revisions this head still serves on, each with the post-deploy revisions
    that remain to be applied on top of it (oldest first). Empty when the head is not a
    post-deploy migration."""
    tolerated: dict[str, list[str]] = {}
    pending: list[str] = []  # post-deploy revisions from the one just seen up to the head
    revision = script.get_revision(head)
    while revision is not None and getattr(revision.module, "POST_DEPLOY", False) is True:
        if pending:
            tolerated[revision.revision] = list(pending)
        pending.insert(0, revision.revision)
        parent = revision.down_revision
        if not isinstance(parent, str):
            break  # a root or a merge point: stop rather than guess
        tolerated[parent] = list(pending)
        revision = script.get_revision(parent)
    return tolerated


def check_migrations(db_manager, config_path: str = "alembic.ini") -> None:
    """Raise MigrationMismatchError when the DB is BEHIND the code head.

    A DB ahead of the code head (a revision unknown to this image) only warns and
    continues — see the module docstring for the migrate-before-merge rationale.

    MIGRATION_GUARD=off|0|false skips the check entirely (emergency escape hatch,
    e.g. deploying the fix for a bad migration).
    """
    if os.getenv("MIGRATION_GUARD", "on").strip().lower() in _OFF_VALUES:
        logger.warning("MIGRATION_GUARD is off — skipping the startup migration check")
        return

    script = ScriptDirectory.from_config(Config(config_path))
    heads = script.get_heads()
    if len(heads) != 1:
        raise MigrationMismatchError(f"expected exactly one alembic head, found {heads!r}")
    head = heads[0]

    # Connectivity probe, separate from the version query so "DB down" (tolerated)
    # is distinguishable from "alembic_version missing" (a mismatch, loud).
    try:
        with db_manager.get_session() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning(
            "migration guard: database unreachable at startup — skipping check (code head %s): %s",
            head,
            exc,
        )
        return

    try:
        with db_manager.get_session() as session:
            if not inspect(session.get_bind()).has_table("alembic_version"):
                raise MigrationMismatchError(
                    "alembic_version table is missing — the database is not stamped; "
                    "run 'alembic upgrade head' (or 'alembic stamp') before deploying"
                )
            current = session.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except MigrationMismatchError:
        raise
    except Exception as exc:
        logger.warning(
            "migration guard: could not read alembic_version at startup — skipping check (code head %s): %s",
            head,
            exc,
        )
        return

    if current == head:
        return

    still_to_apply = post_deploy_tolerance(script, head).get(current)
    if still_to_apply:
        logger.warning(
            "migration guard: database is at %s, behind the code head %s by post-deploy migration(s) %s "
            "only; continuing. Apply them after this deploy (alembic upgrade head).",
            current,
            head,
            ", ".join(still_to_apply),
        )
        return

    try:
        script.get_revision(current)
    except Exception:
        # Unknown to this image's migration history — the DB is ahead (mid-migration
        # window, or a newer image already migrated and this one is rolling back).
        logger.warning(
            "migration guard: database is at revision %s unknown to this image "
            "(code head %s) — DB is ahead; continuing",
            current,
            head,
        )
        return

    raise MigrationMismatchError(
        f"database is at migration {current!r} but the code head is {head!r} — "
        "run 'alembic upgrade head' against prod before deploying "
        "(emergency bypass: MIGRATION_GUARD=off)"
    )
