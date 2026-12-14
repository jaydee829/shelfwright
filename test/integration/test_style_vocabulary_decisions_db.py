"""Decisions on style tags against real rows (GH #72, ADR-085): the two migrations executed,
`service.decide` / `remove` with every side effect the plan pins, the discriminator run as
the job runs it, the classify prompt read from the database, the weekly digest's windows,
and the races a single-pass review cannot see.

No model, search or embedding call: the discriminator and the embedder are fakes."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from agentic_librarian.access import mailer
from agentic_librarian.db.models import (
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    StyleScoutRecord,
    StyleVocabularyDecision,
    StyleVocabularyDigest,
    StyleVocabularyTag,
    WorkStyleTag,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import style_vocabulary as tool
from agentic_librarian.style_vocab import digest, prompt_store, service
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab.discriminator import Calls, Deferral, Outcome, Verdict
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY
from agentic_librarian.style_vocab.prompts import build_classify_prompt
from agentic_librarian.style_vocab.service import DecisionError, TagView, store_scout
from agentic_librarian.style_vocab.vocabulary import Entity
from alembic import command
from test.integration.test_concurrent_trope_links import _join, _release, _run_loser, _wait_until_blocked
from test.integration.test_style_tags_service_db import _catalog, _evidence, _merged

pytestmark = pytest.mark.db_integration

T0 = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
T1 = T0 + timedelta(days=1)
SCRATCH_DB = "alembic_style_decisions_test"
FAKE_VECTOR = [0.001] * service.EMBEDDING_DIMENSIONS


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


def _tag(session, field: str, name: str, scope: str = "book"):
    """A vocabulary row as a plain row (usable after its session closes)."""
    return session.execute(
        select(StyleVocabularyTag.__table__).where(
            StyleVocabularyTag.entity == scope, StyleVocabularyTag.field == field, StyleVocabularyTag.name == name
        )
    ).one()


def _log(session) -> list[tuple]:
    rows = session.execute(
        select(
            StyleVocabularyDecision.vocabulary_id,
            StyleVocabularyDecision.decision,
            StyleVocabularyDecision.decided_by,
            StyleVocabularyDecision.previous_status,
            StyleVocabularyDecision.alias_to,
            StyleVocabularyDecision.definition,
            StyleVocabularyDecision.reason,
        ).order_by(StyleVocabularyDecision.decided_at, StyleVocabularyDecision.id)
    ).all()
    return [tuple(r) for r in rows]


def _work_links(session, work_id: UUID) -> list[tuple[str, str, str, str]]:
    rows = session.execute(
        select(StyleVocabularyTag.field, StyleVocabularyTag.name, StyleVocabularyTag.status, WorkStyleTag.provenance)
        .join(StyleVocabularyTag, StyleVocabularyTag.id == WorkStyleTag.vocabulary_id)
        .where(WorkStyleTag.work_id == work_id)
        .order_by(StyleVocabularyTag.field, StyleVocabularyTag.name)
    ).all()
    return [tuple(r) for r in rows]


def _record(session, work_id: UUID) -> tuple[int, int, int, bool]:
    row = session.execute(
        select(
            StyleScoutRecord.evidence_fields,
            StyleScoutRecord.memory_fields,
            StyleScoutRecord.empty_fields,
            StyleScoutRecord.thin,
        ).where(StyleScoutRecord.work_id == work_id)
    ).one()
    return tuple(row)


def _store_work(manager, work_id, *, evidence=None, proposed=None, memory=None, now=T0):
    with manager.get_session() as session:
        return store_scout(
            session, Entity.WORK, work_id, _merged(Entity.WORK, evidence, proposed, memory), _evidence(), now=now
        )


def _profile(session, author_id) -> dict[str, list[str]]:
    return service.read_author_profiles(session, [author_id]).get(author_id, {})


def _prompt_lines(session) -> str:
    return build_classify_prompt(Entity.WORK, "a note", service.load_vocabulary(session))


# --- the migrations ----------------------------------------------------------------------------------------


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
    command.upgrade(cfg, "b8c9d0e1f2a3")
    engine = create_engine(url)
    yield cfg, engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def test_the_migrations_round_trip_and_a_proposed_category_is_approved_in_place(scratch):
    cfg, engine = scratch
    with engine.begin() as conn:
        work = conn.execute(
            text("INSERT INTO works (id, title) VALUES (gen_random_uuid(), 'Invented') RETURNING id")
        ).scalar()
        edition = conn.execute(
            text("INSERT INTO editions (id, work_id, format) VALUES (gen_random_uuid(), :w, 'audiobook') RETURNING id"),
            {"w": work},
        ).scalar()
        # A scout proposed "Multi-Cast" before the category existed.
        proposed = conn.execute(
            text(
                "INSERT INTO style_vocabulary (id, entity, field, kind, name, match_key, status, created_at) "
                "VALUES (gen_random_uuid(), 'edition', 'performance_type', 'tags', 'Multi-Cast', 'multi cast', "
                "'proposed', now()) RETURNING id"
            )
        ).scalar()
        conn.execute(
            text(
                "INSERT INTO edition_style_tags (edition_id, vocabulary_id, entity, field, kind, provenance, scouted_at) "
                "VALUES (:e, :v, 'edition', 'performance_type', 'tags', 'evidence', now())"
            ),
            {"e": edition, "v": proposed},
        )
        # ...and one spelled exactly as the new category.
        abridged = conn.execute(
            text(
                "INSERT INTO style_vocabulary (id, entity, field, kind, name, match_key, status, created_at) "
                "VALUES (gen_random_uuid(), 'edition', 'performance_type', 'tags', 'Abridged', 'abridged', "
                "'proposed', now()) RETURNING id"
            )
        ).scalar()

    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        rows = {
            r.name: r
            for r in conn.execute(
                text(
                    "SELECT id, name, status, definition, decided_by FROM style_vocabulary "
                    "WHERE entity = 'edition' AND field = 'performance_type'"
                )
            )
        }
        trigger = conn.execute(
            text("SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_style_vocabulary_decisions_append_only'")
        ).scalar()
    assert {name for name, r in rows.items() if r.status == "approved"} == {
        "Solo Narration",
        "Dual Narration",
        "Duet Narration",
        "Full Cast",
        "Read by Author",
        "Sound Design",
        "Multicast",
        "Dramatized",
        "AI Narration",
        "Abridged",
    }
    assert rows["Dual Narration"].definition == "Two narrators split sections by viewpoint."
    # "Abridged" was approved in place (its id, so its links, kept); "Multi-Cast" is another
    # spelling and stays proposed, for the discriminator to alias.
    assert rows["Abridged"].id == abridged and rows["Abridged"].decided_by == "seed"
    assert rows["Multi-Cast"].status == "proposed"
    assert trigger == 1

    # The log refuses UPDATE and DELETE.
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO style_vocabulary_decisions (id, vocabulary_id, decision, decided_by, decided_at, reason, "
                "previous_status) VALUES (gen_random_uuid(), :v, 'reject', 'owner', now(), 'test', 'proposed')"
            ),
            {"v": proposed},
        )
    for statement in ("UPDATE style_vocabulary_decisions SET reason = 'x'", "DELETE FROM style_vocabulary_decisions"):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
            conn.execute(text(statement))

    # Down to before the decisions log: the tables go; the in-place row is proposed again.
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE style_vocabulary_decisions"))
    command.downgrade(cfg, "b8c9d0e1f2a3")
    with engine.connect() as conn:
        names = dict(
            conn.execute(
                text(
                    "SELECT name, status FROM style_vocabulary WHERE entity = 'edition' AND field = 'performance_type'"
                )
            ).all()
        )
        dual = conn.execute(text("SELECT definition FROM style_vocabulary WHERE name = 'Dual Narration'")).scalar()
        tables = set(conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
    assert names["Abridged"] == "proposed" and "Multicast" not in names and "Dramatized" not in names
    assert dual == "Narrators split sections by viewpoint."
    assert not {"style_vocabulary_decisions", "style_vocabulary_digests"} & tables

    # Back up, link the new category, and the data downgrade refuses to delete it.
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        multicast = conn.execute(text("SELECT id FROM style_vocabulary WHERE name = 'Multicast'")).scalar()
        conn.execute(
            text(
                "INSERT INTO edition_style_tags (edition_id, vocabulary_id, entity, field, kind, provenance, scouted_at) "
                "VALUES (:e, :v, 'edition', 'performance_type', 'tags', 'evidence', now())"
            ),
            {"e": edition, "v": multicast},
        )
    with pytest.raises(RuntimeError, match="refusing to downgrade"):
        command.downgrade(cfg, "c9d0e1f2a3b4")


# --- the prompt reads the database ---------------------------------------------------------------------------


GOLDEN = __import__("json").loads(
    (
        __import__("pathlib").Path(__file__).resolve().parents[2] / "test" / "data" / "style_prompt_golden.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("entity", list(Entity))
def test_the_migrated_vocabulary_renders_the_golden_classify_prompt(manager, entity):
    """THE proof on a real database: with the seeded tags, the prompt the scout now builds
    from the database is byte for byte the one it built from the seed constant."""
    from test.unit.style_prompt_cases import _NOTE

    with manager.get_session() as session:
        vocabulary = service.load_vocabulary(session)
    with prompt_store.pinned(GOLDEN["cases"][f"classify/{entity.value}"]["prompts"]):
        assert build_classify_prompt(entity, _NOTE, vocabulary) == GOLDEN["cases"][f"classify/{entity.value}"]["text"]


# --- decide ---------------------------------------------------------------------------------------------------


def test_accepting_makes_existing_links_visible_with_no_rescout_and_reaches_the_next_prompt(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    author = ids["authors"][0]
    _store_work(manager, first, evidence={"pacing": ["Brisk"]}, proposed={"tone": ["Cozy"]})
    _store_work(manager, second, evidence={"pacing": ["Brisk"]}, proposed={"tone": ["Cozy"]})
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy")
        assert cozy.status == "proposed" and service.entity_tags(session, Entity.WORK, first).get("tone") is None
        assert _record(session, first) == (1, 0, 13, True)
        assert "Cozy" not in _prompt_lines(session)
        links_before = session.execute(select(func.count()).select_from(WorkStyleTag)).scalar_one()

    with manager.get_session() as session:
        result = service.decide(
            session,
            cozy.id,
            service.ACCEPT,
            decided_by=service.DISCRIMINATOR,
            reason="Reviewers use it for gentle, safe stories.",
            definition="Comfortable, safe and gentle.",
            embedding=FAKE_VECTOR,
            evidence={"research_model": "m", "search_queries": ['"cozy" book review']},
            now=T1,
        )
    assert (result.decision, result.status, result.links_repointed, result.records_refreshed) == (
        "accept",
        "approved",
        0,
        2,
    )
    assert result.affected_authors == (author,)
    assert tool.recompute_authors(manager, result.affected_authors) == 0

    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy")
        assert (cozy.status, cozy.decided_by, cozy.decided_at, cozy.reason, cozy.definition, cozy.alias_to) == (
            "approved",
            "discriminator",
            T1,
            "Reviewers use it for gentle, safe stories.",
            "Comfortable, safe and gentle.",
            None,
        )
        assert list(cozy.embedding) == pytest.approx(FAKE_VECTOR)
        # Visible at once on both works, with no re-scout, and no link was added or moved.
        assert service.read_tags(session, Entity.WORK, [first, second]) == {
            w: {"pacing": [TagView("Brisk", EVIDENCE, 2)], "tone": [TagView("Cozy", EVIDENCE, None)]}
            for w in (first, second)
        }
        assert session.execute(select(func.count()).select_from(WorkStyleTag)).scalar_one() == links_before
        # The scout record now counts tone as evidence-backed.
        assert _record(session, first) == (2, 0, 12, True)
        assert _profile(session, author)["tone"] == ["Cozy"]
        assert "  - Cozy: Comfortable, safe and gentle." in _prompt_lines(session)
        (entry,) = _log(session)
        assert entry == (
            cozy.id,
            "accept",
            "discriminator",
            "proposed",
            None,
            "Comfortable, safe and gentle.",
            "Reviewers use it for gentle, safe stories.",
        )
        evidence = session.execute(select(StyleVocabularyDecision.evidence)).scalar_one()
        assert evidence == {"research_model": "m", "search_queries": ['"cozy" book review']}


def test_an_alias_repoints_links_merges_duplicates_and_resolves_the_same_suggestion_next_time(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=3)
    first, second, third = ids["works"]
    _store_work(manager, first, proposed={"tone": ["Emotional Intense"]}, evidence={"pacing": ["Brisk"]})
    # The second work already carries the target from memory and proposes the variant too.
    _store_work(
        manager,
        second,
        evidence={"pacing": ["Brisk"]},
        proposed={"tone": ["Emotional Intense"]},
        memory={"tone": ["Emotionally Intense"]},
    )
    with manager.get_session() as session:
        variant = _tag(session, "tone", "Emotional Intense")
        target = _tag(session, "tone", "Emotionally Intense")
        assert ("tone", "Emotionally Intense", "approved", MEMORY) in _work_links(session, second)

    with manager.get_session() as session:
        result = service.decide(
            session,
            variant.id,
            service.ALIAS,
            decided_by=service.DISCRIMINATOR,
            reason="A misspelling of an approved tag.",
            alias_to=target.id,
            now=T1,
        )
    assert (result.links_repointed, result.links_merged, result.alias_to) == (1, 1, target.id)

    with manager.get_session() as session:
        variant = _tag(session, "tone", "Emotional Intense")
        assert (variant.status, variant.alias_to, variant.decided_by) == ("rejected", target.id, "discriminator")
        assert _work_links(session, first) == [
            ("pacing", "Brisk", "approved", EVIDENCE),
            ("tone", "Emotionally Intense", "approved", EVIDENCE),
        ]
        # Merged, not duplicated; evidence wins over memory.
        assert _work_links(session, second) == [
            ("pacing", "Brisk", "approved", EVIDENCE),
            ("tone", "Emotionally Intense", "approved", EVIDENCE),
        ]
        assert (
            session.execute(
                select(func.count()).select_from(WorkStyleTag).where(WorkStyleTag.vocabulary_id == variant.id)
            ).scalar_one()
            == 0
        )
        assert _record(session, second) == (2, 0, 12, True)
        assert _log(session)[0][1:5] == ("alias", "discriminator", "proposed", target.id)

    # A later scout writing the variant gets the target, with no new proposal.
    stored = _store_work(manager, third, evidence={"tone": ["Emotional Intense"]})
    assert stored.created_proposals == ()
    with manager.get_session() as session:
        assert _work_links(session, third) == [("tone", "Emotionally Intense", "approved", EVIDENCE)]


def test_a_reject_keeps_the_links_unread_and_the_same_suggestion_is_dropped_next_time(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    _store_work(manager, first, proposed={"style": ["Atmospheric"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        tag = _tag(session, "style", "Atmospheric")
        result = service.decide(
            session, tag.id, service.REJECT, decided_by=service.DISCRIMINATOR, reason="A tone tag, not a style.", now=T1
        )
    assert result.status == "rejected" and result.links_repointed == 0
    with manager.get_session() as session:
        assert ("style", "Atmospheric", "rejected", EVIDENCE) in _work_links(session, first)
        assert "style" not in service.entity_tags(session, Entity.WORK, first)
    stored = _store_work(manager, second, proposed={"style": ["Atmospheric"]}, evidence={"pacing": ["Brisk"]})
    assert [d.reason for d in stored.dropped] == ["rejected_tag"]


@pytest.mark.parametrize(
    ("setup", "decision", "decided_by", "message"),
    [
        # An alias must point at an approved tag of the SAME field (here: a style tag).
        ("alias_other_field", service.ALIAS, service.DISCRIMINATOR, "is a book 'style' tag, not book 'tone'"),
        ("alias_proposed", service.ALIAS, service.DISCRIMINATOR, "is proposed, not approved"),
        ("alias_rejected", service.ALIAS, service.DISCRIMINATOR, "is rejected, not approved"),
        ("alias_missing", service.ALIAS, service.DISCRIMINATOR, "does not exist"),
        ("scale", service.REJECT, service.OWNER, "scales are never decided"),
        ("approved", service.REJECT, service.DISCRIMINATOR, "is approved"),
        ("closed_accept", service.ACCEPT, service.DISCRIMINATOR, "closed list"),
        ("no_definition", service.ACCEPT, service.DISCRIMINATOR, "definition is required"),
    ],
)
def test_a_failed_decision_writes_nothing_and_leaves_the_tag_as_it_was(manager, setup, decision, decided_by, message):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], proposed={"tone": ["Spooky", "Eerie"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        spooky, eerie = _tag(session, "tone", "Spooky"), _tag(session, "tone", "Eerie")
        alias_to = None
        subject = spooky.id
        if setup == "alias_other_field":
            alias_to = _tag(session, "style", "Lyrical").id
        elif setup == "alias_proposed":
            alias_to = eerie.id
        elif setup == "alias_rejected":
            service.decide(session, eerie.id, service.REJECT, decided_by=service.OWNER, reason="no", now=T0)
            alias_to = eerie.id
        elif setup == "alias_missing":
            alias_to = UUID(int=7)
        elif setup == "scale":
            subject = _tag(session, "pacing", "Brisk").id
        elif setup == "approved":
            subject = _tag(session, "tone", "Dark").id
        elif setup == "closed_accept":
            session.execute(
                text(
                    "INSERT INTO style_vocabulary (id, entity, field, kind, name, match_key, status, created_at) "
                    "VALUES (gen_random_uuid(), 'edition', 'performance_type', 'tags', 'Radio Play', 'radio play', "
                    "'proposed', now())"
                )
            )
            subject = _tag(session, "performance_type", "Radio Play", "edition").id
    with manager.get_session() as session:
        before_status = session.get(StyleVocabularyTag, subject).status
        before_log = len(_log(session))
    with pytest.raises(DecisionError, match=message), manager.get_session() as session:
        service.decide(
            session,
            subject,
            decision,
            decided_by=decided_by,
            reason="a reason",
            alias_to=alias_to,
            definition="A definition here." if setup != "no_definition" else None,
            now=T1,
        )
    with manager.get_session() as session:
        assert session.get(StyleVocabularyTag, subject).status == before_status
        assert len(_log(session)) == before_log
        assert _tag(session, "tone", "Spooky").alias_to is None


def test_remove_keeps_links_unread_and_reapproving_undoes_it(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    work, author = ids["works"][0], ids["authors"][0]
    _store_work(manager, work, evidence={"tone": ["Gritty"], "pacing": ["Brisk"]})
    with manager.get_session() as session:
        gritty = _tag(session, "tone", "Gritty")
        assert _profile(session, author)["tone"] == ["Gritty"]
        result = service.remove(session, gritty.id, reason="Too close to Grim.", now=T1)
    assert result.affected_authors == (author,) and result.records_refreshed == 1
    tool.recompute_authors(manager, result.affected_authors)
    with manager.get_session() as session:
        gritty = _tag(session, "tone", "Gritty")
        assert (gritty.status, gritty.decided_by, gritty.alias_to) == ("rejected", "owner", None)
        assert ("tone", "Gritty", "rejected", EVIDENCE) in _work_links(session, work)
        assert "tone" not in service.entity_tags(session, Entity.WORK, work)
        assert "tone" not in _profile(session, author)
        assert _record(session, work) == (1, 0, 13, True)
        assert "Gritty" not in _prompt_lines(session)

    with manager.get_session() as session:
        undone = service.decide(
            session,
            gritty.id,
            service.ACCEPT,
            decided_by=service.OWNER,
            reason="Removed by mistake.",
            now=T1 + timedelta(hours=1),
        )
    tool.recompute_authors(manager, undone.affected_authors)
    with manager.get_session() as session:
        gritty = _tag(session, "tone", "Gritty")
        assert (gritty.status, gritty.definition) == ("approved", "Rough, unglamorous realism.")
        assert service.entity_tags(session, Entity.WORK, work)["tone"] == [TagView("Gritty", EVIDENCE, None)]
        assert _profile(session, author)["tone"] == ["Gritty"]
        assert "  - Gritty: Rough, unglamorous realism." in _prompt_lines(session)
        assert [e[1:4] for e in _log(session)] == [("remove", "owner", "approved"), ("accept", "owner", "rejected")]


def test_remove_with_an_alias_moves_the_links_and_flattens_aliases_that_pointed_at_it(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    _store_work(manager, first, proposed={"tone": ["Grimdark"]}, evidence={"tone": ["Gritty"]})
    with manager.get_session() as session:
        grimdark, gritty, grim = (_tag(session, "tone", n) for n in ("Grimdark", "Gritty", "Grim"))
        service.decide(
            session,
            grimdark.id,
            service.ALIAS,
            decided_by=service.DISCRIMINATOR,
            reason="x",
            alias_to=gritty.id,
            now=T0,
        )
    _store_work(manager, second, evidence={"tone": ["Gritty", "Grim"]})
    with manager.get_session() as session:
        result = service.remove(session, gritty.id, reason="Merged into Grim.", alias_to=grim.id, now=T1)
    assert (result.links_repointed, result.links_merged, result.aliases_repointed) == (1, 1, 1)
    with manager.get_session() as session:
        assert _tag(session, "tone", "Grimdark").alias_to == grim.id  # no chain through Gritty
        assert _work_links(session, first) == [("tone", "Grim", "approved", EVIDENCE)]
        assert _work_links(session, second) == [("tone", "Grim", "approved", EVIDENCE)]
        with pytest.raises(DecisionError, match="only an approved tag can be removed"):
            service.remove(session, gritty.id, reason="again")


# --- the run ----------------------------------------------------------------------------------------------------


class FakeDiscriminator:
    def __init__(self, answers):
        self.answers = answers
        self.asked: list[disc.Proposal] = []

    def decide(self, proposal):
        self.asked.append(proposal)
        return Outcome(
            proposal,
            self.answers[proposal.name],
            Calls(grounded=disc.WORST_CASE_GROUNDED_CALLS, ungrounded=1, search_queries=1),
        )


def _fake_embed(text: str) -> list[float]:
    return [float((hash(text) % 7) + 1)] + [0.0] * (service.EMBEDDING_DIMENSIONS - 1)


def test_the_run_decides_defers_and_backs_off_as_the_job_runs_it(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    _store_work(
        manager, first, proposed={"tone": ["Cozy", "Emotional Intense", "Spooky"]}, evidence={"pacing": ["Brisk"]}
    )
    _store_work(manager, second, proposed={"tone": ["Cozy"]}, evidence={"pacing": ["Brisk"]})
    fake = FakeDiscriminator(
        {
            "Cozy": Verdict("accept", "In common use.", definition="Comfortable, safe and gentle.", evidence={"m": 1}),
            "Emotional Intense": Verdict("alias", "Misspelt.", alias_to="Emotionally Intense"),
            "Spooky": Deferral(disc.SEARCH_MISSED_TERM),
        }
    )
    result = tool.run(manager, fake, embed=_fake_embed, now=T1)

    assert sorted(p.name for p in fake.asked) == ["Cozy", "Emotional Intense", "Spooky"]
    cozy_asked = next(p for p in fake.asked if p.name == "Cozy")
    assert cozy_asked.samples and all(s.startswith("Invented Title") for s in cozy_asked.samples)
    assert cozy_asked.neighbours and {n.name for n in cozy_asked.neighbours} <= {
        name for name, _d in cozy_asked.approved
    }
    assert (len(result.decided), len(result.deferred), result.grounded_calls, result.exit_code) == (
        2,
        1,
        3 * disc.WORST_CASE_GROUNDED_CALLS,
        0,
    )
    with manager.get_session() as session:
        assert _tag(session, "tone", "Cozy").status == "approved"
        assert _tag(session, "tone", "Cozy").embedding is not None
        assert _tag(session, "tone", "Emotional Intense").status == "rejected"
        assert _tag(session, "tone", "Spooky").status == "proposed"
        decisions = sorted(e[1] for e in _log(session))
        assert decisions == ["accept", "alias", "deferred"]

    # The next day's run: Spooky was deferred hours ago, so it waits; nothing else is proposed.
    again = FakeDiscriminator({})
    second_run = tool.run(manager, again, embed=_fake_embed, now=datetime.now(UTC))
    assert again.asked == [] and second_run.skipped_recent == 1


def test_a_second_run_at_once_refuses_and_spends_nothing(manager):
    holder = manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        assert holder.execute(tool.RUN_LOCK, {"namespace": tool.RUN_LOCK_NAMESPACE}).scalar()
        fake = FakeDiscriminator({})
        with pytest.raises(tool.RunRefusedError):
            tool.run(manager, fake, embed=None)
        assert fake.asked == []
    finally:
        holder.execute(tool.RUN_UNLOCK, {"namespace": tool.RUN_LOCK_NAMESPACE})
        holder.close()


def test_the_cap_reserves_the_worst_case_before_each_proposal(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(
        manager, ids["works"][0], proposed={"tone": ["Cozy", "Spooky", "Eerie"]}, evidence={"pacing": ["Brisk"]}
    )
    fake = FakeDiscriminator({n: Deferral("x") for n in ("Cozy", "Spooky", "Eerie")})
    result = tool.run(manager, fake, embed=None, max_grounded_calls=disc.WORST_CASE_GROUNDED_CALLS * 2 - 1)
    assert len(fake.asked) == 1 and result.not_started == 2


# --- races --------------------------------------------------------------------------------------------------------


def test_an_alias_decided_while_a_store_links_the_old_tag_is_repaired_by_the_next_sweep(manager):
    """A scout store that planned with the tag still proposed inserts its link after the
    alias commits. The decision does not wait for it (no deadlock); the sweep moves the link."""
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    _store_work(manager, first, proposed={"tone": ["Emotional Intense"]}, evidence={"pacing": ["Brisk"]})
    holder = Session(manager.engine)
    thread = None
    try:
        store_scout(
            holder,
            Entity.WORK,
            second,
            _merged(Entity.WORK, {"pacing": ["Brisk"]}, {"tone": ["Emotional Intense"]}),
            _evidence(),
            now=T0,
        )  # uncommitted: holds the second work's lock and a link to the proposed tag
        with manager.get_session() as session:
            variant = _tag(session, "tone", "Emotional Intense")
            target = _tag(session, "tone", "Emotionally Intense")
        thread, outcome = _run_loser(lambda: _decide_alias(manager, variant.id, target.id))
        result = _join(thread, outcome)  # finishes while the store is still open: no wait, no deadlock
        assert result.links_repointed == 1
        holder.commit()
    finally:
        _release(holder, thread)
    with manager.get_session() as session:
        assert ("tone", "Emotional Intense", "rejected", EVIDENCE) in _work_links(session, second)
    with manager.get_session() as session:
        swept = service.repoint_aliased_links(session)
    assert swept is not None and swept.links_repointed == 1
    with manager.get_session() as session:
        assert ("tone", "Emotionally Intense", "approved", EVIDENCE) in _work_links(session, second)
        assert service.repoint_aliased_links(session) is None


def _decide_alias(manager, variant, target):
    with manager.get_session() as session:
        return service.decide(
            session, variant, service.ALIAS, decided_by=service.DISCRIMINATOR, reason="x", alias_to=target, now=T1
        )


def test_two_decisions_on_one_tag_are_serialized_and_the_second_is_refused(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], proposed={"tone": ["Cozy"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy").id
    holder = Session(manager.engine)
    thread = None
    try:
        service.decide(
            holder, cozy, service.ACCEPT, decided_by=service.DISCRIMINATOR, reason="a", definition="Safe and warm."
        )
        thread, outcome = _run_loser(lambda: _reject(manager, cozy))
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
        thread.join(timeout=30)
        assert isinstance(outcome.get("error"), DecisionError) and "is approved" in str(outcome["error"])
    finally:
        _release(holder, thread)
    with manager.get_session() as session:
        assert _tag(session, "tone", "Cozy").status == "approved"
        assert [e[1] for e in _log(session)] == ["accept"]


def _reject(manager, vocabulary_id):
    with manager.get_session() as session:
        return service.decide(session, vocabulary_id, service.REJECT, decided_by=service.DISCRIMINATOR, reason="b")


# --- the digest -------------------------------------------------------------------------------------------------


FAKE_CONFIG = mailer.MailConfig(
    host="smtp.example.invalid",
    port=465,
    username="relay",
    password="not-a-secret",
    mail_from="sender@example.invalid",
    notify_to="operator@example.invalid",
    base_url="https://example.invalid",
)


def test_the_digest_covers_each_window_once_and_a_failed_send_loses_nothing(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], proposed={"tone": ["Cozy", "Spooky"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        cozy, spooky = _tag(session, "tone", "Cozy"), _tag(session, "tone", "Spooky")
        service.decide(
            session,
            cozy.id,
            service.ACCEPT,
            decided_by=service.DISCRIMINATOR,
            reason="In common use.",
            definition="Comfortable and safe.",
            now=T0,
        )
    sent: list = []

    def send(config, message, *, wait_seconds):
        sent.append(message)
        return mailer.SENT

    first = digest.run_digest(manager, now=T0 + timedelta(hours=1), config=FAKE_CONFIG, send=send)
    assert (first.status, first.decisions, first.start) == ("sent", 1, T0)
    (message,) = sent
    assert message["To"].addresses[0].addr_spec == "operator@example.invalid"
    body = message.get_content()
    assert "- book tone: Cozy - Comfortable and safe. (carried by 1; discriminator). Why: In common use." in body
    assert "Still waiting for a decision: 1 proposed tag(s)." in body
    assert "Invented" not in body  # no title, no person

    # Nothing new: nothing sent, nothing recorded.
    assert digest.run_digest(manager, now=T1, config=FAKE_CONFIG, send=send).status == "nothing"
    assert len(sent) == 1

    with manager.get_session() as session:
        service.decide(session, spooky.id, service.REJECT, decided_by=service.DISCRIMINATOR, reason="Vague.", now=T1)
    failed = digest.run_digest(
        manager, now=T1 + timedelta(hours=1), config=FAKE_CONFIG, send=lambda *a, **k: mailer.NOT_SENT
    )
    assert failed.status == "not_sent"
    later = digest.run_digest(manager, now=T1 + timedelta(days=7), config=FAKE_CONFIG, send=send)
    assert (later.status, later.start, later.decisions) == ("sent", T0 + timedelta(hours=1), 1)
    assert "- book tone: Spooky (discriminator). Why: Vague." in sent[-1].get_content()
    with manager.get_session() as session:
        windows = session.execute(
            select(StyleVocabularyDigest.period_start, StyleVocabularyDigest.period_end).order_by(
                StyleVocabularyDigest.period_end
            )
        ).all()
    assert [tuple(w) for w in windows] == [
        (T0, T0 + timedelta(hours=1)),
        (T0 + timedelta(hours=1), T1 + timedelta(days=7)),
    ]


def test_the_digest_job_without_mail_settings_records_nothing(manager, monkeypatch):
    for name in ("SMTP_USERNAME", "SMTP_PASSWORD", "ACCESS_REQUEST_NOTIFY_TO", "APP_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], proposed={"tone": ["Cozy"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        service.decide(
            session,
            _tag(session, "tone", "Cozy").id,
            service.REJECT,
            decided_by=service.OWNER,
            reason="no",
            now=datetime.now(UTC) - timedelta(hours=1),
        )
    assert digest.main(manager) == 1  # main runs on the real clock
    with manager.get_session() as session:
        assert session.execute(select(func.count()).select_from(StyleVocabularyDigest)).scalar_one() == 0


def test_author_profiles_follow_an_accept_on_the_scouted_profile(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    author = ids["authors"][0]
    with manager.get_session() as session:
        store_scout(
            session,
            Entity.AUTHOR,
            author,
            _merged(Entity.AUTHOR, {"pacing": ["Brisk"]}, {"tone": ["Cozy"]}),
            _evidence(prompt_versions={"research_author": 1, "classify": 1}),
            now=T0,
        )
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy")
        assert (
            session.execute(
                select(func.count())
                .select_from(AuthorScoutedStyleTag)
                .where(AuthorScoutedStyleTag.vocabulary_id == cozy.id)
            ).scalar_one()
            == 1
        )
        result = service.decide(
            session, cozy.id, service.ACCEPT, decided_by=service.OWNER, reason="ok", definition="Safe and warm.", now=T1
        )
    assert result.affected_authors == (author,)
    tool.recompute_authors(manager, result.affected_authors)
    with manager.get_session() as session:
        assert "Cozy" in _profile(session, author)["tone"]
        assert (
            session.execute(
                select(func.count()).select_from(AuthorStyleTag).where(AuthorStyleTag.vocabulary_id == cozy.id)
            ).scalar_one()
            == 1
        )


def test_a_removed_tag_of_a_closed_list_can_be_reapproved_but_never_gains_a_new_one(manager):
    with manager.get_session() as session:
        abridged = _tag(session, "performance_type", "Abridged", "edition")
        service.remove(session, abridged.id, reason="Testing removal.", now=T0)
    with manager.get_session() as session:
        service.decide(session, abridged.id, service.ACCEPT, decided_by=service.OWNER, reason="Restored.", now=T1)
    with manager.get_session() as session:
        restored = _tag(session, "performance_type", "Abridged", "edition")
        assert (restored.status, restored.definition) == ("approved", "A shortened version of the text.")
        vocabulary = service.load_vocabulary(session)
        assert "Abridged" in vocabulary.get(Entity.EDITION, "performance_type").approved_names


def test_a_decision_in_flight_when_the_digest_starts_is_in_that_digest(manager):
    """Review finding (PR #218): a decision timed before it committed could fall behind a
    window the digest had already read and sent. The digest now waits for the decision lock
    and both take the database's clock after it."""
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], proposed={"tone": ["Cozy"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy").id
    sent: list = []

    def send(config, message, *, wait_seconds):
        sent.append(message.get_content())
        return mailer.SENT

    holder = Session(manager.engine)
    thread = None
    try:
        service.decide(holder, cozy, service.REJECT, decided_by=service.OWNER, reason="Too vague.")  # not committed
        thread, outcome = _run_loser(lambda: digest.run_digest(manager, config=FAKE_CONFIG, send=send))
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
        result = _join(thread, outcome)
    finally:
        _release(holder, thread)
    assert result.status == "sent" and result.decisions == 1
    assert "- book tone: Cozy (owner). Why: Too vague." in sent[0]


def test_a_decision_made_while_the_digest_sends_falls_in_the_next_window(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], proposed={"tone": ["Cozy"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy").id
    holder = Session(manager.engine)
    thread = None
    try:
        window_end = service.lock_decisions(holder)  # what a digest holds while it sends
        thread, outcome = _run_loser(lambda: _reject(manager, cozy))
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
        _join(thread, outcome)
    finally:
        _release(holder, thread)
    with manager.get_session() as session:
        decided_at = session.execute(select(StyleVocabularyDecision.decided_at)).scalar_one()
        assert decided_at > window_end
        found = service.decisions_between(session, window_end, decided_at + timedelta(seconds=1))
        assert [e.name for e in found] == ["Cozy"]


# --- the adversarial review's findings (PR #218) -------------------------------------------------


def test_an_alias_waits_for_a_store_on_the_same_entity_and_then_moves_what_it_committed(manager):
    """Finding: a decision changed an entity's links without the entity lock a store holds,
    so the two could deadlock, or the alias's two statements could delete a link the store
    had just committed. Now the decision waits for the store, then moves its links."""
    with manager.get_session() as session:
        ids = _catalog(session)
    work = ids["works"][0]
    _store_work(manager, work, proposed={"tone": ["Emotional Intense"]}, evidence={"pacing": ["Brisk"]})
    with manager.get_session() as session:
        variant = _tag(session, "tone", "Emotional Intense").id
        target = _tag(session, "tone", "Emotionally Intense").id
    holder = Session(manager.engine)
    thread = None
    try:
        # A re-scout of the same work, still open: it rewrites the work's links with both tags.
        store_scout(
            holder,
            Entity.WORK,
            work,
            _merged(
                Entity.WORK, {"pacing": ["Brisk"]}, {"tone": ["Emotional Intense"]}, {"tone": ["Emotionally Intense"]}
            ),
            _evidence(),
            now=T1,
        )
        thread, outcome = _run_loser(lambda: _decide_alias(manager, variant, target))
        _wait_until_blocked(manager, thread, holder)  # the decision waits on the work's lock
        holder.commit()
        result = _join(thread, outcome)
    finally:
        _release(holder, thread)
    assert (result.links_repointed, result.links_merged) == (0, 1)
    with manager.get_session() as session:
        assert _work_links(session, work) == [
            ("pacing", "Brisk", "approved", EVIDENCE),
            ("tone", "Emotionally Intense", "approved", EVIDENCE),
        ]


def test_a_refused_verdict_and_a_database_error_are_logged_as_deferrals_and_the_run_goes_on(manager, monkeypatch):
    """Findings: a verdict the service refused was not logged (so it came first again every
    day, re-buying its model calls), and any database error ended the whole run."""
    from sqlalchemy.exc import OperationalError

    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(
        manager, ids["works"][0], proposed={"tone": ["Cozy", "Spooky", "Eerie"]}, evidence={"pacing": ["Brisk"]}
    )
    fake = FakeDiscriminator(
        {
            "Cozy": Verdict("alias", "Gone.", alias_to="Gritty"),  # the target is removed below
            "Spooky": Verdict("reject", "Vague."),
            "Eerie": Verdict("reject", "Vague too."),
        }
    )
    with manager.get_session() as session:
        service.remove(session, _tag(session, "tone", "Gritty").id, reason="Removed before the run.")
    real_decide = service.decide
    failures = {"left": 2}

    def flaky(session, vocabulary_id, decision, **kwargs):
        if vocabulary_id == spooky and failures["left"]:
            failures["left"] -= 1
            raise OperationalError("UPDATE style_vocabulary", {}, Exception("connection reset"))
        return real_decide(session, vocabulary_id, decision, **kwargs)

    with manager.get_session() as session:
        spooky = _tag(session, "tone", "Spooky").id
    monkeypatch.setattr(service, "decide", flaky)

    result = tool.run(manager, fake, embed=None)

    assert sorted(label for label, _error in result.refused) == ["book/tone: Cozy", "book/tone: Spooky"]
    assert [p.name for p, _v in result.decided] == ["Eerie"]
    with manager.get_session() as session:
        statuses = {n: _tag(session, "tone", n).status for n in ("Cozy", "Spooky", "Eerie")}
        assert statuses == {"Cozy": "proposed", "Spooky": "proposed", "Eerie": "rejected"}
        deferred = dict(
            session.execute(
                select(StyleVocabularyTag.name, StyleVocabularyDecision.reason)
                .join(StyleVocabularyTag, StyleVocabularyTag.id == StyleVocabularyDecision.vocabulary_id)
                .where(StyleVocabularyDecision.decision == "deferred")
            ).all()
        )
    assert set(deferred) == {"Cozy", "Spooky"}
    assert deferred["Cozy"].startswith("refused: alias target 'Gritty' is rejected")
    # Both now wait out the backoff instead of coming first tomorrow.
    again = FakeDiscriminator({})
    tool.run(manager, again, embed=None)
    assert again.asked == []


# --- every approved tag gets an embedding (found on prod 2026-12-14) --------------------------------------------
#
# Seven approved tags had none: three the owner accepted by hand (`decide accept` passed no
# embedder) and the four `performance_type` tags migration d0e1f2a3b4c5 inserted. A free-text
# style request maps to tags through those embeddings, so an unembedded tag cannot be asked for.

NEW_PERFORMANCE_TYPES = ("Abridged", "AI Narration", "Dramatized", "Multicast")
COZY_TEXT = "tone: Cozy — Comfortable, safe and gentle."


def _vector_for(text_: str) -> list[float]:
    return [float(len(text_))] + [0.0] * (service.EMBEDDING_DIMENSIONS - 1)


class _Embedder:
    """Records every text it is asked for; can be told to fail like an exhausted quota."""

    def __init__(self, fail: bool = False):
        self.texts: list[str] = []
        self.fail = fail

    def __call__(self, text_: str) -> list[float]:
        self.texts.append(text_)
        if self.fail:
            raise RuntimeError("quota exhausted")
        return _vector_for(text_)


def _embed_every_approved(manager) -> None:
    """Prod after the backfill: every approved tag already has an embedding."""
    with manager.get_session() as session:
        session.execute(
            update(StyleVocabularyTag).where(StyleVocabularyTag.status == "approved").values(embedding=FAKE_VECTOR)
        )


def _accept_cozy_args() -> list[str]:
    return [
        "decide",
        "--scope",
        "book",
        "--field",
        "tone",
        "--name",
        "cozy",
        "accept",
        "--definition",
        "  Comfortable,   safe and gentle. ",
        "--reason",
        "In common use.",
    ]


def test_an_owner_accept_of_a_proposal_with_no_embedding_stores_one_built_from_the_stored_row(manager, capsys):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    author = ids["authors"][0]
    for work in (first, second):
        _store_work(manager, work, evidence={"pacing": ["Brisk"]}, proposed={"tone": ["Cozy"]})
    _embed_every_approved(manager)
    embed = _Embedder()

    assert tool.main(_accept_cozy_args(), db_manager=manager, embed=embed) == 0

    # The text is built from the row as stored (canonical name, cleaned definition): the same
    # text the backfill command would embed.
    assert embed.texts == [COZY_TEXT]
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy")
        assert (cozy.status, cozy.decided_by, cozy.definition, cozy.reason, cozy.alias_to) == (
            "approved",
            "owner",
            "Comfortable, safe and gentle.",
            "In common use.",
            None,
        )
        assert list(cozy.embedding) == pytest.approx(_vector_for(COZY_TEXT))
        assert service.tags_without_embedding(session) == []
        assert _log(session) == [
            (cozy.id, "accept", "owner", "proposed", None, "Comfortable, safe and gentle.", "In common use.")
        ]
        assert service.read_tags(session, Entity.WORK, [first, second]) == {
            w: {"pacing": [TagView("Brisk", EVIDENCE, 2)], "tone": [TagView("Cozy", EVIDENCE, None)]}
            for w in (first, second)
        }
        assert _record(session, first) == (2, 0, 12, True)
        assert _profile(session, author)["tone"] == ["Cozy"]
    out = capsys.readouterr().out
    assert "embedding stored" in out and "WARNING" not in out


def test_an_owner_accept_whose_embedding_fails_is_approved_with_a_warning_and_the_next_run_fills_it(manager, capsys):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], evidence={"pacing": ["Brisk"]}, proposed={"tone": ["Cozy"]})
    _embed_every_approved(manager)

    assert tool.main(_accept_cozy_args(), db_manager=manager, embed=_Embedder(fail=True)) == 0

    out = capsys.readouterr().out
    assert "WARNING" in out and "book/tone: Cozy" in out and "embed_style_vocabulary.py --apply" in out
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy")
        assert (cozy.status, cozy.definition, cozy.embedding) == ("approved", "Comfortable, safe and gentle.", None)
        assert [e[:4] for e in _log(session)] == [(cozy.id, "accept", "owner", "proposed")]
        assert [t.name for t in service.tags_without_embedding(session)] == ["Cozy"]

    # The safety net: the next discriminator run embeds it before deciding anything.
    embed = _Embedder()
    result = tool.run(manager, FakeDiscriminator({}), embed=embed)

    assert (result.tags_embedded, result.tags_left, result.exit_code) == (1, (), 0)
    assert embed.texts == [COZY_TEXT]
    assert "embedded 1 approved tag(s) that had no embedding" in capsys.readouterr().out
    with manager.get_session() as session:
        assert list(_tag(session, "tone", "Cozy").embedding) == pytest.approx(_vector_for(COZY_TEXT))
        assert len(_log(session)) == 1  # filling an embedding is not a decision


@pytest.mark.parametrize(
    ("definition", "re_embedded"),
    [(None, False), ("Rough, unglamorous realism.", False), ("Gritty and harsh.", True)],
    ids=["no-definition", "same-definition", "new-definition"],
)
def test_reapproving_a_removed_tag_keeps_its_embedding_unless_its_definition_changed(manager, definition, re_embedded):
    """A stored embedding describes the definition it was built from: a re-approval that
    rewrites the definition must not keep the old vector (the backfill never overwrites)."""
    _embed_every_approved(manager)
    with manager.get_session() as session:
        # The database clock, as the CLI's accept below uses: the log orders the two by it.
        service.remove(session, _tag(session, "tone", "Gritty").id, reason="Too close to Grim.")
    args = ["decide", "--scope", "book", "--field", "tone", "--name", "Gritty", "accept", "--reason", "A mistake."]
    if definition:
        args += ["--definition", definition]
    embed = _Embedder()

    assert tool.main(args, db_manager=manager, embed=embed) == 0

    stored_definition = definition or "Rough, unglamorous realism."
    with manager.get_session() as session:
        gritty = _tag(session, "tone", "Gritty")
        assert (gritty.status, gritty.definition) == ("approved", stored_definition)
        if re_embedded:
            assert embed.texts == ["tone: Gritty — Gritty and harsh."]
            assert list(gritty.embedding) == pytest.approx(_vector_for(embed.texts[0]))
        else:
            assert embed.texts == []
            assert list(gritty.embedding) == pytest.approx(FAKE_VECTOR)
        log = _log(session)
        assert [e[1:4] for e in log] == [("remove", "owner", "approved"), ("accept", "owner", "rejected")]
        assert log[1][5:] == (stored_definition, "A mistake.")


@pytest.mark.parametrize("fails", [False, True], ids=["embedded", "embedding-fails"])
def test_a_discriminator_accept_embeds_the_stored_row_or_reports_the_tag_left_without_one(manager, capsys, fails):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], evidence={"pacing": ["Brisk"]}, proposed={"tone": ["Cozy"]})
    _embed_every_approved(manager)
    fake = FakeDiscriminator(
        {"Cozy": Verdict("accept", "In common use.", definition=" Comfortable,  safe and gentle.", evidence={"m": 1})}
    )
    embed = _Embedder(fail=fails)

    result = tool.run(manager, fake, embed=embed, now=T1)

    assert [p.name for p, _v in result.decided] == ["Cozy"] and result.exit_code == 0
    # The proposal's own distance query, then (after the decision commits) the stored row.
    assert embed.texts == ["tone: Cozy", COZY_TEXT]
    out = capsys.readouterr().out
    with manager.get_session() as session:
        cozy = _tag(session, "tone", "Cozy")
        assert (cozy.status, cozy.decided_by, cozy.definition) == (
            "approved",
            "discriminator",
            "Comfortable, safe and gentle.",
        )
        assert _log(session) == [
            (cozy.id, "accept", "discriminator", "proposed", None, "Comfortable, safe and gentle.", "In common use.")
        ]
        if fails:
            assert cozy.embedding is None
            assert result.accepted_without_embedding == ["book/tone: Cozy"]
            assert "WARNING" in out and "embed_style_vocabulary.py --apply" in out
        else:
            assert list(cozy.embedding) == pytest.approx(_vector_for(COZY_TEXT))
            assert result.accepted_without_embedding == []
            assert "WARNING" not in out


