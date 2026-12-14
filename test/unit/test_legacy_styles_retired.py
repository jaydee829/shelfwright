"""The legacy free-text style tables are retired (GH #72, #82, #178; ADR-087): no model, no
relationship, and no application code that names them, except the one module that checks
whether they are still live (`db/legacy_styles.py`)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agentic_librarian.db import legacy_styles, models

SRC = Path(__file__).resolve().parents[2] / "src" / "agentic_librarian"
LEGACY_MODELS = ("Style", "AuthorStyle", "NarratorStyle", "WorkStyle")
LEGACY_TABLES = ("styles", "author_styles", "narrator_styles", "work_styles")
RETIRED_NAMES = ("StyleManager", "StyleScout", "style_manager", "writes_legacy")
ALLOWED = {SRC / "db" / "legacy_styles.py"}
# `styles` alone is an ordinary word (and a payload key); as a table it follows a SQL keyword.
_STYLES_SQL = re.compile(r"\b(from|join|into|update|table)\s+(public\.)?styles\b", re.IGNORECASE)


def _python_files() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py") if p not in ALLOWED)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = _docstring_nodes(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found += [f"imports {a.name}" for a in node.names if a.name in LEGACY_MODELS + RETIRED_NAMES]
            if node.module and node.module.endswith("style_manager"):
                found.append(f"imports {node.module}")
        elif isinstance(node, ast.Attribute) and node.attr in LEGACY_MODELS + RETIRED_NAMES:
            found.append(f"uses .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in RETIRED_NAMES:
            found.append(f"uses {node.id}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            words = node.value.replace(",", " ").replace("(", " ").replace(")", " ").split()
            found += [f"names table {t!r} in a string" for t in LEGACY_TABLES[1:] if t in words]
            if _STYLES_SQL.search(node.value):
                found.append("names table 'styles' in SQL")
    return found


def test_no_application_module_reaches_the_legacy_style_tables():
    offences = {str(p.relative_to(SRC)): o for p in _python_files() if (o := _offences(p))}
    assert offences == {}


@pytest.mark.parametrize("name", LEGACY_MODELS)
def test_the_legacy_models_are_gone(name):
    assert not hasattr(models, name)


@pytest.mark.parametrize("table", LEGACY_TABLES)
def test_no_table_of_the_metadata_is_a_legacy_style_table(table):
    assert table not in models.Base.metadata.tables


@pytest.mark.parametrize("model", [models.Author, models.Work, models.Narrator])
def test_no_live_model_has_a_legacy_styles_relationship(model):
    assert "styles" not in model.__mapper__.relationships


def test_the_retired_modules_are_gone():
    assert not (SRC / "scouts" / "style_manager.py").exists()


def test_the_offence_finder_sees_what_it_looks_for(tmp_path):
    """The scan above is only as good as its detector: prove it flags each kind of use."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""Mentions work_styles in a docstring, which is fine."""\n'
        "from agentic_librarian.db.models import WorkStyle\n"
        "from agentic_librarian.scouts.style_manager import StyleManager\n"
        "q = 'SELECT count(*) FROM author_styles'\n"
        "r = 'DELETE FROM styles WHERE id = :id'\n"
        "x = models.NarratorStyle\n",
        encoding="utf-8",
    )
    assert sorted(_offences(sample)) == sorted(
        [
            "imports WorkStyle",
            "imports StyleManager",
            "imports agentic_librarian.scouts.style_manager",
            "names table 'author_styles' in a string",
            "names table 'styles' in SQL",
            "uses .NarratorStyle",
        ]
    )


# --- db/legacy_styles.py on anything that is not Postgres -------------------------------------------


def test_the_live_table_check_is_a_no_op_off_postgres():
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "sqlite"
    assert legacy_styles.live_legacy_tables(session) == []
    assert legacy_styles.legacy_references(session, work_ids=["w"], author_ids=["a"]) == {}
    legacy_styles.refuse_if_referenced(session, work_ids=["w"])  # must not raise
    session.execute.assert_not_called()


def test_the_legacy_table_names_match_the_archive_migration():
    import importlib.util

    path = SRC.parents[1] / "alembic" / "versions" / "7178d520873c_archive_legacy_styles.py"
    spec = importlib.util.spec_from_file_location("archive_legacy_styles", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert set(migration.TABLES) == set(legacy_styles.LEGACY_STYLE_TABLES)
    assert migration.ARCHIVE_SCHEMA == legacy_styles.ARCHIVE_SCHEMA
    assert {(t, c, target) for t, c, target in migration.LIVE_FOREIGN_KEYS} == {
        (t, c, target) for t, (target, c) in legacy_styles.LEGACY_LINK_TABLES.items()
    }


def test_the_archive_comment_names_the_retention_date_and_the_adr():
    """The COMMENT is written into prod at upgrade: it must name this decision's ADR (ADR-087;
    ADR-086 belongs to another decision) and the owner's retention date."""
    import importlib.util
    from datetime import date

    path = SRC.parents[1] / "alembic" / "versions" / "7178d520873c_archive_legacy_styles.py"
    spec = importlib.util.spec_from_file_location("archive_legacy_styles", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert date(2027, 6, 15) == migration.RETENTION_UNTIL
    assert migration.archive_comment(date(2026, 12, 15)) == (
        "Legacy free-text style data (GH #72), archived 2026-12-15, retention until 2027-06-15; "
        "drop only with the owner's approval (ADR-087)."
    )


def test_the_archive_is_on_the_single_line_of_history_on_top_of_the_web_fallback_migration():
    """Re-pointed onto #221's head when #218, #221 and #222 merged (prod was at 6878bf489d84).
    It was the head until the trope review status (a4ff97e8b8da, GH #204), which
    test_trope_vocabulary_migration.py pins now."""
    import importlib.util

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    path = SRC.parents[1] / "alembic" / "versions" / "7178d520873c_archive_legacy_styles.py"
    spec = importlib.util.spec_from_file_location("archive_legacy_styles", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    config = Config(str(SRC.parents[1] / "alembic.ini"))
    config.set_main_option("script_location", str(SRC.parents[1] / "alembic"))
    script = ScriptDirectory.from_config(config)
    (head,) = script.get_heads()
    assert "7178d520873c" in {rev.revision for rev in script.iterate_revisions(head, "base")}
    assert (migration.revision, migration.down_revision) == ("7178d520873c", "6878bf489d84")
