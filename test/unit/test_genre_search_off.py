"""A search that names no genre is the search main had before genre search (GH #334).

`test/data/chat/search_statements_before_genres.json` holds every statement three searches
issued, with their parameters, taken on main at 12150a2 before any of this was built. It is
frozen: it changes only when the search itself is changed on purpose.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agentic_librarian.core.user_context import as_user
from agentic_librarian.mcp import server
from test.unit.search_harness import READER, FakeCatalog, Statement, install, work_id

STATEMENTS = Path(__file__).resolve().parents[1] / "data" / "chat" / "search_statements_before_genres.json"

CATALOG = FakeCatalog(
    trope_scores=[(work_id(1), 0.20), (work_id(2), 0.30), (work_id(3), 0.30), (work_id(4), 0.50)],
    on_list=[work_id(9)],
    style=[(work_id(2), 1, "evidence"), (work_id(5), 1, "memory"), (work_id(4), 3, "evidence")],
    distances={"gore": [(work_id(1), 0.10), (work_id(3), 0.33)]},
)

SEARCHES = {
    "tropes": {"target_tropes": ["sworn brotherhood", "a schism"], "limit": 4},
    "styles": {"target_tropes": [], "target_styles": ["Dry"], "limit": 4},
    "everything": {
        "target_tropes": ["sworn brotherhood"],
        "target_styles": ["Dry", "Fast-Paced"],
        "limit": 4,
        "exclude_tropes": ["gore"],
        "exclude_styles": ["Wry"],
    },
}


# Two statements load whole rows (`Trope`, `Work`). Their column list is the model's, so a later
# migration would change it; it is left out, and everything after it is compared.
_ENTITY_COLUMNS = re.compile(r"^SELECT (tropes|works)\.id AS \1_id.*?\s*\nFROM ", re.DOTALL)


def _comparable(statement: Statement) -> dict:
    return {"sql": _ENTITY_COLUMNS.sub("SELECT <row> FROM ", statement.sql), "params": statement.params}


def capture(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Every statement of the three searches, and the ids each returned, in order."""
    captured = {}
    for name, arguments in SEARCHES.items():
        harness = install(monkeypatch, CATALOG)
        with as_user(READER):
            rows = server.search_internal_database(**arguments)
        captured[name] = {"statements": [_comparable(s) for s in harness.statements], "ids": [r["id"] for r in rows]}
    return captured


def write_statements(monkeypatch: pytest.MonkeyPatch) -> None:
    """Write the frozen file (only when the search itself is changed on purpose)."""
    STATEMENTS.write_text(
        json.dumps(capture(monkeypatch), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def test_a_search_without_genres_issues_the_statements_it_issued_before(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = json.loads(STATEMENTS.read_text(encoding="utf-8"))
    assert json.loads(json.dumps(capture(monkeypatch))) == expected
    # Not a vacuous file: the statements this change is about are in it.
    everything = " ".join(s["sql"] for s in expected["everything"]["statements"])
    assert "work_tropes" in everything and "work_style_tags" in everything and "LIMIT" in everything
    assert "genre" not in " ".join(s["sql"].split("FROM")[-1] for s in expected["everything"]["statements"])
