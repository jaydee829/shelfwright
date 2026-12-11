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
def test_strip_descriptor(title, stripped):
    assert rg.strip_descriptor(title) == stripped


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


# --- direct candidates ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "subtitle", "names", "expected"),
    [
        pytest.param("Dune", None, [AUTHOR], True, id="direct"),
        pytest.param("Dune", "A Novel", [AUTHOR], True, id="direct_after_descriptor"),
        pytest.param("Dune", None, [], True, id="no_author_listed"),
        pytest.param("Dune", None, ["Somebody Else"], False, id="other_author"),
        pytest.param("Dune", "House Atreides", [AUTHOR], False, id="subtitle_only"),
        pytest.param("Dune Messiah", None, [AUTHOR], False, id="other_title"),
    ],
)
def test_is_direct_candidate(title, subtitle, names, expected):
    assert rg.is_direct_candidate(title, subtitle, names, asked="Dune", author=AUTHOR) is expected
