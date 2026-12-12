"""Embeddings of the vocabulary's tags (GH #72; ADR-076).

A tag is embedded as "field: Tag — definition", with the model and task type every other
stored vector uses, and the vector is cached in `style_vocabulary.embedding`. Their one
read-side use is mapping a reader's free-text style request to the nearest tag
(`reads.map_targets`). Distance never links, merges or aliases anything.

Two ways in, one write path (`service.store_tag_embeddings`, which never overwrites):

* the operator command `scripts/embed_style_vocabulary.py`, the planned way, run once
  after deploy and after any vocabulary change;
* `ensure_book_tag_embeddings`, called by the search tools before they open their session.
  It does nothing until a work is tagged, so it cannot fire before the catalog re-scout,
  and afterwards it fills whatever the operator command has not.

No embedding call is made while a database session is open (GH #123).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from uuid import UUID

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab import reads, service
from agentic_librarian.style_vocab.service import UnembeddedTag

logger = logging.getLogger(__name__)

Embedder = Callable[[str], Sequence[float]]

# One fill per process at a time. A request that finds a fill running does not wait for it:
# it maps its styles on the legacy arm this once.
_fill_lock = threading.Lock()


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


def ensure_book_tag_embeddings(db_manager: DatabaseManager, embed: Embedder) -> int:
    """Fill missing book-tag embeddings, if any work is tagged. Never raises.

    A missing key, a quota error or a database error is logged and swallowed: the caller's
    style request then cannot be mapped to tags and is answered by the legacy arm.

    Returns:
        How many tags were embedded by this call.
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
        written = embed_and_store(db_manager, tags, embed)
        logger.info("embedded %d style tag(s) on first use", written)
        return written
    except Exception:  # noqa: BLE001 - search must degrade to the legacy arm, not fail
        logger.warning("could not embed the style tags; style requests use the legacy arm", exc_info=True)
        return 0
    finally:
        _fill_lock.release()
