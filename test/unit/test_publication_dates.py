"""GH #241: an impossible publication date is not stored.

Prod held three (2026-12-23): 2034-10-10 (a placeholder record's date), 0006-01-01 and
0180-01-01 (an edition dated before printing; 180 is the work's own first year). The guard
drops such a date and says which source gave it; it never fails the persist. "Today" is always
passed in or patched: no test here reads the real date."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock

import pandas as pd
import pytest

from agentic_librarian.core import publication_dates
from agentic_librarian.core.publication_dates import (
    EARLIEST_EDITION_YEAR,
    MAX_DAYS_AHEAD,
    is_plausible_edition_date,
    plausible_edition_date,
    plausible_publication_year,
)
from agentic_librarian.db.models import Author, Edition, Work
from agentic_librarian.etl import persist
from agentic_librarian.scouts import metadata_scout as md_scout

TODAY = date(2026, 12, 23)
HORIZON = TODAY + timedelta(days=MAX_DAYS_AHEAD)


@pytest.fixture
def frozen_today(monkeypatch):
    monkeypatch.setattr(publication_dates, "_today", lambda: TODAY)


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


# --- an edition's date ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("2019-12-16", date(2019, 12, 16)),
        (date(2019, 12, 16), date(2019, 12, 16)),
        (datetime(2019, 12, 16, 8, 30), date(2019, 12, 16)),
        (pd.Timestamp("2019-12-16"), date(2019, 12, 16)),
        # A pre-order, up to the horizon and no further.
        ("2027-06-01", date(2027, 6, 1)),
        (HORIZON, HORIZON),
        # The first year an edition can carry.
        (f"{EARLIEST_EDITION_YEAR}-01-01", date(EARLIEST_EDITION_YEAR, 1, 1)),
    ],
)
def test_a_plausible_edition_date_is_kept_as_a_date(caplog, value, kept):
    with caplog.at_level(logging.WARNING):
        assert plausible_edition_date(value, source="HardcoverScout", today=TODAY) == kept
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    "value",
    [
        "2034-10-10",  # prod, GH #241
        HORIZON + timedelta(days=1),
        datetime(2031, 1, 1),
        "9999-12-31",
    ],
)
def test_a_date_past_the_preorder_horizon_is_not_stored(caplog, value):
    with caplog.at_level(logging.WARNING):
        assert plausible_edition_date(value, source="HardcoverScout", today=TODAY) is None
    (message,) = _warnings(caplog)
    assert "HardcoverScout" in message and repr(value) in message


@pytest.mark.parametrize(
    "value",
    [
        "0006-01-01",  # prod: a hardcover from 2025
        "0180-01-01",  # prod: an ebook of Meditations
        date(EARLIEST_EDITION_YEAR - 1, 12, 31),
        "0001-01-01",
    ],
)
def test_a_date_before_printing_is_not_stored(caplog, value):
    with caplog.at_level(logging.WARNING):
        assert plausible_edition_date(value, source="HardcoverScout", today=TODAY) is None
    (message,) = _warnings(caplog)
    assert "HardcoverScout" in message and repr(value) in message


@pytest.mark.parametrize(
    "value",
    [
        # Open Library's free-text forms. None is guessed at: "06.05.2025" is 6 May or 5 June.
        "06.05.2025",
        "14/10/2025",
        "26 Sep 2019",
        "Sep 20, 2017",
        "October 2001",
        "2019",
        "2012-02-30",
        "2019-12-16T00:00:00",
        2019,
        True,
        ["2019-12-16"],
    ],
)
def test_a_value_that_is_not_an_iso_date_is_not_stored_and_not_guessed(caplog, value):
    with caplog.at_level(logging.WARNING):
        assert plausible_edition_date(value, source="OpenLibraryScout", today=TODAY) is None
    (message,) = _warnings(caplog)
    assert "OpenLibraryScout" in message and repr(value) in message


@pytest.mark.parametrize("value", [None, "", "   ", float("nan"), pd.NaT])
def test_no_date_is_no_date_and_no_warning(caplog, value):
    with caplog.at_level(logging.WARNING):
        assert plausible_edition_date(value, source="HardcoverScout", today=TODAY) is None
    assert _warnings(caplog) == []


def test_the_source_may_be_a_list_of_names_or_missing(caplog):
    with caplog.at_level(logging.WARNING):
        plausible_edition_date("2034-10-10", source=["HardcoverScout", "GoogleBooksScout"], today=TODAY)
        plausible_edition_date("2034-10-10", source=float("nan"), today=TODAY)
    first, second = _warnings(caplog)
    assert "HardcoverScout, GoogleBooksScout" in first
    assert "an unnamed source" in second


def test_the_warning_names_the_book(caplog):
    """PR #296 review: the warning named the source and the value but not the book, so the
    log line did not say which row to look at. A title is catalog data and fine to log."""
    with caplog.at_level(logging.WARNING):
        plausible_edition_date("2034-10-10", source="HardcoverScout", title="Meditations", today=TODAY)
        plausible_publication_year(2034, source="GoogleBooksScout", title="Meditations", today=TODAY)
        plausible_edition_date("2034-10-10", source="HardcoverScout", today=TODAY)
        plausible_publication_year(2034, source="GoogleBooksScout", title=float("nan"), today=TODAY)
    date_named, year_named, date_unnamed, year_unnamed = _warnings(caplog)
    assert "'Meditations'" in date_named and "HardcoverScout" in date_named and "'2034-10-10'" in date_named
    assert "'Meditations'" in year_named and "GoogleBooksScout" in year_named and "2034" in year_named
    assert "an unnamed book" in date_unnamed and "an unnamed book" in year_unnamed


def test_today_defaults_to_the_clock_the_module_reads(frozen_today):
    assert plausible_edition_date(HORIZON, source="x") == HORIZON
    assert plausible_edition_date(HORIZON + timedelta(days=1), source="x") is None


@pytest.mark.parametrize(
    ("value", "plausible"),
    [("2019-12-16", True), ("2034-10-10", False), ("0180-01-01", False), ("06.05.2025", False), (None, False)],
)
def test_is_plausible_edition_date_says_the_same_without_logging(caplog, value, plausible):
    with caplog.at_level(logging.WARNING):
        assert is_plausible_edition_date(value, today=TODAY) is plausible
    assert _warnings(caplog) == []


# --- a work's first-publication year ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        (2019, 2019),
        (2019.0, 2019),
        ("2019", 2019),
        # No floor: the work is as old as it is.
        (180, 180),
        (-380, -380),
        # A book announced for next year.
        (HORIZON.year, HORIZON.year),
    ],
)
def test_a_plausible_year_is_kept_and_an_ancient_one_too(caplog, value, kept):
    with caplog.at_level(logging.WARNING):
        result = plausible_publication_year(value, source="HardcoverScout", today=TODAY)
    assert result == kept and type(result) is int
    assert _warnings(caplog) == []


@pytest.mark.parametrize("value", [HORIZON.year + 1, 2034, 9999, "2034", True, "soon", 2019.5, [2019]])
def test_a_year_past_the_horizon_or_unreadable_is_not_stored(caplog, value):
    with caplog.at_level(logging.WARNING):
        assert plausible_publication_year(value, source="GoogleBooksScout", today=TODAY) is None
    (message,) = _warnings(caplog)
    assert "GoogleBooksScout" in message and repr(value) in message


@pytest.mark.parametrize("value", [None, "", float("nan")])
def test_no_year_is_no_year_and_no_warning(caplog, value):
    with caplog.at_level(logging.WARNING):
        assert plausible_publication_year(value, source="HardcoverScout", today=TODAY) is None
    assert _warnings(caplog) == []


# --- where scout results are merged: the source is known ---------------------------------------------


def _scout(name: str, **record):
    """A scout class named `name` (the manager reports the class name) answering `record`."""

    def search(self, title, author, **kwargs):
        return {"title": title, "contributors": [{"name": author, "role": "Author"}], **record}

    return type(name, (md_scout.BaseScout,), {"search": search})()


def _enrich(*scouts) -> dict:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager.enrich("Meditations", "Marcus Aurelius", format="ebook")


def test_an_edition_dated_as_its_work_keeps_the_works_year_and_loses_the_date(frozen_today, caplog):
    """Prod's Meditations ebook: dated 0180-01-01, the work's first year. The year is right
    for the work and stays; the edition gets no date."""
    scout = _scout("HardcoverScout", publication_date="0180-01-01", original_publication_date="0180-01-01")

    with caplog.at_level(logging.WARNING):
        merged = _enrich(scout)

    assert merged.get("publication_date") is None
    assert merged["original_publication_year"] == 180
    (message,) = _warnings(caplog)
    assert "HardcoverScout" in message and "'0180-01-01'" in message
    assert "'Meditations'" in message  # PR #296 review: the book is named


def test_a_refused_date_does_not_keep_a_later_sources_date_out(frozen_today, caplog):
    first = _scout("HardcoverScout", publication_date="2034-10-10", original_publication_date="2034-10-10")
    second = _scout("OpenLibraryScout", publication_date="2019-12-16", original_publication_date="2019")

    with caplog.at_level(logging.WARNING):
        merged = _enrich(first, second)

    assert merged["publication_date"] == "2019-12-16"  # still the ISO text persist is handed
    assert merged["original_publication_year"] == 2019
    assert merged["source_priority"] == ["HardcoverScout", "OpenLibraryScout"]
    messages = _warnings(caplog)
    assert len(messages) == 2  # the date, and the year
    assert all("HardcoverScout" in m and "2034" in m and "'Meditations'" in m for m in messages)


def test_the_first_plausible_date_still_wins(frozen_today, caplog):
    first = _scout("HardcoverScout", publication_date="2019-12-16", original_publication_date="2019-12-16")
    second = _scout("OpenLibraryScout", publication_date="2021-01-05", original_publication_date="2021")

    with caplog.at_level(logging.WARNING):
        merged = _enrich(first, second)

    assert merged["publication_date"] == "2019-12-16"
    assert merged["original_publication_year"] == 2019
    assert _warnings(caplog) == []


def test_a_google_books_year_past_the_horizon_is_not_the_works_year(frozen_today, caplog):
    """Google Books gives only `published_date`, which feeds the work's year."""
    with caplog.at_level(logging.WARNING):
        merged = _enrich(_scout("GoogleBooksScout", published_date="2034-10-10"))

    assert merged.get("original_publication_year") is None
    assert merged.get("publication_date") is None
    (message,) = _warnings(caplog)
    assert "GoogleBooksScout" in message and "2034" in message and "'Meditations'" in message


