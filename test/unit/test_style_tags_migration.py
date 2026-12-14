"""The style-tags migration (a7b8c9d0e1f2, GH #72/#82/#178, ADR-076) against the code it
must agree with, without a database.

The migration writes the seed vocabulary and every CHECK constraint out in full, because a
migration must not import application code that can change. That makes three copies that
can drift: `style_vocab/vocabulary.py`, the migration, and the ORM models. Alembic's
autogenerate does not compare CHECK constraints or reference data, so the schema drift test
(test/integration/test_migrations.py) cannot see any of it. These tests can. The migration
and the constraints are executed in test/integration/test_style_tags_migration_db.py."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CheckConstraint, CreateIndex, CreateTable

from agentic_librarian.db import models
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.memory import MEMORY_EXCLUDED_FIELDS
from agentic_librarian.style_vocab.validation import match_key, shape_violations
from agentic_librarian.style_vocab.vocabulary import SEED_FIELDS, SEED_VOCABULARY, Entity, FieldKind, TagStatus

REPO = Path(__file__).resolve().parents[2]
REVISION = "a7b8c9d0e1f2"
DOWN_REVISION = "f6a7b8c9d0e1"

STYLE_TABLES = (
    "style_fields",
    "style_vocabulary",
    "work_style_tags",
    "author_scouted_style_tags",
    "author_style_tags",
    "narrator_style_tags",
    "edition_style_tags",
    "style_scout_records",
)
LINK_MODELS = {
    "work_style_tags": models.WorkStyleTag,
    "author_scouted_style_tags": models.AuthorScoutedStyleTag,
    "author_style_tags": models.AuthorStyleTag,
    "narrator_style_tags": models.NarratorStyleTag,
    "edition_style_tags": models.EditionStyleTag,
}


@pytest.fixture(scope="module")
def migration():
    path = REPO / "alembic" / "versions" / f"{REVISION}_style_tags.py"
    spec = importlib.util.spec_from_file_location("style_tags_migration_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def performance_type():
    """d0e1f2a3b4c5: the later vocabulary migration (four performance_type tags, one definition)."""
    path = REPO / "alembic" / "versions" / "d0e1f2a3b4c5_performance_type_tags.py"
    spec = importlib.util.spec_from_file_location("performance_type_migration_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_at_head(migration, performance_type) -> list[tuple[str, str, str, tuple[tuple[str, str], ...]]]:
    """a7b8c9d0e1f2's seed with every later vocabulary migration applied, in its shape."""
    out = []
    changes = {name: new for name, _old, new in performance_type.DEFINITION_CHANGES}
    for entity, field, kind, tags in migration.SEED:
        if (entity, field) == (performance_type.ENTITY, performance_type.FIELD):
            tags = tuple((name, changes.get(name, definition)) for name, definition in tags) + performance_type.TAGS
        out.append((entity, field, kind, tags))
    return out


def _seed_from_module() -> list[tuple[str, str, str, tuple[tuple[str, str], ...]]]:
    """The application's seed in the migration's shape: one entry per field, per scope."""
    out = []
    for style_field in SEED_FIELDS:
        scopes = {service.SCOPES[entity] for entity in style_field.entities}
        assert len(scopes) == 1, f"{style_field.name} spans vocabulary scopes {scopes}"
        out.append(
            (
                scopes.pop(),
                style_field.name,
                style_field.kind.value,
                tuple((tag.name, tag.definition) for tag in style_field.tags),
            )
        )
    return out


# --- the seed ---------------------------------------------------------------------------------------


def test_migration_seed_with_later_vocabulary_migrations_is_exactly_the_vocabulary_module(migration, performance_type):
    """Fails when `vocabulary.py` gains, loses, renames, reorders or redefines a tag or a
    field: the database still holds the old vocabulary until a new migration changes it.
    Order matters for a scale, where it is the stored position. The later migrations so far:
    d0e1f2a3b4c5 (performance_type)."""
    assert _seed_at_head(migration, performance_type) == _seed_from_module()


