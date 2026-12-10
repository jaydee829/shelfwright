import os

from sqlalchemy.orm import Session

from agentic_librarian.db.get_or_create import insert_or_requery
from agentic_librarian.db.models import Trope
from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding


class TropeManager:
    """Manages trope seeding, vectorization, and similarity deduplication."""

    def __init__(self, session: Session, api_key: str = None):
        self.session = session
        self._api_key = api_key or os.environ.get("GOOGLE_SEARCH_API_KEY")
        if not self._api_key:
            raise ValueError("Google API key not set for TropeManager.")
        self.model_name = EMBED_MODEL

    def _get_embedding(self, text: str) -> list[float]:
        """Fetch embedding from Gemini via the shared module-level client + cache (#101)."""
        return get_cached_embedding(self.model_name, text)

    def find_similar_trope(self, embedding: list[float], threshold: float = 0.85) -> Trope | None:
        """Find an existing trope with cosine similarity above threshold using SQL-level search."""
        max_distance = 1.0 - threshold

        similar_trope = (
            self.session.query(Trope)
            .filter(Trope.embedding.cosine_distance(embedding) <= max_distance)
            .order_by(Trope.embedding.cosine_distance(embedding))
            .first()
        )

        return similar_trope

    def standardize_trope(self, raw_tag: str, threshold: float = 0.85, description: str = None) -> Trope:
        """
        Maps a raw tag to a standardized Trope.
        Checks for exact name match first, then semantic similarity.
        Creates a new Trope if no match is found.
        """
        # 1. Exact Name Match
        existing = self.session.query(Trope).filter(Trope.name == raw_tag).first()
        if existing:
            if description and not existing.description:
                existing.description = description
            return existing

        # 2. Semantic Match
        embedding = self._get_embedding(raw_tag)
        similar = self.find_similar_trope(embedding, threshold=threshold)

        if similar:
            if description and not similar.description:
                similar.description = description
            return similar

        # 3. Create New (flushed so the caller gets a populated id; the caller commits)
        trope, created = self._insert_or_adopt(Trope(name=raw_tag, embedding=embedding, description=description))
        if not created and description and not trope.description:
            trope.description = description
        return trope

    def _insert_or_adopt(self, new_trope: Trope) -> tuple[Trope, bool]:
        """GH #137: insert a trope the caller's own lookup just missed; if a concurrent
        worker committed the same name first, adopt ITS row instead of raising.

        The callers' lookup-then-insert is not atomic, and `tropes.name` is unique. A bare
        flush would raise IntegrityError for the loser and abort its whole enclosing
        transaction — every write of that persist, not just this trope. The SAVEPOINT
        confines the failure to this one insert. Exact-name requery is correct here because
        the constraint is an exact-match unique on `name`.
        """
        name = new_trope.name
        return insert_or_requery(
            self.session,
            new_trope,
            lambda: self.session.query(Trope).filter(Trope.name == name).first(),
        )

    def get_or_create_fallback_trope(self, name: str) -> Trope:
        """Exact-name-only get-or-create for genre/mood fallback tags (#70): NEVER a semantic
        match — the 0.85 redirect is how mood tags like 'Dark' polluted real tropes
        ('The Dark Night of the Soul'). The slug trope still gets an embedding so
        genre/mood-as-trope matching keeps working; it just cannot land on a real trope."""
        # 1. Exact Name Match (do NOT update description — this is a slug tag, not a scout trope)
        existing = self.session.query(Trope).filter(Trope.name == name).first()
        if existing:
            return existing

        # 2. Create New — no semantic-similarity step, mirrors standardize_trope's creation
        # branch's flush discipline so the caller gets a populated id.
        embedding = self._get_embedding(name)
        trope, _created = self._insert_or_adopt(Trope(name=name, embedding=embedding))
        return trope
