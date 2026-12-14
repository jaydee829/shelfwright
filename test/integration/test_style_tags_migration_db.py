"""The style-tags migration (a7b8c9d0e1f2; GH #72, #82, #178; ADR-076), executed.

Two schemas are exercised. The migration itself runs on a scratch database taken to the
revision before it and seeded with raw SQL: that is the state production is in when the
operator runs it (CLAUDE.md rule 11). The constraints are then tried on the session test
database, which is at head and holds the seed, with raw SQL so that nothing in the
application can refuse a value before the database sees it."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CheckConstraint

from agentic_librarian.db.models import Base
from alembic import command
from test.conftest import performance_type_migration, style_tags_migration

pytestmark = pytest.mark.db_integration

SCRATCH_DB = "alembic_style_tags_test"
PRE = "f6a7b8c9d0e1"
POST = "a7b8c9d0e1f2"

STYLE_TABLES = {
    "style_fields",
    "style_vocabulary",
    "work_style_tags",
    "author_scouted_style_tags",
    "author_style_tags",
    "narrator_style_tags",
    "edition_style_tags",
    "style_scout_records",
}
LEGACY_TABLES = ("styles", "author_styles", "work_styles", "narrator_styles")
NOW = datetime(2026, 12, 12, tzinfo=UTC)


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


@pytest.fixture(scope="module")
def migration():
    return style_tags_migration()


# --- the migration, from the revision before it -----------------------------------------------------


@pytest.fixture()
def scratch():
    """(alembic config, engine) on a scratch database migrated to the revision before the
    style tags, holding legacy style rows the migration must leave alone."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, PRE)
    engine = create_engine(url)
    with engine.begin() as conn:
        _seed_legacy(conn)
    yield cfg, engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def _seed_owners(conn, ids: dict[str, UUID] | None = None) -> dict[str, UUID]:
    """A work, an author, a narrator and an audiobook edition."""
    ids = ids if ids is not None else {name: uuid4() for name in ("work", "author", "narrator", "edition")}
    conn.execute(text("INSERT INTO works (id, title) VALUES (:id, 'Invented Title')"), {"id": ids["work"]})
    conn.execute(text("INSERT INTO authors (id, name) VALUES (:id, 'Invented Author')"), {"id": ids["author"]})
    conn.execute(text("INSERT INTO narrators (id, name) VALUES (:id, 'Invented Narrator')"), {"id": ids["narrator"]})
    conn.execute(
        text("INSERT INTO editions (id, work_id, format) VALUES (:id, :w, 'audiobook')"),
        {"id": ids["edition"], "w": ids["work"]},
    )
    return ids


def _seed_legacy(conn) -> dict[str, UUID]:
    """`_seed_owners`, and legacy free-text styles on the work, author and narrator: the rows
    production held when the style tags were added."""
    ids = {name: uuid4() for name in ("work", "author", "narrator", "edition", "s_work", "s_author", "s_narrator")}
    _seed_owners(conn, ids)
    for key, category, name in (
        ("s_work", "Work", "darker than baseline, with five rotating points of view (invented)"),
        ("s_author", "Author", "cinematic, vivid, immersive"),
        ("s_narrator", "Narrator", "distinct voices"),
    ):
        conn.execute(
            text("INSERT INTO styles (id, name, category) VALUES (:id, :n, :c)"),
            {"id": ids[key], "n": name, "c": category},
        )
    conn.execute(
        text("INSERT INTO work_styles (work_id, style_id, attribute_type) VALUES (:o, :s, 'tone')"),
        {"o": ids["work"], "s": ids["s_work"]},
    )
    conn.execute(
        text("INSERT INTO author_styles (author_id, style_id, attribute_type) VALUES (:o, :s, 'world_building')"),
        {"o": ids["author"], "s": ids["s_author"]},
    )
    conn.execute(
        text(
            "INSERT INTO narrator_styles (narrator_id, style_id, attribute_type) VALUES (:o, :s, 'voice_differentiation')"
        ),
        {"o": ids["narrator"], "s": ids["s_narrator"]},
    )
    return ids