# --- Hardcover: an edition's date standing in for the work's ------------------------------------------


def _hardcover_metadata(book_release, edition_release) -> dict:
    book = {
        "title": "Meditations",
        "release_date": book_release,
        "contributions": [{"author": {"name": "Marcus Aurelius"}, "contribution": "Author"}],
        "editions": [
            {
                "title": "Meditations",
                "isbn_13": "9780000000017",
                "edition_format": "ebook",
                "release_date": edition_release,
                "language": {"code2": "en"},
                "reading_format": {"format": "Ebook"},
            }
        ],
    }
    return md_scout.HardcoverScout(api_key="k")._book_to_metadata(book, "ebook", asked="Meditations")


def test_hardcover_takes_the_works_year_from_the_book_not_from_an_implausible_edition(frozen_today):
    ancient_work = _hardcover_metadata("0180-01-01", "2019-12-16")
    assert ancient_work["original_publication_date"] == "0180-01-01"
    assert ancient_work["publication_date"] == "2019-12-16"

    # No book date: a believable edition date stands in, an unbelievable one does not (it
    # would make the work's year 6).
    assert _hardcover_metadata(None, "2019-12-16")["original_publication_date"] == "2019-12-16"
    misread = _hardcover_metadata(None, "0006-01-01")
    assert misread["original_publication_date"] is None
    assert misread["publication_date"] == "0006-01-01"  # refused, with its source, where results are merged


