"""Every reader of style data over a catalog that holds tagged and untagged works side by
side (GH #72, #82, #178; ADR-076).

A tagged work is read from its tags only; a work never scouted, or scouted with not enough
evidence, is read from its legacy rows exactly as before; a proposed or rejected tag is
never returned; narrator and edition tags never take part in book matching.

No model is called. Tags are stored through `service.store_scout`; embeddings come from the
deterministic `fake_embed` of `style_reader_baseline.py`."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from agentic_librarian.api import analysis as analysis_mod
from agentic_librarian.api import analysis_style, auth
from agentic_librarian.api import main as api_main
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    AuthorStyle,
    Edition,
    Narrator,
    ReadingHistory,
    Style,
    StyleVocabularyTag,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkStyle,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from agentic_librarian.style_vocab import merge, reads, service, tag_embeddings
from agentic_librarian.style_vocab.reads import MatchedTag, TagMappingError
from agentic_librarian.style_vocab.service import ScoutEvidence, store_scout
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from test.integration.style_reader_baseline import fake_embed, near

pytestmark = pytest.mark.db_integration

T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
BOOK_TAGS = 108
# 151 seeded by a7b8c9d0e1f2 plus four performance_type tags from d0e1f2a3b4c5.
ALL_TAGS = 155
EDITION_TAGS = 13


def _tag_text(field: str, name: str) -> str:
    definition = SEED_VOCABULARY.get(Entity.WORK, field).tag(name).definition
    return tag_embeddings.embedding_text(field, name, definition)


FAST_TEXT = _tag_text("pacing", "Fast-Paced")
# What the fake embedder returns for a reader's request. "Fast-Paced" sits where the tag
# does (so the legacy arm, which always embeds the request, sees the same direction);
# "a quick read" is free text at cosine 0.9 from the tag.
REQUESTS = {"Fast-Paced": fake_embed(FAST_TEXT), "a quick read": near(FAST_TEXT, 0.9, "request")}


def request_embed(text: str) -> list[float]:
    return REQUESTS.get(text) or fake_embed(text)


@pytest.fixture
def manager(db_url, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    m = DatabaseManager(db_url)
    monkeypatch.setattr(api_main, "db_manager", m)
    monkeypatch.setattr(analysis_mod, "db_manager", m)
    monkeypatch.setattr(server, "db_manager", m)
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL),
    )
    monkeypatch.setattr(server.TropeManager, "_get_embedding", lambda self, text: request_embed(text))
    monkeypatch.setattr(server.StyleManager, "_get_embedding", lambda self, text: request_embed(text))
    # The lazy tag-embedding fill goes through this name. Refuse by default, so a test that
    # expects no fill (or a failed one) cannot quietly get one.
    monkeypatch.setattr(server, "get_cached_embedding", _refuse_to_embed)
    analysis_style._anchor_cache.clear()
    yield m
    analysis_style._anchor_cache.clear()
    m.engine.dispose()


def _refuse_to_embed(model, text):
    raise RuntimeError("no embedding key in this test")


def _evidence(**overrides) -> ScoutEvidence:
    values = {
        "search_fired": True,
        "search_queries": ("invented title reviews",),
        "research_attempts": 1,
        "source_count": 3,
        "verified": True,
        "research_note": "An invented note.",
    }
    values.update(overrides)
    return ScoutEvidence(**values)


def _tag(manager, entity: Entity, entity_id: UUID, *, evidence=None, memory=None, proposed=None) -> None:
    """Store one scout result in its own transaction (the service's rule)."""
    merged = merge.combine(evidence or {}, proposed or {}, memory, entity)
    gate = {"memory_gate": "passed", "memory_gate_reason": "facts agree"} if memory else {}
    with manager.get_session() as session:
        store_scout(session, entity, entity_id, merged, _evidence(**gate), now=T0)


def _legacy_style(session, name: str, embedding, *, work=None, author=None, attribute: str) -> None:
    style = Style(name=name, category="Work" if work is not None else "Author", embedding=embedding)
    session.add(style)
    session.flush()
    if work is not None:
        session.add(WorkStyle(work_id=work.id, style_id=style.id, attribute_type=attribute))
    else:
        session.add(AuthorStyle(author_id=author.id, style_id=style.id, attribute_type=attribute))


TITLES = {
    "evidence": "Tagged Evidence",
    "memory": "Tagged Memory",
    "gap": "Tagged Author Gap",
    "own": "Tagged Own Pace",
    "proposed": "Tagged Proposal Only",
    "legacy": "Untagged Legacy",
    "thin": "Untagged Not Enough Evidence",
}


@pytest.fixture
def catalog(manager) -> dict[str, UUID]:
    """Seven works, each carrying one shared trope (so a trope search finds all of them
    with one score):

    * evidence: Fast-Paced, Warm, Dark + Gritty, First-Person + Single POV, Dry, all on
      evidence. Also a legacy style row that no reader may use.
    * memory: Hopeful on evidence, Fast-Paced from memory.
    * gap: Hopeful on evidence and no pacing tag; its author's profile is Fast-Paced, Dark.
    * own: Slow-Burn on evidence; same author, whose Fast-Paced must not count for it.
    * proposed: tagged, but its only tag is a proposal, and its author has no other work
      and so no profile. Has a legacy row right on the request, which must not be read.
    * legacy: never scouted; legacy pacing at cosine 0.8 to the request; author tone "wry voice".
    * thin: scouted with not enough evidence; legacy pacing at cosine 0.7; same author.
    """
    with manager.get_session() as session:
        ada, bo, cy, di = (Author(name=f"Invented {name}") for name in ("Ada", "Bo", "Cy", "Di"))
        narrator = Narrator(name="Invented Narrator")
        shared = Trope(name="Shared Trope", embedding=near("shared trope", 0.9, "trope"))
        session.add_all([ada, bo, cy, di, narrator, shared])
        session.flush()
        works = {}
        for key, author in (
            ("evidence", cy),
            ("memory", cy),
            ("gap", ada),
            ("own", ada),
            ("proposed", di),
            ("legacy", bo),
            ("thin", bo),
        ):
            work = Work(title=TITLES[key], genres=["Invented"], description=f"About {TITLES[key]}.")
            session.add(work)
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
            session.add(WorkTrope(work_id=work.id, trope_id=shared.id, relevance_score=1.0, justification="shown"))
            works[key] = work
        _legacy_style(
            session, "a paragraph about another book", near("wry", 0.95, "l0"), work=works["evidence"], attribute="tone"
        )
        _legacy_style(
            session, "right on the request", near(FAST_TEXT, 0.99, "l1"), work=works["proposed"], attribute="pacing"
        )
        _legacy_style(
            session, "quick, relentless", near(FAST_TEXT, 0.8, "l2"), work=works["legacy"], attribute="pacing"
        )
        _legacy_style(
            session, "brisk and breathless", near(FAST_TEXT, 0.7, "l3"), work=works["thin"], attribute="pacing"
        )
        _legacy_style(session, "wry voice", near("wry", 0.8, "l4"), author=bo, attribute="tone")
        audiobook = Edition(work_id=works["own"].id, format="audiobook")
        audiobook.narrators.append(narrator)
        session.add(audiobook)
        session.flush()
        ids = {key: work.id for key, work in works.items()}
        ids.update(ada=ada.id, bo=bo.id, cy=cy.id, di=di.id, narrator=narrator.id, audiobook=audiobook.id)

    _tag(manager, Entity.AUTHOR, ids["ada"], evidence={"pacing": ["Fast-Paced"], "tone": ["Dark"]})
    _tag(
        manager,
        Entity.WORK,
        ids["evidence"],
        evidence={
            "pacing": ["Fast-Paced"],
            "emotional_distance": ["Warm"],
            "tone": ["Dark", "Gritty"],
            "perspective": ["First-Person", "Single POV"],
            "humor_style": ["Dry"],
        },
    )
    _tag(manager, Entity.WORK, ids["memory"], evidence={"tone": ["Hopeful"]}, memory={"pacing": ["Fast-Paced"]})
    _tag(manager, Entity.WORK, ids["gap"], evidence={"tone": ["Hopeful"]})
    _tag(manager, Entity.WORK, ids["own"], evidence={"pacing": ["Slow-Burn"]})
    _tag(manager, Entity.WORK, ids["proposed"], proposed={"tone": ["Devastating"]})
    # Narrator and edition tags, one of them spelled like a book tag ("Brisk").
    _tag(manager, Entity.NARRATOR, ids["narrator"], evidence={"pacing": ["Brisk"], "pitch_tone": ["Deep Voice"]})
    _tag(manager, Entity.EDITION, ids["audiobook"], evidence={"performance_type": ["Solo Narration"]})
    with manager.get_session() as session:
        store_scout(
            session, Entity.WORK, ids["thin"], None, _evidence(verified=False, shortfall="not verified"), now=T0
        )

    with manager.get_session() as session:
        # The premises the tests below rest on.
        assert service.read_author_profiles(session, [ids["ada"], ids["cy"], ids["di"]]) == {
            ids["ada"]: {"pacing": ["Fast-Paced"], "tone": ["Dark"]},
            # Blended from Cy's two tagged works: a list tag on one of the two has a share
            # of one half, which is enough.
            ids["cy"]: {
                "emotional_distance": ["Warm"],
                "humor_style": ["Dry"],
                "pacing": ["Fast-Paced"],
                "perspective": ["First-Person", "Single POV"],
                "tone": ["Dark", "Gritty", "Hopeful"],
            },
        }
        assert reads.tagged_work_ids(session, [ids[key] for key in TITLES]) == {
            ids[key] for key in ("evidence", "memory", "gap", "own", "proposed")
        }
    return ids


def _embed_vocabulary(manager, scope: str | None = "book") -> int:
    return tag_embeddings.embed_and_store(manager, tag_embeddings.pending(manager, scope), fake_embed)


def _embedded_counts(manager) -> dict[str, int]:
    with manager.get_session() as session:
        rows = session.execute(
            select(StyleVocabularyTag.entity, func.count())
            .where(StyleVocabularyTag.embedding.is_not(None))
            .group_by(StyleVocabularyTag.entity)
        )
        return dict(rows.all())


def _titles(rows: list[dict]) -> list[str]:
    return [row["title"] for row in rows]


def _by_id(ids: dict[str, UUID], *keys: str) -> list[str]:
    """Titles of `keys` in the order equal scores resolve to: by work id."""
    return [TITLES[key] for key in sorted(keys, key=lambda k: str(ids[k]))]


# --- catalog search: the style arm ------------------------------------------------------------------


def test_an_exact_tag_ranks_tagged_works_by_overlap_and_untagged_works_by_their_legacy_distance(manager, catalog):
    results = server.search_internal_database(target_tropes=[], target_styles=["Fast-Paced"])

    assert _titles(results) == [
        "Tagged Evidence",  # carries the tag on evidence: 1 - 1.0 = 0.0
        "Untagged Legacy",  # legacy distance 0.2
        "Untagged Not Enough Evidence",  # scouted without evidence: still its legacy rows, 0.3
        "Tagged Memory",  # carries the tag from memory: 1 - 0.6 = 0.4
        "Tagged Author Gap",  # only its author's profile has it: 1 - 0.3 = 0.7
    ]
    # Not found: "Tagged Own Pace" has its own pacing tag, so its author's does not count;
    # "Tagged Proposal Only" is tagged, so the legacy row sitting on the request is not read.
    first = results[0]
    assert first == {
        "id": str(catalog["evidence"]),
        "title": "Tagged Evidence",
        "authors": ["Invented Cy"],
        "genres": ["Invented"],
        "description": "About Tagged Evidence.",
        "tropes": ["Shared Trope"],
    }
    # An exact tag needs no tag embedding, and none was made along the way.
    assert _embedded_counts(manager) == {}


def test_free_text_is_mapped_to_its_nearest_tag_once_the_tags_are_embedded(manager, catalog):
    assert _embed_vocabulary(manager) == BOOK_TAGS

    results = server.search_internal_database(target_tropes=[], target_styles=["a quick read"])

    assert _titles(results) == [
        "Tagged Evidence",  # 1 - 0.9 x 1.0 = 0.10
        "Untagged Legacy",  # legacy cosine 0.9 x 0.8: about 0.28
        "Untagged Not Enough Evidence",  # about 0.37
        "Tagged Memory",  # 1 - 0.9 x 0.6 = 0.46
        "Tagged Author Gap",  # 1 - 0.9 x 0.3 = 0.73
    ]


def test_the_first_free_text_request_embeds_the_book_tags_and_only_those(manager, catalog, monkeypatch):
    calls: list[str] = []

    def embed(model, text):
        calls.append(text)
        return request_embed(text)

    monkeypatch.setattr(server, "get_cached_embedding", embed)

    first = server.search_internal_database(target_tropes=[], target_styles=["a quick read"])
    embedded_after_first = [text for text in calls if text != "a quick read"]
    second = server.search_internal_database(target_tropes=[], target_styles=["a quick read"])

    assert _titles(first) == _titles(second)
    assert _titles(first)[0] == "Tagged Evidence" and "Tagged Proposal Only" not in _titles(first)
    assert _embedded_counts(manager) == {"book": BOOK_TAGS}  # no narrator or edition tag
    assert len(embedded_after_first) == BOOK_TAGS and FAST_TEXT in embedded_after_first
    # Idempotent: the second request embedded no tag again.
    assert [text for text in calls if text != "a quick read"] == embedded_after_first


def test_when_the_tags_cannot_be_embedded_free_text_falls_back_to_the_legacy_arm_for_every_work(manager, catalog):
    # `manager` leaves the tag embedder refusing, as with a missing or invalid key.
    results = server.search_internal_database(target_tropes=[], target_styles=["a quick read"])

    titles = _titles(results)
    # The legacy arm reads legacy rows of tagged works too, as it did before any tag existed.
    assert titles[:3] == ["Tagged Proposal Only", "Untagged Legacy", "Untagged Not Enough Evidence"]
    assert "Tagged Evidence" in titles  # through its legacy row
    assert "Tagged Memory" not in titles and "Tagged Author Gap" not in titles  # no legacy rows
    assert _embedded_counts(manager) == {}


def test_a_partly_embedded_vocabulary_is_not_searched(manager, catalog):
    _embed_vocabulary(manager)
    with manager.get_session() as session:
        session.execute(update(StyleVocabularyTag).where(StyleVocabularyTag.name == "Lyrical").values(embedding=None))
        with pytest.raises(TagMappingError, match="not every approved book tag is embedded"):
            reads.map_targets(session, ["a quick read"], request_embed)
        # An exact tag is still mapped: it needs no embedding.
        (match,) = reads.map_targets(session, ["fast paced"], request_embed)
        assert [(t.field, t.name, t.similarity) for t in match.tags] == [("pacing", "Fast-Paced", 1.0)]


@pytest.mark.parametrize("limit", [1, 2, 5])
def test_works_that_score_the_same_come_back_in_one_order_every_time(manager, catalog, limit):
    expected = _by_id(catalog, "memory", "gap")  # both carry Hopeful on evidence: 0.0 each
    calls = [
        server.search_internal_database(target_tropes=[], target_styles=["Hopeful"], limit=limit) for _ in range(3)
    ]
    assert [_titles(rows)[:2] for rows in calls] == [expected[:limit]] * 3


def test_a_narrator_tag_spelled_like_a_book_tag_does_not_match_a_book(manager, catalog):
    with manager.get_session() as session:
        (match,) = reads.map_targets(session, ["Brisk"], request_embed)
        (tag,) = match.tags
        entity = session.execute(select(StyleVocabularyTag.entity).where(StyleVocabularyTag.id == tag.vocabulary_id))
        assert entity.scalar_one() == "book"
        # "Tagged Own Pace" has an audiobook whose narrator is Brisk; the book is Slow-Burn.
        assert reads.rank_tagged_works(session, [match], 10) == []


def test_narrator_and_edition_tag_names_are_not_exact_book_tags(manager, catalog):
    with manager.get_session() as session, pytest.raises(TagMappingError):
        # Neither name is a book tag, so the lookup falls through to embeddings, which are
        # not stored here. Had the narrator or edition scope been read, both would map.
        reads.map_targets(session, ["Deep Voice", "Solo Narration"], request_embed)


# --- negative targets -------------------------------------------------------------------------------


def test_an_excluded_tag_drops_tagged_works_that_carry_it_whatever_its_provenance(manager, catalog):
    results = server.search_internal_database(
        target_tropes=["shared trope"], target_styles=[], exclude_styles=["Fast-Paced"], limit=10
    )

    # Every work scores 0.1 on the trope. Dropped: evidence (carries the tag) and memory
    # (carries it from memory; an exclusion is not softened). Kept clean, in id order: gap
    # (only its author has the tag), own (Slow-Burn), proposed (its legacy row, 0.01 from
    # the exclusion, is not read). Demoted below them: the two untagged works, whose
    # legacy rows sit 0.2 and 0.3 from the exclusion.
    assert _titles(results) == [*_by_id(catalog, "gap", "own", "proposed"), *_by_id(catalog, "legacy", "thin")]


def test_without_tag_embeddings_a_free_text_exclusion_uses_legacy_rows_for_every_work(manager, catalog):
    results = server.search_internal_database(
        target_tropes=["shared trope"], target_styles=[], exclude_styles=["a quick read"], limit=10
    )

    # Every work scores 0.1 on the trope, and every work is checked against its legacy rows,
    # tagged or not. Demoted (a legacy row within 0.35 of the exclusion): proposed (0.11)
    # and legacy (0.28). Clean: thin (0.37) and the works with no legacy row near it.
    assert _titles(results) == [
        *_by_id(catalog, "evidence", "memory", "gap", "own", "thin"),
        *_by_id(catalog, "proposed", "legacy"),
    ]


# --- To Read ranking --------------------------------------------------------------------------------


def _save(manager, catalog, *keys: str) -> None:
    with manager.get_session() as session:
        for days, key in enumerate(keys):
            session.add(
                ToRead(
                    work_id=catalog[key],
                    user_id=DEFAULT_USER_ID,
                    source="reader",
                    state="saved",
                    created_at=T0 + timedelta(days=days),
                )
            )


def test_to_read_ranking_scores_a_tagged_work_by_its_tags_and_an_untagged_one_by_its_legacy_styles(manager, catalog):
    _embed_vocabulary(manager)
    _save(manager, catalog, "own", "evidence", "gap", "legacy")

    ranked = server.get_to_read_list(target_tropes=[], target_styles=["Fast-Paced"])

    assert _titles(ranked) == [
        "Untagged Legacy",  # legacy: mean of its pacing row (0.8) and its author's tone row: 0.4
        "Tagged Author Gap",  # Hopeful (1.0) + the author's Fast-Paced (0.3): 0.3 / 1.3 = 0.23
        "Tagged Evidence",  # Fast-Paced is one of seven evidence tags: 0.14
        "Tagged Own Pace",  # Slow-Burn, and the author's Dark: nothing toward the request
    ]
    assert set(ranked[0]) == {"id", "title", "justification", "saved_at", "tropes"}


def test_to_read_ranking_without_tag_embeddings_uses_legacy_styles_for_every_work(manager, catalog):
    _save(manager, catalog, "own", "evidence", "gap", "legacy")

    ranked = server.get_to_read_list(target_tropes=[], target_styles=["Fast-Paced"])

    # Only the legacy row near the request scores; the rest tie at about zero.
    assert _titles(ranked)[0] == "Untagged Legacy"
    assert set(_titles(ranked)) == {TITLES[key] for key in ("own", "evidence", "gap", "legacy")}
    assert _embedded_counts(manager) == {}


def test_work_tag_vectors_cover_exactly_the_tagged_works(manager, catalog):
    _embed_vocabulary(manager)
    with manager.get_session() as session:
        vectors = reads.work_tag_vectors(session, [catalog[key] for key in TITLES])
    assert set(vectors) == {catalog[key] for key in ("evidence", "memory", "gap", "own", "proposed")}
    assert vectors[catalog["proposed"]] is None  # tagged, nothing visible: no style to compare
    fast = REQUESTS["Fast-Paced"]
    dots = {key: float(vectors[catalog[key]] @ fast) for key in ("evidence", "memory", "gap", "own")}
    assert dots["evidence"] == pytest.approx(1 / 7, abs=0.02)
    # Hopeful 1.0 and Fast-Paced 0.6 of its own, plus four tags of its author's profile at
    # 0.3 each in fields where it has none (Warm, Dry, First-Person, Single POV).
    assert dots["memory"] == pytest.approx(0.6 / 2.8, abs=0.02)
    assert dots["gap"] == pytest.approx(0.3 / 1.3, abs=0.02)
    assert dots["own"] == pytest.approx(0.0, abs=0.02)


# --- get_work_details -------------------------------------------------------------------------------

EMPTY_FIELDS = {f.name: [] for f in SEED_VOCABULARY.fields_for(Entity.WORK)}


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        pytest.param(
            "evidence",
            {
                **EMPTY_FIELDS,
                "pacing": ["Fast-Paced"],
                "emotional_distance": ["Warm"],
                "tone": ["Dark", "Gritty"],
                "perspective": ["First-Person", "Single POV"],
                "humor_style": ["Dry"],
            },
            id="tagged-lists-per-field-and-not-its-legacy-row",
        ),
        pytest.param(
            "memory",
            {**EMPTY_FIELDS, "pacing": ["Fast-Paced"], "tone": ["Hopeful"]},
            id="tagged-evidence-and-memory-tags-alike",
        ),
        pytest.param("gap", {**EMPTY_FIELDS, "tone": ["Hopeful"]}, id="tagged-no-author-overlay-empty-stays-empty"),
        pytest.param("proposed", EMPTY_FIELDS, id="tagged-a-proposed-tag-is-not-returned"),
        pytest.param(
            "legacy", {"pacing": "quick, relentless", "tone": "wry voice"}, id="untagged-legacy-shape-with-author"
        ),
        pytest.param(
            "thin",
            {"pacing": "brisk and breathless", "tone": "wry voice"},
            id="not-enough-evidence-legacy-shape-with-author",
        ),
    ],
)
def test_get_work_details_styles(manager, catalog, key, expected):
    details = server.get_work_details(str(catalog[key]))

    assert details["styles"] == expected
    assert details["title"] == TITLES[key]
    assert details["description"] == f"About {TITLES[key]}."
    assert details["genres"] == ["Invented"]
    assert details["tropes"] == [
        {"name": "Shared Trope", "description": None, "relevance": 1.0, "justification": "shown"}
    ]