def _revision(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def _legacy_state(engine) -> dict:
    """Every row and every column definition of the legacy style tables."""
    insp = inspect(engine)
    with engine.connect() as conn:
        return {
            table: {
                "columns": [(c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(table)],
                "rows": sorted(tuple(str(v) for v in row) for row in conn.execute(text(f"SELECT * FROM {table}"))),
                "indexes": sorted(i["name"] for i in insp.get_indexes(table)),
                "uniques": sorted(u["name"] for u in insp.get_unique_constraints(table)),
            }
            for table in LEGACY_TABLES
        }


def _vocabulary(engine) -> list[dict]:
    columns = "id, entity, field, kind, name, match_key, definition, scale_position, status, decided_by, reason"
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT {columns} FROM style_vocabulary")).mappings().all()
    return sorted((dict(row) for row in rows), key=lambda row: (row["entity"], row["field"], str(row["id"])))


def _expected_vocabulary(migration) -> list[dict]:
    keep = (
        "id",
        "entity",
        "field",
        "kind",
        "name",
        "match_key",
        "definition",
        "scale_position",
        "status",
        "decided_by",
        "reason",
    )
    rows = [{k: row[k] for k in keep} for row in migration.seed_tag_rows()]
    return sorted(rows, key=lambda row: (row["entity"], row["field"], str(row["id"])))


# The vocabulary at head: a7b8c9d0e1f2's seed with d0e1f2a3b4c5's four performance_type tags
# and its one rewritten definition. What the per-test reset leaves.
HEAD_TAGS = 155


def _expected_vocabulary_at_head(migration) -> list[dict]:
    later = performance_type_migration()
    changes = {name: new for name, _old, new in later.DEFINITION_CHANGES}
    rows = [
        {**row, "definition": changes[row["name"]]} if row["field"] == later.FIELD and row["name"] in changes else row
        for row in _expected_vocabulary(migration)
    ]
    rows += [
        {
            "id": later.tag_id(name),
            "entity": later.ENTITY,
            "field": later.FIELD,
            "kind": "tags",
            "name": name,
            "match_key": later.match_key(name),
            "definition": definition,
            "scale_position": None,
            "status": "approved",
            "decided_by": "seed",
            "reason": later.REASON,
        }
        for name, definition in later.TAGS
    ]
    return sorted(rows, key=lambda row: (row["entity"], row["field"], str(row["id"])))


def test_pre_state_schema_has_none_of_the_style_tag_tables(scratch):
    """Guards the fixture: if PRE stopped being the pre-state the tests below would pass
    against the wrong schema."""
    _cfg, engine = scratch

    assert _revision(engine) == PRE
    assert not STYLE_TABLES & _tables(engine)
    assert set(LEGACY_TABLES) <= _tables(engine)


def test_upgrade_creates_the_tables_seeds_the_vocabulary_and_touches_nothing_else(scratch, migration):
    cfg, engine = scratch
    tables_before = _tables(engine)
    legacy_before = _legacy_state(engine)

    command.upgrade(cfg, POST)

    assert _revision(engine) == POST
    assert _tables(engine) == tables_before | STYLE_TABLES
    assert _legacy_state(engine) == legacy_before
    # The seed, whole: 23 fields and 151 tags, each exactly as the migration spells it.
    with engine.connect() as conn:
        fields = [dict(r) for r in conn.execute(text("SELECT entity, field, kind FROM style_fields")).mappings()]
        embedded = conn.execute(text("SELECT count(*) FROM style_vocabulary WHERE embedding IS NOT NULL")).scalar_one()
        undated = conn.execute(
            text("SELECT count(*) FROM style_vocabulary WHERE decided_at IS NULL OR created_at IS NULL")
        ).scalar_one()
        aliased = conn.execute(text("SELECT count(*) FROM style_vocabulary WHERE alias_to IS NOT NULL")).scalar_one()
        other_rows = {
            table: conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            for table in sorted(STYLE_TABLES - {"style_fields", "style_vocabulary"})
        }
    assert sorted(fields, key=lambda r: (r["entity"], r["field"])) == sorted(
        migration.seed_field_rows(), key=lambda r: (r["entity"], r["field"])
    )
    assert len(fields) == 23
    assert _vocabulary(engine) == _expected_vocabulary(migration)
    assert len(_vocabulary(engine)) == 151
    # No embedding call in a migration; the tags are embedded by an operator step later.
    assert (embedded, undated, aliased) == (0, 0, 0)
    # Nothing is tagged by the migration: every link table and the scout records are empty.
    assert other_rows == dict.fromkeys(sorted(STYLE_TABLES - {"style_fields", "style_vocabulary"}), 0)


def test_upgraded_schema_matches_the_models_check_constraints_by_name(scratch, migration):
    """Autogenerate does not compare CHECK constraints (test_migrations.py covers the rest),
    so this compares them directly: what the migration created, what the models declare, and
    what the migration's own table says it creates."""
    cfg, engine = scratch
    command.upgrade(cfg, POST)
    insp = inspect(engine)

    in_database = {table: {c["name"] for c in insp.get_check_constraints(table)} for table in STYLE_TABLES}
    declared = {
        table: {c.name for c in Base.metadata.tables[table].constraints if isinstance(c, CheckConstraint)}
        for table in STYLE_TABLES
    }

    assert in_database == declared == {table: set(checks) for table, checks in migration.CHECKS.items()}
    with engine.connect() as conn:
        unvalidated = conn.execute(
            text("SELECT conname FROM pg_constraint WHERE conname LIKE 'ck\\_%style%' AND NOT convalidated")
        ).all()
    assert unvalidated == []


def test_downgrade_then_upgrade_round_trip(scratch, migration):
    cfg, engine = scratch
    tables_before = _tables(engine)
    legacy_before = _legacy_state(engine)
    command.upgrade(cfg, POST)

    command.downgrade(cfg, PRE)

    assert _revision(engine) == PRE
    assert _tables(engine) == tables_before
    assert _legacy_state(engine) == legacy_before
    with engine.connect() as conn:
        leftovers = conn.execute(
            text("SELECT count(*) FROM pg_class WHERE relname LIKE '%style_tags%' OR relname LIKE 'style\\_%'")
        ).scalar_one()
    assert leftovers == 0

    command.upgrade(cfg, POST)

    assert _revision(engine) == POST
    assert _tables(engine) == tables_before | STYLE_TABLES
    # The seeded ids are deterministic: the second upgrade recreates the very same rows.
    assert _vocabulary(engine) == _expected_vocabulary(migration)
    assert _legacy_state(engine) == legacy_before


def test_downgrade_works_with_tags_and_a_scout_record_stored(scratch, migration):
    """After the enrichment PR the tables hold data; the downgrade must still run (and the
    docstring says it discards that data)."""
    cfg, engine = scratch
    command.upgrade(cfg, POST)
    with engine.begin() as conn:
        work_id = conn.execute(text("SELECT id FROM works")).scalar_one()
        tag = conn.execute(
            text("SELECT id, entity, field, kind FROM style_vocabulary WHERE field = 'tone' AND name = 'Dark'")
        ).one()
        conn.execute(
            text(
                "INSERT INTO work_style_tags (work_id, vocabulary_id, entity, field, kind, provenance, scouted_at) "
                "VALUES (:w, :v, :e, :f, :k, 'evidence', now())"
            ),
            {"w": work_id, "v": tag.id, "e": tag.entity, "f": tag.field, "k": tag.kind},
        )
        _insert_record(conn, work_id=work_id)
    legacy_before = _legacy_state(engine)

    command.downgrade(cfg, PRE)

    assert _revision(engine) == PRE
    assert not STYLE_TABLES & _tables(engine)
    assert _legacy_state(engine) == legacy_before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM works")).scalar_one() == 1


# --- the constraints, on the migrated test database ---------------------------------------------------


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


@pytest.fixture
def owners(engine):
    """Ids of one work, author, narrator and audiobook edition. No legacy style rows: at head
    the legacy tables are archived (7178d520873c, ADR-087)."""
    with engine.begin() as conn:
        return _seed_owners(conn)


def _tag(conn, entity: str, field: str, name: str):
    return conn.execute(
        text("SELECT id, entity, field, kind FROM style_vocabulary WHERE entity = :e AND field = :f AND name = :n"),
        {"e": entity, "f": field, "n": name},
    ).one()


def _insert_tag(conn, **overrides) -> UUID:
    """One vocabulary row by raw SQL: a well-formed proposed tone tag unless overridden."""
    values = {
        "id": uuid4(),
        "entity": "book",
        "field": "tone",
        "kind": "tags",
        "name": "Quietly Menacing",
        "definition": None,
        "scale_position": None,
        "status": "proposed",
        "alias_to": None,
        "decided_by": None,
        "created_at": NOW,
    }
    values.update(overrides)
    values.setdefault("match_key", values["name"].lower().replace("-", " "))
    columns = ", ".join(values)
    conn.execute(
        text(f"INSERT INTO style_vocabulary ({columns}) VALUES ({', '.join(':' + c for c in values)})"), values
    )
    return values["id"]


def _insert_link(conn, table: str, owner_column: str, owner_id: UUID, tag, **overrides) -> None:
    values = {
        owner_column: owner_id,
        "vocabulary_id": tag.id,
        "entity": tag.entity,
        "field": tag.field,
        "kind": tag.kind,
        "provenance": "evidence",
        "scouted_at": NOW,
    }
    values.update(overrides)
    columns = ", ".join(values)
    conn.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({', '.join(':' + c for c in values)})"), values)


def _insert_record(conn, **overrides) -> None:
    values = {
        "id": uuid4(),
        "work_id": None,
        "author_id": None,
        "narrator_id": None,
        "edition_id": None,
        "scouted_at": NOW,
        "outcome": "tagged",
        "outcome_reason": None,
        "research_attempts": 1,
        "source_count": 3,
        "verified": True,
        "memory_gate": "not_asked",
        "evidence_fields": 6,
        "memory_fields": 0,
        "empty_fields": 8,
        "thin": False,
        "attempts": 1,
    }
    values.update(overrides)
    columns = ", ".join(values)
    conn.execute(
        text(f"INSERT INTO style_scout_records ({columns}) VALUES ({', '.join(':' + c for c in values)})"), values
    )


def _count(engine, table: str) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def test_the_test_database_holds_the_seed_after_the_per_test_reset(engine, migration):
    """The conftest truncates every table before each test and puts the seed back with the
    migrations' own inserts; the tests below depend on it."""
    assert _vocabulary(engine) == _expected_vocabulary_at_head(migration)
    assert len(_vocabulary(engine)) == HEAD_TAGS
    assert _count(engine, "style_fields") == 23


@pytest.mark.parametrize(
    "name",
    [
        "3rd person limited, five rotating POVs — each chapter anchored to one of five distinct protagonists",
        "none (or unintentional, not a primary characteristic of thrillers)",
        "Dark, Gritty",
        "One Two Three Four",
        "Dark  Humor",
        " Dark",
        "Dark ",
        "Fast--Paced",
        "Slow-Burn-Ish Pace",
        "5 Rotating POVs",
        "Dark\nGrim",
        "Dark\n",
        "",
        "Supercalifragilisticexpialidocious Antidisestablishmentarian",
    ],
)
def test_free_text_cannot_be_stored_as_a_tag(engine, name):
    with pytest.raises(IntegrityError, match="ck_style_vocabulary_name_shape"), engine.begin() as conn:
        _insert_tag(conn, name=name)

    assert _count(engine, "style_vocabulary") == HEAD_TAGS


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        pytest.param({"match_key": "something else"}, "ck_style_vocabulary_match_key", id="match_key_not_the_names"),
        pytest.param({"name": "dark"}, "uq_style_vocabulary_entity_field_match_key", id="second_spelling_lower_case"),
        pytest.param(
            {"field": "pacing", "kind": "scale", "name": "Fast Paced", "scale_position": 9, "status": "approved"},
            "uq_style_vocabulary_entity_field_match_key",
            id="second_spelling_without_the_hyphen",
        ),
        pytest.param({"field": "genre"}, "fk_style_vocabulary_field", id="invented_field"),
        pytest.param({"field": "stakes"}, "fk_style_vocabulary_field", id="another_invented_field"),
        pytest.param(
            {"field": "voice_differentiation"}, "fk_style_vocabulary_field", id="narrator_field_in_the_book_scope"
        ),
        pytest.param({"entity": "narrator"}, "fk_style_vocabulary_field", id="book_field_in_the_narrator_scope"),
        pytest.param({"entity": "series"}, "fk_style_vocabulary_field", id="unknown_scope"),
        pytest.param(
            {"kind": "scale", "scale_position": 7, "status": "approved"},
            "fk_style_vocabulary_field",
            id="list_field_as_a_scale",
        ),
        pytest.param({"field": "pacing", "kind": "tags"}, "fk_style_vocabulary_field", id="scale_field_as_a_list"),
        pytest.param({"scale_position": 2}, "ck_style_vocabulary_scale_position", id="list_tag_with_a_position"),
        pytest.param(
            {"field": "pacing", "kind": "scale", "status": "approved", "name": "Glacial"},
            "ck_style_vocabulary_scale_position",
            id="scale_tag_without_a_position",
        ),
        pytest.param(
            {"field": "pacing", "kind": "scale", "status": "approved", "name": "Glacial", "scale_position": 0},
            "uq_style_vocabulary_scale_position",
            id="two_tags_on_one_scale_step",
        ),
        pytest.param(
            {"field": "pacing", "kind": "scale", "name": "Glacial", "scale_position": 9},
            "ck_style_vocabulary_scale_not_proposed",
            id="a_scale_is_closed_to_proposals",
        ),
        pytest.param({"status": "pending"}, "ck_style_vocabulary_status", id="unknown_status"),
        pytest.param({"status": None}, "status", id="status_required"),
        pytest.param({"decided_by": "a model"}, "ck_style_vocabulary_decided_by", id="unknown_decider"),
    ],
)
def test_the_vocabulary_refuses(engine, overrides, constraint):
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
        _insert_tag(conn, **overrides)

    assert _count(engine, "style_vocabulary") == HEAD_TAGS