# --- persist: the last stop before the row ---------------------------------------------------------------


def _created_edition(monkeypatch, **fields) -> Edition:
    """The Edition `merge_edition_and_narrators` creates for a work that has none."""
    created = []
    monkeypatch.setattr(
        persist, "insert_or_requery", lambda session, obj, requery: (created.append(obj), (obj, True))[1]
    )
    session = MagicMock()
    session.query.return_value.filter_by.return_value.first.return_value = None
    work_id = fields.pop("work_id")

    edition = persist.merge_edition_and_narrators(session, work_id=work_id, fmt="ebook", **fields)

    assert created == [edition]
    return edition


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2019-12-16", date(2019, 12, 16)),
        ("2034-10-10", None),
        ("0006-01-01", None),
        ("0180-01-01", None),
        ("06.05.2025", None),
        (None, None),
    ],
)
def test_a_new_edition_stores_a_plausible_date_or_none_and_keeps_everything_else(
    frozen_today, monkeypatch, caplog, given, stored
):
    from uuid import uuid4

    work_id = uuid4()
    with caplog.at_level(logging.WARNING):
        edition = _created_edition(
            monkeypatch,
            work_id=work_id,
            isbn_13="9780000000017",
            page_count=254,
            publication_date=given,
            metadata_sources=["HardcoverScout", "OpenLibraryScout"],
            work_title="Meditations",
        )

    assert edition.publication_date == stored
    # The rest of the edition is stored whatever became of the date.
    assert (edition.work_id, edition.format, edition.isbn_13, edition.page_count) == (
        work_id,
        "ebook",
        "9780000000017",
        254,
    )
    refused = given is not None and stored is None
    messages = _warnings(caplog)
    assert len(messages) == (1 if refused else 0)
    if refused:
        assert "HardcoverScout, OpenLibraryScout" in messages[0] and repr(given) in messages[0]
        assert "'Meditations'" in messages[0]  # PR #296 review: the book is named