def test_a_rejected_tag_disappears_from_every_reader_at_once(manager, catalog):
    with manager.get_session() as session:
        session.execute(
            update(StyleVocabularyTag)
            .where(StyleVocabularyTag.field == "tone", StyleVocabularyTag.name == "Gritty")
            .values(status="rejected", decided_by="owner", decided_at=T0, reason="test")
        )

    assert server.get_work_details(str(catalog["evidence"]))["styles"]["tone"] == ["Dark"]
    with manager.get_session() as session:
        tags = reads.work_style_tags(session, [catalog["evidence"]])[catalog["evidence"]]
        assert "Gritty" not in reads.cloud_tag_names(tags)
        assert {"attribute": "tone", "name": "Gritty"} not in reads.style_entries(tags)
        with pytest.raises(TagMappingError):  # no longer an exact tag, and nothing is embedded
            reads.map_targets(session, ["Gritty"], request_embed)


# --- GET /api/works ---------------------------------------------------------------------------------


def test_api_works_lists_a_tagged_works_tags_and_an_untagged_works_legacy_styles(manager, catalog):
    rows = TestClient(api_main.app).get("/api/works", params={"limit": 200}).json()
    styles = {row["title"]: row["styles"] for row in rows}

    assert len(rows) == 7 and set(styles) == set(TITLES.values())
    assert styles["Tagged Evidence"] == [
        {"attribute": "pacing", "name": "Fast-Paced"},
        {"attribute": "emotional_distance", "name": "Warm"},
        {"attribute": "humor_style", "name": "Dry"},
        {"attribute": "perspective", "name": "First-Person"},
        {"attribute": "perspective", "name": "Single POV"},
        {"attribute": "tone", "name": "Dark"},
        {"attribute": "tone", "name": "Gritty"},
    ]
    assert styles["Tagged Author Gap"] == [{"attribute": "tone", "name": "Hopeful"}]
    assert styles["Tagged Proposal Only"] == []
    assert styles["Untagged Legacy"] == [{"attribute": "pacing", "name": "quick, relentless"}]
    assert styles["Untagged Not Enough Evidence"] == [{"attribute": "pacing", "name": "brisk and breathless"}]
    evidence_row = next(row for row in rows if row["title"] == "Tagged Evidence")
    assert set(evidence_row) == {"id", "title", "authors", "publication_year", "genres", "moods", "tropes", "styles"}


