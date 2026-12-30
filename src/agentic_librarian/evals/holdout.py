"""Hold-out reader variants: a template reader copied without their recent favourites.

``make_holdout_reader`` copies the template reader ``template_email(key)`` to a variant,
``template_email(key + HOLDOUT_SUFFIX)``, inside the same template, without the
``HOLDOUT_COUNT`` works they most recently finished among those whose latest rating is
``HOLDOUT_MIN_RATING`` or more. Every read of those works is left out of the variant (older
and unrated reads included), and so are its To Read entries and pitches for them, so neither
the list nor the cooldown can hide them from a search.

The variant differs from the reader in one more way: its copied pitches carry no free text
(``because_title``, ``justification``, ``context``) and its reads no notes (``user_notes``;
``SCRUBBED_COLUMNS``). A kept pitch's reason often names a book the reader loved ("if you
loved X"), and ``get_to_read_list`` and ``recall_pitches`` show that text to the model, so a
held-out title would reach the model through it, by an amount that depends on the
configuration measured. The columns are blanked structurally, for every copied row, never by
matching titles in the text. The held-out work ids go to
``eval_manifest`` under ``holdout.<key>``, with the selection rule's version (``HOLDOUT_RULE``). A hold-out case then runs as a copy of the
variant (``runner.run_case``), and the grader (``scorers.holdout_*``) asks whether the
hidden books, or books like them, come back.

The original reader is only read: nothing here updates or deletes a row. Every table that
holds a row owned by a user is found from the ORM's schema (``user_owned_tables``: a
``user_id`` column, with or without a foreign key, or a foreign key to ``users`` directly or
through a parent) and is either copied (``COPIED_TABLES``) or skipped by name with the reason (``SKIPPED_TABLES``);
an undecided table refuses the copy, so a table added later cannot be silently missed.

Selection is structural and deterministic (CLAUDE.md, rule 7): ratings and finish dates
only, the work id breaking ties (``selection_statement``). Known gap: the catalog has some duplicate works of one book (a
second work row with the same title and a shared author). A duplicate of a held-out book
stays in the variant's history, so presenting the held-out book is then a re-read to the
app, and the grader still counts it as "presented". Not solved here.

Privacy: reports, log lines and exception messages carry reader keys and counts only, never
a title, author or work id (the manifest row holds work ids inside the local database).
Database errors, whose messages quote bound parameters, are replaced by their type and
SQLSTATE (``no_data_in_errors``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import MetaData, Table, bindparam, case, func, insert, literal, null, select, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import aggregate_order_by, array_agg
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Insert, Select
from sqlalchemy.sql.elements import Grouping

from agentic_librarian.db.models import Base, Edition, ReadingHistory, Suggestions, ToRead, User
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.readers import _MANIFEST, _check_eval_session, _derived_id
from agentic_librarian.evals.records import HoldoutTruth, approved_tropes
from agentic_librarian.evals.snapshot import RUN_PREFIX

logger = logging.getLogger(__name__)

HOLDOUT_COUNT = 10
HOLDOUT_MIN_RATING = 4
HOLDOUT_SUFFIX = "__holdout"
MANIFEST_PREFIX = "holdout."
HOLDOUT_COMMAND = "librarian-eval readers holdout"
# The version of the selection rule (selection_statement and the constants above). A manifest
# records it, and the grader refuses truth chosen under another rule: a variant made under an
# old rule would grade a case against works the current rule would not hold out.
HOLDOUT_RULE = 1

# Copied to the variant, parents first: to_read.suggestion_id must point at a pitch the
# variant already has. These are the tables the per-case copy (readers.clone_reader) reads.
COPIED_TABLES: tuple[str, ...] = ("suggestions", "to_read", "reading_history")

# Free-text columns of the copied tables, written as NULL in the variant's rows: each can name
# a book (a held-out one included) to the model. All are nullable (a unit test pins it).
SCRUBBED_COLUMNS: dict[str, tuple[str, ...]] = {
    "suggestions": ("context", "justification", "because_title"),
    "reading_history": ("user_notes",),
}

# Text columns of the copied tables kept as they are, each with the reason it cannot name a book.
KEPT_TEXT_COLUMNS: dict[str, dict[str, str]] = {
    # dismiss_about (JSONB, GH #372) is kept too: a story element, author or narrator of the dismissed (copied,
    # not held-out) book, or the length; never a title.
    "suggestions": {
        "status": "a closed set of verdicts (Suggested, Dismissed, ...)",
        "dismiss_reason": "a closed set of three reasons, CHECK ck_suggestions_dismiss_reason",
    },
    "to_read": {
        "source": "a closed set, CHECK ck_to_read_source",
        "state": "a closed set, CHECK ck_to_read_state",
        "format": "a closed set of four formats, CHECK ck_to_read_format_canonical",
    },
}

# User-owned tables the variant does not get. A template reader holds no row in any of them
# (seed_template_reader and copy_real_reader write only the copied tables), and the copy
# refuses a reader who does, so skipping never drops a row silently.
SKIPPED_TABLES: dict[str, str] = {
    "conversations": "chat threads: every case starts its own, and the per-case copy never reads them",
    "messages": "chat messages, owned through conversations: as conversations",
    "usage": "metering rows of past model calls: not reader taste, and never read by a case",
    "user_credentials": "BYOK key ciphertext: a secret is never copied",
    "user_libraries": "library cards: the per-case copy does not carry them, so a variant's would reach no case",
    "import_jobs": "upload bookkeeping: the imported books are already in the copied history",
    "import_rows": "upload staging rows, owned directly and through import_jobs: as import_jobs",
}


class HoldoutRefusedError(EvalInputError):
    """The variant will not be made; the message names the reader key and why, never data."""


class HoldoutCopyError(RuntimeError):
    """A database error during the copy, kept to its type and SQLSTATE (its message quotes data)."""


@dataclass(frozen=True)
class HoldoutReport:
    """What making one variant did: counts only, so it is safe to print.

    Attributes:
        key: The template reader's key.
        held_out: Distinct works held out (``HOLDOUT_COUNT``, or fewer when fewer qualify).
        history_left: Reading-history rows the variant has.
        history_removed: The original's reading-history rows left out (every read of a held work).
        to_read_removed: The original's To Read rows left out.
        pitches_removed: The original's pitch rows (dismissals included) left out.
    """

    key: str
    held_out: int
    history_left: int
    history_removed: int
    to_read_removed: int
    pitches_removed: int


def variant_key(key: str) -> str:
    """The template key of a reader's hold-out variant."""
    return key + HOLDOUT_SUFFIX


