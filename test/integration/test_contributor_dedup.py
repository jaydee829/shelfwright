import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.db.legacy_styles import LegacyStyleRowsError
from agentic_librarian.db.models import Author, Edition, Narrator, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import contributor_dedup as cd
from test.integration.constraint_helpers import drop_unique_indexes, recreate_unique_indexes
from test.integration.legacy_style_tables import live_legacy_style_tables

pytestmark = pytest.mark.db_integration

# Migration 48e3762d6c0c (this branch) adds uq_narrators_name_lower — the legacy
# contributor_dedup logic these tests pin is only meaningful in the pre-constraint prod
# window (before that migration's dedup backfill + constraint land on a real deploy), and
# test_apply_merges_dup_narrators seeds a case-only narrator dup ("Travis Baldree" vs
# "travis baldree") that the live index now rejects. uq_authors_name_lower is untouched:
# the author test's seed ("Casualfarmer" vs "Casualfarmer ") differs by trailing whitespace,
# which lower() does not collapse, so it never violates that index.
_CONTRIBUTOR_DEDUP_UNIQUE_INDEX_NAMES = ["uq_narrators_name_lower"]


@pytest.fixture(autouse=True)
def _pre_constraint_schema(db_url):
    """Drop uq_narrators_name_lower for the duration of each test (the case-dup narrator
    seed must be insertable), then restore it — mirroring the dry-run -> approve -> apply ->
    `alembic upgrade head` sequence the legacy dedup logic actually ran under in prod."""
    engine = create_engine(db_url)
    with engine.begin() as conn:
        drop_unique_indexes(conn, _CONTRIBUTOR_DEDUP_UNIQUE_INDEX_NAMES)
    yield
    with engine.begin() as conn:
        recreate_unique_indexes(conn, _CONTRIBUTOR_DEDUP_UNIQUE_INDEX_NAMES)
    engine.dispose()


