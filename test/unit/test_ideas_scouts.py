"""The finding scouts of the search by ideas (GH #360 slice 3, ADR-131): Hardcover and Open Library asked for books.

The requests are built here and read back from responses recorded on 2026-12-29 (`test/data/finding_scouts/`, public
catalog data only). No test reaches either source: the two seams are replaced.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from agentic_librarian.ideas import scouts
from agentic_librarian.ideas.answer import Idea, ScoutedIdea
from agentic_librarian.ideas.scouts import HARDCOVER, OPEN_LIBRARY, WEB, ScoutBook, ScoutError, Words
from agentic_librarian.ideas.web import WebBook
from agentic_librarian.scouts.errors import SourceSkippedError, SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import HardcoverScout

DATA = Path(__file__).resolve().parents[1] / "data" / "finding_scouts"
TODAY = date(2026, 12, 29)


def _recorded(name: str) -> dict:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def _idea(words: list[str] | None = None, *, kind: str = "dark fantasy", tropes=("Assassins", "Empire", "Revenge")):
    fields = {"reach": "close", "kind": kind, "book_like": "A kind of book.", "why": "They like it.", "tropes": tropes}
    return Idea(**fields) if words is None else ScoutedIdea(**fields, search_words=words)


# --- the words ---------------------------------------------------------------------------------------------------------


def test_the_analysts_words_are_groups_of_alternatives_that_must_all_be_there() -> None:
    words = scouts.words_for(_idea(["fantasy", "assassin / killer", "empire / throne"]), None)

    assert words.origin == "analyst" and words.any_of == ()
    assert words.required == (
        ("fantasy",),
        ("assassin", "assassins", "killer", "killers"),
        ("empire", "empires", "throne", "thrones"),
    )


def test_what_the_model_got_wrong_in_its_words_is_cut_to_what_code_can_use() -> None:
    long = "a very long phrase of many words that no blurb has"
    words = scouts.words_for(_idea(["", "  ", "x", "one / two / three / four / five / six", long, "fifth"]), None)

    assert words.required == (("one", "ones", "two", "twos", "three", "threes", "four", "fours"), ("fifth", "fifths"))
    assert scouts.words_for(_idea(["fantasy", "elves", "dwarves", "orcs"]), None).required == (
        ("fantasy",),
        ("elves",),
        ("dwarves",),
    )


@pytest.mark.parametrize(
    "said",
    ["thief` || genres:=[x", 'heist") OR (subject:*', "con:man && users_count:>0", "a]b[c,d", "élan / naïve"],
)
def test_no_word_can_change_the_request_it_is_put_into(said: str) -> None:
    (group,) = scouts.words_for(_idea([said]), None).required
    allowed = re.compile(r"^[\w' -]+$")

    assert all(allowed.match(word) for word in group), group
    built = scouts.hardcover_filter(scouts.words_for(_idea([said]), None), kind="fantasy", asked_for=())
    assert built.count("`") % 2 == 0 and "users_count:>0" not in built and "genres:=[x" not in built
    asked = scouts.open_library_query(scouts.words_for(_idea([said]), None), kind="fantasy")
    assert asked.count('"') % 2 == 0 and "subject:*" not in asked and "users_count" not in asked


@pytest.mark.parametrize("refusal", ["no romance", "not gory", "without gore / blood", "nothing sad"])
def test_a_refusal_written_as_a_search_word_is_dropped(refusal: str) -> None:
    """It would be a required phrase that no blurb has, and the request would find nothing."""
    words = scouts.words_for(_idea(["fantasy", refusal]), None)

    assert words.required == (("fantasy",),)


@pytest.mark.parametrize(
    ("said", "dropped"),
    [
        ("non-war books", True),
        ("away from war", True),
        ("non-human narrator", False),
        ("non-linear narrative", False),
        ("non-fiction about whales", False),
        ("away from home", True),
        ("runaways from home", False),
    ],
)
def test_a_search_word_is_dropped_only_when_the_phrases_read_it_as_a_refusal(said: str, dropped: bool) -> None:
    """Review of PR #388: the first version dropped every phrase that began with "non-"."""
    from test.unit.test_ideas_phrases import MORE_NAMES

    words = scouts.words_for(_idea(["fantasy", said]), MORE_NAMES)

    assert len(words.required) == (1 if dropped else 2) and words.required[0] == ("fantasy",)


