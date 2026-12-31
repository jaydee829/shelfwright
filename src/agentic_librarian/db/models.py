from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    FetchedValue,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from agentic_librarian.core.formats import CANONICAL_FORMATS

# GH #81 / ADR-074: the CHECK that migration f6a7b8c9d0e1 puts on editions.format and
# to_read.format. Alembic's autogenerate does not compare CHECK constraints, so the drift
# test cannot see a mismatch here: test_format_check_constraint.py pins this text to the
# migration's, and test_format_check_constraint_db.py compares constraint names per table.
FORMAT_CHECK_SQL = "format IS NULL OR format IN ({})".format(", ".join(f"'{value}'" for value in CANONICAL_FORMATS))

# GH #201 / ADR-084: the CHECKs migration 6878bf489d84 adds (pinned to its text by
# test_web_fallback_migration.py, for the same reason as above).
WORK_METADATA_SOURCE_CHECK_SQL = "metadata_source IS NULL OR metadata_source IN ('web_search')"
WEB_FALLBACK_OUTCOMES = (
    "pending",
    "not_identified",
    "existing",
    "corrected",
    "created",
    "insufficient",
    "error",
    "retried",
)
WEB_FALLBACK_OUTCOME_CHECK_SQL = "outcome IN ({})".format(", ".join(f"'{value}'" for value in WEB_FALLBACK_OUTCOMES))


class Base(DeclarativeBase):
    pass


class WorkContributor(Base):
    __tablename__ = "work_contributors"

    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id"), primary_key=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey("authors.id"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String, default="Primary", primary_key=True)

    work: Mapped["Work"] = relationship(back_populates="contributors")
    author: Mapped["Author"] = relationship(back_populates="contributions")


# Junction table for Edition and Narrator
edition_narrators = Table(
    "edition_narrators",
    Base.metadata,
    Column("edition_id", ForeignKey("editions.id"), primary_key=True),
    Column("narrator_id", ForeignKey("narrators.id"), primary_key=True, index=True),
)


class Author(Base):
    __tablename__ = "authors"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)

    contributions: Mapped[list["WorkContributor"]] = relationship(back_populates="author")

    # GH #95/schema-drift: model parity with the 48e3762d6c0c migration's raw-DDL
    # functional unique index (CREATE UNIQUE INDEX uq_authors_name_lower ON authors
    # (lower(name))) — must match that DDL exactly (same name) or autogenerate drifts.
    # Defined after `name` above so func.lower() closes over the real Column, not a string.
    __table_args__ = (Index("uq_authors_name_lower", func.lower(name), unique=True),)


class Work(Base):
    __tablename__ = "works"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    original_publication_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    genres: Mapped[list[str] | None] = mapped_column(ARRAY(String), nullable=True)
    moods: Mapped[list[str] | None] = mapped_column(ARRAY(String), nullable=True)

    # GH #97: stamped when a deep-enrichment pass completes (including confirmed-empty);
    # NULL means never deep-enriched. See etl/enrichment_sweep.py's requeue predicate.
    deep_enriched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # GH #201 (ADR-084, migration 6878bf489d84): 'web_search' for a work created from a
    # verified web-search record because no catalog source had it; NULL for every other work.
    # Deferred on purpose (CLAUDE.md rule 11): an entity load of Work never names the column,
    # so every path but the one that writes it works against a database that has not run the
    # migration yet.
    # FetchedValue (no DDL default) so an INSERT leaves the column out when it is unset: the ORM
    # renders NULL for every other unset column, and naming this one would fail before the
    # migration (test_web_fallback_db.py drives that case).
    metadata_source: Mapped[str | None] = mapped_column(
        String, nullable=True, deferred=True, server_default=FetchedValue()
    )

    contributors: Mapped[list["WorkContributor"]] = relationship(back_populates="work", cascade="all, delete-orphan")
    editions: Mapped[list["Edition"]] = relationship(back_populates="work")
    tropes: Mapped[list["WorkTrope"]] = relationship(back_populates="work")
    suggestions: Mapped[list["Suggestions"]] = relationship(back_populates="work")

    __table_args__ = (CheckConstraint(WORK_METADATA_SOURCE_CHECK_SQL, name="ck_works_metadata_source"),)
    # Not 'auto': with RETURNING available it would fetch metadata_source after every INSERT,
    # naming the column again (rule 11). Work has no other server-side default.
    __mapper_args__ = {"eager_defaults": False}


class WebFallbackSearch(Base):
    """One web search of the fast pass's fallback (GH #201, ADR-084), whatever came of it. The
    daily cap counts these rows by UTC day. Holds no title or author: what the reader typed is
    in the logs, not here. `work_id` is the work it found or created; no foreign key, so
    deleting or merging a work never fails on this log."""

    __tablename__ = "web_fallback_searches"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    searched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    work_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)

    __table_args__ = (
        CheckConstraint(WEB_FALLBACK_OUTCOME_CHECK_SQL, name="ck_web_fallback_searches_outcome"),
        Index("ix_web_fallback_searches_searched_at", "searched_at"),
    )


class Narrator(Base):
    __tablename__ = "narrators"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)

    # GH #95/schema-drift: model parity with the 48e3762d6c0c migration's raw-DDL
    # functional unique index (same shape as Author.name above) — name must match exactly.
    __table_args__ = (Index("uq_narrators_name_lower", func.lower(name), unique=True),)


# The legacy free-text style tables (`styles`, `author_styles`, `narrator_styles`,
# `work_styles`) have no model: migration 7178d520873c moves them to the `archive` schema
# (ADR-087). Nothing in the application reads or writes them; db/legacy_styles.py is the
# one place that knows their names. test_legacy_styles_retired.py keeps it that way.


# GH #204 / ADR-088: a trope's review status (migration a4ff97e8b8da). Readers see `approved`
# tropes only; a `proposed` trope is linked at once and invisible until the trope
# discriminator (trope_vocab/) decides it; a `rejected` one may carry `alias_to`, the approved
# trope its links moved to. The CHECK texts are pinned to the migration's by
# test_trope_vocabulary_migration.py (autogenerate does not compare CHECKs).
TROPE_APPROVED, TROPE_PROPOSED, TROPE_REJECTED = "approved", "proposed", "rejected"
TROPE_STATUSES = (TROPE_APPROVED, TROPE_PROPOSED, TROPE_REJECTED)
TROPE_DECIDERS = ("discriminator", "owner")
TROPE_DECISIONS = ("accept", "alias", "reject", "remove", "deferred")