def test_the_vocabulary_accepts_a_well_formed_proposal_and_an_alias(engine):
    with engine.begin() as conn:
        dark = _tag(conn, "book", "tone", "Dark")
        proposed = _insert_tag(conn)
        aliased = _insert_tag(conn, name="Darkish", status="rejected", alias_to=dark.id, decided_by="discriminator")

    with engine.connect() as conn:
        rows = dict(
            conn.execute(
                text("SELECT id, status FROM style_vocabulary WHERE id IN (:a, :b)"), {"a": proposed, "b": aliased}
            ).all()
        )
    assert rows == {proposed: "proposed", aliased: "rejected"}
    assert _count(engine, "style_vocabulary") == HEAD_TAGS + 2


@pytest.mark.parametrize(
    ("status", "target", "constraint"),
    [
        pytest.param("approved", ("book", "tone", "Dark"), "ck_style_vocabulary_alias", id="alias_on_an_approved_tag"),
        pytest.param("proposed", ("book", "tone", "Dark"), "ck_style_vocabulary_alias", id="alias_on_a_proposed_tag"),
        pytest.param(
            "rejected", ("book", "style", "Lyrical"), "fk_style_vocabulary_alias", id="alias_into_another_field"
        ),
        pytest.param(
            "rejected",
            ("narrator", "emotional_range", "Intimate"),
            "fk_style_vocabulary_alias",
            id="alias_into_another_scope",
        ),
        pytest.param(
            "rejected", ("book", "pacing", "Brisk"), "fk_style_vocabulary_alias", id="alias_from_a_list_to_a_scale"
        ),
    ],
)
def test_an_alias_must_sit_on_a_rejected_tag_and_stay_in_its_field(engine, status, target, constraint):
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
        _insert_tag(conn, status=status, alias_to=_tag(conn, *target).id)

    assert _count(engine, "style_vocabulary") == HEAD_TAGS


