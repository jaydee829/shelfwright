"""The terminal logger: the only log records ``librarian-eval run`` lets reach the terminal.

Each helper must show a case id, a step number, a run id, counts, dollars and an exception's
TYPE, never an exception's message. A structural test keeps every use of the terminal logger
inside ``evals/terminal.py``, with message constants and safe arguments only.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from agentic_librarian.evals import terminal

MARKER = "MARKER-TITLE-TERMINAL-81f0"
PACKAGE = Path(terminal.__file__).parent


class _BoomError(RuntimeError):
    pass


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == terminal.TERMINAL_LOGGER]


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (lambda e: terminal.case_step_failed("case-one", 2, e), ["case-one", "step 2", "_BoomError"]),
        (lambda e: terminal.case_clone_failed("case-one", e), ["case-one", "_BoomError"]),
        (lambda e: terminal.prompts_not_attached("run123", e), ["run123", "_BoomError"]),
        (lambda e: terminal.spend_unknown("run123", e), ["run123", "_BoomError"]),
        (lambda e: terminal.ledger_write_failed("run123", 1.5, e), ["run123", "$1.50", "_BoomError"]),
        (lambda e: terminal.metrics_not_logged("run123", 1.5, e), ["run123", "$1.50", "_BoomError"]),
        # Under a dollar: four decimals, never "$0.00" for a sum that was spent (GH #190).
        (lambda e: terminal.ledger_write_failed("run123", 0.0043, e), ["run123", "$0.0043", "_BoomError"]),
        (lambda e: terminal.metrics_not_logged("run123", 0.0043, e), ["run123", "$0.0043", "_BoomError"]),
        (lambda e: terminal.claude_rows_unpriced(0.08, e), ["$0.0800", "_BoomError"]),
    ],
)
def test_each_helper_shows_ids_counts_and_the_type_never_the_message(
    call: object, expected: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    try:
        raise _BoomError(f"turn failed on {MARKER}")
    except _BoomError as error:
        call(error)  # type: ignore[operator]

    (record,) = _records(caplog)
    text = record.getMessage()
    assert MARKER not in text
    for part in expected:
        assert part in text
    assert record.exc_info is None and record.stack_info is None


def test_unmeasured_shows_counts_and_case_ids(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    terminal.unmeasured_steps(2, ("case-a", "case-b"), 1, ("case-c",))

    (record,) = _records(caplog)
    assert record.getMessage() == (
        "2 message steps ran with no model call in the trace (cases: case-a, case-b); 1 failed before"
        " their first model call (cases: case-c); charged at the estimate"
    )


def test_dollars_under_one_show_four_decimals_and_a_dollar_or_more_two(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    terminal.repeat_charged(1, "run123", 0.0043377)
    terminal.repeat_charged(2, "run456", 4.2449)
    terminal.pending_entries(1, 0.08)

    assert [r.getMessage() for r in _records(caplog)][:2] == [
        "repeat 1: MLflow run run123, $0.0043 charged",
        "repeat 2: MLflow run run456, $4.24 charged",
    ]
    assert "($0.0800 at their estimates)" in _records(caplog)[2].getMessage()


def test_a_kept_database_without_a_run_says_there_is_nothing_to_check(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    terminal.database_kept(1, "eval_run_a_1", "")

    assert [r.getMessage() for r in _records(caplog)] == [
        "repeat 1: run database eval_run_a_1 kept; no MLflow run was started, so it has no traces to check"
    ]


def test_the_terminal_logger_is_an_ordinary_child_of_the_eval_loggers() -> None:
    # Outside `run` nothing redirects it: it propagates like any other logger.
    logger = logging.getLogger(terminal.TERMINAL_LOGGER)
    assert logger.propagate is True
    assert logger.handlers == []
    assert logger.name.startswith("agentic_librarian.evals.")


# --- structure --------------------------------------------------------------------------------

_SAFE_ANNOTATIONS = {"str", "int", "float", "tuple[str, ...]"}


def _terminal_references(tree: ast.AST) -> list[int]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value == terminal.TERMINAL_LOGGER:
            hits.append(node.lineno)
        if isinstance(node, ast.Name) and node.id in ("_terminal", "TERMINAL_LOGGER"):
            hits.append(node.lineno)
    return hits


def test_only_terminal_py_touches_the_terminal_logger() -> None:
    outside = {
        path.name: _terminal_references(ast.parse(path.read_text(encoding="utf-8")))
        for path in PACKAGE.glob("*.py")
        if path.name not in ("terminal.py",)
    }
    # cli.py names the logger once, to filter on it.
    allowed = {"cli.py"}
    assert {name: lines for name, lines in outside.items() if lines and name not in allowed} == {}


def test_every_terminal_log_call_uses_a_message_constant_and_safe_arguments() -> None:
    tree = ast.parse((PACKAGE / "terminal.py").read_text(encoding="utf-8"))
    constants = set(terminal.MESSAGES)
    calls = 0
    for function in (n for n in tree.body if isinstance(n, ast.FunctionDef)):
        safe = {
            a.arg
            for a in function.args.args + function.args.kwonlyargs
            if a.annotation is not None and ast.unparse(a.annotation) in _SAFE_ANNOTATIONS
        }
        for node in ast.walk(function):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "_terminal"
            ):
                continue
            calls += 1
            assert node.keywords == [], f"line {node.lineno}: no keywords (exc_info, stack_info, extra)"
            message, *args = node.args
            assert isinstance(message, ast.Name) and message.id in {k for k in vars(terminal) if k.isupper()}
            assert getattr(terminal, message.id) in constants
            for arg in args:
                ok = (isinstance(arg, ast.Name) and arg.id in safe) or (
                    isinstance(arg, ast.Call)
                    and isinstance(arg.func, ast.Name)
                    and arg.func.id in ("_type", "_ids", "_usd")
                )
                assert ok, f"line {node.lineno}: unsafe argument {ast.unparse(arg)}"
    assert calls == len(constants)