def _in_sql(column: str, values: tuple[str, ...]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


TROPE_CHECKS = {
    "ck_tropes_status": _in_sql("status", TROPE_STATUSES),
    "ck_tropes_decided_by": "decided_by IS NULL OR " + _in_sql("decided_by", TROPE_DECIDERS),
    "ck_tropes_alias": "alias_to IS NULL OR (status = 'rejected' AND alias_to <> id)",
}


class Trope(Base):
    __tablename__ = "tropes"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding: Mapped[Vector | None] = mapped_column(Vector(1536), nullable=True)
    # The server default is what makes an insert that names no status approved: the
    # fallback writer, trope_backfill, and the revision before a4ff97e8b8da while it still
    # serves. standardize_trope names `proposed` explicitly.
    status: Mapped[str] = mapped_column(String, nullable=False, server_default=text("'approved'"))
    alias_to: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("tropes.id", name="fk_tropes_alias_to"), nullable=True
    )
    decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    works: Mapped[list["WorkTrope"]] = relationship(back_populates="trope")

    __table_args__ = (
        *(CheckConstraint(sql, name=name) for name, sql in TROPE_CHECKS.items()),
        Index("ix_tropes_not_approved", "status", postgresql_where=text("status <> 'approved'")),
    )


class WorkTrope(Base):
    __tablename__ = "work_tropes"

    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id"), primary_key=True, nullable=False)
    trope_id: Mapped[UUID] = mapped_column(ForeignKey("tropes.id"), primary_key=True, nullable=False, index=True)
    relevance_score: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    justification: Mapped[str | None] = mapped_column(Text, nullable=True)

    work: Mapped["Work"] = relationship(back_populates="tropes")
    trope: Mapped["Trope"] = relationship(back_populates="works")


class Edition(Base):
    __tablename__ = "editions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    # GH #109/final-review Minor 5: NO index=True here (no standalone ix_editions_work_id) — the
    # leading column of uq_editions_work_format (work_id, format), just below, already serves
    # lookups on work_id alone; a separate single-column index would be redundant.
    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id"), nullable=False)
    isbn_13: Mapped[str | None] = mapped_column(String, nullable=True)
    format: Mapped[str | None] = mapped_column(String, nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    audio_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    publication_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    work: Mapped["Work"] = relationship(back_populates="editions")
    narrators: Mapped[list["Narrator"]] = relationship(secondary=edition_narrators)
    reading_history: Mapped[list["ReadingHistory"]] = relationship(back_populates="edition")

    # GH #95/schema-drift: model parity with the 48e3762d6c0c migration's raw-DDL
    # UNIQUE (work_id, format) NULLS NOT DISTINCT index — name must match exactly.
    __table_args__ = (
        Index(
            "uq_editions_work_format",
            work_id,
            format,
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(FORMAT_CHECK_SQL, name="ck_editions_format_canonical"),
    )


class ReadingHistory(Base):
    __tablename__ = "reading_history"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    edition_id: Mapped[UUID] = mapped_column(ForeignKey("editions.id"), nullable=False, index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    date_started: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Composite unique below (not on user_id above) since the constraint spans three columns.
    date_completed: Mapped[date] = mapped_column(Date, nullable=False)
    user_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # GH #334 (ADR-121): when the reader answered "Don't remember, skip" on the rating screen;
    # NULL = never. Deferred so that an entity load does not select it: the works merge and the
    # dedup gate load this model, by design also before the column's migration (a3b4c5d6e7f8).
    rating_skipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, deferred=True)

    edition: Mapped["Edition"] = relationship(back_populates="reading_history")

    # GH #95/schema-drift: model parity with the 48e3762d6c0c migration's raw-DDL
    # UNIQUE (user_id, edition_id, date_completed) index — name must match exactly.
    __table_args__ = (
        Index(
            "uq_reading_history_user_edition_date",
            user_id,
            edition_id,
            date_completed,
            unique=True,
        ),
    )


class Suggestions(Base):
    __tablename__ = "suggestions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id"), nullable=False, index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    suggested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    context: Mapped[str | None] = mapped_column(Text, nullable=True)
    justification: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String, default="Suggested", nullable=False)
    conversation_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    # GH #163/#68: shipped with the to_read revision so prod is migrated once; nothing reads
    # or writes these until the Save-from-chat and why-this-rec PRs.
    turn_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    # none_as_null: Python None is stored as SQL NULL, not as the JSON value `null` (which
    # reads back as None too, but is not IS NULL and breaks jsonb_array_length).
    because_tropes: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    because_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    verdict_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    turn_position: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)

    work: Mapped["Work"] = relationship(back_populates="suggestions")

    # GH #95/schema-drift: model parity with the 48e3762d6c0c migration's raw-DDL
    # partial UNIQUE (user_id, work_id) WHERE status = 'Suggested' index — name and
    # predicate text must match exactly.
    __table_args__ = (
        Index(
            "uq_suggestions_active",
            user_id,
            work_id,
            unique=True,
            postgresql_where=text("status = 'Suggested'"),
        ),
    )


TO_READ_SOURCES = ("chat", "reader", "import")
TO_READ_STATES = ("saved", "reading", "finished", "removed")
TO_READ_ACTIVE_STATES = ("saved", "reading")


