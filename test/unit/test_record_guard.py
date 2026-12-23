"""GH #145 / ADR-075: is a catalog source's record the book that was asked for?

The rule alone (`scouts/record_guard.py`). What selection feeds it, and what the merge does
with its answer, are in test_isbn_writer_guard.py."""

import json
from pathlib import Path

import pytest

from agentic_librarian.scouts import record_guard as rg

AUTHOR = "Ann Author"
_UNSET = object()


def _record(
    title,
    *,
    subtitle=None,
    authors=(AUTHOR,),
    direct_candidate=False,
    series_names=_UNSET,
    series_position=None,
) -> dict:
    """A record as a catalog scout returns it. `direct_candidate=None` leaves the key out, as
    does leaving `series_names` unset (a source with no series data)."""
    record = {
        "title": title,
        "subtitle": subtitle,
        "contributors": [{"name": name, "role": "Author"} for name in authors],
        "series_position": series_position,
    }
    if direct_candidate is not None:
        record["direct_candidate"] = direct_candidate
    if series_names is not _UNSET:
        record["series_names"] = series_names
    return record


# --- descriptor subtitles -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "stripped"),
    [
        pytest.param("Project Hail Mary: A Novel", "Project Hail Mary", id="a_novel"),
        pytest.param("Educated: A Memoir", "Educated", id="a_memoir"),
        pytest.param("The Silent Patient: A Thriller", "The Silent Patient", id="a_thriller"),
        pytest.param("Edgedancer: A Novella", "Edgedancer", id="a_novella"),
        pytest.param("Exhalation: Stories", "Exhalation", id="stories"),
        pytest.param("Dungeon Crawler Carl: A LitRPG/Gamelit Adventure", "Dungeon Crawler Carl", id="litrpg_adventure"),
        pytest.param("Beware of Chicken 2: A Xianxia Cultivation Novel", "Beware of Chicken 2", id="three_words"),
        pytest.param("The Thursday Murder Club: A Mystery", "The Thursday Murder Club", id="a_mystery"),
        pytest.param(
            "Legends & Lattes: A Novel of High Fantasy", "Legends & Lattes: A Novel of High Fantasy", id="tail"
        ),
        pytest.param("PROJECT HAIL MARY : a novel ", "PROJECT HAIL MARY", id="case_and_spacing"),
        pytest.param("Mistborn: The Final Empire", "Mistborn: The Final Empire", id="a_real_subtitle"),
        pytest.param("Dune: House Atreides", "Dune: House Atreides", id="a_volume_title"),
        pytest.param("Mistborn: A Secret History", "Mistborn: A Secret History", id="kind_not_listed"),
        pytest.param(
            "Babel: An Arcane History of the Oxford Translators",
            "Babel: An Arcane History of the Oxford Translators",
            id="long",
        ),
        pytest.param("A Novel", "A Novel", id="no_colon"),
        pytest.param(": A Novel", ": A Novel", id="nothing_but_the_descriptor"),
        pytest.param("The Never Ending Story", "The Never Ending Story", id="kind_word_in_the_title"),
    ],
)
def test_strip_labels_kinds_of_book(title, stripped):
    assert rg.strip_labels(title) == stripped


# --- title tiers ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record_title", "asked", "expected"),
    [
        pytest.param(
            "Dungeon Crawler Carl: A LitRPG/Gamelit Adventure", "Dungeon Crawler Carl", (rg.DIRECT, None), id="dcc"
        ),
        pytest.param("Project Hail Mary: A Novel", "Project Hail Mary", (rg.DIRECT, None), id="phm_record_has_it"),
        pytest.param("Project Hail Mary", "Project Hail Mary: A Novel", (rg.DIRECT, None), id="phm_asked_has_it"),
        pytest.param(
            "Beware of Chicken 2: A Xianxia Cultivation Novel", "Beware of Chicken 2", (rg.DIRECT, None), id="boc2"
        ),
        pytest.param("Cinder", "Cinder (The Lunar Chronicles, #1)", (rg.DIRECT, None), id="cinder_asked_bracket"),
        pytest.param("Cinder (The Lunar Chronicles, #1)", "Cinder", (rg.DIRECT, None), id="cinder_record_bracket"),
        pytest.param("ENDER’S SHADOW", "Ender's Shadow", (rg.DIRECT, None), id="case_and_apostrophe"),
        pytest.param("The Hobbit, or There and Back Again", "The Hobbit", (rg.SUBTITLE, "record"), id="hobbit"),
        pytest.param("The Hobbit", "The Hobbit, or There and Back Again", (rg.SUBTITLE, "asked"), id="hobbit_reversed"),
        pytest.param("Dune: House Atreides", "Dune", (rg.SUBTITLE, "record"), id="dune_record_longer"),
        pytest.param("Dune", "Dune: House Atreides", (rg.SUBTITLE, "asked"), id="dune_asked_longer"),
        pytest.param("Babel: Or the Necessity of Violence", "Babel", (rg.SUBTITLE, "record"), id="babel"),
        pytest.param("Beware of Chicken", "Beware of Chicken 2", (rg.NO_MATCH, None), id="boc_opener_for_sequel"),
        pytest.param(
            "Beware of Chicken: A Xianxia Cultivation Novel",
            "Beware of Chicken 2",
            (rg.NO_MATCH, None),
            id="boc_opener_descriptor",
        ),
        pytest.param("Cinder", "Cress", (rg.NO_MATCH, None), id="cress_cinder"),
        pytest.param("Ender's Game", "Ender's Shadow", (rg.NO_MATCH, None), id="same_series_other_book"),
        pytest.param("Of Dawn and Darkness", "Of Darkness and Dawn", (rg.NO_MATCH, None), id="mirrored"),
        pytest.param(
            "Mistborn: The Well of Ascension", "Mistborn: The Final Empire", (rg.NO_MATCH, None), id="two_volumes"
        ),
        pytest.param("Orlando Furioso", "Orlando", (rg.NO_MATCH, None), id="or_inside_a_word"),
        pytest.param(None, "Cress", (rg.NO_MATCH, None), id="no_record_title"),
    ],
)
def test_title_tier(record_title, asked, expected):
    assert rg.title_tier(record_title, asked) == expected


