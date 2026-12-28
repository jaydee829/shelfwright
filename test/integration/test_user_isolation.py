"""Per-user isolation through the MCP tools (Lift 1, ADR-048): under as_user(A) a tool
must see only A's rows; with no context every scoped tool fails CLOSED; and no tool
schema may expose a user_id parameter for the LLM to inject."""

import asyncio
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user, current_user_id
from agentic_librarian.db.models import Author as AuthorModel
from agentic_librarian.db.models import (
    Edition,
    ReadingHistory,
    Series,
    Suggestions,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkSeries,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server as mcp_server

pytestmark = pytest.mark.db_integration

FRIEND_ID = UUID("00000000-0000-4000-8000-000000000002")


@pytest.fixture()
def scoped_db(db_url):
    """Point the MCP module at the test DB; seed one work read by BOTH users."""
    manager = DatabaseManager(db_url)
    original = mcp_server.db_manager
    mcp_server.set_db_manager(manager)
    with manager.get_session() as session:
        session.add(User(id=FRIEND_ID, email="friend@example.com"))
        author = AuthorModel(name="Frank Herbert")
        work = Work(title="Dune", contributors=[WorkContributor(author=author, role="Author")])
        edition = Edition(work=work, format="ebook")
        session.add_all([author, work, edition])
        session.flush()
        session.add(
            ReadingHistory(
                edition_id=edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2020, 1, 1), user_rating=5
            )
        )
        session.add(
            ReadingHistory(edition_id=edition.id, user_id=FRIEND_ID, date_completed=date(2024, 6, 1), user_rating=3)
        )
        session.add(
            Suggestions(
                work_id=work.id,
                user_id=DEFAULT_USER_ID,
                justification="for me",
                suggested_at=datetime(2026, 6, 2, tzinfo=UTC),  # NEWEST — an unscoped .first() would pick THIS
            )
        )
        session.add(
            Suggestions(
                work_id=work.id,
                user_id=FRIEND_ID,
                justification="for friend",
                suggested_at=datetime(2026, 6, 1, tzinfo=UTC),
            )
        )
        # A second work read ONLY by the default user, carrying a trope — proves
        # trope preferences aggregate over MY history, not everyone's.
        solo_work = Work(title="Solo Book", contributors=[WorkContributor(author=author, role="Author")])
        solo_edition = Edition(work=solo_work, format="ebook")
        trope = Trope(name="Found Family")
        session.add_all([solo_work, solo_edition, trope])
        session.flush()
        session.add(WorkTrope(work_id=solo_work.id, trope_id=trope.id, justification="evidence"))
        session.add(
            ReadingHistory(edition_id=solo_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2021, 3, 3))
        )
        session.flush()
        work_id = str(work.id)
    yield work_id
    mcp_server.set_db_manager(original)


def test_check_reading_history_sees_only_my_rows(scoped_db):
    with as_user(DEFAULT_USER_ID):
        mine = mcp_server.check_reading_history("Dune", "Frank Herbert")
    assert mine["date_completed"] == "2020-01-01"  # NOT the friend's newer 2024 read
    with as_user(FRIEND_ID):
        theirs = mcp_server.check_reading_history("Dune", "Frank Herbert")
    assert theirs["date_completed"] == "2024-06-01"


def _pitch_statuses(manager) -> dict:
    with manager.get_session() as session:
        return {row.justification: row.status for row in session.query(Suggestions).all()}


def test_update_suggestion_status_cannot_touch_other_users(scoped_db):
    with as_user(FRIEND_ID):
        result = mcp_server.update_suggestion_status(scoped_db, "Dismissed", "Dune")
    assert result.startswith("Marked 'Dune'"), result  # positive: found THEIR OWN row
    # the DEFAULT user's (newer) pitch must be untouched — an unscoped "latest pitch"
    # lookup would have dismissed it instead (mutation-proven test design)
    assert _pitch_statuses(mcp_server.db_manager) == {"for me": "Suggested", "for friend": "Dismissed"}


