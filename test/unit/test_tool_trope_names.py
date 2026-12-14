"""The trope names the Librarian's tools hand back for a book (GH #68): the names it may
copy into `because_tropes`. Pure tests on stand-in works; what the tools return from
Postgres, and how many queries that costs, is in the db_integration suites."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentic_librarian.agents import candidates
from agentic_librarian.mcp import server
from agentic_librarian.pitches import service as pitches


def _work(tropes, genres=None, moods=None):
    return SimpleNamespace(
        genres=genres,
        moods=moods,
        tropes=[
            SimpleNamespace(
                trope=SimpleNamespace(name=name, status="approved"), relevance_score=score, justification=why
            )
            for name, score, why in tropes
        ],
    )


def test_tool_trope_names_are_the_display_ranking_capped_at_five():
    work = _work(
        [
            ("Slow Burn", 0.6, "j"),
            ("Found Family", 0.95, "j"),
            ("Heist", 0.9, "j"),
            ("Unreliable Narrator", 0.7, "j"),
            ("Locked Room", 0.5, "j"),
            ("Mentor's Death", 0.8, "j"),
            ("Road Trip", 0.4, "j"),
        ]
    )
    assert server.TROPES_PER_TOOL_ITEM == 5
    assert server.tool_trope_names(work) == [
        "Found Family",
        "Heist",
        "Mentor's Death",
        "Unreliable Narrator",
        "Slow Burn",
    ]


def test_genre_and_mood_fallbacks_and_junk_do_not_take_a_place():
    """The fast pass re-encodes genres and moods as tropes. They are not what a pick is
    "because of", and five of them must not crowd out the real ones."""
    work = _work(
        [
            ("fantasy", 1.0, None),
            ("science-fiction-fantasy", 1.0, None),
            ("tense", 1.0, None),
            ("1", 1.0, None),  # junk: cleans to nothing
            ("Found Family", 0.9, "j"),
            ("The Chosen One (Subverted)", 0.8, None),  # real, though unjustified (#69)
        ],
        genres=["Fantasy", "Science Fiction"],
        moods=["Tense"],
    )
    assert server.tool_trope_names(work) == ["Found Family", "The Chosen One (Subverted)"]


def test_an_overlong_name_is_left_out_not_truncated():
    """A cut name could never match the catalog again, so it is skipped and the next
    trope takes its place."""
    long_name = "A " + "very " * 20 + "long trope name"
    assert len(long_name) > server.MAX_TOOL_TROPE_CHARS
    work = _work([(long_name, 0.99, "j"), ("Heist", 0.5, "j")])
    assert server.tool_trope_names(work) == ["Heist"]


def test_a_work_with_no_tropes_yet_gives_an_empty_list():
    assert server.tool_trope_names(_work([])) == []


def test_every_name_a_tool_returns_survives_because_validation():
    """The point of returning them: copied back as because_tropes, each one is kept."""
    work = _work([("Enemies / Lovers", 0.9, "j"), ("Mentor's Death", 0.8, "j"), ("Heist", 0.7, None)])
    names = server.tool_trope_names(work)
    on_work = [wt.trope.name for wt in work.tropes]
    assert pitches.match_because_tropes(names, on_work) == names


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"id": "w", "tropes": ["Heist", "Found Family"]}, ["Heist", "Found Family"]),
        ({"id": "w"}, []),
        ({"id": "w", "tropes": None}, []),
    ],
)
def test_candidate_view_carries_the_tropes_through(row, expected):
    assert candidates._candidate_view(row)["tropes"] == expected


def test_curated_candidates_keep_each_books_tropes(monkeypatch):
    rows = [
        {"id": "new", "title": "N", "authors": [], "genres": [], "description": "", "tropes": ["Heist"]},
        {"id": "old", "title": "O", "authors": [], "genres": [], "description": "", "tropes": ["Slow Burn"]},
    ]
    status = {"old": {"status": "Read", "last_read": "2019-01-01", "is_re_read_candidate": True, "rating": 5}}
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: rows)
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: status)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())

    out = candidates.curate_candidates(["cozy"])

    assert out["candidates"] == [
        {
            "id": "new",
            "title": "N",
            "authors": [],
            "genres": [],
            "description": "",
            "tropes": ["Heist"],
            "read_status": "new",
            "last_read": None,
            "rating": None,
        },
        {
            "id": "old",
            "title": "O",
            "authors": [],
            "genres": [],
            "description": "",
            "tropes": ["Slow Burn"],
            "read_status": "reread",
            "last_read": "2019-01-01",
            "rating": 5,
        },
    ]


@pytest.mark.parametrize("tool", ["get_recommendation_candidates", "get_to_read_list", "recall_pitches"])
def test_tool_descriptions_tell_the_model_the_tropes_are_there(tool):
    doc = " ".join(getattr(server, tool).__doc__.split())
    assert "tropes" in doc
    assert "because_tropes" in doc
