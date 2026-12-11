import pytest

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.style_manager import StyleManager
from agentic_librarian.scouts.trope_manager import TropeManager


@pytest.mark.db_integration
def test_persist_tolerates_dict_style_value(db_url, monkeypatch):
    # Regression (REC-021): a work_style attribute whose value is a dict must not crash persistence.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        tm = TropeManager(session=session)
        sm = StyleManager(session=session)
        from agentic_librarian.db.models import Style

        monkeypatch.setattr(
            sm, "standardize_style", lambda raw, category, threshold=0.85: Style(name=raw, category=category)
        )
        row = {
            "Title": "Dict Style Book",
            "Author_1": "Some Author",
            "format": "ebook",
            "skip_enrichment": False,
            "date_completed": None,
            "contributors": [{"name": "Some Author", "role": "Author"}],
            "work_style": {"perspective": "1st person", "differences": {"pacing": "fast"}},
        }
        work = persist_enriched_work(session, row, tm, sm)
        session.flush()
        assert work is not None and work.title == "Dict Style Book"

        # The valid scalar attribute persists; the dict-valued "differences" is skipped by the guard.
        from agentic_librarian.db.models import WorkStyle

        attr_types = {ws.attribute_type for ws in session.query(WorkStyle).filter_by(work_id=work.id).all()}
        assert "perspective" in attr_types
        assert "differences" not in attr_types


@pytest.mark.db_integration
def test_persist_tolerates_nan_narrator_fields(db_url, monkeypatch):
    # Regression: pandas fills narrator_names/narrator_styles with NaN (float) for rows that lack them
    # (e.g. a skip_enrichment row mixed with audiobook rows in the same partition DataFrame). Persist
    # must coerce non-list/dict to empty rather than crash on `for n_name in narrator_names`.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        tm = TropeManager(session=session)
        sm = StyleManager(session=session)
        row = {
            "Title": "NaN Narrator Book",
            "Author_1": "Nan Author",
            "format": "hardcover",
            "skip_enrichment": True,
            "date_completed": None,
            "contributors": [{"name": "Nan Author", "role": "Author"}],
            "narrator_names": float("nan"),
            "narrator_styles": float("nan"),
        }
        work = persist_enriched_work(session, row, tm, sm)
        session.flush()
        assert work is not None and work.title == "NaN Narrator Book"


@pytest.mark.db_integration
def test_persist_tolerates_nan_enrichment_fields(db_url, monkeypatch):
    # Regression (PR #27 review, gemini-code-assist): with skip_enrichment=False, the enrichment
    # columns enriched_tropes/genres/moods arriving as pandas NaN (float) must not crash with
    # 'float object is not iterable', and the scalar columns original_publication_year/user_rating/
    # publication_date/page_count as NaN must not raise DatatypeMismatch on the typed columns.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        tm = TropeManager(session=session)
        sm = StyleManager(session=session)
        row = {
            "Title": "NaN Enrichment Book",
            "Author_1": "Nan Enrich Author",
            "format": "ebook",
            "skip_enrichment": False,
            "date_completed": None,
            "contributors": [{"name": "Nan Enrich Author", "role": "Author"}],
            "enriched_tropes": float("nan"),
            "genres": float("nan"),
            "moods": float("nan"),
            "original_publication_year": float("nan"),
            "user_rating": float("nan"),
            "publication_date": float("nan"),
            "page_count": float("nan"),
        }
        work = persist_enriched_work(session, row, tm, sm)
        session.flush()
        assert work is not None and work.title == "NaN Enrichment Book"
        # Scalars coerced to NULL, not NaN.
        assert work.original_publication_year is None
        assert work.genres == []


@pytest.mark.db_integration
def test_persist_skips_nameless_contributors(db_url, monkeypatch):
    # Regression: malformed scout output can include a contributor with a None/blank name. Inserting
    # it violates the authors.name NOT NULL constraint and crashes the partition. Persist must skip
    # nameless contributors and still create the work from the valid ones.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        tm = TropeManager(session=session)
        sm = StyleManager(session=session)
        row = {
            "Title": "Nameless Contributor Book",
            "Author_1": "Real Author",
            "format": "audiobook",
            "skip_enrichment": True,
            "date_completed": None,
            "contributors": [
                {"name": None, "role": "Author"},
                {"name": "Real Author", "role": "Author"},
                {"name": "   ", "role": "Narrator"},
            ],
        }
        work = persist_enriched_work(session, row, tm, sm)
        session.flush()
        assert work is not None and work.title == "Nameless Contributor Book"
        names = [c.author.name for c in work.contributors]
        assert names == ["Real Author"]  # the None and blank contributors are skipped


@pytest.mark.db_integration
def test_persist_defaults_blank_or_invalid_role_to_author(db_url, monkeypatch):
    # Regression (PR #30 review, gemini-code-assist): a whitespace-only role is truthy, so
    # `role or "Author"` would persist it as-is — a malformed role value in work_contributors.
    # Non-string roles from malformed scout output must also fall back to "Author"; a valid
    # role keeps its stripped value.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        tm = TropeManager(session=session)
        sm = StyleManager(session=session)
        row = {
            "Title": "Blank Role Book",
            "Author_1": "Whitespace Role Author",
            "format": "ebook",
            "skip_enrichment": True,
            "date_completed": None,
            "contributors": [
                {"name": "Whitespace Role Author", "role": "   "},
                {"name": "Padded Role Editor", "role": " Editor "},
                {"name": "Numeric Role Author", "role": 7},
            ],
        }
        work = persist_enriched_work(session, row, tm, sm)
        session.flush()
        assert work is not None and work.title == "Blank Role Book"
        roles = {c.author.name: c.role for c in work.contributors}
        assert roles == {
            "Whitespace Role Author": "Author",
            "Padded Role Editor": "Editor",
            "Numeric Role Author": "Author",
        }