def test_a_tag_cannot_alias_itself(engine):
    own_id = uuid4()
    with pytest.raises(IntegrityError, match="ck_style_vocabulary_alias"), engine.begin() as conn:
        _insert_tag(conn, id=own_id, status="rejected", alias_to=own_id)


LINKS = {
    "work": ("work_style_tags", "work_id", ("book", "tone", "Dark")),
    "author": ("author_scouted_style_tags", "author_id", ("book", "tone", "Dark")),
    "narrator": ("narrator_style_tags", "narrator_id", ("narrator", "emotional_range", "Expressive")),
    "edition": ("edition_style_tags", "edition_id", ("edition", "performance_type", "Full Cast")),
}


@pytest.mark.parametrize("owner", list(LINKS))
@pytest.mark.parametrize("provenance", ["evidence", "memory"])
def test_a_link_to_a_tag_of_the_owners_scope_is_accepted_with_either_provenance(engine, owners, owner, provenance):
    table, column, tag_key = LINKS[owner]
    with engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, *tag_key), provenance=provenance)

    with engine.connect() as conn:
        stored = conn.execute(text(f"SELECT {column}, entity, field, kind, provenance FROM {table}")).all()
    assert stored == [(owners[owner], tag_key[0], tag_key[1], "tags", provenance)]


