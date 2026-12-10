"""GH #137: two workers racing to create the SAME trope (or style) must both end up linked
to ONE row — the loser adopts the winner's.

Unlike test_constraint_backstops.py (sequential double-insert), these drive a REAL
interleave on two connections: the winner inserts and holds its transaction open, the
loser runs on a thread until Postgres reports it blocked on the winner's uncommitted
unique-index entry, and only then is the winner released. That is the exact window
Cloud Tasks' concurrent enrichments hit, and it is deterministic (no sleeps deciding the
outcome — the pg_stat_activity probe is the barrier).

No network: `_get_embedding` is patched to a deterministic per-name one-hot vector, so
distinct names are orthogonal (never a 0.85 semantic match) and the same name always
embeds identically.
"""

from __future__ import annotations

import threading
import time
import zlib
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    NarratorStyle,
    Style,
    Trope,
    Work,
    WorkContributor,
    WorkStyle,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.style_manager import StyleManager
from agentic_librarian.scouts.trope_manager import TropeManager

pytestmark = pytest.mark.db_integration

_DIM = 1536
_BLOCK_TIMEOUT_S = 15


def _one_hot(_self, name: str) -> list[float]:
    vec = [0.0] * _DIM
    vec[zlib.crc32(name.encode()) % _DIM] = 1.0
    return vec


@pytest.fixture(autouse=True)
def _fake_embeddings():
    with (
        patch.object(TropeManager, "_get_embedding", _one_hot),
        patch.object(StyleManager, "_get_embedding", _one_hot),
    ):
        yield


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


def _wait_until_blocked(manager: DatabaseManager, thread: threading.Thread, holder: Session) -> None:
    """Barrier: return once some backend is lock-waiting ON THE HOLDER's backend (the
    loser, parked on the holder's uncommitted unique-index entry or advisory lock). Keyed
    to the holder's pid so an unrelated lock wait cannot open the barrier early. Fails the
    test — rather than silently degrading into a non-race — if the loser finishes or never
    blocks."""
    holder_pid = holder.connection().exec_driver_sql("SELECT pg_backend_pid()").scalar()
    deadline = time.monotonic() + _BLOCK_TIMEOUT_S
    with manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as probe:
        while time.monotonic() < deadline:
            waiting = probe.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND :holder = ANY(pg_blocking_pids(pid))"
                ),
                {"holder": holder_pid},
            ).scalar()
            if waiting:
                return
            if not thread.is_alive():
                pytest.fail("loser finished without ever blocking on the winner — the race was not exercised")
            time.sleep(0.02)
    pytest.fail("loser never blocked on the winner's uncommitted insert — the race was not exercised")


def _release(holder: Session, thread: threading.Thread | None) -> None:
    """Teardown for every race: drop the holder's transaction (a no-op after its commit),
    then reap the loser. Without the join, a loser left blocked by a failed assertion would
    outlive the test and write into — or block the TRUNCATE of — the next one."""
    holder.close()
    if thread is not None:
        thread.join(timeout=_BLOCK_TIMEOUT_S)


def _run_loser(target) -> tuple[threading.Thread, dict]:
    """Run `target` on a thread, capturing its return value or exception."""
    outcome: dict = {}

    def _runner():
        try:
            outcome["result"] = target()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test's own assertion
            outcome["error"] = exc

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    return thread, outcome


def _join(thread: threading.Thread, outcome: dict):
    thread.join(timeout=_BLOCK_TIMEOUT_S)
    assert not thread.is_alive(), "loser is still blocked after the winner finished"
    assert "error" not in outcome, f"loser raised instead of adopting the winner's row: {outcome.get('error')!r}"
    return outcome["result"]


def _create_trope(session, name):
    return TropeManager(session=session, api_key="fake").standardize_trope(name)


def _create_fallback_trope(session, name):
    return TropeManager(session=session, api_key="fake").get_or_create_fallback_trope(name)


def _create_style(session, name):
    return StyleManager(session=session, api_key="fake").standardize_style(name, category="Work")


@pytest.mark.parametrize(
    ("create", "model"),
    [
        pytest.param(_create_trope, Trope, id="standardize_trope"),
        pytest.param(_create_fallback_trope, Trope, id="get_or_create_fallback_trope"),
        pytest.param(_create_style, Style, id="standardize_style"),
    ],
)
def test_loser_adopts_winners_row_and_its_transaction_survives(manager, create, model):
    """Manager-level race. The loser must get the WINNER's row back, and — because a bare
    IntegrityError aborts the enclosing Postgres transaction — its session must still be
    able to write and commit afterwards (the work written before the race must survive)."""
    name = "Raced Tag"

    winner = Session(manager.engine)
    thread = None
    try:
        winner_id = create(winner, name).id  # flushed, NOT committed: the unique entry is held

        def _loser():
            with manager.get_session() as session:
                # Written BEFORE the race in the same transaction: must survive it.
                session.add(Author(name="Loser Pre-Race Author"))
                session.flush()
                row_id = create(session, name).id
                # Written AFTER the race: proves the transaction is still usable.
                session.add(Author(name="Loser Post-Race Author"))
                return row_id

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, winner)
        winner.commit()
        loser_id = _join(thread, outcome)
    finally:
        _release(winner, thread)

    assert loser_id == winner_id
    with manager.get_session() as check:
        assert check.query(model).filter_by(name=name).count() == 1
        assert check.query(model).count() == 1
        assert {a.name for a in check.query(Author).all()} == {"Loser Pre-Race Author", "Loser Post-Race Author"}


