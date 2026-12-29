"""The one-off CSV pipeline: read one file from data/raw, enrich its books, store them with their tropes.

These were Dagster assets until Dagster was retired (GH #190, ADR-134); the names are kept. The app's own
import (`imports/`) is how readers bring their history; this is the operator's script path
(`scripts/run_etl_partition.py`).
"""

import logging
import os
from uuid import UUID

import mlflow
import pandas as pd

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    Author,
    Edition,
    Work,
    WorkContributor,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.ingest import HistoryIngestor
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.metadata_scout import ScoutManager
from agentic_librarian.scouts.trope_manager import TropeManager

logger = logging.getLogger(__name__)


def _ingest_user_id() -> UUID:
    """Bulk imports are operator-run; INGEST_USER_ID targets a friend's account
    (DEBT-001: 'friends send the operator a CSV'). Defaults to the operator."""
    raw = os.environ.get("INGEST_USER_ID")
    return UUID(raw) if raw else DEFAULT_USER_ID


def raw_history(partition_key: str) -> pd.DataFrame:
    """Loads and cleans raw reading history from data/raw/<partition_key>.csv."""
    path = f"data/raw/{partition_key}.csv"
    try:
        df = pd.read_csv(path)
    except FileNotFoundError:
        logger.error("File %s not found.", path)
        raise

    cleaned_df = HistoryIngestor(df).clean()
    logger.info("Read %d rows from %s", len(cleaned_df), path)
    return cleaned_df


def enriched_metadata(
    raw_history: pd.DataFrame,
    db_manager: DatabaseManager,
    scout_manager: ScoutManager,
    partition_key: str,
) -> pd.DataFrame:
    """Enriches reading history using the ScoutManager, skipping editions already stored."""
    enriched_rows = []

    mlflow.set_experiment("metadata_enrichment")
    with mlflow.start_run(run_name=f"enrich_{partition_key}"), db_manager.get_session() as session:
        for _, row in raw_history.iterrows():
            # Handle split authors: primary author is in Author_1
            primary_author = row.get("Author_1") or row.get("Author")
            title = row["Title"]
            fmt = row["format"]

            # Check if we already have this Edition (Work + Format)
            # This minimizes API calls
            existing_edition = (
                session.query(Edition)
                .join(Work)
                .join(WorkContributor)
                .join(Author)
                .filter(Work.title == title)
                .filter(Author.name == primary_author)
                .filter(Edition.format == fmt)
                .first()
            )

            if existing_edition:
                logger.info("Skipping enrichment for existing edition: %s (%s)", title, fmt)
                # Still include the row for ReadingHistory processing later
                enriched_rows.append({**row.to_dict(), "skip_enrichment": True})
            else:
                logger.info("Enriching new entry: %s (%s)", title, fmt)
                metadata = scout_manager.enrich(title=title, author=primary_author, format=fmt)
                # Merge original row with metadata
                combined = {**row.to_dict(), **metadata, "skip_enrichment": False}
                enriched_rows.append(combined)

    enriched_df = pd.DataFrame(enriched_rows)
    logger.info("Enriched %d rows; columns: %s", len(enriched_df), list(enriched_df.columns))
    return enriched_df


def vectorized_tropes(enriched_metadata: pd.DataFrame, db_manager: DatabaseManager) -> None:
    """Standardizes tropes and saves metadata + reading history to the database."""

    with as_user(_ingest_user_id()), db_manager.get_session() as session:
        trope_manager = TropeManager(session=session)
        for _, row in enriched_metadata.iterrows():
            if persist_enriched_work(session, row.to_dict(), trope_manager) is None:
                logger.warning("No contributors found for '%s'. Skipping work creation.", row["Title"])
    logger.info("Successfully vectorized tropes and updated database.")


def run_partition(partition_key: str, db_manager: DatabaseManager, scout_manager: ScoutManager) -> None:
    """Runs the three steps for data/raw/<partition_key>.csv; any failure is raised."""
    history = raw_history(partition_key)
    enriched = enriched_metadata(history, db_manager, scout_manager, partition_key)
    vectorized_tropes(enriched, db_manager)