def test_apply_merges_dup_authors_preserving_distinct_roles(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Casualfarmer")
        a2 = Author(name="Casualfarmer ")  # trailing space -> dup
        w = Work(title="Beware of Chicken")
        session.add_all([a1, a2, w])
        session.flush()
        # same person, both as Author (true dup) -> collapses to one
        session.add(WorkContributor(work_id=w.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w.id, author_id=a2.id, role="Author"))
        # same person as Editor (distinct role) -> preserved
        session.add(WorkContributor(work_id=w.id, author_id=a2.id, role="Editor"))
        session.flush()

        cd.apply_contributor_changes(session)
        session.flush()

        assert session.query(Author).count() == 1
        survivor = session.query(Author).one()
        assert survivor.name == "Casualfarmer"  # best-cased survived
        roles = sorted(c.role for c in session.query(WorkContributor).filter_by(work_id=w.id).all())
        assert roles == ["Author", "Editor"]  # one Author (dedup) + Editor (preserved)


def test_apply_merges_dup_narrators(db_url):
    from agentic_librarian.db.models import Edition, Narrator, Work

    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        n1 = Narrator(name="Travis Baldree")
        n2 = Narrator(name="travis baldree")  # case dup
        w = Work(title="Narr Test")
        session.add_all([n1, n2, w])
        session.flush()
        e = Edition(work_id=w.id, format="audiobook", narrators=[n1, n2])
        session.add(e)
        session.flush()

        cd.apply_contributor_changes(session)
        session.flush()

        assert session.query(Narrator).count() == 1
        survivor = session.query(Narrator).one()
        assert survivor.name == "Travis Baldree"
        session.refresh(e)
        assert [n.id for n in e.narrators] == [survivor.id]  # link folded, no dup


# --- the retired legacy style tables (ADR-087), in their pre-migration shape --------------------------


@pytest.fixture
def legacy(db_url):
    with live_legacy_style_tables(db_url) as tables:
        yield tables


def _seed_author_pair(manager) -> dict:
    with manager.get_session() as session:
        survivor, loser = Author(name="Casualfarmer"), Author(name="Casualfarmer ")  # trailing space -> dup
        w = Work(title="Beware of Chicken")
        session.add_all([survivor, loser, w])
        session.flush()
        session.add(WorkContributor(work_id=w.id, author_id=survivor.id, role="Author"))
        session.add(WorkContributor(work_id=w.id, author_id=loser.id, role="Editor"))
        return {"survivor": survivor.id, "loser": loser.id, "table": "author_styles", "model": Author}


def _seed_narrator_pair(manager) -> dict:
    with manager.get_session() as session:
        survivor, loser = Narrator(name="Travis Baldree"), Narrator(name="travis baldree")  # case dup
        w = Work(title="Narr Test")
        session.add_all([survivor, loser, w])
        session.flush()
        session.add(Edition(work_id=w.id, format="audiobook", narrators=[loser]))
        return {"survivor": survivor.id, "loser": loser.id, "table": "narrator_styles", "model": Narrator}


def _contributor_snapshot(connection, legacy) -> dict[str, set]:
    def rows(sql: str) -> set:
        return {tuple(r) for r in connection.execute(text(sql))}

    return {
        "authors": rows("SELECT id, name FROM authors"),
        "narrators": rows("SELECT id, name FROM narrators"),
        "work_contributors": rows("SELECT work_id, author_id, role FROM work_contributors"),
        "edition_narrators": rows("SELECT edition_id, narrator_id FROM edition_narrators"),
        "author_scouted_style_tags": rows("SELECT author_id, vocabulary_id FROM author_scouted_style_tags"),
        "narrator_style_tags": rows("SELECT narrator_id, vocabulary_id FROM narrator_style_tags"),
        "style_scout_records": rows("SELECT id, author_id, narrator_id FROM style_scout_records"),
        **legacy.rows(connection),
    }


@pytest.mark.parametrize("seed", [_seed_author_pair, _seed_narrator_pair], ids=["author", "narrator"])
def test_apply_refuses_before_any_write_when_a_loser_has_a_live_legacy_style_row(db_url, legacy, seed):
    manager = DatabaseManager(db_url)
    seeded = seed(manager)
    with manager.get_session() as session:
        legacy.add(session, seeded["table"], seeded["loser"])

    with manager.get_session() as session:
        before = _contributor_snapshot(session, legacy)
        with pytest.raises(LegacyStyleRowsError, match=f"{seeded['table']}: 1"):
            cd.apply_contributor_changes(session)
        # Same transaction: not even the survivor's name clean-up is pending.
        assert not (session.new or session.dirty or session.deleted)
        assert _contributor_snapshot(session, legacy) == before
        session.rollback()
    with manager.get_session() as session:
        assert _contributor_snapshot(session, legacy) == before

    # As once the migration archives the tables: the merge then goes through (and leaves no
    # case duplicate for the autouse index recreate).
    with manager.get_session() as session:
        legacy.remove(session, seeded["table"], seeded["loser"])
    with manager.get_session() as session:
        assert len(cd.apply_contributor_changes(session)) == 1
    with manager.get_session() as session:
        assert session.get(seeded["model"], seeded["loser"]) is None


@pytest.mark.parametrize("seed", [_seed_author_pair, _seed_narrator_pair], ids=["author", "narrator"])
def test_apply_merges_when_only_the_survivor_has_a_legacy_style_row(db_url, legacy, seed):
    manager = DatabaseManager(db_url)
    seeded = seed(manager)
    with manager.get_session() as session:
        legacy.add(session, seeded["table"], seeded["survivor"])
    legacy_before = legacy.rows()

    with manager.get_session() as session:
        changes = cd.apply_contributor_changes(session)

    assert [c.kind for c in changes] == [seeded["model"].__name__.lower()]
    with manager.get_session() as session:
        assert session.get(seeded["model"], seeded["loser"]) is None
        if seeded["model"] is Author:
            links = {(wc.author_id, wc.role) for wc in session.query(WorkContributor).all()}
            assert links == {(seeded["survivor"], "Author"), (seeded["survivor"], "Editor")}
        else:
            links = {(r.narrator_id,) for r in session.execute(text("SELECT narrator_id FROM edition_narrators"))}
            assert links == {(seeded["survivor"],)}
    assert legacy.rows() == legacy_before  # the tool never writes the legacy tables
