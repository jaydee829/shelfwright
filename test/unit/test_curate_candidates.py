import pytest

from agentic_librarian.agents import candidates


def _patch(monkeypatch, internal, status, suggested=frozenset()):
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: internal)
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: status)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set(suggested))


def test_curate_orders_unread_first_and_drops_recent_reads(monkeypatch):
    internal = [
        {"id": "w-old", "title": "Old Read", "authors": ["A"], "genres": ["sf"], "description": "d1"},
        {"id": "w-recent", "title": "Recent Read", "authors": ["B"], "genres": [], "description": "d2"},
        {"id": "w-new", "title": "Fresh", "authors": ["C"], "genres": [], "description": "d3"},
    ]
    status = {
        "w-old": {"status": "Read", "last_read": "2019-01-01", "is_re_read_candidate": True, "rating": 5},
        "w-recent": {"status": "Read", "last_read": "2025-12-01", "is_re_read_candidate": False, "rating": None},
        "w-new": {"status": "Unread", "last_read": None, "is_re_read_candidate": True, "rating": None},
    }
    _patch(monkeypatch, internal, status)

    out = candidates.curate_candidates(["cozy"], ["lyrical"])

    ids = [c["id"] for c in out["candidates"]]
    assert ids == ["w-new", "w-old"]  # unread first; recent read dropped
    assert out["has_unread"] is True
    assert out["unread_count"] == 1 and out["reread_count"] == 1
    new_card = out["candidates"][0]
    assert new_card["read_status"] == "new" and new_card["last_read"] is None
    old_card = out["candidates"][1]
    assert old_card["read_status"] == "reread" and old_card["last_read"] == "2019-01-01" and old_card["rating"] == 5


def test_curate_reports_no_unread_when_all_reads_eligible(monkeypatch):
    internal = [{"id": "w1", "title": "T", "authors": [], "genres": [], "description": ""}]
    status = {"w1": {"status": "Read", "last_read": "2018-01-01", "is_re_read_candidate": True, "rating": None}}
    _patch(monkeypatch, internal, status)

    out = candidates.curate_candidates(["x"], None)
    assert out["has_unread"] is False
    assert [c["id"] for c in out["candidates"]] == ["w1"]


def test_curate_excludes_actively_suggested_works(monkeypatch):
    """Fresh candidate sets must not re-offer works the Librarian already suggested and the
    user never acted on (#125: Starsight was re-presented after the user deflected it)."""
    internal = [
        {"id": "w-pitched", "title": "Already Pitched", "authors": [], "genres": [], "description": ""},
        {"id": "w-new", "title": "Fresh", "authors": [], "genres": [], "description": ""},
    ]
    status = {
        "w-pitched": {"status": "Unread", "last_read": None, "is_re_read_candidate": True, "rating": None},
        "w-new": {"status": "Unread", "last_read": None, "is_re_read_candidate": True, "rating": None},
    }
    _patch(monkeypatch, internal, status, suggested={"w-pitched"})

    out = candidates.curate_candidates(["x"])
    assert [c["id"] for c in out["candidates"]] == ["w-new"]


def test_curate_does_not_reinject_prior_suggestions(monkeypatch):
    """curate no longer unions get_unacted_suggestions into fresh candidate sets (#125:
    the union floated deflected suggestions back to the top on every new request)."""
    called = []
    monkeypatch.setattr(
        candidates,
        "search_internal_database",
        lambda **kw: [{"id": "w1", "title": "T", "authors": [], "genres": [], "description": ""}],
    )
    monkeypatch.setattr(
        candidates,
        "get_unacted_suggestions",
        lambda **kw: called.append(kw) or [{"id": "s1", "title": "Prior Pick", "justification": "j"}],
        raising=False,
    )
    monkeypatch.setattr(
        candidates,
        "get_read_status",
        lambda ids: {
            i: {"status": "Unread", "last_read": None, "is_re_read_candidate": True, "rating": None} for i in ids
        },
    )
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())

    out = candidates.curate_candidates(["x"])
    assert [c["id"] for c in out["candidates"]] == ["w1"]
    assert called == []  # never consulted for fresh candidates


