"""The ``librarian-eval`` command: parsing, settings, refusals, and what each command prints.

Every database, prod and model step is faked; nothing here opens a database, reaches prod or
calls a model. ``run``'s two refusals go through the real ``run_suite`` with only its
database steps faked.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agentic_librarian.evals import cli, config, readers, suite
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


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["db", "snapshot", "--dry-run"], {"dry_run": True, "yes": False}),
        (
            ["db", "snapshot", "--yes", "--snapshot-root", "x"],
            {"dry_run": False, "yes": True, "snapshot_root": Path("x")},
        ),
        (["db", "restore", "--snapshot", "20261215"], {"snapshot": "20261215"}),
        (
            ["db", "clone", "--as", "eval_test_a", "--template", TEMPLATE],
            {"as_name": "eval_test_a", "template": TEMPLATE},
        ),
        (["db", "drop", "eval_run_x"], {"name": "eval_run_x"}),
        (["readers", "seed"], {"template": None}),
        (["readers", "copy", "--yes"], {"yes": True}),
        (["cases", "check"], {}),
        (
            ["run", "--config", "c.toml", "--cases", "smoke", "--repeats", "2", "--keep-database"],
            {"config": Path("c.toml"), "cases": "smoke", "repeats": 2, "keep_database": True, "smoke": False},
        ),
        (["run", "--config", "c.toml", "--smoke"], {"smoke": True, "cases": None, "experiment": "librarian-eval"}),
        (["report", "r1", "r2"], {"run_ids": ["r1", "r2"]}),
    ],
)
def test_every_command_parses(argv: list[str], expected: dict[str, Any]) -> None:
    args = cli.build_parser().parse_args(argv)

    assert callable(args.handler)
    for key, value in expected.items():
        assert getattr(args, key) == value, key


@pytest.mark.parametrize(
    "argv",
    [
        ["run"],
        ["run", "--config", "c.toml", "--smoke", "--cases", "x"],
        ["run", "--config", "c.toml", "--smoke", "--repeats", "2"],
        ["run", "--config", "c.toml", "--repeats", "0"],
        ["db", "clone"],
        ["report"],
    ],
)
def test_bad_arguments_are_refused_by_the_parser(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 2


def test_importing_cli_and_report_loads_no_adk_agents_or_mlflow() -> None:
    code = (
        "import sys\n"
        "import agentic_librarian.evals.cli, agentic_librarian.evals.report\n"
        "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents', 'mlflow')))\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


# --- settings ---------------------------------------------------------------------------------


def test_engines_never_echo_parameters() -> None:
    engine = cli.make_engine(LOCAL_ADMIN)
    prod = cli.prod_engine(PROD_MARKER)
    try:
        for built in (engine, prod):
            assert built.hide_parameters is True and not built.echo
    finally:
        engine.dispose()
        prod.dispose()


def test_the_real_readers_are_the_ones_the_copy_knows() -> None:
    assert set(cli.REAL_READERS) == set(readers.READER_EMAIL_ENV)


def test_admin_url_prefers_eval_admin_url() -> None:
    assert cli.admin_url({"EVAL_ADMIN_URL": LOCAL_ADMIN, "POSTGRES_USER": "other"}) == LOCAL_ADMIN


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
    url = make_url(cli.admin_url(environ))

    assert (url.username, url.password, url.host, url.port, url.database) == (
        "app",
        "p@ss/word",
        "db",
        5433,
        "postgres",
    )
    defaults = make_url(cli.admin_url({"POSTGRES_USER": "app", "POSTGRES_PASSWORD": "pw"}))
    assert (defaults.host, defaults.port) == ("localhost", 5432)


def test_a_missing_setting_names_the_variable_never_a_value() -> None:
    with pytest.raises(cli.SettingError, match="POSTGRES_PASSWORD") as error:
        cli.admin_url({"POSTGRES_USER": "secret-user-marker"})
    assert "secret-user-marker" not in str(error.value)


def test_describe_error_withholds_messages_of_foreign_exceptions() -> None:
    assert cli.describe_error(ValueError("readable")) == "ValueError: readable"
    assert cli.describe_error(config.OverBudgetError("over")) == "OverBudgetError: over"
    foreign = cli.describe_error(RuntimeError(f"parameters: {EMAIL_MARKER}"))
    assert EMAIL_MARKER not in foreign and foreign.startswith("RuntimeError")


# --- db ---------------------------------------------------------------------------------------


def test_db_snapshot_without_dry_run_or_yes_refuses_before_reading_prod(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_PROD_URL", PROD_MARKER)
    calls: list[Any] = []
    monkeypatch.setattr(cli, "take_snapshot", lambda *a, **k: calls.append(k))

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

    monkeypatch.setattr(cli, "take_snapshot", take)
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
    monkeypatch.setattr(cli, "restore_template", lambda d, admin: restored.append((d, admin)) or TEMPLATE)

    assert cli.main(["db", "restore", "--snapshot-root", str(root)]) == 0

    assert restored == [(root / "20261215", LOCAL_ADMIN)]
    out = capsys.readouterr().out
    assert TEMPLATE in out and "works" in out and "10" in out and "pw-local-123" not in out


@pytest.mark.parametrize("name", [TEMPLATE, "eval_base_x", "agentic_librarian", "eval_test", "postgres"])
def test_db_drop_refuses_templates_and_anything_but_a_run_database(
    name: str, files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    dropped: list[str] = []
    monkeypatch.setattr(cli, "drop_run_database", lambda admin, n: dropped.append(n))

    assert cli.main(["db", "drop", name]) == 1

    assert dropped == []
    assert "refusing" in capsys.readouterr().err


def test_db_drop_drops_a_run_database(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "drop_run_database", lambda admin, n: dropped.append((admin, n)))

    assert cli.main(["db", "drop", "eval_run_20261215_ab12cd34_1"]) == 0

    assert dropped == [(LOCAL_ADMIN, "eval_run_20261215_ab12cd34_1")]
    assert "eval_run_20261215_ab12cd34_1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name", ["scratch", "eval_", "eval_base_20990101", "eval_Upper", "eval_x;drop", "eval_" + "a" * 60]
)
def test_db_clone_refuses_a_bad_name_before_connecting(
    name: str, files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setattr(cli, "make_engine", lambda *a, **k: pytest.fail("connected"))

    assert cli.main(["db", "clone", "--as", name, "--template", TEMPLATE]) == 1
    assert "refusing" in capsys.readouterr().err


def test_newest_template_is_picked_by_name_and_announced(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "list_templates", lambda admin: ["eval_base_20261201", "eval_base_20261215"])

    assert cli.resolve_template(LOCAL_ADMIN, None) == "eval_base_20261215"
    assert "eval_base_20261215" in capsys.readouterr().out
    assert cli.resolve_template(LOCAL_ADMIN, "eval_base_20261201") == "eval_base_20261201"
    with pytest.raises(cli.RefusedError):
        cli.resolve_template(LOCAL_ADMIN, "eval_run_x")
    monkeypatch.setattr(cli, "list_templates", lambda admin: [])
    with pytest.raises(cli.RefusedError, match="db restore"):
        cli.resolve_template(LOCAL_ADMIN, None)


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
    monkeypatch.setattr(cli, "assert_eval_database", lambda url, connect=True: state["urls"].append(url))

    @contextmanager
    def session(url: str) -> Iterator[FakeSession]:
        state["log"].append("open")
        yield FakeSession(state["log"])

    monkeypatch.setattr(cli, "eval_session", session)
    monkeypatch.setattr(readers, "read_seeded_on", lambda s: state["seeded_on"])
    monkeypatch.setattr(cli, "present_users", lambda s, emails: {e for e in emails if e in state["present"]})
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

    monkeypatch.setattr(cli, "prod_session", prod_session)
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
    monkeypatch.setattr(cli, "prod_session", lambda url: pytest.fail("read prod"))

    assert cli.main(["readers", "copy", "--yes", "--template", TEMPLATE]) == 0
    out = capsys.readouterr().out
    assert "reader_a: already in the template" in out and "reader_b: already in the template" in out


# --- cases ------------------------------------------------------------------------------------


def test_cases_check_counts_cases_by_tag_and_reader_and_prints_the_hash(
    files: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals.cases import case_set_hash, load_cases

    assert cli.main(["cases", "check", *_dirs(files)]) == 0

    out = capsys.readouterr().out
    expected_hash = case_set_hash(load_cases(files["cases"], ["cosy", "dark", "reader_a", "reader_b"]))
    assert expected_hash in out
    assert "3 cases, 3 message steps" in out
    for line in ("smoke: 1", "recommend: 1", "generic: 1", "chat: 1", "cosy: 1", "dark: 1", "reader_a: 1"):
        assert line in out


def test_cases_check_fails_with_the_loaders_message(files: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    (files["cases"] / "broken.toml").write_text('[[case]]\nid = "x"\nreader = "nobody"\n', encoding="utf-8")

    assert cli.main(["cases", "check", *_dirs(files)]) == 1
    assert "broken.toml" in capsys.readouterr().err


# --- run --------------------------------------------------------------------------------------


def _run_argv(files: dict[str, Path], *extra: str) -> list[str]:
    return [
        "run",
        "--config",
        str(files["config"]),
        "--prices",
        str(files["prices"]),
        "--template",
        TEMPLATE,
        *_dirs(files),
        *extra,
    ]


@pytest.fixture()
def suite_probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Record whether run_suite got as far as tracing or a run database."""
    reached: list[str] = []

    def configure(uri: str, experiment: str) -> None:
        reached.append("configure_tracing")
        raise AssertionError("tracing configured")

    monkeypatch.setattr(suite, "configure_tracing", configure)
    monkeypatch.setattr(suite, "create_run_database", lambda *a: reached.append("create_run_database"))
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    return reached


