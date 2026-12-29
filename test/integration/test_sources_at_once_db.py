"""GH #347 on Postgres: two look-ups of one book, each asking its sources at the same time, store one work.

Both have their sources' answers before either writes (a barrier at `may_store`'s second question, which comes right
before the write session). The advisory lock on the title and author and the re-check inside it (GH #95) decide: one
stores the book, the other finds it.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from agentic_librarian.core import background
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.db.models import Author, Edition, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.scouts import metadata_scout as md_scout

pytestmark = pytest.mark.db_integration

TITLE = "The Lantern Orchard"
AUTHOR = "Ines Vargrave"


class _Source(md_scout.BaseScout):
    catalog_record = True

    def __init__(self, name: str, answer: dict) -> None:
        super().__init__()
        self.source_name = name
        self.answer = answer

    def search(self, title: str, author: str, **kwargs: Any) -> dict:
        return dict(self.answer)


def _fast_manager() -> md_scout.ScoutManager:
    record = {"title": TITLE, "contributors": [{"name": AUTHOR, "role": "Author"}], "direct_candidate": True}
    manager = md_scout.ScoutManager()
    manager.register_scout(_Source("HardcoverScout", {**record, "page_count": 320}), priority=1)
    manager.register_scout(_Source("GoogleBooksScout", {**record, "description": "An orchard of lamps."}), priority=2)
    return manager


def test_two_look_ups_of_one_book_at_once_store_one_work(db_url, monkeypatch):
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", _fast_manager)
    before_the_write = threading.Barrier(2, timeout=20)
    asked = threading.local()

    def may_store(row: dict) -> bool:
        asked.n = getattr(asked, "n", 0) + 1
        if asked.n == 2:
            before_the_write.wait()
        return True

    results: list[Any] = []
    errors: list[BaseException] = []

    def look_up() -> None:
        try:
            with background.within(TimeLeft(30)):
                results.append(two_phase.enrich_fast(TITLE, AUTHOR, "ebook", may_store=may_store, sources_at_once=True))
        except BaseException as error:  # noqa: BLE001 - reported by the test below
            errors.append(error)

    threads = [threading.Thread(target=look_up) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(40)
    finally:
        manager.engine.dispose()

    assert errors == []
    assert len(results) == 2
    (first_id, first_new), (second_id, second_new) = results
    assert first_id == second_id
    assert sorted([first_new, second_new]) == [False, True]

    check = DatabaseManager(db_url)
    try:
        with check.get_session() as session:
            works = session.query(Work).filter_by(title=TITLE).all()
            assert [work.id for work in works] == [first_id]
            assert session.query(Author).filter_by(name=AUTHOR).count() == 1
            assert session.query(WorkContributor).filter_by(work_id=first_id).count() == 1
            assert session.query(Edition).filter_by(work_id=first_id, format="ebook").count() == 1
    finally:
        check.engine.dispose()