class ToRead(Base):
    """One book on a reader's To Read list (GH #160, #129). Membership and the reading
    state live here; `suggestions` stays the Librarian's record of what it pitched.
    At most one ACTIVE row ('saved' or 'reading') per (user, work) — uq_to_read_active —
    while resolved rows ('finished', 'removed') accumulate as the list's own history.
    toread/service.py is the only writer of `state`."""

    __tablename__ = "to_read"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String, default="saved", nullable=False)
    # The pitch this entry came from, when there is one (carries the reason shown on the card).
    suggestion_id: Mapped[UUID | None] = mapped_column(ForeignKey("suggestions.id"), nullable=True, index=True)
    format: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    # Last state transition. Bumped explicitly by toread/service.py (no onupdate): a
    # works-merge repoint is not something the reader did and must not look like one.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    work: Mapped["Work"] = relationship()
    suggestion: Mapped["Suggestions | None"] = relationship()

    __table_args__ = (
        CheckConstraint("source IN ('chat', 'reader', 'import')", name="ck_to_read_source"),
        CheckConstraint("state IN ('saved', 'reading', 'finished', 'removed')", name="ck_to_read_state"),
        CheckConstraint(FORMAT_CHECK_SQL, name="ck_to_read_format_canonical"),
        Index(
            "uq_to_read_active",
            user_id,
            work_id,
            unique=True,
            postgresql_where=text("state IN ('saved', 'reading')"),
        ),
    )


class Conversation(Base):
    """One chat thread (Lift 2). The active thread is the user's most-recent row;
    New chat inserts a new one. title is nullable now so the future switchable-list
    needs no migration. id doubles as the ADK session id so usage rows line up."""

    __tablename__ = "conversations"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", cascade="all, delete-orphan")