def test_when_only_refusals_were_written_the_fixed_rule_takes_over() -> None:
    words = scouts.words_for(_idea(["no romance", "not gory"]), None)

    assert words.origin == "rules" and words.required == (("dark fantasy", "fantasy"),)


def test_without_words_of_the_analysts_fixed_rules_take_the_kind_and_any_one_of_the_story_elements() -> None:
    words = scouts.words_for(
        _idea(kind="Cosy fantasy novel", tropes=("The Road Trip / Open Road", "Found Family", "X")), None
    )

    assert words.origin == "rules"
    assert words.required == (("cosy fantasy", "fantasy"),)
    assert words.any_of == (("road trip", "road trips", "open road", "open roads"), ("found family",))


def test_an_idea_with_nothing_to_search_by_asks_nobody() -> None:
    assert scouts.words_for(_idea([], kind="book", tropes=("A", "B", "C")), None) is None


# --- Hardcover, for an idea --------------------------------------------------------------------------------------------


def test_the_hardcover_request_holds_the_words_and_the_limits_of_the_trial() -> None:
    text = scouts.hardcover_filter(Words((("fantasy",), ("assassin", "assassins"))), kind="dark fantasy", asked_for=())

    assert "(description:[`fantasy`] || tags:=[`fantasy`,`Fantasy`] || genres:=[`fantasy`,`Fantasy`])" in text
    assert "description:[`assassin`,`assassins`]" in text
    for limit in (
        "compilation:=false",
        "book_category_id:=[1,2]",
        "featured_series_position:!=[2..200]",  # no later volumes
        "users_count:[20..3000]",  # neither unknown books only nor bestsellers only
        "ratings_count:>=10",
        "`Juvenile Fiction`",
    ):
        assert limit in text, limit


def test_a_true_story_leaves_out_novels_and_a_wish_for_comics_lets_them_in() -> None:
    history = scouts.hardcover_filter(Words((("expedition",),)), kind="narrative history", asked_for=())
    comics = scouts.hardcover_filter(Words((("heist",),)), kind="heist story", asked_for=["a graphic novel"])

    assert "`Historical Fiction`" in history and "Fantasy" in history
    assert "Manga" not in comics and "book_category_id:=[1,2,4]" in comics


@pytest.mark.parametrize(
    ("kind", "true_story"),
    [
        ("narrative history", True),
        ("biography", True),
        ("alternate history novel", False),
        ("historical fiction", False),
        ("history-steeped fantasy", False),
        ("non-fiction history", True),
    ],
)
def test_a_novel_about_history_is_not_taken_for_a_true_story(kind: str, true_story: bool) -> None:
    hc = scouts.hardcover_filter(Words((("x",),)), kind=kind, asked_for=())
    ol = scouts.open_library_query(Words((("x",),)), kind=kind)

    assert ("`Historical Fiction`" in hc) is true_story and ("NOT subject:fiction" in ol) is true_story


def test_any_one_of_the_rules_groups_is_enough() -> None:
    text = scouts.hardcover_filter(
        Words((("fantasy",),), (("road trip",), ("found family",)), "rules"), kind="", asked_for=()
    )

    assert "&& ((description:[`road trip`]" in text and ") || (description:[`found family`]" in text


def test_hardcovers_books_are_read_with_their_author_year_and_description() -> None:
    books = scouts.from_hardcover_search(_recorded("hardcover_ideas"))

    assert [book.title for book in books] == ["Assassinorum: Kingmaker", "Wistful Ascending", "Fool's Errand"]
    first = books[0]
    assert (first.author, first.year, first.sources) == ("Robert Rath", 2022, (HARDCOVER,))
    blurb = _recorded("hardcover_ideas")["search"]["results"]["hits"][0]["document"]["description"]
    assert first.pages_say == " ".join(blurb.split())[: scouts.MAX_TEXT_CHARS]
    assert first.said_by == "Hardcover's description says"


