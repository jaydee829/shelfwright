"""GH #300: the pure readers of series text: the matching key (R3), the title label's entries,
positions, Hardcover's links and Open Library's three shapes.

The names and numbers are those the sources returned on 2026-12-24 (Hardcover's book and series
records, Open Library's search, work and edition records) or come from the design's tables."""

from __future__ import annotations

from decimal import Decimal

import pytest

from agentic_librarian.pitches.title_match import series_label_entries, without_series_label
from agentic_librarian.series import names
from agentic_librarian.series.names import HARDCOVER, TITLE_LABEL, SeriesClaim, SeriesLink

# --- the key (R3) -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("The Empyrean", "empyrean"),
        ("Empyrean", "empyrean"),
        ("The Bloodsworn Saga", "bloodsworn"),
        ("Bloodsworn Saga", "bloodsworn"),
        ("Cradle", "cradle"),
        ("Cradle Series", "cradle"),
        ("The First Law", "first law"),
        ("First Law World", "first law world"),
        ("Rivers of London", "rivers of london"),
        ("Peter Grant", "peter grant"),
        ("Discworld", "discworld"),
        ("Discworld - Ankh-Morpork City Watch", "discworld ankh morpork city watch"),
        ("The Mistborn Saga", "mistborn"),
        ("The Mistborn Saga: The Original Trilogy", "mistborn saga the original"),
        ("Enderverse:  Publication Order", "enderverse publication order"),
        ("Empíreo", "empireo"),
        ("Wars & Roses Trilogy", "wars and roses"),
    ],
)
def test_series_key_folds_a_name_and_drops_one_trailing_kind_word(name, key):
    assert names.series_key(name) == key


@pytest.mark.parametrize("name", ["Saga", "The Saga", "Series", "Books"])
def test_a_name_that_is_only_a_kind_word_keeps_it(name):
    """The trailing word is dropped only if something is left: the comic "Saga" is a series."""
    assert names.series_key(name) == name.casefold().removeprefix("the ")


def test_only_one_trailing_word_is_dropped():
    assert names.series_key("The Witcher Saga Series") == "witcher saga"


@pytest.mark.parametrize("name", ["", "   ", "!!!", None, 7, ["Discworld"]])
def test_a_name_with_no_letter_or_digit_has_no_key(name):
    assert names.series_key(name) == ""


@pytest.mark.parametrize("name", ["&" * 300, "a " * 200, "x" * 301])
def test_a_name_whose_key_no_column_can_hold_has_no_key(name):
    """`series.match_key` is at most 300 characters (ck_series_match_key). "&" folds to "and",
    so 300 of them made a key of 1,199 (PR #317 review): bounded here, before the database."""
    assert names.series_key(name) == ""
    assert len(names.series_key("b" * 300)) == 300


def test_a_name_in_another_script_keeps_its_letters():
    assert names.series_key("ディスクワールド") == "ディスクワールド"
    assert names.series_key("Мир Диска") == "мир диска"


# --- positions --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1, Decimal("1")),
        (8.0, Decimal("8")),
        (0.1, Decimal("0.1")),
        (1.2, Decimal("1.2")),
        ("2", Decimal("2")),
        (" 0.5 ", Decimal("0.5")),
        (Decimal("2.50"), Decimal("2.5")),
        (0, Decimal("0")),
        (1.005, Decimal("1.01")),
    ],
)
def test_to_position_reads_numbers_exactly(value, expected):
    found = names.to_position(value)
    assert found == expected
    # Two decimal places at most: the column is numeric(7,2) and positions are compared for equality.
    assert found == found.quantize(Decimal("0.01"))


@pytest.mark.parametrize(
    "value",
    # The last two have more digits than a Decimal is rounded to by default, which raises.
    [None, "", "one", "1-3", -1, 100000, float("nan"), float("inf"), True, [1], {}, "9" * 27, Decimal("1E+500")],
)
def test_to_position_refuses_what_is_not_a_storable_position(value):
    assert names.to_position(value) is None