class Message(Base):
    """One turn in a conversation (Lift 2). role is 'user' or 'assistant'."""

    __tablename__ = "messages"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    # GH #163: ties an assistant message to the pitches made in the same turn. Unused until
    # the Save-from-chat PR; shipped with the to_read revision so prod is migrated once.
    turn_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    # GH #190 slice 7 (S4, migration e8f9a0b1c2d3): who answered a reply, only when it was not a plain Gemini turn
    # (a turn on the web's Claude route, or one the reader chose the standard model for, ADR-148); NULL in all four
    # otherwise. As `Usage`'s counts (rule 11): deferred, so an entity load names none of them; FetchedValue (no DDL
    # default), so an INSERT that does not set them leaves them out; the mapper's eager_defaults off, so no RETURNING
    # fetches them back. So code on the schema before the migration never names them unless it sets them.
    provider: Mapped[str | None] = mapped_column(String, nullable=True, deferred=True, server_default=FetchedValue())
    model: Mapped[str | None] = mapped_column(String, nullable=True, deferred=True, server_default=FetchedValue())
    key_source: Mapped[str | None] = mapped_column(String, nullable=True, deferred=True, server_default=FetchedValue())
    fallback_reason: Mapped[str | None] = mapped_column(
        String, nullable=True, deferred=True, server_default=FetchedValue()
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")
    __mapper_args__ = {"eager_defaults": False}


class User(Base):
    """An account holder (Lift 1, ADR-048). The catalog is communal; reading_history,
    suggestions, and usage are per-user. firebase_uid is NULL for invited users who
    have never signed in (claim-by-email links it on first verified sign-in)."""

    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)  # lowercased; the invite key
    firebase_uid: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    display_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # #100 monetization: Ko-fi entitlement horizon (PR2 writes it; NULL/past = free tier).
    subscriber_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class AccessRequest(Base):
    """A stranger's request to join (GH #165, ADR-065). Deliberately a SEPARATE table with
    no FK to users: nothing here is an account until the operator approves, and the table
    can be absent (pre-migration) without touching any existing route.

    One row per email, immutable in its email — only names/uid of a still-pending row are
    refreshed by the same verified address. status moves pending → approved|declined
    exactly once (the conditional UPDATE in access/service.decide is the only writer)."""

    __tablename__ = "access_requests"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'declined')", name="ck_access_requests_status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)  # lowercased, token-verified
    firebase_uid: Mapped[str] = mapped_column(String, nullable=False)  # the uid that asked
    first_name: Mapped[str] = mapped_column(String, nullable=False)
    last_name: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_via: Mapped[str | None] = mapped_column(String, nullable=True)  # 'link' | 'cli'
    # Doubles as the per-request cooldown clock AND the rolling daily-cap counter.
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class Usage(Base):
    """One row per LLM call (Lift 1, ADR-048) — raw material for Lift 3 quotas/billing.
    key_source is 'app' until Lift 3's BYOK routing exists."""

    __tablename__ = "usage"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    key_source: Mapped[str] = mapped_column(String, default="app", nullable=False)  # 'app' | 'byok' (Lift 3)
    vendor: Mapped[str] = mapped_column(String, nullable=False)  # 'gemini' | 'anthropic'
    model: Mapped[str] = mapped_column(String, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    conversation_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("conversations.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    # Of input_tokens, how many were read from and written to the prompt cache, and the web searches the call ran
    # (GH #190, migration d7e8f9a0b1c2). NULL: not reported (Gemini, older rows). CLAUDE.md rule 11, as `Work.metadata_source`:
    # deferred, so an entity load names none of them; FetchedValue (no DDL default), so an INSERT leaves an unset one
    # out (the ORM renders NULL for every other unset nullable column, which would fail before the migration); and the
    # mapper's eager_defaults off, so no RETURNING fetches them back.
    cache_read_input_tokens: Mapped[int | None] = mapped_column(
        Integer, nullable=True, deferred=True, server_default=FetchedValue()
    )
    cache_creation_input_tokens: Mapped[int | None] = mapped_column(
        Integer, nullable=True, deferred=True, server_default=FetchedValue()
    )
    web_search_requests: Mapped[int | None] = mapped_column(
        Integer, nullable=True, deferred=True, server_default=FetchedValue()
    )
    # The turn a call on a reader's own key belongs to (GH #192, migration f9a0b1c2d3e4): the daily cap counts distinct
    # turns. Set only on `key_source = 'reader'` rows, so every other row's INSERT stays as it was. Mapped as the counts.
    turn_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, deferred=True, server_default=FetchedValue()
    )

    __mapper_args__ = {"eager_defaults": False}


# A reader's own daily cap on their key, in turns (GH #192; the owner's decision of 31 Dec 2026: 1 to 200).
CLAUDE_DAILY_CAP_CHECK_SQL = "daily_cap IS NULL OR (daily_cap >= 1 AND daily_cap <= 200)"


class UserCredential(Base):
    """A reader's own API key for one vendor (GH #192, ADR-149). `encrypted_key` is Cloud KMS ciphertext only, bound to
    the row's reader and vendor (`core.claude_keys`); `kms_key_name` is the KMS key it was sealed with. Never plaintext,
    never logged. Only the key store reads `encrypted_key`.

    The settings beside it (migration f9a0b1c2d3e4) are nullable with no default; an empty one reads as its default in
    the code that reads it (off, the Balanced preset, a cap of 30, working). Mapped as `usage`'s counts (rule 11):
    deferred, so an entity load names none of them; FetchedValue, so an INSERT that does not set them leaves them out;
    no eager defaults, so no RETURNING fetches them. Code on the schema before the migration never names them."""

    __tablename__ = "user_credentials"
    __table_args__ = (CheckConstraint(CLAUDE_DAILY_CAP_CHECK_SQL, name="ck_user_credentials_daily_cap"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    vendor: Mapped[str] = mapped_column(String, primary_key=True)
    encrypted_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    kms_key_name: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
    # The last four characters of the key, the only part ever shown back (GH #192).
    key_hint: Mapped[str | None] = mapped_column(String(4), nullable=True, deferred=True, server_default=FetchedValue())
    # The reader's switch; only the reader changes it.
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True, deferred=True, server_default=FetchedValue())
    # One of `core.claude_models.PRESETS`.
    preset: Mapped[str | None] = mapped_column(String, nullable=True, deferred=True, server_default=FetchedValue())
    daily_cap: Mapped[int | None] = mapped_column(Integer, nullable=True, deferred=True, server_default=FetchedValue())
    # 'working' or 'not_working': the app's finding about the key, with the error kind and when it was found.
    status: Mapped[str | None] = mapped_column(String, nullable=True, deferred=True, server_default=FetchedValue())
    status_reason: Mapped[str | None] = mapped_column(
        String, nullable=True, deferred=True, server_default=FetchedValue()
    )
    status_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, deferred=True, server_default=FetchedValue()
    )

    __mapper_args__ = {"eager_defaults": False}


class UserLibrary(Base):
    """A library system the user holds a card at (public OverDrive slug — NOT a secret,
    so this is plain prefs, not the UserCredential/keyring). Ordered by sort_order = the
    user's priority. provider is 'libby' in cut #1 (Hoopla has no availability signal)."""

    __tablename__ = "user_libraries"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    provider: Mapped[str] = mapped_column(String, primary_key=True, default="libby")
    library_slug: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class AvailabilityCache(Base):
    """Read-through cache for a (library, title, author) availability lookup. Keyed on
    NORMALIZED title+author so the recs consumer (has work_id) and the chat tool (has raw
    title/author) share rows. Freshness = now - fetched_at < TTL (default 4h)."""

    __tablename__ = "availability_cache"

    provider: Mapped[str] = mapped_column(String, primary_key=True)
    library_slug: Mapped[str] = mapped_column(String, primary_key=True)
    norm_title: Mapped[str] = mapped_column(String, primary_key=True)
    norm_author: Mapped[str] = mapped_column(String, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )  # caller always supplies the fetch time; no default by design


class DetectedDuplicate(Base):
    """GH #141: recorded when the deep pass's write-session dedup re-check resolves the
    invoked work's scout-canonical identity to a DIFFERENT existing work (a "redirect") —
    the persist legitimately lands on the twin (same book), so this table is the works-merge
    tool's queryable feed instead of a silent mis-stamp. work_id_a = the invoked/dirty work,
    work_id_b = the resolved twin. Composite PK so a repeat detection (e.g. a redelivered
    Cloud Tasks retry) upserts-or-ignores rather than piling up duplicate rows — see
    two_phase.enrich_deep's ON CONFLICT DO NOTHING insert."""

    __tablename__ = "detected_duplicates"

    work_id_a: Mapped[UUID] = mapped_column(ForeignKey("works.id"), primary_key=True, nullable=False)
    work_id_b: Mapped[UUID] = mapped_column(ForeignKey("works.id"), primary_key=True, nullable=False, index=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ImportJob(Base):
    """One bulk-import upload (Spec 2026-06-18). Progress is derived from import_rows,
    not stored here — so Cloud Tasks redelivery can never double-count."""

    __tablename__ = "import_jobs"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String, nullable=False)  # 'goodreads' | 'generic'
    original_filename: Mapped[str | None] = mapped_column(String, nullable=True)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class ImportRow(Base):
    """One parsed source row. The Cloud Task targets this id; status is the idempotency
    boundary (a redelivered row whose status is already 'done' is a no-op)."""

    __tablename__ = "import_rows"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    import_job_id: Mapped[UUID] = mapped_column(ForeignKey("import_jobs.id"), nullable=False, index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    raw_title: Mapped[str | None] = mapped_column(String, nullable=True)
    raw_author: Mapped[str | None] = mapped_column(String, nullable=True)
    raw_format: Mapped[str | None] = mapped_column(String, nullable=True)  # normalized vocab
    raw_date: Mapped[str | None] = mapped_column(String, nullable=True)  # original text, for the report
    date_completed: Mapped[date | None] = mapped_column(Date, nullable=True)  # parsed; set for history rows
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    destination: Mapped[str] = mapped_column(String, nullable=False)  # 'history' | 'suggestion' | 'skip'
    shelf: Mapped[str | None] = mapped_column(String, nullable=True)  # drives the suggestion context tag
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="pending"
    )  # 'pending' | 'processing' | 'done' | 'failed' | 'skipped'
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)  # linked|created|duplicate|not_found
    skip_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    work_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )  # resolved Work; soft reference, no FK by design (import_rows are a transient staging/audit log)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


# --- Style tags (GH #72, #82, #178; ADR-076; migration a7b8c9d0e1f2) -------------------------
#
# The style vocabulary as rows, and tagged links. `style_vocab/service.py` is the only
# writer of every table below. They are the only style data the application reads
# (ADR-087 retired the legacy free-text tables).
#
# No relationship is declared from Work, Author, Narrator or Edition to these tables on
# purpose: loading or deleting one of those must behave exactly as it did before.
#
# The CHECK text is written out here and in the migration. Alembic's autogenerate does not
# compare CHECK constraints: test_style_tags_migration.py pins the two together.