def test_the_performance_type_migration_only_appends_list_tags_and_rewrites_definitions(migration, performance_type):
    seeded = {
        name: definition for e, f, _k, tags in migration.SEED for name, definition in tags if f == "performance_type"
    }
    assert ("edition", "performance_type", "tags") in {(e, f, k) for e, f, k, _t in migration.SEED}
    assert not set(seeded) & {name for name, _d in performance_type.TAGS}
    for name, old, new in performance_type.DEFINITION_CHANGES:
        assert seeded[name] == old and new != old
    for name, _definition in performance_type.TAGS:
        assert service.storable_name(name), name
        assert re.fullmatch(service._NAME_SHAPE.pattern, name)
        assert performance_type.match_key(name) == match_key(name)
    # Same deterministic ids a7b8c9d0e1f2 would give them.
    assert performance_type.SEED_NAMESPACE == migration.SEED_NAMESPACE
    assert performance_type.tag_id("Multicast") == migration.uuid.uuid5(
        migration.SEED_NAMESPACE, "edition|performance_type|multicast"
    )


def test_seed_counts(migration):
    tags = migration.seed_tag_rows()
    assert len(migration.SEED) == 23
    assert len(tags) == 151
    assert {scope: sum(1 for row in tags if row["entity"] == scope) for scope in migration.ENTITIES} == {
        "book": 108,
        "narrator": 34,
        "edition": 9,
    }
    assert len({row["id"] for row in tags}) == 151
    assert migration.seed_field_rows() == [
        {"entity": entity, "field": field, "kind": kind} for entity, field, kind, _tags in migration.SEED
    ]


def test_seed_rows_are_approved_and_positioned_like_the_vocabulary(migration, performance_type):
    rows = {(row["entity"], row["field"], row["name"]): row for row in migration.seed_tag_rows()}
    changes = {name: new for name, _old, new in performance_type.DEFINITION_CHANGES}
    for name, definition in performance_type.TAGS:
        rows[("edition", "performance_type", name)] = {
            "scale_position": None,
            "status": "approved",
            "decided_by": "seed",
            "definition": definition,
            "kind": "tags",
        }
    for entity in Entity:
        scope = service.SCOPES[entity]
        for style_field in SEED_VOCABULARY.fields_for(entity):
            for tag in style_field.tags:
                row = dict(rows[(scope, style_field.name, tag.name)])
                row["definition"] = changes.get(tag.name, row["definition"])
                assert row["scale_position"] == style_field.position(tag.name)
                assert row["status"] == "approved"
                assert row["decided_by"] == "seed"
                assert row["definition"] == tag.definition
                assert row["kind"] == style_field.kind.value


def test_seed_ids_do_not_depend_on_when_the_migration_runs(migration):
    assert [row["id"] for row in migration.seed_tag_rows()] == [row["id"] for row in migration.seed_tag_rows()]


def test_migration_match_key_is_the_validators_for_every_seed_name(migration):
    """The database CHECK recomputes the key as lower(replace(name, '-', ' ')); the validator
    also spells out digits, which a stored name can never contain."""
    for _entity, _field, _kind, tags in migration.SEED:
        for name, _definition in tags:
            assert migration.match_key(name) == match_key(name) == name.lower().replace("-", " ")


def test_every_seed_name_passes_the_shape_the_database_checks(migration):
    sql = migration.CHECKS["style_vocabulary"]["ck_style_vocabulary_name_shape"]
    pattern = re.search(r"name ~ '([^']+)'", sql).group(1)
    assert pattern == service._NAME_SHAPE.pattern
    assert f"char_length(name) <= {service._NAME_MAX}" in sql
    for row in migration.seed_tag_rows():
        assert re.fullmatch(pattern, row["name"]), row["name"]
        assert service.storable_name(row["name"]), row["name"]
        assert not shape_violations(row["name"])