# --- the title label --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "entries"),
    [
        ("Fourth Wing (The Empyrean, #1)", [("The Empyrean", "1", None)]),
        ("Guards! Guards! (Discworld, #8; City Watch, #1)", [("Discworld", "8", None), ("City Watch", "1", None)]),
        ("The Lord of the Rings (The Lord of the Rings, #1-3)", [("The Lord of the Rings", "1", "3")]),
        ("The Assassin and the Pirate Lord (Throne of Glass, #0.1)", [("Throne of Glass", "0.1", None)]),
        ("Edgedancer (The Stormlight Archive, #2.5)", [("The Stormlight Archive", "2.5", None)]),
        ("Saga (Saga, #2)", [("Saga", "2", None)]),
        ("Unsouled (Cradle #1)", [("Cradle", "1", None)]),
        ("Cinder (The Lunar Chronicles, # 1).", [("The Lunar Chronicles", "1", None)]),
        ("Dune (Dune, #1 – 3)", [("Dune", "1", "3")]),
    ],
)
def test_series_label_entries_reads_each_entry_of_a_label(title, entries):
    assert [tuple(entry) for entry in series_label_entries(title)] == entries


@pytest.mark.parametrize(
    "title",
    [
        "Fourth Wing",
        "Saga (Volume 2)",
        "Saga (Book #2)",
        "We Are Legion (We Are Bob)",
        "Catch-22",
        "The Girl with the Dragon Tattoo (Millennium Trilogy)",
        "Cress (Lunar Chronicles Book 3)",
        "(The Empyrean, #1) Fourth Wing",
        "",
        None,
        7,
        "x" * 600 + " (The Empyrean, #1)",
    ],
)
def test_a_title_with_no_series_label_has_no_entries(title):
    """A number that belongs to the title ("(Volume 2)", "(Book #2)") names no series."""
    assert series_label_entries(title) == []


def test_an_entry_that_only_numbers_the_title_is_left_out_of_a_label_with_two():
    assert [tuple(e) for e in series_label_entries("Saga (Book #2; The Wider Cycle, #5)")] == [
        ("The Wider Cycle", "5", None)
    ]


@pytest.mark.parametrize(
    "title",
    [
        "Fourth Wing (The Empyrean, #1)",
        "Guards! Guards! (Discworld, #8; City Watch, #1)",
        "The Fellowship of the Ring (The Lord of the Rings, #1)",
        "Edgedancer (The Stormlight Archive, #2.5)",
        "Saga (Saga, #1)",
        "Saga (Saga, #2)",
        "Saga (Book #2)",
        "Saga (Volume 2)",
        "Mistborn (Mistborn, #1-3)",
        "We Are Legion (We Are Bob)",
        "Plain Title",
    ],
)
def test_the_parser_and_the_label_remover_never_disagree(title):
    """Whenever the lookup drops a label, the parser reads a series from it. (The other way
    does not hold, on purpose: "Saga (Saga, #2)" keeps its label for the lookup, since the
    title alone is not that book, and still says which series and volume it is.)"""
    if without_series_label(title) is not None:
        assert series_label_entries(title)


def test_label_links_are_typed_and_carry_the_label_as_their_source():
    links = names.label_links("Guards! Guards! (Discworld, #8; City Watch, #1)")
    assert links == [
        SeriesLink(name="Discworld", key="discworld", position=Decimal("8"), position_text="8", source=TITLE_LABEL),
        SeriesLink(name="City Watch", key="city watch", position=Decimal("1"), position_text="1", source=TITLE_LABEL),
    ]


def test_a_label_range_is_a_compilation_with_both_ends():
    (link,) = names.label_links("The Lord of the Rings (The Lord of the Rings, #1-3)")
    assert (link.position, link.position_end, link.position_text, link.is_compilation) == (
        Decimal("1"),
        Decimal("3"),
        "1-3",
        True,
    )


def test_two_label_entries_with_one_key_are_one_link():
    """ "Mistborn" and "The Mistborn Saga" fold to one key: the first entry is the link."""
    links = names.label_links("The Final Empire (Mistborn, #1; The Mistborn Saga, #1)")
    assert [(link.name, link.key) for link in links] == [("Mistborn", "mistborn")]


