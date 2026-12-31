"""The ``librarian-eval`` command: parsing, settings, refusals, and what each command prints.

Every database, prod and model step is faked; nothing here opens a database, reaches prod or
calls a model. ``run``'s two refusals go through the real ``run_suite`` with only its
database steps faked.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from agentic_librarian.evals import cli, config, suite, terminal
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
        (
            ["compare", "--base", "b1", "b2", "--candidate", "c1"],
            {"base": ["b1", "b2"], "candidate": ["c1"], "comparison": None},
        ),
        (["compare", "--comparison", "flash-lite"], {"comparison": "flash-lite", "base": None, "candidate": None}),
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
        ["compare"],
        ["compare", "--base", "b1"],
        ["compare", "--candidate", "c1"],
        ["compare", "--comparison", "x", "--base", "b1", "--candidate", "c1"],
        ["compare", "--comparison", "x", "--candidate", "c1"],
    ],
)
def test_bad_arguments_are_refused_by_the_parser(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 2


def test_importing_cli_cli_db_and_report_loads_no_adk_agents_or_mlflow() -> None:
    code = (
        "import sys\n"
        "import agentic_librarian.evals.cli, agentic_librarian.evals.cli_db, agentic_librarian.evals.report\n"
        "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents', 'mlflow')))\n"
        "print(loaded)\n"
        "import agentic_librarian.core.ideas_models as probe\n"
        "print(probe.__file__)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    # This checkout's code: from a worktree the shared venv's path file would load the main checkout's instead.
    src = Path(__file__).resolve().parents[2] / "src"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(src), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert Path(done.stdout.strip().splitlines()[-1]).resolve().is_relative_to(src.resolve())


# --- settings ---------------------------------------------------------------------------------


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


def test_ctrl_c_prints_one_line_and_exits_130(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(args: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "cmd_cases_check", interrupted)

    assert cli.main(["cases", "check"]) == cli.INTERRUPTED_EXIT == 130
    err = capsys.readouterr().err
    assert err == "interrupted\n" and "Traceback" not in err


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


def _captured_run(files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, *extra: str) -> dict[str, Any]:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///t.db")
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(suite, "run_suite", lambda cfg, cases, **k: calls.append(k) or ["r"])
    assert cli.main(_run_argv(files, *extra)) == 0
    (call,) = calls
    return call


def test_run_prints_each_runs_link_when_the_tracking_store_is_a_server(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import mlflow

    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        kwargs["experiment_ids"].update({"run-a": "7", "run-b": "7"})
        return ["run-a", "run-b"]

    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    # Never contacted: the suite reports each run's experiment, so no server call is made.
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    monkeypatch.setattr(suite, "run_suite", run_suite)
    monkeypatch.setattr(mlflow, "get_run", lambda run_id: pytest.fail("asked the tracking server"))

    assert cli.main(_run_argv(files)) == 0

    out = capsys.readouterr().out
    for run_id in ("run-a", "run-b"):
        assert f"Run link: http://127.0.0.1:9/#/experiments/7/runs/{run_id}" in out
    assert out.rstrip().splitlines()[-1] == "Next: librarian-eval report run-a run-b"


def test_run_prints_no_run_link_for_a_local_store(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        kwargs["experiment_ids"].update({"run-a": "7"})
        return ["run-a"]

    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///t.db")
    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files)) == 0

    assert "Run link" not in capsys.readouterr().out


def test_report_ends_naming_the_judge_command_with_the_run_ids(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    report_runs["runs"].update({"r1": _repeat("r1", 2), "r2": _repeat("r2", 2)})

    assert cli.main(["report", "r1", "r2"]) == 0

    assert capsys.readouterr().out.rstrip().splitlines()[-1] == "Next: librarian-eval judge r1 r2"


def test_run_passes_the_comparison_and_the_role(files: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    call = _captured_run(files, monkeypatch, "--comparison", "critic-trial", "--role", "base")
    assert call["comparison"] == "critic-trial" and call["role"] == "base"


def test_run_role_is_candidate_unless_the_configuration_is_the_baseline(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _captured_run(files, monkeypatch)["role"] == "candidate"
    assert _captured_run(files, monkeypatch)["comparison"] is None
    files["config"].write_text(CONFIG.format(max_usd=5.0).replace('"test"', '"baseline"'), encoding="utf-8")
    assert _captured_run(files, monkeypatch)["role"] == "base"
    assert _captured_run(files, monkeypatch, "--role", "candidate")["role"] == "candidate"


@pytest.mark.parametrize("name", ["Has Space", "UPPER", "a/b", ""])
def test_run_refuses_a_malformed_comparison_before_anything_runs(
    name: str,
    files: dict[str, Path],
    suite_probe: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)

    assert cli.main(_run_argv(files, "--comparison", name)) == 1

    out = capsys.readouterr()
    assert suite_probe == [] and "comparison" in out.err and "Plan:" not in out.out


def test_run_names_a_misspelt_setting_to_the_operator_and_runs_nothing(
    files: dict[str, Path], suite_probe: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    files["config"].write_text(
        CONFIG.format(max_usd=5.0) + '[settings]\nCHAT_INTERACTION_API = "on"\n', encoding="utf-8"
    )

    assert cli.main(_run_argv(files)) == 1

    out = capsys.readouterr()
    assert suite_probe == [] and "Plan:" not in out.out
    assert "CHAT_INTERACTION_API" in out.err
    assert all(known in out.err for known in config.KNOWN_SETTINGS)
    assert "(root)" not in out.err


@pytest.mark.parametrize(
    "switch",
    [
        "CHAT_CRITIC_VERDICT",
        "CHAT_EXPLORER_LIST",
        "CHAT_INTERACTIONS_API",
        "CHAT_READER_PROFILE",
        "CHAT_GENRE_SEARCH",
        "CHAT_SERIES_ORDER",
    ],
)
def test_run_refuses_a_chat_switch_set_around_it_that_the_configuration_does_not_set(
    switch: str,
    files: dict[str, Path],
    suite_probe: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv(switch, "stray-value-913")

    assert cli.main(_run_argv(files)) == 1

    out = capsys.readouterr()
    assert suite_probe == [] and "Plan:" not in out.out  # refused before the estimate, nothing charged
    assert switch in out.err and "stray-value-913" not in out.err


def test_run_refuses_genre_search_without_the_reader_profile_before_any_estimate(
    files: dict[str, Path], suite_probe: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    files["config"].write_text(CONFIG.format(max_usd=5.0) + '[settings]\nCHAT_GENRE_SEARCH = "on"\n', encoding="utf-8")

    assert cli.main(_run_argv(files)) == 1

    out = capsys.readouterr()
    assert suite_probe == [] and "Plan:" not in out.out and "Estimate:" not in out.out
    assert "CHAT_GENRE_SEARCH needs CHAT_READER_PROFILE" in out.err


def test_run_takes_a_chat_switch_the_configuration_sets_whatever_the_environment_says(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAT_EXPLORER_LIST", "off")
    files["config"].write_text(CONFIG.format(max_usd=5.0) + '[settings]\nCHAT_EXPLORER_LIST = "on"\n', encoding="utf-8")

    call = _captured_run(files, monkeypatch)

    assert call["template"] == TEMPLATE  # it ran; the configuration's value is applied by run_suite


def test_run_still_withholds_the_values_of_other_config_errors(
    files: dict[str, Path], suite_probe: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    files["config"].write_text(CONFIG.format(max_usd='"secret-value-xyz"'), encoding="utf-8")

    assert cli.main(_run_argv(files)) == 1

    err = capsys.readouterr().err
    assert "secret-value-xyz" not in err and "max_usd" in err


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


def _repeat(run_id: str, n_cases: int, name: str = "test", errored: int = 0) -> Any:
    from dataclasses import replace

    from agentic_librarian.evals import report, runner
    from agentic_librarian.evals.cases import Case
    from agentic_librarian.evals.records import CaseRecord

    results = []
    for i in range(n_cases):
        case = Case.model_validate(
            {"id": f"c{i}", "reader": "cosy", "steps": [{"say": "hi", "expect": {"move": "answer"}}]}
        )
        step = replace(runner._errored_step(case, "boom"), error="boom" if i < errored else None)
        record = CaseRecord(case_id=case.id, reader=case.reader, steps=(step,))
        results.append(report.CaseResult(case=case, record=record, scores={"presented": True}))
    return report.RepeatResult(run_id, {"config.name": name, "case_set_hash": "h"}, {}, tuple(results))


@pytest.fixture()
def report_runs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """report.read_repeat faked from a dict of run id -> RepeatResult (or an exception)."""
    import mlflow

    from agentic_librarian.evals import report

    runs: dict[str, Any] = {}
    uris: list[str] = []
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///tracking-marker.db")
    monkeypatch.setattr(mlflow, "set_tracking_uri", uris.append)

    def read(run_id: str, judge: Any = None) -> Any:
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


def test_report_exits_non_zero_after_printing_when_a_run_mostly_errored(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    report_runs["runs"].update({"r1": _repeat("r1", 4), "r2": _repeat("r2", 4, errored=1)})

    assert cli.main(["report", "r1", "r2"]) == 1
    out = capsys.readouterr()
    assert "# Librarian eval summary" in out.out
    assert "r2: 25.0% of its message steps errored" in out.err and "more than 20%" in out.err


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


COMPARE_PARAMS = {
    "config.name": "test",
    "case_set_hash": "h",
    "snapshot_id": "20261215",
    "template": "eval_base_20261215",
    "template_readers_sha256": "r",
    "prices_sha256": "p",
    "personas_sha256": "s",
}


def _compare_repeat(run_id: str, n_cases: int, errored: int = 0, **params: str) -> Any:
    from dataclasses import replace

    return replace(_repeat(run_id, n_cases, errored=errored), params={**COMPARE_PARAMS, **params})


def test_compare_prints_the_comparison_and_exits_non_zero_after_printing_when_a_side_mostly_errored(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    report_runs["runs"].update(
        {
            "b1": _compare_repeat("b1", 5),
            "b2": _compare_repeat("b2", 5),
            "c1": _compare_repeat("c1", 5, errored=2, **{"models.librarian": "m2"}),
        }
    )

    assert cli.main(["compare", "--base", "b1", "b2", "--candidate", "c1"]) == 1

    out = capsys.readouterr()
    assert "# Librarian eval comparison" in out.out and "## Per scorer" in out.out
    assert "candidate side's numbers are not reliable" in out.out
    assert "models.librarian" in out.err and "more than 20%" in out.err and "candidate" in out.err


def test_compare_refuses_sides_that_are_not_like_for_like(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    report_runs["runs"].update({"b1": _compare_repeat("b1", 5), "c1": _compare_repeat("c1", 5, case_set_hash="other")})

    assert cli.main(["compare", "--base", "b1", "--candidate", "c1"]) == 1

    out = capsys.readouterr()
    assert "SideMismatch" in out.err and "case_set_hash" in out.err and "'other'" in out.err
    assert "# Librarian eval comparison" not in out.out


def test_compare_names_no_real_readers_case_on_the_terminal(
    report_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    from dataclasses import replace

    def real(repeat: Any, flip: bool = False) -> Any:
        cases = []
        for i, result in enumerate(repeat.cases):
            case = result.case.model_copy(update={"id": f"secret_case_{i}", "reader": "reader_a"})
            scores = {"presented": not (flip and i == 0), "judge.fits": True}
            cases.append(replace(result, case=case, scores=scores, uncounted_judges=frozenset({"judge.reasons"})))
        return replace(repeat, cases=tuple(cases))

    report_runs["runs"].update(
        {
            "b1": real(_compare_repeat("b1", 6)),
            "c1": real(_compare_repeat("c1", 6, errored=1, **{"models.librarian": "m2"}), flip=True),
        }
    )

    cli.main(["compare", "--base", "b1", "--candidate", "c1"])

    out = capsys.readouterr()
    assert "Warning:" in out.err and "judge.reasons" in out.err  # warnings were printed...
    assert "secret_case" not in out.err and "secret_case" not in out.out  # ...naming no case of theirs
    assert "1 of the real readers' cases became failing" in out.out


def test_compare_by_name_reads_the_sides_the_tags_name(
    report_runs: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import compare

    report_runs["runs"].update({"b1": _compare_repeat("b1", 5), "c1": _compare_repeat("c1", 5)})
    asked: list[tuple[str, str | None]] = []

    def find(name: str, candidate_config: str | None = None) -> tuple[list[str], list[str]]:
        asked.append((name, candidate_config))
        return ["b1"], ["c1"]

    monkeypatch.setattr(compare, "find_comparison_runs", find)

    assert cli.main(["compare", "--comparison", "flash-lite"]) == 0
    assert cli.main(["compare", "--comparison", "flash-lite", "--candidate-config", "critic-on"]) == 0

    assert asked == [("flash-lite", None), ("flash-lite", "critic-on")]
    assert "| Runs (one per repeat) | b1 | c1 |" in capsys.readouterr().out


def test_candidate_config_belongs_with_comparison(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["compare", "--base", "b1", "--candidate", "c1", "--candidate-config", "x"])
    assert "--candidate-config" in capsys.readouterr().err


# --- run logging -------------------------------------------------------------------------------


def test_run_sends_every_log_record_to_the_file_and_only_the_terminal_loggers_to_the_terminal(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = "MARKER-TITLE-LOG-4b2c"
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    root = logging.getLogger()
    before = (list(root.handlers), root.level)

    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        logging.getLogger("agentic_librarian.chat.fake").warning("a pick: %s", marker)
        logging.getLogger("agentic_librarian.chat.fake").error("an error naming %s", marker)
        logging.getLogger("some.library").warning("library says %s", marker)
        # An eval module's own logger is not trusted: its records can quote an exception.
        logging.getLogger("agentic_librarian.evals.suite").warning("evals warning about %s", marker)
        logging.getLogger("agentic_librarian.evals.suite").info("evals info stays in the file")
        terminal.case_step_failed("case-one", 1, RuntimeError(marker))
        return ["r"]

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--smoke")) == 0

    out = capsys.readouterr()
    assert marker not in out.out and marker not in out.err
    assert "case-one step 1 failed (RuntimeError)" in out.err
    assert "evals warning" not in out.err and "evals info" not in out.err
    (log_file,) = (files["root"] / "logs").glob("librarian-eval-*.log")
    text = log_file.read_text(encoding="utf-8")
    assert text.count(marker) == 4 and "evals info stays" in text and "case-one step 1 failed" in text
    assert f"Log file: {log_file}" in out.out
    assert "mlruns" not in out.out
    assert (list(root.handlers), root.level) == before


def test_run_restores_logging_when_the_suite_fails(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    root = logging.getLogger()
    before = (list(root.handlers), root.level)

    def run_suite(*a: Any, **k: Any) -> list[str]:
        raise config.OverBudgetError("over")

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--smoke")) == 1
    assert (list(root.handlers), root.level) == before
    assert "OverBudgetError: over" in capsys.readouterr().err


# --- db snapshot, more -------------------------------------------------------------------------


# --- run: the process's own streams --------------------------------------------------------------


def test_run_sends_anything_printed_during_the_suite_to_the_log_file(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    from agentic_librarian.core import search_log

    marker = "MARKER-TITLE-STREAM-c4d2"
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    # A library logger built before the run, holding the terminal stream and not propagating.
    library = logging.getLogger("fake.library.with.own.handler")
    library.addHandler(logging.StreamHandler(sys.stderr))
    library.propagate = False
    streams_before = (sys.stdout, sys.stderr)

    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        print(f"printed {marker}")
        sys.stderr.write(f"stderr {marker}\n")
        search_log.log_audiobook_discarded(caller="test", title=marker, path="schema")
        library.warning("library %s", marker)
        return ["run-x", "run-y"]

    monkeypatch.setattr(suite, "run_suite", run_suite)
    try:
        assert cli.main(_run_argv(files, "--smoke")) == 0
        restored_library_stream = library.handlers[0].stream
    finally:
        library.handlers.clear()
        library.propagate = True

    assert (sys.stdout, sys.stderr) == streams_before
    assert restored_library_stream is streams_before[1]
    out = capsys.readouterr()
    assert marker not in out.out + out.err
    assert "librarian-eval report run-x run-y" in out.out and "MLflow runs: run-x run-y" in out.out
    (log_file,) = (files["root"] / "logs").glob("*.log")
    text = log_file.read_text(encoding="utf-8")
    assert f"printed {marker}" in text and f"stderr {marker}" in text and "library " + marker in text
    assert search_log.AUDIOBOOK_DISCARDED in text and text.count(marker) == 4


def test_run_restores_the_streams_and_reports_the_error_on_the_terminal_when_the_suite_fails(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    marker = "MARKER-TITLE-FAIL-77ab"
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    streams_before = (sys.stdout, sys.stderr)

    def run_suite(*a: Any, **k: Any) -> list[str]:
        print(f"printed {marker}")
        raise RuntimeError(f"a driver error quoting {marker}")

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--smoke")) == 1

    assert (sys.stdout, sys.stderr) == streams_before
    out = capsys.readouterr()
    assert marker not in out.out + out.err
    assert "error: RuntimeError (message withheld" in out.err


def test_the_run_log_is_private_where_the_platform_allows(files: dict[str, Path]) -> None:
    import os
    import stat

    with cli.run_logging("t") as log:
        pass
    assert log.path.parent == files["root"] / "logs"
    assert log.path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(log.path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(log.path.stat().st_mode) == 0o600


def test_a_config_that_fails_validation_names_the_field_never_the_value(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = "MARKER-CONFIG-0b8f"
    files["config"].write_text(CONFIG.format(max_usd=f'"{marker}"'), encoding="utf-8")
    monkeypatch.setattr(suite, "run_suite", lambda *a, **k: pytest.fail("ran"))

    assert cli.main(_run_argv(files)) == 1

    err = capsys.readouterr().err
    assert marker not in err
    assert "ValidationError: 1 error: max_usd (float_parsing)" in err


@pytest.mark.parametrize("content", ['case = "oops"', "case = [1]"])
def test_run_with_a_case_file_of_the_wrong_shape_names_the_file(
    files: dict[str, Path], tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    odd = tmp_path / "elsewhere" / "odd.toml"
    odd.parent.mkdir()
    odd.write_text(content, encoding="utf-8")

    assert cli.main(_run_argv(files, "--cases", str(odd))) == 1

    err = capsys.readouterr().err
    assert "CaseFileError: odd.toml: 'case' must be [[case]] tables" in err and "withheld" not in err


def test_run_cases_may_name_several_tags_and_takes_each_case_once(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The scouts' comparison runs the cases for new books, the precise ones and its own, without retagging the cases
    of the main comparison (that would change its case-set hash; GH #360)."""
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///t.db")
    calls: list[list[Any]] = []
    monkeypatch.setattr(suite, "run_suite", lambda cfg, cases, **k: calls.append(cases) or ["r"])

    assert cli.main(_run_argv(files, "--cases", "chat,smoke,recommend")) == 0
    assert [c.id for c in calls[0]] == ["chat-dark", "smoke-one"]  # in the order of the files, smoke-one once

    assert cli.main(_run_argv(files, "--cases", "chat,no-such-tag")) == 1
    assert "no-such-tag" in capsys.readouterr().err