# --- the verdict ----------------------------------------------------------------------------

ACCEPT = None


@pytest.mark.parametrize(
    ("record", "asked", "refusal"),
    [
        # Direct matches: accepted whatever the source says about its other results.
        pytest.param(
            _record("Dungeon Crawler Carl: A LitRPG/Gamelit Adventure"), "Dungeon Crawler Carl", ACCEPT, id="dcc"
        ),
        pytest.param(_record("Project Hail Mary: A Novel"), "Project Hail Mary", ACCEPT, id="phm"),
        pytest.param(_record("Project Hail Mary"), "Project Hail Mary: A Novel", ACCEPT, id="phm_reversed"),
        pytest.param(
            _record("Project Hail Mary", subtitle="A Novel"), "Project Hail Mary", ACCEPT, id="phm_subtitle_apart"
        ),
        pytest.param(
            _record("Beware of Chicken 2: A Xianxia Cultivation Novel"), "Beware of Chicken 2", ACCEPT, id="boc2"
        ),
        pytest.param(_record("Cinder"), "Cinder (The Lunar Chronicles, #1)", ACCEPT, id="cinder"),
        pytest.param(
            _record("Babel", subtitle="An Arcane History"), "Babel: An Arcane History", ACCEPT, id="subtitle_completes"
        ),
        pytest.param(
            _record("Cinder", direct_candidate=None, authors=()), "Cinder", ACCEPT, id="direct_needs_no_extras"
        ),
        pytest.param(_record("Relentless", authors=("Ann B. Author",)), "Relentless", ACCEPT, id="middle_initial"),
        pytest.param(
            _record("Relentless", authors=("Somebody Else", "Ánn Author")), "Relentless", ACCEPT, id="co_author_accent"
        ),
        # Another book.
        pytest.param(_record("Beware of Chicken"), "Beware of Chicken 2", "title:", id="boc_opener_for_sequel"),
        pytest.param(_record("Cinder"), "Cress", "title:", id="cress_cinder"),
        pytest.param(_record("Of Dawn and Darkness"), "Of Darkness and Dawn", "title:", id="mirrored"),
        pytest.param(_record(None), "Cress", "title:", id="no_title"),
        pytest.param(_record("  "), "Cress", "title:", id="blank_title"),
        pytest.param(
            _record("Relentless", authors=("Somebody Else",)), "Relentless", "author:", id="same_title_other_author"
        ),
        # Subtitle matches: accepted with no direct candidate, an agreeing author, and no series signal against.
        pytest.param(_record("The Hobbit, or There and Back Again"), "The Hobbit", ACCEPT, id="hobbit"),
        pytest.param(
            _record("Babel", subtitle="Or the Necessity of Violence"), "Babel", ACCEPT, id="babel_google_shape"
        ),
        pytest.param(
            _record("Babel", series_names=[]), "Babel: An Arcane History", ACCEPT, id="asked_longer_standalone_record"
        ),
        pytest.param(
            _record("Mistborn: The Final Empire", series_names=["Mistborn"], series_position=1),
            "Mistborn",
            ACCEPT,
            id="record_longer_series_opener",
        ),
        pytest.param(
            _record("The Hobbit, or There and Back Again", direct_candidate=True),
            "The Hobbit",
            "subtitle match: the source had a direct",
            id="direct_candidate_existed",
        ),
        pytest.param(
            _record("The Hobbit, or There and Back Again", direct_candidate=None),
            "The Hobbit",
            "subtitle match: the source had a direct",
            id="source_does_not_say",
        ),
        pytest.param(
            _record("The Hobbit, or There and Back Again", authors=()),
            "The Hobbit",
            "subtitle match: the record lists no author",
            id="no_author_evidence",
        ),
        pytest.param(
            _record("The Hobbit, or There and Back Again", authors=("Somebody Else",)),
            "The Hobbit",
            "author:",
            id="other_author",
        ),
        pytest.param(
            _record("Saga", series_names=[]),
            "Saga: Volume 2",
            "subtitle match: the two titles hold different numbers",
            id="number_asked",
        ),
        pytest.param(
            _record("Saga: Volume 2"),
            "Saga",
            "subtitle match: the two titles hold different numbers",
            id="number_record",
        ),
        # The Dune pair, when the source's only candidate is the wrong one of the two.
        pytest.param(
            _record("Dune", series_names=["Dune"], series_position=1),
            "Dune: House Atreides",
            "subtitle match: the record names its series",
            id="dune_opener_for_the_volume_hardcover",
        ),
        pytest.param(
            _record("Dune"),
            "Dune: House Atreides",
            "subtitle match: the title asked for is the longer one and the source gives no series",
            id="dune_opener_for_the_volume_no_series_data",
        ),
        pytest.param(
            _record("Dune: House Atreides", authors=("Brian Herbert", "Kevin J. Anderson")),
            "Dune",
            "author:",
            id="dune_volume_for_the_opener_real_authors",
        ),
        pytest.param(
            _record("Mistborn: The Well of Ascension", series_names=["Mistborn"], series_position=2),
            "Mistborn",
            "subtitle match: the record is a later volume",
            id="later_volume_for_the_series_name",
        ),
    ],
)
def test_judge_record(record, asked, refusal):
    verdict = rg.judge_record(record, title=asked, author=AUTHOR)

    if refusal is ACCEPT:
        assert verdict is None
    else:
        assert verdict is not None and verdict.startswith(refusal)
    assert rg.record_agrees(record, title=asked, author=AUTHOR) is (refusal is ACCEPT)