@pytest.mark.parametrize(
    "name",
    [
        "3rd person limited, five rotating POVs — each chapter anchored to one of five distinct protagonists",
        "none (or unintentional)",
        "Dark, Gritty",
        "One Two Three Four",
        "Fast--Paced",
        "Slow-Burn-Ish Pace",
        " Dark",
        "Dark ",
        "Dark  Humor",
        "",
        "5 Rotating POVs",
        "Dark\nGrim",
        "Supercalifragilisticexpialidocious Antidisestablishmentarian",
    ],
)
def test_the_name_shape_refuses_free_text(name):
    assert not (service._NAME_SHAPE.fullmatch(name) and len(name) <= service._NAME_MAX)
    assert not service.storable_name(name)


@pytest.mark.parametrize("name", ["darker than baseline", "Somewhat Dark", "dark humor"])
def test_what_the_database_shape_cannot_see_the_service_still_refuses(name):
    """The CHECK knows letters, hyphens, spaces and length. It does not know a comparison
    word or Title Case: three short words pass it. Those are the service's to refuse, and
    the migration docstring says so."""
    assert service._NAME_SHAPE.fullmatch(name)
    assert not service.storable_name(name)


# --- the constraints --------------------------------------------------------------------------------


def _model_checks() -> dict[str, dict[str, str]]:
    return {
        name: {
            c.name: str(c.sqltext)
            for c in models.Base.metadata.tables[name].constraints
            if isinstance(c, CheckConstraint)
        }
        for name in STYLE_TABLES
    }


def test_models_and_migration_declare_the_same_check_constraints(migration):
    """Name for name and character for character, on all eight tables."""
    assert _model_checks() == migration.CHECKS
    assert set(migration.CHECKS) == set(STYLE_TABLES)


def test_models_and_migration_agree_on_every_allowed_value(migration):
    assert models.STYLE_SCOPES == migration.ENTITIES == tuple(dict.fromkeys(service.SCOPES.values()))
    assert models.STYLE_KINDS == migration.KINDS == tuple(kind.value for kind in FieldKind)
    assert models.STYLE_STATUSES == migration.STATUSES == tuple(status.value for status in TagStatus)
    assert models.STYLE_PROVENANCES == migration.PROVENANCES == (merge.EVIDENCE, merge.MEMORY)
    assert models.STYLE_DECIDERS == migration.DECIDERS
    assert models.STYLE_OUTCOMES == migration.OUTCOMES == (service.TAGGED, service.NOT_ENOUGH_EVIDENCE)
    assert (
        models.STYLE_MEMORY_GATES
        == migration.MEMORY_GATES
        == (service.GATE_PASSED, service.GATE_FAILED, service.GATE_NOT_ASKED)
    )


def test_evidence_only_checks_cover_exactly_the_fields_memory_may_not_fill(migration):
    """`MEMORY_EXCLUDED_FIELDS` is the application's rule; the two CHECKs are the database's."""
    declared = {}
    for table, entity in (("narrator_style_tags", Entity.NARRATOR), ("edition_style_tags", Entity.EDITION)):
        sql = migration.CHECKS[table][f"ck_{table}_evidence_only"]
        declared[entity] = frozenset(re.findall(r"field = '([a-z_]+)'", sql))
        assert "provenance = 'memory'" in sql
    assert declared == MEMORY_EXCLUDED_FIELDS
    assert not any(
        "evidence_only" in name
        for table in ("work_style_tags", "author_scouted_style_tags")
        for name in migration.CHECKS[table]
    )


