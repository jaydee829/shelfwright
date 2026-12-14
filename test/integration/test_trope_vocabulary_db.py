"""The trope review stage against real rows (GH #204, ADR-088): the migration executed against
the schema before it (rule 11) and the previous revision's inserts after it; new scout tropes
proposed and invisible; `service.decide` / `remove` with every side effect; the run as the
job runs it, its structural screens and its backoff; the read-only trial; the digest windows.

No model, search or embedding call: the discriminator and the embedder are fakes."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import selectinload

from agentic_librarian.access import mailer
from agentic_librarian.api.tropes import ranked_tropes
from agentic_librarian.db.models import Author, Trope, TropeDecision, TropeDigest, Work, WorkContributor, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import trope_vocabulary as tool
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.mcp import server
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab.discriminator import Calls, Deferral, Outcome, Verdict
from agentic_librarian.trope_vocab import digest, service
from agentic_librarian.trope_vocab.service import DecisionError
from alembic import command

pytestmark = pytest.mark.db_integration

DIM = service.EMBEDDING_DIMENSIONS
T0 = datetime(2026, 12, 14, 3, 30, tzinfo=UTC)
T1 = T0 + timedelta(days=1)
SCRATCH_DB = "alembic_trope_review_test"


def _vec(*weights: tuple[int, float]) -> list[float]:
    """A vector with the given (index, weight) entries; one-hot vectors are orthogonal."""
    out = [0.0] * DIM
    for index, weight in weights:
        out[index] = weight
    return out


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


def _work(session, title: str, *, genres=(), moods=(), author: str = "Ann Author") -> UUID:
    writer = session.query(Author).filter_by(name=author).first() or Author(name=author)
    work = Work(title=title, genres=list(genres), moods=list(moods))
    work.contributors = [WorkContributor(author=writer, role="Author")]
    session.add(work)
    session.flush()
    return work.id


def _trope(session, name: str, vector, *, status: str = "approved", description: str | None = None) -> UUID:
    trope = Trope(name=name, embedding=vector, status=status, description=description)
    session.add(trope)
    session.flush()
    return trope.id


def _link(session, work_id, trope_id, *, score: float = 1.0, justification: str | None = "why") -> None:
    session.add(WorkTrope(work_id=work_id, trope_id=trope_id, relevance_score=score, justification=justification))
    session.flush()


def _state(session, name: str):
    return session.execute(
        select(Trope.id, Trope.status, Trope.alias_to, Trope.decided_by, Trope.reason, Trope.description).where(
            Trope.name == name
        )
    ).one()


def _links(session, work_id) -> dict[str, tuple[float, str | None]]:
    rows = session.execute(
        select(Trope.name, WorkTrope.relevance_score, WorkTrope.justification)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id == work_id)
    ).all()
    return {name: (score, why) for name, score, why in rows}


def _log(session) -> list[tuple]:
    rows = session.execute(
        select(
            Trope.name,
            TropeDecision.decision,
            TropeDecision.decided_by,
            TropeDecision.previous_status,
            TropeDecision.alias_to,
            TropeDecision.definition,
        )
        .join(Trope, Trope.id == TropeDecision.trope_id)
        .order_by(TropeDecision.decided_at, TropeDecision.id)
    ).all()
    return [tuple(r) for r in rows]


def _visible(session, work_id) -> list[str]:
    work = session.execute(
        select(Work).options(selectinload(Work.tropes).joinedload(WorkTrope.trope)).where(Work.id == work_id)
    ).scalar_one()
    return [wt.trope.name for wt in ranked_tropes(work.tropes)]


def _counts(session) -> tuple[int, ...]:
    return tuple(
        session.execute(select(func.count()).select_from(model)).scalar_one()
        for model in (Trope, WorkTrope, TropeDecision, TropeDigest)
    )


# --- the migration (rule 11) ------------------------------------------------------------------------------


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


@pytest.fixture
def scratch():
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "7178d520873c")
    engine = create_engine(url)
    yield cfg, engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def test_the_migration_approves_every_existing_trope_and_keeps_the_previous_revisions_inserts_working(
    scratch, monkeypatch
):
    cfg, engine = scratch
    # The schema before the migration: tropes and links as the previous revision writes them.
    with engine.begin() as conn:
        work = conn.execute(text("INSERT INTO works (id, title) VALUES (gen_random_uuid(), 'W') RETURNING id")).scalar()
        old = conn.execute(
            text(
                "INSERT INTO tropes (id, name, description) VALUES (gen_random_uuid(), 'Found Family', 'd') RETURNING id"
            )
        ).scalar()
        conn.execute(
            text("INSERT INTO work_tropes (work_id, trope_id, relevance_score) VALUES (:w, :t, 0.9)"),
            {"w": work, "t": old},
        )

    command.upgrade(cfg, "head")

    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT status, alias_to, decided_by, decided_at, reason, created_at, description FROM tropes")
        ).one()
        assert (row.status, row.alias_to, row.decided_by, row.decided_at, row.reason) == (
            "approved",
            None,
            None,
            None,
            None,
        )
        assert row.created_at is not None and row.description == "d"
        assert conn.execute(text("SELECT count(*) FROM work_tropes")).scalar() == 1
        # The previous revision, still serving between migration and deploy, names no status.
        conn.execute(text("INSERT INTO tropes (id, name) VALUES (gen_random_uuid(), 'Chosen One')"))
        assert conn.execute(text("SELECT status FROM tropes WHERE name = 'Chosen One'")).scalar() == "approved"
        proposed = conn.execute(
            text("INSERT INTO tropes (id, name, status) VALUES (gen_random_uuid(), 'Heist', 'proposed') RETURNING id")
        ).scalar()
    for bad in (
        "INSERT INTO tropes (id, name, status) VALUES (gen_random_uuid(), 'X', 'maybe')",
        f"UPDATE tropes SET alias_to = id, status = 'rejected' WHERE id = '{old}'",
        f"UPDATE tropes SET alias_to = '{proposed}' WHERE id = '{old}'",  # an alias on an approved trope
        "UPDATE tropes SET decided_by = 'seed'",
    ):
        with pytest.raises(DBAPIError), engine.begin() as conn:
            conn.execute(text(bad))

    # The log is append-only.
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO trope_decisions (id, trope_id, decision, decided_by, decided_at, reason, previous_status) "
                "VALUES (gen_random_uuid(), :t, 'deferred', 'discriminator', now(), 'r', 'proposed')"
            ),
            {"t": proposed},
        )
    for statement in ("UPDATE trope_decisions SET reason = 'x'", "DELETE FROM trope_decisions"):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
            conn.execute(text(statement))

    # Downgrade refuses while a trope is not approved, or while any decision is logged (even
    # with every trope approved), unless the history is discarded knowingly.
    with pytest.raises(RuntimeError, match=r"refusing to downgrade: 1 trope\(s\) .* and 1 decision\(s\)"):
        command.downgrade(cfg, "7178d520873c")
    with engine.begin() as conn:
        conn.execute(text("UPDATE tropes SET status = 'approved' WHERE status <> 'approved'"))
    with pytest.raises(RuntimeError, match=r"refusing to downgrade: 0 trope\(s\) .* and 1 decision\(s\)"):
        command.downgrade(cfg, "7178d520873c")
    monkeypatch.setenv("TROPE_DOWNGRADE_DISCARD_DECISIONS", "1")
    command.downgrade(cfg, "7178d520873c")
    with engine.connect() as conn:
        columns = set(
            conn.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name = 'tropes'")
            ).scalars()
        )
        tables = set(conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
        assert conn.execute(text("SELECT count(*) FROM tropes")).scalar() == 3
    assert columns == {"id", "name", "description", "embedding"}
    assert not {"trope_decisions", "trope_digests"} & tables
    command.upgrade(cfg, "head")


# --- creation and what readers see ---------------------------------------------------------------------


def test_a_new_scout_trope_is_proposed_linked_and_invisible_until_accepted(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy")
    vectors = {"Found Family": _vec((0, 1.0)), "Chosen Kin": _vec((1, 1.0)), "Found family": _vec((0, 1.0))}
    with manager.get_session() as session:
        _trope(session, "Found Family", vectors["Found Family"])
    row = {
        "Title": "Invented Title",
        "Author_1": "Ann Author",
        "format": "ebook",
        "genres": ["Fantasy"],
        "moods": [],
        "enriched_tropes": [
            {"trope_name": "Found Family", "description": "x", "relevance_score": 0.9, "justification": "j"},
            {"trope_name": "Chosen Kin", "description": "Picked family.", "relevance_score": 0.8, "justification": "j"},
        ],
    }
    with manager.get_session() as session, patch.object(TropeManager, "_get_embedding", side_effect=vectors.get):
        work = persist_enriched_work(session, row, TropeManager(session=session))
        work_id = work.id
    with manager.get_session() as session:
        kin = _state(session, "Chosen Kin")
        assert (kin.status, kin.description) == ("proposed", "Picked family.")
        assert set(_links(session, work_id)) == {"Found Family", "Chosen Kin"}
        assert _visible(session, work_id) == ["Found Family"]
        # The trope search arm cannot reach it either.
        ranked = session.execute(server._trope_rank_select(vectors["Chosen Kin"], [kin.id], 10)).all()
        assert ranked == []
        service.decide(
            session, kin.id, service.ACCEPT, decided_by=service.DISCRIMINATOR, reason="In use.", definition="Kin."
        )
    with manager.get_session() as session:
        assert _visible(session, work_id) == ["Found Family", "Chosen Kin"]
        assert session.execute(server._trope_rank_select(vectors["Chosen Kin"], [kin.id], 10)).all()


def test_the_semantic_match_skips_rejected_tropes_and_an_exact_hit_follows_an_alias(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy")
    with manager.get_session() as session:
        target = _trope(session, "Found Family", _vec((0, 1.0)))
        gone = _trope(session, "Dark Secret", _vec((1, 1.0)), status="proposed")
        variant = _trope(session, "Found Familys", _vec((2, 1.0)), status="proposed")
        service.decide(session, gone, service.REJECT, decided_by=service.DISCRIMINATOR, reason="Vague.")
        service.decide(
            session, variant, service.ALIAS, decided_by=service.DISCRIMINATOR, reason="Plural.", alias_to=target
        )
    with manager.get_session() as session:
        tm = TropeManager(session=session)
        with patch.object(TropeManager, "_get_embedding", return_value=_vec((1, 1.0))):
            near_rejected = tm.standardize_trope("A Dark Secret")
        assert (near_rejected.name, near_rejected.status) == ("A Dark Secret", "proposed")
        assert tm.standardize_trope("Found Familys").id == target
        assert tm.standardize_trope("Dark Secret").id == gone  # kept, never read


# --- decisions ------------------------------------------------------------------------------------------


def test_an_alias_moves_links_folds_duplicates_and_logs_once(manager):
    with manager.get_session() as session:
        w1, w2 = _work(session, "One"), _work(session, "Two")
        target = _trope(session, "Enemies to Lovers", _vec((0, 1.0)))
        variant = _trope(session, "Enemies-to-Lovers", _vec((0, 1.0)), status="proposed")
        _link(session, w1, target, score=0.5, justification=None)
        _link(session, w1, variant, score=0.9, justification="theirs")
        _link(session, w2, variant, score=0.7, justification="only")
        result = service.decide(
            session,
            variant,
            service.ALIAS,
            decided_by=service.DISCRIMINATOR,
            reason="Same trope.",
            alias_to=target,
            evidence={"m": 1},
            now=T0,
        )
    assert (result.status, result.alias_to, result.links_repointed, result.links_merged) == ("rejected", target, 1, 1)
    with manager.get_session() as session:
        assert _links(session, w1) == {"Enemies to Lovers": (0.9, "theirs")}
        assert _links(session, w2) == {"Enemies to Lovers": (0.7, "only")}
        state = _state(session, "Enemies-to-Lovers")
        assert (state.status, state.alias_to, state.decided_by, state.reason) == (
            "rejected",
            target,
            "discriminator",
            "Same trope.",
        )
        assert _log(session) == [("Enemies-to-Lovers", "alias", "discriminator", "proposed", target, None)]
        assert session.execute(select(TropeDecision.evidence)).scalar_one() == {"m": 1}


@pytest.mark.parametrize(
    ("setup", "decision", "decided_by", "message"),
    [
        pytest.param("approved", "reject", "discriminator", "the discriminator cannot reject", id="not-proposed"),
        pytest.param("rejected", "accept", "discriminator", "the discriminator cannot accept", id="reapprove-by-model"),
        pytest.param("no-embedding", "accept", "discriminator", "has no embedding", id="accept-without-vector"),
        pytest.param("alias-to-proposed", "alias", "discriminator", "is proposed, not approved", id="alias-target"),
    ],
)
def test_a_refused_decision_writes_nothing(manager, setup, decision, decided_by, message):
    with manager.get_session() as session:
        work = _work(session, "W")
        status = {"approved": "approved", "rejected": "rejected"}.get(setup, "proposed")
        vector = None if setup == "no-embedding" else _vec((0, 1.0))
        trope = _trope(session, "Subject", vector, status=status)
        other = _trope(session, "Other", _vec((1, 1.0)), status="proposed")
        _link(session, work, trope)
        before = _counts(session), _links(session, work), tuple(_state(session, "Subject"))
    with pytest.raises(DecisionError, match=message), manager.get_session() as session:
        service.decide(
            session,
            trope,
            decision,
            decided_by=decided_by,
            reason="r",
            alias_to=other if decision == "alias" else None,
        )
    with manager.get_session() as session:
        assert (_counts(session), _links(session, work), tuple(_state(session, "Subject"))) == before


def test_reject_keeps_links_unread_remove_with_alias_flattens_and_the_owner_reapproves(manager):
    with manager.get_session() as session:
        work = _work(session, "W")
        keep = _trope(session, "Slow Burn", _vec((0, 1.0)))
        old = _trope(session, "Slow-Burn Romance", _vec((1, 1.0)))
        older = _trope(session, "Slowburn", _vec((2, 1.0)), status="proposed")
        vague = _trope(session, "Feelings", _vec((3, 1.0)), status="proposed")
        _link(session, work, old)
        _link(session, work, vague)
        service.decide(session, older, service.ALIAS, decided_by=service.DISCRIMINATOR, reason="v", alias_to=old)
        service.decide(session, vague, service.REJECT, decided_by=service.DISCRIMINATOR, reason="Vague.")
    with manager.get_session() as session:
        assert _visible(session, work) == ["Slow-Burn Romance"]
        assert "Feelings" in _links(session, work)  # kept, unread
        removed = service.remove(session, old, reason="Same as Slow Burn.", alias_to=keep)
    assert (removed.links_repointed, removed.aliases_repointed) == (1, 1)
    with manager.get_session() as session:
        assert _visible(session, work) == ["Slow Burn"]
        assert _state(session, "Slowburn").alias_to == keep  # no chain through the removed trope
        assert _state(session, "Slow-Burn Romance").decided_by == "owner"
        with pytest.raises(DecisionError, match="only an approved trope can be removed"):
            service.remove(session, old, reason="again")
    with manager.get_session() as session:
        service.decide(session, vague, service.ACCEPT, decided_by=service.OWNER, reason="Owner says it is a trope.")
    with manager.get_session() as session:
        assert _visible(session, work) == ["Feelings", "Slow Burn"]
        assert [e[1] for e in _log(session)] == ["alias", "reject", "remove", "accept"]
        assert _log(session)[-1][3] == "rejected"


def test_a_proposal_named_like_a_genre_another_work_carries_is_approved_without_a_model_call(manager):
    with manager.get_session() as session:
        _work(session, "Genre Holder", genres=["Cozy Mystery"], moods=["Hopeful"])
        scouted = _work(session, "Scouted", genres=["Fantasy"])
        for index, name in enumerate(("Cozy Mystery", "hopeful", "Locked Room")):
            _link(session, scouted, _trope(session, name, _vec((index, 1.0)), status="proposed"))
        assert service.catalog_genre_mood_names(session) >= {"cozy mystery", "hopeful", "fantasy"}
    fake = FakeDiscriminator({"Locked Room": Verdict("accept", "In use.", definition="A crime in a sealed room.")})
    result = tool.run(manager, fake, embed=None)
    assert [p.name for p in fake.asked] == ["Locked Room"]
    assert {name for name, s in result.screened if s.reason == tool.GENRE_MOOD_REASON} == {"Cozy Mystery", "hopeful"}
    with manager.get_session() as session:
        assert {_state(session, n).status for n in ("Cozy Mystery", "hopeful", "Locked Room")} == {"approved"}


def test_the_name_cleaner_leaves_tropes_under_review_alone_and_applies_without_a_foreign_key_error(manager):
    """trope_backfill deletes a trope after moving its links. A trope the append-only log
    references cannot be deleted, and a proposed one belongs to the discriminator: the plan
    holds them (`cleanup_held_trope_ids`), so `clean_catalog --tropes --apply` still runs."""
    from agentic_librarian.etl import trope_backfill

    with manager.get_session() as session:
        work = _work(session, "W")
        dirty_proposed = _trope(session, "found family!", _vec((0, 1.0)), status="proposed")
        dirty_decided = _trope(session, "chosen one.", _vec((1, 1.0)), status="proposed")
        target = _trope(session, "Mentor Dies", _vec((2, 1.0)))
        aliased = _trope(session, "mentor-dies", _vec((2, 1.0)), status="proposed")
        dirty_plain = _trope(session, "slow burn ", _vec((3, 1.0)))
        # Codex review of PR #229: an approved trope whose cleaned name IS a rejected trope must
        # not have its links moved onto that unread row.
        rejected = _trope(session, "Heist Crew", _vec((4, 1.0)), status="proposed")
        approved_variant = _trope(session, "heist crew", _vec((4, 1.0)))
        for trope in (dirty_proposed, dirty_decided, target, dirty_plain, approved_variant):
            _link(session, work, trope)
        service.decide(session, dirty_decided, service.ACCEPT, decided_by=service.OWNER, reason="A trope.")
        service.decide(session, aliased, service.ALIAS, decided_by=service.OWNER, reason="Same.", alias_to=target)
        service.decide(session, rejected, service.REJECT, decided_by=service.OWNER, reason="Not a trope.")
        held = service.cleanup_held_trope_ids(session)
        assert held == {dirty_proposed, dirty_decided, target, aliased, rejected}
        planned = {c.trope_id for c in trope_backfill.plan_trope_changes(session)}
        assert planned & held == set() and approved_variant not in planned and dirty_plain in planned
        trope_backfill.apply_trope_changes(session, trope_manager=None)
    with manager.get_session() as session:
        names = set(session.execute(select(Trope.name)).scalars())
        assert {"found family!", "chosen one.", "Mentor Dies", "mentor-dies", "Heist Crew", "heist crew"} <= names
        # An ordinary approved trope is still cleaned (a cosmetic rename keeps its row).
        assert session.get(Trope, dirty_plain).name == "Slow Burn" and "slow burn " not in names
        assert "heist crew" in _visible(session, work)
        assert len(_log(session)) == 3


# --- the run --------------------------------------------------------------------------------------------


class FakeDiscriminator:
    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    def decide(self, proposal):
        self.asked.append(proposal)
        return Outcome(
            proposal, self.answers[proposal.name], Calls(grounded=disc.WORST_CASE_GROUNDED_CALLS, ungrounded=1)
        )


def test_the_run_screens_decides_defers_and_backs_off(manager):
    with manager.get_session() as session:
        romance_work = _work(session, "R", genres=["Romance"], author="Rae Writer")
        other_work = _work(session, "O", genres=["Fantasy"], author="Ola Writer")
        approved = _trope(session, "Found Family", _vec((0, 1.0)), description="Chosen kin.")
        names = {
            "Found family": _vec((0, 1.0)),  # a spelling variant: aliased, no model call
            "Romance": _vec((5, 1.0)),  # a genre fallback of romance_work: approved, no model call
            "Chosen Kin": _vec((0, 0.8), (1, 0.6)),  # accepted by the model
            "Ragtag": _vec((2, 1.0)),  # aliased by the model
            "Heist Twist": _vec((3, 1.0)),  # deferred
        }
        ids = {name: _trope(session, name, vector, status="proposed") for name, vector in names.items()}
        _link(session, romance_work, ids["Romance"])
        for name in ("Found family", "Chosen Kin", "Ragtag", "Heist Twist"):
            _link(session, other_work, ids[name])
    fake = FakeDiscriminator(
        {
            "Chosen Kin": Verdict("accept", "In use.", definition="Strangers become kin.", evidence={"e": 1}),
            "Ragtag": Verdict("alias", "Same trope.", alias_to="Found Family"),
            "Heist Twist": Deferral(disc.SEARCH_MISSED_TERM),
        }
    )
    result = tool.run(manager, fake, embed=lambda name: _vec((9, 1.0)), now=T1)

    assert sorted(p.name for p in fake.asked) == ["Chosen Kin", "Heist Twist", "Ragtag"]
    kin = next(p for p in fake.asked if p.name == "Chosen Kin")
    assert kin.neighbours[0].name == "Found Family" and kin.samples == ("Ola Writer",)
    assert [n for n, _d in kin.approved][0] == "Found Family"
    assert {name for name, _s in result.screened} == {"Found family", "Romance"}
    assert (len(result.decided), len(result.deferred), result.grounded_calls) == (2, 1, 3 * 3)
    with manager.get_session() as session:
        assert _state(session, "Found family").alias_to == approved
        assert _state(session, "Romance").status == "approved"
        assert (_state(session, "Chosen Kin").status, _state(session, "Chosen Kin").description) == (
            "approved",
            "Strangers become kin.",
        )
        assert _state(session, "Ragtag").alias_to == approved
        assert _state(session, "Heist Twist").status == "proposed"
        assert _visible(session, other_work) == ["Chosen Kin", "Found Family"]
        assert _visible(session, romance_work) == ["Romance"]
        log = {e[0]: e for e in _log(session)}
        assert {name: e[1] for name, e in log.items()} == {
            "Found family": "alias",
            "Romance": "accept",
            "Chosen Kin": "accept",
            "Ragtag": "alias",
            "Heist Twist": "deferred",
        }
        assert all(e[2] == "discriminator" for e in log.values())
        assert log["Chosen Kin"][5] == "Strangers become kin."

    again = FakeDiscriminator({})
    second = tool.run(manager, again, embed=None, now=datetime.now(UTC))
    assert again.asked == [] and second.skipped_recent == 1


def test_the_cap_reserves_the_worst_case_and_a_second_run_refuses(manager):
    with manager.get_session() as session:
        for index, name in enumerate(("Alpha Plot", "Beta Plot", "Gamma Plot")):
            _trope(session, name, _vec((index, 1.0)), status="proposed")
    fake = FakeDiscriminator({n: Deferral("x") for n in ("Alpha Plot", "Beta Plot", "Gamma Plot")})
    result = tool.run(manager, fake, embed=None, max_grounded_calls=disc.WORST_CASE_GROUNDED_CALLS * 2 - 1)
    assert len(fake.asked) == 1 and result.not_started == 2

    holder = manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        assert holder.execute(tool.RUN_LOCK, {"namespace": tool.RUN_LOCK_NAMESPACE}).scalar()
        with pytest.raises(tool.RunRefusedError):
            tool.run(manager, FakeDiscriminator({}), embed=None)
    finally:
        holder.execute(tool.RUN_UNLOCK, {"namespace": tool.RUN_LOCK_NAMESPACE})
        holder.close()


def test_a_link_written_to_an_aliased_trope_is_moved_by_the_next_sweep(manager):
    with manager.get_session() as session:
        work = _work(session, "W")
        target = _trope(session, "Found Family", _vec((0, 1.0)))
        variant = _trope(session, "Found-Family", _vec((0, 1.0)), status="proposed")
        service.decide(session, variant, service.ALIAS, decided_by=service.OWNER, reason="Same.", alias_to=target)
        # A store that read the trope before the alias committed links the old row.
        _link(session, work, variant)
    tool.run(manager, FakeDiscriminator({}), embed=None)
    with manager.get_session() as session:
        assert _links(session, work) == {"Found Family": (1.0, "why")}


# --- the trial (read-only) ------------------------------------------------------------------------------


def test_the_trial_writes_nothing_and_says_what_would_happen(manager):
    with manager.get_session() as session:
        work = _work(session, "W", genres=["Fantasy"])
        _trope(session, "Found Family", _vec((0, 1.0)), description="Chosen kin.")
        single = _trope(session, "Mentor Dies", _vec((1, 1.0)))
        _link(session, work, single)
        before = _counts(session)
    vectors = {"Found  Family Bonds": _vec((0, 1.0)), "Heist Crew": _vec((4, 1.0)), "found family": _vec((7, 1.0))}
    inputs = [
        tool.TrialInput("Found Family", None, "input"),  # already a trope
        tool.TrialInput("Found  Family Bonds", None, "input"),  # within the semantic link distance
        tool.TrialInput("found family", None, "input"),  # a spelling variant
        tool.TrialInput("Heist Crew", "A team pulls a job.", "input"),  # would be proposed and decided
    ]
    with manager.get_session() as session:
        inputs += tool.sample_existing(session, 5)
    fake = FakeDiscriminator(
        {
            "Heist Crew": Verdict("accept", "In use.", definition="A team plans a theft."),
            "Mentor Dies": Verdict("reject", "Too broad."),
        }
    )
    items = tool.trial(inputs, manager, fake, embed=vectors.get)
    assert [(i.name, i.result) for i in items] == [
        ("Found Family", "already_a_trope"),
        ("Found  Family Bonds", "would_link_to_existing"),
        ("found family", "alias_spelling"),
        ("Heist Crew", "accept"),
        ("Mentor Dies", "reject"),
    ]
    mentor = next(p for p in fake.asked if p.name == "Mentor Dies")
    assert "Mentor Dies" not in [name for name, _d in mentor.approved]  # never its own neighbour
    with manager.get_session() as session:
        assert _counts(session) == before
        assert _state(session, "Mentor Dies").status == "approved"


# --- the digest -----------------------------------------------------------------------------------------


FAKE_CONFIG = mailer.MailConfig(
    host="smtp.example.invalid",
    port=465,
    username="relay",
    password="not-a-secret",
    mail_from="sender@example.invalid",
    notify_to="operator@example.invalid",
    base_url="https://example.invalid",
)


def test_the_trope_digest_covers_each_window_once_in_its_own_email_and_record(manager):
    with manager.get_session() as session:
        work = _work(session, "Invented Title")
        kin = _trope(session, "Chosen Kin", _vec((0, 1.0)), status="proposed")
        vague = _trope(session, "Feelings", _vec((1, 1.0)), status="proposed")
        _link(session, work, kin)
        service.decide(
            session, kin, service.ACCEPT, decided_by=service.DISCRIMINATOR, reason="In use.", definition="Kin.", now=T0
        )
    sent = []

    def send(config, message, *, wait_seconds):
        sent.append(message)
        return mailer.SENT

    first = digest.run_digest(manager, now=T0 + timedelta(hours=1), config=FAKE_CONFIG, send=send)
    assert (first.status, first.decisions, first.start) == ("sent", 1, T0)
    (message,) = sent
    assert message["Subject"] == "Shelfwright tropes: weekly digest"
    body = message.get_content()
    assert "- Chosen Kin - Kin. (on 1 work(s); discriminator). Why: In use." in body
    assert "Still waiting for a decision: 1 proposed trope(s)." in body
    assert "Invented" not in body and "Ann Author" not in body
    assert digest.run_digest(manager, now=T1, config=FAKE_CONFIG, send=send).status == "nothing"

    with manager.get_session() as session:
        service.decide(session, vague, service.REJECT, decided_by=service.DISCRIMINATOR, reason="Vague.", now=T1)
    failed = digest.run_digest(
        manager, now=T1 + timedelta(hours=1), config=FAKE_CONFIG, send=lambda *a, **k: mailer.NOT_SENT
    )
    assert failed.status == "not_sent"
    later = digest.run_digest(manager, now=T1 + timedelta(days=7), config=FAKE_CONFIG, send=send)
    assert (later.status, later.start, later.decisions) == ("sent", T0 + timedelta(hours=1), 1)
    with manager.get_session() as session:
        windows = session.execute(
            select(TropeDigest.period_start, TropeDigest.period_end).order_by(TropeDigest.period_end)
        ).all()
        style_digests = session.execute(text("SELECT count(*) FROM style_vocabulary_digests")).scalar()
    assert [tuple(w) for w in windows] == [
        (T0, T0 + timedelta(hours=1)),
        (T0 + timedelta(hours=1), T1 + timedelta(days=7)),
    ]
    assert style_digests == 0


# --- the operator paths on the schema BEFORE a4ff97e8b8da (CLAUDE.md rule 11) ------------------------------
#
# The owner runs the read-only trial before the migration (as with the style trial of #218). Its
# first prod attempt failed with UndefinedColumn tropes.status. Two fixtures mirror that schema:
# the real revision before (alembic at 7178d520873c), and head with this migration's columns,
# tables and trigger function dropped by hand.

PRESTATE_DB = "trope_trial_prestate_test"
DROP_REVIEW_SCHEMA = (
    "ALTER TABLE tropes DROP COLUMN status, DROP COLUMN alias_to, DROP COLUMN decided_by, "
    "DROP COLUMN decided_at, DROP COLUMN reason, DROP COLUMN created_at",
    "DROP TABLE trope_decisions, trope_digests",
    "DROP FUNCTION trope_decisions_append_only()",
)


def _vector_sql(index: int) -> str:
    return "[" + ",".join("1" if i == index else "0" for i in range(DIM)) + "]"


@pytest.fixture(params=["alembic-before", "columns-dropped"])
def prestate(request):
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{PRESTATE_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{PRESTATE_DB}"'))
    url = _server_url(PRESTATE_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    engine = create_engine(url)
    if request.param == "alembic-before":
        command.upgrade(cfg, "7178d520873c")
    else:
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            for statement in DROP_REVIEW_SCHEMA:
                conn.execute(text(statement))
    with engine.begin() as conn:
        works = {
            title: conn.execute(
                text("INSERT INTO works (id, title, genres) VALUES (gen_random_uuid(), :t, :g) RETURNING id"),
                {"t": title, "g": ["Fantasy"]},
            ).scalar()
            for title in ("One", "Two")
        }
        tropes = {
            name: conn.execute(
                text(
                    "INSERT INTO tropes (id, name, embedding) VALUES (gen_random_uuid(), :n, CAST(:v AS vector)) RETURNING id"
                ),
                {"n": name, "v": _vector_sql(index)},
            ).scalar()
            for index, name in enumerate(("Found Family", "Mentor Dies", "Fantasy"))
        }
        for work, trope in (
            ("One", "Found Family"),
            ("Two", "Found Family"),
            ("One", "Mentor Dies"),
            ("Two", "Fantasy"),
        ):
            conn.execute(
                text("INSERT INTO work_tropes (work_id, trope_id, relevance_score) VALUES (:w, :t, 1.0)"),
                {"w": works[work], "t": tropes[trope]},
            )
    manager = DatabaseManager(url)
    yield manager, engine
    manager.engine.dispose()
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{PRESTATE_DB}" WITH (FORCE)'))
    admin.dispose()


def _prestate_snapshot(engine) -> tuple:
    with engine.connect() as conn:
        rows = tuple(
            tuple(conn.execute(text(sql)).all())
            for sql in (
                "SELECT id, name, description FROM tropes ORDER BY name",
                "SELECT work_id, trope_id, relevance_score, justification FROM work_tropes ORDER BY work_id, trope_id",
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'tropes' ORDER BY column_name",
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'trope%' ORDER BY 1",
            )
        )
    return rows


def test_the_trial_list_and_dry_run_work_on_the_pre_migration_schema_and_write_nothing(prestate, tmp_path, capsys):
    manager, engine = prestate
    before = _prestate_snapshot(engine)
    assert "status" not in {c for (c,) in before[2]} and before[3] == (("tropes",),)
    with manager.get_session() as session:
        assert service.has_review_columns(session) is False

    # --existing --estimate: Mentor Dies is the one-link, non-fallback trope; no model call.
    assert tool.main(["trial", "--existing", "5", "--estimate"], db_manager=manager) == tool.EXIT_OK
    printed = capsys.readouterr().out
    assert "migration a4ff97e8b8da is not applied" in printed
    assert "would_discriminate" in printed and "'Mentor Dies'" in printed
    assert "'Fantasy'" not in printed and "'Found Family'" not in printed

    # --input: decided with the (fake) discriminator, compared with every trope as approved.
    names = tmp_path / "names.json"
    names.write_text('["Found Family", "found family", "Heist Crew"]', encoding="utf-8")
    out = tmp_path / "trial.json"
    fake = FakeDiscriminator({"Heist Crew": Verdict("accept", "In use.", definition="A team plans a theft.")})
    vectors = {"found family": _vec((5, 1.0)), "Heist Crew": _vec((6, 1.0))}
    code = tool.main(
        ["trial", "--input", str(names), "--out", str(out)], db_manager=manager, discriminator=fake, embed=vectors.get
    )
    assert code == tool.EXIT_OK
    results = [(item["name"], item["result"]) for item in json.loads(out.read_text(encoding="utf-8"))["items"]]
    assert results == [
        ("Found Family", "already_a_trope"),
        ("found family", "alias_spelling"),
        ("Heist Crew", "accept"),
    ]
    (heist,) = fake.asked
    assert {name for name, _d in heist.approved} == {"Found Family", "Mentor Dies", "Fantasy"}

    # The paths that need the review columns: report or refuse, change nothing.
    capsys.readouterr()
    assert tool.main(["trial", "--proposed"], db_manager=manager) == tool.EXIT_REFUSED
    assert tool.main(["list"], db_manager=manager) == tool.EXIT_OK
    assert tool.main(["run", "--dry-run"], db_manager=manager) == tool.EXIT_OK
    # A paid run exits non-zero there, so a misread migrated database is loud in the job status.
    assert tool.main(["run"], db_manager=manager) == tool.EXIT_REFUSED
    assert tool.main(["decide", "--name", "Mentor Dies", "reject", "--reason", "r"], db_manager=manager) == 1
    assert tool.main(["remove", "--name", "Mentor Dies", "--reason", "r"], db_manager=manager) == 1
    assert tool.main(["digest", "--dry-run"], db_manager=manager) == 1
    printed = capsys.readouterr().out
    assert "no proposed tropes before migration a4ff97e8b8da" in printed
    assert printed.count("0 proposed trope(s): migration a4ff97e8b8da is not applied") == 2

    assert _prestate_snapshot(engine) == before