def test_known_residual_a_later_volume_passes_when_the_source_has_no_series_data():
    """Written down, not wanted: asked for a title that is also a series name, a source with
    no series data (Google Books) whose only candidate is a later volume by the same author."""
    record = _record("Mistborn: The Well of Ascension")

    assert rg.judge_record(record, title="Mistborn", author=AUTHOR) is None


# --- what the live responses taught (test/data/scout_live) ----------------------------------


@pytest.mark.parametrize(
    ("title", "stripped"),
    [
        pytest.param("Babel Collector's Edition", "Babel", id="collectors_edition"),
        pytest.param("Dungeon Crawler Carl: Deluxe Edition", "Dungeon Crawler Carl", id="deluxe_edition"),
        pytest.param(
            "Harry Potter and the Philosopher's Stone - Ravenclaw Edition",
            "Harry Potter and the Philosopher's Stone",
            id="house_edition",
        ),
        pytest.param("Project Hail Mary: A Novel: Special Edition", "Project Hail Mary", id="edition_then_kind"),
        pytest.param("The Final Edition", "The Final Edition", id="edition_is_the_title"),
        pytest.param(
            "Cinder: Book One of the Lunar Chronicles", "Cinder: Book One of the Lunar Chronicles", id="series"
        ),
    ],
)
def test_strip_labels_editions(title, stripped):
    assert rg.strip_labels(title) == stripped


@pytest.mark.parametrize(
    ("title", "stripped"),
    [
        pytest.param("Cinder: Book One of the Lunar Chronicles", "Cinder", id="book_one_of"),
        pytest.param("The Well of Ascension: Book Two of Mistborn", "The Well of Ascension", id="book_two_of"),
        pytest.param(
            "The Dungeon Anarchist's Cookbook: Dungeon Crawler Carl, Book 3",
            "The Dungeon Anarchist's Cookbook",
            id="series_book_n",
        ),
        pytest.param("The Book of Three", "The Book of Three", id="book_in_the_title"),
    ],
)
def test_a_records_series_label_is_dropped(title, stripped):
    assert rg.strip_labels(title, series_label=True) == stripped


def test_a_series_label_in_the_title_asked_for_says_which_volume():
    """Dropped from the record only: asked "Dungeon Crawler Carl: Book 2" is not book 1."""
    record = _record("Dungeon Crawler Carl", series_names=["Dungeon Crawler Carl"], series_position=1)

    refusal = rg.judge_record(record, title="Dungeon Crawler Carl: Book 2", author=AUTHOR)

    assert refusal is not None and refusal.startswith("subtitle match: the two titles hold different numbers")


@pytest.mark.parametrize(
    ("title", "query"),
    [
        pytest.param("Cinder (The Lunar Chronicles, #1)", "Cinder", id="goodreads_series"),
        pytest.param("The Hunger Games (The Hunger Games, #1)", "The Hunger Games", id="goodreads_same_name"),
        pytest.param("Project Hail Mary: A Novel", "Project Hail Mary", id="kind"),
        pytest.param("We Are Legion (We Are Bob) (Bobiverse, #1)", "We Are Legion", id="two_brackets"),
        pytest.param("Babel: An Arcane History", "Babel: An Arcane History", id="real_subtitle_kept"),
        pytest.param("(Untitled)", "(Untitled)", id="only_a_bracket"),
        pytest.param("Piranesi", "Piranesi", id="plain"),
    ],
)
def test_search_title(title, query):
    assert rg.search_title(title) == query


