"""A fixed legacy-only catalog and one call of every style reader over it (GH #72).

`test_style_readers_untagged_baseline.py` seeds this catalog, collects what every reader
returns and compares it with `test/data/style_readers_legacy_baseline.json`, which was
recorded from the commit BEFORE the readers learned about tags. That is the proof that,
while no entity is tagged, every reader answers exactly as it did.

This module must import nothing the readers' change added, so the same file can run against
the old code to (re)record the baseline:

    RECORD_STYLE_READER_BASELINE=1 PYTHONPATH=<checkout of the old commit>/src \\
        pytest test/integration/test_style_readers_untagged_baseline.py

No model is called: embeddings come from `fake_embed`, built from SHA-256 so every platform
gets the same vectors.
"""

from __future__ import annotations

import hashlib
import math
from contextlib import ExitStack, contextmanager
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

from agentic_librarian.api import analysis_style
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    AuthorStyle,
    Edition,
    Narrator,
    ReadingHistory,
    Style,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkStyle,
    WorkTrope,
)
from agentic_librarian.mcp import server

DIMENSIONS = 1536


def _normalised(values: list[float]) -> list[float]:
    norm = math.sqrt(math.fsum(v * v for v in values))
    return [v / norm for v in values]


def fake_embed(text: str) -> list[float]:
    """A deterministic unit vector for a text; two different texts are close to orthogonal."""
    raw: list[float] = []
    block = 0
    while len(raw) < DIMENSIONS:
        digest = hashlib.sha256(f"{text}|{block}".encode()).digest()
        raw.extend((byte - 127.5) / 127.5 for byte in digest)
        block += 1
    return _normalised(raw[:DIMENSIONS])


def near(text: str, cosine: float, salt: str) -> list[float]:
    """A unit vector whose cosine similarity to `fake_embed(text)` is `cosine`."""
    base = fake_embed(text)
    other = fake_embed(salt)
    along = math.fsum(o * b for o, b in zip(other, base, strict=True))
    perpendicular = _normalised([o - along * b for o, b in zip(other, base, strict=True)])
    side = math.sqrt(1.0 - cosine * cosine)
    return [cosine * b + side * p for b, p in zip(base, perpendicular, strict=True)]


@contextmanager
def fake_embedder():
    """Every embedding the readers ask for comes from `fake_embed`."""
    analysis_style._anchor_cache.clear()
    with ExitStack() as stack:
        stack.enter_context(patch.object(server.TropeManager, "_get_embedding", lambda self, text: fake_embed(text)))
        stack.enter_context(patch.object(server.StyleManager, "_get_embedding", lambda self, text: fake_embed(text)))
        stack.enter_context(patch.object(server, "get_cached_embedding", lambda model, text: fake_embed(text)))
        stack.enter_context(patch.object(analysis_style, "default_embedder", lambda: fake_embed))
        try:
            yield
        finally:
            analysis_style._anchor_cache.clear()


def _style(session, name: str, category: str, embedding: list[float] | None) -> Style:
    style = Style(name=name, category=category, embedding=embedding)
    session.add(style)
    session.flush()
    return style


def _work(session, title, author, *, genres, tropes=(), styles=()) -> Work:
    work = Work(title=title, genres=genres, moods=["tense"], description=f"About {title}.")
    session.add(work)
    session.flush()
    session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
    for name, cosine_to, cosine, relevance in tropes:
        trope = Trope(name=name, description=f"{name} described", embedding=near(cosine_to, cosine, name))
        session.add(trope)
        session.flush()
        session.add(WorkTrope(work_id=work.id, trope_id=trope.id, relevance_score=relevance, justification="shown"))
    for attribute, style in styles:
        session.add(WorkStyle(work_id=work.id, style_id=style.id, attribute_type=attribute))
    session.flush()
    return work


def _read(session, work: Work, fmt: str, rating: int, narrator: Narrator | None = None) -> None:
    edition = Edition(work_id=work.id, format=fmt)
    if narrator is not None:
        edition.narrators.append(narrator)
    session.add(edition)
    session.flush()
    session.add(
        ReadingHistory(
            edition_id=edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2020, 3, 1), user_rating=rating
        )
    )


