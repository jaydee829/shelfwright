"""The one-off CSV pipeline (`scripts/run_etl_partition.py`): read one file from data/raw, enrich
its books, store them with their tropes (GH #190: Dagster retired, the steps are plain functions).

Every side effect the pipeline promises is asserted: which books are asked of the scouts and how,
what reaches `persist_enriched_work` and as which reader, the history rows written, the trope
manager's session, the mlflow run and the database sessions opened."""

import logging
from unittest.mock import MagicMock, call, patch
from uuid import UUID, uuid4

import pandas as pd
import pytest

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user, current_user_id
from agentic_librarian.db.models import Edition, ReadingHistory, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.orchestration import assets

KEY = "test_partition"
CSV = (
    "Title,Author,Date complete,# of pages,format\n"
    "The Way of Kings,Brandon Sanderson,1/7/2020,1007,hardcover\n"
    "Project Hail Mary,Andy Weir,4-Jan,476,audiobook\n"
)
METADATA = {"isbn_13": "1234567890123", "genres": ["Fantasy"], "moods": ["Epic"]}


def _run_partition(key: str, db_manager, scout_manager) -> None:
    # The script's call (scripts/run_etl_partition.py).
    assets.run_partition(key, db_manager=db_manager, scout_manager=scout_manager)


def _session(existing_edition=None) -> MagicMock:
    session = MagicMock()
    query = MagicMock()
    query.join.return_value = query
    query.filter.return_value = query
    query.filter_by.return_value = query
    # Only the enrichment step's first look-up finds the stored edition; persist's look-ups find nothing.
    answers = iter([existing_edition])
    query.first.side_effect = lambda: next(answers, None)
    session.query.return_value = query
    return session


class _Pipeline:
    def __init__(self, session: MagicMock):
        self.session = session
        self.db_manager = MagicMock(spec=DatabaseManager)
        self.db_manager.get_session.return_value.__enter__.return_value = session
        self.scout_manager = MagicMock()
        self.scout_manager.enrich.return_value = dict(METADATA)
        self.persisted: list[tuple[dict, UUID | None]] = []
        self.stored_titles: list[str] = []

    def record_persist(self, session, row, trope_manager):
        self.persisted.append((row, current_user_id.get()))
        assert session is self.session
        assert trope_manager is self.trope_manager_cls.return_value
        work = persist_enriched_work(session, row, trope_manager)
        if work is not None:
            self.stored_titles.append(row["Title"])
        return work

    def run(self, key: str = KEY) -> None:
        with (
            patch.object(assets, "TropeManager") as trope_manager_cls,
            patch.object(assets, "mlflow") as mlflow,
            patch.object(assets, "persist_enriched_work", side_effect=self.record_persist),
        ):
            self.trope_manager_cls = trope_manager_cls
            self.mlflow = mlflow
            _run_partition(key, self.db_manager, self.scout_manager)

    def history(self) -> list[ReadingHistory]:
        return [c.args[0] for c in self.session.add.call_args_list if isinstance(c.args[0], ReadingHistory)]


@pytest.fixture
def raw_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw = tmp_path / "data" / "raw"
    raw.mkdir(parents=True)
    (raw / f"{KEY}.csv").write_text(CSV, encoding="utf-8")
    return raw


def test_every_new_book_is_enriched_and_stored_for_the_ingest_user(raw_dir, monkeypatch):
    reader = uuid4()
    monkeypatch.setenv("INGEST_USER_ID", str(reader))
    pipeline = _Pipeline(_session())
    caller = current_user_id.get()

    pipeline.run()

    assert pipeline.scout_manager.enrich.call_args_list == [
        call(title="The Way of Kings", author="Brandon Sanderson", format="hardcover"),
        call(title="Project Hail Mary", author="Andy Weir", format="audiobook"),
    ]
    rows = [row for row, _user in pipeline.persisted]
    assert [row["Title"] for row in rows] == ["The Way of Kings", "Project Hail Mary"]
    assert [row["Author_1"] for row in rows] == ["Brandon Sanderson", "Andy Weir"]
    assert [bool(row["skip_enrichment"]) for row in rows] == [False, False]
    assert all(row["isbn_13"] == METADATA["isbn_13"] and row["genres"] == ["Fantasy"] for row in rows)
    assert [user for _row, user in pipeline.persisted] == [reader, reader]
    pipeline.trope_manager_cls.assert_called_once_with(session=pipeline.session)

    history = pipeline.history()
    assert len(history) == 2
    assert {entry.user_id for entry in history} == {reader}

    pipeline.mlflow.set_experiment.assert_called_once_with("metadata_enrichment")
    pipeline.mlflow.start_run.assert_called_once_with(run_name=f"enrich_{KEY}")
    # One session reads what is stored before enriching, a second one writes.
    assert pipeline.db_manager.get_session.call_count == 2
    # The ingest user is set for the write only and then handed back.
    assert current_user_id.get() == caller