@pytest.mark.parametrize(
    ("table", "scope"),
    [(t, "narrator" if "narrator" in t else "edition" if "edition" in t else "book") for t in LINK_MODELS],
)
def test_link_table_pins_its_entity_and_cannot_hold_text(migration, table, scope):
    model = LINK_MODELS[table]
    ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))

    assert f"CONSTRAINT ck_{table}_entity CHECK (entity = '{scope}')" in ddl
    assert (
        f"CONSTRAINT fk_{table}_vocabulary FOREIGN KEY(vocabulary_id, entity, field, kind) "
        "REFERENCES style_vocabulary (id, entity, field, kind)"
    ) in ddl
    owner = next(c.name for c in model.__table__.columns if c.name.endswith("_id") and c.name != "vocabulary_id")
    scouted = table != "author_style_tags"
    expected = {owner, "vocabulary_id", "entity", "field", "kind"} | (
        {"provenance", "scouted_at"} if scouted else {"computed_at"}
    )
    # No column a style value could be typed into: the tag is the vocabulary row.
    assert {c.name for c in model.__table__.columns} == expected
    assert [c.name for c in model.__table__.primary_key.columns] == [owner, "vocabulary_id"]
    assert all(not c.nullable for c in model.__table__.columns)
    assert ("provenance" in migration.CHECKS[table].get(f"ck_{table}_provenance", "")) is scouted

    scale_index = next(i for i in model.__table__.indexes if i.name == f"uq_{table}_scale")
    index_sql = str(CreateIndex(scale_index).compile(dialect=postgresql.dialect()))
    assert index_sql == f"CREATE UNIQUE INDEX uq_{table}_scale ON {table} ({owner}, field) WHERE kind = 'scale'"
    assert (table, owner) == next((t, o) for t, o, _owner_table, _scouted in migration.LINK_TABLES if t == table)


def test_vocabulary_ddl_carries_the_structural_constraints():
    ddl = str(CreateTable(models.StyleVocabularyTag.__table__).compile(dialect=postgresql.dialect()))

    assert "CONSTRAINT uq_style_vocabulary_entity_field_match_key UNIQUE (entity, field, match_key)" in ddl
    assert "CONSTRAINT uq_style_vocabulary_id_entity_field_kind UNIQUE (id, entity, field, kind)" in ddl
    assert (
        "CONSTRAINT fk_style_vocabulary_field FOREIGN KEY(entity, field, kind) "
        "REFERENCES style_fields (entity, field, kind)"
    ) in ddl
    assert (
        "CONSTRAINT fk_style_vocabulary_alias FOREIGN KEY(alias_to, entity, field, kind) "
        "REFERENCES style_vocabulary (id, entity, field, kind)"
    ) in ddl
    assert "embedding VECTOR(1536)" in ddl
    # Same type and size as the legacy styles.embedding it replaced (Vector(1536); ADR-087
    # archived that table and removed its model).
    assert models.StyleVocabularyTag.__table__.c.embedding.type.dim == 1536


def test_scout_record_belongs_to_exactly_one_entity(migration):
    table = models.StyleScoutRecord.__table__
    assert migration.CHECKS["style_scout_records"]["ck_style_scout_records_one_owner"] == (
        "num_nonnulls(work_id, author_id, narrator_id, edition_id) = 1"
    )
    owners = [owner for owner, _table in migration.SCOUT_OWNERS]
    assert owners == [target[1] for target in service._TARGETS.values()]
    uniques = {c.name for c in table.constraints if c.__class__.__name__ == "UniqueConstraint"}
    assert uniques == {f"uq_style_scout_records_{owner}" for owner in owners}


def test_existing_style_tables_are_not_in_the_migration(migration):
    """Additive: the legacy tables keep serving until the cut-over."""
    source = (REPO / "alembic" / "versions" / f"{REVISION}_style_tags.py").read_text(encoding="utf-8")
    body = source.split("def upgrade()", 1)[1]
    for legacy in ('"styles"', '"author_styles"', '"work_styles"', '"narrator_styles"', "add_column", "alter_column"):
        assert legacy not in body
    assert "agentic_librarian" not in source.split('"""', 2)[2]


def test_migration_is_on_the_single_line_of_history_on_top_of_the_format_checks(migration):
    """It was the head until the prompt-versions migration (test_style_prompt_versions_migration.py
    pins the head now); it must stay an ancestor of whatever the one head is."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)

    heads = script.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in script.iterate_revisions(heads[0], "base")}
    assert migration.revision == REVISION
    assert migration.down_revision == DOWN_REVISION