@pytest.mark.parametrize(
    ("record_title", "asked", "compilation", "expected"),
    [
        # Every title here is one a live search returned for the book asked for.
        pytest.param(
            "Harry Potter and the Sorcerer's Stone: Spark Notes",
            "Harry Potter and the Sorcerer's Stone",
            False,
            True,
            id="spark_notes",
        ),
        pytest.param(
            "Harry Potter and the Sorcerer's Stone by J.K Rowling -- Summary & More!",
            "Harry Potter and the Sorcerer's Stone",
            False,
            True,
            id="summary",
        ),
        pytest.param(
            "The Writer's Study Guide: Harry Potter and the Sorcerer's Stone",
            "Harry Potter and the Sorcerer's Stone",
            False,
            True,
            id="study_guide",
        ),
        pytest.param(
            "Harry Potter and the Sorcerer’s Stone Ultimate Trivia Test",
            "Harry Potter and the Sorcerer's Stone",
            False,
            True,
            id="trivia",
        ),
        pytest.param("Cinder: Chapters 1-5", "Cinder", False, True, id="chapters"),
        pytest.param(
            "The Lunar Chronicles Boxed Set: Cinder, Scarlet, Cress, Fairest, Winter",
            "Cinder",
            False,
            True,
            id="boxed_set",
        ),
        pytest.param(
            "Dungeon Crawler Carl: 3 Books Collection Set", "Dungeon Crawler Carl", True, True, id="collection_set"
        ),
        pytest.param(
            "Harry Potter Books 1-7 Special Edition Boxed Set",
            "Harry Potter and the Sorcerer's Stone",
            False,
            True,
            id="books_1_7",
        ),
        pytest.param("The Hobbit: A Graphic Novel", "The Hobbit", False, True, id="graphic_novel"),
        pytest.param("The Hobbit: An Unexpected Journey - Visual Companion", "The Hobbit", False, True, id="companion"),
        pytest.param(
            "SUMMARY AND ANALYSIS OF PROJECT HAIL MARY BY ANDY WEIR",
            "Project Hail Mary",
            False,
            True,
            id="summary_and_analysis",
        ),
        pytest.param("Some Bundle", "Dune", True, True, id="source_says_compilation"),
        pytest.param("Cinder", "Cinder", False, False, id="the_book"),
        pytest.param("Cinder Collector's Edition", "Cinder", False, False, id="an_edition_is_the_book"),
        pytest.param("Project Hail Mary (Movie Tie-In)", "Project Hail Mary", False, False, id="tie_in_is_the_book"),
        pytest.param("The Hobbit Companion", "The Hobbit Companion", False, False, id="asked_for_the_companion"),
        pytest.param(
            "Saga: Book One Graphic Novel", "Saga Graphic Novel", False, False, id="asked_for_the_graphic_novel"
        ),
        pytest.param(
            "The Lunar Chronicles Boxed Set", "The Lunar Chronicles Boxed Set", True, False, id="asked_for_the_set"
        ),
        pytest.param(None, "Cinder", False, False, id="no_title"),
    ],
)
def test_is_derivative(record_title, asked, compilation, expected):
    assert rg.is_derivative(record_title, asked, compilation=compilation) is expected


BABEL_HARDCOVER = "Babel, or The Necessity of Violence: An Arcane History of the Oxford Translators' Revolution"
BABEL_GOOGLE = "Babel: Or the Necessity of Violence: an Arcane History of the Oxford Translators' Revolution"


@pytest.mark.parametrize(
    ("record_title", "asked", "expected"),
    [
        pytest.param(BABEL_HARDCOVER, "Babel: An Arcane History", (rg.SUBTITLE, None), id="babel_hardcover"),
        pytest.param(BABEL_GOOGLE, "Babel: An Arcane History", (rg.SUBTITLE, None), id="babel_google"),
        pytest.param("Babel: An Arcane History", BABEL_HARDCOVER, (rg.SUBTITLE, None), id="babel_reversed"),
        pytest.param(BABEL_HARDCOVER, "Babel", (rg.SUBTITLE, "record"), id="babel_short_title_asked"),
        pytest.param(
            "Mistborn: The Well of Ascension", "Mistborn: The Final Empire", (rg.NO_MATCH, None), id="two_volumes"
        ),
        pytest.param("Dune: House Harkonnen", "Dune: House Atreides", (rg.NO_MATCH, None), id="two_houses"),
        pytest.param(
            "Dune: The Machine Crusade", "Dune: The Machine", (rg.SUBTITLE, None), id="subtitle_prefix_of_the_other"
        ),
        pytest.param("Cinder: Book One of the Lunar Chronicles", "Cinder", (rg.DIRECT, None), id="record_series_label"),
        pytest.param(
            "Cinder Collector's Edition: Book One of the Lunar Chronicles",
            "Cinder",
            (rg.DIRECT, None),
            id="edition_and_series",
        ),
        pytest.param(
            "Project Hail Mary (Movie Tie-In): A Novel", "Project Hail Mary", (rg.DIRECT, None), id="tie_in_and_kind"
        ),
    ],
)
def test_title_tier_shapes_seen_live(record_title, asked, expected):
    assert rg.title_tier(record_title, asked) == expected


@pytest.mark.parametrize(
    ("record", "asked", "refusal"),
    [
        pytest.param(
            _record(BABEL_HARDCOVER, series_names=[]), "Babel: An Arcane History", ACCEPT, id="babel_both_subtitled"
        ),
        pytest.param(
            _record(BABEL_HARDCOVER, direct_candidate=True),
            "Babel: An Arcane History",
            "subtitle match: the source had a direct",
            id="babel_but_direct_candidate",
        ),
        pytest.param(
            _record(BABEL_HARDCOVER, authors=()),
            "Babel: An Arcane History",
            "subtitle match: the record lists no author",
            id="babel_no_author",
        ),
        pytest.param(
            _record("Harry Potter and the Sorcerer's Stone: Spark Notes", authors=("SparkNotes", AUTHOR)),
            "Harry Potter and the Sorcerer's Stone",
            "derivative:",
            id="spark_notes_listing_the_author",
        ),
        pytest.param(_record("Cinder", subtitle="Chapters 1-5"), "Cinder", "derivative:", id="excerpt"),
        pytest.param(_record("The Hobbit: A Graphic Novel"), "The Hobbit", "derivative:", id="graphic_novel"),
        pytest.param(
            {**_record("Dungeon Crawler Carl"), "compilation": True},
            "Dungeon Crawler Carl",
            "derivative:",
            id="compilation_flag",
        ),
        pytest.param(
            {
                **_record("Harry Potter and the Philosopher's Stone"),
                "alternative_titles": ["Harry Potter à l'école des sorciers", "Harry Potter and the Sorcerer's Stone"],
            },
            "Harry Potter and the Sorcerer's Stone",
            ACCEPT,
            id="alternative_title",
        ),
        pytest.param(
            {
                **_record("Harry Potter and the Philosopher's Stone", authors=("Somebody Else",)),
                "alternative_titles": ["Harry Potter and the Sorcerer's Stone"],
            },
            "Harry Potter and the Sorcerer's Stone",
            "author:",
            id="alternative_title_other_author",
        ),
        pytest.param(
            {
                **_record("Harry Potter and the Philosopher's Stone"),
                "alternative_titles": ["Harry Potter and the Sorcerer's Stone: The Illustrated Edition Extra"],
            },
            "Harry Potter and the Sorcerer's Stone",
            "title:",
            id="alternative_title_must_match_in_full",
        ),
        pytest.param(
            _record("The Gate of the Feral Gods", series_names=["Dungeon Crawler Carl"], series_position=4.0),
            "Dungeon Crawler Carl Book 4",
            ACCEPT,
            id="series_position",
        ),
        pytest.param(
            _record("The Dungeon Anarchist's Cookbook", series_names=["Dungeon Crawler Carl"], series_position=3.0),
            "Dungeon Crawler Carl Book 4",
            "title:",
            id="series_position_differs",
        ),
        pytest.param(
            _record("The Gate of the Feral Gods", series_names=["Another Series"], series_position=4.0),
            "Dungeon Crawler Carl Book 4",
            "title:",
            id="series_name_differs",
        ),
        pytest.param(
            _record("The Gate of the Feral Gods", series_position=4.0),
            "Dungeon Crawler Carl Book 4",
            "title:",
            id="no_series_data",
        ),
    ],
)
def test_judge_record_shapes_seen_live(record, asked, refusal):
    verdict = rg.judge_record(record, title=asked, author=AUTHOR)

    assert (verdict is None) if refusal is ACCEPT else (verdict or "").startswith(refusal)