@pytest.mark.parametrize("owner", list(LINKS))
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        pytest.param({"provenance": None}, "provenance", id="provenance_required"),
        pytest.param({"provenance": "guess"}, "_provenance", id="unknown_provenance"),
        pytest.param({"provenance": "disputed"}, "_provenance", id="there_is_no_disputed_state"),
        pytest.param({"field": "genre"}, "_vocabulary", id="linked_under_an_invented_field"),
        pytest.param({"field": "pacing"}, "_vocabulary", id="linked_under_another_field"),
        pytest.param({"kind": "scale"}, "_vocabulary", id="linked_as_the_other_kind"),
        pytest.param({"entity": "series"}, "_entity", id="unknown_scope"),
        pytest.param({"vocabulary_id": uuid4()}, "_vocabulary", id="no_such_tag"),
        pytest.param({"scouted_at": None}, "scouted_at", id="scouted_at_required"),
    ],
)
def test_a_link_refuses(engine, owners, owner, overrides, constraint):
    table, column, tag_key = LINKS[owner]
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, *tag_key), **overrides)

    assert _count(engine, table) == 0


@pytest.mark.parametrize(
    ("owner", "foreign_tag"),
    [
        ("work", ("narrator", "emotional_range", "Expressive")),
        ("work", ("edition", "performance_type", "Full Cast")),
        ("author", ("narrator", "pacing", "Brisk")),
        ("narrator", ("book", "tone", "Dark")),
        ("narrator", ("edition", "production_quality", "Clean Audio")),
        ("edition", ("narrator", "consistency", "Steady")),
        ("edition", ("book", "pacing", "Brisk")),
    ],
)
def test_a_tag_of_another_scope_cannot_be_linked_either_honestly_or_by_lying_about_its_scope(
    engine, owners, owner, foreign_tag
):
    table, column, own_tag_key = LINKS[owner]
    own_scope = own_tag_key[0]
    # Honest: the link says what the tag is, and the table's entity CHECK refuses it.
    with pytest.raises(IntegrityError, match=f"ck_{table}_entity"), engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, *foreign_tag))
    # Lying: the link claims the table's scope, and the composite foreign key refuses it.
    with pytest.raises(IntegrityError, match=f"fk_{table}_vocabulary"), engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, *foreign_tag), entity=own_scope)

    assert _count(engine, table) == 0