@pytest.mark.parametrize(
    "create",
    [
        pytest.param(_create_trope, id="standardize_trope"),
        pytest.param(_create_fallback_trope, id="get_or_create_fallback_trope"),
    ],
)
def test_blocked_creator_owns_the_row_when_the_other_worker_rolls_back(manager, create):
    """The other half of the race: if the first inserter ROLLS BACK (its enrichment
    failed), the blocked worker's own insert goes through and it owns the trope."""
    name = "Abandoned Tag"

    first = Session(manager.engine)
    thread = None
    try:
        abandoned_id = create(first, name).id

        def _second():
            with manager.get_session() as session:
                return create(session, name).id

        thread, outcome = _run_loser(_second)
        _wait_until_blocked(manager, thread, first)
        first.rollback()
        second_id = _join(thread, outcome)
    finally:
        _release(first, thread)

    assert second_id != abandoned_id
    with manager.get_session() as check:
        assert [t.id for t in check.query(Trope).all()] == [second_id]


def _row(title: str, author: str, **extra) -> dict:
    return {"Title": title, "Author_1": author, "format": "ebook", "skip_enrichment": False, **extra}


def _persist(session, row):
    return persist_enriched_work(
        session,
        row,
        TropeManager(session=session, api_key="fake"),
        StyleManager(session=session, api_key="fake"),
    )


def _trope_links(session) -> set[tuple[str, str]]:
    return {
        (title, trope)
        for title, trope in session.query(Work.title, Trope.name)
        .join(WorkTrope, WorkTrope.work_id == Work.id)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .all()
    }


def test_concurrent_persists_sharing_a_new_scout_trope_both_end_up_linked(manager):
    """The #137 scenario end to end: two enrichments, different works, same brand-new
    trope. Both works must be linked to ONE trope row, and the loser's whole persist
    (work, contributor, edition, its other trope, link payload) must land."""
    shared = "Found Family"
    winner_row = _row("Winner Book", "Winner Author", enriched_tropes=[{"trope_name": shared}])
    loser_row = _row(
        "Loser Book",
        "Loser Author",
        enriched_tropes=[
            # Sorts BEFORE the raced name, so its trope and link are already written in this
            # transaction when the race hits: both must survive the loser's rolled-back insert.
            {"trope_name": "Ancient Evil", "relevance_score": 0.9},
            {
                "trope_name": shared,
                "description": "Chosen kin over blood.",
                "relevance_score": 0.7,
                "justification": "The crew adopts each other.",
            },
            {"trope_name": "Heist Gone Wrong", "relevance_score": 0.4},
        ],
    )

    winner = Session(manager.engine)
    thread = None
    try:
        _persist(winner, winner_row)
        winner.flush()

        def _loser():
            with manager.get_session() as session:
                return _persist(session, loser_row).id

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, winner)
        winner.commit()
        _join(thread, outcome)
    finally:
        _release(winner, thread)

    with manager.get_session() as check:
        assert check.query(Trope).filter_by(name=shared).count() == 1
        assert {t.name for t in check.query(Trope).all()} == {"Ancient Evil", shared, "Heist Gone Wrong"}
        assert _trope_links(check) == {
            ("Winner Book", shared),
            ("Loser Book", "Ancient Evil"),
            ("Loser Book", shared),
            ("Loser Book", "Heist Gone Wrong"),
        }
        assert check.query(WorkTrope).count() == 4
        orphans = (
            check.query(Trope).outerjoin(WorkTrope, WorkTrope.trope_id == Trope.id).filter(WorkTrope.work_id.is_(None))
        )
        assert orphans.count() == 0

        loser_work = check.query(Work).filter_by(title="Loser Book").one()
        shared_trope = check.query(Trope).filter_by(name=shared).one()
        link = check.query(WorkTrope).filter_by(work_id=loser_work.id, trope_id=shared_trope.id).one()
        assert link.relevance_score == pytest.approx(0.7)
        assert link.justification == "The crew adopts each other."
        # The winner supplied no description; the loser's fills it, as the exact-match branch does.
        assert shared_trope.description == "Chosen kin over blood."

        assert check.query(Work).count() == 2
        assert {
            (w.title, a.name)
            for w, a in check.query(Work, Author)
            .join(WorkContributor, WorkContributor.work_id == Work.id)
            .join(Author, Author.id == WorkContributor.author_id)
            .all()
        } == {("Winner Book", "Winner Author"), ("Loser Book", "Loser Author")}
        assert check.query(Edition).filter_by(work_id=loser_work.id, format="ebook").count() == 1