def test_a_label_with_a_position_no_column_can_hold_gives_no_link():
    assert names.label_links("Odd (Endless, #123456)") == []


# --- Hardcover's links ------------------------------------------------------------------------

GUARDS_GUARDS = [
    {"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False,
     "featured": True, "books_count": 51, "primary_books_count": 41},
    {"series_id": 11094, "name": "Discworld - Ankh-Morpork City Watch", "position": 1, "details": "1",
     "compilation": False, "featured": False, "books_count": 10, "primary_books_count": 8},
]  # fmt: skip


def test_hardcover_links_keeps_every_series_with_its_own_position_and_size():
    assert names.hardcover_links(GUARDS_GUARDS) == [
        SeriesLink(
            name="Discworld",
            key="discworld",
            position=Decimal("8"),
            position_text="8",
            source=HARDCOVER,
            hardcover_series_id=1018,
            main_books_count=41,
        ),
        SeriesLink(
            name="Discworld - Ankh-Morpork City Watch",
            key="discworld ankh morpork city watch",
            position=Decimal("1"),
            position_text="1",
            source=HARDCOVER,
            hardcover_series_id=11094,
            main_books_count=8,
        ),
    ]


def test_a_compilation_takes_its_range_from_the_details():
    """Live: "Dungeon Crawler Carl: 3 Books Collection Set" is position 1, details "1-3"."""
    (link,) = names.hardcover_links(
        [{"series_id": 12717, "name": "Dungeon Crawler Carl", "position": 1, "details": "1-3", "compilation": True}]
    )
    assert (link.position, link.position_end, link.position_text, link.is_compilation) == (
        Decimal("1"),
        Decimal("3"),
        "1-3",
        True,
    )


def test_a_half_position_and_a_missing_one_are_kept_as_given():
    half, unplaced = names.hardcover_links(
        [
            {"series_id": 5509, "name": "Throne of Glass", "position": 0.1, "details": "0.1", "compilation": False},
            {"series_id": 77, "name": "Somewhere", "position": None, "details": None, "compilation": None},
        ]
    )
    assert (half.position, half.position_end, half.is_compilation) == (Decimal("0.1"), None, False)
    assert (unplaced.position, unplaced.position_end, unplaced.position_text, unplaced.is_compilation) == (
        None,
        None,
        None,
        False,
    )


@pytest.mark.parametrize("answer", [None, "Discworld", 3, {"series_id": 1}])
def test_no_list_of_links_is_no_answer(answer):
    """The scout leaves the key out, or None, when Hardcover was not asked or did not answer
    the series part: that is not "in no series"."""
    assert names.hardcover_links(answer) is None


def test_links_with_no_usable_id_or_name_are_dropped_and_one_series_is_one_link():
    links = names.hardcover_links(
        [
            {"series_id": None, "name": "No Id", "position": 1},
            {"series_id": 5, "name": "   ", "position": 1},
            {"series_id": "5", "name": "Text Id", "position": 1},
            {"series_id": True, "name": "Bool Id", "position": 1},
            "not a link",
            {"series_id": 9, "name": "Kept", "position": 2},
            {"series_id": 9, "name": "Kept Again", "position": 3},
        ]
    )
    assert [(link.hardcover_series_id, link.name, link.position) for link in links] == [(9, "Kept", Decimal("2"))]


def test_of_two_links_to_one_series_the_one_with_a_position_is_kept():
    """Live: "Queen's Peril" is linked to a series and to its duplicate row, which the scout
    maps onto the same canonical id. A position must not be lost to the link that has none."""
    links = names.hardcover_links(
        [
            {"series_id": 6706, "name": "Star Wars Disney Canon Novel", "position": None},
            {"series_id": 6706, "name": "Star Wars Disney Canon Novel", "position": 4, "details": "4"},
            {"series_id": 6706, "name": "Star Wars Disney Canon Novel", "position": 9, "details": "9"},
        ]
    )
    assert [(link.hardcover_series_id, link.position, link.position_text) for link in links] == [
        (6706, Decimal("4"), "4")
    ]