def test_a_later_volume_or_a_compilation_that_slips_through_is_left_out_and_so_is_a_book_without_an_author() -> None:
    data = _recorded("hardcover_ideas")
    hits = data["search"]["results"]["hits"]
    hits[0]["document"]["featured_series_position"] = 3
    hits[1]["document"]["compilation"] = True
    hits[2]["document"]["contributions"], hits[2]["document"]["author_names"] = [], []

    assert [book.title for book in scouts.from_hardcover_search(data)] == ["Sword of the Guardian", "Princess of Dorsa"]


def test_a_refused_hardcover_search_is_a_failure_and_not_an_empty_answer() -> None:
    with pytest.raises(ScoutError) as raised:
        scouts.from_hardcover_search({"search": {"results": None}})
    assert raised.value.kind == "failed"
    assert scouts.from_hardcover_search({"search": {"results": {"found": 0, "hits": []}}}) == []


# --- Hardcover, for new releases ----------------------------------------------------------------------------------------


def test_new_releases_are_one_request_by_exact_date_without_later_volumes() -> None:
    sent: list[tuple[str, dict]] = []

    scouts.ask_hardcover_new_releases(
        TODAY, send=lambda query, variables: sent.append((query, variables)) or {"books": []}
    )

    ((query, variables),) = sent
    where = variables["w"]
    assert where["release_date"] == {"_gte": "2026-10-28", "_lte": "2026-12-29"}
    assert where["compilation"] == {"_eq": False} and where["users_count"] == {"_gte": 3}
    assert {"featured_book_series": {"position": {"_lte": 1}}} in where["_or"]
    assert "order_by: {users_count: desc}" in query and variables["n"] == scouts.NEW_RELEASES_LISTED
    assert "lists" not in query and "prompts" not in query  # what Hardcover's terms keep from a public site


def test_new_releases_are_ranked_for_each_idea_by_its_words_in_their_blurb_and_labels() -> None:
    books = _recorded("hardcover_new_releases")["books"]

    fantasy = scouts.rank_new(books, Words((("fantasy",), ("war", "wars"))))
    horror = scouts.rank_new(books, Words((("horror",),)))

    assert fantasy[0].title == "The Wolves of War" and fantasy[0].year == 2026
    assert horror[0].title in {"Milkteeth", "When the Night Comes Knocking"}
    assert len(fantasy) == scouts.FINDS_PER_SOURCE


def test_a_book_that_shows_another_ideas_words_as_well_comes_behind_one_that_is_this_ideas_alone() -> None:
    books = _recorded("hardcover_new_releases")["books"]
    fantasy, war = Words((("fantasy",),)), Words((("war", "wars"),))

    alone = scouts.rank_new(books, fantasy, most=len(books))
    beside_war = scouts.rank_new(books, fantasy, others=[war], most=len(books))

    assert {book.title for book in alone} == {book.title for book in beside_war}
    assert alone[0].title == "The Wolves of War" and beside_war[-1].title == "The Wolves of War"


def test_a_new_release_that_shows_nothing_of_the_ideas_kind_is_not_its_find() -> None:
    """The reviewer's scene: 25 new romances for a science fiction idea. None of them is that idea's find."""
    romances = [
        {
            "title": f"Love {n}",
            "description": "A romance.",
            "release_date": "2026-12-01",
            "contributions": [{"contribution": None, "author": {"name": f"A{n}"}}],
            "genres": [{"tag": "Romance"}],
        }
        for n in range(25)
    ]
    words = scouts.words_for(_idea(["science fiction / sci-fi", "alien"]), None)

    assert scouts.rank_new(romances, words) == []
    merged = scouts.merge({WEB: [_web("Real SF")], HARDCOVER: scouts.rank_new(romances, words)}, recent=True)
    assert [book.title for book in merged] == ["Real SF"]