def test_curate_returns_empty_when_search_finds_nothing(monkeypatch):
    """With the unacted union removed, an empty search means an empty candidate set —
    has_unread False signals the caller to delegate to the Explorer."""
    _patch(monkeypatch, [], {})
    out = candidates.curate_candidates(["x"], [])
    assert out == {"candidates": [], "has_unread": False, "unread_count": 0, "reread_count": 0}


@pytest.mark.parametrize(
    ("exclude_tropes", "exclude_styles"),
    [
        (["gore"], None),
        (None, ["grimdark prose"]),
        (["gore", "body horror"], ["grimdark prose"]),
    ],
)
def test_curate_forwards_exclusions_to_search(monkeypatch, exclude_tropes, exclude_styles):
    seen = {}

    def fake_search(**kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(candidates, "search_internal_database", fake_search)
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: {})
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())

    candidates.curate_candidates(["x"], None, exclude_tropes=exclude_tropes, exclude_styles=exclude_styles)
    assert seen.get("exclude_tropes") == exclude_tropes
    assert seen.get("exclude_styles") == exclude_styles


def test_extract_candidate_ids_passes_session_constraints_as_exclusions(monkeypatch):
    """The Analyst's session_constraints ('less fantasy') must structurally reach retrieval
    as negative targets, not just live in the prompt (#125)."""
    seen = {}

    def fake_search(**kw):
        seen.update(kw)
        return [{"id": "w1"}, {"id": "w2"}]

    monkeypatch.setattr(candidates, "search_internal_database", fake_search)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())

    state = {"targets": {"tropes": ["heist"], "styles": ["witty"], "session_constraints": ["high fantasy", "gore"]}}
    ids = candidates.extract_candidate_ids(state)

    assert ids == ["w1", "w2"]
    assert seen.get("target_tropes") == ["heist"]
    assert seen.get("target_styles") == ["witty"]
    assert seen.get("exclude_tropes") == ["high fantasy", "gore"]
    assert seen.get("exclude_styles") == ["high fantasy", "gore"]


def test_extract_candidate_ids_excludes_actively_suggested(monkeypatch):
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: [{"id": "w-pitched"}, {"id": "w-new"}])
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: {"w-pitched"})

    state = {"targets": {"tropes": ["heist"], "styles": [], "session_constraints": []}}
    assert candidates.extract_candidate_ids(state) == ["w-new"]


def test_extract_candidate_ids_does_not_reinject_prior_suggestions(monkeypatch):
    called = []
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: [{"id": "w1"}])
    monkeypatch.setattr(
        candidates,
        "get_unacted_suggestions",
        lambda **kw: called.append(kw) or [{"id": "s1"}],
        raising=False,
    )
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())

    state = {"targets": {"tropes": ["heist"], "styles": [], "session_constraints": []}}
    assert candidates.extract_candidate_ids(state) == ["w1"]
    assert called == []


# --- genres (GH #334) ---------------------------------------------------------------------------------

_UNREAD = {"status": "Unread", "last_read": None, "is_re_read_candidate": True, "rating": None}


def _row(wid: str, **extra: object) -> dict:
    return {"id": wid, "title": wid, "authors": [], "genres": ["War"], "description": "", "tropes": [], **extra}


def _patch_genre_search(monkeypatch, rows, unknown=()):
    from agentic_librarian.mcp.server import CatalogSearch

    seen: list[dict] = []

    def search(**kw):
        seen.append(kw)
        return CatalogSearch(rows=rows, unknown_genres=list(unknown))

    monkeypatch.setattr(candidates, "search_catalog", search)
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: dict.fromkeys(ids, _UNREAD))
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    return seen