@pytest.mark.parametrize(
    ("owner", "scope", "field", "first", "second"),
    [
        ("work", "book", "pacing", "Brisk", "Fast-Paced"),
        ("author", "book", "humor", "Serious", "Comedic"),
        ("narrator", "narrator", "pacing", "Measured", "Rapid-Fire"),
        ("edition", "edition", "production_quality", "Rough Audio", "Studio Polish"),
    ],
)
def test_one_owner_has_at_most_one_step_of_a_scale(engine, owners, owner, scope, field, first, second):
    table, column, _tag_key = LINKS[owner]
    with engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, scope, field, first))

    with pytest.raises(IntegrityError, match=f"uq_{table}_scale"), engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, scope, field, second))

    assert _count(engine, table) == 1


def test_a_list_field_takes_several_tags_and_the_same_tag_only_once(engine, owners):
    with engine.begin() as conn:
        for name in ("First-Person", "Second-Person", "Unreliable Narrator"):
            _insert_link(conn, "work_style_tags", "work_id", owners["work"], _tag(conn, "book", "perspective", name))

    with pytest.raises(IntegrityError, match="work_style_tags_pkey"), engine.begin() as conn:
        _insert_link(
            conn,
            "work_style_tags",
            "work_id",
            owners["work"],
            _tag(conn, "book", "perspective", "Second-Person"),
            provenance="memory",
        )

    assert _count(engine, "work_style_tags") == 3


