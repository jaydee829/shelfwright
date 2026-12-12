"""style_tags — the style vocabulary as rows, and tagged links for works, authors, narrators
and audiobook editions (GH #72, #82, #178; ADR-076).

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-12 00:00:00.000000

NON-DESTRUCTIVE and ADDITIVE. Eight tables are created and two of them are seeded. No
existing table is altered and no existing row is read, updated or deleted: `styles`,
`author_styles`, `work_styles` and `narrator_styles` are untouched and the application
keeps reading and writing them exactly as before. Nothing in the application reads or
writes the new tables yet; `style_vocab/service.py` is their only writer and it has no
caller until the enrichment PR.

Tables:

* `style_fields`          which fields exist for which entity scope, and their kind. Seeded.
* `style_vocabulary`      one row per tag. Seeded with the 151 approved tags.
* `work_style_tags`       a work's tags.
* `author_scouted_style_tags`  an author's directly scouted, career-wide profile (the prior).
* `author_style_tags`     an author's blended profile: derived, recomputed, never scouted.
* `narrator_style_tags`   a narrator's tags.
* `edition_style_tags`    an audiobook edition's tags (how one recording was made).
* `style_scout_records`   one row per scouted entity: the evidence behind its tags.

What the database enforces, with no help from application code:

* A tag's name is one to three words of letters, each with at most one hyphen, 48
  characters at most (`ck_style_vocabulary_name_shape`). A sentence cannot be a tag.
* `match_key` is the name lower-cased with hyphens as spaces
  (`ck_style_vocabulary_match_key`), and (entity, field, match_key) is unique: two
  spellings of one tag cannot both exist. This supersedes the unique constraint GH #178
  asked for on the old `styles` table.
* A vocabulary row's (entity, field, kind) must be a `style_fields` row: no invented field,
  no narrator field on a book, no field that is a scale for one tag and a list for another.
* A scale tag has a position, unique within its field; a list tag has none; a scale tag is
  never `proposed`.
* `alias_to` is set only on a `rejected` row and points at a row of the same entity and
  field (composite foreign key), never at itself.
* A link row carries its tag's (entity, field, kind) and a composite foreign key to the
  vocabulary row, so those three values are always the tag's own. Each link table also
  pins `entity` with a CHECK, so a narrator tag cannot be linked to a work. There is no
  text column for a style value on any link table: a link can only point at a vocabulary
  row.
* `provenance` is NOT NULL and one of `evidence`, `memory`.
* At most one scale tag per owner per field (partial unique index on (owner, field) WHERE
  kind = 'scale').
* A narrator's `consistency` and an edition's `production_quality` can never have
  provenance `memory`.
* A scout record belongs to exactly one work, author, narrator or edition, and each of
  those has at most one.

What only `style_vocab/service.py` enforces: the per-field maximum for list fields; that
an edition with tags is an audiobook; that a link points at a tag that is `approved` or
`proposed` (a `rejected` tag is resolved through its alias or dropped); that an alias
target is `approved`; Title Case; and replacing an entity's tags as a whole on a re-scout.

The seed is written out here, not imported: a migration describes the schema and its
reference data at one point in history and must not change when application code does.
test/unit/test_style_tags_migration.py fails when `style_vocab/vocabulary.py` moves away
from it, which is the prompt to write the next migration.

Rule 11 note: no existing model gains or loses a column, so no operator tool that runs
against the pre-migration schema is affected. The new tables hold foreign keys to `works`,
`authors`, `narrators` and `editions` with no ON DELETE action, like every other foreign
key in this schema: a tool that deletes one of those rows (works merge, contributor dedup,
format cleanup's edition merge) must handle the tag tables before any tag is written. None
is written in this PR; the build plan makes it a gate of the enrichment PR.

Downgrade drops the eight tables. Once the enrichment PR has written tags, that discards
scouted data that cost money to produce: take a backup first. Dropping a table that holds a
foreign key also locks the table it points at (works, authors, narrators, editions) for a
moment, bounded by the same five-second lock timeout.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: str | None = "f6a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENTITIES: tuple[str, ...] = ("book", "narrator", "edition")
KINDS: tuple[str, ...] = ("scale", "tags")
STATUSES: tuple[str, ...] = ("approved", "proposed", "rejected")
PROVENANCES: tuple[str, ...] = ("evidence", "memory")
DECIDERS: tuple[str, ...] = ("seed", "discriminator", "owner")
OUTCOMES: tuple[str, ...] = ("tagged", "not_enough_evidence")
MEMORY_GATES: tuple[str, ...] = ("passed", "failed", "not_asked")

# Deterministic ids for the seeded tags, so every database (prod, CI, a developer's) gives
# one tag the same id and dumps can be compared.
SEED_NAMESPACE = uuid.UUID("5f0c1f0e-7b1d-4a57-9f6b-2d1c3e4a5b6c")


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


# Every CHECK constraint this migration creates: {table: {constraint name: SQL}}. The ORM
# models declare the same names and text (db/models.py imports nothing from here; a unit
# test compares the two, because Alembic's autogenerate does not compare CHECK constraints).
CHECKS: dict[str, dict[str, str]] = {
    "style_fields": {
        "ck_style_fields_entity": _in("entity", ENTITIES),
        "ck_style_fields_kind": _in("kind", KINDS),
        "ck_style_fields_field_shape": "field ~ '^[a-z]+(_[a-z]+)*$'",
    },
    "style_vocabulary": {
        "ck_style_vocabulary_status": _in("status", STATUSES),
        "ck_style_vocabulary_name_shape": (
            "name ~ '^[A-Za-z]+(-[A-Za-z]+)?( [A-Za-z]+(-[A-Za-z]+)?){0,2}$' AND char_length(name) <= 48"
        ),
        "ck_style_vocabulary_match_key": "match_key = lower(replace(name, '-', ' '))",
        "ck_style_vocabulary_scale_position": (
            "(kind = 'scale') = (scale_position IS NOT NULL) AND (scale_position IS NULL OR scale_position >= 0)"
        ),
        "ck_style_vocabulary_scale_not_proposed": "NOT (kind = 'scale' AND status = 'proposed')",
        "ck_style_vocabulary_alias": "alias_to IS NULL OR (status = 'rejected' AND alias_to <> id)",
        "ck_style_vocabulary_decided_by": "decided_by IS NULL OR " + _in("decided_by", DECIDERS),
    },
    "work_style_tags": {
        "ck_work_style_tags_entity": "entity = 'book'",
        "ck_work_style_tags_provenance": _in("provenance", PROVENANCES),
    },
    "author_scouted_style_tags": {
        "ck_author_scouted_style_tags_entity": "entity = 'book'",
        "ck_author_scouted_style_tags_provenance": _in("provenance", PROVENANCES),
    },
    "author_style_tags": {
        "ck_author_style_tags_entity": "entity = 'book'",
    },
    "narrator_style_tags": {
        "ck_narrator_style_tags_entity": "entity = 'narrator'",
        "ck_narrator_style_tags_provenance": _in("provenance", PROVENANCES),
        "ck_narrator_style_tags_evidence_only": "NOT (field = 'consistency' AND provenance = 'memory')",
    },
    "edition_style_tags": {
        "ck_edition_style_tags_entity": "entity = 'edition'",
        "ck_edition_style_tags_provenance": _in("provenance", PROVENANCES),
        "ck_edition_style_tags_evidence_only": "NOT (field = 'production_quality' AND provenance = 'memory')",
    },
    "style_scout_records": {
        "ck_style_scout_records_one_owner": "num_nonnulls(work_id, author_id, narrator_id, edition_id) = 1",
        "ck_style_scout_records_outcome": _in("outcome", OUTCOMES),
        "ck_style_scout_records_outcome_reason": "(outcome = 'tagged') = (outcome_reason IS NULL)",
        "ck_style_scout_records_memory_gate": _in("memory_gate", MEMORY_GATES),
        "ck_style_scout_records_counts": (
            "research_attempts >= 0 AND source_count >= 0 AND evidence_fields >= 0 "
            "AND memory_fields >= 0 AND empty_fields >= 0 AND attempts >= 1"
        ),
    },
}

# (table, owner column, owner table, has provenance and scouted_at). The blended author
# profile is derived, so it has neither: it records when it was computed.
LINK_TABLES: tuple[tuple[str, str, str, bool], ...] = (
    ("work_style_tags", "work_id", "works", True),
    ("author_scouted_style_tags", "author_id", "authors", True),
    ("author_style_tags", "author_id", "authors", False),
    ("narrator_style_tags", "narrator_id", "narrators", True),
    ("edition_style_tags", "edition_id", "editions", True),
)

SCOUT_OWNERS: tuple[tuple[str, str], ...] = (
    ("work_id", "works"),
    ("author_id", "authors"),
    ("narrator_id", "narrators"),
    ("edition_id", "editions"),
)

# (entity scope, field, kind, ((tag, definition), ...)). A scale's tags run low to high and
# the order is the stored scale position. `book` is shared by works and authors.
SEED: tuple[tuple[str, str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "book",
        "pacing",
        "scale",
        (
            ("Slow-Burn", "Events build gradually over long stretches."),
            ("Measured", "Steady and unhurried, without rush."),
            ("Brisk", "Moves quickly with little lingering."),
            ("Fast-Paced", "Constant forward drive and rapid scene turnover."),
        ),
    ),
    (
        "book",
        "prose_density",
        "scale",
        (
            ("Spare", "Few words and the barest detail."),
            ("Lean", "Economical and clear."),
            ("Balanced", "Neither stripped nor heavy."),
            ("Dense", "Packed sentences that ask for slow reading."),
            ("Ornate", "Elaborate, decorated sentences."),
        ),
    ),
    (
        "book",
        "thematic_depth",
        "scale",
        (
            ("Light", "Written to entertain."),
            ("Moderate", "Themes are present but secondary to the story."),
            ("Weighty", "Serious themes sit at the centre."),
            ("Philosophical", "Ideas and argument drive the book."),
        ),
    ),
    (
        "book",
        "interiority",
        "scale",
        (
            ("Plot-Focused", "External action with little inner life shown."),
            ("Balanced Interiority", "Action and thought share the page."),
            ("Introspective", "Frequent access to the characters' thoughts."),
            ("Deeply Interior", "The narrative lives inside a mind."),
        ),
    ),
    (
        "book",
        "humor",
        "scale",
        (
            ("Serious", "No intended humor."),
            ("Occasional Humor", "Light moments in a serious book."),
            ("Humorous", "Humor is a steady presence."),
            ("Comedic", "Written to be funny throughout."),
        ),
    ),
    (
        "book",
        "emotional_distance",
        "scale",
        (
            ("Clinical", "Cold and observational."),
            ("Detached", "Emotion is held at arm's length."),
            ("Restrained", "Feeling is present but understated."),
            ("Warm", "Affectionate toward its characters."),
            ("Intimate", "Very close emotional access."),
        ),
    ),
    (
        "book",
        "lexicon",
        "scale",
        (
            ("Plain", "Simple, common words."),
            ("Everyday", "Contemporary conversational vocabulary."),
            ("Elevated", "Literary, refined word choice."),
            ("Erudite", "Learned or rare vocabulary that may need a dictionary."),
        ),
    ),
    (
        "book",
        "world_building",
        "scale",
        (
            ("Minimal", "The setting is barely sketched."),
            ("Light-Touch", "Enough setting to ground the story."),
            ("Immersive", "A richly realised setting."),
            ("Expansive", "Extensive histories, systems and cultures."),
        ),
    ),
    (
        "book",
        "humor_style",
        "tags",
        (
            ("Dry", "Understated and deadpan."),
            ("Witty", "Clever wordplay."),
            ("Satirical", "Mocks in order to criticise."),
            ("Slapstick", "Physical and farcical."),
            ("Dark Humor", "Jokes about grim subjects."),
            ("Snarky", "Sarcastic narration or banter."),
            ("Absurdist", "Comedy from the illogical."),
            ("Whimsical", "Gentle, fanciful, playful comedy."),
        ),
    ),
    (
        "book",
        "perspective",
        "tags",
        (
            ("First-Person", "Told as I."),
            ("Second-Person", "Told as you."),
            ("Third-Person Limited", "Third person, confined to one character's view at a time."),
            ("Third-Person Omniscient", "An all-knowing narrator."),
            ("Single POV", "One viewpoint character throughout."),
            ("Dual POV", "Two alternating viewpoint characters."),
            ("Rotating POVs", "Three or more viewpoint characters in turn."),
            ("Ensemble Cast", "Many viewpoints with no single lead."),
            ("Unreliable Narrator", "The narrator's account cannot be fully trusted."),
            ("Present Tense", "Narrated in the present tense."),
        ),
    ),
    (
        "book",
        "narrative_structure",
        "tags",
        (
            ("Linear", "Events in chronological order."),
            ("Nonlinear Timeline", "Events told out of order."),
            ("Dual Timeline", "Two time periods alternate."),
            ("Frame Story", "A story told inside another."),
            ("Epistolary", "Told through letters, diaries or similar."),
            ("Mixed Media", "Includes documents, transcripts, articles or lists."),
            ("Interludes", "Short breaks from the main thread."),
            ("Short Chapters", "Many brief chapters."),
            ("Episodic", "Self-contained episodes in sequence."),
            ("Braided Storylines", "Separate plot lines that converge."),
            ("Story Collection", "Separate stories in one volume."),
            ("Stream of Consciousness", "An unfiltered flow of thought."),
        ),
    ),
    (
        "book",
        "tone",
        "tags",
        (
            ("Dark", "Dwells on grim or disturbing material."),
            ("Grim", "Harsh and unsparing."),
            ("Atmospheric", "A strong sense of place and mood."),
            ("Brooding", "Darkly thoughtful."),
            ("Melancholic", "Sadly reflective."),
            ("Elegiac", "Mournful about loss."),
            ("Suspenseful", "Sustained tension about what comes next."),
            ("Foreboding", "A steady sense of coming harm."),
            ("Gritty", "Rough, unglamorous realism."),
            ("Cynical", "Distrustful of motives."),
            ("Irreverent", "Mocks what others hold sacred."),
            ("Playful", "Light and teasing."),
            ("Hopeful", "Expects good outcomes."),
            ("Heroic", "Celebrates courage."),
            ("Nostalgic", "Fond of a past time."),
            ("Earnest", "Sincere, without irony."),
            ("Emotionally Intense", "High emotional pressure."),
        ),
    ),
    (
        "book",
        "style",
        "tags",
        (
            ("Lyrical", "Musical, graceful sentences."),
            ("Flowery Prose", "Showy, decorative phrasing."),
            ("Transparent Prose", "Language that does not draw attention to itself."),
            ("Utilitarian Grammar", "Functional sentences that serve the plot."),
            ("Detailed Imagery", "Rich sensory description."),
            ("Cinematic", "Reads like scenes on a screen."),
            ("Minimalist", "Very few words, with much left unsaid."),
            ("Conversational", "Sounds like natural speech."),
            ("Journalistic", "Plain and factual, like reporting."),
            ("Scholarly", "Academic in manner."),
            ("Aphoristic", "Brief, quotable statements."),
            ("Figurative", "Heavy use of metaphor and simile."),
            ("Rhythmic", "A strong cadence."),
            ("Punchy", "Short, forceful sentences."),
            ("Discursive", "Wanders through tangents."),
            ("Fragmentary", "Built from incomplete pieces."),
            ("Experimental", "Breaks conventional form."),
            ("Formal", "Follows conventional, official standards."),
        ),
    ),
    (
        "book",
        "dialogue_style",
        "tags",
        (
            ("Naturalistic", "Sounds like real people talking."),
            ("Witty Banter", "Quick, clever exchanges."),
            ("Dialogue-Heavy", "Much of the book is conversation."),
            ("Sparse Dialogue", "Little conversation; narration carries the book."),
            ("Terse", "Short, clipped exchanges."),
            ("Formal Dialogue", "Characters speak in a formal register."),
            ("Stylized Dialogue", "Deliberately heightened or theatrical speech."),
            ("Distinct Character Voices", "Each character speaks recognisably."),
            ("Subtext-Heavy", "Meaning sits under what is said."),
        ),
    ),
    (
        "narrator",
        "pacing",
        "scale",
        (
            ("Slow-Paced", "Deliberately slow."),
            ("Measured", "Even and unhurried."),
            ("Brisk", "Quick and energetic."),
            ("Rapid-Fire", "Very fast."),
        ),
    ),
    (
        "narrator",
        "voice_differentiation",
        "scale",
        (
            ("Unvoiced Reading", "One voice for everything."),
            ("Partially Voiced", "Main characters are distinct; the rest sound alike."),
            ("Fully Voiced", "Every character has a distinct voice."),
            ("Diverse Voices", "A very wide cast of clearly different voices."),
        ),
    ),
    (
        "narrator",
        "gender_range",
        "scale",
        (
            ("Own-Gender Focus", "Characters of other genders are lightly differentiated."),
            ("Cross-Gender Voices", "Characters of other genders are performed distinctly."),
        ),
    ),
    (
        "narrator",
        "consistency",
        "scale",
        (
            ("Uneven", "Voices or tone drift within a book."),
            ("Steady", "Voices and tone hold across a book."),
            ("Unwavering", "Voices and tone hold across a long series."),
        ),
    ),
    (
        "narrator",
        "accent_dialect",
        "tags",
        (
            ("Neutral Accent", "No marked regional accent."),
            ("Native Accent", "Reads in a marked accent of their own."),
            ("Multiple Accents", "Performs several accents."),
            ("Character Dialects", "Gives characters regional dialects."),
            ("Multilingual", "Performs in more than one language."),
        ),
    ),
    (
        "narrator",
        "pitch_tone",
        "tags",
        (
            ("Deep Voice", "A low register."),
            ("Mid-Range Voice", "A middle register."),
            ("Light Voice", "A high or light register."),
            ("Warm Timbre", "Soft and rounded."),
            ("Gravelly", "Rough-textured."),
            ("Smooth", "Silky and even."),
            ("Crisp", "Sharp articulation."),
            ("Resonant", "Full and booming."),
        ),
    ),
    (
        "narrator",
        "emotional_range",
        "tags",
        (
            ("Understated", "Low-key."),
            ("Deadpan", "Flat, for comic effect."),
            ("Expressive", "Emotion is clearly voiced."),
            ("Theatrical", "Large and dramatic."),
            ("Intimate", "Close and confiding."),
            ("Conversational", "Like talking to a friend."),
            ("Authoritative", "Confident and commanding."),
            ("Energetic", "Lively, with high energy."),
        ),
    ),
    (
        "edition",
        "production_quality",
        "scale",
        (
            ("Rough Audio", "Noticeable noise, edits or level changes."),
            ("Clean Audio", "No distracting technical faults."),
            ("Studio Polish", "High-end recording and mastering."),
        ),
    ),
    (
        "edition",
        "performance_type",
        "tags",
        (
            ("Solo Narration", "One narrator for the whole book."),
            ("Dual Narration", "Narrators split sections by viewpoint."),
            ("Duet Narration", "Each narrator voices their own character throughout."),
            ("Full Cast", "A voice actor for each character."),
            ("Read by Author", "The author narrates."),
            ("Sound Design", "Music or sound effects."),
        ),
    ),
)


def match_key(name: str) -> str:
    """The comparison key the database checks: lower case, hyphens as spaces."""
    return name.lower().replace("-", " ")


def seed_field_rows() -> list[dict]:
    return [{"entity": entity, "field": field, "kind": kind} for entity, field, kind, _tags in SEED]


def seed_tag_rows(now: datetime | None = None) -> list[dict]:
    """The seeded vocabulary as insertable rows: every tag approved, decided by `seed`."""
    now = now or datetime.now(UTC)
    rows = []
    for entity, field, kind, tags in SEED:
        for index, (name, definition) in enumerate(tags):
            key = match_key(name)
            rows.append(
                {
                    "id": uuid.uuid5(SEED_NAMESPACE, f"{entity}|{field}|{key}"),
                    "entity": entity,
                    "field": field,
                    "kind": kind,
                    "name": name,
                    "match_key": key,
                    "definition": definition,
                    "scale_position": index if kind == "scale" else None,
                    "status": "approved",
                    "decided_by": "seed",
                    "decided_at": now,
                    "reason": "seed vocabulary",
                    "created_at": now,
                }
            )
    return rows


_FIELDS_TABLE = sa.table(
    "style_fields",
    sa.column("entity", sa.String),
    sa.column("field", sa.String),
    sa.column("kind", sa.String),
)

_VOCABULARY_TABLE = sa.table(
    "style_vocabulary",
    sa.column("id", postgresql.UUID(as_uuid=True)),
    sa.column("entity", sa.String),
    sa.column("field", sa.String),
    sa.column("kind", sa.String),
    sa.column("name", sa.String),
    sa.column("match_key", sa.String),
    sa.column("definition", sa.Text),
    sa.column("scale_position", sa.SmallInteger),
    sa.column("status", sa.String),
    sa.column("decided_by", sa.String),
    sa.column("decided_at", sa.DateTime(timezone=True)),
    sa.column("reason", sa.Text),
    sa.column("created_at", sa.DateTime(timezone=True)),
)


def insert_seed(bind: sa.Connection) -> None:
    """Insert the seeded fields and tags. Also called by the test suite's per-test reset,
    so a truncated test database is put back to exactly what this migration leaves."""
    bind.execute(sa.insert(_FIELDS_TABLE), seed_field_rows())
    bind.execute(sa.insert(_VOCABULARY_TABLE), seed_tag_rows())


def _checks(table: str) -> list[sa.CheckConstraint]:
    return [sa.CheckConstraint(sql, name=name) for name, sql in CHECKS[table].items()]


def _create_link_table(table: str, owner: str, owner_table: str, scouted: bool) -> None:
    columns = [
        sa.Column(owner, postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vocabulary_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
    ]
    if scouted:
        columns += [
            sa.Column("provenance", sa.String(), nullable=False),
            sa.Column("scouted_at", sa.DateTime(timezone=True), nullable=False),
        ]
    else:
        columns.append(sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False))
    op.create_table(
        table,
        *columns,
        sa.PrimaryKeyConstraint(owner, "vocabulary_id"),
        sa.ForeignKeyConstraint([owner], [f"{owner_table}.id"], name=f"fk_{table}_{owner}"),
        sa.ForeignKeyConstraint(
            ["vocabulary_id", "entity", "field", "kind"],
            ["style_vocabulary.id", "style_vocabulary.entity", "style_vocabulary.field", "style_vocabulary.kind"],
            name=f"fk_{table}_vocabulary",
        ),
        *_checks(table),
    )
    op.create_index(f"ix_{table}_vocabulary_id", table, ["vocabulary_id"])
    op.create_index(
        f"uq_{table}_scale", table, [owner, "field"], unique=True, postgresql_where=sa.text("kind = 'scale'")
    )


def upgrade() -> None:
    # Creating a foreign key takes a brief SHARE ROW EXCLUSIVE lock on the referenced table
    # (works, authors, narrators, editions) while the previous release is still serving. If
    # a long transaction holds one, fail fast (the migration is one transaction and rolls
    # back) rather than queue every request behind us; the operator runs it again.
    op.execute("SET LOCAL lock_timeout = '5s'")

    op.create_table(
        "style_fields",
        sa.Column("entity", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("entity", "field"),
        sa.UniqueConstraint("entity", "field", "kind", name="uq_style_fields_entity_field_kind"),
        *_checks("style_fields"),
    )

    op.create_table(
        "style_vocabulary",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("match_key", sa.String(), nullable=False),
        sa.Column("definition", sa.Text(), nullable=True),
        sa.Column("scale_position", sa.SmallInteger(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("alias_to", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_by", sa.String(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entity", "field", "match_key", name="uq_style_vocabulary_entity_field_match_key"),
        sa.UniqueConstraint("id", "entity", "field", "kind", name="uq_style_vocabulary_id_entity_field_kind"),
        sa.ForeignKeyConstraint(
            ["entity", "field", "kind"],
            ["style_fields.entity", "style_fields.field", "style_fields.kind"],
            name="fk_style_vocabulary_field",
        ),
        sa.ForeignKeyConstraint(
            ["alias_to", "entity", "field", "kind"],
            ["style_vocabulary.id", "style_vocabulary.entity", "style_vocabulary.field", "style_vocabulary.kind"],
            name="fk_style_vocabulary_alias",
        ),
        *_checks("style_vocabulary"),
    )
    op.create_index(
        "uq_style_vocabulary_scale_position",
        "style_vocabulary",
        ["entity", "field", "scale_position"],
        unique=True,
        postgresql_where=sa.text("scale_position IS NOT NULL"),
    )

    for table, owner, owner_table, scouted in LINK_TABLES:
        _create_link_table(table, owner, owner_table, scouted)

    op.create_table(
        "style_scout_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        *[sa.Column(owner, postgresql.UUID(as_uuid=True), nullable=True) for owner, _table in SCOUT_OWNERS],
        sa.Column("scouted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("outcome_reason", sa.Text(), nullable=True),
        sa.Column("search_fired", sa.Boolean(), nullable=True),
        sa.Column("search_queries", postgresql.JSONB(), nullable=True),
        sa.Column("research_attempts", sa.SmallInteger(), nullable=False),
        sa.Column("source_count", sa.Integer(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("memory_gate", sa.String(), nullable=False),
        sa.Column("memory_gate_reason", sa.Text(), nullable=True),
        sa.Column("evidence_fields", sa.SmallInteger(), nullable=False),
        sa.Column("memory_fields", sa.SmallInteger(), nullable=False),
        sa.Column("empty_fields", sa.SmallInteger(), nullable=False),
        sa.Column("thin", sa.Boolean(), nullable=False),
        sa.Column("research_note", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        *[
            sa.ForeignKeyConstraint([owner], [f"{table}.id"], name=f"fk_style_scout_records_{owner}")
            for owner, table in SCOUT_OWNERS
        ],
        *[sa.UniqueConstraint(owner, name=f"uq_style_scout_records_{owner}") for owner, _table in SCOUT_OWNERS],
        *_checks("style_scout_records"),
    )

    insert_seed(op.get_bind())


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table("style_scout_records")
    for table, _owner, _owner_table, _scouted in reversed(LINK_TABLES):
        op.drop_index(f"uq_{table}_scale", table_name=table)
        op.drop_index(f"ix_{table}_vocabulary_id", table_name=table)
        op.drop_table(table)
    op.drop_index("uq_style_vocabulary_scale_position", table_name="style_vocabulary")
    op.drop_table("style_vocabulary")
    op.drop_table("style_fields")