STYLE_SCOPES = ("book", "narrator", "edition")
STYLE_KINDS = ("scale", "tags")
STYLE_STATUSES = ("approved", "proposed", "rejected")
STYLE_PROVENANCES = ("evidence", "memory")
STYLE_DECIDERS = ("seed", "discriminator", "owner")
STYLE_OUTCOMES = ("tagged", "not_enough_evidence")
STYLE_MEMORY_GATES = ("passed", "failed", "not_asked")


def _sql_in(column: str, values: tuple[str, ...]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


_VOCABULARY_KEY = ("style_vocabulary.id", "style_vocabulary.entity", "style_vocabulary.field", "style_vocabulary.kind")


class StyleFieldRow(Base):
    """A style field that exists for an entity scope, and whether it is a closed scale or a
    pick-several list. `book` is shared by works and authors. Reference data: rows are added
    by a migration, never at runtime."""

    __tablename__ = "style_fields"

    entity: Mapped[str] = mapped_column(String, primary_key=True)
    field: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint("entity", "field", "kind", name="uq_style_fields_entity_field_kind"),
        CheckConstraint(_sql_in("entity", STYLE_SCOPES), name="ck_style_fields_entity"),
        CheckConstraint(_sql_in("kind", STYLE_KINDS), name="ck_style_fields_kind"),
        CheckConstraint("field ~ '^[a-z]+(_[a-z]+)*$'", name="ck_style_fields_field_shape"),
    )


class StyleVocabularyTag(Base):
    """One tag of the style vocabulary. Consumers read `approved` rows only; a `proposed`
    row may be linked but is invisible until accepted; a `rejected` row may carry
    `alias_to`, the approved tag the same suggestion resolves to."""

    __tablename__ = "style_vocabulary"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    entity: Mapped[str] = mapped_column(String, nullable=False)
    field: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    # Lower case with hyphens as spaces; the database checks it against `name`.
    match_key: Mapped[str] = mapped_column(String, nullable=False)
    definition: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Zero-based step of a scale, low to high; NULL for a list tag.
    scale_position: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    alias_to: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    embedding: Mapped[Vector | None] = mapped_column(Vector(1536), nullable=True)

    __table_args__ = (
        UniqueConstraint("entity", "field", "match_key", name="uq_style_vocabulary_entity_field_match_key"),
        # Target of the composite foreign keys that make a link (and an alias) carry the
        # tag's own entity, field and kind.
        UniqueConstraint("id", "entity", "field", "kind", name="uq_style_vocabulary_id_entity_field_kind"),
        ForeignKeyConstraint(
            ["entity", "field", "kind"],
            ["style_fields.entity", "style_fields.field", "style_fields.kind"],
            name="fk_style_vocabulary_field",
        ),
        ForeignKeyConstraint(
            ["alias_to", "entity", "field", "kind"], list(_VOCABULARY_KEY), name="fk_style_vocabulary_alias"
        ),
        Index(
            "uq_style_vocabulary_scale_position",
            "entity",
            "field",
            "scale_position",
            unique=True,
            postgresql_where=text("scale_position IS NOT NULL"),
        ),
        CheckConstraint(_sql_in("status", STYLE_STATUSES), name="ck_style_vocabulary_status"),
        CheckConstraint(
            "name ~ '^[A-Za-z]+(-[A-Za-z]+)?( [A-Za-z]+(-[A-Za-z]+)?){0,2}$' AND char_length(name) <= 48",
            name="ck_style_vocabulary_name_shape",
        ),
        CheckConstraint("match_key = lower(replace(name, '-', ' '))", name="ck_style_vocabulary_match_key"),
        CheckConstraint(
            "(kind = 'scale') = (scale_position IS NOT NULL) AND (scale_position IS NULL OR scale_position >= 0)",
            name="ck_style_vocabulary_scale_position",
        ),
        CheckConstraint("NOT (kind = 'scale' AND status = 'proposed')", name="ck_style_vocabulary_scale_not_proposed"),
        CheckConstraint(
            "alias_to IS NULL OR (status = 'rejected' AND alias_to <> id)", name="ck_style_vocabulary_alias"
        ),
        CheckConstraint(
            "decided_by IS NULL OR " + _sql_in("decided_by", STYLE_DECIDERS), name="ck_style_vocabulary_decided_by"
        ),
    )


def _style_link_args(table: str, owner: str, scope: str, *, provenance: bool, evidence_only: str | None = None):
    """Constraints every tag link table shares. The link carries its tag's entity, field and
    kind under a composite foreign key, so they cannot differ from the tag's; `entity` is
    pinned per table; and one owner has at most one scale tag per field."""
    args: list = [
        ForeignKeyConstraint(
            ["vocabulary_id", "entity", "field", "kind"], list(_VOCABULARY_KEY), name=f"fk_{table}_vocabulary"
        ),
        Index(f"ix_{table}_vocabulary_id", "vocabulary_id"),
        Index(f"uq_{table}_scale", owner, "field", unique=True, postgresql_where=text("kind = 'scale'")),
        CheckConstraint(f"entity = '{scope}'", name=f"ck_{table}_entity"),
    ]
    if provenance:
        args.append(CheckConstraint(_sql_in("provenance", STYLE_PROVENANCES), name=f"ck_{table}_provenance"))
    if evidence_only:
        args.append(
            CheckConstraint(
                f"NOT (field = '{evidence_only}' AND provenance = 'memory')", name=f"ck_{table}_evidence_only"
            )
        )
    return tuple(args)


class _StyleTagLink:
    """Columns of a tag link. `entity`, `field` and `kind` repeat the vocabulary row's (the
    composite foreign key keeps them equal), which is what lets the database pin the entity
    and index scale tags per field."""

    vocabulary_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    entity: Mapped[str] = mapped_column(String, nullable=False)
    field: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)