def _new(title: str, says: str, *genres: str) -> dict:
    return {
        "title": title,
        "description": says,
        "genres": [{"tag": genre} for genre in genres],
        "contributions": [{"author": {"name": "N"}}],
    }


@pytest.mark.parametrize(
    ("kind", "genre"),
    [("literary fiction", "Literary"), ("historical fiction", "Historical"), ("thriller", "Suspense")],
)
def test_a_genre_that_names_the_kind_in_its_own_words_counts(kind: str, genre: str) -> None:
    """The reviewer's probe: a blurb names its kind in other words ("a gripping psychological tale"). The catalog's own
    cleaning of genres (`etl.tag_cleaning.clean_genres`) says which genre is that kind."""
    book = _new("Quiet Hours", "A gripping tale of a family over one summer.", genre)

    assert [found.title for found in scouts.rank_new([book], scouts.words_for(_idea([kind, "summer"]), None))] == [
        "Quiet Hours"
    ]


def test_a_book_whose_blurb_shows_two_of_the_ideas_other_words_counts_without_its_kind() -> None:
    book = _new("The Keeper", "A keeper is found dead in a lonely lighthouse, and the island holds its breath.")
    one_only = _new("The Island", "An island summer of first love.")

    ranked = scouts.rank_new(
        [book, one_only], scouts.words_for(_idea(["mystery", "lighthouse", "island", "dead"]), None)
    )

    assert [found.title for found in ranked] == ["The Keeper"]


def test_romances_still_are_no_finds_for_a_science_fiction_idea_by_any_of_the_rules() -> None:
    romances = [_new(f"Love {n}", "A romance in a small town.", "Romance", "Contemporary") for n in range(5)]

    assert (
        scouts.rank_new(romances, scouts.words_for(_idea(["science fiction / sci-fi", "alien", "starship"]), None))
        == []
    )


def test_a_new_book_without_labels_counts_by_its_blurb_or_title_and_without_either_it_cannot_match() -> None:
    """77 of a month's 100 most-saved books had no genre (the trial of 2026-12-28): their blurb and title are read."""
    books = [
        {"title": "Quiet", "description": None, "genres": [], "contributions": [{"author": {"name": "N"}}]},
        {
            "title": "Stars",
            "description": "A science fiction debut.",
            "genres": [],
            "contributions": [{"author": {"name": "N"}}],
        },
        {"title": "Sci-Fi Nights", "description": None, "genres": [], "contributions": [{"author": {"name": "N"}}]},
    ]

    ranked = scouts.rank_new(books, scouts.words_for(_idea(["science fiction / sci-fi"]), None))

    assert [book.title for book in ranked] == ["Stars", "Sci-Fi Nights"]


# --- Open Library -------------------------------------------------------------------------------------------------------


def test_the_open_library_request_searches_subjects_and_keeps_to_english_and_middling_popularity() -> None:
    query = scouts.open_library_query(Words((("expedition", "expeditions"), ("survival",))), kind="narrative history")

    assert '(subject:"expedition" OR subject:"expeditions") AND (subject:"survival")' in query
    assert "NOT subject:fiction" in query and "language:eng" in query and "readinglog_count:[3 TO 400]" in query


def test_open_librarys_books_are_read_with_their_subjects_as_what_is_known_of_them() -> None:
    books = scouts.from_open_library(_recorded("open_library_ideas"))

    assert [book.title for book in books] == ["In the Heart of the Sea", "Shadow Divers", "The stranger in the woods"]
    assert books[0].author == "Nathaniel Philbrick" and books[0].year == 2000 and books[0].sources == (OPEN_LIBRARY,)
    assert books[0].said_by == "Open Library's subjects are"
    assert (
        "award:" not in books[0].pages_say and "nyt:" not in books[0].pages_say and "Sperm whale" in books[0].pages_say
    )


def test_an_open_library_later_volume_is_left_out() -> None:
    data = _recorded("open_library_ideas")
    data["docs"][0]["series_position"] = ["2"]

    assert scouts.from_open_library(data)[0].title == "Shadow Divers"