# --- ranking search results -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        pytest.param(
            {"title": "Cinder", "names": [AUTHOR]},
            {"title": "Cinder", "names": ["Somebody Else"]},
            id="author_over_other_author",
        ),
        pytest.param(
            {"title": "Cinder", "subtitle": "Book One of the Lunar Chronicles", "names": [AUTHOR]},
            {"title": "Cinder", "names": ["Perfection Learning Corporation"]},
            id="the_authors_labelled_record_over_another_authors_plain_one",
        ),
        pytest.param(
            {"title": "Cinder", "names": [AUTHOR]},
            {"title": "Cinder: Chapters 1-5", "names": [AUTHOR]},
            id="book_over_excerpt",
        ),
        pytest.param(
            {"title": "Something Else", "names": ["Somebody Else"]},
            {"title": "Cinder Study Guide", "names": [AUTHOR]},
            id="derivative_last",
        ),
        pytest.param(
            {"title": "Dune", "names": [AUTHOR]},
            {"title": "Dune: House Atreides", "names": [AUTHOR]},
            id="direct_over_subtitle",
        ),
        pytest.param(
            {"title": "Cinder", "names": [AUTHOR]}, {"title": "Cinder", "names": []}, id="listed_author_over_none"
        ),
        pytest.param(
            {"title": "Project Hail Mary", "names": [AUTHOR]},
            {"title": "Project Hail Mary (Movie Tie-In)", "subtitle": "A Novel", "names": [AUTHOR]},
            id="plain_title_over_tie_in",
        ),
        pytest.param(
            {"title": "Harry Potter and the Sorcerer's Stone", "names": [AUTHOR]},
            {
                "title": "Harry Potter and the Philosopher's Stone",
                "names": [AUTHOR],
                "alternative_titles": ["Harry Potter and the Sorcerer's Stone"],
            },
            id="own_title_over_alternative_title",
        ),
    ],
)
def test_candidate_rank_orders(better, worse):
    asked = worse.get("alternative_titles", [None])[0] or better["title"].split(":")[0]

    def rank(candidate: dict) -> tuple:
        return rg.candidate_rank(
            candidate["title"],
            candidate.get("subtitle"),
            candidate["names"],
            asked=asked,
            author=AUTHOR,
            alternative_titles=candidate.get("alternative_titles"),
        )

    assert rank(better) > rank(worse)


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        pytest.param({"title": "Dune", "names": [AUTHOR]}, True, id="direct"),
        pytest.param({"title": "Dune", "subtitle": "A Novel", "names": [AUTHOR]}, True, id="direct_after_label"),
        pytest.param({"title": "Dune", "names": []}, True, id="no_author_listed"),
        pytest.param({"title": "Dune", "names": ["Somebody Else"]}, False, id="other_author"),
        pytest.param({"title": "Dune", "subtitle": "House Atreides", "names": [AUTHOR]}, False, id="subtitle_only"),
        pytest.param({"title": "Dune Messiah", "names": [AUTHOR]}, False, id="other_title"),
        pytest.param(
            {"title": "Dune: Spark Notes", "names": [AUTHOR], "alternative_titles": ["Dune"]},
            False,
            id="derivative_alias",
        ),
        pytest.param(
            {"title": "Duna", "names": [AUTHOR], "alternative_titles": ["Dune"]}, True, id="alternative_title"
        ),
    ],
)
def test_is_direct_candidate(candidate, expected):
    rank = rg.candidate_rank(
        candidate["title"],
        candidate.get("subtitle"),
        candidate["names"],
        asked="Dune",
        author=AUTHOR,
        alternative_titles=candidate.get("alternative_titles"),
    )

    assert rg.is_direct_candidate(rank) is expected