class _ScoutedStyleTagLink(_StyleTagLink):
    # `evidence` (from the web research note) or `memory` (the model's own, gated).
    provenance: Mapped[str] = mapped_column(String, nullable=False)
    scouted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkStyleTag(_ScoutedStyleTagLink, Base):
    """One style tag on a work."""

    __tablename__ = "work_style_tags"

    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id"), primary_key=True)

    __table_args__ = _style_link_args("work_style_tags", "work_id", "book", provenance=True)


class AuthorScoutedStyleTag(_ScoutedStyleTagLink, Base):
    """One tag of an author's directly scouted, career-wide profile: the prior that
    `author_style_tags` blends with the author's tagged works."""

    __tablename__ = "author_scouted_style_tags"

    author_id: Mapped[UUID] = mapped_column(ForeignKey("authors.id"), primary_key=True)

    __table_args__ = _style_link_args("author_scouted_style_tags", "author_id", "book", provenance=True)


class AuthorStyleTag(_StyleTagLink, Base):
    """One tag of an author's blended profile. DERIVED: recomputed by the service from the
    scouted profile and the author's works' tags, never scouted and never edited, so it has
    no provenance. Changing the prior's weight is a recompute, not a re-scout."""

    __tablename__ = "author_style_tags"

    author_id: Mapped[UUID] = mapped_column(ForeignKey("authors.id"), primary_key=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = _style_link_args("author_style_tags", "author_id", "book", provenance=False)


class NarratorStyleTag(_ScoutedStyleTagLink, Base):
    """One style tag on a narrator. `consistency` is evidence-only (database CHECK)."""

    __tablename__ = "narrator_style_tags"

    narrator_id: Mapped[UUID] = mapped_column(ForeignKey("narrators.id"), primary_key=True)

    __table_args__ = _style_link_args(
        "narrator_style_tags", "narrator_id", "narrator", provenance=True, evidence_only="consistency"
    )


class EditionStyleTag(_ScoutedStyleTagLink, Base):
    """One tag on an audiobook edition: how that recording was cast and produced.
    `production_quality` is evidence-only (database CHECK). That the edition is an
    audiobook is the service's rule, not the database's."""

    __tablename__ = "edition_style_tags"

    edition_id: Mapped[UUID] = mapped_column(ForeignKey("editions.id"), primary_key=True)

    __table_args__ = _style_link_args(
        "edition_style_tags", "edition_id", "edition", provenance=True, evidence_only="production_quality"
    )


class StyleScoutRecord(Base):
    """The evidence behind one entity's stored tags: exactly one of the four owner columns
    is set, and each work, author, narrator or edition has at most one record. A re-scout
    overwrites it. A re-scout that finds too little evidence for an entity that already
    has tags leaves the tags and this record's coverage alone and only notes the failure
    (`attempts`, `last_failed_at`, `last_failure_reason`)."""

    __tablename__ = "style_scout_records"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    work_id: Mapped[UUID | None] = mapped_column(ForeignKey("works.id"), nullable=True)
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("authors.id"), nullable=True)
    narrator_id: Mapped[UUID | None] = mapped_column(ForeignKey("narrators.id"), nullable=True)
    edition_id: Mapped[UUID | None] = mapped_column(ForeignKey("editions.id"), nullable=True)
    # When the scout that produced the stored tags (or the stored "not enough evidence") ran.
    scouted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    outcome_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # NULL when the provider cannot report whether a web search ran.
    search_fired: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    search_queries: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    # Research calls the stored scout took (more than 1: the search had to be demanded).
    research_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    source_count: Mapped[int] = mapped_column(Integer, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    memory_gate: Mapped[str] = mapped_column(String, nullable=False)
    memory_gate_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_fields: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    memory_fields: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    empty_fields: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Too few fields rest on web evidence: due a re-scout once more reviews exist.
    thin: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # The research note of the stored scout: catalog data from public web pages, kept so a
    # tag can be audited and a vocabulary change re-classified without paying for the search.
    research_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How many times this entity has been scouted, successful or not.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # {prompt file: version} of every prompt the stored scout sent (ADR-079, migration
    # b8c9d0e1f2a3). NULL: stored before prompts were versioned, or a scout that raised
    # before producing a result (`record_scout_failure`). Kept, like the coverage, when a
    # failed re-scout keeps the previous tags.
    prompt_versions: Mapped[dict[str, int] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("work_id", name="uq_style_scout_records_work_id"),
        UniqueConstraint("author_id", name="uq_style_scout_records_author_id"),
        UniqueConstraint("narrator_id", name="uq_style_scout_records_narrator_id"),
        UniqueConstraint("edition_id", name="uq_style_scout_records_edition_id"),
        CheckConstraint(
            "num_nonnulls(work_id, author_id, narrator_id, edition_id) = 1", name="ck_style_scout_records_one_owner"
        ),
        CheckConstraint(_sql_in("outcome", STYLE_OUTCOMES), name="ck_style_scout_records_outcome"),
        CheckConstraint(
            "(outcome = 'tagged') = (outcome_reason IS NULL)", name="ck_style_scout_records_outcome_reason"
        ),
        CheckConstraint(_sql_in("memory_gate", STYLE_MEMORY_GATES), name="ck_style_scout_records_memory_gate"),
        CheckConstraint(
            "research_attempts >= 0 AND source_count >= 0 AND evidence_fields >= 0 "
            "AND memory_fields >= 0 AND empty_fields >= 0 AND attempts >= 1",
            name="ck_style_scout_records_counts",
        ),
    )


STYLE_DECISIONS = ("accept", "alias", "reject", "remove", "deferred")
STYLE_LOGGED_DECIDERS = ("discriminator", "owner")


class StyleVocabularyDecision(Base):
    """One decision on a style vocabulary row (migration c9d0e1f2a3b4, ADR-085). APPEND-ONLY:
    a database trigger refuses UPDATE and DELETE. Written only by `style_vocab/service.py`, in
    the transaction that changes the row's status. `deferred` records a discriminator attempt
    that decided nothing (the tag stayed `proposed`)."""

    __tablename__ = "style_vocabulary_decisions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    vocabulary_id: Mapped[UUID] = mapped_column(
        ForeignKey("style_vocabulary.id", name="fk_style_vocabulary_decisions_vocabulary_id"), nullable=False
    )
    decision: Mapped[str] = mapped_column(String, nullable=False)
    decided_by: Mapped[str] = mapped_column(String, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    alias_to: Mapped[UUID | None] = mapped_column(
        ForeignKey("style_vocabulary.id", name="fk_style_vocabulary_decisions_alias_to"), nullable=True
    )
    # The one-line definition an accept wrote; NULL for every other decision.
    definition: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_status: Mapped[str] = mapped_column(String, nullable=False)
    # For the discriminator: model, nearest tags and distances shown, the provider's search
    # queries and source count, prompt versions. Catalog and web data only.
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)

    __table_args__ = (
        Index("ix_style_vocabulary_decisions_vocabulary_id", "vocabulary_id", "decided_at"),
        Index("ix_style_vocabulary_decisions_decided_at", "decided_at"),
        CheckConstraint(_sql_in("decision", STYLE_DECISIONS), name="ck_style_vocabulary_decisions_decision"),
        CheckConstraint(_sql_in("decided_by", STYLE_LOGGED_DECIDERS), name="ck_style_vocabulary_decisions_decided_by"),
        CheckConstraint(
            _sql_in("previous_status", STYLE_STATUSES), name="ck_style_vocabulary_decisions_previous_status"
        ),
        CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="ck_style_vocabulary_decisions_reason"),
        CheckConstraint(
            "(decision <> 'alias' OR alias_to IS NOT NULL) AND (alias_to IS NULL OR decision IN ('alias', 'remove'))",
            name="ck_style_vocabulary_decisions_alias",
        ),
    )