# --- Analysis radar and style cloud -----------------------------------------------------------------


def _read(manager, catalog, *keys: str) -> None:
    with manager.get_session() as session:
        for key in keys:
            edition = Edition(work_id=catalog[key], format="ebook")
            session.add(edition)
            session.flush()
            session.add(
                ReadingHistory(
                    edition_id=edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2020, 3, 1), user_rating=4
                )
            )


def _legacy_pace(cosine: float, salt: str) -> float:
    """What the legacy projection gives a pacing row, recomputed from the anchors."""
    low, high = (fake_embed(text) for text in analysis_style.ANCHORS["pace"])
    return analysis_style.score_axis(near(FAST_TEXT, cosine, salt), low, high)


READ = ("evidence", "memory", "proposed", "legacy", "thin")


def test_the_radar_averages_scale_positions_and_legacy_projections_one_vote_per_read_work(manager, catalog):
    _read(manager, catalog, *READ)

    with patch.object(analysis_style, "default_embedder", lambda: fake_embed):
        radar = TestClient(api_main.app).get("/api/analysis").json()["style_radar"]

    assert set(radar) == set(analysis_style.AXES)
    # pace: Fast-Paced is the top step (1.0) on two tagged works, evidence and memory
    # alike; the two untagged works are projected as before.
    expected_pace = (1.0 + 1.0 + _legacy_pace(0.8, "l2") + _legacy_pace(0.7, "l3")) / 4
    assert radar["pace"] == pytest.approx(expected_pace, abs=1e-6)
    assert radar["warmth"] == pytest.approx(0.75)  # Warm is step 3 of 5 (0-based), on one work
    assert {axis for axis, value in radar.items() if value is not None} == {"pace", "warmth"}