def _unembed_new_performance_types(manager) -> dict[str, str]:
    """What d0e1f2a3b4c5 left on prod: the four tags approved, with no embedding. Returns
    each tag's expected embedding text."""
    with manager.get_session() as session:
        session.execute(
            update(StyleVocabularyTag)
            .where(StyleVocabularyTag.entity == "edition", StyleVocabularyTag.name.in_(NEW_PERFORMANCE_TYPES))
            .values(embedding=None)
        )
        rows = session.execute(
            select(StyleVocabularyTag.name, StyleVocabularyTag.definition).where(
                StyleVocabularyTag.entity == "edition", StyleVocabularyTag.name.in_(NEW_PERFORMANCE_TYPES)
            )
        ).all()
    return {name: f"performance_type: {name} — {definition}" for name, definition in rows}


def test_the_run_first_embeds_approved_tags_a_migration_left_unembedded_and_reports_the_count(manager, capsys):
    _embed_every_approved(manager)
    texts = _unembed_new_performance_types(manager)
    assert len(texts) == 4

    dry = tool.run(manager, None, embed=lambda text_: pytest.fail("a dry run must not embed"), dry_run=True)
    assert (dry.tags_embedded, len(dry.tags_left)) == (0, 4)
    assert "would embed 4 approved tag(s) that have no embedding" in capsys.readouterr().out

    embed = _Embedder()
    result = tool.run(manager, FakeDiscriminator({}), embed=embed)

    assert (result.tags_embedded, result.tags_left, result.exit_code) == (4, (), 0)
    assert sorted(embed.texts) == sorted(texts.values())
    assert "embedded 4 approved tag(s) that had no embedding" in capsys.readouterr().out
    with manager.get_session() as session:
        for name, expected in texts.items():
            assert list(_tag(session, "performance_type", name, "edition").embedding) == pytest.approx(
                _vector_for(expected)
            )
        assert service.tags_without_embedding(session) == []
        assert _log(session) == []


def test_a_failing_embedder_does_not_stop_the_run_and_the_tags_left_are_reported(manager, capsys):
    with manager.get_session() as session:
        ids = _catalog(session)
    _store_work(manager, ids["works"][0], evidence={"pacing": ["Brisk"]}, proposed={"tone": ["Spooky"]})
    _embed_every_approved(manager)
    _unembed_new_performance_types(manager)

    result = tool.run(manager, FakeDiscriminator({"Spooky": Verdict("reject", "Vague.")}), embed=_Embedder(fail=True))

    assert result.tags_embedded == 0
    assert sorted(result.tags_left) == sorted(f"edition/performance_type: {n}" for n in NEW_PERFORMANCE_TYPES)
    assert [p.name for p, _v in result.decided] == ["Spooky"] and result.exit_code == 0
    assert "WARNING: 4 approved tag(s) still have no embedding" in capsys.readouterr().out
    with manager.get_session() as session:
        assert _tag(session, "tone", "Spooky").status == "rejected"
        assert len(service.tags_without_embedding(session)) == 4
