"""The series migration (e1f2a3b4c5d6, GH #300, ADR-104) against the models, without a
database. Executed in CI by the migration chain (test/integration/test_migrations.py, which
also compares the migrated schema with the models) and by test_series_service_db.py."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Numeric
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CheckConstraint, CreateIndex, CreateTable

from agentic_librarian.db import models
from agentic_librarian.series import names

REPO = Path(__file__).resolve().parents[2]
FILE = "e1f2a3b4c5d6_series_tables.py"
NEW_TABLES = {"series", "work_series"}


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_series_tables", REPO / "alembic" / "versions" / FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    text = (REPO / "alembic" / "versions" / FILE).read_text(encoding="utf-8")
    upgrade, downgrade = text.split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_sits_on_top_of_the_trope_review_status_and_only_the_rulings_follow_it(migration):
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)
    assert (migration.revision, migration.down_revision) == ("e1f2a3b4c5d6", "a4ff97e8b8da")
    # The series rulings (f2a3b4c5d6e7, ADR-110) add three columns to `series` on top of it; the
    # skip mark of the rating screen (a3b4c5d6e7f8, ADR-121) and the alternative titles (b4c5d6e7f8a9,
    # ADR-136) come after and are not about series, nor the usage cache counts (d7e8f9a0b1c2, ADR-139), nor who
    # answered a reply (e8f9a0b1c2d3, ADR-146), nor the own-key store (f9a0b1c2d3e4, ADR-149).
    assert [revision.revision for revision in script.walk_revisions("e1f2a3b4c5d6", "heads")][:-1] == [
        "f9a0b1c2d3e4",
        "e8f9a0b1c2d3",
        "d7e8f9a0b1c2",
        "b4c5d6e7f8a9",
        "a3b4c5d6e7f8",
        "f2a3b4c5d6e7",
    ]
    # The code needs the tables to store a series, so this is migrate-then-deploy (ADR-058).
    assert getattr(migration, "POST_DEPLOY", False) is False


def _model_checks(table: str) -> dict[str, str]:
    return {
        c.name: str(c.sqltext) for c in models.Base.metadata.tables[table].constraints if isinstance(c, CheckConstraint)
    }


@pytest.mark.parametrize("table", sorted(NEW_TABLES))
def test_models_and_migration_declare_the_same_check_constraints(migration, table):
    assert _model_checks(table) == migration.CHECKS[table]


def test_allowed_values_agree_between_the_migration_the_models_and_the_code(migration):
    assert migration.LINK_SOURCES == models.WORK_SERIES_SOURCES == names.LINK_SOURCES
    assert migration.ORDER_DECIDERS == models.SERIES_ORDER_DECIDERS


def test_the_migration_is_additive_two_new_tables_and_nothing_else():
    """The design's promise: no existing table gains a column, and no data moves."""
    upgrade = _body("upgrade")

    assert re.findall(r"op\.create_table\(\s*\"(\w+)\"", upgrade) == ["series", "work_series"]
    assert re.findall(r"op\.create_index\(\"\w+\", \"(\w+)\"", upgrade) == ["series", "work_series"]
    for forbidden in (
        "add_column", "alter_column", "drop_column", "drop_table", "drop_constraint", "create_foreign_key",
        "create_unique_constraint", "create_check_constraint", "rename_table", "bulk_insert",
        "UPDATE ", "INSERT ", "DELETE ", "TRUNCATE", "ALTER TABLE",
    ):  # fmt: skip
        assert forbidden not in upgrade, forbidden
    # The only raw statement is the lock timeout.
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_the_downgrade_drops_exactly_what_the_upgrade_created():
    downgrade = _body("downgrade")

    assert re.findall(r"op\.drop_table\(\"(\w+)\"\)", downgrade) == ["work_series", "series"]
    assert re.findall(r"op\.drop_index\(\"(\w+)\"", downgrade) == [
        "ix_work_series_series_position",
        "ix_series_match_key",
    ]


@pytest.mark.parametrize("table", sorted(NEW_TABLES))
def test_the_migration_names_every_column_of_the_model(table):
    created = _body("upgrade").split(f'op.create_table(\n        "{table}"')[1].split("op.create_index")[0]
    # Less the four columns the rulings migration adds to `series` (f2a3b4c5d6e7).
    later = {"alias_hardcover_ids", "owner_named_at", "not_a_series_at", "merged_series_ids"}
    assert re.findall(r"sa\.Column\(\"(\w+)\"", created) == [
        c.name for c in models.Base.metadata.tables[table].columns if c.name not in later
    ]


