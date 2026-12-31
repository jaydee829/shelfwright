"""The own-key store migration (f9a0b1c2d3e4, GH #192 slice 1, ADR-149), without a database.

Executed in CI by the migration chain (test/integration/test_migrations.py compares the migrated schema with the
models) and by test/integration/test_own_claude_key_store_db.py, which also takes it back down and runs today's reads
and writes of `user_credentials` and `usage` on the schema before it."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import FetchedValue, inspect

from agentic_librarian.db import models

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "f9a0b1c2d3e4_own_claude_key_store.py"
CREDENTIAL_COLUMNS = ("key_hint", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at")


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_own_claude_key_store", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_is_the_single_head_on_top_of_who_answered(migration) -> None:
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["f9a0b1c2d3e4"]
    assert (migration.revision, migration.down_revision) == ("f9a0b1c2d3e4", "e8f9a0b1c2d3")
    assert getattr(migration, "POST_DEPLOY", False) is False  # migrate, then deploy (ADR-058)


def test_it_adds_nullable_columns_and_one_check_and_nothing_else() -> None:
    """Nullable, no default, no index, no backfill: each ADD COLUMN is a catalog change on Postgres 16. The one check
    validates against `user_credentials`, which is empty."""
    upgrade = _body("upgrade")
    assert re.findall(r"op\.(\w+)\(", upgrade) == [
        "execute",
        *["add_column"] * 7,
        "create_check_constraint",
        "add_column",
    ]
    assert re.findall(r'op\.add_column\(\s*"(\w+)"', upgrade) == ["user_credentials"] * 7 + ["usage"]
    assert re.findall(r'sa\.Column\(\s*"(\w+)"', upgrade) == [*CREDENTIAL_COLUMNS, "turn_id"]
    assert upgrade.count("nullable=True") == 8 and "server_default" not in upgrade and "default=" not in upgrade
    for forbidden in ("alter_column", "drop_column", "create_index", "UPDATE ", "INSERT ", "DELETE ", "False"):
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]
    assert models.CLAUDE_DAILY_CAP_CHECK_SQL in upgrade  # the same rule as the model's


def test_downgrade_takes_away_exactly_what_upgrade_added() -> None:
    downgrade = _body("downgrade")
    assert re.findall(r'op\.drop_column\("(\w+)", "(\w+)"\)', downgrade) == [("usage", "turn_id")] + [
        ("user_credentials", name) for name in reversed(CREDENTIAL_COLUMNS)
    ]
    assert re.findall(r'op\.drop_constraint\("(\w+)"', downgrade) == ["ck_user_credentials_daily_cap"]


@pytest.mark.parametrize(
    "model, names", [(models.UserCredential, CREDENTIAL_COLUMNS), (models.Usage, ("turn_id",))], ids=["creds", "usage"]
)
def test_the_models_map_them_nullable_deferred_and_fetched(model, names) -> None:
    """Deferred, so an entity load names none of them; FetchedValue and no eager defaults, so an INSERT that does not
    set them names none of them (CLAUDE.md rule 11; the pattern of d7e8f9a0b1c2 and e8f9a0b1c2d3)."""
    mapper = inspect(model)
    for name in names:
        column = model.__table__.c[name]
        assert column.nullable and column.server_default.__class__ is FetchedValue, name
        assert mapper.attrs[name].deferred, name
    assert mapper.eager_defaults is False


def test_rows_built_the_way_todays_code_builds_them_hand_the_insert_none_of_the_new_columns() -> None:
    credential = models.UserCredential(
        user_id=uuid4(), vendor="gemini", encrypted_key=b"ciphertext", kms_key_name="projects/p/x"
    )
    row = models.Usage(user_id=uuid4(), vendor="gemini", model="gemini-x", input_tokens=1, output_tokens=1)

    assert not set(CREDENTIAL_COLUMNS) & set(inspect(credential).dict)
    assert "turn_id" not in inspect(row).dict


def test_the_cap_check_holds_exactly_1_to_200_in_the_model_and_the_migration() -> None:
    """Both bounds, inclusive, in the exact words: `>= 1` and `<= 200`, an empty cap allowed."""
    expected = "daily_cap IS NULL OR (daily_cap >= 1 AND daily_cap <= 200)"
    assert expected == models.CLAUDE_DAILY_CAP_CHECK_SQL
    assert f'"{expected}"' in _body("upgrade")
    (check,) = [c for c in models.UserCredential.__table__.constraints if c.name == "ck_user_credentials_daily_cap"]
    assert str(check.sqltext) == expected