def seed_legacy_catalog(session) -> dict:
    """Six works with legacy styles only: author baselines, work overrides, an unstyled
    author, an unembedded style, read history and a To Read list.

    No two works tie in any search below: on a tie the old code returned them in whatever
    order the rows arrived, which no recording could pin."""
    swift, grim, plain = (Author(name=name) for name in ("Baseline Swift", "Baseline Grim", "Baseline Plain"))
    narrator = Narrator(name="Baseline Narrator")
    session.add_all([swift, grim, plain, narrator])
    session.flush()

    propulsive = _style(session, "propulsive, cinematic momentum", "Author", near("propulsive", 0.9, "s1"))
    wry = _style(session, "wry, knowing narration", "Author", near("wry", 0.8, "s2"))
    lush = _style(session, "lush, ornate sentences", "Author", near("ornate prose", 0.7, "s3"))
    grimdark = _style(session, "grimdark, unsparing", "Author", near("grimdark", 0.9, "s4"))
    close_third = _style(session, "third person limited", "Author", None)
    first_person = _style(session, "first person, present tense", "Work", near("first person", 0.85, "s5"))
    slow = _style(session, "slow, deliberate build", "Work", near("slow burn", 0.9, "s6"))
    banter = _style(session, "quick banter", "Work", near("wry", 0.6, "s7"))
    for author, attribute, style in (
        (swift, "pacing", propulsive),
        (swift, "tone", wry),
        (swift, "prose_density", lush),
        (grim, "tone", grimdark),
        (grim, "perspective", close_third),
    ):
        session.add(AuthorStyle(author_id=author.id, style_id=style.id, attribute_type=attribute))

    works = {
        "alpha": _work(
            session,
            "Alpha Run",
            swift,
            genres=["Thriller"],
            tropes=[("Heist Crew Assembles", "heist crew", 0.9, 1.0)],
            styles=[("perspective", first_person)],
        ),
        "beta": _work(
            session,
            "Beta Siege",
            grim,
            genres=["Fantasy"],
            tropes=[("Siege Warfare", "grimdark war", 0.9, 0.8)],
            styles=[("pacing", slow)],
        ),
        "gamma": _work(
            session, "Gamma Court", swift, genres=["Fantasy"], tropes=[("Court Intrigue", "court intrigue", 0.8, 1.0)]
        ),
        "delta": _work(
            session, "Delta Drift", plain, genres=["Science Fiction"], tropes=[("Loose Crew", "heist crew", 0.6, 0.5)]
        ),
        "epsilon": _work(session, "Epsilon Unstyled", plain, genres=["Mystery"]),
        "zeta": _work(
            session,
            "Zeta Banter",
            swift,
            genres=["Thriller"],
            tropes=[("Found Family", "found family", 0.9, 1.0)],
            styles=[("dialogue_style", banter), ("perspective", first_person)],
        ),
    }
    _read(session, works["alpha"], "audiobook", 5, narrator)
    _read(session, works["beta"], "ebook", 3)
    _read(session, works["gamma"], "ebook", 4)
    saved_at = datetime(2026, 1, 1, tzinfo=UTC)
    for days, key in enumerate(("delta", "epsilon", "zeta")):
        session.add(
            ToRead(
                work_id=works[key].id,
                user_id=DEFAULT_USER_ID,
                source="reader",
                state="saved",
                created_at=saved_at + timedelta(days=days),
            )
        )
    session.flush()
    return {key: work.id for key, work in works.items()}


def _titles(rows: list[dict]) -> list[dict]:
    """Rows as returned and in the order returned, minus what differs from run to run
    (ids, timestamps). A work's `styles` list comes from an unordered relationship, so it
    is sorted."""
    out = []
    for row in rows:
        row = {k: v for k, v in row.items() if k not in ("id", "saved_at")}
        if isinstance(row.get("styles"), list):
            row["styles"] = sorted(row["styles"], key=lambda style: (style["attribute"], style["name"]))
        out.append(row)
    return out


def _ranked(rows: list[dict]) -> list[dict]:
    """A count list with equal counts in name order (their order was never defined)."""
    return sorted(rows, key=lambda row: (-row["count"], row["name"]))


def collect_reader_outputs(client, works: dict[str, object]) -> dict:
    """What every reader of style data returns for the seeded catalog, in a JSON-able shape."""
    with fake_embedder():
        analysis = client.get("/api/analysis").json()
        analysis["snapshot"].pop("read_this_year")
        analysis["snapshot"]["formats"] = _ranked(analysis["snapshot"]["formats"])
        for key in ("genres", "moods", "top_tropes", "authors", "narrators", "style_cloud"):
            analysis[key] = _ranked(analysis[key])
        return {
            "search_tropes_and_styles": _titles(
                server.search_internal_database(target_tropes=["heist crew"], target_styles=["propulsive", "wry"])
            ),
            "search_styles_only_with_exclusions": _titles(
                server.search_internal_database(
                    target_tropes=[],
                    target_styles=["first person", "ornate prose"],
                    exclude_tropes=["grimdark war"],
                    exclude_styles=["grimdark"],
                )
            ),
            "search_excluding_a_style": _titles(
                server.search_internal_database(
                    target_tropes=["grimdark war", "heist crew"], target_styles=["slow burn"], exclude_styles=["wry"]
                )
            ),
            "search_limit_one": _titles(
                server.search_internal_database(target_tropes=[], target_styles=["first person"], limit=1)
            ),
            "to_read_ranked": _titles(server.get_to_read_list(target_tropes=["heist crew"], target_styles=["wry"])),
            "to_read_ranked_by_style_only": _titles(server.get_to_read_list(target_tropes=[], target_styles=["wry"])),
            "to_read_unranked": _titles(server.get_to_read_list(target_tropes=[])),
            "work_details": {key: server.get_work_details(str(work_id)) for key, work_id in sorted(works.items())},
            "api_works": _titles(client.get("/api/works", params={"limit": 200}).json()),
            "api_analysis": analysis,
        }