# --- asking, and what goes wrong ----------------------------------------------------------------------------------------


def test_without_a_hardcover_key_nothing_is_sent(monkeypatch) -> None:
    monkeypatch.delenv("HARDCOVER_API_KEY", raising=False)  # .env was read when the scouts' module was imported
    sent: list = []
    monkeypatch.setattr(HardcoverScout, "_graphql", lambda *args, **kwargs: sent.append(args) or {})

    with pytest.raises(ScoutError) as raised:
        scouts.ask_hardcover(_idea(["fantasy"]), scouts.words_for(_idea(["fantasy"]), None), asked_for=(), send=None)
    assert raised.value.kind == "not_asked" and sent == []


@pytest.mark.parametrize(
    ("error", "kind"), [(SourceSkippedError("paused"), "not_asked"), (SourceUnavailableError("429"), "failed")]
)
def test_a_source_that_does_not_answer_is_a_problem_of_its_own_kind(error, kind) -> None:
    def refuse(*_args):
        raise error

    with pytest.raises(ScoutError) as raised:
        scouts.ask_open_library(_idea(["fantasy"]), scouts.words_for(_idea(["fantasy"]), None), send=refuse)
    assert raised.value.kind == kind


def test_hardcover_is_asked_no_more_than_its_share_of_the_keys_minute(monkeypatch) -> None:
    """The key is shared with the look-ups and the imports: 60 requests a minute in all."""
    clock = [1000.0]
    monkeypatch.setattr(scouts, "_HARDCOVER_MINUTE", scouts._Minute(scouts.HARDCOVER_PER_MINUTE, lambda: clock[0]))
    sent: list = []
    send = lambda query, variables: sent.append(variables) or _recorded("hardcover_ideas")  # noqa: E731
    words = scouts.words_for(_idea(["fantasy"]), None)

    for _ in range(scouts.HARDCOVER_PER_MINUTE):
        scouts.ask_hardcover(_idea(["fantasy"]), words, asked_for=(), send=send)
    with pytest.raises(ScoutError) as raised:
        scouts.ask_hardcover(_idea(["fantasy"]), words, asked_for=(), send=send)
    clock[0] += 61
    scouts.ask_hardcover(_idea(["fantasy"]), words, asked_for=(), send=send)

    assert raised.value.kind == "not_asked" and len(sent) == scouts.HARDCOVER_PER_MINUTE + 1


# --- three sources, one list ----------------------------------------------------------------------------------------------


def _web(title: str, author: str = "Ann Author", year: int | None = 2020) -> WebBook:
    return WebBook(title=title, author=author, year=year, pages_say=f"The pages on {title}.")


def _scouted(title: str, source: str, author: str = "Ann Author", year: int | None = 2021) -> ScoutBook:
    said = {HARDCOVER: "Hardcover's description says", OPEN_LIBRARY: "Open Library's subjects are"}[source]
    return ScoutBook(title, author, year, f"{source} on {title}", (source,), said)


def test_a_book_named_by_two_sources_is_one_book_and_comes_first() -> None:
    merged = scouts.merge(
        {
            WEB: [_web("Alpha"), _web("Both Book: A Novel")],
            HARDCOVER: [_scouted("Beta", HARDCOVER), _scouted("Both Book", HARDCOVER, year=2019)],
            OPEN_LIBRARY: [_scouted("Gamma", OPEN_LIBRARY)],
        },
        recent=False,
    )

    assert [book.title for book in merged] == ["Both Book", "Alpha", "Beta", "Gamma"]
    both = merged[0]
    # A book source's record over a model's: the title and the year are Hardcover's, and so is the blurb.
    assert (both.sources, both.year, both.said_by) == ((WEB, HARDCOVER), 2019, "Hardcover's description says")