@pytest.mark.parametrize(
    ("owner", "tag_key", "constraint"),
    [
        ("narrator", ("narrator", "consistency", "Steady"), "ck_narrator_style_tags_evidence_only"),
        ("edition", ("edition", "production_quality", "Studio Polish"), "ck_edition_style_tags_evidence_only"),
    ],
)
def test_reviews_only_fields_cannot_be_stored_from_memory(engine, owners, owner, tag_key, constraint):
    table, column, _own = LINKS[owner]
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, *tag_key), provenance="memory")
    with engine.begin() as conn:
        _insert_link(conn, table, column, owners[owner], _tag(conn, *tag_key), provenance="evidence")

    assert _count(engine, table) == 1


def test_the_blended_author_profile_has_no_provenance_and_the_same_structure(engine, owners):
    with engine.begin() as conn:
        tag = _tag(conn, "book", "pacing", "Brisk")
        conn.execute(
            text(
                "INSERT INTO author_style_tags (author_id, vocabulary_id, entity, field, kind, computed_at) "
                "VALUES (:a, :v, 'book', 'pacing', 'scale', now())"
            ),
            {"a": owners["author"], "v": tag.id},
        )
    columns = {c["name"] for c in inspect(engine).get_columns("author_style_tags")}
    assert columns == {"author_id", "vocabulary_id", "entity", "field", "kind", "computed_at"}

    with pytest.raises(IntegrityError, match="uq_author_style_tags_scale"), engine.begin() as conn:
        other = _tag(conn, "book", "pacing", "Measured")
        conn.execute(
            text(
                "INSERT INTO author_style_tags (author_id, vocabulary_id, entity, field, kind, computed_at) "
                "VALUES (:a, :v, 'book', 'pacing', 'scale', now())"
            ),
            {"a": owners["author"], "v": other.id},
        )
    with pytest.raises(IntegrityError, match="ck_author_style_tags_entity"), engine.begin() as conn:
        narrator_tag = _tag(conn, "narrator", "pacing", "Brisk")
        conn.execute(
            text(
                "INSERT INTO author_style_tags (author_id, vocabulary_id, entity, field, kind, computed_at) "
                "VALUES (:a, :v, 'narrator', 'pacing', 'scale', now())"
            ),
            {"a": owners["author"], "v": narrator_tag.id},
        )


