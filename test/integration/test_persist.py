import pytest
from sqlalchemy import text

from agentic_librarian.db.legacy_styles import ARCHIVE_SCHEMA, LEGACY_STYLE_TABLES
from agentic_librarian.db.models import (
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    Edition,
    EditionStyleTag,
    NarratorStyleTag,
    StyleScoutRecord,
    Trope,
    Work,
    WorkStyleTag,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.trope_manager import TropeManager

# Keys a row scouted before GH #72 may still carry; persist must ignore them.
LEGACY_STYLE_KEYS = {
    "author_style": {"pacing": "brisk", "tone": "wry"},
    "work_style": {"perspective": "1st person", "differences": {"pacing": "fast"}},
    "narrator_styles": {"Ray Porter": {"voice_differentiation": "excellent"}},
}


def _legacy_style_row_counts(session) -> dict[str, int]:
    """Rows in every legacy style table, live or archived, wherever it exists."""
    counts = {}
    for schema in ("current_schema()", f"'{ARCHIVE_SCHEMA}'"):
        for table in LEGACY_STYLE_TABLES:
            qualified = session.execute(
                text(f"SELECT CAST(to_regclass(quote_ident({schema}) || '.' || :t) AS text)"), {"t": table}
            ).scalar()
            if qualified:
                counts[qualified] = session.execute(text(f"SELECT count(*) FROM {qualified}")).scalar()
    return counts


@pytest.mark.db_integration
@pytest.mark.parametrize("legacy", [{}, LEGACY_STYLE_KEYS], ids=["no-style-keys", "legacy-style-keys"])
def test_persist_enriched_work_creates_graph_and_nothing_style_related(db_url, monkeypatch, legacy):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key")
    dbm = DatabaseManager(db_url)
    row = {
        "Title": "Test Persisted Book",
        "Author_1": "Persist Author",
        "format": "audiobook",
        "skip_enrichment": False,
        "contributors": [{"name": "Persist Author", "role": "Author"}],
        "genres": ["Fantasy"],
        "moods": [],
        "enriched_tropes": [
            {
                "trope_name": "Chosen One",
                "description": "a chosen hero",
                "relevance_score": 0.9,
                "justification": "the hero is chosen",
            }
        ],
        "narrator_names": ["Ray Porter"],
        "audio_minutes": 600,
        "date_completed": None,
        **legacy,
    }
    embedded = []
    with dbm.get_session() as session:
        legacy_before = _legacy_style_row_counts(session)
        tm = TropeManager(session=session)
        monkeypatch.setattr(tm, "_get_embedding", lambda text: embedded.append(text) or [0.1] * 1536)
        work = persist_enriched_work(session, row, tm)
        session.commit()
        assert work is not None
        assert work.title == "Test Persisted Book"
    # The trope is the only text embedded: no style string reaches an embedding call.
    assert embedded == ["Chosen One"]

    with dbm.get_session() as session:
        w = session.query(Work).filter_by(title="Test Persisted Book").one()
        assert w.genres == ["Fantasy"]
        assert [(c.author.name, c.role) for c in w.contributors] == [("Persist Author", "Author")]
        edition = session.query(Edition).filter_by(work_id=w.id).one()
        assert (edition.format, edition.audio_minutes) == ("audiobook", 600)
        assert [n.name for n in edition.narrators] == ["Ray Porter"]
        links = session.query(WorkTrope).filter_by(work_id=w.id).all()
        assert [(link.relevance_score, link.justification) for link in links] == [(0.9, "the hero is chosen")]
        trope = session.get(Trope, links[0].trope_id)
        assert (trope.name, trope.description) == ("Chosen One", "a chosen hero")

        # Nothing style-related was written: no legacy row anywhere, and no style tag
        # (those come only from the evidence scout, in its own task).
        assert _legacy_style_row_counts(session) == legacy_before
        for model in (
            WorkStyleTag,
            AuthorScoutedStyleTag,
            AuthorStyleTag,
            NarratorStyleTag,
            EditionStyleTag,
            StyleScoutRecord,
        ):
            assert session.query(model).count() == 0, model.__name__
