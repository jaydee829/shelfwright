"""The two scripts of docs/runbooks/own-claude-key-migration.md (GH #192 slice 1, ADR-149), without a database.

The owner runs them against production; a database rehearsal is done by hand. What can be pinned here: they parse,
need no git, compute the migration file's blob id as git does, carry the pinned id, and compare the new check's
definition in the normalised form the runbook states.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUNBOOK = REPO / "docs" / "runbooks" / "own-claude-key-migration.md"
MIGRATION = REPO / "alembic" / "versions" / "f9a0b1c2d3e4_own_claude_key_store.py"
PINNED = "e5e4badfa80c5cb9ec9d8e13a6ec4ec140b24345"


def _scripts() -> list[str]:
    scripts = re.findall(r"uv run python - <<'EOF'\n(.*?)\nEOF\n", RUNBOOK.read_text(encoding="utf-8"), re.S)
    assert len(scripts) == 2  # step 2 (pre-check) and step 4 (read-back)
    return scripts


def _function(script: str, name: str):
    """One function of a script, compiled alone with the script's imports."""
    tree = ast.parse(script)
    keep = [
        node
        for node in tree.body
        if isinstance(node, ast.Import | ast.ImportFrom) and node.names[0].name in ("hashlib", "json", "os", "sys")
    ]
    keep += [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    namespace: dict = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(RUNBOOK), "exec"), namespace)  # noqa: S102 - our own runbook
    return namespace[name]


def _constant(script: str, name: str) -> str:
    for node in ast.parse(script).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [name]:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not assigned in the script")


def test_the_pre_checks_blob_id_is_gits_and_matches_the_pinned_migration_file() -> None:
    """The pre-check computes the blob id in Python (no repository: it runs in a worktree mounted into a container)
    and compares it with the pinned id. This test also pins the migration file itself: any change to it fails here,
    which is wanted until the migration has run in production."""
    pre_check, _ = _scripts()
    blob_id = _function(pre_check, "blob_id")

    assert blob_id(str(MIGRATION)) == PINNED
    assert _constant(pre_check, "REVIEWED_BLOB") == PINNED
    assert b"\r" not in MIGRATION.read_bytes()  # the id is of the LF file; a CRLF checkout is refused


def test_the_scripts_parse_and_call_no_git() -> None:
    for script in _scripts():
        ast.parse(script)
        assert "subprocess" not in script and '"git"' not in script


def test_the_read_back_compares_the_checks_definition_in_the_stated_normal_form() -> None:
    """Postgres prints `CHECK (((daily_cap IS NULL) OR ((daily_cap >= 1) AND (daily_cap <= 200))))`; lower-cased with
    spaces and parentheses removed it must equal the script's constant, which is the model's rule in the same form."""
    _, read_back = _scripts()
    expected = _constant(read_back, "NEW_CHECK_DEFINITION")
    printed = "CHECK (((daily_cap IS NULL) OR ((daily_cap >= 1) AND (daily_cap <= 200))))"

    assert "".join(c for c in printed.lower() if c not in " ()") == expected
    from agentic_librarian.db import models

    rule = "check " + models.CLAUDE_DAILY_CAP_CHECK_SQL
    assert "".join(c for c in rule.lower() if c not in " ()") == expected