def test_an_existing_edition_is_not_judged_on_a_date_it_will_not_take(frozen_today, caplog):
    """An existing edition's date is never updated, so a bad incoming one is not reported."""
    existing = Edition(format="ebook", isbn_13=None)
    session = MagicMock()
    session.query.return_value.filter_by.return_value.first.return_value = existing

    with caplog.at_level(logging.WARNING):
        edition = persist.merge_edition_and_narrators(
            session, work_id=None, fmt="ebook", isbn_13="9780000000017", publication_date="2034-10-10"
        )

    assert edition is existing and edition.publication_date is None and edition.isbn_13 == "9780000000017"
    assert _warnings(caplog) == []


# PR #307 review: the format-completion pass only ever meets an edition that already exists, so
# the date it fetched was never stored. It now asks, by name, to fill a date that is missing.


def _completed(existing: Edition, **incoming) -> Edition:
    """`existing` after the completion pass's merge of `incoming` onto it."""
    session = MagicMock()
    session.query.return_value.filter_by.return_value.first.return_value = existing
    return persist.merge_edition_and_narrators(
        session, work_id=None, fmt=existing.format, fill_missing_publication_date=True, **incoming
    )


@pytest.mark.parametrize("given", ["2019-12-16", date(2019, 12, 16), pd.Timestamp("2019-12-16")])
def test_the_completion_pass_dates_an_existing_edition_that_has_no_date(frozen_today, caplog, given):
    existing = Edition(format="audiobook", isbn_13=None, publication_date=None)

    with caplog.at_level(logging.WARNING):
        edition = _completed(existing, isbn_13="9780000000017", audio_minutes=615, publication_date=given)

    assert edition is existing
    assert edition.publication_date == date(2019, 12, 16)
    assert (edition.isbn_13, edition.audio_minutes) == ("9780000000017", 615)
    assert _warnings(caplog) == []


@pytest.mark.parametrize("given", ["2019-12-16", "2034-10-10", "06.05.2025", None])
def test_the_completion_pass_never_replaces_a_stored_date(frozen_today, caplog, given):
    """A stored date stays, and a bad incoming one is not reported: it was never a candidate."""
    existing = Edition(format="audiobook", isbn_13=None, publication_date=date(2018, 5, 1))

    with caplog.at_level(logging.WARNING):
        edition = _completed(
            existing,
            isbn_13="9780000000017",
            publication_date=given,
            metadata_sources=["HardcoverScout"],
            work_title="Meditations",
        )

    assert edition.publication_date == date(2018, 5, 1)
    assert edition.isbn_13 == "9780000000017"
    assert _warnings(caplog) == []