def test_run_refuses_a_non_eval_database_before_anything_else(
    files: dict[str, Path], suite_probe: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", "postgresql://u:pw-remote-777@db.example.com:5432/postgres")

    assert cli.main(_run_argv(files)) == 1

    assert suite_probe == []
    err = capsys.readouterr().err
    assert "NotAnEvalDatabaseError" in err and "not a local host" in err and "pw-remote-777" not in err


def test_run_refuses_over_budget_before_anything_else(
    files: dict[str, Path], suite_probe: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setattr(suite, "assert_eval_database", lambda url, connect=True: None)
    monkeypatch.setattr(suite, "_template_readers", lambda url, readers: ({}, date.today()))
    monkeypatch.setattr(suite, "read_manifest", lambda url: _manifest())
    config.SpendLedger().add(59.99, "earlier-run", date.today())

    assert cli.main(_run_argv(files)) == 1

    assert suite_probe == []
    out = capsys.readouterr()
    assert "OverBudgetError" in out.err and "monthly budget" in out.err
    assert "Spent this month: $59.99" in out.out


def test_run_prints_the_plan_then_runs_the_suite_with_every_scorer(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals.scorers import SCORER_FUNCTIONS

    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///tracking-marker.db")
    config.SpendLedger().add(1.25, "earlier-run", date.today())
    calls: list[dict[str, Any]] = []

    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        calls.append({"config": cfg, "cases": cases, **kwargs})
        return ["run-a", "run-b"]

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--cases", "recommend", "--repeats", "2", "--keep-database")) == 0

    (call,) = calls
    assert [c.id for c in call["cases"]] == ["smoke-one"]
    assert call["config"].repeats == 2 and call["config"].name == "test"
    assert [s.name for s in call["scorers"]] == list(SCORER_FUNCTIONS)
    assert call["admin_url"] == LOCAL_ADMIN and call["template"] == TEMPLATE
    assert call["tracking_uri"] == "sqlite:///tracking-marker.db" and call["experiment"] == "librarian-eval"
    assert call["keep_database"] is True and call["prices_path"] == files["prices"]
    assert call["ledger"].path == files["root"] / "spend.json"
    out = capsys.readouterr().out
    assert "1 cases, 1 message steps per repeat, 2 repeats" in out
    assert "Estimate: $" in out and "Spent this month: $1.25 of $60.00" in out
    assert "about 24 model calls at 12 per message step" in out and "not a limit" in out
    assert "worst case" not in out.lower()
    assert "mlruns" in out and "not an MLflow server" in out
    log_line = next(line for line in out.splitlines() if line.startswith("Log file: "))
    assert Path(log_line.removeprefix("Log file: ")).parent == files["root"] / "logs"
    assert out.index("Estimate: $") < out.index("run-a")
    assert "librarian-eval report run-a run-b" in out
    assert "pw-local-123" not in out


def test_run_smoke_runs_the_smoke_cases_once(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///t.db")
    calls: list[tuple[Any, list[Any]]] = []
    monkeypatch.setattr(suite, "run_suite", lambda cfg, cases, **k: calls.append((cfg, cases)) or ["r"])

    assert cli.main(_run_argv(files, "--smoke")) == 0
    ((cfg, cases),) = calls
    assert cfg.repeats == 1 and [c.id for c in cases] == ["smoke-one"]


def test_run_cases_may_name_one_file(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///t.db")
    calls: list[list[Any]] = []
    monkeypatch.setattr(suite, "run_suite", lambda cfg, cases, **k: calls.append(cases) or ["r"])

    assert cli.main(_run_argv(files, "--cases", str(files["cases"] / "main.toml"))) == 0
    assert [c.id for c in calls[0]] == ["generic-real", "smoke-one"]


def test_run_with_no_matching_case_refuses(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///t.db")
    monkeypatch.setattr(suite, "run_suite", lambda *a, **k: pytest.fail("ran"))

    assert cli.main(_run_argv(files, "--cases", "no-such-tag")) == 1
    assert "no-such-tag" in capsys.readouterr().err


def test_run_without_a_tracking_uri_names_the_variable(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setattr(suite, "run_suite", lambda *a, **k: pytest.fail("ran"))

    assert cli.main(_run_argv(files)) == 1
    assert "MLFLOW_TRACKING_URI" in capsys.readouterr().err


# --- report -----------------------------------------------------------------------------------


def _repeat(run_id: str, n_cases: int, name: str = "test") -> Any:
    from agentic_librarian.evals import report
    from agentic_librarian.evals.cases import Case

    cases = tuple(
        report.CaseResult(
            case=Case.model_validate(
                {"id": f"c{i}", "reader": "cosy", "steps": [{"say": "hi", "expect": {"move": "answer"}}]}
            ),
            record=None,
            scores={"presented": True},
        )
        for i in range(n_cases)
    )
    return report.RepeatResult(run_id, {"config.name": name, "case_set_hash": "h"}, {}, cases)


@pytest.fixture()
def report_runs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """report.read_repeat faked from a dict of run id -> RepeatResult (or an exception)."""
    import mlflow

    from agentic_librarian.evals import report

    runs: dict[str, Any] = {}
    uris: list[str] = []
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///tracking-marker.db")
    monkeypatch.setattr(mlflow, "set_tracking_uri", uris.append)

    def read(run_id: str) -> Any:
        found = runs[run_id]
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(report, "read_repeat", read)
    return {"runs": runs, "uris": uris}


def test_report_prints_the_summary_of_the_runs(report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    report_runs["runs"].update({"r1": _repeat("r1", 2), "r2": _repeat("r2", 2)})

    assert cli.main(["report", "r1", "r2"]) == 0

    assert report_runs["uris"] == ["sqlite:///tracking-marker.db"]
    out = capsys.readouterr()
    assert "# Librarian eval summary" in out.out and "| r1 | 2 |" in out.out and "| r2 | 2 |" in out.out
    assert "| presented | 4 | 0 |" in out.out
    assert "Warning" not in out.err


def test_report_refuses_a_run_mlflow_does_not_know_naming_it(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    from mlflow.exceptions import MlflowException

    report_runs["runs"].update({"r1": _repeat("r1", 2), "nope": MlflowException("Run 'nope' not found")})

    assert cli.main(["report", "r1", "nope"]) == 1
    err = capsys.readouterr().err
    assert "nope" in err and "withheld" not in err and "MLFLOW_TRACKING_URI" in err


def test_report_refuses_a_run_with_no_cases(report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    report_runs["runs"].update({"r1": _repeat("r1", 2), "r0": _repeat("r0", 0)})

    assert cli.main(["report", "r1", "r0"]) == 1
    out = capsys.readouterr()
    assert "EmptyRunError" in out.err and "r0" in out.err
    assert "# Librarian eval summary" not in out.out


def test_report_warns_when_repeats_read_different_numbers_of_cases(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    report_runs["runs"].update({"r1": _repeat("r1", 3), "r2": _repeat("r2", 2)})

    assert cli.main(["report", "r1", "r2"]) == 0
    out = capsys.readouterr()
    assert "Warning:" in out.err and "r1: 3" in out.err and "r2: 2" in out.err
    assert "Warning:" in out.out


# --- run logging -------------------------------------------------------------------------------


def test_run_sends_app_log_records_to_a_file_and_only_safe_ones_to_the_terminal(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = "MARKER-TITLE-LOG-4b2c"
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000")
    root = logging.getLogger()
    before = (list(root.handlers), root.level)

    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        logging.getLogger("agentic_librarian.chat.fake").warning("a pick: %s", marker)
        logging.getLogger("agentic_librarian.chat.fake").error("an error naming %s", marker)
        logging.getLogger("some.library").warning("library says %s", marker)
        logging.getLogger("agentic_librarian.evals.suite").warning("SAFE-EVALS-WARNING")
        logging.getLogger("agentic_librarian.evals.suite").info("evals info stays in the file")
        return ["r"]

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--smoke")) == 0

    out = capsys.readouterr()
    assert marker not in out.out and marker not in out.err
    assert "SAFE-EVALS-WARNING" in out.err and "evals info" not in out.err
    (log_file,) = (files["root"] / "logs").glob("librarian-eval-*.log")
    text = log_file.read_text(encoding="utf-8")
    assert text.count(marker) == 3 and "SAFE-EVALS-WARNING" in text and "evals info stays" in text
    assert f"Log file: {log_file}" in out.out
    assert "mlruns" not in out.out
    assert (list(root.handlers), root.level) == before


def test_run_restores_logging_when_the_suite_fails(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000")
    root = logging.getLogger()
    before = (list(root.handlers), root.level)

    def run_suite(*a: Any, **k: Any) -> list[str]:
        raise config.OverBudgetError("over")

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--smoke")) == 1
    assert (list(root.handlers), root.level) == before
    assert "OverBudgetError: over" in capsys.readouterr().err


# --- db snapshot, more -------------------------------------------------------------------------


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

    monkeypatch.setattr(cli, "take_snapshot", take)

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
    monkeypatch.setattr(cli, "take_snapshot", lambda *a, **k: pytest.fail("read prod"))

    assert cli.main(["db", "snapshot", "--yes", "--snapshot-root", str(root)]) == 1
    err = capsys.readouterr().err
    assert str(existing) in err and "withheld" not in err


def test_db_clone_goes_through_the_one_clone_function(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals.snapshot import DatabaseExistsError

    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    cloned: list[tuple[str, str, str]] = []
    monkeypatch.setattr(cli, "clone_database", lambda admin, t, n: cloned.append((admin, t, n)) or "url")

    assert cli.main(["db", "clone", "--as", "eval_test_look", "--template", TEMPLATE]) == 0
    assert cloned == [(LOCAL_ADMIN, TEMPLATE, "eval_test_look")]
    assert "Created eval_test_look from eval_base_20261215" in capsys.readouterr().out

    def exists(*args: Any) -> str:
        raise DatabaseExistsError("database eval_test_look already exists")

    monkeypatch.setattr(cli, "clone_database", exists)
    assert cli.main(["db", "clone", "--as", "eval_test_look", "--template", TEMPLATE]) == 1
    assert "eval_test_look already exists" in capsys.readouterr().err