# --- editions -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("format_text", "reading_format", "expected"),
    [
        pytest.param("ebook", None, rg.EBOOK, id="ebook"),
        pytest.param("Kindle Edition", "Read", rg.EBOOK, id="kindle_filed_as_read"),
        pytest.param("Audiobook", "Read", rg.AUDIO, id="audiobook_filed_as_read"),
        pytest.param("Audible Audio", "Listened", rg.AUDIO, id="audible"),
        pytest.param("Audio CD", "Listened", rg.AUDIO, id="audio_cd"),
        pytest.param("OverDrive Listen audiobook", "Listened", rg.AUDIO, id="overdrive"),
        pytest.param("Paperback", "Read", rg.PRINT, id="paperback"),
        pytest.param("Hardcover", None, rg.PRINT, id="hardcover"),
        pytest.param("Mass Market Paperback", None, rg.PRINT, id="mass_market"),
        pytest.param(None, "Ebook", rg.EBOOK, id="only_reading_format_ebook"),
        pytest.param("", "Listened", rg.AUDIO, id="only_reading_format_audio"),
        pytest.param(None, "Read", rg.PRINT, id="only_reading_format_print"),
        pytest.param("Web Novel", "Read", None, id="web_novel"),
        pytest.param(None, None, None, id="nothing"),
        pytest.param("Accordion", None, None, id="cd_inside_a_word_is_not_audio"),
    ],
)
def test_medium(format_text, reading_format, expected):
    assert rg.medium(format_text, reading_format) == expected


# --- the other titles a record gives the book (GH #285) -----------------------------------------


def _titled(title, alternative_titles, **extra) -> dict:
    return {**_record(title, **extra), "alternative_titles": alternative_titles}


def test_a_records_own_title_and_its_alternative_titles_are_the_books_other_titles():
    """A book published as "The Lantern Tide" in one country and "Midnight Ferry" in another:
    asked for under either, the accepted record names the other."""
    record = _titled("The Lantern Tide", ["Midnight Ferry", "La marea del farol"])

    assert rg.other_titles(record, "Midnight Ferry") == ["The Lantern Tide", "La marea del farol"]
    assert rg.other_titles(record, "The Lantern Tide") == ["Midnight Ferry", "La marea del farol"]


def test_a_title_that_says_nothing_new_is_left_out():
    record = _titled("The Lantern Tide", ["the lantern tide", "Lantern Tide", "Midnight Ferry", "MIDNIGHT FERRY!"])

    assert rg.other_titles(record, "The Lantern Tide") == ["Midnight Ferry"]


@pytest.mark.parametrize(
    "alias",
    [
        # Seen live on Hardcover's record of a first volume: the series, a set, an excerpt.
        "The Low Tide Chronicles",
        "The Lantern Tide Books 1-3 Boxed Set",
        "The Lantern Tide: Chapters 1-5",
        "The Lantern Tide: A Graphic Novel",
        # Words that name no book.
        "Book 1",
        "Volume Two",
        "A Novel",
        "Unabridged",
        "#1",
        "???",
        "",
        "   ",
        None,
        7,
        "x" * 501,
    ],
)
def test_an_alternative_title_that_does_not_name_this_one_book_is_not_another_title(alias):
    record = _titled(
        "The Lantern Tide", [alias, "Midnight Ferry"], series_names=["The Low Tide Chronicles"], series_position=1.0
    )

    assert rg.other_titles(record, "The Lantern Tide") == ["Midnight Ferry"]


@pytest.mark.parametrize("alias", ["Eleven", "The Ferryman's Tale", "Tides"])
def test_a_short_title_that_only_looks_generic_is_kept(alias):
    assert rg.other_titles(_titled("The Lantern Tide", [alias]), "The Lantern Tide") == [alias]


@pytest.mark.parametrize(
    "alias",
    [
        # PR #306 review: a word that says series, volume, kind or edition, and that the
        # record's own title does not hold, marks another thing than this book.
        "The Low Tide Saga",
        "The Lantern Tide, Part One",
        "Book of Tides",
        "Seven Novels",
        "The Lantern Tide (Unabridged)",
        "The Lantern Tide [Spanish Edition]",
        "A maré da lanterna (Low Tide, Livro 2)",
        "The Lantern Tide ; Moonless Harbour ; The Ninth Wave",
    ],
)
def test_an_alias_that_names_a_series_a_part_an_edition_or_another_volume_is_left_out(alias):
    record = _titled("The Lantern Tide", [alias, "Midnight Ferry"], series_names=["Low Tide"], series_position=1.0)

    assert rg.other_titles(record, "The Lantern Tide") == ["Midnight Ferry"]


def test_a_word_the_records_own_title_holds_does_not_rule_an_alias_out():
    record = _titled("The Graveyard Book", ["The Churchyard Book", "Das Graveyard-Buch"])

    assert rg.other_titles(record, "The Graveyard Book") == ["The Churchyard Book", "Das Graveyard-Buch"]


def test_a_later_volumes_alias_that_is_its_series_name_never_points_at_the_first_book():
    """Hardcover lists a series under its volumes' alternative titles. A request for volume two
    must not be answered with a stored book titled like the series."""
    record = _titled("Moonless Harbour", ["Low Tide"], series_names=["Low Tide"], series_position=2.0)

    assert rg.other_titles(record, "Moonless Harbour") == []


def test_a_records_own_title_counts_even_when_the_series_is_named_after_it():
    """Asked for under the other title, the record's own title is the book's title, whatever
    the series is called."""
    record = _titled("Low Tide", ["Midnight Ferry", "Low Tide"], series_names=["Low Tide"], series_position=1.0)

    assert rg.other_titles(record, "Midnight Ferry") == ["Low Tide"]


