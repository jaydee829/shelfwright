"""The title a book is stored under: without the series label that its links carry (GH #300, ADR-129).

An import writes a book's series into its title: "Fourth Wing (The Empyrean, #1)". The series is stored as data
(ADR-104), so the title need not say it again. Two callers: a NEW book is stored bare here, in the transaction that
stores its links; the books that were there before are changed by a reviewed tool (`etl/retitle.py`).

- WHEN A LABEL MAY GO is the screen's rule, `display.title_without_label`, and no second one.
- NO TWO BOOKS OF ONE AUTHOR BECOME ONE TITLE. The label stays when another work of one of the book's
  contributors already has the bare title, by the rule the lookup takes two titles for one book
  (`two_phase.other_works_titled`): the lookup, the "already read" check and the deep pass all go by title and
  author, and could no longer tell the two apart.
- `import_rows.raw_title`, the reader's own upload, is never changed.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from agentic_librarian.core.titles import without_invisible
from agentic_librarian.db.models import Work
from agentic_librarian.pitches.title_match import without_series_label
from agentic_librarian.series import service
from agentic_librarian.series.display import LinkRow, read_links, title_without_label

logger = logging.getLogger(__name__)


def tidy(title: str) -> str:
    """`title` with no space at either end, no two in a row, and no character that cannot be seen
    (`core.titles.without_invisible`)."""
    return " ".join(without_invisible(title).split())


def bare_title(title: str, links: Sequence[LinkRow]) -> str | None:
    """`title` as it is stored once its label may go (`display.title_without_label`), or None when it keeps it."""
    bare = title_without_label(title, links)
    return None if bare is None else tidy(bare) or None


def series_names(session: Session, work_id: UUID) -> list[str]:
    """Every name of every series the book is in: as shown, and the folded ones it goes by. None where the links
    cannot be read (`service.links_can_be_read`)."""
    if not service.links_can_be_read(session):
        return []
    links = read_links(session, [work_id])[work_id]
    return [name for link in links for name in (link.name, link.match_key, *link.alias_keys)]


def shorten_new_title(session: Session, work: Work) -> bool:
    """Drop the label of a work just created, when the links just stored for it carry it. The caller owns the
    transaction, and holds the book's creation lock (`two_phase._creation_lock_keys`: the bare title is one of
    its keys, so nobody can be storing a book under it).

    Returns:
        Whether the title was changed. A title with no label costs no statement.
    """
    from agentic_librarian.enrichment import two_phase  # it imports etl.persist, which imports this package

    # The writer has said so in the log when it could not store the links.
    if without_series_label(work.title) is None or not service.links_can_be_read(session):
        return False
    bare = bare_title(work.title, read_links(session, [work.id])[work.id])
    if bare is None:
        return False
    if two_phase.other_works_titled(session, work.id, bare):
        logger.info("work %s keeps the series label in its title: another work of its author has the title", work.id)
        return False
    work.title = bare
    session.flush()
    return True
