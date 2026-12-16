"""Every app table must be explicitly classified for the eval-database copy."""

from agentic_librarian.db.models import Base
from agentic_librarian.evals.tables import CATALOG_TABLES, NOT_COPIED_TABLES, READER_TABLES

_ALL = set(Base.metadata.tables)


def test_every_table_is_classified_exactly_once() -> None:
    sets = (CATALOG_TABLES, READER_TABLES, NOT_COPIED_TABLES)
    classified = [name for s in sets for name in s]
    assert len(classified) == len(set(classified)), "a table is in more than one set"
    assert set(classified) == _ALL


def test_no_table_with_a_user_column_is_catalog() -> None:
    offenders = []
    for name, table in Base.metadata.tables.items():
        has_user_column = "user_id" in table.columns
        refs_users = any(fk.column.table.name == "users" for fk in table.foreign_keys)
        if (has_user_column or refs_users) and name in CATALOG_TABLES:
            offenders.append(name)
    assert offenders == []


def test_reader_tables_are_exactly() -> None:
    expected = {
        "users",
        "reading_history",
        "suggestions",
        "to_read",
        "conversations",
        "messages",
        "usage",
        "user_credentials",
        "user_libraries",
        "access_requests",
        "import_jobs",
        "import_rows",
    }
    assert expected == READER_TABLES
