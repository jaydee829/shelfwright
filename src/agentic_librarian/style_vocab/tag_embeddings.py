"""Embeddings of the vocabulary's tags (GH #72; ADR-076).

A tag is embedded as "field: Tag — definition", with the model and task type every other
stored vector uses, and the vector is cached in `style_vocabulary.embedding`. Their one
read-side use is mapping a reader's free-text style request to the nearest tag
(`reads.map_targets`). Distance never links, merges or aliases anything.

INVARIANT: every approved tag gets an embedding. Ways in, one write path
(`service.store_tag_embeddings`, which never overwrites):

* `fill_missing`, called right after every accept (the owner's `decide`, the
  discriminator's) once the decision has committed, and at the start of every discriminator
  run as a safety net for anything another path left unembedded;
* the operator command `scripts/embed_style_vocabulary.py`, run after deploy and after any
  MIGRATION that inserts or approves tags (a migration cannot call the embedder);
* `ensure_book_tag_embeddings`, called by the search tools before they open their session.
  It does nothing until a work is tagged, so it cannot fire before the catalog re-scout,
  and afterwards it fills whatever the others have not.

A failed embedding never undoes or blocks an approval (ADR-085 amendment, 2026-12-14): the
tag stays approved without an embedding, a warning names it and the command that fills it,
and the next discriminator run retries it.

No embedding call is made while a database session is open (GH #123).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab import reads, service
from agentic_librarian.style_vocab.service import UnembeddedTag

logger = logging.getLogger(__name__)

Embedder = Callable[[str], Sequence[float]]

# One fill per process at a time. A request that finds a fill running does not wait for it:
# its styles take no part in that one search.
_fill_lock = threading.Lock()

# The fill on first use runs inside a reader's request, so it may not take long: when the
# budget runs out before every tag is embedded, nothing is stored and the request's styles
# take no part in it. The embedder caches by text, so the next request starts where this one
# stopped and the fill completes over a few requests. The budget is checked between calls:
# it cannot cut short one call that hangs, which is bounded by the embedder's own timeout.
FILL_BUDGET_SECONDS = 15.0


class FillBudgetError(TimeoutError):
    """The first-use fill ran out of time before every tag was embedded."""


def embedding_text(field: str, name: str, definition: str | None) -> str:
    """The text a tag is embedded as. Short and built one way, so two tags are compared as
    tags and never as paragraphs."""
    definition = (definition or "").strip()
    return f"{field}: {name} — {definition}" if definition else f"{field}: {name}"


def pending(db_manager: DatabaseManager, scope: str | None = None) -> list[UnembeddedTag]:
    """Approved tags with no stored embedding."""
    with db_manager.get_session() as session:
        return service.tags_without_embedding(session, scope)


def embed_and_store(db_manager: DatabaseManager, tags: Sequence[UnembeddedTag], embed: Embedder) -> int:
    """Embed ``tags`` (no session open), then store the vectors in one transaction.

    All or nothing: if any tag fails to embed, nothing is stored, so the vocabulary is never
    left partly embedded by this call.

    Returns:
        How many tags this call gave an embedding (a tag another process filled meanwhile is
        not counted and not overwritten).
    """
    vectors: dict[UUID, Sequence[float]] = {
        tag.id: embed(embedding_text(tag.field, tag.name, tag.definition)) for tag in tags
    }
    if not vectors:
        return 0
    with db_manager.get_session() as session:
        return service.store_tag_embeddings(session, vectors)


BACKFILL_COMMAND = "python scripts/embed_style_vocabulary.py --apply"


@dataclass(frozen=True)
class FillResult:
    """What `fill_missing` did.

    Attributes:
        embedded: Tags this call gave an embedding.
        left: ``scope/field: Name`` of each tag it found unembedded and could not embed.
        error: The failure, as ``Type: message``; None when there was none.
    """

    embedded: int = 0
    left: tuple[str, ...] = ()
    error: str | None = None


def _label(tag: UnembeddedTag) -> str:
    return f"{tag.entity}/{tag.field}: {tag.name}"


def fill_missing(db_manager: DatabaseManager, embed: Embedder, *, ids: Sequence[UUID] | None = None) -> FillResult:
    """Embed the approved tags that have no embedding (all, or only ``ids``). Never raises.

    For callers whose approval has already committed: a failure is logged as a warning and
    returned, not raised. The embedder is not called again after its first failure (a missing
    key or an exhausted quota would fail every call); what was embedded before it is stored.

    Args:
        db_manager: The database.
        embed: The embedder; called with no session open.
        ids: Only these vocabulary rows; None for every approved tag.

    Returns:
        How many were embedded, which were left without an embedding, and why.
    """
    try:
        with db_manager.get_session() as session:
            tags = service.tags_without_embedding(session, ids=ids)
    except Exception as error:  # noqa: BLE001 - see the docstring: report, never raise
        reason = f"{type(error).__name__}: {error}"
        logger.warning("could not read the style tags without an embedding: %s", reason)
        return FillResult(error=reason)
    vectors: dict[UUID, Sequence[float]] = {}
    error_text = None
    for tag in tags:
        try:
            vectors[tag.id] = embed(embedding_text(tag.field, tag.name, tag.definition))
        except Exception as error:  # noqa: BLE001
            error_text = f"{type(error).__name__}: {error}"
            break
    written = 0
    if vectors:
        try:
            with db_manager.get_session() as session:
                written = service.store_tag_embeddings(session, vectors)
        except Exception as error:  # noqa: BLE001
            error_text = f"{type(error).__name__}: {error}"
            vectors = {}
    left = tuple(_label(tag) for tag in tags if tag.id not in vectors)
    if left:
        logger.warning(
            "%d approved style tag(s) left without an embedding (%s): %s. `%s` fills them; "
            "the next discriminator run retries them.",
            len(left),
            error_text,
            ", ".join(left),
            BACKFILL_COMMAND,
        )
    return FillResult(embedded=written, left=left, error=error_text)


def ensure_book_tag_embeddings(
    db_manager: DatabaseManager,
    embed: Embedder,
    *,
    budget_seconds: float = FILL_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Fill missing book-tag embeddings, if any work is tagged. Never raises.

    A missing key, a quota error, a database error or running out of `budget_seconds` is
    logged and swallowed: the caller's style request then cannot be mapped to tags and its
    styles take no part in that search.

    Returns:
        How many tags were embedded and stored by this call.
    """
    if not _fill_lock.acquire(blocking=False):
        return 0
    try:
        with db_manager.get_session() as session:
            if not reads.any_tagged_work(session):
                return 0
            tags = service.tags_without_embedding(session, reads.BOOK_SCOPE)
        if not tags:
            return 0
        deadline = clock() + budget_seconds

        def embed_within_budget(text: str) -> Sequence[float]:
            if clock() > deadline:
                raise FillBudgetError(f"style tag fill exceeded {budget_seconds}s")
            return embed(text)

        written = embed_and_store(db_manager, tags, embed_within_budget)
        logger.info("embedded %d style tag(s) on first use", written)
        return written
    except Exception:  # noqa: BLE001 - search must degrade (styles unmatched), not fail
        logger.warning("could not embed the style tags; style requests go unmatched", exc_info=True)
        return 0
    finally:
        _fill_lock.release()