def test_the_radar_needs_no_embedder_for_tagged_works(manager, catalog):
    _read(manager, catalog, *READ)

    with patch.object(analysis_style, "default_embedder", lambda: None):
        radar = TestClient(api_main.app).get("/api/analysis").json()["style_radar"]

    assert radar["pace"] == 1.0 and radar["warmth"] == 0.75
    assert {axis for axis, value in radar.items() if value is not None} == {"pace", "warmth"}


def test_the_cloud_counts_every_cloud_tag_of_a_tagged_work_and_one_legacy_value_per_field_otherwise(manager, catalog):
    _read(manager, catalog, *READ)

    with patch.object(analysis_style, "default_embedder", lambda: None):
        body = TestClient(api_main.app).get("/api/analysis").json()

    assert {row["name"]: row["count"] for row in body["style_cloud"]} == {
        "Dark": 1,
        "Gritty": 1,
        "First-Person": 1,
        "Single POV": 1,  # as spelled, not title-cased
        "Hopeful": 1,
        "Wry Voice": 2,  # the two untagged works' legacy tone, from their author
    }  # no Dry (humor_style is not a cloud field), no Devastating (proposed), no pacing values
    assert body["snapshot"]["total_read"] == 5


# --- tag embeddings ---------------------------------------------------------------------------------


