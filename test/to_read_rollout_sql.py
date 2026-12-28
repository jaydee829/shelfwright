"""The drift queries of the To Read rollout runbook (section 5), read out of the runbook.

The runbook is the only place the SQL lives: an operator pastes it from there, so the tests
run that text and not a copy that could drift from it (GH #207).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

RUNBOOK = Path(__file__).resolve().parents[1] / "docs" / "runbooks" / "to-read-rollout.md"

_SECTION = re.compile(r"^## §5 .*?(?=^## )", re.DOTALL | re.MULTILINE)
_QUERY = re.compile(r'text\("""(.*?)"""\)', re.DOTALL)


@dataclass(frozen=True)
class DriftQueries:
    """The three queries of section 5, in the order the runbook prints them.

    Attributes:
        filed: Picks still 'Suggested' that are not on the reader's list.
        resolved_linked: Copied rows whose linked pick is no longer 'Suggested' (chat picks).
        resolved_imports: The same for imported picks, which the copy left unlinked.
    """

    filed: str
    resolved_linked: str
    resolved_imports: str


def drift_queries() -> DriftQueries:
    """Read the three drift queries from section 5 of the runbook.

    Returns:
        The SQL of each query, exactly as the runbook shows it.

    Raises:
        ValueError: Section 5 is missing or does not hold exactly three queries.
    """
    section = _SECTION.search(RUNBOOK.read_text(encoding="utf-8"))
    if section is None:
        raise ValueError(f"{RUNBOOK.name} has no '## §5' section")
    queries = _QUERY.findall(section.group(0))
    if len(queries) != 3:
        raise ValueError(f"{RUNBOOK.name} §5 should hold three queries, found {len(queries)}")
    return DriftQueries(*queries)
