"""``librarian-eval``'s database and reader commands: settings, engines, refusals, output.

Every database and prod step is faked; nothing here opens a database or reaches prod. The
commands are driven through ``cli.main``, as the operator runs them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agentic_librarian.evals import cli, cli_db, config, readers
from agentic_librarian.evals.readers import CopyReport, SeedReport
from agentic_librarian.evals.snapshot import Manifest

LOCAL_ADMIN = "postgresql://evaluser:pw-local-123@localhost:5432/postgres"
TEMPLATE = "eval_base_20261215"
PROD_MARKER = "postgresql://produser:PROD-PASSWORD-MARKER@127.0.0.1:5433/prod"
EMAIL_MARKER = "reader.marker.9c1e@example.com"

PERSONA = """key = "{key}"
description = "test persona"
likes = ["cosy"]
dislikes = ["gore"]
history = []
"""
CASES = """[[case]]
id = "smoke-one"
reader = "cosy"
tags = ["smoke", "recommend"]
[[case.steps]]
say = "Something to read?"
[case.steps.expect]
move = "recommend"

[[case]]
id = "generic-real"
reader = "reader_a"
tags = ["generic"]
[[case.steps]]
say = "Something to read?"
[case.steps.expect]
move = "recommend"
[[case.steps]]
press = "save"
pick = 1
"""
EXTRA_CASES = """[[case]]
id = "chat-dark"
reader = "dark"
tags = ["chat"]
[[case.steps]]
say = "Thanks!"
[case.steps.expect]
move = "answer"
"""
CONFIG = """name = "test"
repeats = 3
max_usd = {max_usd}
[models]
librarian = "m"
analyst = "m"
critic = "m"
explorer = "m"
"""
PRICES = """search_per_1000_usd = 10.0
search_source = "test"
search_read_on = 2026-12-01

[models.m]
input_per_million_usd = 1.0
output_per_million_usd = 2.0
source = "test"
read_on = 2026-12-01
"""


@pytest.fixture()
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Personas, cases, a config, prices and an empty ledger, all under tmp_path."""
    personas = tmp_path / "personas"
    personas.mkdir()
    for key in ("cosy", "dark"):
        (personas / f"{key}.toml").write_text(PERSONA.format(key=key), encoding="utf-8")
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "main.toml").write_text(CASES, encoding="utf-8")
    (cases / "extra.toml").write_text(EXTRA_CASES, encoding="utf-8")
    (tmp_path / "config.toml").write_text(CONFIG.format(max_usd=5.0), encoding="utf-8")
    (tmp_path / "prices.toml").write_text(PRICES, encoding="utf-8")
    monkeypatch.setattr(config, "DEFAULT_LEDGER", tmp_path / "spend.json")
    monkeypatch.setattr(cli, "LOG_DIR", tmp_path / "logs")
    for name in (
        "EVAL_PROD_URL",
        "EVAL_ADMIN_URL",
        "MLFLOW_TRACKING_URI",
        "EVAL_READER_A_EMAIL",
        "EVAL_READER_B_EMAIL",
    ):
        monkeypatch.delenv(name, raising=False)
    return {
        "personas": personas,
        "cases": cases,
        "config": tmp_path / "config.toml",
        "prices": tmp_path / "prices.toml",
        "root": tmp_path,
    }


def _dirs(files: dict[str, Path]) -> list[str]:
    return ["--personas-dir", str(files["personas"]), "--cases-dir", str(files["cases"])]


# --- parsing ----------------------------------------------------------------------------------


def test_engines_never_echo_parameters() -> None:
    engine = cli_db.make_engine(LOCAL_ADMIN)
    prod = cli_db.prod_engine(PROD_MARKER)
    try:
        for built in (engine, prod):
            assert built.hide_parameters is True and not built.echo
    finally:
        engine.dispose()
        prod.dispose()


def test_the_real_readers_are_the_ones_the_copy_knows() -> None:
    assert set(cli_db.REAL_READERS) == set(readers.READER_EMAIL_ENV)


def test_admin_url_prefers_eval_admin_url() -> None:
    assert cli_db.admin_url({"EVAL_ADMIN_URL": LOCAL_ADMIN, "POSTGRES_USER": "other"}) == LOCAL_ADMIN