# --- GH #81: an edition is only ever created with a canonical format. ---


def _persist_edition(session, monkeypatch, *, work_id, fmt, isbn_13):
    from agentic_librarian.etl.persist import merge_edition_and_narrators

    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    edition = merge_edition_and_narrators(
        session, work_id=work_id, fmt=fmt, isbn_13=isbn_13, style_manager=StyleManager(session=session)
    )
    session.flush()
    return edition


def _editions(session, work_id) -> dict[str | None, str | None]:
    from agentic_librarian.db.models import Edition

    return {e.format: e.isbn_13 for e in session.query(Edition).filter_by(work_id=work_id).all()}


@pytest.mark.db_integration
@pytest.mark.parametrize(
    ("existing", "given", "expected"),
    [
        # Nothing there: the edition is created under the collapsed format.
        ([], "e-book", {"ebook": "9780000000001"}),
        ([], "Trade Paperback", {"paperback": "9780000000001"}),
        ([], "hardcover", {"hardcover": "9780000000001"}),
        # The canonical edition exists: a variant updates it instead of adding a sibling.
        (["ebook"], "e-book", {"ebook": "9780000000001"}),
        (["ebook"], "Kindle Edition", {"ebook": "9780000000001"}),
        # An existing edition with no format is found by its exact value and updated, never
        # recreated.
        ([None], None, {None: "9780000000001"}),
    ],
)
def test_merge_edition_creates_only_canonical_formats(db_url, monkeypatch, existing, given, expected):
    _assert_merge_edition(db_url, monkeypatch, existing, given, expected)


@pytest.fixture
def schema_before_the_format_checks(db_url):
    """The schema before migration f6a7b8c9d0e1, where an edition can still hold a spelling
    the CHECK constraint now refuses (a database between the #81 deploy and its cleanup)."""
    from sqlalchemy import create_engine

    from test.integration.constraint_helpers import drop_format_checks, restore_format_checks

    engine = create_engine(db_url)
    with engine.begin() as connection:
        drop_format_checks(connection)
    yield
    with engine.begin() as connection:
        restore_format_checks(connection)
    engine.dispose()


@pytest.mark.db_integration
@pytest.mark.parametrize(
    ("existing", "given", "expected"),
    [
        # A pass that read a pre-cleanup spelling off an existing edition still updates that row.
        (["e-book"], "e-book", {"e-book": "9780000000001"}),
        (["ebook", "e-book"], "e-book", {"ebook": None, "e-book": "9780000000001"}),
        # The same holds for an existing edition the vocabulary cannot map.
        (["Unknown"], "Unknown", {"Unknown": "9780000000001"}),
    ],
)
def test_merge_edition_updates_an_existing_pre_cleanup_edition_in_place(
    db_url, monkeypatch, schema_before_the_format_checks, existing, given, expected
):
    _assert_merge_edition(db_url, monkeypatch, existing, given, expected)


def _assert_merge_edition(db_url, monkeypatch, existing, given, expected):
    from agentic_librarian.db.models import Edition, Work

    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        work = Work(title="Format Variants")
        session.add(work)
        session.flush()
        session.add_all([Edition(work_id=work.id, format=fmt) for fmt in existing])
        session.flush()

        edition = _persist_edition(session, monkeypatch, work_id=work.id, fmt=given, isbn_13="9780000000001")

        assert _editions(session, work.id) == expected
        assert edition.isbn_13 == "9780000000001"
    dbm.engine.dispose()


@pytest.mark.db_integration
@pytest.mark.parametrize("given", ["Unknown", "graphic novel", "", None])
@pytest.mark.parametrize("existing", [[], ["ebook"]], ids=["no_editions", "another_edition"])
def test_merge_edition_refuses_to_create_an_edition_outside_the_four(db_url, monkeypatch, existing, given):
    """The last line of defence: whatever a caller let through, no edition is created under
    a format the catalog does not store, and no narrator is created on the way."""
    from agentic_librarian.core.formats import UnknownFormatError
    from agentic_librarian.db.models import Edition, Narrator, Work
    from agentic_librarian.etl.persist import merge_edition_and_narrators

    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        work = Work(title="Format Refused")
        session.add(work)
        session.flush()
        session.add_all([Edition(work_id=work.id, format=fmt) for fmt in existing])
        session.flush()

        with pytest.raises(UnknownFormatError, match="format must be one of ebook, audiobook, paperback, hardcover"):
            merge_edition_and_narrators(
                session,
                work_id=work.id,
                fmt=given,
                isbn_13="9780000000001",
                narrator_names=["An Invented Narrator"],
                style_manager=StyleManager(session=session),
            )
        session.flush()

        assert _editions(session, work.id) == dict.fromkeys(existing)
        assert session.query(Narrator).count() == 0
    dbm.engine.dispose()