class StyleVocabularyDigest(Base):
    """One style vocabulary digest email that was sent, and the window of decisions it covered
    (migration c9d0e1f2a3b4). The next digest starts at the latest `period_end`."""

    __tablename__ = "style_vocabulary_digests"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decisions: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        Index("ix_style_vocabulary_digests_period_end", "period_end"),
        CheckConstraint("period_end > period_start", name="ck_style_vocabulary_digests_period"),
        CheckConstraint("decisions >= 0", name="ck_style_vocabulary_digests_decisions"),
    )


TROPE_DECISION_CHECKS = {
    "ck_trope_decisions_decision": _in_sql("decision", TROPE_DECISIONS),
    "ck_trope_decisions_decided_by": _in_sql("decided_by", TROPE_DECIDERS),
    "ck_trope_decisions_previous_status": _in_sql("previous_status", TROPE_STATUSES),
    "ck_trope_decisions_reason": "char_length(reason) BETWEEN 1 AND 500",
    "ck_trope_decisions_alias": (
        "(decision <> 'alias' OR alias_to IS NOT NULL) AND (alias_to IS NULL OR decision IN ('alias', 'remove'))"
    ),
}
TROPE_DIGEST_CHECKS = {
    "ck_trope_digests_period": "period_end > period_start",
    "ck_trope_digests_decisions": "decisions >= 0",
}


class TropeDecision(Base):
    """One decision on a trope (migration a4ff97e8b8da, ADR-088). APPEND-ONLY: a database
    trigger refuses UPDATE and DELETE. Written only by `trope_vocab/service.py`, in the
    transaction that changes the trope's status. `deferred` records a discriminator attempt
    that decided nothing (the trope stayed `proposed`)."""

    __tablename__ = "trope_decisions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    trope_id: Mapped[UUID] = mapped_column(ForeignKey("tropes.id", name="fk_trope_decisions_trope_id"), nullable=False)
    decision: Mapped[str] = mapped_column(String, nullable=False)
    decided_by: Mapped[str] = mapped_column(String, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    alias_to: Mapped[UUID | None] = mapped_column(
        ForeignKey("tropes.id", name="fk_trope_decisions_alias_to"), nullable=True
    )
    # The one-line definition an accept wrote; NULL for every other decision.
    definition: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_status: Mapped[str] = mapped_column(String, nullable=False)
    # For the discriminator: models, nearest tropes and distances shown, the provider's search
    # queries and source count, prompt versions. Catalog and web data only.
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)

    __table_args__ = (
        Index("ix_trope_decisions_trope_id", "trope_id", "decided_at"),
        Index("ix_trope_decisions_decided_at", "decided_at"),
        *(CheckConstraint(sql, name=name) for name, sql in TROPE_DECISION_CHECKS.items()),
    )


class TropeDigest(Base):
    """One trope digest email that was sent, and the window of decisions it covered
    (migration a4ff97e8b8da). The next digest starts at the latest `period_end`."""

    __tablename__ = "trope_digests"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decisions: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        Index("ix_trope_digests_period_end", "period_end"),
        *(CheckConstraint(sql, name=name) for name, sql in TROPE_DIGEST_CHECKS.items()),
    )


# GH #300 / ADR-104: a book's series and its position in each (migration e1f2a3b4c5d6). The
# only writer of both tables is series/service.py. The CHECK texts are pinned to the
# migration's by test_series_migration.py (autogenerate does not compare CHECKs).
SERIES_ORDER_DECIDERS = ("data", "scout", "owner")
WORK_SERIES_SOURCES = ("hardcover", "open_library", "title_label", "operator")
SERIES_CHECKS = {
    "ck_series_name": "char_length(name) BETWEEN 1 AND 300",
    "ck_series_match_key": "char_length(match_key) BETWEEN 1 AND 300",
    "ck_series_main_books_count": "main_books_count IS NULL OR main_books_count >= 0",
    "ck_series_order_decided_by": "order_decided_by IS NULL OR " + _in_sql("order_decided_by", SERIES_ORDER_DECIDERS),
}
WORK_SERIES_CHECKS = {
    "ck_work_series_source": _in_sql("source", WORK_SERIES_SOURCES),
    "ck_work_series_agreed_with": "agreed_with IS NULL OR " + _in_sql("agreed_with", WORK_SERIES_SOURCES),
    "ck_work_series_position": "position IS NULL OR position >= 0",
    "ck_work_series_position_end": "position_end IS NULL OR (position IS NOT NULL AND position_end > position)",
}