@pytest.mark.parametrize("given", ["2034-10-10", "0180-01-01", "06.05.2025"])
def test_the_completion_pass_refuses_an_implausible_date_and_merges_the_rest(frozen_today, caplog, given):
    existing = Edition(format="audiobook", isbn_13=None, publication_date=None)

    with caplog.at_level(logging.WARNING):
        edition = _completed(
            existing,
            isbn_13="9780000000017",
            publication_date=given,
            metadata_sources=["HardcoverScout", "OpenLibraryScout"],
            work_title="Meditations",
        )

    assert edition.publication_date is None
    assert edition.isbn_13 == "9780000000017"
    (message,) = _warnings(caplog)
    assert "HardcoverScout, OpenLibraryScout" in message and repr(given) in message
    assert "'Meditations'" in message


def test_the_completion_pass_with_no_date_to_offer_leaves_the_edition_undated(frozen_today, caplog):
    existing = Edition(format="audiobook", isbn_13=None, publication_date=None)

    with caplog.at_level(logging.WARNING):
        edition = _completed(existing, isbn_13="9780000000017")

    assert edition.publication_date is None
    assert _warnings(caplog) == []


def test_persist_never_asks_for_an_existing_editions_date_to_be_filled(frozen_today, monkeypatch):
    """The deep pass and the ETL go through `persist_enriched_work`: only the completion pass
    opts in, so `test_an_existing_edition_is_not_judged_on_a_date_it_will_not_take` still
    describes them."""
    _work, merged = _persisted_work(monkeypatch, _row(publication_date="2019-12-16", isbn_13="9780000000017"))

    assert "fill_missing_publication_date" not in merged


def _persisted_work(monkeypatch, row: dict) -> tuple[Work, dict]:
    """The Work `persist_enriched_work` adds for a new book, and what it handed the edition
    merge. The session is a mock: nothing here reaches a database."""
    merged = {}
    monkeypatch.setattr(persist, "find_person", lambda session, model, name, **kw: Author(name=name))
    monkeypatch.setattr(persist, "merge_edition_and_narrators", lambda session, **kw: merged.update(kw) or MagicMock())
    session = MagicMock()
    session.query.return_value.join.return_value.join.return_value.filter.return_value.filter.return_value.first.return_value = None

    work = persist.persist_enriched_work(session, row, MagicMock())

    added = [call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], Work)]
    assert added == [work]
    return work, merged


def _row(**fields) -> dict:
    return {
        "Title": "Meditations",
        "Author_1": "Marcus Aurelius",
        "format": "ebook",
        "skip_enrichment": False,
        "date_completed": None,
        "write_fallback_tropes": False,
        "source_priority": ["HardcoverScout"],
        "description": "Notes to himself.",
        **fields,
    }


def test_persist_keeps_an_ancient_work_year_and_hands_the_edition_merge_its_sources(frozen_today, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        work, merged = _persisted_work(
            monkeypatch, _row(original_publication_year=180, publication_date="0180-01-01", isbn_13="9780000000017")
        )

    assert work.original_publication_year == 180
    assert (work.title, work.description) == ("Meditations", "Notes to himself.")
    # The date is judged where the edition is created (the tests above), with these names.
    assert merged["publication_date"] == "0180-01-01"
    assert merged["metadata_sources"] == ["HardcoverScout"]
    assert merged["work_title"] == "Meditations"  # PR #296 review: so the refusal can name the book
    assert merged["isbn_13"] == "9780000000017"
    assert _warnings(caplog) == []


@pytest.mark.parametrize("year", [2034, 2034.0, float("nan"), None])
def test_persist_stores_no_year_for_a_future_or_missing_one_and_still_persists(frozen_today, monkeypatch, caplog, year):
    with caplog.at_level(logging.WARNING):
        work, _merged = _persisted_work(monkeypatch, _row(original_publication_year=year))

    assert work.original_publication_year is None
    assert (work.title, work.description) == ("Meditations", "Notes to himself.")
    assert [c.author.name for c in work.contributors] == ["Marcus Aurelius"]
    future = year in (2034, 2034.0)
    messages = _warnings(caplog)
    assert len(messages) == (1 if future else 0)
    if future:
        assert "HardcoverScout" in messages[0] and "2034" in messages[0]
        assert "'Meditations'" in messages[0]  # PR #296 review: the book is named