def test_a_series_is_one_row_per_hardcover_id_and_a_link_is_one_row_per_work_and_series():
    series = str(CreateTable(models.Series.__table__).compile(dialect=postgresql.dialect()))
    link = str(CreateTable(models.WorkSeries.__table__).compile(dialect=postgresql.dialect()))

    assert "CONSTRAINT uq_series_hardcover_series_id UNIQUE (hardcover_series_id)" in series
    assert "hardcover_series_id INTEGER," in series  # nullable: a series from a label has none
    assert "PRIMARY KEY (work_id, series_id)" in link
    # No uniqueness on (series, position): two works may share one until they are merged.
    assert "UNIQUE" not in link
    indexes = {
        index.name: str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        for index in models.WorkSeries.__table__.indexes
    }
    assert indexes == {
        "ix_work_series_series_position": "CREATE INDEX ix_work_series_series_position ON work_series (series_id, position)"
    }


def test_positions_are_exact_decimals_not_floats():
    for column in (models.WorkSeries.__table__.c.position, models.WorkSeries.__table__.c.position_end):
        assert isinstance(column.type, Numeric) and (column.type.precision, column.type.scale) == (7, 2)
        assert column.nullable


def test_neither_foreign_key_deletes_or_nulls_a_link_by_itself():
    """ADR-082's house rule: a dependent row is removed only by a tool that names it in its
    plan. A cascade would let a works merge drop a series link nobody reviewed."""
    link = str(CreateTable(models.WorkSeries.__table__).compile(dialect=postgresql.dialect()))

    assert "CONSTRAINT fk_work_series_work_id FOREIGN KEY(work_id) REFERENCES works (id)" in link
    assert "CONSTRAINT fk_work_series_series_id FOREIGN KEY(series_id) REFERENCES series (id)" in link
    assert "ON DELETE" not in link and "ON UPDATE" not in link
    for constraint in models.WorkSeries.__table__.foreign_key_constraints:
        assert constraint.ondelete is None and constraint.onupdate is None


def test_a_new_series_counts_as_order_matters_with_no_decision():
    table = models.Series.__table__

    assert not table.c.order_matters.nullable and table.c.order_matters.server_default.arg.text == "true"
    assert table.c.order_decided_by.nullable and table.c.order_decided_by.server_default is None
    assert table.c.alias_keys.server_default.arg.text == "'{}'"
    assert models.WorkSeries.__table__.c.is_compilation.server_default.arg.text == "false"


def test_no_existing_model_reaches_the_new_tables():
    """CLAUDE.md rule 11. The works-merge tool deletes a work through the ORM, which loads
    every collection declared on `Work`; it can run against a database without these tables
    (that already failed once, for `Work.suggestions`). So no relationship of any existing
    model may point at them, and no existing table may reference them."""
    configure_mappers()
    for mapper in models.Base.registry.mappers:
        if mapper.local_table.name in NEW_TABLES:
            # The new models declare no relationship either: every statement on these
            # tables is written out in series/service.py.
            assert list(mapper.relationships) == []
            continue
        for relationship in mapper.relationships:
            reached = {relationship.mapper.local_table.name}
            if relationship.secondary is not None:
                reached.add(relationship.secondary.name)
            assert not reached & NEW_TABLES, f"{mapper.class_.__name__}.{relationship.key}"
    for table in models.Base.metadata.tables.values():
        if table.name in NEW_TABLES:
            continue
        assert not {fk.column.table.name for fk in table.foreign_keys} & NEW_TABLES, table.name


def test_a_series_row_has_no_reader_and_no_author_column():
    """Catalog data only, and no author key: merging two author rows must touch nothing here
    (the author repair runs before this migration and after it, unchanged)."""
    for table in NEW_TABLES:
        columns = {c.name for c in models.Base.metadata.tables[table].columns}
        assert not any("user" in name or "author" in name for name in columns)
    assert {fk.column.table.name for fk in models.Base.metadata.tables["work_series"].foreign_keys} == {
        "works",
        "series",
    }
    assert models.Base.metadata.tables["series"].foreign_keys == set()