def template_key(case: Case) -> str:
    """The template reader a case runs as a copy of: the hold-out variant for a hold-out case."""
    return variant_key(case.reader) if case.holdout else case.reader


# --- which tables a reader owns ---------------------------------------------------------------


def user_owned_tables(metadata: MetaData | None = None) -> frozenset[str]:
    """Every table with a row owned by a user: a ``user_id`` column or a foreign key to ``users``,
    directly or through a parent.

    A bare ``user_id`` with no foreign key counts too, so a table added without the constraint
    cannot slip past ``uncovered_tables``.

    Args:
        metadata: The schema to read; the app's models by default.

    Returns:
        The table names (``users`` itself excluded).
    """
    tables = (metadata or Base.metadata).tables
    owned: set[str] = set()
    grew = True
    while grew:
        grew = False
        for table in tables.values():
            if table.name == "users" or table.name in owned:
                continue
            if "user_id" in table.c or any(
                fk.column.table.name == "users" or fk.column.table.name in owned for fk in table.foreign_keys
            ):
                owned.add(table.name)
                grew = True
    return frozenset(owned)


def uncovered_tables(metadata: MetaData | None = None) -> list[str]:
    """User-owned tables the copy neither copies nor skips by name, and names listed that are no longer owned."""
    owned = user_owned_tables(metadata)
    decided = set(COPIED_TABLES) | set(SKIPPED_TABLES)
    return sorted((owned - decided) | (decided - owned))


def _owned_by(table: Table, user_id: UUID) -> Select[Any]:
    """Count the rows of ``table`` that belong to a user, directly or through one parent."""
    if "user_id" in table.c:
        return select(func.count()).select_from(table).where(table.c.user_id == user_id)
    for fk in table.foreign_keys:
        parent = fk.column.table
        if "user_id" in parent.c:
            return (
                select(func.count())
                .select_from(table.join(parent, fk.parent == fk.column))
                .where(parent.c.user_id == user_id)
            )
    raise HoldoutRefusedError(f"cannot tell which rows of {table.name} belong to a reader")


