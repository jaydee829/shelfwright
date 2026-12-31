"""The own-key store migration (f9a0b1c2d3e4, GH #192 slice 1, ADR-149) on a real database: up, down, and each side.

Rule 11 (CLAUDE.md): production stays at e8f9a0b1c2d3 until the owner migrates, and the previous image and this one
must both run on both schemas. Here, with the new columns dropped (downgraded to e8f9a0b1c2d3), today's reads and
writes of both tables run as this image runs them: a Gemini usage row, the daily chat and grounded counts, the tier
(which reads `user_credentials`), and an entity load of each model. After the migration: the previous image's INSERTs,
which name only the old columns, and the new columns written and read back by the ORM. Only states production can hold
are seeded: `user_credentials` is empty before the migration (nothing writes it on main).

CI only (db_integration): never run on the build host.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from agentic_librarian.core import budgets, tiers, usage
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Usage, UserCredential
from agentic_librarian.db.session import DatabaseManager
from alembic import command

pytestmark = pytest.mark.db_integration

PRE = "e8f9a0b1c2d3"
CREDENTIAL_COLUMNS = {"key_hint", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at"}
_REPO = Path(__file__).resolve().parents[2]
KEY_NAME = "projects/test-project/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys"


def _alembic(db_url: str) -> Config:
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def manager(db_url) -> Iterator[DatabaseManager]:
    made = DatabaseManager(db_url)
    original_usage, original_budgets = usage.db_manager, budgets.db_manager
    usage.set_db_manager(made)
    budgets.set_db_manager(made)
    try:
        yield made
    finally:
        usage.set_db_manager(original_usage)
        budgets.set_db_manager(original_budgets)
        made.engine.dispose()


@pytest.fixture
def pre_migration(db_url) -> Iterator[None]:
    cfg = _alembic(db_url)
    command.downgrade(cfg, PRE)
    try:
        yield
    finally:
        command.upgrade(cfg, "head")


def _columns(db_url: str, table: str) -> set[str]:
    engine = create_engine(db_url)
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _checks(db_url: str) -> set[str]:
    engine = create_engine(db_url)
    try:
        return {c["name"] for c in inspect(engine).get_check_constraints("user_credentials")}
    finally:
        engine.dispose()


def test_upgrade_adds_the_columns_and_downgrade_takes_them_away(db_url, pre_migration) -> None:
    assert not CREDENTIAL_COLUMNS & _columns(db_url, "user_credentials")
    assert "turn_id" not in _columns(db_url, "usage")
    assert "ck_user_credentials_daily_cap" not in _checks(db_url)

    command.upgrade(_alembic(db_url), "head")
    assert _columns(db_url, "user_credentials") >= CREDENTIAL_COLUMNS
    assert "turn_id" in _columns(db_url, "usage")
    assert "ck_user_credentials_daily_cap" in _checks(db_url)

    command.downgrade(_alembic(db_url), PRE)
    assert not CREDENTIAL_COLUMNS & _columns(db_url, "user_credentials")
    assert "turn_id" not in _columns(db_url, "usage")


def test_todays_reads_and_writes_work_on_the_schema_before_the_migration(manager, pre_migration) -> None:
    usage.record_llm_call(vendor="gemini", model="gemini-x", input_tokens=10, output_tokens=4)

    with manager.get_session() as session:
        rows = [(row.vendor, row.input_tokens, row.key_source) for row in session.query(Usage).all()]
        credential = session.get(UserCredential, (DEFAULT_USER_ID, "anthropic"))
        credentials = session.query(UserCredential).all()
        tier = tiers.effective_tier(session, DEFAULT_USER_ID)
        grounded = budgets.grounded_calls_today(session, DEFAULT_USER_ID)
        turns = budgets.chat_turns_today(session, DEFAULT_USER_ID)
    assert rows == [("gemini", 10, "app")]
    assert credential is None and credentials == []
    assert (tier, grounded, turns) == ("free", 0, 0)
    assert budgets.chat_turn_allowed(DEFAULT_USER_ID) == (True, "")


def test_the_previous_images_inserts_work_on_the_new_schema(db_url) -> None:
    """Between the migration and the deploy: INSERTs naming only the old columns leave every new one NULL."""
    usage_id = uuid4()
    engine = create_engine(db_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO usage (id, user_id, key_source, vendor, model, input_tokens, output_tokens, created_at)"
                    " VALUES (:id, :user, 'app', 'gemini', 'gemini-x', 10, 4, now())"
                ),
                {"id": usage_id, "user": DEFAULT_USER_ID},
            )
            connection.execute(
                text(
                    "INSERT INTO user_credentials (user_id, vendor, encrypted_key, kms_key_name, created_at, updated_at)"
                    " VALUES (:user, 'anthropic', :ciphertext, :name, now(), now())"
                ),
                {"user": DEFAULT_USER_ID, "ciphertext": b"\x00opaque", "name": KEY_NAME},
            )
            turn = connection.execute(text("SELECT turn_id FROM usage WHERE id = :id"), {"id": usage_id}).scalar_one()
            settings = connection.execute(
                text(
                    "SELECT key_hint, enabled, preset, daily_cap, status, status_reason, status_at"
                    " FROM user_credentials WHERE user_id = :user"
                ),
                {"user": DEFAULT_USER_ID},
            ).one()
    finally:
        engine.dispose()
    assert turn is None
    assert tuple(settings) == (None,) * 7


def test_the_new_columns_are_written_and_read_back(manager) -> None:
    turn = uuid4()
    found_at = datetime(2026, 12, 31, 14, 2, tzinfo=UTC)
    with manager.get_session() as session:
        session.add(
            UserCredential(
                user_id=DEFAULT_USER_ID,
                vendor="anthropic",
                encrypted_key=b"\x00opaque",
                kms_key_name=KEY_NAME,
                key_hint="4f2a",
                enabled=True,
                preset="balanced",
                daily_cap=30,
                status="not_working",
                status_reason="no_credit",
                status_at=found_at,
            )
        )
        session.add(
            Usage(
                user_id=DEFAULT_USER_ID,
                key_source="reader",
                vendor="anthropic",
                model="claude-sonnet-5-5",
                input_tokens=100,
                output_tokens=10,
                turn_id=turn,
            )
        )

    with manager.get_session() as session:
        credential = session.get(UserCredential, (DEFAULT_USER_ID, "anthropic"))
        stored = (
            credential.key_hint,
            credential.enabled,
            credential.preset,
            credential.daily_cap,
            credential.status,
            credential.status_reason,
            credential.status_at,
        )
        turn_ids = [row.turn_id for row in session.query(Usage).filter(Usage.key_source == "reader").all()]
        tier = tiers.effective_tier(session, DEFAULT_USER_ID)
    assert stored == ("4f2a", True, "balanced", 30, "not_working", "no_credit", found_at)
    assert turn_ids == [turn]
    assert tier == "free"  # a Claude key never gives the byok tier


@pytest.mark.parametrize("cap", [1, 200])
def test_the_daily_cap_takes_both_bounds(manager, cap) -> None:
    with manager.get_session() as session:
        session.add(
            UserCredential(
                user_id=DEFAULT_USER_ID,
                vendor="anthropic",
                encrypted_key=b"\x00opaque",
                kms_key_name=KEY_NAME,
                daily_cap=cap,
            )
        )

    with manager.get_session() as session:
        stored = session.get(UserCredential, (DEFAULT_USER_ID, "anthropic")).daily_cap
    assert stored == cap


@pytest.mark.parametrize("cap", [0, 201, -5])
def test_the_daily_cap_is_held_to_1_to_200(manager, cap) -> None:
    with pytest.raises(IntegrityError), manager.get_session() as session:
        session.add(
            UserCredential(
                user_id=DEFAULT_USER_ID,
                vendor="anthropic",
                encrypted_key=b"\x00opaque",
                kms_key_name=KEY_NAME,
                daily_cap=cap,
            )
        )