def test_concurrent_persists_sharing_a_new_fallback_trope_both_end_up_linked(manager):
    """Same race through the genre/mood fallback writer (get_or_create_fallback_trope)."""
    winner_row = _row("Winner Book", "Winner Author", genres=["Fantasy"], moods=[])
    loser_row = _row("Loser Book", "Loser Author", genres=["Fantasy"], moods=[])

    winner = Session(manager.engine)
    thread = None
    try:
        _persist(winner, winner_row)
        winner.flush()

        def _loser():
            with manager.get_session() as session:
                return _persist(session, loser_row).id

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, winner)
        winner.commit()
        _join(thread, outcome)
    finally:
        _release(winner, thread)

    with manager.get_session() as check:
        assert [t.name for t in check.query(Trope).all()] == ["Fantasy"]
        assert _trope_links(check) == {("Winner Book", "Fantasy"), ("Loser Book", "Fantasy")}
        assert check.query(WorkTrope).count() == 2
        assert check.query(Work).count() == 2


def test_concurrent_persists_sharing_a_new_style_both_end_up_linked(manager):
    """`styles` has no unique constraint, so an unguarded race succeeds twice and leaves
    two identical (name, category) rows — a different symptom of the same get-or-create
    gap. Both works must share ONE style row."""
    style = {"pacing": "Breakneck"}
    winner_row = _row("Winner Book", "Winner Author", work_style=style, write_fallback_tropes=False)
    loser_row = _row("Loser Book", "Loser Author", work_style=style, write_fallback_tropes=False)

    winner = Session(manager.engine)
    thread = None
    try:
        _persist(winner, winner_row)
        winner.flush()

        def _loser():
            with manager.get_session() as session:
                return _persist(session, loser_row).id

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, winner)
        winner.commit()
        _join(thread, outcome)
    finally:
        _release(winner, thread)

    with manager.get_session() as check:
        assert [(s.name, s.category) for s in check.query(Style).all()] == [("Breakneck", "Work")]
        assert {
            (title, name, attr)
            for title, name, attr in check.query(Work.title, Style.name, WorkStyle.attribute_type)
            .join(WorkStyle, WorkStyle.work_id == Work.id)
            .join(Style, Style.id == WorkStyle.style_id)
            .all()
        } == {("Winner Book", "Breakneck", "pacing"), ("Loser Book", "Breakneck", "pacing")}
        assert check.query(WorkStyle).count() == 2


def test_malformed_scout_trope_is_skipped_and_the_rest_of_the_persist_lands(manager):
    """Scout output is unvalidated LLM JSON. A nested trope_name would reach the database
    as an unadaptable parameter; since database errors are no longer swallowed (#137), it
    must be dropped before any query or one bad entry fails the whole persist."""
    row = _row(
        "Malformed Book",
        "Some Author",
        enriched_tropes=[
            {"trope_name": {"nested": "Found Family"}},
            {"trope_name": "   "},
            {"description": "no name at all"},
            "not even a dict",
            {"trope_name": "Heist Gone Wrong", "relevance_score": 0.4},
        ],
    )

    with manager.get_session() as session:
        _persist(session, row)

    with manager.get_session() as check:
        assert [t.name for t in check.query(Trope).all()] == ["Heist Gone Wrong"]
        assert _trope_links(check) == {("Malformed Book", "Heist Gone Wrong")}
        assert check.query(Work).count() == 1


def test_narrator_styles_are_created_in_one_order_across_narrators(manager):
    """All narrators share one style lock class, so the creation order must be global to
    the persist, not per narrator in scout order — otherwise two persists listing the same
    narrators' styles differently take the locks in opposite orders and deadlock."""
    created: list[str] = []
    real = StyleManager.standardize_style

    def _recording(self, raw_tag, category, threshold=0.85):
        created.append(raw_tag)
        return real(self, raw_tag, category=category, threshold=threshold)

    row = _row(
        "Narrated Book",
        "Some Author",
        format="audiobook",
        narrator_names=["Zed Reader", "Amy Reader"],
        narrator_styles={
            "Zed Reader": {"voice": "Warm", "accent": "Gravelly"},
            "Amy Reader": {"voice": "Brisk", "accent": "Warm"},
        },
        write_fallback_tropes=False,
    )
    with patch.object(StyleManager, "standardize_style", _recording), manager.get_session() as session:
        _persist(session, row)

    assert created == ["Brisk", "Gravelly", "Warm"]
    with manager.get_session() as check:
        assert {
            (narrator, style, attr)
            for narrator, style, attr in check.query(Narrator.name, Style.name, NarratorStyle.attribute_type)
            .join(NarratorStyle, NarratorStyle.narrator_id == Narrator.id)
            .join(Style, Style.id == NarratorStyle.style_id)
            .all()
        } == {
            ("Zed Reader", "Warm", "voice"),
            ("Zed Reader", "Gravelly", "accent"),
            ("Amy Reader", "Brisk", "voice"),
            ("Amy Reader", "Warm", "accent"),
        }
        assert check.query(Style).count() == 3