def test_storing_tag_embeddings_is_idempotent_and_never_overwrites(manager):
    pending = tag_embeddings.pending(manager)
    assert len(pending) == ALL_TAGS and len(tag_embeddings.pending(manager, "book")) == BOOK_TAGS

    assert _embed_vocabulary(manager, scope=None) == ALL_TAGS
    assert tag_embeddings.pending(manager) == []
    assert _embedded_counts(manager) == {"book": BOOK_TAGS, "narrator": 34, "edition": EDITION_TAGS}

    tag = pending[0]
    with manager.get_session() as session:
        assert service.store_tag_embeddings(session, {tag.id: fake_embed("something else")}) == 0
    with manager.get_session() as session:
        stored = session.execute(
            select(StyleVocabularyTag.embedding).where(StyleVocabularyTag.id == tag.id)
        ).scalar_one()
        expected = fake_embed(tag_embeddings.embedding_text(tag.field, tag.name, tag.definition))
        assert list(stored) == pytest.approx(expected, abs=1e-6)


def test_a_proposed_tag_is_not_embedded(manager, catalog):
    _embed_vocabulary(manager, scope=None)
    with manager.get_session() as session:
        row = session.execute(
            select(StyleVocabularyTag.status, StyleVocabularyTag.embedding).where(
                StyleVocabularyTag.name == "Devastating"
            )
        ).one()
    assert row.status == "proposed" and row.embedding is None