def test_without_ingest_user_id_the_rows_are_the_operators(raw_dir, monkeypatch):
    monkeypatch.delenv("INGEST_USER_ID", raising=False)
    pipeline = _Pipeline(_session())

    # Some other identity in the caller's context, so the default can only come from the pipeline.
    with as_user(uuid4()):
        pipeline.run()

    assert [user for _row, user in pipeline.persisted] == [DEFAULT_USER_ID, DEFAULT_USER_ID]
    assert {entry.user_id for entry in pipeline.history()} == {DEFAULT_USER_ID}


def test_a_stored_edition_is_not_enriched_again_but_its_read_is_stored(raw_dir, monkeypatch):
    monkeypatch.delenv("INGEST_USER_ID", raising=False)
    stored = Edition(work=Work(title="The Way of Kings", id="existing-work-id"), format="hardcover", id="ed-1")
    pipeline = _Pipeline(_session(existing_edition=stored))

    pipeline.run()

    assert pipeline.scout_manager.enrich.call_args_list == [
        call(title="Project Hail Mary", author="Andy Weir", format="audiobook")
    ]
    rows = [row for row, _user in pipeline.persisted]
    assert [(row["Title"], row["skip_enrichment"]) for row in rows] == [
        ("The Way of Kings", True),
        ("Project Hail Mary", False),
    ]
    assert pd.isna(rows[0]["isbn_13"])
    assert len(pipeline.history()) == 2


def test_a_book_without_contributors_is_skipped_and_the_rest_are_stored(raw_dir, monkeypatch, caplog):
    monkeypatch.delenv("INGEST_USER_ID", raising=False)
    pipeline = _Pipeline(_session())
    pipeline.scout_manager.enrich.side_effect = [{**METADATA, "contributors": []}, dict(METADATA)]

    with caplog.at_level(logging.WARNING, logger=assets.__name__):
        pipeline.run()

    assert len(pipeline.persisted) == 2
    assert pipeline.stored_titles == ["Project Hail Mary"]
    assert len(pipeline.history()) == 1
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and r.name == assets.__name__]
    assert warnings == ["No contributors found for 'The Way of Kings'. Skipping work creation."]


def test_a_missing_file_raises_before_any_scout_or_database_work(raw_dir):
    pipeline = _Pipeline(_session())

    with pytest.raises(FileNotFoundError):
        pipeline.run("no_such_file")

    pipeline.scout_manager.enrich.assert_not_called()
    pipeline.db_manager.get_session.assert_not_called()
    pipeline.mlflow.start_run.assert_not_called()


def test_an_empty_file_raises_before_any_scout_or_database_work(raw_dir):
    (raw_dir / "empty.csv").write_text("", encoding="utf-8")
    pipeline = _Pipeline(_session())

    with pytest.raises(pd.errors.EmptyDataError):
        pipeline.run("empty")

    pipeline.scout_manager.enrich.assert_not_called()
    pipeline.db_manager.get_session.assert_not_called()


def test_a_file_with_only_its_header_raises_before_any_scout_or_database_work(raw_dir):
    """Today's behaviour, pinned rather than endorsed: the cleaning drops the empty frame's columns."""
    (raw_dir / "header_only.csv").write_text(CSV.splitlines()[0] + "\n", encoding="utf-8")
    pipeline = _Pipeline(_session())

    with pytest.raises(ValueError, match="Author"):
        pipeline.run("header_only")

    pipeline.scout_manager.enrich.assert_not_called()
    pipeline.db_manager.get_session.assert_not_called()
