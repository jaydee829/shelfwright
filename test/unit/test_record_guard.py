"""GH #145 / ADR-075: is a catalog source's record the book that was asked for?

The rule alone (`scouts/record_guard.py`). What selection feeds it, and what the merge does
with its answer, are in test_isbn_writer_guard.py."""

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
            _record("The Hobbit: There and Back Again", direct_candidate=True),
            "The Hobbit",
            "subtitle match: the source had a direct",
            id="direct_candidate_existed",
        ),
        pytest.param(
            _record("The Hobbit: There and Back Again", direct_candidate=None),
            "The Hobbit",
            "subtitle match: the source had a direct",
            id="source_does_not_say",
        ),
        # An alternative title beginning with "or" is the same work (eval 2026-12-29): taken
        # whatever the source's other results were.
        pytest.param(
            _record("The Hobbit, or There and Back Again", direct_candidate=True),
            "The Hobbit",
            ACCEPT,
            id="or_alternative_with_a_direct_candidate",
        ),
        pytest.param(
            _record("The Hobbit, or There and Back Again", direct_candidate=None),
            "The Hobbit",
            ACCEPT,
            id="or_alternative_source_does_not_say",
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


# --- titles are bounded before a label pattern runs (PR #317 review) ----------------------------


@pytest.mark.parametrize(
    "title",
    ["Dune (" + " " * 480 + "a #1)", "Dune:" + " " * 480 + "a novel x", "Dune	" * 90 + ": A Novel"],
)
def test_a_long_run_of_whitespace_in_a_title_is_cheap(title):
    """`strip_labels` ran its patterns on the title as written: 480 spaces took about four
    seconds a call, and the scouts call it for every candidate and every Open Library edition
    (the same class PR #306 fixed in the catalog lookup). Whitespace is collapsed first."""
    import time

    rg.title_tier("Dune", "Dune")  # the first call imports modules; not what is timed here
    started = time.perf_counter()
    rg.strip_labels(title)
    rg.strip_labels(title, series_label=True)
    rg.title_tier(title, "Dune")
    rg.title_tier("Dune", title)
    rg.is_derivative(title, "Dune")
    assert time.perf_counter() - started < 0.5


def test_collapsing_whitespace_does_not_change_what_strip_labels_answers():
    """A label is still found across a run of spaces, and a title with no label comes back as
    it was written (callers compare the answer with the title to learn whether it had one)."""
    spaced = "Babel" + " " * 40 + ":   A" + " " * 40 + "Novel"
    assert rg.strip_labels(spaced) == "Babel"
    unlabelled = "The  Final   Empire"
    assert rg.strip_labels(unlabelled) is unlabelled
    assert rg.strip_labels("Babel: A Novel") == "Babel"
    assert rg.strip_labels("Cinder: Book One of the Lunar Chronicles", series_label=True) == "Cinder"


def test_a_title_longer_than_any_real_title_gets_no_label_handling():
    long_title = "Lie " * 200 + ": A Novel"
    assert rg.strip_labels(long_title) is long_title


# --- the same author written with other spacing or punctuation (GH #300, ADR-105) -------------------
#
# The guard compared authors by their words only, so "CG Drews" (one word, "cg") was not
# "C.G. Drews" (two words, "c" and "g"), and a source's record of the right book was refused
# for its author. Persist already has a reviewed rule for exactly these spellings, the one
# it credits a book to an existing author row by (`persist.same_author_spelling`, GH #285 /
# PR #306; narrower than the catalog lookup's author fold, which takes "Jo Walton" as "J. O.
# Walton"). The guard now asks it too. Its positive and its negative cases are pinned here
# as guard cases.

SAME_AUTHOR_OTHER_SPELLING = [
    ("C.G. Drews", "CG Drews"),
    ("C. G. Drews", "CG Drews"),
    ("JRR Tolkien", "J.R.R. Tolkien"),
    ("NK Jemisin", "N.K. Jemisin"),
    ("TL Greylock", "T. L. Greylock"),
    ("LJ Andrews", "L.J. Andrews"),
    ("Le Guin", "LeGuin"),
    ("Ursula K. Le Guin", "Ursula K. LeGuin"),
    ("Cormac McCarthy", "Cormac Mc Carthy"),
]
NOT_THE_SAME_AUTHOR = [
    ("Jo Walton", "J. O. Walton"),
    ("Ali Smith", "A. Li Smith"),
    ("Al Ewing", "A.L. Ewing"),
    ("Homer", "H. Omer"),
    ("HOMER", "H. Omer"),
    ("JO WALTON", "J. O. Walton"),
    ("Ab Cole", "A Bcole"),
    ("CG DREWS", "C.G. Drews"),  # all capitals shows no initials: the spelling rule's own residual
    ("Nora Roberts", "James Kerr"),
    ("Dan Brown", "Dan Browne"),  # one letter more is another name
    # An accent AND another spacing. The words rule sets the accent aside but needs the same
    # words; the spelling rule joins the words but never drops an accent. Neither takes both.
    ("Zoë Mc Carthy", "Zoe McCarthy"),
]
# What the spelling rule equates beyond initials (independent review of PR #320): each of
# these was refused by the words rule alone. Known and listed in ADR-105; pinned so a change
# to `same_author_spelling` shows here what it does to every lookup.
ALSO_THE_SAME_AUTHOR_NOW = [
    ("De La Cruz", "Delacruz"),
    ("St John", "Stjohn"),
    ("Mary Ann Shaffer", "Maryann Shaffer"),
    ("Li Na", "Lina"),
    ("村上 春樹", "村上春樹"),
    ("Zoë Mc Carthy", "Zoë McCarthy"),
    # A word in capitals, in a name that also has lower case, is read as initials.
    ("JO Walton", "J. O. Walton"),
    ("ED Smith", "E. D. Smith"),
    ("AL Ewing", "A.L. Ewing"),
]
ACCEPTED_BEFORE_AND_STILL = [
    ("Dennis Taylor", "Dennis E. Taylor"),
    ("R.F. Kuang", "R. F Kuang"),
    ("J. R. R. Tolkien", "J.R.R. Tolkien"),
    ("Tolkien, J.R.R.", "J.R.R. Tolkien"),
    ("Renée Ahdieh", "Renee Ahdieh"),
    ("brandon sanderson", "Brandon Sanderson"),
    ("King", "Stephen King"),
]


def _by(name: str) -> dict:
    return {"title": "Legacy", "contributors": [{"name": name, "role": "Author"}]}


@pytest.mark.parametrize(("asked", "listed"), SAME_AUTHOR_OTHER_SPELLING + ALSO_THE_SAME_AUTHOR_NOW)
def test_an_author_written_with_other_initials_or_spacing_is_listed(asked, listed):
    for one, other in ((asked, listed), (listed, asked)):
        assert rg.author_listed(one, [other]) is True
        assert rg.judge_record(_by(other), title="Legacy", author=one) is None


@pytest.mark.parametrize(("asked", "listed"), NOT_THE_SAME_AUTHOR)
def test_persists_spelling_rules_negative_cases_are_still_other_authors_to_the_guard(asked, listed):
    for one, other in ((asked, listed), (listed, asked)):
        assert rg.author_listed(one, [other]) is False
        assert rg.judge_record(_by(other), title="Legacy", author=one) == (
            "author: the title matches but none of the record's contributors is the author"
        )


@pytest.mark.parametrize(("asked", "listed"), ACCEPTED_BEFORE_AND_STILL)
def test_what_the_guard_accepted_by_its_words_it_still_accepts(asked, listed):
    assert rg.author_listed(asked, [listed]) is True


def test_nothing_to_compare_is_still_no_answer_and_one_listed_name_is_enough():
    assert rg.author_listed("", ["CG Drews"]) is None
    assert rg.author_listed("C.G. Drews", []) is None
    assert rg.author_listed("C.G. Drews", [None, 7, ""]) is None
    assert rg.author_listed("C.G. Drews", ["An Illustrator", None, "CG Drews"]) is True
    assert rg.author_listed("C.G. Drews", ["An Illustrator", "A Translator"]) is False


def test_a_hit_by_the_author_in_another_spelling_is_ranked_as_the_authors():
    """Selection uses the same comparison: the author's own record must not rank below a
    record that lists nobody, or beside one by somebody else."""
    theirs = rg.candidate_rank("Legacy", None, ["CG Drews"], asked="Legacy", author="C.G. Drews")
    nobody = rg.candidate_rank("Legacy", None, [], asked="Legacy", author="C.G. Drews")
    another = rg.candidate_rank("Legacy", None, ["Nora Roberts"], asked="Legacy", author="C.G. Drews")
    assert theirs > nobody > another
    assert rg.is_direct_candidate(theirs)


def test_the_same_title_is_still_required_whatever_the_author_rule_says():
    """The author rule decides nothing alone: a record by the author in the other spelling
    is accepted only as the book asked for."""
    theirs = {"title": "Don't Let the Forest In", "contributors": [{"name": "C.G. Drews", "role": "Author"}]}
    assert rg.judge_record(theirs, title="Hazelthorn", author="CG Drews") == "title: it is another book's"


@pytest.mark.parametrize(
    ("asked", "listed", "refusal"),
    [
        ("CG Drews", "C.G. Drews", None),
        ("C.G. Drews", "CG Drews", None),
        ("Jo Walton", "J. O. Walton", "author: the title matches but none of the record's contributors is the author"),
    ],
)
def test_a_subtitle_match_takes_the_author_in_another_spelling(asked, listed, refusal):
    """The subtitle tier is where the author is REQUIRED (the title alone is not enough), so
    it is where the widened rule decides most. (These pass since the guard change itself;
    the reviewer's probe showed the first two refused before it.)"""
    record = {
        "title": "Legacy",
        "subtitle": "The Long Night",
        "direct_candidate": False,
        "series_names": [],
        "contributors": [{"name": listed, "role": "Author"}],
    }
    assert rg.judge_record(record, title="Legacy", author=asked) == refusal


# --- a record titled "<its series>: <the title asked for>" (GH #230) ---------------------------

ORRIS = "Orris and Timble: The Beginning"
ORRIS_SERIES = ["Orris and Timble"]


@pytest.mark.parametrize(
    ("record", "asked", "refusal"),
    [
        pytest.param(
            _record(ORRIS, authors=(AUTHOR, "Carmen Mok"), series_names=ORRIS_SERIES, series_position=1),
            "The Beginning",
            ACCEPT,
            id="seen_live_hardcover_names_the_series_in_front",
        ),
        pytest.param(
            _record("Mistborn: The Final Empire", series_names=["Mistborn", "The Cosmere"]),
            "The Final Empire",
            ACCEPT,
            id="the_series_in_front_of_a_later_title_too",
        ),
        pytest.param(
            _record(ORRIS),
            "The Beginning",
            "title: it is another book's",
            id="google_books_gives_no_series_so_still_refused",
        ),
        pytest.param(
            _record(ORRIS, series_names=["Something Else"]),
            "The Beginning",
            "title: it is another book's",
            id="the_name_in_front_is_not_its_series",
        ),
        pytest.param(
            _record(ORRIS, series_names=ORRIS_SERIES, direct_candidate=True),
            "The Beginning",
            "subtitle match: the source had a direct title match",
            id="a_direct_match_among_the_results_wins",
        ),
        pytest.param(
            _record(ORRIS, authors=("K. A. Applegate",), series_names=ORRIS_SERIES),
            "The Beginning",
            "author:",
            id="another_authors_record",
        ),
        pytest.param(
            _record(ORRIS, authors=(), series_names=ORRIS_SERIES),
            "The Beginning",
            "subtitle match: the record lists no author to confirm it",
            id="nobody_listed",
        ),
        pytest.param(
            _record("Saga 2: The Beginning", series_names=["Saga 2"]),
            "The Beginning",
            "subtitle match: the two titles hold different numbers",
            id="numbers_differ",
        ),
        pytest.param(
            _record("The Beginning: Orris and Timble", series_names=ORRIS_SERIES),
            "Orris and Timble",
            "title: it is another book's",
            id="a_lead_that_is_not_a_series_of_the_record",
        ),
    ],
)
def test_a_record_that_puts_its_series_name_in_front_of_the_title_asked_for(record, asked, refusal):
    found = rg.judge_record(record, title=asked, author=AUTHOR)
    assert (found is None) if refusal is ACCEPT else (found or "").startswith(refusal)


def test_a_series_prefixed_hit_ranks_above_a_hit_whose_title_is_another_books():
    """Selection ranks the shape the guard accepts above what it would refuse; with no series
    data (Google Books, Open Library) the rank is what it was."""
    prefixed = rg.candidate_rank(ORRIS, None, [AUTHOR], asked="The Beginning", author=AUTHOR, series_names=ORRIS_SERIES)
    other = rg.candidate_rank("Orris and Timble: The Sequel", None, [AUTHOR], asked="The Beginning", author=AUTHOR)
    no_series = rg.candidate_rank(ORRIS, None, [AUTHOR], asked="The Beginning", author=AUTHOR)

    assert prefixed[2] == rg.SUBTITLE and prefixed > other
    assert no_series == other
    assert rg.title_tier(ORRIS, "The Beginning") == (rg.NO_MATCH, None)  # the title rule alone is unchanged


# --- a decade in a marketing subtitle is not a volume number (eval 2026-12-29) ------------------
#
# Only on the record-longer side, and only when the record's subtitle reads as a kind-of-book phrase
# ("A ... Mystery"). A decade anywhere else is a number like any other: "Fashion: The 1920s" is a
# volume of a subject series. The rows are an independent review's of PR #389.

CORNISH = "Murder on the Cornish Cliffs"
DIFFERENT_NUMBERS = "subtitle match: the two titles hold different numbers"


@pytest.mark.parametrize(
    ("record", "asked", "refusal"),
    [
        # Seen live (Google Books gives the subtitle apart): refused for "different numbers".
        pytest.param(
            _record(CORNISH, subtitle="A Completely Unputdownable 1920s Cozy Murder Mystery"),
            CORNISH,
            None,
            id="decade_in_a_marketing_subtitle",
        ),
        pytest.param(
            _record(CORNISH + ": An Utterly Gripping 1950s Historical Romance"),
            CORNISH,
            None,
            id="decade_in_a_marketing_subtitle_romance",
        ),
        # A decade as the subject or the volume of a series: refused, as on main.
        pytest.param(_record("Fashion: The 1920s"), "Fashion", DIFFERENT_NUMBERS, id="fashion_the_1920s"),
        pytest.param(_record("Rolling Stone: The 1970s"), "Rolling Stone", DIFFERENT_NUMBERS, id="rolling_stone"),
        pytest.param(
            _record("Rolling Stone: The 1970s and 1980s"), "Rolling Stone", DIFFERENT_NUMBERS, id="two_decades"
        ),
        pytest.param(_record("The 1980s: Annual"), "The 1980s", None, id="the_same_decade_in_both"),
        pytest.param(_record("Doctor Who: The 1960s"), "Doctor Who", DIFFERENT_NUMBERS, id="doctor_who"),
        pytest.param(_record("Words: 1000s of Them"), "Words", DIFFERENT_NUMBERS, id="thousands"),
        pytest.param(_record("Music: The 2000s"), "Music", DIFFERENT_NUMBERS, id="music_2000s"),
        pytest.param(_record("Music: The 2010s"), "Music", DIFFERENT_NUMBERS, id="music_2010s"),
        pytest.param(
            _record("Fashion: The 1920s, Volume Two"), "Fashion", DIFFERENT_NUMBERS, id="decade_and_a_number_word"
        ),
        pytest.param(
            _record("Fashion: Volume Two of the 1920s"), "Fashion", DIFFERENT_NUMBERS, id="number_word_then_decade"
        ),
        pytest.param(_record("Fashion: The １９２０s"), "Fashion", DIFFERENT_NUMBERS, id="full_width"),
        pytest.param(_record("Fashion: The 1920S"), "Fashion", DIFFERENT_NUMBERS, id="capital_s"),
        pytest.param(_record("Fashion: The 1920s-1930s"), "Fashion", DIFFERENT_NUMBERS, id="a_range"),
        pytest.param(_record("Fashion: 1920s to 1950s"), "Fashion", DIFFERENT_NUMBERS, id="a_range_in_words"),
        pytest.param(
            _record("Saga: The 1920s Volume 2"), "Saga", DIFFERENT_NUMBERS, id="a_decade_beside_a_volume_number"
        ),
        pytest.param(
            _record(CORNISH + ": A Gripping 1920s Murder Mystery, Volume 2"),
            CORNISH,
            DIFFERENT_NUMBERS,
            id="a_marketing_decade_beside_a_volume_number",
        ),
        pytest.param(
            _record(CORNISH + ": A Gripping 1920s and 1930s Murder Mystery"),
            CORNISH,
            DIFFERENT_NUMBERS,
            id="two_decades_in_a_phrase",
        ),
        pytest.param(
            _record("Cars of the 1950s: A Gripping Unputdownable Cozy 1960s Mystery"),
            "Cars of the 1950s",
            DIFFERENT_NUMBERS,
            id="the_asked_title_holds_a_number",
        ),
        # The other direction: the title asked for is the longer one. Never exempt.
        pytest.param(
            _record("Fashion", series_names=["Fashion Through the Decades"]),
            "Fashion: The 1920s",
            DIFFERENT_NUMBERS,
            id="asked_longer_with_a_series_named_otherwise",
        ),
        pytest.param(
            _record("Fashion", series_names=[]), "Fashion: The 1920s", DIFFERENT_NUMBERS, id="asked_longer_no_series"
        ),
        pytest.param(
            _record(CORNISH, series_names=[]),
            CORNISH + ": An Utterly Gripping 1950s Historical Romance Novel Story",
            DIFFERENT_NUMBERS,
            id="asked_longer_marketing_phrase",
        ),
        # A number that is not a decade still says another book.
        pytest.param(_record("1984: Volume 2"), "1984", DIFFERENT_NUMBERS, id="a_volume_of_a_title_that_is_a_year"),
        pytest.param(_record("Catch-22: Volume 2"), "Catch-22", DIFFERENT_NUMBERS, id="catch_22"),
        pytest.param(_record("Best Stories: 2024"), "Best Stories", DIFFERENT_NUMBERS, id="an_annual_edition"),
        pytest.param(
            _record("Code Name Verity: A World War 2 Novel of Spies"),
            "Code Name Verity",
            DIFFERENT_NUMBERS,
            id="world_war_2",
        ),
        pytest.param(_record("2001: A Space Odyssey"), "2001", None, id="the_same_number_in_both"),
    ],
)
def test_a_decade_counts_unless_it_is_in_a_marketing_subtitle(record, asked, refusal):
    assert rg.judge_record(record, title=asked, author=AUTHOR) == refusal