def test_nearest_tag_ties_resolve_by_field_then_name(manager):
    same = fake_embed("one direction")
    with manager.get_session() as session:
        ids = session.execute(
            select(StyleVocabularyTag.id).where(
                StyleVocabularyTag.entity == "book", StyleVocabularyTag.name.in_(["Dark", "Brisk", "Grim"])
            )
        ).scalars()
        service.store_tag_embeddings(session, dict.fromkeys(ids, same))
    with manager.get_session() as session:
        row = session.execute(reads.nearest_tag_select(same)).one()
    assert (row.field, row.name) == ("pacing", "Brisk")
    assert MatchedTag(row.id, row.field, row.name, 1.0 - float(row.distance)).similarity == pytest.approx(1.0)


# --- the operator command ---------------------------------------------------------------------------


def test_the_embed_command_reports_then_applies_then_has_nothing_left_to_do(manager, capsys):
    """The round trip as the operator runs it: dry run, apply, apply again."""
    calls: list[str] = []

    def embed(text):
        calls.append(text)
        return fake_embed(text)

    assert tag_embeddings.main([], db_manager=manager, embed=embed) == 0
    dry = capsys.readouterr().out
    assert "approved tags without an embedding: 155 (book: 108, edition: 13, narrator: 34)" in dry
    assert "dry run: nothing embedded. --apply makes 155 embedding call(s)." in dry
    assert calls == [] and _embedded_counts(manager) == {}

    assert tag_embeddings.main(["--apply"], db_manager=manager, embed=embed) == 0
    assert "embedded and stored: 155; still without an embedding: 0" in capsys.readouterr().out
    assert len(calls) == ALL_TAGS and len(set(calls)) == ALL_TAGS
    assert FAST_TEXT in calls
    assert _embedded_counts(manager) == {"book": BOOK_TAGS, "narrator": 34, "edition": EDITION_TAGS}

    assert tag_embeddings.main(["--apply"], db_manager=manager, embed=embed) == 0
    assert "approved tags without an embedding: 0 (none)" in capsys.readouterr().out
    assert len(calls) == ALL_TAGS


def test_the_embed_command_stores_nothing_when_an_embedding_call_fails(manager):
    def embed(text):
        if text.startswith("tone:"):
            raise RuntimeError("quota exceeded")
        return fake_embed(text)

    with pytest.raises(RuntimeError, match="quota exceeded"):
        tag_embeddings.main(["--apply", "--scope", "book"], db_manager=manager, embed=embed)
    assert _embedded_counts(manager) == {}