class Series(Base):
    """One series, whatever its spellings. `hardcover_series_id` is its identity when
    Hardcover knows it (its canonical id); `name` is display text; `match_key` is the folded
    name (`series/names.py`) and `alias_keys` the other folded names that mean this series.

    The `order_*` columns say whether the series' order matters and who decided ('data',
    'scout' or 'owner'); a row with no decision counts as "order matters". Their only writer
    is `series/order.py` (ADR-111); `order_evidence` keeps what each decider said, also when
    nothing was decided: catalog and web data only.

    There is no author column on purpose: a series is tied to an author through its books,
    so merging two author rows touches nothing here.

    `alias_hardcover_ids`, `owner_named_at`, `not_a_series_at` and `merged_series_ids` hold what the owner's rulings
    left (a merge, a chosen name, "not a series"); only the links backfill's reviewed apply
    writes them (ADR-110), and every writer reads them (`series/service.py`)."""

    __tablename__ = "series"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    match_key: Mapped[str] = mapped_column(Text, nullable=False)
    # The Postgres ARRAY type, for its overlap operator (`&&`, series/service.py).
    alias_keys: Mapped[list[str]] = mapped_column(PG_ARRAY(Text), nullable=False, server_default=text("'{}'"))
    hardcover_series_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Hardcover's count of the series' main books; NULL = not known.
    main_books_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_matters: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    order_decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    order_decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    order_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    # The owner's rulings (migration f2a3b4c5d6e7, ADR-110). Hardcover ids of rows a series
    # merge folded into this one: a book filed under one of them joins this row.
    alias_hardcover_ids: Mapped[list[int]] = mapped_column(
        PG_ARRAY(Integer), nullable=False, server_default=text("'{}'")
    )
    # Set when the owner chose the name: an adoption by Hardcover keeps it.
    owner_named_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set when the owner ruled the row is not a series: no writer links a book to it.
    not_a_series_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Ids of rows a series merge folded into this one: a ruling line naming one finds this row.
    merged_series_ids: Mapped[list[UUID]] = mapped_column(
        PG_ARRAY(PG_UUID(as_uuid=True)), nullable=False, server_default=text("'{}'")
    )

    __table_args__ = (
        UniqueConstraint("hardcover_series_id", name="uq_series_hardcover_series_id"),
        Index("ix_series_match_key", "match_key"),
        *(CheckConstraint(sql, name=name) for name, sql in SERIES_CHECKS.items()),
    )


class WorkSeries(Base):
    """One book in one series, with its position there. A work may have any number of rows,
    one per series: "Guards! Guards!" is Discworld #8 and City Watch #1 at once.

    `position` is NULL for "in the series, place unknown"; `position_end` is set for a volume
    that holds several (1 and 3 for "1-3"); `position_text` is the position as the source
    wrote it. `agreed_with` names the second source that settled a disagreement in this
    link's favour; such a link, and an 'operator' link, is not changed by a later scout.

    NO RELATIONSHIP FROM `Work` MAY POINT HERE (CLAUDE.md rule 11): the works-merge tool
    deletes a work through the ORM, which loads every collection declared on `Work`, and it
    can run against a database that does not have this table yet. Neither foreign key has an
    ON DELETE action: a link is removed only by a tool that names it in its plan
    (etl/series_link_merge.py). test_series_migration.py asserts both."""

    __tablename__ = "work_series"

    work_id: Mapped[UUID] = mapped_column(ForeignKey("works.id", name="fk_work_series_work_id"), primary_key=True)
    series_id: Mapped[UUID] = mapped_column(ForeignKey("series.id", name="fk_work_series_series_id"), primary_key=True)
    position: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    position_end: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    position_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_compilation: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    source: Mapped[str] = mapped_column(String, nullable=False)
    agreed_with: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_work_series_series_position", "series_id", "position"),
        *(CheckConstraint(sql, name=name) for name, sql in WORK_SERIES_CHECKS.items()),
    )


# Where an alternative title came from (GH #373, ADR-136): the owner's reviewed list, a works merge he
# promoted (the loser's title), a rename he ordered (the old title). Only the first is written yet; the
# migration b4c5d6e7f8a9 declares the same list, compared by test_alternative_titles_migration.py.
ALTERNATIVE_TITLE_SOURCES = ("owner_list", "works_merge", "rename")
ALTERNATIVE_TITLE_CHECKS = {
    "ck_work_alternative_titles_title": "char_length(title) BETWEEN 1 AND 500",
    "ck_work_alternative_titles_title_key": "char_length(title_key) BETWEEN 1 AND 500",
    "ck_work_alternative_titles_source": _in_sql("source", ALTERNATIVE_TITLE_SOURCES),
    "ck_work_alternative_titles_report_sha256": "report_sha256 ~ '^[0-9a-f]{64}$'",
}


class WorkAlternativeTitle(Base):
    """Another title a work is known under ("The Final Empire" for the stored "Mistborn"), added by the owner
    (GH #373, ADR-136). The catalog lookup compares it exactly like the stored title; the stored title stays
    the one shown.

    `title` is as written; `title_key` is its fold under the lookup's rule (`two_phase._title_keys(...).full`),
    and the primary key makes it one row per folded title per work. `report_sha256` and `report_location` name
    the reviewed report the row was applied from: the undo removes exactly the rows of its report.

    NO RELATIONSHIP FROM `Work` MAY POINT HERE, and no column on `works` stands for it (CLAUDE.md rule 11): the
    works merge deletes a work through the ORM, which loads every collection declared on `Work`, and it runs
    against databases that do not have this table yet. Every reader asks first whether the table exists
    (`enrichment/alternative_titles.readable`) and names its columns. The foreign key has no ON DELETE action:
    a row goes only by a tool that names it in its plan."""

    __tablename__ = "work_alternative_titles"

    work_id: Mapped[UUID] = mapped_column(
        ForeignKey("works.id", name="fk_work_alternative_titles_work_id"), primary_key=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    title_key: Mapped[str] = mapped_column(Text, primary_key=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    report_sha256: Mapped[str] = mapped_column(String, nullable=False)
    report_location: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = tuple(CheckConstraint(sql, name=name) for name, sql in ALTERNATIVE_TITLE_CHECKS.items())
