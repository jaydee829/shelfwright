"""One lookup rule: a name a model escaped twice is decoded wherever the catalog is asked (PR #389 review).

Decoding only in `enrich_fast` made two rules again (the GH #285 class): `check_reading_history` and
`update_reading_status` (mcp/server.py) and persist's fallback ask `find_existing_work(s)` with the raw
tool arguments, so a book stored under the decoded name was "not found" there. Every one of them goes
through `two_phase.find_work_matches`, which now decodes. Stub-level: the SQL itself is Postgres-only and
runs in the db_integration suites in CI."""

from __future__ import annotations

from uuid import uuid4

import pytest

from agentic_librarian.enrichment import alternative_titles, two_phase

BACKSLASH = chr(92)
TYPED_TITLE = "Caf~u00e9 Stories".replace("~", BACKSLASH)
TYPED_AUTHOR = "P. Dj~u00e8l~u00e9 Clark".replace("~", BACKSLASH)
TITLE, AUTHOR = "Café Stories", "P. Djèlé Clark"


class _Result:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return self._rows


class _Session:
    """Answers the author-names query with the stored (decoded) name, and the works query with one row."""

    def __init__(self, work_id) -> None:
        self.work_id = work_id
        # A database without the table of alternative titles (GH #373): the lookup as before it; the table's
        # rows are test_alternative_titles_lookup.py's.
        self.info = {alternative_titles.READABLE: False}
        self.calls = 0

    def execute(self, statement, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return _Result([(7, AUTHOR)])
        return _Result([(self.work_id, TITLE, AUTHOR)])


@pytest.fixture
def seen(monkeypatch) -> dict:
    found: dict = {}

    def matching_works(rows, title, author, alternatives=()):
        found["asked"] = (title, author)
        found["rows"] = rows
        return [two_phase.WorkMatch(rows[0][0], True, by_asked_label=False)] if rows else []

    monkeypatch.setattr(two_phase, "matching_works", matching_works)
    return found


@pytest.mark.parametrize(
    "lookup",
    [
        pytest.param(lambda s: two_phase.find_work_matches(s, TYPED_TITLE, TYPED_AUTHOR), id="find_work_matches"),
        # mcp/server.py check_reading_history
        pytest.param(lambda s: two_phase.find_existing_works(s, TYPED_TITLE, TYPED_AUTHOR), id="find_existing_works"),
        # mcp/server.py update_reading_status, persist's fallback, enrich_fast
        pytest.param(lambda s: two_phase.find_existing_work(s, TYPED_TITLE, TYPED_AUTHOR), id="find_existing_work"),
    ],
)
def test_every_catalog_lookup_decodes_the_title_and_author(seen, lookup):
    work_id = uuid4()
    session = _Session(work_id)

    found = lookup(session)

    assert found  # the author's stored, decoded name matched the typed one
    assert seen["asked"] == (TITLE, AUTHOR)
    assert seen["rows"] == [(work_id, TITLE, AUTHOR)]


def test_a_plain_name_is_looked_up_as_it_is(seen):
    session = _Session(uuid4())

    two_phase.find_work_matches(session, TITLE, AUTHOR)

    assert seen["asked"] == (TITLE, AUTHOR)