def owned_row_counts(session: Session, user_id: UUID, tables: Sequence[str] | None = None) -> dict[str, int]:
    """How many rows a user owns in each user-owned table (or in ``tables``).

    Args:
        session: A session on an eval database.
        user_id: The user.
        tables: The table names; every user-owned table when None.

    Returns:
        Row counts by table name.
    """
    names = sorted(user_owned_tables()) if tables is None else list(tables)
    metadata = Base.metadata.tables
    return {name: int(session.execute(_owned_by(metadata[name], user_id)).scalar_one()) for name in names}


# --- the statements ---------------------------------------------------------------------------


def selection_statement(user_id: UUID) -> Select[Any]:
    """The works to hold out: the reader's current favourites, most recently finished first.

    A work qualifies by the rating of its latest rated read (the app treats a reader's latest
    rating as their verdict): ``HOLDOUT_MIN_RATING`` or more, so a book re-rated low is no
    longer a favourite. Works are ordered by their latest finish among rated reads, newest
    first, so an unrated recent re-read does not push an old favourite up; the work id breaks
    ties, and the first ``HOLDOUT_COUNT`` are taken. Ties of two rated reads on one day are
    broken by the read's id. A work with no rated read never qualifies.

    Args:
        user_id: The template reader.

    Returns:
        A select of work ids.
    """
    rated = ReadingHistory.user_rating.is_not(None)
    latest_rating = array_agg(
        aggregate_order_by(ReadingHistory.user_rating, ReadingHistory.date_completed.desc(), ReadingHistory.id.desc())
    ).filter(rated)
    latest_rated_finish = func.max(ReadingHistory.date_completed).filter(rated)
    return (
        select(Edition.work_id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
        .group_by(Edition.work_id)
        .having(Grouping(latest_rating)[1] >= HOLDOUT_MIN_RATING)
        .order_by(latest_rated_finish.desc(), Edition.work_id)
        .limit(HOLDOUT_COUNT)
    )


def _uuid(name: str, value: UUID) -> Any:
    return bindparam(name, value, type_=PG_UUID(as_uuid=True))


def user_copy_statement(original: UUID, variant: UUID, email: str) -> Insert:
    """Copy the original's ``users`` row as the variant: every column, with a new id and email and no sign-in."""
    table = User.__table__
    values = {"id": _uuid("variant_user_id", variant), "email": literal(email), "firebase_uid": null()}
    expressions = [values.get(c.name, c).label(c.name) for c in table.columns]
    query = select(*expressions).where(table.c.id == _uuid("original_user_id", original))
    return table.insert().from_select([c.name for c in table.columns], query)


def copy_statements(original: UUID, variant: UUID, held: Sequence[UUID]) -> tuple[tuple[str, Insert], ...]:
    """The INSERT ... SELECT statements that copy the original's rows to the variant, held works left out.

    Every column is copied; ids are derived from (old id, variant) as the per-case copy derives
    them, and ``user_id`` is the variant. Left out: every reading-history row of an edition of
    a held work, and every To Read and pitch row of a held work. A kept To Read entry whose
    pitch was left out (or is not the original's) gets no pitch. Dates are copied as they are:
    the variant sits in the template beside the original, on the same seed date. The
    ``SCRUBBED_COLUMNS`` are written as NULL (see the module docstring).

    Args:
        original: The template reader.
        variant: The variant's user id (its row must already exist).
        held: The held-out work ids.

    Returns:
        ``(table name, statement)`` pairs in ``COPIED_TABLES`` order.
    """
    old_user = _uuid("original_user_id", original)
    new_user = _uuid("variant_user_id", variant)
    held_works = list(held)
    held_editions = select(Edition.id).where(Edition.work_id.in_(held_works))
    copied_pitches = select(Suggestions.id).where(
        Suggestions.user_id == old_user, Suggestions.work_id.not_in(held_works)
    )
    kept = {
        "suggestions": Suggestions.__table__.c.work_id.not_in(held_works),
        "to_read": ToRead.__table__.c.work_id.not_in(held_works),
        "reading_history": ReadingHistory.__table__.c.edition_id.not_in(held_editions),
    }
    models = {"suggestions": Suggestions, "to_read": ToRead, "reading_history": ReadingHistory}
    statements = []
    for name in COPIED_TABLES:
        table = models[name].__table__
        expressions = []
        for column in table.columns:
            if column.name == "id":
                value = _derived_id(column, new_user)
            elif column.name == "user_id":
                value = new_user
            elif column.name == "suggestion_id":
                value = case((column.in_(copied_pitches), _derived_id(column, new_user)), else_=null())
            elif column.name in SCRUBBED_COLUMNS.get(name, ()):
                value = null()
            else:
                value = column
            expressions.append(value.label(column.name))
        query = select(*expressions).where(table.c.user_id == old_user, kept[name])
        statements.append((name, table.insert().from_select([c.name for c in table.columns], query)))
    return tuple(statements)


# --- making a variant -------------------------------------------------------------------------


@contextmanager
def no_data_in_errors(key: str) -> Iterator[None]:
    """Replace a database error with its type and SQLSTATE: SQLAlchemy quotes bound parameters."""
    try:
        yield
    except StatementError as error:
        code = getattr(error.orig, "pgcode", None)
        raise HoldoutCopyError(
            f"making the hold-out variant of {key!r} failed: {type(error.orig).__name__}"
            + (f" (SQLSTATE {code})" if code else "")
        ) from None


def _manifest_key(key: str) -> str:
    return MANIFEST_PREFIX + key


def manifest_value(held: Sequence[UUID]) -> dict[str, Any]:
    """The ``holdout.<key>`` manifest value: the held work ids in selection order, the rating floor and the rule."""
    return {"work_ids": [str(work_id) for work_id in held], "min_rating": HOLDOUT_MIN_RATING, "rule": HOLDOUT_RULE}


def _count(session: Session, model: Any, user_id: UUID) -> int:
    return int(session.execute(select(func.count()).select_from(model).where(model.user_id == user_id)).scalar_one())


def make_holdout_reader(session: Session, key: str) -> HoldoutReport:
    """Copy a template reader to its hold-out variant, without their recent favourites.

    See the module docstring for what is held out and what is copied. Everything happens in
    the session's transaction and every refusal comes before the first write; it does not
    commit (the caller commits, or rolls back on error). Fewer than
    ``HOLDOUT_COUNT`` qualifying works: those there are are held out, and the report says how
    many. A variant is never re-rolled: one that exists is refused.

    Args:
        session: A session on the eval template (``eval_base_*``).
        key: The template reader's key (a persona key, ``reader_a`` or ``reader_b``).

    Returns:
        Counts of what was held out and left.

    Raises:
        HoldoutRefusedError: If the key is itself a variant's, a user-owned table is neither
            copied nor skipped by name, the database is a run database, the template has no
            such reader, the variant (or its manifest row) exists, the reader has rows in a
            skipped table, or no work qualifies.
        NotAnEvalDatabaseError: If the session is not on a local ``eval_`` database.
        HoldoutCopyError: In place of any database error.
        EvalInputError: If the key is not ``[a-z0-9_]+``.
    """
    if key.endswith(HOLDOUT_SUFFIX):
        raise HoldoutRefusedError(f"{key!r} is itself a hold-out variant; name the reader it was made from")
    original_email, variant_email = template_email(key), template_email(variant_key(key))
    undecided = uncovered_tables()
    if undecided:
        raise HoldoutRefusedError(
            f"tables {', '.join(undecided)} hold rows a reader owns, and holdout.py neither copies nor skips"
            " them by name; decide for each before making a variant"
        )
    _check_eval_session(session)
    database = str(session.execute(text("SELECT current_database()")).scalar_one())
    if database.startswith(RUN_PREFIX):
        raise HoldoutRefusedError(f"{database} is a run database; a hold-out variant is made in the template")

    with no_data_in_errors(key):
        original = session.execute(select(User.id).where(User.email == original_email)).scalar()
        if original is None:
            raise HoldoutRefusedError(f"the template has no reader {key!r}")
        variant_exists = session.execute(select(User.id).where(User.email == variant_email)).first() is not None
        manifest_exists = (
            session.execute(select(_MANIFEST.c.key).where(_MANIFEST.c.key == _manifest_key(key))).first() is not None
        )
        if variant_exists or manifest_exists:
            raise HoldoutRefusedError(
                f"reader {key!r} already has a hold-out variant in this template; it is never re-rolled"
                " (rebuild the template to make another)"
            )
        in_skipped = {name: n for name, n in owned_row_counts(session, original, list(SKIPPED_TABLES)).items() if n}
        if in_skipped:
            listed = ", ".join(f"{name} ({n})" for name, n in sorted(in_skipped.items()))
            raise HoldoutRefusedError(
                f"reader {key!r} has rows in tables the hold-out copy does not copy: {listed}; nothing was written"
            )
        held = list(session.execute(selection_statement(original)).scalars())
        if not held:
            raise HoldoutRefusedError(
                f"reader {key!r} has no work whose latest rating is {HOLDOUT_MIN_RATING} or more; there is nothing to hold out"
            )

        variant = uuid4()
        session.execute(user_copy_statement(original, variant, variant_email))
        for _name, statement in copy_statements(original, variant, held):
            session.execute(statement)
        session.execute(insert(_MANIFEST).values(key=_manifest_key(key), value=manifest_value(held)))
        before = {model: _count(session, model, original) for model in (ReadingHistory, ToRead, Suggestions)}
        after = {model: _count(session, model, variant) for model in (ReadingHistory, ToRead, Suggestions)}

    report = HoldoutReport(
        key=key,
        held_out=len(held),
        history_left=after[ReadingHistory],
        history_removed=before[ReadingHistory] - after[ReadingHistory],
        to_read_removed=before[ToRead] - after[ToRead],
        pitches_removed=before[Suggestions] - after[Suggestions],
    )
    logger.info(
        "hold-out variant of %s: %d works held out; %d history rows left, %d removed; %d To Read and %d pitch"
        " rows removed",
        key,
        report.held_out,
        report.history_left,
        report.history_removed,
        report.to_read_removed,
        report.pitches_removed,
    )
    return report


# --- the truth a case is graded against -------------------------------------------------------


def read_holdout_truth(session: Session, key: str) -> HoldoutTruth:
    """The held-out works of a reader and their approved tropes, from a run database.

    Args:
        session: A session on a run database (a copy of the template).
        key: The template reader's key (not the variant's).

    A manifest with no ``rule`` key is read as rule 1: every variant ever made without one was
    made under the current selection rule (the rule last changed in commit bd6a87e, and the
    ``rule`` key came later, under the same rule).

    Returns:
        The work ids in the manifest's order and each one's approved trope names
        (``records.approved_tropes``; an empty tuple for a work with none).

    Raises:
        HoldoutRefusedError: If the manifest has no row for the reader, the row is malformed,
            or it was made under another rule than ``HOLDOUT_RULE``.
    """
    value = session.execute(select(_MANIFEST.c.value).where(_MANIFEST.c.key == _manifest_key(key))).scalar()
    work_ids = value.get("work_ids") if isinstance(value, Mapping) else None
    if not isinstance(work_ids, list) or not work_ids:
        raise HoldoutRefusedError(
            f"the database has no usable hold-out manifest row for {key!r}; make the variant with"
            f" `{HOLDOUT_COMMAND} --readers {key}`"
        )
    assert isinstance(value, Mapping)
    rule = value.get("rule", 1)
    if rule != HOLDOUT_RULE:
        raise HoldoutRefusedError(
            f"the hold-out variant of {key!r} was made under rule {rule}, and the grader uses rule {HOLDOUT_RULE};"
            f" rebuild the template and make the variant again with `{HOLDOUT_COMMAND} --readers {key}`"
        )
    ids = [UUID(str(work_id)) for work_id in work_ids]
    names = approved_tropes(session, ids)
    return HoldoutTruth(
        work_ids=tuple(str(work_id) for work_id in ids),
        tropes={str(work_id): tuple(names.get(work_id, ())) for work_id in ids},
    )