def test_a_details_range_that_does_not_start_at_the_position_gives_no_end():
    (link,) = names.hardcover_links(
        [{"series_id": 4, "name": "S", "position": 2, "details": "5-3", "compilation": True}]
    )
    assert (link.position, link.position_end, link.is_compilation) == (Decimal("2"), None, True)


# --- Open Library's three shapes ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The Empyrean (#1)", ("The Empyrean", Decimal("1"))),
        ("The Empyrean #2", ("The Empyrean", Decimal("2"))),
        ("Rivers of London #1", ("Rivers of London", Decimal("1"))),
        ("Cradle, Volume 1", ("Cradle", Decimal("1"))),
        ("Ender (5)", ("Ender", Decimal("5"))),
        ("DISCWORLD -- 1", ("DISCWORLD", Decimal("1"))),
        ("The Stormlight Archive, Book 2.5", ("The Stormlight Archive", Decimal("2.5"))),
        ("The Mistborn Saga #1", ("The Mistborn Saga", Decimal("1"))),
        ("Discworld", ("Discworld", None)),
        ("The Empyrean", ("The Empyrean", None)),
        ("A Discworld novel", ("A Discworld novel", None)),
        ("Painted Edges Paperback", ("Painted Edges Paperback", None)),
        ("Area 51", ("Area 51", None)),
        (
            "Schijfwereld-romanserie -- dl. 8 ; -- Fantasy-reeks",
            ("Schijfwereld-romanserie -- dl. 8 ; -- Fantasy-reeks", None),
        ),
    ],
)
def test_series_text_is_read_as_a_name_and_a_position_only_when_it_is_marked(text, expected):
    """An edition's free-text series, as Open Library returned it on 2026-12-24. A bare number
    with nothing that marks it as a position stays part of the name."""
    assert names.parse_series_text(text) == expected


@pytest.mark.parametrize("text", [None, "", "   ", 7, ["The Empyrean"], "#1", "x" * 400])
def test_series_text_that_names_nothing_is_no_series(text):
    assert names.parse_series_text(text) is None


def test_open_library_work_links_come_first():
    """Shape 1: the work's own series link (live: Fourth Wing, "The Empyrean", position "1")."""
    claims = names.open_library_claims(
        {"work_key": "/works/OL29226517W", "work": [{"name": "The Empyrean", "position": "1"}],
         "editions": ["Painted Edges Paperback", "The Empyrean (#1)"]}
    )  # fmt: skip
    assert claims == (SeriesClaim("empyrean", Decimal("1")),)


def test_open_library_edition_text_is_used_when_the_work_has_no_link():
    """Shape 2 (live: "Unsouled" has no work link; an edition says "Cradle, Volume 1")."""
    claims = names.open_library_claims(
        {"work_key": "/works/OL20781727W", "work": [], "editions": ["Cradle, Volume 1", "Cradle, Volume 1", "Cradle"]}
    )
    assert claims == (SeriesClaim("cradle", Decimal("1")), SeriesClaim("cradle", None))


def test_open_library_subjects_are_used_last_and_never_carry_a_position():
    """Shape 3 (live: "The Final Empire" has the subjects below and no work link)."""
    record = {"work_key": "/works/OL5738148W", "work": [], "editions": []}
    subjects = ["Fantasy", "series:The Mistborn Saga", "series:Mistborn Original Trilogy", "Series:", "series: #1"]
    assert names.open_library_claims(record, subjects) == (
        SeriesClaim("mistborn", None),
        SeriesClaim("mistborn original", None),
    )
    # Subjects that were fetched are added to what the record says, after it, each claim once.
    assert names.open_library_claims({**record, "editions": ["Mistborn", "Junk Text"]}, subjects) == (
        SeriesClaim("mistborn", None),
        SeriesClaim("junk text", None),
        SeriesClaim("mistborn original", None),
    )


