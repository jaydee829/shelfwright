"""The retired legacy style tables in their PRE-migration shape, for the maintenance tools'
guard tests (ADR-086).

The tools ship before migration 7178d520873c archives `styles`, `author_styles`,
`narrator_styles` and `work_styles`; in that window the link tables are live, with foreign
keys into works, authors and narrators. At a head without that migration the baseline
migration already made them; at a head with it they are in `archive`, so the helper creates
minimal copies in the live schema (mirroring the originals' columns and foreign keys) and drops
them again. Raw SQL only: the tables have no model.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

# link table -> (owner column, owner table)
LINK_TABLES: dict[str, tuple[str, str]] = {
    "work_styles": ("work_id", "works"),
    "author_styles": ("author_id", "authors"),
    "narrator_styles": ("narrator_id", "narrators"),
}

_CREATE_STYLES = """
CREATE TABLE styles (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    category text NOT NULL,
    description text,
    embedding vector(1536)
)
"""


def _create_link(table: str, column: str, owner: str) -> str:
    return (
        f"CREATE TABLE {table} ("
        f"{column} uuid NOT NULL REFERENCES {owner}(id), "
        "style_id uuid NOT NULL REFERENCES styles(id), "
        "attribute_type text NOT NULL, "
        f"PRIMARY KEY ({column}, style_id, attribute_type))"
    )


class LegacyStyleTables:
    """Writes and reads legacy style rows by raw SQL."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.style_ids: list[UUID] = []

    def add(self, connection, table: str, owner_id: UUID, attribute_type: str = "tone") -> UUID:
        """Insert one style and one link row for `owner_id`, on the caller's connection or
        session (so it can reference rows that session has not committed yet)."""
        column, _owner = LINK_TABLES[table]
        style_id = uuid4()
        connection.execute(
            text("INSERT INTO styles (id, name, category) VALUES (:id, :name, 'Work')"),
            {"id": style_id, "name": f"Invented legacy style {style_id}"},
        )
        connection.execute(
            text(f"INSERT INTO {table} ({column}, style_id, attribute_type) VALUES (:owner, :style, :attr)"),
            {"owner": owner_id, "style": style_id, "attr": attribute_type},
        )
        self.style_ids.append(style_id)
        return style_id

    def remove(self, connection, table: str, owner_id: UUID) -> None:
        column, _owner = LINK_TABLES[table]
        connection.execute(text(f"DELETE FROM {table} WHERE {column} = :owner"), {"owner": owner_id})

    def rows(self, connection=None) -> dict[str, set[tuple]]:
        """Every legacy row, per table, read on `connection` (a session works too) or on a
        fresh connection of the helper's own."""
        if connection is None:
            with self.engine.connect() as own:
                return self.rows(own)
        out = {"styles": {tuple(r) for r in connection.execute(text("SELECT id, name, category FROM styles"))}}
        for table, (column, _owner) in LINK_TABLES.items():
            out[table] = {
                tuple(r) for r in connection.execute(text(f"SELECT {column}, style_id, attribute_type FROM {table}"))
            }
        return out


@contextmanager
def live_legacy_style_tables(db_url: str) -> Iterator[LegacyStyleTables]:
    """Make sure the four legacy tables are live in the current schema for the block, then put
    the database back: drop the tables this created, or delete the rows written through the
    helper from tables that were already there."""
    engine = create_engine(db_url)
    created: list[str] = []
    with engine.begin() as connection:

        def missing(table: str) -> bool:
            return connection.execute(
                text("SELECT to_regclass(quote_ident(current_schema()) || '.' || :t) IS NULL"), {"t": table}
            ).scalar()

        if missing("styles"):
            connection.execute(text(_CREATE_STYLES))
            created.append("styles")
        for table, (column, owner) in LINK_TABLES.items():
            if missing(table):
                connection.execute(text(_create_link(table, column, owner)))
                created.append(table)
    helper = LegacyStyleTables(engine)
    try:
        yield helper
    finally:
        with engine.begin() as connection:
            ids = [str(i) for i in helper.style_ids]
            for table in LINK_TABLES:
                if table in created:
                    connection.execute(text(f"DROP TABLE {table}"))
                elif ids:
                    connection.execute(
                        text(f"DELETE FROM {table} WHERE style_id = ANY(CAST(:ids AS uuid[]))"), {"ids": ids}
                    )
            if "styles" in created:
                connection.execute(text("DROP TABLE styles"))
            elif ids:
                connection.execute(text("DELETE FROM styles WHERE id = ANY(CAST(:ids AS uuid[]))"), {"ids": ids})
        engine.dispose()
