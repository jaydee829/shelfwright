"""The style-tag service against real rows (GH #72, #82; ADR-076): storing a scout result
replaces what was there, proposed tags stay invisible, aliases resolve, the blended author
profile is what the rows say it should be, and two writers on one author cannot interleave.

No model, search or embedding call is made anywhere here: a "scout result" is built with
`merge.combine` from literal tags."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from agentic_librarian.db.legacy_styles import ARCHIVE_SCHEMA, LEGACY_STYLE_TABLES
from agentic_librarian.db.models import (
    Author,
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    Edition,
    EditionStyleTag,
    Narrator,
    NarratorStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkContributor,
    WorkStyleTag,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.derive import blend_author_profile
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY, MergedStyle, StoredTag
from agentic_librarian.style_vocab.service import (
    Dropped,
    NewProposal,
    ScoutEvidence,
    StyleStoreError,
    TagView,
    store_scout,
)
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, TagStatus
from test.integration.test_concurrent_trope_links import _join, _release, _run_loser, _wait_until_blocked

pytestmark = pytest.mark.db_integration

T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
T1 = T0 + timedelta(days=30)
LINK_MODELS = (WorkStyleTag, AuthorScoutedStyleTag, AuthorStyleTag, NarratorStyleTag, EditionStyleTag)
OWNER = {
    WorkStyleTag: "work_id",
    AuthorScoutedStyleTag: "author_id",
    AuthorStyleTag: "author_id",
    NarratorStyleTag: "narrator_id",
    EditionStyleTag: "edition_id",
}


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


def _evidence(**overrides) -> ScoutEvidence:
    values = {
        "search_fired": True,
        "search_queries": ("invented title reviews", "invented title prose style"),
        "research_attempts": 1,
        "source_count": 4,
        "verified": True,
        "research_note": "Reviews call it brisk and dark.",
        "prompt_versions": {"research_work": 1, "classify": 1, "probe_work": 1, "memory_classify": 1},
    }
    values.update(overrides)
    return ScoutEvidence(**values)


def _merged(entity: Entity, evidence=None, proposed=None, memory=None) -> MergedStyle:
    return merge.combine(evidence or {}, proposed or {}, memory, entity)


def _catalog(session: Session, *, authors: int = 1, works: int = 1) -> dict[str, list[UUID]]:
    """`works` works, each credited to all of `authors` authors, plus a narrator and one
    audiobook and one ebook edition of the first work."""
    author_rows = [Author(name=f"Invented Author {uuid4().hex[:8]}") for _ in range(authors)]
    work_rows = [Work(title=f"Invented Title {i}") for i in range(works)]
    narrator = Narrator(name=f"Invented Narrator {uuid4().hex[:8]}")
    session.add_all([*author_rows, *work_rows, narrator])
    session.flush()
    for work in work_rows:
        for author in author_rows:
            session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
    audiobook = Edition(work_id=work_rows[0].id, format="audiobook")
    ebook = Edition(work_id=work_rows[0].id, format="ebook")
    session.add_all([audiobook, ebook])
    session.flush()
    return {
        "authors": [a.id for a in author_rows],
        "works": [w.id for w in work_rows],
        "narrator": [narrator.id],
        "audiobook": [audiobook.id],
        "ebook": [ebook.id],
    }


def _links(session: Session, model) -> list[tuple]:
    """(owner, field, tag name, provenance, entity, kind, scouted_at) for every row of a link table."""
    owner = getattr(model, OWNER[model])
    stamp = model.computed_at if model is AuthorStyleTag else model.scouted_at
    provenance = text("NULL") if model is AuthorStyleTag else model.provenance
    rows = session.execute(
        select(owner, model.field, StyleVocabularyTag.name, provenance, model.entity, model.kind, stamp)
        .join(StyleVocabularyTag, StyleVocabularyTag.id == model.vocabulary_id)
        .order_by(owner, model.field, StyleVocabularyTag.name)
    ).all()
    return [tuple(row) for row in rows]


def _counts(session: Session) -> dict[str, int]:
    """Rows of every style table, the archived legacy ones included (by raw SQL: they have no
    model since ADR-086)."""
    models = (*LINK_MODELS, StyleScoutRecord, StyleVocabularyTag)
    counts = {m.__tablename__: session.execute(select(func.count()).select_from(m)).scalar_one() for m in models}
    for table in LEGACY_STYLE_TABLES:
        counts[table] = session.execute(text(f"SELECT count(*) FROM {ARCHIVE_SCHEMA}.{table}")).scalar_one()
    return counts


def _record(session: Session, column: str, owner_id: UUID) -> dict:
    row = session.execute(select(StyleScoutRecord).where(getattr(StyleScoutRecord, column) == owner_id)).scalar_one()
    return {c.name: getattr(row, c.name) for c in StyleScoutRecord.__table__.columns if c.name != "id"}


def _vocab(session: Session, field: str, name: str) -> StyleVocabularyTag:
    return session.execute(
        select(StyleVocabularyTag).where(StyleVocabularyTag.field == field, StyleVocabularyTag.name == name)
    ).scalar_one()


# --- storing ----------------------------------------------------------------------------------------


def test_storing_a_works_scout_writes_links_the_record_and_the_authors_profile_and_nothing_else(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    work_id, author_id = ids["works"][0], ids["authors"][0]
    merged = _merged(
        Entity.WORK,
        evidence={"pacing": ["Brisk"], "tone": ["Dark", "Grim"], "perspective": ["First-Person"]},
        memory={"lexicon": ["Plain"], "perspective": ["Second-Person"], "pacing": ["Slow-Burn"]},
    )
    evidence = _evidence(memory_gate="passed", memory_gate_reason="year and series agree")

    with manager.get_session() as session:
        result = store_scout(session, Entity.WORK, work_id, merged, evidence, now=T0)

    with manager.get_session() as session:
        assert _links(session, WorkStyleTag) == [
            (work_id, "lexicon", "Plain", MEMORY, "book", "scale", T0),
            (work_id, "pacing", "Brisk", EVIDENCE, "book", "scale", T0),
            # Both grammatical persons are stored, each with its own provenance.
            (work_id, "perspective", "First-Person", EVIDENCE, "book", "tags", T0),
            (work_id, "perspective", "Second-Person", MEMORY, "book", "tags", T0),
            (work_id, "tone", "Dark", EVIDENCE, "book", "tags", T0),
            (work_id, "tone", "Grim", EVIDENCE, "book", "tags", T0),
        ]
        assert _record(session, "work_id", work_id) == {
            "work_id": work_id,
            "author_id": None,
            "narrator_id": None,
            "edition_id": None,
            "scouted_at": T0,
            "outcome": "tagged",
            "outcome_reason": None,
            "search_fired": True,
            "search_queries": ["invented title reviews", "invented title prose style"],
            "research_attempts": 1,
            "source_count": 4,
            "verified": True,
            "memory_gate": "passed",
            "memory_gate_reason": "year and series agree",
            "evidence_fields": 3,
            "memory_fields": 1,
            "empty_fields": 10,
            "thin": True,
            "research_note": "Reviews call it brisk and dark.",
            "attempts": 1,
            "last_failed_at": None,
            "last_failure_reason": None,
            "prompt_versions": {"research_work": 1, "classify": 1, "probe_work": 1, "memory_classify": 1},
        }
        # One tagged work and no scouted prior: the author's profile is that work's.
        assert _links(session, AuthorStyleTag) == [
            (author_id, "lexicon", "Plain", None, "book", "scale", T0),
            (author_id, "pacing", "Brisk", None, "book", "scale", T0),
            (author_id, "perspective", "First-Person", None, "book", "tags", T0),
            (author_id, "perspective", "Second-Person", None, "book", "tags", T0),
            (author_id, "tone", "Dark", None, "book", "tags", T0),
            (author_id, "tone", "Grim", None, "book", "tags", T0),
        ]
        assert _counts(session) == {
            "work_style_tags": 6,
            "author_scouted_style_tags": 0,
            "author_style_tags": 6,
            "narrator_style_tags": 0,
            "edition_style_tags": 0,
            "style_scout_records": 1,
            "style_vocabulary": 151,
            # The archived legacy tables are not this module's: nothing is written to them.
            "styles": 0,
            "work_styles": 0,
            "author_styles": 0,
            "narrator_styles": 0,
        }
    assert result.outcome == "tagged"
    assert len(result.links) == 6
    assert (result.created_proposals, result.dropped) == ((), ())
    assert result.coverage == {"fields": 14, EVIDENCE: 3, MEMORY: 1, "empty": 10}
    assert result.thin is True
    assert result.recomputed_authors == (author_id,)


def test_a_re_scout_replaces_the_entitys_tags_and_record_it_never_appends(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    work_id = ids["works"][0]
    first = _merged(Entity.WORK, evidence={"pacing": ["Brisk"], "tone": ["Dark", "Grim"], "style": ["Lyrical"]})
    second = _merged(
        Entity.WORK,
        evidence={"pacing": ["Slow-Burn"], "tone": ["Hopeful"], "humor": ["Serious"], "lexicon": ["Plain"]},
        memory={"style": ["Punchy"], "interiority": ["Introspective"]},
    )
    with manager.get_session() as session:
        store_scout(session, Entity.WORK, work_id, first, _evidence(), now=T0)

    with manager.get_session() as session:
        result = store_scout(
            session,
            Entity.WORK,
            work_id,
            second,
            _evidence(
                source_count=9, research_attempts=2, research_note="A second, fuller note.", memory_gate="passed"
            ),
            now=T1,
        )

    with manager.get_session() as session:
        assert _links(session, WorkStyleTag) == [
            (work_id, "humor", "Serious", EVIDENCE, "book", "scale", T1),
            (work_id, "interiority", "Introspective", MEMORY, "book", "scale", T1),
            (work_id, "lexicon", "Plain", EVIDENCE, "book", "scale", T1),
            (work_id, "pacing", "Slow-Burn", EVIDENCE, "book", "scale", T1),
            (work_id, "style", "Punchy", MEMORY, "book", "tags", T1),
            (work_id, "tone", "Hopeful", EVIDENCE, "book", "tags", T1),
        ]
        record = _record(session, "work_id", work_id)
        assert (record["scouted_at"], record["attempts"], record["source_count"], record["research_attempts"]) == (
            T1,
            2,
            9,
            2,
        )
        assert (record["evidence_fields"], record["memory_fields"], record["empty_fields"]) == (4, 2, 8)
        assert (record["research_note"], record["memory_gate"]) == ("A second, fuller note.", "passed")
        assert session.execute(select(func.count()).select_from(StyleScoutRecord)).scalar_one() == 1
        # The author's profile followed the work.
        assert [row[1:3] for row in _links(session, AuthorStyleTag)] == [
            ("humor", "Serious"),
            ("interiority", "Introspective"),
            ("lexicon", "Plain"),
            ("pacing", "Slow-Burn"),
            ("style", "Punchy"),
            ("tone", "Hopeful"),
        ]
    assert result.outcome == "tagged"


@pytest.mark.parametrize(
    ("entity", "key", "model", "column", "evidence_tags", "memory_tags", "expected"),
    [
        pytest.param(
            Entity.AUTHOR,
            "authors",
            AuthorScoutedStyleTag,
            "author_id",
            {"pacing": ["Slow-Burn"], "tone": ["Hopeful"]},
            {"humor": ["Serious"]},
            [
                ("humor", "Serious", MEMORY, "book"),
                ("pacing", "Slow-Burn", EVIDENCE, "book"),
                ("tone", "Hopeful", EVIDENCE, "book"),
            ],
            id="author_scouted_prior",
        ),
        pytest.param(
            Entity.NARRATOR,
            "narrator",
            NarratorStyleTag,
            "narrator_id",
            {"consistency": ["Steady"], "emotional_range": ["Expressive", "Intimate"]},
            # consistency is evidence-only: combine never takes it from memory.
            {"pacing": ["Brisk"], "consistency": ["Uneven"]},
            [
                ("consistency", "Steady", EVIDENCE, "narrator"),
                ("emotional_range", "Expressive", EVIDENCE, "narrator"),
                ("emotional_range", "Intimate", EVIDENCE, "narrator"),
                ("pacing", "Brisk", MEMORY, "narrator"),
            ],
            id="narrator",
        ),
        pytest.param(
            Entity.EDITION,
            "audiobook",
            EditionStyleTag,
            "edition_id",
            {"production_quality": ["Clean Audio"]},
            {"performance_type": ["Full Cast", "Sound Design"], "production_quality": ["Studio Polish"]},
            [
                ("performance_type", "Full Cast", MEMORY, "edition"),
                ("performance_type", "Sound Design", MEMORY, "edition"),
                ("production_quality", "Clean Audio", EVIDENCE, "edition"),
            ],
            id="audiobook_edition",
        ),
    ],
)
def test_each_kind_of_entity_stores_into_its_own_table(
    manager, entity, key, model, column, evidence_tags, memory_tags, expected
):
    with manager.get_session() as session:
        ids = _catalog(session)
    owner_id = ids[key][0]

    with manager.get_session() as session:
        store_scout(session, entity, owner_id, _merged(entity, evidence_tags, memory=memory_tags), _evidence(), now=T0)

    with manager.get_session() as session:
        assert [(r[1], r[2], r[3], r[4]) for r in _links(session, model)] == expected
        assert {r[0] for r in _links(session, model)} == {owner_id}
        record = _record(session, column, owner_id)
        assert [record[c] for c in ("work_id", "author_id", "narrator_id", "edition_id")].count(None) == 3
        assert record[column] == owner_id
        other_links = [m for m in LINK_MODELS if m not in (model, AuthorStyleTag)]
        assert all(_links(session, m) == [] for m in other_links)
        # Only a book-scope store touches author profiles.
        assert bool(_links(session, AuthorStyleTag)) is (entity is Entity.AUTHOR)


def test_an_edition_is_thin_until_both_its_fields_rest_on_evidence(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    edition_id = ids["audiobook"][0]

    with manager.get_session() as session:
        half = store_scout(
            session,
            Entity.EDITION,
            edition_id,
            _merged(Entity.EDITION, {"performance_type": ["Full Cast"]}),
            _evidence(),
            now=T0,
        )
    with manager.get_session() as session:
        full = store_scout(
            session,
            Entity.EDITION,
            edition_id,
            _merged(Entity.EDITION, {"performance_type": ["Full Cast"], "production_quality": ["Clean Audio"]}),
            _evidence(),
            now=T1,
        )

    assert (half.thin, full.thin) == (True, False)
    with manager.get_session() as session:
        assert _record(session, "edition_id", edition_id)["thin"] is False


@pytest.mark.parametrize(
    ("entity", "key", "message"),
    [
        pytest.param(Entity.EDITION, "ebook", "not an audiobook", id="edition_that_is_not_an_audiobook"),
        pytest.param(Entity.WORK, None, "no work", id="no_such_work"),
        pytest.param(Entity.AUTHOR, None, "no author", id="no_such_author"),
        pytest.param(Entity.NARRATOR, None, "no narrator", id="no_such_narrator"),
        pytest.param(Entity.EDITION, None, "no edition", id="no_such_edition"),
    ],
)
def test_a_store_for_an_entity_that_cannot_hold_tags_is_refused_and_writes_nothing(manager, entity, key, message):
    with manager.get_session() as session:
        ids = _catalog(session)
        before = _counts(session)
    owner_id = ids[key][0] if key else uuid4()
    evidence_tags = {"performance_type": ["Full Cast"]} if entity is Entity.EDITION else {}

    with pytest.raises(StyleStoreError, match=message), manager.get_session() as session:
        store_scout(session, entity, owner_id, _merged(entity, evidence_tags), _evidence(), now=T0)

    with manager.get_session() as session:
        assert _counts(session) == before


@pytest.mark.parametrize(
    ("merged", "evidence", "message"),
    [
        pytest.param(None, _evidence(), "must come with its merged tags", id="enough_evidence_but_no_tags_object"),
        pytest.param(
            _merged(Entity.WORK, {"pacing": ["Brisk"]}),
            _evidence(shortfall="search did not fire", verified=False),
            "refusing to store them",
            id="tags_without_the_evidence_gate",
        ),
        pytest.param(
            _merged(Entity.WORK), _evidence(memory_gate="maybe"), "unknown memory gate", id="unknown_gate_verdict"
        ),
        pytest.param(
            MergedStyle(tags={"pacing": [StoredTag("Brisk", EVIDENCE), StoredTag("Measured", EVIDENCE)]}),
            _evidence(),
            "at most 1 tag",
            id="two_steps_of_one_scale",
        ),
        pytest.param(
            MergedStyle(tags={"genre": [StoredTag("Fantasy", EVIDENCE)]}),
            _evidence(),
            "not a style field",
            id="invented_field",
        ),
    ],
)
def test_a_malformed_result_is_refused_before_anything_is_written(manager, merged, evidence, message):
    with manager.get_session() as session:
        ids = _catalog(session)
        store_scout(
            session, Entity.WORK, ids["works"][0], _merged(Entity.WORK, {"tone": ["Dark"]}), _evidence(), now=T0
        )
    with manager.get_session() as session:
        before = (_counts(session), _links(session, WorkStyleTag), _record(session, "work_id", ids["works"][0]))

    with pytest.raises(StyleStoreError, match=message), manager.get_session() as session:
        store_scout(session, Entity.WORK, ids["works"][0], merged, evidence, now=T1)

    with manager.get_session() as session:
        assert (_counts(session), _links(session, WorkStyleTag), _record(session, "work_id", ids["works"][0])) == before


# --- not enough evidence ----------------------------------------------------------------------------


def test_a_first_scout_without_enough_evidence_stores_the_record_and_no_tag(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    work_id = ids["works"][0]
    evidence = _evidence(
        search_fired=False,
        search_queries=(),
        source_count=0,
        verified=False,
        shortfall="search did not fire",
        research_attempts=3,
    )

    with manager.get_session() as session:
        result = store_scout(session, Entity.WORK, work_id, None, evidence, now=T0)

    with manager.get_session() as session:
        assert all(_links(session, m) == [] for m in LINK_MODELS)
        record = _record(session, "work_id", work_id)
        assert (record["outcome"], record["outcome_reason"]) == ("not_enough_evidence", "search did not fire")
        assert (record["search_fired"], record["search_queries"], record["research_attempts"]) == (False, [], 3)
        assert (record["evidence_fields"], record["memory_fields"], record["empty_fields"]) == (0, 0, 14)
        assert (record["thin"], record["attempts"], record["verified"]) == (True, 1, False)
        assert (record["last_failed_at"], record["last_failure_reason"]) == (None, None)
    assert (result.outcome, result.links, result.thin, result.recomputed_authors) == (
        "not_enough_evidence",
        (),
        True,
        (),
    )


def test_a_failed_re_scout_keeps_the_tags_an_earlier_scout_stored(manager):
    """A provider outage on the day of a re-scout must not wipe a book's tags."""
    with manager.get_session() as session:
        ids = _catalog(session)
    work_id = ids["works"][0]
    with manager.get_session() as session:
        store_scout(
            session,
            Entity.WORK,
            work_id,
            _merged(Entity.WORK, {"pacing": ["Brisk"], "tone": ["Dark"]}),
            _evidence(),
            now=T0,
        )
    with manager.get_session() as session:
        links_before = (_links(session, WorkStyleTag), _links(session, AuthorStyleTag))
        record_before = _record(session, "work_id", work_id)

    with manager.get_session() as session:
        result = store_scout(
            session,
            Entity.WORK,
            work_id,
            None,
            _evidence(
                search_fired=False,
                search_queries=(),
                verified=False,
                shortfall="search did not fire",
                research_note=None,
                prompt_versions={"research_work": 2, "research_retry_search": 1},
            ),
            now=T1,
        )

    with manager.get_session() as session:
        assert (_links(session, WorkStyleTag), _links(session, AuthorStyleTag)) == links_before
        # The kept tags keep the record that says how they were produced, versions included.
        assert record_before["prompt_versions"] == {
            "research_work": 1,
            "classify": 1,
            "probe_work": 1,
            "memory_classify": 1,
        }
        assert _record(session, "work_id", work_id) == {
            **record_before,
            "attempts": 2,
            "last_failed_at": T1,
            "last_failure_reason": "search did not fire",
        }
    assert result.outcome == "kept_previous"
    assert result.coverage == {"fields": 14, EVIDENCE: 2, MEMORY: 0, "empty": 12}

    # The next successful scout replaces everything and clears the failure note.
    with manager.get_session() as session:
        store_scout(
            session,
            Entity.WORK,
            work_id,
            _merged(Entity.WORK, {"tone": ["Hopeful"]}),
            _evidence(prompt_versions={"research_work": 2, "classify": 1}),
            now=T1 + timedelta(days=7),
        )
    with manager.get_session() as session:
        record = _record(session, "work_id", work_id)
        assert (record["attempts"], record["last_failed_at"], record["last_failure_reason"]) == (3, None, None)
        assert record["prompt_versions"] == {"research_work": 2, "classify": 1}
        assert [row[1:3] for row in _links(session, WorkStyleTag)] == [("tone", "Hopeful")]