def test_recall_and_exclusion_are_isolated(scoped_db):
    with as_user(FRIEND_ID):
        mcp_server.update_suggestion_status(scoped_db, "Dismissed", "Dune")
        theirs = mcp_server.recall_pitches("")
        assert mcp_server.get_excluded_work_ids() == {scoped_db}  # dismissed: no expiry
    with as_user(DEFAULT_USER_ID):
        mine = mcp_server.recall_pitches("")
        assert mcp_server.get_excluded_work_ids() == set()  # my pitch is from June: past the cooldown
    assert [(p["justification"], p["status"]) for p in theirs] == [("for friend", "dismissed")]
    assert [(p["justification"], p["status"]) for p in mine] == [("for me", "pitched")]


def test_save_to_read_and_get_to_read_list_are_isolated(scoped_db):
    with as_user(FRIEND_ID):
        assert mcp_server.save_to_read(scoped_db, "Dune").startswith("Saved")
        theirs = mcp_server.get_to_read_list([], [])
    with as_user(DEFAULT_USER_ID):
        mine = mcp_server.get_to_read_list([], [])
    assert [(e["title"], e["justification"]) for e in theirs] == [("Dune", "for friend")]  # linked to THEIR pitch
    assert mine == []


def test_present_recommendations_is_isolated(scoped_db):
    with as_user(FRIEND_ID):
        out = mcp_server.present_recommendations(
            [{"work_id": scoped_db, "title": "Dune", "justification": "again, for friend"}]
        )
    assert [p["work_id"] for p in out["presented"]] == [scoped_db]
    with mcp_server.db_manager.get_session() as session:
        rows = {r.user_id: r.justification for r in session.query(Suggestions).all()}
    assert rows == {DEFAULT_USER_ID: "for me", FRIEND_ID: "again, for friend"}


def test_a_series_volume_is_judged_by_the_readers_own_history(scoped_db):
    """GH #300: my friend's reads must neither hold a book back from me nor let one through."""
    with mcp_server.db_manager.get_session() as session:
        dune = session.query(Work).filter_by(title="Dune").one()
        author = session.query(AuthorModel).filter_by(name="Frank Herbert").one()
        works = {
            title: Work(title=title, contributors=[WorkContributor(author=author, role="Author")])
            for title in ("Dune Messiah", "Children of Dune")
        }
        series = Series(name="Dune", match_key="dune")
        session.add_all([series, *works.values()])
        session.flush()
        for place, work in enumerate((dune, *works.values()), start=1):
            session.add(WorkSeries(work_id=work.id, series_id=series.id, position=place, source="hardcover"))
        messiah = Edition(work_id=works["Dune Messiah"].id, format="ebook")
        session.add(messiah)
        session.flush()
        session.add(ReadingHistory(edition_id=messiah.id, user_id=FRIEND_ID, date_completed=date(2024, 7, 1)))
        third = str(works["Children of Dune"].id)
    pick = {"work_id": third, "title": "Children of Dune", "justification": "It closes the first arc."}
    with as_user(FRIEND_ID):
        theirs = mcp_server.present_recommendations_in_order([pick])
    with as_user(DEFAULT_USER_ID):
        mine = mcp_server.present_recommendations_in_order([pick])
    assert ([p["work_id"] for p in theirs["presented"]], theirs["refused"]) == ([third], [])
    assert (mine["presented"], [r["reason"] for r in mine["refused"]]) == ([], ["later_volume"])
    assert "volume 2, 'Dune Messiah'" in mine["refused"][0]["message"]


def test_get_user_trope_preferences_scoped(scoped_db):
    # 'Found Family' is attached to a work read ONLY by the default user.
    with as_user(DEFAULT_USER_ID):
        assert "Found Family" in mcp_server.get_user_trope_preferences()
    with as_user(FRIEND_ID):
        assert "Found Family" not in mcp_server.get_user_trope_preferences()