def test_a_subtitle_given_apart_is_part_of_the_records_own_title():
    """PR #306 review: this test pinned the bare `title` field as another title, on a record
    the guard would have refused. The record's own title is its full title, and the record
    must be one the guard accepts for the title asked for (here through an alias)."""
    record = _titled("The Lantern Tide", ["Midnight Ferry"], subtitle="An Account of the Drowned Coast")
    assert rg.judge_record(record, title="Midnight Ferry", author=AUTHOR) is None

    assert rg.other_titles(record, "Midnight Ferry") == ["The Lantern Tide: An Account of the Drowned Coast"]


def test_the_bare_title_field_of_a_record_with_a_subtitle_is_never_offered():
    """PR #306 review (a): "Mistborn" is not another title of "Mistborn: Secret History"."""
    record = _titled("Mistborn", [], subtitle="Secret History")
    assert rg.judge_record(record, title="Mistborn: Secret History", author=AUTHOR) is None

    assert rg.other_titles(record, "Mistborn: Secret History") == []


def test_a_record_the_guard_would_refuse_lends_nothing():
    record = _titled("The Lantern Tide", [], subtitle="An Account of the Drowned Coast")
    assert rg.judge_record(record, title="Midnight Ferry", author=AUTHOR) is not None

    assert rg.other_titles(record, "Midnight Ferry") == []


@pytest.mark.parametrize(
    "labelled", ["The Lantern Tide: A Novel", "The Lantern Tide: Book One of the Low Tide Chronicles"]
)
def test_the_same_title_under_a_kind_or_series_label_is_nothing_new(labelled):
    record = _titled("The Lantern Tide", [labelled, "Midnight Ferry", "Midnight Ferry: A Novel"], subtitle="A Novel")

    assert rg.other_titles(record, "The Lantern Tide") == ["Midnight Ferry"]


def test_a_title_asked_for_with_its_goodreads_label_gets_no_bare_copy_of_itself():
    """An import asks with "Title (Series, #1)" and the record is titled "Title": the lookup
    already treats the two as one title."""
    record = _titled("The Lantern Tide", ["The Lantern Tide", "Midnight Ferry (Low Tide, #1)", "Midnight Ferry"])

    # The labelled alias holds a number the record's own title does not: left out; the bare one stays.
    assert rg.other_titles(record, "The Lantern Tide (Low Tide, #1)") == ["Midnight Ferry"]


def test_other_titles_are_capped_and_tolerate_a_record_without_any():
    many = _titled("The Lantern Tide", [f"Invented {'x' * (n + 1)}" for n in range(60)])

    assert len(rg.other_titles(many, "The Lantern Tide")) == rg.MAX_OTHER_TITLES
    assert rg.other_titles({"title": "The Lantern Tide"}, "The Lantern Tide") == []
    assert rg.other_titles({"title": None, "alternative_titles": "Midnight Ferry"}, "The Lantern Tide") == []


# --- the recorded Hardcover hits, through the guard and `other_titles` (PR #306 review) ----------
#
# What the live source really lists under "alternative titles": translations, the series, boxed
# sets, excerpts, half-volumes, another volume's title. The outputs are pinned in full.


def _recorded_hit(name: str, hit: int) -> tuple[dict, str]:
    """A recorded search hit as the Hardcover scout hands it to the guard, and the author asked for."""
    fixture = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "scout_live" / f"{name}.json").read_text("utf-8")
    )
    document = fixture["hardcover_responses"][0]["data"]["search"]["results"]["hits"][hit]["document"]
    record = {
        "title": document.get("title"),
        "contributors": [{"name": name, "role": "Author"} for name in document.get("author_names") or []],
        "series_names": document.get("series_names"),
        "series_position": document.get("featured_series_position"),
        "alternative_titles": document.get("alternative_titles"),
        "compilation": document.get("compilation"),
        "direct_candidate": False,
    }
    return record, fixture["asked"]["author"]