def test_admin_url_is_built_from_the_apps_postgres_settings_on_the_maintenance_database() -> None:
    from sqlalchemy.engine import make_url

    environ = {
        "POSTGRES_USER": "app",
        "POSTGRES_PASSWORD": "p@ss/word",
        "POSTGRES_HOST": "db",
        "POSTGRES_PORT": "5433",
        "POSTGRES_DB": "agentic_librarian",
        "DATABASE_URL": "postgresql://x:y@elsewhere/agentic_librarian",
    }
    url = make_url(cli_db.admin_url(environ))

    assert (url.username, url.password, url.host, url.port, url.database) == (
        "app",
        "p@ss/word",
        "db",
        5433,
        "postgres",
    )
    defaults = make_url(cli_db.admin_url({"POSTGRES_USER": "app", "POSTGRES_PASSWORD": "pw"}))
    # GH #347: 127.0.0.1, not the app's "localhost": a host that tries IPv6 first waited about 2 s for every new
    # eval connection to be refused there. A POSTGRES_HOST that is set is used as it is.
    assert (defaults.host, defaults.port) == ("127.0.0.1", 5432)


def test_a_missing_setting_names_the_variable_never_a_value() -> None:
    with pytest.raises(cli_db.SettingError, match="POSTGRES_PASSWORD") as error:
        cli_db.admin_url({"POSTGRES_USER": "secret-user-marker"})
    assert "secret-user-marker" not in str(error.value)


def _raised(call: Any) -> BaseException:
    try:
        call()
    except BaseException as error:  # noqa: BLE001 - the test inspects whatever was raised
        return error
    raise AssertionError("nothing was raised")


def test_describe_error_shows_the_eval_packages_own_messages() -> None:
    from agentic_librarian.evals.cases import CaseFileError

    assert cli_db.describe_error(config.OverBudgetError("over")) == "OverBudgetError: over"
    assert cli_db.describe_error(CaseFileError("smoke.toml: bad")) == "CaseFileError: smoke.toml: bad"
    # The package's own refusals are EvalInputError (a ValueError), shown by their class.
    unset = _raised(lambda: readers.real_reader_email("reader_a", {}))
    assert isinstance(unset, ValueError)
    assert cli_db.describe_error(unset) == f"EvalInputError: {unset}" and "EVAL_READER_A_EMAIL" in str(unset)
    bad_key = _raised(lambda: readers.clone_email("NOT ok"))
    assert cli_db.describe_error(bad_key) == f"EvalInputError: {bad_key}"

    from dataclasses import replace

    from agentic_librarian.evals import runner, scorers
    from agentic_librarian.evals.cases import Case
    from agentic_librarian.evals.records import CaseRecord

    case = Case.model_validate({"id": "c", "reader": "cosy", "steps": [{"say": "hi", "expect": {"move": "answer"}}]})
    stray = CaseRecord(case_id="c", reader="cosy", steps=(replace(runner._step_record(case, 0), index=5),))
    outside = _raised(lambda: scorers.pick_count(stray, case))
    assert "outside the case" in str(outside)
    assert cli_db.describe_error(outside) == f"EvalInputError: {outside}"


def test_describe_error_withholds_other_messages() -> None:
    marker = "MARKER-VALUE-91c3"
    foreign = cli_db.describe_error(RuntimeError(f"parameters: {EMAIL_MARKER}"))
    assert EMAIL_MARKER not in foreign and foreign.startswith("RuntimeError")
    # Built here, raised here, or raised by a builtin an eval module called: all withheld.
    for error in (
        ValueError(marker),
        _raised(lambda: (_ for _ in ()).throw(ValueError(marker))),
        _raised(lambda: cli_db.admin_url({"POSTGRES_USER": "u", "POSTGRES_PASSWORD": "p", "POSTGRES_PORT": marker})),
    ):
        text = cli_db.describe_error(error)
        assert marker not in text and text.startswith("ValueError") and "withheld" in text


def test_describe_error_shows_where_validation_failed_never_the_value() -> None:
    from pydantic import BaseModel

    class Settings(BaseModel):
        port: int
        name: str

    marker = "MARKER-VALUE-5d0e"
    error = _raised(lambda: Settings.model_validate({"port": marker, "name": 7}))
    text = cli_db.describe_error(error)

    assert marker not in text
    assert text == "ValidationError: 2 errors: port (int_parsing); name (string_type)"


# --- db ---------------------------------------------------------------------------------------