def test_a_work_link_with_no_position_does_not_hide_the_positions_its_editions_give():
    """The work's link says which series; when it gives no position, the editions' text is
    read as well (PR #317 review: it was hidden, and a position dispute went unsettled)."""
    record = {"work_key": "/works/OL1W", "work": [{"name": "Cradle", "position": None}], "editions": ["Cradle #3"]}
    assert names.open_library_claims(record) == (SeriesClaim("cradle", None), SeriesClaim("cradle", Decimal("3")))
    # A work link WITH a position is the answer on its own: the editions are not read.
    placed = {**record, "work": [{"name": "Cradle", "position": "3"}], "editions": ["Cradle #4"]}
    assert names.open_library_claims(placed) == (SeriesClaim("cradle", Decimal("3")),)


@pytest.mark.parametrize(
    ("record", "answer"),
    [
        ({"work_key": "/works/OL1W", "work": [], "editions": None}, None),  # the editions request failed
        ({"work_key": "/works/OL1W", "work": []}, None),  # no editions key at all: the same
        ({"work_key": "/works/OL1W", "work": [{"name": "Cradle", "position": "3"}], "editions": None},
         (SeriesClaim("cradle", Decimal("3")),)),  # the search's link is an answer by itself
        ({"work_key": "/works/OL1W", "work": [{"name": "Cradle", "position": None}], "editions": None},
         (SeriesClaim("cradle", None),)),
        ({"work_key": "/works/OL1W", "work": [], "editions": []}, ()),  # fetched, and none names a series
    ],
)  # fmt: skip
def test_failed_editions_are_no_answer_unless_the_work_link_answers(record, answer):
    """A failed request is never read as "Open Library lists no series" (PR #317 review)."""
    assert names.open_library_claims(record) == answer


def test_the_subjects_are_asked_for_unless_a_claim_bears_on_the_series_in_dispute():
    """With the keys in play (the label's series and Hardcover's), one junk edition text no
    longer counts as Open Library having spoken (PR #317 review)."""
    record = {"work_key": "/works/OL1W", "work": [], "editions": ["Painted Edges Paperback"]}
    assert names.subjects_work_key(record, {"rivers of london", "peter grant"}) == "/works/OL1W"
    assert names.subjects_work_key({**record, "editions": ["Junk", "Peter Grant #1"]}, {"peter grant"}) is None
    # Editions that were never fetched: Open Library is not answering, so it is not asked again.
    assert names.subjects_work_key({**record, "editions": None}, {"peter grant"}) is None
    # With no keys given, any claim at all means the record has spoken.
    assert names.subjects_work_key(record) is None


def test_an_open_library_record_with_no_series_is_an_answer_and_no_record_is_not():
    """A book Open Library holds with no series in any shape answers "none" (an empty tuple);
    no accepted record is no answer (None). The vote treats the two differently."""
    assert names.open_library_claims({"work_key": "/works/OL1W", "work": [], "editions": []}) == ()
    assert names.open_library_claims(None) is None
    assert names.open_library_claims("not a record") is None


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"work_key": "/works/OL5738148W", "work": [], "editions": []}, "/works/OL5738148W"),
        ({"work_key": "/works/OL1W", "work": [{"name": "S", "position": "1"}], "editions": []}, None),
        ({"work_key": "/works/OL1W", "work": [], "editions": ["S #1"]}, None),
        ({"work_key": "/works/OL1W", "work": [], "editions": ["   "]}, "/works/OL1W"),
        ({"work_key": None, "work": [], "editions": []}, None),
        ({"work_key": "/authors/OL1A", "work": [], "editions": []}, None),
        (None, None),
    ],
)
def test_the_subjects_are_worth_asking_for_only_when_the_other_shapes_say_nothing(record, expected):
    assert names.subjects_work_key(record) == expected


def test_malformed_open_library_entries_are_skipped():
    claims = names.open_library_claims(
        {"work": [{"name": None, "position": "1"}, "x", {"name": "Discworld", "position": "eight"}], "editions": [3]}
    )
    assert claims == (SeriesClaim("discworld", None),)
