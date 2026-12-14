"""Startup migration guard (ADR-058): mismatch fails startup, unreachable DB does not."""

import pytest
from sqlalchemy import text

from agentic_librarian.db.migration_guard import (
    MigrationMismatchError,
    check_migrations,
    expected_head,
    post_deploy_tolerance,
)
from agentic_librarian.db.session import DatabaseManager


@pytest.fixture()
def sqlite_manager(tmp_path):
    # File-based (NOT :memory:) so every new connection sees the same database.
    return DatabaseManager(f"sqlite:///{tmp_path}/guard.db")


def _stamp(manager, version):
    with manager.get_session() as s:
        s.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        s.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": version})


def test_env_off_skips_everything(monkeypatch):
    monkeypatch.setenv("MIGRATION_GUARD", "off")
    # Would raise on any real check (nonexistent config + unreachable DB) — off must short-circuit.
    check_migrations(DatabaseManager("postgresql://x:x@nohost:1/x"), config_path="no-such.ini")


def test_unreachable_db_warns_and_continues(monkeypatch, caplog):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    check_migrations(DatabaseManager("postgresql+psycopg2://x:x@nohost:1/x"))
    assert any("unreachable" in r.message for r in caplog.records)


def test_missing_alembic_version_table_raises(monkeypatch, sqlite_manager):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    with pytest.raises(MigrationMismatchError, match="not stamped"):
        check_migrations(sqlite_manager)


def test_behind_known_revision_raises(monkeypatch, sqlite_manager):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    monkeypatch.setenv("MIGRATION_GUARD", "on")
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    head = script.get_current_head()
    # Behind by more than post-deploy migrations (those are tolerated; tests below).
    tolerated = post_deploy_tolerance(script, head)
    non_head = next(r.revision for r in script.walk_revisions() if r.revision != head and r.revision not in tolerated)
    _stamp(sqlite_manager, non_head)
    with pytest.raises(MigrationMismatchError, match=non_head):
        check_migrations(sqlite_manager)


def test_unknown_revision_ahead_warns_and_continues(monkeypatch, sqlite_manager, caplog):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    _stamp(sqlite_manager, "0000deadbeef")
    check_migrations(sqlite_manager)  # must not raise
    assert any("ahead" in r.message for r in caplog.records)


def test_matching_version_passes(monkeypatch, sqlite_manager):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    _stamp(sqlite_manager, expected_head())
    check_migrations(sqlite_manager)  # must not raise


def test_missing_config_raises(monkeypatch, sqlite_manager):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    with pytest.raises(Exception):  # noqa: B017 - any failure loading alembic config must be loud (packaging bug)
        check_migrations(sqlite_manager, config_path="does-not-exist.ini")


def test_lifespan_calls_guard(monkeypatch):
    """The app lifespan must run the guard before serving (ADR-058)."""
    from fastapi.testclient import TestClient

    from agentic_librarian.api import main as main_mod

    calls = []
    monkeypatch.setattr(main_mod, "check_migrations", lambda mgr: calls.append(mgr))
    with TestClient(main_mod.app):
        pass
    assert len(calls) == 1


# --- post-deploy migrations (ADR-087) ---------------------------------------------------------------


def _write_history(tmp_path, chain: list[tuple[str, str | None, bool]]) -> str:
    """An alembic script directory holding ``chain`` (revision, down_revision, post_deploy),
    and the path of an ini pointing at it."""
    versions = tmp_path / "migrations" / "versions"
    versions.mkdir(parents=True)
    for revision, down, post_deploy in chain:
        body = [
            '"""m"""',
            f'revision = "{revision}"',
            f"down_revision = {down!r}",
            "branch_labels = None",
            "depends_on = None",
            "POST_DEPLOY = True" if post_deploy else "",
            "def upgrade(): pass",
            "def downgrade(): pass",
        ]
        (versions / f"{revision}_m.py").write_text("\n".join(body) + "\n", encoding="utf-8")
    ini = tmp_path / "alembic.ini"
    ini.write_text("[alembic]\nscript_location = " + (tmp_path / "migrations").as_posix() + "\n", encoding="utf-8")
    return str(ini)


def _script(ini: str):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(Config(ini))


@pytest.mark.parametrize(
    ("chain", "expected"),
    [
        pytest.param([("a1", None, False), ("b2", "a1", False)], {}, id="ordinary-head"),
        pytest.param([("a1", None, False), ("b2", "a1", True)], {"a1": ["b2"]}, id="one-post-deploy-head"),
        pytest.param(
            [("a1", None, False), ("b2", "a1", True), ("c3", "b2", True)],
            {"a1": ["b2", "c3"], "b2": ["c3"]},
            id="two-post-deploy-at-the-top",
        ),
        pytest.param(
            [("a1", None, False), ("b2", "a1", True), ("c3", "b2", False)], {}, id="post-deploy-below-an-ordinary-head"
        ),
    ],
)
def test_post_deploy_tolerance_covers_only_post_deploy_revisions_at_the_top(tmp_path, chain, expected):
    script = _script(_write_history(tmp_path, chain))
    assert post_deploy_tolerance(script, chain[-1][0]) == expected


def test_a_database_behind_only_by_post_deploy_migrations_serves_with_a_warning(
    monkeypatch, sqlite_manager, tmp_path, caplog
):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    ini = _write_history(tmp_path, [("a1", None, False), ("b2", "a1", False), ("c3", "b2", True)])
    _stamp(sqlite_manager, "b2")
    check_migrations(sqlite_manager, config_path=ini)  # must not raise
    assert any("post-deploy migration(s) c3 only" in r.message for r in caplog.records)


def test_a_database_further_behind_than_the_post_deploy_migrations_still_fails(monkeypatch, sqlite_manager, tmp_path):
    monkeypatch.setenv("MIGRATION_GUARD", "on")
    ini = _write_history(tmp_path, [("a1", None, False), ("b2", "a1", False), ("c3", "b2", True)])
    _stamp(sqlite_manager, "a1")
    with pytest.raises(MigrationMismatchError, match="a1"):
        check_migrations(sqlite_manager, config_path=ini)


def test_the_legacy_style_archive_is_a_post_deploy_migration():
    """ADR-087: the code that retires the legacy style tables is deployed before their
    archive migration, so that migration must be tolerated while it is pending."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config("alembic.ini"))
    archive = script.get_revision("7178d520873c")
    assert archive.module.POST_DEPLOY is True
    if script.get_current_head() == archive.revision:
        assert post_deploy_tolerance(script, archive.revision) == {archive.down_revision: [archive.revision]}