def test_otherwise_the_sources_take_turns_the_web_first_and_hardcover_first_for_new_releases() -> None:
    found = {
        WEB: [_web("W1"), _web("W2")],
        HARDCOVER: [_scouted("H1", HARDCOVER), _scouted("H2", HARDCOVER)],
        OPEN_LIBRARY: [_scouted("O1", OPEN_LIBRARY)],
    }

    assert [book.title for book in scouts.merge(found, recent=False)] == ["W1", "H1", "O1", "W2", "H2"]
    assert [book.title for book in scouts.merge(found, recent=True)] == ["H1", "W1", "O1", "H2", "W2"]


def test_a_web_book_alone_keeps_the_webs_words_and_at_most_three_of_each_source_are_taken() -> None:
    merged = scouts.merge({WEB: [_web(f"W{n}") for n in range(5)]}, recent=False)

    assert [book.title for book in merged] == ["W0", "W1", "W2"]
    assert merged[0].said_by == "The web's pages say" and merged[0].pages_say == "The pages on W0."
    assert scouts.told_from(merged[0]) == ["the web"] and scouts.told_from(_web("X")) == ["the web"]
    assert scouts.said_by(_web("X")) == "The web's pages say"


# --- Open Library's process-wide pause ----------------------------------------------------------------------------------


def _open_library_answers(monkeypatch, error: Exception | None = None, seconds: float = 0.0):
    from agentic_librarian.scouts import open_library
    from agentic_librarian.scouts.metadata_scout import APIScout

    clock = [100.0]
    gate = open_library._Gate(min_interval=0.0, clock=lambda: clock[0], sleep=lambda _s: None)
    monkeypatch.setattr(open_library, "_GATE", gate)

    def send(self, method, url, **kwargs):
        clock[0] += seconds
        if error is not None:
            raise error
        return SimpleNamespace(status_code=200, json=lambda: _recorded("open_library_ideas"))

    monkeypatch.setattr(APIScout, "_send", send)
    return gate


@pytest.mark.parametrize(("error", "seconds"), [(requests.ReadTimeout("slow"), 5.0), (None, 6.5)])
def test_a_slow_finding_request_does_not_pause_open_library_for_the_imports(monkeypatch, error, seconds) -> None:
    """A search's three subject queries share the process-wide pace with the imports; their slowness pauses nobody."""
    gate = _open_library_answers(monkeypatch, error, seconds)
    words = scouts.words_for(_idea(["fantasy"]), None)

    if error is None:
        assert scouts.ask_open_library(_idea(["fantasy"]), words)
    else:
        with pytest.raises(ScoutError):
            scouts.ask_open_library(_idea(["fantasy"]), words)

    assert gate._paused_until == 0.0


def test_a_read_timeout_wrapped_by_the_retries_does_not_pause_it_either(monkeypatch) -> None:
    """With no read retry, requests raises a read timeout as a ConnectionError around urllib3's MaxRetryError."""
    from urllib3.exceptions import MaxRetryError, ReadTimeoutError

    wrapped = requests.ConnectionError(
        MaxRetryError(None, "/search.json", ReadTimeoutError(None, "/search.json", "slow"))
    )
    gate = _open_library_answers(monkeypatch, wrapped, 5.0)

    with pytest.raises(ScoutError):
        scouts.ask_open_library(_idea(["fantasy"]), scouts.words_for(_idea(["fantasy"]), None))

    assert gate._paused_until == 0.0


def test_a_refusal_of_open_library_still_pauses_it_for_everyone(monkeypatch) -> None:
    gate = _open_library_answers(monkeypatch, requests.ConnectionError("refused"))

    with pytest.raises(ScoutError):
        scouts.ask_open_library(_idea(["fantasy"]), scouts.words_for(_idea(["fantasy"]), None))

    assert gate._paused_until > 0


def test_the_imports_own_slow_requests_still_pause_it(monkeypatch) -> None:
    from agentic_librarian.scouts.open_library import OpenLibraryScout

    gate = _open_library_answers(monkeypatch, requests.ReadTimeout("slow"), 5.0)

    assert OpenLibraryScout().search("Endurance", "Alfred Lansing") == {}
    assert gate._paused_until > 0