def test_db_snapshot_without_dry_run_or_yes_refuses_before_reading_prod(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    calls: list[Any] = []
    monkeypatch.setattr(cli_db, "take_snapshot", lambda *a, **k: calls.append(k))

    assert cli.main(["db", "snapshot"]) == 1

    assert calls == []
    out = capsys.readouterr()
    assert "--yes" in out.err and "PROD-PASSWORD-MARKER" not in out.out + out.err


def _manifest() -> Manifest:
    return Manifest(
        snapshot_id="20261215",
        taken_at="2026-12-15T00:00:00+00:00",
        prod_alembic_revision="rev",
        catalog_row_counts={"works": 10},
        tables=("works",),
        columns={"works": ("id",)},
        absent_tables=(),
    )


def test_db_snapshot_with_yes_runs_the_dry_run_first_then_the_copy(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    calls: list[tuple[str, Path, bool]] = []

    def take(url: str, out_dir: Path, *, dry_run: bool) -> Manifest:
        calls.append((url, out_dir, dry_run))
        return _manifest()

    monkeypatch.setattr(cli_db, "take_snapshot", take)
    root = files["root"] / "snaps"

    assert cli.main(["db", "snapshot", "--yes", "--snapshot-root", str(root)]) == 0

    assert calls == [(PROD_MARKER, root, True), (PROD_MARKER, root, False)]
    out = capsys.readouterr()
    assert "20261215" in out.out and "db restore" in out.out
    assert "PROD-PASSWORD-MARKER" not in out.out + out.err


def test_db_snapshot_without_the_prod_setting_names_the_variable(
    files: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "snapshot", "--dry-run"]) == 1
    assert "EVAL_PROD_URL" in capsys.readouterr().err


def test_db_restore_uses_the_newest_snapshot_and_prints_counts(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = files["root"] / "snaps"
    for snapshot_id in ("20261201", "20261215"):
        (root / snapshot_id).mkdir(parents=True)
        (root / snapshot_id / "manifest.json").write_text(_manifest().to_json(), encoding="utf-8")
    (root / "20261216.partial").mkdir()
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    restored: list[tuple[Path, str]] = []
    monkeypatch.setattr(cli_db, "restore_template", lambda d, admin: restored.append((d, admin)) or TEMPLATE)

    assert cli.main(["db", "restore", "--snapshot-root", str(root)]) == 0

    assert restored == [(root / "20261215", LOCAL_ADMIN)]
    out = capsys.readouterr().out
    assert TEMPLATE in out and "works" in out and "10" in out and "pw-local-123" not in out


@pytest.mark.parametrize("name", [TEMPLATE, "eval_base_x", "agentic_librarian", "eval_", "eval_X", "postgres"])
def test_db_drop_refuses_templates_and_anything_but_a_run_database(
    name: str, files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    dropped: list[str] = []
    monkeypatch.setattr(cli_db, "drop_eval_database", lambda admin, n: dropped.append(n))

    assert cli.main(["db", "drop", name]) == 1

    assert dropped == []
    assert "refusing" in capsys.readouterr().err


def test_db_drop_drops_a_run_database(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(cli_db, "drop_eval_database", lambda admin, n: dropped.append((admin, n)))

    assert cli.main(["db", "drop", "eval_run_20261215_ab12cd34_1"]) == 0
    # A `db clone` copy is dropped the same way.
    assert cli.main(["db", "drop", "eval_scratch_one"]) == 0

    assert dropped == [(LOCAL_ADMIN, "eval_run_20261215_ab12cd34_1"), (LOCAL_ADMIN, "eval_scratch_one")]
    assert "eval_run_20261215_ab12cd34_1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name", ["scratch", "eval_", "eval_base_20990101", "eval_Upper", "eval_x;drop", "eval_" + "a" * 60]
)
def test_db_clone_refuses_a_bad_name_before_connecting(
    name: str, files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setattr(cli_db, "make_engine", lambda *a, **k: pytest.fail("connected"))

    assert cli.main(["db", "clone", "--as", name, "--template", TEMPLATE]) == 1
    assert "refusing" in capsys.readouterr().err


def test_newest_template_is_picked_by_name_and_announced(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli_db, "list_templates", lambda admin: ["eval_base_20261201", "eval_base_20261215"])

    assert cli_db.resolve_template(LOCAL_ADMIN, None) == "eval_base_20261215"
    assert "eval_base_20261215" in capsys.readouterr().out
    assert cli_db.resolve_template(LOCAL_ADMIN, "eval_base_20261201") == "eval_base_20261201"
    with pytest.raises(cli_db.RefusedError):
        cli_db.resolve_template(LOCAL_ADMIN, "eval_run_x")
    monkeypatch.setattr(cli_db, "list_templates", lambda admin: [])
    with pytest.raises(cli_db.RefusedError, match="db restore"):
        cli_db.resolve_template(LOCAL_ADMIN, None)


# --- readers ----------------------------------------------------------------------------------


class FakeSession:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def commit(self) -> None:
        self.log.append("commit")

    def rollback(self) -> None:
        self.log.append("rollback")


@pytest.fixture()
def template_db(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The template seen through fakes: who is in it, its seed date, and a session log."""
    state: dict[str, Any] = {"present": set(), "seeded_on": None, "log": [], "urls": []}
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setattr(cli_db, "assert_eval_database", lambda url, connect=True: state["urls"].append(url))

    @contextmanager
    def session(url: str) -> Iterator[FakeSession]:
        state["log"].append("open")
        yield FakeSession(state["log"])

    monkeypatch.setattr(cli_db, "eval_session", session)
    monkeypatch.setattr(readers, "read_seeded_on", lambda s: state["seeded_on"])
    monkeypatch.setattr(cli_db, "present_users", lambda s, emails: {e for e in emails if e in state["present"]})
    return state


def test_readers_seed_seeds_the_missing_personas_with_the_recorded_date(
    files: dict[str, Path],
    template_db: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    template_db["present"] = {"eval-template+cosy@example.invalid"}
    template_db["seeded_on"] = date(2026, 12, 15)
    seeded: list[tuple[str, date]] = []

    def seed(session: FakeSession, persona: Any, *, seeded_on: date) -> SeedReport:
        seeded.append((persona.key, seeded_on))
        return SeedReport(user_id=UUID(int=1), resolved=4, unresolved=[("Lost Book", "Someone")], ambiguous=[])

    monkeypatch.setattr(readers, "seed_template_reader", seed)

    assert cli.main(["readers", "seed", "--template", TEMPLATE, "--personas-dir", str(files["personas"])]) == 0

    assert seeded == [("dark", date(2026, 12, 15))]
    assert template_db["log"].count("commit") == 1
    assert template_db["urls"] and all(u.endswith(f"/{TEMPLATE}") for u in template_db["urls"])
    out = capsys.readouterr().out
    assert "cosy: already in the template" in out
    assert "dark: 4 history books seeded, 1 not in the catalog" in out and "Lost Book" in out


def test_readers_seed_uses_today_when_nothing_is_recorded_and_fails_on_any_failure(
    files: dict[str, Path],
    template_db: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seeded: list[tuple[str, date]] = []

    def seed(session: FakeSession, persona: Any, *, seeded_on: date) -> SeedReport:
        seeded.append((persona.key, seeded_on))
        if persona.key == "cosy":
            raise RuntimeError("a database error quoting parameters")
        return SeedReport(user_id=UUID(int=2), resolved=1, unresolved=[])

    monkeypatch.setattr(readers, "seed_template_reader", seed)

    assert cli.main(["readers", "seed", "--template", TEMPLATE, "--personas-dir", str(files["personas"])]) == 1

    assert seeded == [("cosy", date.today()), ("dark", date.today())]
    assert template_db["log"].count("rollback") == 1 and template_db["log"].count("commit") == 1
    out = capsys.readouterr().out
    assert "cosy: failed: RuntimeError" in out and "quoting parameters" not in out


def test_readers_seed_refuses_a_persona_with_a_real_readers_key(
    files: dict[str, Path],
    template_db: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (files["personas"] / "reader_b.toml").write_text(PERSONA.format(key="reader_b"), encoding="utf-8")
    monkeypatch.setattr(readers, "seed_template_reader", lambda *a, **k: pytest.fail("seeded"))

    assert cli.main(["readers", "seed", "--template", TEMPLATE, "--personas-dir", str(files["personas"])]) == 1
    assert "reader_b" in capsys.readouterr().err


def test_readers_copy_requires_yes(
    files: dict[str, Path],
    template_db: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    monkeypatch.setattr(readers, "copy_real_reader", lambda *a, **k: pytest.fail("copied"))

    assert cli.main(["readers", "copy", "--template", TEMPLATE]) == 1
    assert "--yes" in capsys.readouterr().err


def test_readers_copy_prints_counts_only_and_never_a_readers_data(
    files: dict[str, Path],
    template_db: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    monkeypatch.setenv("EVAL_READER_A_EMAIL", EMAIL_MARKER)
    monkeypatch.setenv("EVAL_READER_B_EMAIL", "b." + EMAIL_MARKER)
    prod_urls: list[str] = []

    @contextmanager
    def prod_session(url: str) -> Iterator[str]:
        prod_urls.append(url)
        yield "prod-session"

    monkeypatch.setattr(cli_db, "prod_session", prod_session)
    copied: list[tuple[str, str, date]] = []

    def copy(prod: str, eval_session: FakeSession, *, prod_email: str, key: str, copied_on: date) -> CopyReport:
        copied.append((key, prod_email, copied_on))
        if key == "reader_b":
            raise RuntimeError(f"(psycopg2.Error) params: {prod_email} 'MARKER-TITLE-55aa'")
        return CopyReport(key=key, history=12, to_read=3, suggestions=7, skipped_missing_work=1)

    monkeypatch.setattr(readers, "copy_real_reader", copy)

    assert cli.main(["readers", "copy", "--yes", "--template", TEMPLATE]) == 1

    assert copied == [("reader_a", EMAIL_MARKER, date.today()), ("reader_b", "b." + EMAIL_MARKER, date.today())]
    assert prod_urls == [PROD_MARKER, PROD_MARKER]
    assert template_db["log"].count("commit") == 1 and template_db["log"].count("rollback") == 1
    out = capsys.readouterr()
    assert "reader_a: 12 history, 3 To Read, 7 pitches, 1 skipped (not in the snapshot)" in out.out
    assert "reader_b: failed: RuntimeError" in out.out
    seen = out.out + out.err + caplog.text
    for marker in (EMAIL_MARKER, "MARKER-TITLE-55aa", "PROD-PASSWORD-MARKER", "pw-local-123"):
        assert marker not in seen


def test_readers_copy_skips_readers_already_in_the_template(
    files: dict[str, Path],
    template_db: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    template_db["present"] = {"eval-template+reader_a@example.invalid", "eval-template+reader_b@example.invalid"}
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    monkeypatch.setattr(cli_db, "prod_session", lambda url: pytest.fail("read prod"))

    assert cli.main(["readers", "copy", "--yes", "--template", TEMPLATE]) == 0
    out = capsys.readouterr().out
    assert "reader_a: already in the template" in out and "reader_b: already in the template" in out


# --- cases ------------------------------------------------------------------------------------


def test_db_snapshot_dry_run_reads_prod_once_and_writes_nothing(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    calls: list[bool] = []
    root = files["root"] / "snaps"

    def take(url: str, out_dir: Path, *, dry_run: bool) -> Manifest:
        calls.append(dry_run)
        print("  works          10 rows")  # take_snapshot prints the counts itself
        return _manifest()

    monkeypatch.setattr(cli_db, "take_snapshot", take)

    assert cli.main(["db", "snapshot", "--dry-run", "--snapshot-root", str(root)]) == 0

    assert calls == [True]
    assert not root.exists()
    out = capsys.readouterr()
    assert "10 rows" in out.out and "PROD-PASSWORD-MARKER" not in out.out + out.err


def test_db_snapshot_refuses_before_reading_prod_when_todays_snapshot_exists(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from datetime import UTC, datetime

    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    root = files["root"] / "snaps"
    existing = root / datetime.now(UTC).strftime("%Y%m%d")
    existing.mkdir(parents=True)
    monkeypatch.setattr(cli_db, "take_snapshot", lambda *a, **k: pytest.fail("read prod"))

    assert cli.main(["db", "snapshot", "--yes", "--snapshot-root", str(root)]) == 1
    err = capsys.readouterr().err
    assert str(existing) in err and "withheld" not in err


def test_db_clone_goes_through_the_one_clone_function(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals.snapshot import DatabaseExistsError

    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    cloned: list[tuple[str, str, str]] = []
    monkeypatch.setattr(cli_db, "clone_database", lambda admin, t, n: cloned.append((admin, t, n)) or "url")

    assert cli.main(["db", "clone", "--as", "eval_test_look", "--template", TEMPLATE]) == 0
    assert cloned == [(LOCAL_ADMIN, TEMPLATE, "eval_test_look")]
    assert "Created eval_test_look from eval_base_20261215" in capsys.readouterr().out

    def exists(*args: Any) -> str:
        raise DatabaseExistsError("database eval_test_look already exists")

    monkeypatch.setattr(cli_db, "clone_database", exists)
    assert cli.main(["db", "clone", "--as", "eval_test_look", "--template", TEMPLATE]) == 1
    assert "eval_test_look already exists" in capsys.readouterr().err


def test_the_eval_package_raises_no_plain_value_error() -> None:
    import ast

    package = Path(cli_db.__file__).parent
    plain = [
        f"{path.name}:{node.lineno}"
        for path in sorted(package.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and isinstance(node.exc.func, ast.Name)
        and node.exc.func.id == "ValueError"
    ]
    assert plain == []