def main(
    argv: Sequence[str] | None = None, *, db_manager: DatabaseManager | None = None, embed: Embedder | None = None
) -> int:
    """Operator command: embed the approved tags that have no embedding.

    Without ``--apply`` it only reports what it would embed. With it, every pending tag is
    embedded and the vectors are stored in one transaction; a failure stores nothing and
    the command can simply be run again. A tag that already has an embedding is never
    touched, so a second run embeds nothing.

    Args:
        argv: Command-line arguments; defaults to the process's.
        db_manager: Database to use; defaults to the configured one (DATABASE_URL).
        embed: Embedder; defaults to the application's embedding model.

    Returns:
        Process exit status: 0 when no approved tag is left without an embedding (or on a
        dry run), 1 otherwise.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Embed the approved style tags that have no embedding.")
    parser.add_argument("--apply", action="store_true", help="embed and store; without it, only report")
    parser.add_argument("--scope", choices=["book", "narrator", "edition"], help="one vocabulary scope; default all")
    args = parser.parse_args(argv)

    db_manager = db_manager or DatabaseManager()
    tags = pending(db_manager, args.scope)
    by_scope: dict[str, int] = {}
    for tag in tags:
        by_scope[tag.entity] = by_scope.get(tag.entity, 0) + 1
    summary = ", ".join(f"{scope}: {count}" for scope, count in sorted(by_scope.items())) or "none"
    print(f"approved tags without an embedding: {len(tags)} ({summary})")
    for tag in tags[:3]:
        print(f"  e.g. {embedding_text(tag.field, tag.name, tag.definition)!r}")
    if not args.apply:
        print(f"dry run: nothing embedded. --apply makes {len(tags)} embedding call(s).")
        return 0
    if embed is None:
        from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding

        def embed(text: str) -> Sequence[float]:
            return get_cached_embedding(EMBED_MODEL, text)

    from agentic_librarian.style_vocab.trial import capture_usage

    # An operator run has no signed-in user, so a `usage` row cannot be written: each call
    # would log a warning with a traceback (151 of them in the 2026-12 prod run).
    with capture_usage():
        written = embed_and_store(db_manager, tags, embed)
    left = len(pending(db_manager, args.scope))
    print(f"embedded and stored: {written}; still without an embedding: {left}")
    return 0 if left == 0 else 1