def test_a_second_scout_without_evidence_updates_the_record_of_the_first(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
    work_id = ids["works"][0]
    with manager.get_session() as session:
        store_scout(session, Entity.WORK, work_id, None, _evidence(verified=False, shortfall="not verified"), now=T0)

    with manager.get_session() as session:
        result = store_scout(
            session, Entity.WORK, work_id, None, _evidence(source_count=0, shortfall="no sources"), now=T1
        )

    with manager.get_session() as session:
        record = _record(session, "work_id", work_id)
        assert (record["outcome"], record["outcome_reason"], record["scouted_at"], record["attempts"]) == (
            "not_enough_evidence",
            "no sources",
            T1,
            2,
        )
        assert session.execute(select(func.count()).select_from(StyleScoutRecord)).scalar_one() == 1
    assert result.outcome == "not_enough_evidence"


# --- proposed tags and aliases ----------------------------------------------------------------------


def test_a_proposed_tag_is_created_linked_and_invisible_until_it_is_accepted(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    first, second = ids["works"]
    merged = _merged(
        Entity.WORK, evidence={"tone": ["Dark"]}, proposed={"tone": ["quietly menacing"], "style": ["Clockwork Prose"]}
    )

    with manager.get_session() as session:
        result = store_scout(session, Entity.WORK, first, merged, _evidence(), now=T0)

    # Created in (field, key) order whatever order the scout gave them: one order for all writers.
    assert result.created_proposals == (
        NewProposal("style", "Clockwork Prose", "clockwork prose"),
        NewProposal("tone", "Quietly Menacing", "quietly menacing"),
    )
    assert result.coverage == {"fields": 14, EVIDENCE: 1, MEMORY: 0, "empty": 13}
    with manager.get_session() as session:
        row = _vocab(session, "tone", "Quietly Menacing")
        assert (row.entity, row.kind, row.status, row.match_key) == ("book", "tags", "proposed", "quietly menacing")
        assert (row.definition, row.scale_position, row.alias_to, row.decided_by, row.decided_at, row.embedding) == (
            None,
            None,
            None,
            None,
            None,
            None,
        )
        assert row.created_at == T0
        assert session.execute(select(func.count()).select_from(StyleVocabularyTag)).scalar_one() == 153
        # Linked from the moment it is proposed...
        assert [r[1:3] for r in _links(session, WorkStyleTag)] == [
            ("style", "Clockwork Prose"),
            ("tone", "Dark"),
            ("tone", "Quietly Menacing"),
        ]
        # ...and read by nobody: not the work's tags, not the author's profile, not the vocabulary's approved names.
        assert service.entity_tags(session, Entity.WORK, first) == {"tone": [TagView("Dark", EVIDENCE, None)]}
        assert service.read_author_profiles(session, ids["authors"]) == {ids["authors"][0]: {"tone": ["Dark"]}}
        assert [r[1:3] for r in _links(session, AuthorStyleTag)] == [("tone", "Dark")]
        vocabulary = service.load_vocabulary(session)
        assert "Quietly Menacing" not in vocabulary.get(Entity.WORK, "tone").approved_names
        assert vocabulary.get(Entity.WORK, "tone").tag("Quietly Menacing").status is TagStatus.PROPOSED

    # A second book suggesting the same tag, spelled differently, reuses the row.
    with manager.get_session() as session:
        again = store_scout(
            session,
            Entity.WORK,
            second,
            _merged(Entity.WORK, proposed={"tone": ["Quietly-Menacing"]}),
            _evidence(),
            now=T1,
        )
    assert again.created_proposals == ()
    with manager.get_session() as session:
        assert session.execute(select(func.count()).select_from(StyleVocabularyTag)).scalar_one() == 153
        assert service.entity_tags(session, Entity.WORK, second) == {}

    # Accepted (what the discriminator will do): both books show it at once, with no re-scout.
    with manager.get_session() as session:
        session.execute(
            update(StyleVocabularyTag)
            .where(StyleVocabularyTag.name == "Quietly Menacing")
            .values(status="approved", decided_by="discriminator", decided_at=T1)
        )
    with manager.get_session() as session:
        assert service.read_tags(session, Entity.WORK, [first, second]) == {
            first: {"tone": [TagView("Dark", EVIDENCE, None), TagView("Quietly Menacing", EVIDENCE, None)]},
            second: {"tone": [TagView("Quietly Menacing", EVIDENCE, None)]},
        }


def test_names_resolve_through_aliases_and_removed_tags_are_dropped(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
        target = _vocab(session, "narrative_structure", "Nonlinear Timeline")
        session.add_all(
            [
                StyleVocabularyTag(
                    entity="book",
                    field="narrative_structure",
                    kind="tags",
                    name="Non-Linear Timeline",
                    match_key="non linear timeline",
                    status="rejected",
                    alias_to=target.id,
                    decided_by="discriminator",
                ),
                StyleVocabularyTag(
                    entity="book",
                    field="tone",
                    kind="tags",
                    name="Devastating",
                    match_key="devastating",
                    status="rejected",
                    decided_by="owner",
                ),
            ]
        )
    work_id = ids["works"][0]
    merged = MergedStyle(
        tags={
            "narrative_structure": [
                StoredTag("non-linear timeline", EVIDENCE),
                StoredTag("Nonlinear Timeline", EVIDENCE),
            ],
            "tone": [StoredTag("Devastating", EVIDENCE), StoredTag("FOREBODING", EVIDENCE)],
            "pacing": [StoredTag("fast paced", EVIDENCE)],
        }
    )

    with manager.get_session() as session:
        result = store_scout(session, Entity.WORK, work_id, merged, _evidence(), now=T0)

    assert result.dropped == (Dropped("tone", "Devastating", "rejected_tag"),)
    assert result.created_proposals == ()
    with manager.get_session() as session:
        # Canonical spelling stored; the alias and its target are one link; the removed tag is not stored.
        assert [r[1:3] for r in _links(session, WorkStyleTag)] == [
            ("narrative_structure", "Nonlinear Timeline"),
            ("pacing", "Fast-Paced"),
            ("tone", "Foreboding"),
        ]
        assert session.execute(select(func.count()).select_from(StyleVocabularyTag)).scalar_one() == 153


def test_a_tag_removed_after_it_was_stored_stops_being_read_at_once(manager):
    with manager.get_session() as session:
        ids = _catalog(session)
        store_scout(
            session, Entity.WORK, ids["works"][0], _merged(Entity.WORK, {"tone": ["Dark", "Grim"]}), _evidence(), now=T0
        )
    with manager.get_session() as session:
        session.execute(
            update(StyleVocabularyTag)
            .where(StyleVocabularyTag.name == "Grim")
            .values(status="rejected", decided_by="owner")
        )

    with manager.get_session() as session:
        assert service.entity_tags(session, Entity.WORK, ids["works"][0]) == {"tone": [TagView("Dark", EVIDENCE, None)]}
        # The stored profile row is stale (named residual) but is filtered on read.
        assert [r[1:3] for r in _links(session, AuthorStyleTag)] == [("tone", "Dark"), ("tone", "Grim")]
        assert service.read_author_profiles(session, ids["authors"]) == {ids["authors"][0]: {"tone": ["Dark"]}}
        assert service.recompute_all_author_profiles(session, now=T1) == 1
        assert [r[1:3] for r in _links(session, AuthorStyleTag)] == [("tone", "Dark")]


# --- reading ----------------------------------------------------------------------------------------


def test_read_tags_groups_by_field_with_provenance_and_scale_position(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=3)
        tagged, other, untagged = ids["works"]
        store_scout(
            session,
            Entity.WORK,
            tagged,
            _merged(
                Entity.WORK,
                evidence={"pacing": ["Fast-Paced"], "perspective": ["Third-Person Limited", "Rotating POVs"]},
                memory={"perspective": ["First-Person"], "tone": ["Hopeful", "Dark"]},
            ),
            _evidence(),
            now=T0,
        )
        store_scout(session, Entity.WORK, other, _merged(Entity.WORK, {"humor": ["Comedic"]}), _evidence(), now=T0)

    with manager.get_session() as session:
        assert service.read_tags(session, Entity.WORK, ids["works"]) == {
            tagged: {
                "pacing": [TagView("Fast-Paced", EVIDENCE, 3)],
                # Evidence before memory, then by name.
                "perspective": [
                    TagView("Rotating POVs", EVIDENCE, None),
                    TagView("Third-Person Limited", EVIDENCE, None),
                    TagView("First-Person", MEMORY, None),
                ],
                "tone": [TagView("Dark", MEMORY, None), TagView("Hopeful", MEMORY, None)],
            },
            other: {"humor": [TagView("Comedic", EVIDENCE, 3)]},
        }
        assert service.entity_tags(session, Entity.WORK, untagged) == {}
        assert service.read_tags(session, Entity.WORK, []) == {}
        assert service.read_author_profiles(session, []) == {}


def test_load_vocabulary_is_the_seed_until_the_database_says_otherwise(manager):
    with manager.get_session() as session:
        pristine = service.load_vocabulary(session)
        assert [(f.name, f.entities, f.kind, f.max_tags, f.radar_axis, f.cloud) for f in pristine.fields] == [
            (f.name, f.entities, f.kind, f.max_tags, f.radar_axis, f.cloud) for f in SEED_VOCABULARY.fields
        ]
        assert [f.tags for f in pristine.fields] == [f.tags for f in SEED_VOCABULARY.fields]

        dark = _vocab(session, "tone", "Dark")
        session.add_all(
            [
                StyleVocabularyTag(
                    entity="book",
                    field="tone",
                    kind="tags",
                    name="Wistful",
                    match_key="wistful",
                    status="approved",
                    definition="Gently longing.",
                    decided_by="discriminator",
                    created_at=T1,
                ),
                StyleVocabularyTag(
                    entity="book",
                    field="tone",
                    kind="tags",
                    name="Darkish",
                    match_key="darkish",
                    status="rejected",
                    alias_to=dark.id,
                    created_at=T1,
                ),
            ]
        )
        session.execute(update(StyleVocabularyTag).where(StyleVocabularyTag.name == "Grim").values(status="rejected"))
        session.flush()

        changed = service.load_vocabulary(session)

        tone = changed.get(Entity.WORK, "tone")
        seed_tone = SEED_VOCABULARY.get(Entity.WORK, "tone").approved_names
        assert tone.approved_names == (*[n for n in seed_tone if n != "Grim"], "Wistful")
        assert tone.tag("Darkish").alias_to == "Dark"
        assert tone.tag("Wistful").definition == "Gently longing."
        assert changed.get(Entity.AUTHOR, "tone") is tone
        # A scale keeps its order and positions.
        assert changed.get(Entity.WORK, "pacing").approved_names == ("Slow-Burn", "Measured", "Brisk", "Fast-Paced")
        assert changed.get(Entity.NARRATOR, "pacing").approved_names == (
            "Slow-Paced",
            "Measured",
            "Brisk",
            "Rapid-Fire",
        )


# --- the blended author profile ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tagged_works", "pace", "tone"),
    [
        (0, ["Slow-Burn"], ["Hopeful"]),
        (1, ["Slow-Burn"], ["Hopeful"]),
        # Two against two: the lower middle step; both tones reach half.
        (2, ["Slow-Burn"], ["Dark", "Hopeful"]),
        (3, ["Fast-Paced"], ["Dark"]),
        (6, ["Fast-Paced"], ["Dark"]),
    ],
)
def test_the_blended_profile_is_the_spec_worked_example_on_real_rows(manager, tagged_works, pace, tone):
    """Scouted: Slow-Burn and Hopeful. Every catalog book: Fast-Paced and Dark. The scouted
    profile counts as two works."""
    with manager.get_session() as session:
        ids = _catalog(session, works=max(tagged_works, 1) + 1)  # one work stays untagged
        author_id = ids["authors"][0]
        store_scout(
            session,
            Entity.AUTHOR,
            author_id,
            _merged(Entity.AUTHOR, {"pacing": ["Slow-Burn"], "tone": ["Hopeful"]}),
            _evidence(),
            now=T0,
        )
        for work_id in ids["works"][:tagged_works]:
            store_scout(
                session,
                Entity.WORK,
                work_id,
                _merged(Entity.WORK, {"pacing": ["Fast-Paced"], "tone": ["Dark"]}),
                _evidence(),
                now=T0,
            )

    with manager.get_session() as session:
        stored = service.read_author_profiles(session, [author_id])[author_id]
        computed = service.compute_author_profile(session, author_id)
        scouted = service.entity_tags(session, Entity.AUTHOR, author_id)
        works = service.read_tags(session, Entity.WORK, ids["works"])

    assert stored == {"pacing": pace, "tone": tone}
    assert {k: sorted(v) for k, v in computed.items() if v} == {"pacing": pace, "tone": tone}
    # Scouted and derived are stored apart: the prior is untouched by the works.
    assert scouted == {"pacing": [TagView("Slow-Burn", EVIDENCE, 0)], "tone": [TagView("Hopeful", EVIDENCE, None)]}
    assert len(works) == tagged_works
    # And the stored blend is exactly the pure function over what was read back.
    expected = blend_author_profile(
        [{f: [t.name for t in tags] for f, tags in w.items()} for w in works.values()],
        {f: [t.name for t in tags] for f, tags in scouted.items()},
    )
    assert {k: sorted(v) for k, v in expected.items() if v} == {k: sorted(v) for k, v in stored.items()}


_SCOUTS = select(StyleScoutRecord.id, StyleScoutRecord.scouted_at, StyleScoutRecord.attempts).order_by(
    StyleScoutRecord.id
)


def test_the_weight_of_the_scouted_profile_can_change_without_a_re_scout(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
        author_id = ids["authors"][0]
        store_scout(
            session, Entity.AUTHOR, author_id, _merged(Entity.AUTHOR, {"pacing": ["Slow-Burn"]}), _evidence(), now=T0
        )
        for work_id in ids["works"]:
            store_scout(
                session, Entity.WORK, work_id, _merged(Entity.WORK, {"pacing": ["Fast-Paced"]}), _evidence(), now=T0
            )
    with manager.get_session() as session:
        scouts_before = session.execute(_SCOUTS).all()
        assert service.read_author_profiles(session, [author_id]) == {author_id: {"pacing": ["Slow-Burn"]}}

    with manager.get_session() as session:
        assert service.recompute_all_author_profiles(session, now=T1, prior_works=1) == 1

    with manager.get_session() as session:
        assert service.read_author_profiles(session, [author_id]) == {author_id: {"pacing": ["Fast-Paced"]}}
        assert [r[6] for r in _links(session, AuthorStyleTag)] == [T1]
        # No scout was redone: the prior and every scout record are as they were.
        assert [r[1:3] for r in _links(session, AuthorScoutedStyleTag)] == [("pacing", "Slow-Burn")]
        assert session.execute(_SCOUTS).all() == scouts_before


def test_the_blend_counts_accepted_tags_and_ignores_proposed_ones_and_other_roles(manager):
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
        author_id = ids["authors"][0]
        illustrator = Author(name="Invented Illustrator")
        session.add(illustrator)
        session.flush()
        session.add(WorkContributor(work_id=ids["works"][0], author_id=illustrator.id, role="Illustrator"))
        session.add(
            StyleVocabularyTag(
                entity="book",
                field="tone",
                kind="tags",
                name="Wistful",
                match_key="wistful",
                status="approved",
                created_at=T0,
            )
        )
        session.flush()
        for work_id in ids["works"]:
            store_scout(
                session,
                Entity.WORK,
                work_id,
                _merged(Entity.WORK, {"tone": ["Wistful"]}, proposed={"tone": ["Quietly Menacing"]}),
                _evidence(),
                now=T0,
            )
        illustrator_id = illustrator.id

    with manager.get_session() as session:
        assert service.read_author_profiles(session, [author_id, illustrator_id]) == {author_id: {"tone": ["Wistful"]}}
        assert service.compute_author_profile(session, illustrator_id)["tone"] == []
        assert {r[0] for r in _links(session, AuthorStyleTag)} == {author_id}


def test_every_author_of_a_co_written_work_gets_the_profile(manager):
    with manager.get_session() as session:
        ids = _catalog(session, authors=2)
        result = store_scout(
            session, Entity.WORK, ids["works"][0], _merged(Entity.WORK, {"humor": ["Comedic"]}), _evidence(), now=T0
        )

    assert result.recomputed_authors == tuple(sorted(ids["authors"], key=str))
    with manager.get_session() as session:
        assert service.read_author_profiles(session, ids["authors"]) == {
            a: {"humor": ["Comedic"]} for a in ids["authors"]
        }


# --- thin entities ----------------------------------------------------------------------------------


def test_list_thin_returns_thin_and_unevidenced_entities_oldest_first(manager):
    rich = {f.name: [f.approved_names[0]] for f in SEED_VOCABULARY.fields_for(Entity.WORK) if f.is_scale}
    with manager.get_session() as session:
        ids = _catalog(session, works=3)
        thin_work, rich_work, empty_work = ids["works"]
        store_scout(
            session, Entity.WORK, thin_work, _merged(Entity.WORK, {"tone": ["Dark"]}, memory=rich), _evidence(), now=T1
        )
        store_scout(session, Entity.WORK, rich_work, _merged(Entity.WORK, rich), _evidence(), now=T0)
        store_scout(session, Entity.WORK, empty_work, None, _evidence(verified=False, shortfall="not verified"), now=T0)
        store_scout(
            session,
            Entity.NARRATOR,
            ids["narrator"][0],
            _merged(Entity.NARRATOR, {"pacing": ["Brisk"]}),
            _evidence(),
            now=T0 - timedelta(days=1),
        )
        store_scout(
            session,
            Entity.WORK,
            thin_work,
            None,
            _evidence(verified=False, shortfall="no sources"),
            now=T1 + timedelta(days=1),
        )

    with manager.get_session() as session:
        everything = service.list_thin(session)
        works_only = service.list_thin(session, Entity.WORK)
        first = service.list_thin(session, limit=1)
        editions = service.list_thin(session, Entity.EDITION)

    # Memory fills do not make a work less thin; eight evidence scales do.
    assert [(t.entity, t.entity_id) for t in everything] == [
        (Entity.NARRATOR, ids["narrator"][0]),
        (Entity.WORK, empty_work),
        (Entity.WORK, thin_work),
    ]
    assert [t.entity_id for t in works_only] == [empty_work, thin_work]
    assert first == everything[:1]
    assert editions == []
    thin = works_only[1]
    assert (
        thin.outcome,
        thin.outcome_reason,
        thin.evidence_fields,
        thin.attempts,
        thin.scouted_at,
        thin.last_failed_at,
    ) == (
        "tagged",
        None,
        1,
        2,
        T1,
        T1 + timedelta(days=1),
    )
    assert (works_only[0].outcome, works_only[0].outcome_reason, works_only[0].evidence_fields) == (
        "not_enough_evidence",
        "not verified",
        0,
    )


# --- two writers at once ----------------------------------------------------------------------------


def test_two_writers_replacing_one_authors_scouted_tags_never_interleave(manager):
    """Two enrichment tasks store a scouted profile for the same author at once. Without
    the lock, the second writer's DELETE sees none of the first's uncommitted rows and both
    sets are committed: an append. The invariant is that the author ends with exactly ONE
    writer's whole result, and one scout record counting both."""
    with manager.get_session() as session:
        ids = _catalog(session)
    author_id = ids["authors"][0]
    first = _merged(Entity.AUTHOR, {"pacing": ["Slow-Burn"], "tone": ["Hopeful", "Earnest"], "humor": ["Serious"]})
    second = _merged(Entity.AUTHOR, {"prose_density": ["Dense"], "style": ["Lyrical"], "lexicon": ["Erudite"]})

    holder = Session(manager.engine)
    thread = None
    try:
        store_scout(holder, Entity.AUTHOR, author_id, first, _evidence(), now=T0)  # flushed, not committed

        def _loser():
            with manager.get_session() as session:
                return store_scout(session, Entity.AUTHOR, author_id, second, _evidence(source_count=7), now=T1)

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
        result = _join(thread, outcome)
    finally:
        _release(holder, thread)

    with manager.get_session() as session:
        assert [r[1:3] for r in _links(session, AuthorScoutedStyleTag)] == [
            ("lexicon", "Erudite"),
            ("prose_density", "Dense"),
            ("style", "Lyrical"),
        ]
        assert {r[6] for r in _links(session, AuthorScoutedStyleTag)} == {T1}
        record = _record(session, "author_id", author_id)
        assert (record["attempts"], record["scouted_at"], record["source_count"]) == (2, T1, 7)
        assert session.execute(select(func.count()).select_from(StyleScoutRecord)).scalar_one() == 1
        # The derived profile was recomputed by the writer that finished last, from its own rows.
        assert service.read_author_profiles(session, [author_id]) == {
            author_id: {"lexicon": ["Erudite"], "prose_density": ["Dense"], "style": ["Lyrical"]}
        }
    assert result.outcome == "tagged"


def test_two_works_by_one_author_stored_at_once_leave_a_profile_that_counts_both(manager):
    """Each work's store recomputes the shared author's blended profile. The second must
    wait for the first and then see its committed tags; a profile computed from only one of
    the two works would be the lost update."""
    with manager.get_session() as session:
        ids = _catalog(session, works=2)
    author_id = ids["authors"][0]
    one, two = ids["works"]

    holder = Session(manager.engine)
    thread = None
    try:
        store_scout(
            holder, Entity.WORK, one, _merged(Entity.WORK, {"tone": ["Dark"], "pacing": ["Brisk"]}), _evidence(), now=T0
        )

        def _loser():
            with manager.get_session() as session:
                return store_scout(
                    session,
                    Entity.WORK,
                    two,
                    _merged(Entity.WORK, {"tone": ["Dark", "Grim"], "pacing": ["Fast-Paced"]}),
                    _evidence(),
                    now=T1,
                )

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
        _join(thread, outcome)
    finally:
        _release(holder, thread)

    with manager.get_session() as session:
        stored = service.read_author_profiles(session, [author_id])[author_id]
        fresh = service.compute_author_profile(session, author_id)
        assert len(service.read_tags(session, Entity.WORK, [one, two])) == 2
    # Dark is on both works; Grim on one of two reaches the half share; pace is the lower middle.
    assert stored == {"pacing": ["Brisk"], "tone": ["Dark", "Grim"]}
    assert {k: sorted(v) for k, v in fresh.items() if v} == stored


def test_two_writers_proposing_the_same_new_tag_share_one_vocabulary_row(manager):
    with manager.get_session() as session:
        ids = _catalog(session, authors=2, works=2)
        # Different authors per work, so only the vocabulary row is contended.
        session.execute(
            text("DELETE FROM work_contributors WHERE work_id = :w AND author_id = :a"),
            {"w": ids["works"][0], "a": ids["authors"][1]},
        )
        session.execute(
            text("DELETE FROM work_contributors WHERE work_id = :w AND author_id = :a"),
            {"w": ids["works"][1], "a": ids["authors"][0]},
        )
    one, two = ids["works"]

    holder = Session(manager.engine)
    thread = None
    try:
        store_scout(
            holder, Entity.WORK, one, _merged(Entity.WORK, proposed={"tone": ["Quietly Menacing"]}), _evidence(), now=T0
        )

        def _loser():
            with manager.get_session() as session:
                return store_scout(
                    session,
                    Entity.WORK,
                    two,
                    _merged(Entity.WORK, proposed={"tone": ["quietly menacing"]}),
                    _evidence(),
                    now=T1,
                )

        thread, outcome = _run_loser(_loser)
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
        result = _join(thread, outcome)
    finally:
        _release(holder, thread)

    assert result.created_proposals == ()
    with manager.get_session() as session:
        rows = session.execute(
            select(StyleVocabularyTag.id).where(StyleVocabularyTag.match_key == "quietly menacing")
        ).all()
        assert len(rows) == 1
        linked = session.execute(select(WorkStyleTag.work_id, WorkStyleTag.vocabulary_id)).all()
        assert sorted(linked, key=lambda r: str(r[0])) == sorted(
            [(one, rows[0][0]), (two, rows[0][0])], key=lambda r: str(r[0])
        )


_ADVISORY_LOCKS_HELD = text(
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted"
)


@pytest.mark.parametrize(
    ("entity", "key", "authors", "locks"),
    [
        pytest.param(Entity.WORK, "works", 1, 2, id="work_and_its_author"),
        pytest.param(Entity.WORK, "works", 3, 4, id="work_and_three_co_authors"),
        pytest.param(Entity.AUTHOR, "authors", 1, 1, id="author"),
        pytest.param(Entity.NARRATOR, "narrator", 1, 1, id="narrator"),
    ],
)
def test_every_lock_is_held_before_the_first_vocabulary_insert(manager, monkeypatch, entity, key, authors, locks):
    """The rule that prevents a deadlock between a work's store and its author's when both
    propose one new tag: a transaction holding an uncommitted vocabulary row must never go
    on to wait for an advisory lock. Measured at the moment the proposals are inserted."""
    with manager.get_session() as session:
        ids = _catalog(session, authors=authors)
    held: list[int] = []
    real = service._create_proposals

    def _probe(session, scope, proposals, now):
        held.append(session.execute(_ADVISORY_LOCKS_HELD).scalar_one())
        return real(session, scope, proposals, now)

    monkeypatch.setattr(service, "_create_proposals", _probe)
    field_name = "emotional_range" if entity is Entity.NARRATOR else "tone"

    with manager.get_session() as session:
        result = store_scout(
            session,
            entity,
            ids[key][0],
            _merged(entity, proposed={field_name: ["Quietly Menacing"]}),
            _evidence(),
            now=T0,
        )
        after = session.execute(_ADVISORY_LOCKS_HELD).scalar_one()

    assert held == [locks]
    # Nothing was locked later: the set at insert time is the whole set.
    assert after == locks
    assert len(result.created_proposals) == 1


def test_a_record_the_session_loaded_earlier_does_not_hide_what_another_writer_committed(manager):
    """A re-scout planner lists thin entities and stores in one session. Between the two,
    another task tags the work. The failed re-scout must see that committed scout and keep
    its tags, not act on the copy the session cached before the lock."""
    with manager.get_session() as session:
        ids = _catalog(session)
    work_id = ids["works"][0]
    with manager.get_session() as session:
        store_scout(session, Entity.WORK, work_id, None, _evidence(verified=False, shortfall="not verified"), now=T0)

    planner = Session(manager.engine)
    try:
        assert [t.entity_id for t in service.list_thin(planner, Entity.WORK)] == [work_id]  # record now cached
        with manager.get_session() as other:
            store_scout(other, Entity.WORK, work_id, _merged(Entity.WORK, {"tone": ["Dark"]}), _evidence(), now=T1)

        result = store_scout(
            planner,
            Entity.WORK,
            work_id,
            None,
            _evidence(verified=False, shortfall="no sources"),
            now=T1 + timedelta(days=1),
        )
        planner.commit()
    finally:
        planner.close()

    assert result.outcome == "kept_previous"
    with manager.get_session() as session:
        assert [row[1:3] for row in _links(session, WorkStyleTag)] == [("tone", "Dark")]
        record = _record(session, "work_id", work_id)
        assert (record["outcome"], record["scouted_at"], record["attempts"]) == ("tagged", T1, 3)
        assert (record["last_failed_at"], record["last_failure_reason"]) == (T1 + timedelta(days=1), "no sources")
