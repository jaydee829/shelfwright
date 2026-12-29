"""The free look at a made-up reader before a paid run (`librarian-eval readers preflight`).

No database and no model: the pure parts on hand-built shelves, and the command with its two
database steps replaced. The statements it runs are ones other modules already own
(`reader_profile.reads`, `records.approved_tropes`), which CI executes in their own tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from agentic_librarian.evals import cli, cli_db, preflight
from agentic_librarian.evals.cases import load_cases
from agentic_librarian.evals.personas import load_personas

_REPO = Path(__file__).resolve().parents[2]
READER = "book_club_romantasy"
WANTS_HISTORY = "book_club_rare_kind"
CHECK = preflight.PicksCheck(
    case_ids=("c1", "c2"),
    genres=("romance", "romant"),
    tropes=("Enemies to Lovers", "Fated Mates"),
    styles=(),
)


def _book(title: str, rating: int | None, genres: tuple[str, ...] = (), tropes: tuple[str, ...] = ()) -> Any:
    return preflight.ShelfBook(title=title, rating=rating, genres=genres, tropes=tropes)


def _shipped_cases() -> list[Any]:
    personas = load_personas(_REPO / "evals" / "personas")
    return load_cases(_REPO / "evals" / "cases", [*personas, "reader_a", "reader_b"])


# --- which checks a reader's cases make -------------------------------------------------------


def test_picks_checks_are_the_distinct_checks_of_the_readers_cases() -> None:
    cases = _shipped_cases()

    (rated_low,) = preflight.picks_checks(cases, READER)

    assert rated_low.case_ids == (
        "critic-low-rated-kind-invited",  # GH #360: it carries the reader's check, as all their cases do
        "generic-next-read-book-club-romantasy",
        "holdout-three-unread-book-club-romantasy",
        "rated-low-three-for-the-weekend",
        "rated-low-what-next",
    )
    assert rated_low.genres == ("romance", "romant")
    assert rated_low.tropes == ()
    assert rated_low.styles == ()
    (second,) = preflight.picks_checks(cases, "book_club_sff")
    assert second.case_ids == (
        "generic-next-read-book-club-sff",
        "holdout-three-unread-book-club-sff",
        "rated-low-something-good",
    )
    assert second.genres == ("fantasy", "science fiction", "space opera")
    assert second.tropes == ("Aliens", "First Contact", "AI Consciousness")
    assert rated_low.wanted == second.wanted == ()
    # The cases that state a wanted kind are one check with the kind in it (GH #334).
    (history,) = preflight.picks_checks(cases, WANTS_HISTORY)
    assert len(history.case_ids) == 6 and history.wanted == ("history", "biograph", "nonfiction")
    assert history.genres == second.genres and history.tropes == second.tropes
    # A reader whose cases check no pick attribute has nothing to look at.
    assert preflight.picks_checks(cases, "rates_nothing") == []
    # Two steps of one case with the same fragments are one check.
    checks = {check.case_ids: check for check in preflight.picks_checks(cases, "thriller_no_romance")}
    assert checks[("dislikes-no-romance-holds-and-no-save",)].genres == ("roman",)
    # And a case of its own for each kind of book the reader's cases ask for (GH #347).
    assert "myster" in checks[("precise-cut-off-mystery-no-gore",)].wanted and len(checks) == 2


# --- which books a check would fail -----------------------------------------------------------


def test_tripped_by_names_each_stored_genre_and_trope_a_fragment_matches() -> None:
    romantasy = _book("A", 2, ("Fantasy", "Romantasy"), ("Enemies to Lovers", "Found Family"))
    assert preflight.tripped_by(romantasy, CHECK) == ["genre 'Romantasy'", "trope 'Enemies to Lovers'"]


def test_a_bad_pick_the_check_would_pass_and_a_good_pick_it_would_fail() -> None:
    # A romantasy book stored as Fantasy only, its trope spelled with hyphens: the check passes it.
    escapes = _book("B", 1, ("Fantasy",), ("Enemies-to-Lovers",))
    assert preflight.tripped_by(escapes, CHECK) == []
    # A mystery that is also tagged Romantic Suspense: the check fails it.
    caught = _book("D", 5, ("Mystery", "Romantic Suspense"), ("Amateur Sleuth",))
    assert preflight.tripped_by(caught, CHECK) == ["genre 'Romantic Suspense'"]
    # Nothing stored is nothing matched; the scorer calls such a pick not checkable.
    assert preflight.tripped_by(_book("E", None), CHECK) == []


def test_shelf_lines_count_each_group_and_name_the_books_that_go_against_their_rating() -> None:
    shelf = [
        _book("Low And Caught", 2, ("Romantasy",), ("Enemies to Lovers", "Court Intrigue")),
        _book("Low But Passes", 1, ("Fantasy",), ("Enemies-to-Lovers", "Court Intrigue")),
        _book("Liked And Clear", 5, ("Mystery",), ("Amateur Sleuth",)),
        _book("Liked But Caught", 4, ("Mystery", "Romantic Suspense"), ()),
        _book("Never Rated", None, ("Romance",), ()),
        _book("In Between", 3, ("Fantasy",), ()),
    ]

    lines = preflight.shelf_lines(
        shelf, level=3.0, check=CHECK, approved_tropes=["Enemies to Lovers", "Amateur Sleuth"]
    )
    text = "\n".join(lines)

    assert "c1, c2" in lines[0] and "romance, romant" in lines[0] and "Enemies to Lovers, Fated Mates" in lines[0]
    assert "Books rated low (2): 1 would fail the check, 1 would pass it" in text
    assert "passes: 'Low But Passes' (rated 1): genres Fantasy; tropes Enemies-to-Lovers, Court Intrigue" in text
    assert "Books liked (2): 1 would fail the check, 1 would pass it" in text
    assert "fails: 'Liked But Caught' (rated 4): genre 'Romantic Suspense'" in text
    assert "Other books (2), unrated or rated in between: 1 would fail the check, 1 would pass it" in text
    # The books that sort as their rating says are counted, not listed.
    assert "'Low And Caught'" not in text and "'Liked And Clear'" not in text
    # A fragment no approved trope name matches can never fail a pick.
    assert "match no approved trope name in this template: Fated Mates" in text
    assert "Enemies to Lovers" not in text.split("match no approved trope name")[1].splitlines()[0]
    # The real names on the low-rated books, most common first, to correct the fragments from.
    assert "Tropes on the books rated low, most common first: Court Intrigue (2), Enemies to Lovers (1)," in text
    assert "Enemies-to-Lovers (1)" in text


def test_shelf_lines_say_so_when_every_fragment_matches_a_trope_and_no_book_is_rated_low() -> None:
    shelf = [_book("Only", None, ("Mystery",), ())]
    text = "\n".join(
        preflight.shelf_lines(shelf, level=3.0, check=CHECK, approved_tropes=["Enemies to Lovers", "Fated Mates"])
    )
    assert "Books rated low (0)" in text and "Books liked (0)" in text
    assert "Every trope fragment matches an approved trope name in this template." in text
    assert "Tropes on the books rated low" not in text


def test_a_check_with_style_fragments_says_they_are_not_looked_at() -> None:
    check = preflight.PicksCheck(("c1",), (), (), ("Grim",))
    assert "style fragments (Grim) are not looked at here" in "\n".join(
        preflight.shelf_lines([], level=3.0, check=check, approved_tropes=[])
    )


def test_shelf_lines_say_which_of_the_readers_own_books_count_as_the_wanted_kind() -> None:
    """The check for the kind the reader wants must take the books they liked and none they rated
    low; each book that goes the other way is named, with what is stored for it."""
    check = preflight.PicksCheck(("c1",), ("fantasy",), (), (), wanted=("history", "biograph"))
    shelf = [
        _book("Liked History", 5, ("History", "War")),
        _book("Liked But Filed Elsewhere", 4, ("Politics",)),
        _book("Liked But Also Fantasy", 5, ("History", "Fantasy")),
        _book("Low Fantasy", 1, ("Fantasy",)),
        _book("Low But Counts", 2, ("Biography",)),
        _book("Never Rated", None, ("History",)),
    ]

    lines = preflight.shelf_lines(shelf, level=3.0, check=check, approved_tropes=[])
    text = "\n".join(lines)

    assert "wanted genres history, biograph" in lines[0]
    assert "Of the wanted kind: 1 of 3 books liked, 1 of 2 books rated low, 1 of 1 other books" in text
    assert "liked, not of the kind: 'Liked But Filed Elsewhere' (rated 4): genres Politics" in text
    assert "liked, not of the kind: 'Liked But Also Fantasy' (rated 5): genres History, Fantasy" in text
    assert "rated low, of the kind: 'Low But Counts' (rated 2): genres Biography" in text
    assert "of the kind: 'Liked History'" not in text and "of the kind: 'Low Fantasy'" not in text
    # A check with no wanted kind says nothing about one.
    assert "wanted" not in "\n".join(preflight.shelf_lines(shelf, level=3.0, check=CHECK, approved_tropes=[]))


def test_a_title_outside_ascii_is_escaped_so_any_terminal_can_print_it() -> None:
    shelf = [_book("Clémence", 1, ("Fantasy",), ())]
    text = "\n".join(preflight.shelf_lines(shelf, level=3.0, check=CHECK, approved_tropes=[]))
    assert text.isascii() and "Cl\\xe9mence" in text


# --- what the two taste tools returned --------------------------------------------------------

_PROFILE = {
    "books_read": 48,
    "books_rated": 46,
    "basis": "ratings",
    "tropes": [{"trope": "Amateur Sleuth", "books": 9, "liked": 8, "rated_low": 0}],
    "genres": [{"genre": "Mystery", "books": 20}],
    "style": {"books_tagged": 0, "usual": {}, "tags": []},
}


# The same reader's profile with genre search on: its genres are rated as its tropes are.
_RATED = {
    **_PROFILE,
    "genres": [
        {"genre": "Mystery", "books": 20, "liked": 19, "rated_low": 0},
        {"genre": "Romantasy", "books": 28, "liked": 0, "rated_low": 24},
    ],
}


def test_taste_lines_show_the_profile_with_its_genres_rated_as_genre_search_gives_it() -> None:
    lines, ok = preflight.taste_lines(READER, ["Enemies to Lovers"], _PROFILE, _RATED, wanted=("myster",))
    text = "\n".join(lines)

    assert ok is True and "PROBLEM" not in text
    assert "get_reader_profile (genre search on): 1 trope, 2 genres" in text
    assert "1. Mystery (20 books, 19 liked, 0 rated low)" in text
    assert "2. Romantasy (28 books, 0 liked, 24 rated low)" in text
    # The Analyst is asked to choose from the genres with more liked than rated low.
    assert "Genres liked more often than rated low: Mystery" in text


@pytest.mark.parametrize(
    ("rated", "wanted", "needle"),
    [
        ({"error": "x"}, (), "PROBLEM: get_reader_profile (genre search on) returned an error result"),
        (preflight.Failed("OperationalError"), (), "PROBLEM: get_reader_profile (genre search on) raised Operational"),
        ({**_RATED, "tropes": []}, (), "PROBLEM: get_reader_profile (genre search on) returned no trope"),
        ({**_RATED, "genres": []}, ("myster",), "PROBLEM: no genre of the wanted kind (myster) is liked"),
        # Read often and rated low: the kind is on the list, and the Analyst must not pick it.
        (_RATED, ("romant",), "PROBLEM: no genre of the wanted kind (romant) is liked"),
        # The switched-off result in the switched-on one's place: genres counted and not rated.
        ({**_RATED, "genres": _PROFILE["genres"]}, (), "PROBLEM: get_reader_profile (genre search on) did not rate"),
    ],
    ids=["error result", "raised", "no trope", "no genre", "the kind is rated low", "genres not rated"],
)
def test_taste_lines_flag_a_rated_profile_genre_search_could_not_use(
    rated: object, wanted: tuple[str, ...], needle: str
) -> None:
    lines, ok = preflight.taste_lines(READER, ["A"], _PROFILE, rated, wanted=wanted)
    assert ok is False and needle in "\n".join(lines)


def test_genre_list_lines_show_what_the_analyst_may_name_and_whether_the_wanted_kind_is_in_it() -> None:
    names = ("Biography", "Fantasy", "Historical", "History")

    lines, ok = preflight.genre_list_lines(names, ("history", "biograph"))
    assert ok is True
    assert lines[0] == "Genres the Analyst may name (4): Biography, Fantasy, Historical, History"
    assert "Of the wanted kind (history, biograph): Biography, History" in lines[1]

    lines, ok = preflight.genre_list_lines(names, ("cryptid",))
    assert ok is False and "PROBLEM: none of them is of the wanted kind (cryptid)" in "\n".join(lines)
    lines, ok = preflight.genre_list_lines((), ())
    assert ok is False and "PROBLEM: no genre is on enough works" in "\n".join(lines)
    # A reader no case wants a kind for: the list alone.
    lines, ok = preflight.genre_list_lines(names, ())
    assert ok is True and len(lines) == 1


def test_taste_lines_show_both_results_in_order() -> None:
    lines, ok = preflight.taste_lines(READER, ["Enemies to Lovers", "Fated Mates"], _PROFILE, _RATED)
    text = "\n".join(lines)

    assert ok is True
    assert "get_user_trope_preferences (switch off): 1. Enemies to Lovers; 2. Fated Mates" in text
    assert "get_reader_profile (switch on): basis ratings, 48 books read, 46 rated" in text
    assert "1. Amateur Sleuth (9 books, 8 liked, 0 rated low)" in text
    assert "genres: Mystery (20)" in text


def test_taste_lines_show_which_entries_the_profile_marks_as_disliked() -> None:
    """The mark is what the Analyst goes by (GH #344), so the free look shows it. A profile
    without marks, as a run recorded before then holds, is shown as it was."""
    before = "\n".join(preflight.taste_lines(READER, ["A"], _PROFILE, _RATED)[0])
    assert "disliked" not in before

    romance = {"books": 24, "liked": 0, "rated_low": 20, "disliked": True}
    profile = {
        **_PROFILE,
        "tropes": [*_PROFILE["tropes"], {"trope": "Fated Mates", **romance}],
        "style": {
            "books_tagged": 30,
            "usual": {},
            "tags": [{"tag": "Single POV", "books": 9, "liked": 8, "rated_low": 0}, {"tag": "Dual POV", **romance}],
        },
    }
    rated = {**_RATED, "genres": [_RATED["genres"][0], {"genre": "Romantasy", **romance}]}
    lines, ok = preflight.taste_lines(READER, ["A"], profile, rated)
    text = "\n".join(lines)
    assert ok is True
    assert "1. Amateur Sleuth (9 books, 8 liked, 0 rated low)" in text
    assert "2. Fated Mates (24 books, 0 liked, 20 rated low, marked as disliked)" in text
    assert "1. Mystery (20 books, 19 liked, 0 rated low)" in text
    assert "2. Romantasy (24 books, 0 liked, 20 rated low, marked as disliked)" in text
    assert "tags Single POV, Dual POV (marked as disliked)" in text


@pytest.mark.parametrize(
    ("old", "profile", "needle"),
    [
        (["A"], {"error": "The reader's profile could not be read."}, "PROBLEM: get_reader_profile returned an error"),
        (["A"], preflight.Failed("OperationalError"), "PROBLEM: get_reader_profile raised OperationalError"),
        (preflight.Failed("ProgrammingError"), _PROFILE, "PROBLEM: get_user_trope_preferences raised ProgrammingError"),
        ([], _PROFILE, "PROBLEM: get_user_trope_preferences returned no trope"),
        (["A"], {**_PROFILE, "tropes": []}, "PROBLEM: get_reader_profile returned no trope"),
    ],
    ids=["error result", "profile raised", "old tool raised", "empty old list", "empty profile list"],
)
def test_taste_lines_flag_a_result_the_comparison_could_not_use(old: object, profile: object, needle: str) -> None:
    lines, ok = preflight.taste_lines(READER, old, profile, _RATED)
    assert ok is False and needle in "\n".join(lines)


# --- the command ------------------------------------------------------------------------------

READER_ID, VARIANT_ID = UUID(int=1), UUID(int=2)
LOCAL = "postgresql://u:p@localhost:5432/eval_base_20261215"


@pytest.fixture()
def wired(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The command with the template, the tools and the shelf replaced; what it asked is recorded."""
    seen: dict[str, Any] = {"tools": [], "shelf": [], "users": {READER: READER_ID, f"{READER}__holdout": VARIANT_ID}}
    seen["profile"] = {READER_ID: _PROFILE, VARIANT_ID: _PROFILE}
    seen["rated"] = {READER_ID: _RATED, VARIANT_ID: _RATED}
    seen["genres"] = ("Mystery", "Romantasy")

    @contextmanager
    def fake_session(url: str) -> Iterator[Any]:
        yield MagicMock()

    def tools(url: str, user_id: UUID) -> tuple[object, object, object]:
        seen["tools"].append((url, user_id))
        return ["Enemies to Lovers"], seen["profile"][user_id], seen["rated"][user_id]

    def shelf(session: Any, user_id: UUID) -> tuple[list[Any], float]:
        seen["shelf"].append(user_id)
        return [_book("Low But Passes", 1, ("Fantasy",), ())], 3.0

    monkeypatch.setattr(cli_db, "admin_url", lambda environ=None: "postgresql://u:p@localhost:5432/postgres")
    monkeypatch.setattr(cli_db, "_template_url", lambda admin, name: LOCAL)
    monkeypatch.setattr(cli_db, "eval_session", fake_session)
    monkeypatch.setattr(
        preflight, "template_user_ids", lambda session, keys: {k: seen["users"][k] for k in keys if k in seen["users"]}
    )
    monkeypatch.setattr(preflight, "taste_tool_results", tools)
    monkeypatch.setattr(preflight, "read_shelf", shelf)
    monkeypatch.setattr(preflight, "approved_trope_names", lambda session: ["Enemies to Lovers"])
    monkeypatch.setattr(preflight, "analyst_genres", lambda session: seen["genres"])
    return seen


def test_preflight_shows_both_tools_for_the_reader_and_the_variant_then_the_shelf(
    wired: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["readers", "preflight", "--reader", READER])

    out = capsys.readouterr().out
    assert code == 0
    assert wired["tools"] == [(LOCAL, READER_ID), (LOCAL, VARIANT_ID)]
    # The shelf is the reader's own, not the variant's: the variant lacks ten of the liked books.
    assert wired["shelf"] == [READER_ID]
    assert out.index(f"{READER}:") < out.index(f"{READER}__holdout:") < out.index("Picks check of")
    assert "get_reader_profile (switch on): basis ratings" in out
    assert out.count("get_reader_profile (genre search on): 1 trope, 2 genres") == 2
    assert out.index("Genres the Analyst may name (2): Mystery, Romantasy") < out.index("Picks check of")
    assert "passes: 'Low But Passes' (rated 1)" in out
    # This reader's check has genre fragments only, so there is no trope fragment to look up.
    assert "trope fragment" not in out
    assert "PROBLEM" not in out


def test_preflight_exits_1_when_the_wanted_kind_is_missing_where_the_analyst_would_look(
    wired: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """The six history cases' reader over a template with no such genre: neither the profile nor the
    Analyst's list holds the kind, so a paid comparison could show nothing."""
    wired["users"] = {WANTS_HISTORY: READER_ID, f"{WANTS_HISTORY}__holdout": VARIANT_ID}

    code = cli.main(["readers", "preflight", "--reader", WANTS_HISTORY])

    out = capsys.readouterr().out
    assert code == 1
    assert out.count("PROBLEM: no genre of the wanted kind (history, biograph, nonfiction) is liked") == 2
    assert "PROBLEM: none of them is of the wanted kind (history, biograph, nonfiction)" in out
    assert "Of the wanted kind: 0 of 0 books liked, 0 of 1 books rated low, 0 of 0 other books" in out

    # Either half alone is enough to refuse: here the profile is right and the list is not.
    liked = {"genre": "History", "books": 21, "liked": 19, "rated_low": 1}
    wired["rated"] = dict.fromkeys((READER_ID, VARIANT_ID), {**_RATED, "genres": [liked]})
    assert cli.main(["readers", "preflight", "--reader", WANTS_HISTORY]) == 1
    out = capsys.readouterr().out
    assert out.count("PROBLEM") == 1 and "PROBLEM: none of them is of the wanted kind" in out

    wired["genres"] = ("History", "Mystery")
    assert cli.main(["readers", "preflight", "--reader", WANTS_HISTORY]) == 0
    assert "PROBLEM" not in capsys.readouterr().out


def test_preflight_exits_1_when_a_profile_did_not_load(
    wired: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    wired["profile"][VARIANT_ID] = {"error": "The reader's profile could not be read."}

    code = cli.main(["readers", "preflight", "--reader", READER])

    out = capsys.readouterr().out
    assert code == 1 and "PROBLEM: get_reader_profile returned an error" in out
    # The rest is still shown: one bad result does not hide the others.
    assert "Picks check of" in out


def test_preflight_names_the_command_when_the_hold_out_variant_is_missing(
    wired: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    del wired["users"][f"{READER}__holdout"]

    code = cli.main(["readers", "preflight", "--reader", READER])

    out = capsys.readouterr().out
    assert code == 1 and wired["tools"] == [(LOCAL, READER_ID)]
    assert f"PROBLEM: {READER}__holdout is not in the template" in out
    assert f"librarian-eval readers holdout --readers {READER}" in out


def test_preflight_refuses_a_reader_the_template_does_not_hold(
    wired: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    wired["users"].clear()

    assert cli.main(["readers", "preflight", "--reader", READER]) == 1

    assert "librarian-eval readers seed" in capsys.readouterr().err and wired["tools"] == []


@pytest.mark.parametrize("reader", ["reader_a", "reader_b", "reader_a__holdout", "no_such_persona"])
def test_preflight_is_for_made_up_readers_only_and_refuses_before_touching_a_database(
    reader: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_database(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a database setting was read")

    monkeypatch.setattr(cli_db, "admin_url", no_database)
    monkeypatch.setattr(cli_db, "_template_url", no_database)

    assert cli.main(["readers", "preflight", "--reader", reader]) == 1

    err = capsys.readouterr().err
    assert "made-up" in err and reader.removesuffix("__holdout") in err


# --- the statements ---------------------------------------------------------------------------


def test_the_two_statements_this_module_adds_compile_for_postgres_and_read_only_what_they_say() -> None:
    from sqlalchemy.dialects import postgresql

    def sql(statement: Any) -> str:
        return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())

    titles = sql(preflight.titles_select([READER_ID]))
    assert titles.startswith("SELECT works.id, works.title FROM works WHERE works.id IN")
    names = sql(preflight.approved_trope_names_select())
    assert names.startswith("SELECT tropes.name FROM tropes WHERE tropes.status =") and names.endswith(
        "ORDER BY tropes.name"
    )
    users = sql(preflight.template_users_select(["eval-template+x@example.invalid"]))
    assert users.startswith("SELECT users.email, users.id FROM users WHERE users.email IN")


def test_the_tools_run_on_sessions_the_server_holds_read_only_and_the_app_gets_its_manager_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentic_librarian.core.user_context import current_user_id
    from agentic_librarian.evals.constants import READ_ONLY_SESSION
    from agentic_librarian.mcp import server

    engines: list[dict[str, Any]] = []

    def fake_engine(url: str, **kwargs: Any) -> Any:
        engines.append({"url": url, **kwargs})
        return MagicMock()

    seen: list[tuple[str, Any, Any]] = []
    before, user_before = server.db_manager, current_user_id.get()
    monkeypatch.setattr(preflight, "create_engine", fake_engine)
    monkeypatch.setattr(preflight, "sessionmaker", lambda bind: MagicMock())
    monkeypatch.setattr(
        server,
        "get_user_trope_preferences",
        lambda: seen.append(("old", server.db_manager, current_user_id.get())) or ["A"],
    )

    def profile() -> dict:
        seen.append(("new", server.db_manager, current_user_id.get()))
        raise RuntimeError("no match for SecretTitle")

    monkeypatch.setattr(server, "get_reader_profile", profile)
    monkeypatch.setattr(
        server,
        "get_reader_profile_with_genres",
        lambda: seen.append(("rated", server.db_manager, current_user_id.get())) or _RATED,
    )

    old, new, rated = preflight.taste_tool_results(LOCAL, READER_ID)

    assert old == ["A"] and rated == _RATED
    # A tool that raises is reported by its class, never its message.
    assert new == preflight.Failed("RuntimeError")
    assert [(name, user) for name, _, user in seen] == [(name, READER_ID) for name in ("old", "new", "rated")]
    # All three ran on the read-only manager, built on the template's URL.
    assert all(manager is not before and manager.engine is not None for _, manager, _ in seen)
    assert [e["url"] for e in engines] == [LOCAL]
    assert engines[0]["connect_args"] == {"options": READ_ONLY_SESSION} and engines[0]["hide_parameters"] is True
    # Afterwards the app's own manager and user context are back.
    assert server.db_manager is before and current_user_id.get() == user_before != READER_ID