def test_a_tag_in_use_cannot_be_deleted_from_the_vocabulary(engine, owners):
    with engine.begin() as conn:
        tag = _tag(conn, "book", "tone", "Dark")
        _insert_link(conn, "work_style_tags", "work_id", owners["work"], tag)

    with pytest.raises(IntegrityError, match="fk_work_style_tags_vocabulary"), engine.begin() as conn:
        conn.execute(text("DELETE FROM style_vocabulary WHERE id = :id"), {"id": tag.id})

    assert _count(engine, "style_vocabulary") == HEAD_TAGS


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        pytest.param({}, "ck_style_scout_records_one_owner", id="no_owner"),
        pytest.param({"work_id": "work", "author_id": "author"}, "ck_style_scout_records_one_owner", id="two_owners"),
        pytest.param(
            {"work_id": "work", "outcome": "guessed"}, 'ck_style_scout_records_outcome"', id="unknown_outcome"
        ),
        pytest.param(
            {"work_id": "work", "outcome_reason": "search did not fire"},
            "ck_style_scout_records_outcome_reason",
            id="tagged_with_a_failure_reason",
        ),
        pytest.param(
            {"work_id": "work", "outcome": "not_enough_evidence"},
            "ck_style_scout_records_outcome_reason",
            id="not_enough_evidence_without_a_reason",
        ),
        pytest.param(
            {"work_id": "work", "memory_gate": "maybe"}, "ck_style_scout_records_memory_gate", id="unknown_gate_verdict"
        ),
        pytest.param({"work_id": "work", "attempts": 0}, "ck_style_scout_records_counts", id="zero_attempts"),
        pytest.param({"work_id": "work", "evidence_fields": -1}, "ck_style_scout_records_counts", id="negative_count"),
        pytest.param({"work_id": "work", "verified": None}, "verified", id="verified_required"),
        pytest.param({"work_id": "work", "thin": None}, "thin", id="thin_required"),
        pytest.param({"work_id": uuid4()}, "fk_style_scout_records_work_id", id="no_such_work"),
    ],
)
def test_a_scout_record_refuses(engine, owners, overrides, constraint):
    resolved = {k: owners[v] if isinstance(v, str) and v in owners else v for k, v in overrides.items()}
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
        _insert_record(conn, **resolved)

    assert _count(engine, "style_scout_records") == 0


@pytest.mark.parametrize("owner", ["work", "author", "narrator", "edition"])
def test_each_entity_has_at_most_one_scout_record(engine, owners, owner):
    column = f"{owner}_id"
    with engine.begin() as conn:
        _insert_record(conn, **{column: owners[owner]})

    with pytest.raises(IntegrityError, match=f"uq_style_scout_records_{column}"), engine.begin() as conn:
        _insert_record(conn, **{column: owners[owner]})

    assert _count(engine, "style_scout_records") == 1


def test_a_scout_record_keeps_the_note_the_queries_and_an_unknown_search_state(engine, owners):
    note = "Reviews describe a slow, mournful book. " * 60
    with engine.begin() as conn:
        _insert_record(
            conn,
            work_id=owners["work"],
            outcome="not_enough_evidence",
            outcome_reason="not verified",
            verified=False,
            thin=True,
            evidence_fields=0,
            empty_fields=14,
            research_note=note,
            search_fired=None,
        )
        conn.execute(text("UPDATE style_scout_records SET search_queries = CAST(:q AS jsonb)"), {"q": '["one", "two"]'})

    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT research_note, search_queries, search_fired, last_failed_at FROM style_scout_records")
        ).one()
    assert row == (note, ["one", "two"], None, None)