RECORDED_OTHER_TITLES = [
    pytest.param(
        "cinder_the_lunar_chronicles_1",
        0,
        "Cinder (The Lunar Chronicles, #1)",
        ["Золушка", "Σίντερ", "Sindė", "Wie Monde so silbern", "Сіндер", "Синдер"],
        id="cinder_the_lunar_chronicles_1_hit_0",
    ),
    pytest.param(
        "harry_potter_and_the_sorcerer_s_stone",
        0,
        "Harry Potter and the Sorcerer's Stone",
        [
            "Harry Potter and the Philosopher's Stone",
            "Harry Potter e a Pedra Filosofal",
            "Harry Potter en de Steen der Wijzen",
            "Harry Potter und der Stein der Weisen",
            "Harry Potter och de vises sten",
            "Harri Potter a Maen Yr Athronydd",
            "Harry Potter Y La Piedra Filosofal",
            "Haris Poteris ir Išminties Akmuo",
            "Harry Potter i Kamen Mudraca",
            "Harry Potter i Kamień Filozoficzny",
            "ཧ་རུའེ་ཕོད་ཐར་དང་ཚེ་རྡོ།",
            "Harrius Potter et Philosophi Lapis",
            "Ο Χάρι Πότερ και η φιλοσοφική λίθος",
            "Harry Potter à l'école des sorciers",
            "Harry Potter og De Vises Sten",
            "Harry Potter i la pedra filosofal",
        ],
        id="harry_potter_and_the_sorcerer_s_stone_hit_0",
    ),
    pytest.param(
        "the_hobbit",
        0,
        "The Hobbit",
        [
            "哈比人",
            "The Annotated Hobbit",
            "Hobbit, czyli tam i z powrotem",
            "Bilbo : en hobbits äventyr",
            "The Hobbit Or, There and Back Again",
            "Хоббит, или Туда и обратно",
            "El Hobbit",
            "Le Hobbit",
            "Hobbitten eller Ud og hjem igen",
            "Hobbiten",
            "Der Hobbit",
            "El Hobbit. La Desolacion de Smaug",
            "Hobitas",
            "Bilbo le Hobbit ou Histoire d'un aller et retour",
            "Lo Hobbit",
            "ホビットの冒険 上",
            "Hobitti, eli, Sinne ja takaisin",
            "Der Hobbit: Oder Hin und zurück",
            "Hobbit, The",
            "Хоббит",
        ],
        id="the_hobbit_hit_0",
    ),
    pytest.param("the_hobbit", 5, "The Hobbit", [], id="the_hobbit_hit_5"),
    pytest.param(
        "babel_an_arcane_history",
        0,
        "Babel: An Arcane History",
        [
            "Babel eller nødvendigheden af vold",
            "Babel - Uma História Arcana",
            "Babel, czyli o konieczności przemocy",
            "Babel — Edição Ilustrada",
            "Babel : mystinen kertomus",
            "Вавилон. Сокрытая история",
            "Babil: Oxford Çevirmenler Devriminin Gizemli Hikayesi",
            "Babel. Una storia arcana",
            "Babel: Ou a necessidade de violência",
            "بابل: لا مفر من العنف",
            "巴別塔",
            "Babel: Una historia arcana",
            "Вавилон. Прихована історія",
            "Вавилон: Тайна история",
            "Βαβέλ: Μια απόκρυφη ιστορία",
            "Bábel, \u200bavagy az erőszak szükségszerűsége",
            "Babylon neboli Nutnost násilí: Skryté dějiny revoluce oxfordských překladatelů",
            "Babel: Akadémia jazykov a mágie",
        ],
        id="babel_an_arcane_history_hit_0",
    ),
    pytest.param(
        "dungeon_crawler_carl",
        2,
        "The Dungeon Anarchist's Cookbook",
        [
            "Поваренная книга анархиста Подземелья",
            "El libro de cocina del anarquista de la mazmorra",
            "Le livre de recettes de l'anarchiste",
            "Il ricettario dell'anarchico. Dungeon Crawler Carl",
            "Carl y el recetario del anarquista",
            "Il ricettario dell'anarchico",
            "Carlova anarchistická kuchařka",
            "Carl \u200banarchista szakácskönyve",
        ],
        id="dungeon_crawler_carl_hit_2",
    ),
    pytest.param(
        "dungeon_crawler_carl_book_4",
        0,
        "Dungeon Crawler Carl Book 4",
        [
            "The Gate of the Feral Gods",
            "Il varco degli dei selvaggi",
            "Врата Диких Богов",
            "El portal de los dioses ferales",
            "Le Portail des Dieux Infernaux",
            "Carlovo bombastické evangelium",
        ],
        id="dungeon_crawler_carl_book_4_hit_0",
    ),
]


@pytest.mark.parametrize(("name", "hit", "asked", "expected"), RECORDED_OTHER_TITLES)
def test_the_other_titles_of_a_recorded_hit(name, hit, asked, expected):
    record, author = _recorded_hit(name, hit)
    assert rg.judge_record(record, title=asked, author=author) is None

    assert rg.other_titles(record, asked) == expected


@pytest.mark.parametrize(
    ("name", "hit", "asked"),
    [
        # Accepted by the guard through an alias, each for another thing than the book.
        ("cinder_the_lunar_chronicles_1", 0, "The Lunar Chronicles"),
        ("cinder_the_lunar_chronicles_1", 0, "Cinder: Chapters 1-5"),
        ("the_hobbit", 5, "The Hobbit"),
        ("the_hobbit", 5, "The Hobbit: An Unexpected Journey - The Movie Storybook"),
    ],
)
def test_a_recorded_hit_accepted_for_its_series_an_excerpt_or_its_parent_lends_no_title(name, hit, asked):
    record, author = _recorded_hit(name, hit)
    assert rg.judge_record(record, title=asked, author=author) is None

    assert rg.other_titles(record, asked) == []


def test_no_recorded_hit_lends_a_series_a_set_a_part_or_another_volume():
    """Across every recorded fixture and every hit the guard accepts for the fixture's own
    request: nothing offered is the record's series, a derivative, a list of titles, a title
    with other numbers than the record's own, or a subtitle relative of the title asked for."""
    from agentic_librarian.pitches.title_match import fold_title

    offered = 0
    for path in sorted((Path(__file__).resolve().parents[1] / "data" / "scout_live").glob("*.json")):
        fixture = json.loads(path.read_text("utf-8"))
        asked = fixture["asked"]["title"]
        hits = fixture["hardcover_responses"][0]["data"]["search"]["results"]["hits"]
        for hit in range(len(hits)):
            record, author = _recorded_hit(path.stem, hit)
            if rg.judge_record(record, title=asked, author=author) is not None:
                continue
            own = rg.record_title(record["title"], None)
            for title in rg.other_titles(record, asked):
                offered += 1
                assert fold_title(title) not in {fold_title(s) for s in record["series_names"] or []}, title
                assert not rg.is_derivative(title, asked), title
                assert ";" not in title, title
                assert rg.title_tier(title, asked)[0] != rg.SUBTITLE, title
                assert title == own or rg._numbers(title) == rg._numbers(own), title
    assert offered > 50  # the fixtures do exercise it