def test_get_reader_profile_scoped(scoped_db):
    """GH #258: my profile is built from my rows and my ratings only. Dune is read by both
    readers, rated 5 by me and 3 by the friend; 'Solo Book' is mine alone and unrated."""
    with mcp_server.db_manager.get_session() as session:
        chosen = Trope(name="Chosen One")
        session.add(chosen)
        session.flush()
        session.add(WorkTrope(work_id=UUID(scoped_db), trope_id=chosen.id, justification="evidence"))
    with as_user(DEFAULT_USER_ID):
        mine = mcp_server.get_reader_profile()
    with as_user(FRIEND_ID):
        theirs = mcp_server.get_reader_profile()
    # My baseline is (5 + 3 for the unrated book) / 2 = 4, so my 5 on Dune is "liked". The
    # friend's 3 on the same book is their only rating, hence their baseline: neither liked
    # nor rated low. Either reader's rating leaking into the other's profile changes a count.
    assert (mine["books_read"], mine["books_rated"]) == (2, 1)
    assert sorted(mine["tropes"], key=lambda entry: entry["trope"]) == [
        {"trope": "Chosen One", "books": 1, "liked": 1, "rated_low": 0},
        {"trope": "Found Family", "books": 1, "liked": 0, "rated_low": 0},
    ]
    assert (theirs["books_read"], theirs["books_rated"]) == (1, 1)
    assert theirs["tropes"] == [{"trope": "Chosen One", "books": 1, "liked": 0, "rated_low": 0}]
    assert (mine["basis"], theirs["basis"]) == ("thin", "thin")


def test_add_book_duplicate_guard_is_per_user(scoped_db):
    """A friend logging a book on the SAME date the operator read it is NOT a duplicate
    (review finding: reads that gate writes must be user-scoped too)."""
    with as_user(FRIEND_ID):
        result = mcp_server.add_book_to_history("Dune", "Frank Herbert", date_completed="2020-01-01")
    assert result.startswith("Added"), result
    assert "read #2" in result  # friend already has the 2024 read — count is per-user


def test_scoped_tools_fail_closed_without_context(scoped_db):
    token = current_user_id.set(None)
    try:
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.check_reading_history("Dune", "Frank Herbert")
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.get_to_read_list([], [])
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.recall_pitches("anything")
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.save_to_read(str(uuid4()), "Dune")
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.present_recommendations([{"work_id": str(uuid4()), "title": "Dune", "justification": "j"}])
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.get_excluded_work_ids()
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.get_user_trope_preferences()
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.get_reader_profile()
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.update_suggestion_status(str(uuid4()), "Dismissed", "Dune")
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.log_suggestion(str(uuid4()), "c", "j")
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.update_reading_status("Dune", "Frank Herbert", "read")
        with pytest.raises(RuntimeError, match="No user identity"):
            mcp_server.add_book_to_history("Dune", "Frank Herbert", date_completed="2019-01-01")
    finally:
        current_user_id.reset(token)


def test_no_tool_schema_exposes_user_id():
    """SEC-001 extension: the LLM must never see a user_id parameter to inject into."""
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert tools, "expected the MCP server to expose tools"
    # Guards against a vacuous pass if the schema attribute is renamed again (mcp 1.x inputSchema -> 2.x input_schema).
    assert any((tool.input_schema or {}).get("properties") for tool in tools), "no tool schema has properties"
    for tool in tools:
        properties = (tool.input_schema or {}).get("properties", {})
        assert "user_id" not in properties, f"{tool.name} exposes user_id to the LLM"


def test_check_reading_history_unread_when_only_friend_read_it(scoped_db):
    """Presence must not leak: if only the friend read it, I see Unread."""
    with as_user(FRIEND_ID):
        result = mcp_server.check_reading_history("Solo Book", "Frank Herbert")
    assert result["status"] == "Unread"