_SCOUTS_CONFIG = (
    '[settings]\nCHAT_IDEAS = "on"\nANALYST_IDEAS_MODEL = "m"\nCHAT_CYCLE_CRITIC = "on"\nCRITIC_IDEAS_MODEL = "m"\n'
    'CHAT_FINDING_SCOUTS = "on"\n'
)


def test_run_of_the_scouts_refuses_before_any_estimate_without_their_key_and_contact(
    files: dict[str, Path], suite_probe: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("HARDCOVER_API_KEY", "key-value-4411")
    monkeypatch.delenv("OPEN_LIBRARY_CONTACT", raising=False)
    files["config"].write_text(CONFIG.format(max_usd=5.0) + _SCOUTS_CONFIG, encoding="utf-8")

    assert cli.main(_run_argv(files)) == 1

    out = capsys.readouterr()
    assert suite_probe == [] and "Plan:" not in out.out and "Estimate:" not in out.out
    assert "OPEN_LIBRARY_CONTACT is not set" in out.err and "HARDCOVER_API_KEY" not in out.err
    assert "key-value-4411" not in out.err + out.out


def test_run_of_the_scouts_with_their_key_and_contact_goes_on(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARDCOVER_API_KEY", "key-value-4411")
    monkeypatch.setenv("OPEN_LIBRARY_CONTACT", "someone@example.invalid")
    files["config"].write_text(CONFIG.format(max_usd=5.0) + _SCOUTS_CONFIG, encoding="utf-8")

    call = _captured_run(files, monkeypatch)

    assert call is not None


def test_run_names_the_kept_databases_at_the_end_and_how_to_check_their_usage_rows(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """GH #190: a --keep-database run says which databases it kept (names only), so a row-by-row check can find them."""
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///tracking-marker.db")

    def run_suite(cfg: Any, cases: list[Any], **kwargs: Any) -> list[str]:
        kwargs["kept_databases"].extend(["eval_run_20261230_ab12cd34_1"])
        return ["run-a"]

    monkeypatch.setattr(suite, "run_suite", run_suite)

    assert cli.main(_run_argv(files, "--cases", "recommend", "--keep-database")) == 0

    out = capsys.readouterr().out
    assert "Kept run databases: eval_run_20261230_ab12cd34_1" in out
    assert "librarian-eval usage-rows run-a" in out
    assert "pw-local-123" not in out
