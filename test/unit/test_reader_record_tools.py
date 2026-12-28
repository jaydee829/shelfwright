"""`reader_record` on the candidates and in a book's details, without a database (GH #334, ADR-115).

The counting is proven in `test_reader_record.py` and the SQL text in
`test_reader_profile_reads.py`; the statements run in CI (`test_reader_record_db.py`). Here: what
the two tools promise. The reader's books are read once a call, in a session with no network call
inside it, and only when there is a book to judge; a failed read costs the record and nothing else.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentic_librarian.agents import candidates
from agentic_librarian.core.user_context import as_user, current_user_id
from agentic_librarian.mcp import server
from agentic_librarian.reader_profile import reads
from agentic_librarian.reader_profile.record import BookTags, ReaderRecord
from test.reader_profile_fakes import inputs, rare_kind
from test.unit.test_reader_record import shelf

READER = UUID("00000000-0000-4000-8000-0000000000a1")
IDS = [str(UUID(int=n)) for n in range(1, 11)]
TAGS = BookTags(genres=["Fantasy", "History"])


class Database:
    """Counts the sessions the tools open and what they read in them."""

    def __init__(self) -> None:
        self.opened = 0
        self.open_now = 0
        self.inputs_read: list[tuple[UUID, int]] = []
        self.tags_read: list[tuple[list[UUID], int]] = []
        self.reader = inputs(rare_kind())
        self.session = SimpleNamespace()  # no attribute: a write or a statement of its own would fail

    @contextmanager
    def get_session(self) -> Iterator[SimpleNamespace]:
        self.opened += 1
        self.open_now += 1
        try:
            yield self.session
        finally:
            self.open_now -= 1

    def load_inputs(self, session: object, user_id: UUID, *, catalog_counts: bool = True):
        assert session is self.session
        assert catalog_counts is False, "the record does not use the catalog's counts, the slowest reads"
        self.inputs_read.append((user_id, self.open_now))
        return self.reader

    def load_book_tags(self, session: object, work_ids):
        assert session is self.session
        self.tags_read.append((list(work_ids), self.open_now))
        return dict.fromkeys(work_ids, TAGS)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Database:
    """The tools module on a counting database, with every road to a model or an embedder shut."""
    fake = Database()
    monkeypatch.setattr(server, "db_manager", fake)
    monkeypatch.setattr(reads, "load_inputs", fake.load_inputs)
    monkeypatch.setattr(reads, "load_book_tags", fake.load_book_tags)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the record must not embed or call a model")

    for name in ("get_cached_embedding", "_warm_embeddings", "_embed_style", "_warm_tag_embeddings", "TropeManager"):
        monkeypatch.setattr(server, name, refuse)
    return fake


@pytest.fixture
def search(monkeypatch: pytest.MonkeyPatch, database: Database):
    """Give the candidate tools a search that returns ``count`` unread books."""

    def install(count: int, statuses: dict | None = None) -> None:
        rows = [{"id": wid, "title": f"Book {wid[-2:]}", "genres": ["History"], "tropes": []} for wid in IDS[:count]]

        def find(**_arguments: object):
            assert database.open_now == 0
            return server.CatalogSearch(rows=rows, unknown_genres=[])

        monkeypatch.setattr(candidates, "search_catalog", find)
        monkeypatch.setattr(candidates, "search_internal_database", lambda **a: find(**a).rows)
        monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
        monkeypatch.setattr(candidates, "get_read_status", lambda ids: statuses or {})

    return install


# --- the candidates -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 10])
def test_the_readers_books_are_read_once_a_call_however_many_candidates(database, search, count) -> None:
    search(count)
    with as_user(READER):
        found = server.get_recommendation_candidates_with_reader_record(["schism"], target_genres=["History"])

    assert database.inputs_read == [(READER, 1)]
    assert database.tags_read == [([UUID(wid) for wid in IDS[:count]], 1)]
    assert database.opened == 1 and database.open_now == 0
    expected = ReaderRecord(inputs(rare_kind())).of(TAGS)
    assert expected["genres"]["rated_low"] and expected["genres"]["liked"]
    assert [c["reader_record"] for c in found["candidates"]] == [expected] * count


@pytest.mark.parametrize("genres", [None, ["History"]])
def test_the_record_is_all_that_the_tool_adds(database, search, genres) -> None:
    search(3)
    with as_user(READER):
        plain = server.get_recommendation_candidates_with_genres(["schism"], target_genres=genres)
        assert database.opened == 0, "the tool without the record read the reader's books"
        found = server.get_recommendation_candidates_with_reader_record(["schism"], target_genres=genres)
    assert all("reader_record" not in c for c in plain["candidates"])
    stripped = [{k: v for k, v in c.items() if k != "reader_record"} for c in found["candidates"]]
    assert {**found, "candidates": stripped} == plain


def test_only_the_books_that_are_returned_are_looked_up(database, search) -> None:
    """A book finished a year ago is dropped after the search, and a re-read is not."""
    read = {"status": "Read", "last_read": "2020-01-01", "rating": 5}
    search(
        3, {IDS[0]: {**read, "is_re_read_candidate": False}, IDS[1]: {**read, "is_re_read_candidate": True}, IDS[2]: {}}
    )
    with as_user(READER):
        found = server.get_recommendation_candidates_with_reader_record(["schism"], limit=2)
    assert [c["id"] for c in found["candidates"]] == [IDS[2], IDS[1]]
    assert database.tags_read == [([UUID(IDS[2]), UUID(IDS[1])], 1)]
    assert all("reader_record" in c for c in found["candidates"])


def test_with_no_candidate_nothing_is_read(database, search) -> None:
    search(0)
    with as_user(READER):
        assert server.get_recommendation_candidates_with_reader_record(["schism"])["candidates"] == []
    assert database.opened == 0


@pytest.mark.parametrize(
    ("reader", "basis"),
    [(shelf((9, 1, ["Fantasy"])), "thin"), (shelf((30, None, ["Fantasy"])), "reads_only")],
    ids=["thin", "reads_only"],
)
def test_without_enough_ratings_every_candidate_says_only_that(database, search, reader, basis) -> None:
    search(4)
    database.reader = reader
    with as_user(READER):
        found = server.get_recommendation_candidates_with_reader_record(["schism"])
    assert [c["reader_record"] for c in found["candidates"]] == [{"basis": basis}] * 4
    # Nothing could be listed, so what the candidates carry is not read either.
    assert len(database.inputs_read) == 1 and database.tags_read == []


@pytest.mark.parametrize("fails", ["get_session", "load_inputs", "load_book_tags"])
def test_a_failed_read_leaves_the_candidates_without_a_record(database, search, monkeypatch, caplog, fails) -> None:
    search(2)
    boom = RuntimeError(f"SELECT ... WHERE user_id = '{READER}' -- A Private Title")

    def explode(*_args: object, **_kwargs: object) -> None:
        raise boom

    monkeypatch.setattr(database if fails == "get_session" else reads, fails, explode)
    caplog.set_level(logging.DEBUG)
    with as_user(READER):
        found = server.get_recommendation_candidates_with_reader_record(["schism"])

    assert [c["id"] for c in found["candidates"]] == IDS[:2]
    assert all("reader_record" not in c for c in found["candidates"])
    (record,) = [r for r in caplog.records if r.name == "agentic_librarian.mcp.server"]
    assert record.levelno == logging.WARNING and "RuntimeError at" in record.getMessage()
    assert "Private" not in caplog.text and str(READER) not in caplog.text and record.exc_info is None


def test_with_no_reader_in_context_the_record_refuses(database) -> None:
    token = current_user_id.set(None)
    try:
        with pytest.raises(RuntimeError, match="No user identity"):
            server.read_reader_records(IDS)
    finally:
        current_user_id.reset(token)
    assert database.opened == 0


def test_an_id_that_is_no_work_id_gets_no_record(database) -> None:
    with as_user(READER):
        assert list(server.read_reader_records(["a title", IDS[0], ""])) == [IDS[0]]
        assert server.read_reader_records(["a title"]) == {} == server.read_reader_records([])
    assert database.opened == 1


# --- one book's details ---------------------------------------------------------------------------------------


def test_the_details_carry_the_record_the_candidate_has(database, search, monkeypatch) -> None:
    details = {"title": "A History", "genres": ["History"], "tropes": [], "styles": {}}
    monkeypatch.setattr(server, "get_work_details", lambda work_id: dict(details))
    search(1)
    with as_user(READER):
        given = server.get_work_details_with_reader_record(IDS[0])
        (candidate,) = server.get_recommendation_candidates_with_reader_record(["schism"])["candidates"]
    assert given == {**details, "reader_record": candidate["reader_record"]}
    assert [ids for ids, _open in database.tags_read] == [[UUID(IDS[0])]] * 2


def test_a_book_that_is_not_in_the_catalog_has_no_details_and_no_record(database, monkeypatch) -> None:
    monkeypatch.setattr(server, "get_work_details", lambda work_id: {})
    with as_user(READER):
        assert server.get_work_details_with_reader_record(IDS[0]) == {}
        assert server.get_work_details_with_reader_record("the daughters war") == {}
    assert database.opened == 0


# --- what the model is told, and where -----------------------------------------------------------------------

RECORD_DOC = (
    " reader_record: how this reader rated the books they have read that share a book's genres, tropes and"
    " styles. Under each, rated_low and liked list the names they mostly rated low or mostly liked, with books"
    " (how many they read), liked and rated_low. A name read little of or rated unevenly is left out. basis"
    ' says what it rests on; only "ratings" has lists.'
)


@pytest.mark.parametrize(
    ("variant", "original"),
    [
        (server.get_recommendation_candidates_with_reader_record, server.get_recommendation_candidates_with_genres),
        (server.get_work_details_with_reader_record, server.get_work_details),
    ],
)
def test_each_variant_takes_its_originals_name_and_arguments_and_adds_one_text(variant, original) -> None:
    assert variant is not original and variant.__name__ == original.__name__
    assert inspect.getdoc(variant).startswith(inspect.getdoc(original))
    assert " ".join(inspect.getdoc(variant).split()) == " ".join(inspect.getdoc(original).split()) + RECORD_DOC
    before, after = inspect.signature(original), inspect.signature(variant)
    assert [(p.name, p.default, p.annotation) for p in after.parameters.values()] == [
        (p.name, p.default, p.annotation) for p in before.parameters.values()
    ]
    assert after.return_annotation == before.return_annotation


def test_the_mcp_server_offers_the_tools_without_the_record() -> None:
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    assert not [name for name in tools if "record" in name]
    assert "reader_record" not in json.dumps([tool.model_dump(mode="json") for tool in tools.values()])