def test_curate_passes_genres_on_and_copies_the_mark(monkeypatch):
    seen = _patch_genre_search(
        monkeypatch, [_row("w1", in_wanted_genres=True), _row("w2", in_wanted_genres=False)], unknown=["Cryptozoology"]
    )
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: pytest.fail("the search without genres"))

    out = candidates.curate_candidates(
        ["x"], ["Dry"], 4, exclude_tropes=["gore"], exclude_styles=["Grim"], target_genres=["War", "Cryptozoology"]
    )

    assert seen == [
        {
            "target_tropes": ["x"],
            "target_styles": ["Dry"],
            "limit": 4,
            "exclude_tropes": ["gore"],
            "exclude_styles": ["Grim"],
            "target_genres": ["War", "Cryptozoology"],
        }
    ]
    assert [(c["id"], c["in_wanted_genres"]) for c in out["candidates"]] == [("w1", True), ("w2", False)]
    assert out["unknown_genres"] == ["Cryptozoology"]
    assert (out["has_unread"], out["unread_count"], out["reread_count"]) == (True, 2, 0)


def test_curate_copies_the_mark_onto_a_reread(monkeypatch):
    _patch_genre_search(monkeypatch, [_row("w1", in_wanted_genres=True)])
    read = {"status": "Read", "last_read": "2018-01-01", "is_re_read_candidate": True, "rating": 5}
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: {"w1": read})
    (candidate,) = candidates.curate_candidates(["x"], target_genres=["War"])["candidates"]
    assert candidate["read_status"] == "reread" and candidate["in_wanted_genres"] is True


def test_curate_names_unknown_genres_only_when_there_are_any(monkeypatch):
    _patch_genre_search(monkeypatch, [_row("w1", in_wanted_genres=True)])
    assert "unknown_genres" not in candidates.curate_candidates(["x"], target_genres=["War"])


def test_curate_names_unknown_genres_when_nothing_was_found(monkeypatch):
    _patch_genre_search(monkeypatch, [], unknown=["Cryptozoology"])
    assert candidates.curate_candidates(["x"], target_genres=["Cryptozoology"]) == {
        "candidates": [],
        "has_unread": False,
        "unread_count": 0,
        "reread_count": 0,
        "unknown_genres": ["Cryptozoology"],
    }


@pytest.mark.parametrize("genres", [{}, {"target_genres": None}, {"target_genres": []}])
def test_curate_without_genres_calls_the_search_it_always_called(monkeypatch, genres):
    seen: list[dict] = []
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: seen.append(kw) or [_row("w1")])
    monkeypatch.setattr(candidates, "search_catalog", lambda **kw: pytest.fail("the search with genres"))
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: dict.fromkeys(ids, _UNREAD))
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())

    out = candidates.curate_candidates(["x"], **genres)

    assert seen == [
        {"target_tropes": ["x"], "target_styles": None, "limit": 10, "exclude_tropes": None, "exclude_styles": None}
    ]
    assert set(out) == {"candidates", "has_unread", "unread_count", "reread_count"}
    assert "in_wanted_genres" not in out["candidates"][0]


def test_extract_candidate_ids_ignores_genres(monkeypatch):
    """The one-shot pipeline's first step searches as before, whatever its Analyst answers."""
    seen: list[dict] = []
    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: seen.append(kw) or [{"id": "w1"}])
    monkeypatch.setattr(candidates, "search_catalog", lambda **kw: pytest.fail("the search with genres"))
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    state = {"targets": {"tropes": ["heist"], "styles": [], "session_constraints": [], "genres": ["War"]}}
    assert candidates.extract_candidate_ids(state) == ["w1"]
    assert set(seen[0]) == {"target_tropes", "target_styles", "exclude_tropes", "exclude_styles"}


def test_the_candidates_tool_with_genres_passes_everything_on(monkeypatch):
    from agentic_librarian.mcp import server

    seen: list[tuple] = []
    monkeypatch.setattr(candidates, "curate_candidates", lambda *a, **kw: seen.append((a, kw)) or {"candidates": []})
    out = server.get_recommendation_candidates_with_genres(["x"], ["Dry"], 4, ["gore"], ["Grim"], ["War"])
    assert out == {"candidates": []}
    assert seen == [
        (
            (["x"], ["Dry"]),
            {"limit": 4, "exclude_tropes": ["gore"], "exclude_styles": ["Grim"], "target_genres": ["War"]},
        )
    ]
