"""`names_volume`: did the reader ask for this book by its series and number? (GH #300, ADR-128.)

Pure function. "Dresden Files 3" names a book as its title does, "I have read 3 Dresden Files books" names
none. The tables of what must NOT match matter most: each line is a number a reader writes beside a series
and does not mean as a volume. What stays refused although a reader may mean it has a table of its own.
"""

from __future__ import annotations

import time

import pytest

from agentic_librarian.pitches.volume_match import SeriesVolume, names_volume
from agentic_librarian.series.names import series_key

DRESDEN, CRADLE = "The Dresden Files", "Cradle"


def _asked(text: object, series: str, number: int, *, aliases: tuple[str, ...] = (), others: tuple[str, ...] = ()):
    names = tuple(series_key(name) for name in (series, *aliases))
    return names_volume([text], [SeriesVolume(names, number)], [series_key(name) for name in others])


# --- what names the volume ----------------------------------------------------------------------------------

_NAMED = [
    # the owner's five
    ("Book 3 of the Dresden Files, please", DRESDEN, 3),
    ("Dresden Files 3", DRESDEN, 3),
    ("the third Dresden Files book", DRESDEN, 3),
    ("volume seven of Cradle", CRADLE, 7),
    ("Cradle #7", CRADLE, 7),
    # the series first, then a word that says the number is a volume's
    ("Can I have Cradle book 7?", CRADLE, 7),
    ("Cradle, Book Seven", CRADLE, 7),
    ("Cradle (book 7)", CRADLE, 7),
    ("Cradle: Volume 7", CRADLE, 7),
    ("Cradle - vol. 7", CRADLE, 7),
    ("Cradle Vol.7", CRADLE, 7),
    ("Cradle bk 7", CRADLE, 7),
    ("Cradle book7", CRADLE, 7),
    ("Cradle book #7", CRADLE, 7),
    ("Cradle book number 7", CRADLE, 7),
    ("Cradle no. 7", CRADLE, 7),
    ("Cradle number seven", CRADLE, 7),
    ("Cradle (#7)", CRADLE, 7),
    ("Cradle#7", CRADLE, 7),
    ("the Cradle series, book 7", CRADLE, 7),
    ("Cradle's book 7", CRADLE, 7),
    ("Cradle book 7 of course", CRADLE, 7),
    # the number first
    ("show me book 3 in the Dresden Files", DRESDEN, 3),
    ("book three from The Dresden Files", DRESDEN, 3),
    ("number 3 of the Dresden Files", DRESDEN, 3),
    ("#3 in the Dresden Files", DRESDEN, 3),
    ("book no. 3 of the Dresden Files", DRESDEN, 3),
    ("book 3 Dresden Files", DRESDEN, 3),
    ('book 3 of "The Dresden Files"', DRESDEN, 3),
    ("book 3 of the Dresden Files - is it any good?", DRESDEN, 3),
    # ordinals
    ("the 3rd Dresden Files novel", DRESDEN, 3),
    ("Third Dresden Files book please", DRESDEN, 3),
    ("the third Dresden Files audiobook", DRESDEN, 3),
    ("I want the third Dresden Files.", DRESDEN, 3),
    ("the third Dresden Files, please", DRESDEN, 3),
    ("the seventh book of the Cradle series", CRADLE, 7),
    ("the 7th volume in Cradle", CRADLE, 7),
    ("the seventh in the Cradle series", CRADLE, 7),
    ("the seventh Cradle series book", CRADLE, 7),
    ("the Dresden Files' third book", DRESDEN, 3),
    ("Cradle, the seventh book", CRADLE, 7),
    # the bare number, among the words a reader puts after it
    ("Would Cradle 7 suit me?", CRADLE, 7),
    ("Give me Cradle 7", CRADLE, 7),
    ("add Cradle 7 to my list", CRADLE, 7),
    ("is Cradle 7 out yet", CRADLE, 7),
    ("can I read Cradle 7 out of order?", CRADLE, 7),
    ("put Cradle 7 at the top of my list", CRADLE, 7),
    ("Cradle seven", CRADLE, 7),
    ("Dresden Files 3 and Cradle 7", CRADLE, 7),
    ("the Cradle series 7", CRADLE, 7),
    ("Cradle 1. Then Cradle 7. Thanks", CRADLE, 7),
    # how numbers are written
    ("Cradle VII", CRADLE, 7),
    ("Cradle book vii", CRADLE, 7),
    ("Volume V of Cradle", CRADLE, 5),
    ("book x of Cradle", CRADLE, 10),
    ("Cradle X", CRADLE, 10),
    ("Cradle 07", CRADLE, 7),
    ("Dresden Files 15", DRESDEN, 15),
    ("the fifteenth Dresden Files book", DRESDEN, 15),
    ("Dresden Files book XV", DRESDEN, 15),
    ("Discworld 41", "Discworld", 41),
    ("the twenty-first Discworld novel", "Discworld", 21),
    ("the 22nd Discworld novel", "Discworld", 22),
    ("Discworld book twenty one", "Discworld", 21),
    ("the twentieth Discworld novel", "Discworld", 20),
    ("the ninth Cradle book", CRADLE, 9),
    ("the twelfth Cradle book", CRADLE, 12),
    # how names are written
    ("DRESDEN FILES 3", DRESDEN, 3),
    ("the bloodsworn saga 2", "Bloodsworn", 2),
    ("Bloodsworn 2", "The Bloodsworn Saga", 2),
    ("Empireo 2", "Empíreo", 2),
    ("Legends and Lattes 2", "Legends & Lattes", 2),
    ("Legends & Lattes 2", "Legends & Lattes", 2),
    ("Discworld: City Watch 2", "Discworld - City Watch", 2),
    ("Ender’s Saga 2", "Ender's Saga", 2),
    ("Half Blood book 2", "Half-Blood", 2),
    ("Adrian X Isolde 2", "Adrian x Isolde", 2),
    ("Stars and Shadows 2", "Stars and Shadows", 2),  # a word for a rating, in the name itself
    ("book 3 of A Court of Thorns and Roses", "A Court of Thorns and Roses", 3),
    ("the third A Court of Thorns and Roses book", "A Court of Thorns and Roses", 3),
    # a series whose name holds a number
    ("Mistborn Era 1 book 2", "Mistborn Era 1", 2),
    ("Mistborn Era One, book 2", "Mistborn Era 1", 2),
    ("Mistborn Era 1 #2", "Mistborn Era 1", 2),
    ("Area 51 3", "Area 51", 3),
    ("The Three-Body Problem book 3", "The Three-Body Problem", 3),
]


@pytest.mark.parametrize(("text", "series", "number"), _NAMED)
def test_the_series_and_its_number_together_name_the_volume(text, series, number) -> None:
    assert _asked(text, series, number)


@pytest.mark.parametrize(("text", "series", "number"), _NAMED)
def test_they_name_that_volume_and_no_other(text, series, number) -> None:
    """ "Cradle 1. Then Cradle 7" names two; every other line one."""
    near = {1, number - 1, number + 1, number + 10, number * 10, number % 10, number // 10} - {number}
    others = {n for n in near if _asked(text, series, n)}
    assert others == ({1} if text.startswith("Cradle 1.") else set())


# --- what does not --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "series", "number"),
    [
        # how many, how often, how long
        ("I have read 3 Dresden Files books", DRESDEN, 3),
        ("I have read three of the Dresden Files", DRESDEN, 3),
        ("the first 5 Cradle books", CRADLE, 5),
        ("the first five Cradle books", CRADLE, 5),
        ("the first five books of Cradle", CRADLE, 5),
        ("5 Cradle 5 books", CRADLE, 5),
        ("Cradle 12-book set", CRADLE, 12),
        ("Cradle, 3 books in, is great", CRADLE, 3),
        ("I've read Cradle 3 times", CRADLE, 3),
        ("I read every Cradle book 3 times", CRADLE, 3),
        ("I finished Cradle 2 weeks ago", CRADLE, 2),
        ("I read Cradle two years ago", CRADLE, 2),
        ("I finished Cradle 7 December", CRADLE, 7),
        ("Cradle 5 more please", CRADLE, 5),
        ("Something like Cradle 3 suggestions please", CRADLE, 3),
        ("a third of the Dresden Files", DRESDEN, 3),
        ("one-third of the Dresden Files books", DRESDEN, 3),
        ("the third of the Dresden Files I skipped", DRESDEN, 3),
        # books one to so many
        ("Cradle 1-7", CRADLE, 1),
        ("Cradle 1-7", CRADLE, 7),
        ("Cradle 1 to 7", CRADLE, 1),
        ("Cradle 1 through seven", CRADLE, 1),
        ("Cradle books 1-7", CRADLE, 7),
        ("Cradle 3 of 12", CRADLE, 3),
        ("Cradle book 3 of 12", CRADLE, 3),
        ("Cradle 3 or 4", CRADLE, 3),
        # a rating, a rank, a share
        ("Cradle 5/5", CRADLE, 5),
        ("Cradle 5 / 5", CRADLE, 5),
        ("Cradle 5 out of 5", CRADLE, 5),
        ("Cradle book five out of five", CRADLE, 5),
        ("Cradle 5 stars", CRADLE, 5),
        ("Cradle book 5 stars", CRADLE, 5),
        ("Cradle 5★", CRADLE, 5),
        ("Stars and Shadows 5 stars", "Stars and Shadows", 5),
        ("I'd rate Stars and Shadows 5", "Stars and Shadows", 5),
        ("Cradle 5*", CRADLE, 5),
        ("Cradle 4.5", CRADLE, 4),
        ("Cradle 4,5", CRADLE, 4),
        ("Cradle book 4.5", CRADLE, 4),
        ("Cradle: 5", CRADLE, 5),
        ("Cradle - 5", CRADLE, 5),
        ("Cradle (5)", CRADLE, 5),
        ("I gave Cradle 5", CRADLE, 5),
        ("I'd give the Dresden Files 4", DRESDEN, 4),
        ("My ratings: Cradle 5, Dresden Files 4, Discworld 3", DRESDEN, 4),
        ("I gave A Court of Thorns and Roses 5", "A Court of Thorns and Roses", 5),
        ("I'd rate Cradle 5", CRADLE, 5),
        ("Dresden Files 4/5, Cradle 5", CRADLE, 5),
        ("My top three: Discworld 1, Cradle 2, Dresden Files 3", CRADLE, 2),
        ("1. Cradle 2. Dresden Files 3. Discworld", DRESDEN, 3),
        ("I'm at Cradle 7%", CRADLE, 7),
        ("I'm the #7 Cradle fan", CRADLE, 7),
        # a year, a price, a time
        ("Cradle 2016", CRADLE, 20),
        ("Cradle 2016", CRADLE, 16),
        ("I read Cradle in 7", CRADLE, 7),
        ("Cradle '07", CRADLE, 7),
        ("Cradle $7", CRADLE, 7),
        ("I bought Cradle 7 dollars each", CRADLE, 7),
        ("Cradle 7:30", CRADLE, 7),
        ("Cradle 7 pm", CRADLE, 7),
        # another number than this volume's
        ("Cradle 17", CRADLE, 7),
        ("Cradle 70", CRADLE, 7),
        ("Discworld book twenty three", "Discworld", 3),
        ("Discworld book twenty three", "Discworld", 20),
        ("the twenty-third Discworld novel", "Discworld", 3),
        ("Cradle VIII", CRADLE, 7),
        # one more, or the reader's own count
        ("I'd like a second Cradle book", CRADLE, 2),
        ("my third Dresden Files book was a slog", DRESDEN, 3),
        ("another third Cradle book", CRADLE, 3),
        ("that was my third book of the Dresden Files", DRESDEN, 3),
        ("I'm on my third in the Dresden Files", DRESDEN, 3),
        ("the second Cradle book I read was slow", CRADLE, 2),
        ("the second book of Cradle that I've read", CRADLE, 2),
        ("in Cradle, the second book we finished", CRADLE, 2),
        ("the second book of the Cradle series I read", CRADLE, 2),
        ("the third Cradle reread", CRADLE, 3),
        ("the third Cradle books", CRADLE, 3),
        ("the third-best Cradle book", CRADLE, 3),
        # words and letters that only look like numbers
        ("the Cradle book I loved", CRADLE, 1),
        ("Cradle I loved", CRADLE, 1),
        ("the Cradle one", CRADLE, 1),
        ("Cradle x Dresden Files crossover", CRADLE, 10),
        ("Dresden Files v Cradle", DRESDEN, 5),
        # not together
        ("I love Cradle. 7 more like it, please", CRADLE, 7),
        ("Cradle? 7!", CRADLE, 7),
        ("Cradle\n7", CRADLE, 7),
        ("I'm on book 7, Cradle is great", CRADLE, 7),
        ("Do you know the Dresden Files? I want book 3", DRESDEN, 3),
        ("Book 3, please", DRESDEN, 3),
        ("the third one", DRESDEN, 3),
        ("the Dresden Files", DRESDEN, 3),
        # another series
        ("Dresden Files 3", CRADLE, 3),
        ("Dresden 3", DRESDEN, 3),
        ("Cradles End 7", CRADLE, 7),
        ("Scradle 7", CRADLE, 7),
        ("book 7 of Cradlesong", CRADLE, 7),
        ("book 2 of Discworld: Death", "Discworld", 2),
        ("book 2 of Discworld (Death)", "Discworld", 2),
        ("book 2 of the Discworld series: Death", "Discworld", 2),
        # a series whose name holds a number
        ("Mistborn Era 2", "Mistborn Era 2", 2),
        ("Mistborn Era 2", "Mistborn", 2),
        ("I finished Area 51", "Area 51", 51),
        ("I finished Area 51", "Area", 5),
        ("The Three-Body Problem", "The Three-Body Problem", 3),
        ("book Three-Body Problem", "The Three-Body Problem", 3),
        # no text at all
        ("", CRADLE, 7),
        (None, CRADLE, 7),
        (7, CRADLE, 7),
    ],
)  # fmt: skip
def test_a_number_that_is_not_this_volume_names_nothing(text, series, number) -> None:
    assert not _asked(text, series, number)


@pytest.mark.parametrize(
    ("text", "series", "number"),
    [
        ("Murderbot 3", "The Murderbot Diaries", 3),  # the short name everybody uses is not the stored one
        ("Cradle 3 and 4", CRADLE, 4),  # of a list, only the first
        ("the third and fourth Cradle books", CRADLE, 3),
        ("Cradle part 7", CRADLE, 7),  # "part two" is as often a film, or a part of one book
        ("book 7 of Will Wight's Cradle", CRADLE, 7),  # a name between the number and the series
        ("Cradle book I", CRADLE, 1),  # "I" is the reader
        ("Cradle 7, I gave the last one 5 stars", CRADLE, 7),  # a bare number in a message with a rating
        ("Is there a seventh Cradle book?", CRADLE, 7),  # as "a second one, please"
        ("Is the seventh Cradle any good?", CRADLE, 7),  # as "the seventh Cradle reread"
    ],
)
def test_named_limits_stay_refused(text, series, number) -> None:
    """The reader can always write the title. Moving a line up from here is an improvement, not a fault."""
    assert not _asked(text, series, number)


def test_a_rating_elsewhere_does_not_hide_a_number_that_says_it_is_a_volume() -> None:
    assert _asked("I gave the last one 5 stars. Now Cradle book 7", CRADLE, 7)
    assert _asked("I gave the last one 5 stars. Now Cradle #7", CRADLE, 7)


# --- the names of a series -----------------------------------------------------------------------------------------

ERA_1, ERA_2, WHOLE = "Mistborn Era 1", "Mistborn Era 2", "The Mistborn Saga"


def _of_mistborn(text: str, *, saga: int, era: str, era_number: int) -> bool:
    """A Mistborn novel as it is stored: a place in the whole saga and one in its era, whose old name is kept."""
    volumes = [
        SeriesVolume((series_key(WHOLE),), saga),
        SeriesVolume(
            (series_key(era), series_key("The Mistborn Saga: " + ("The Original Trilogy" if era == ERA_1 else "Wax"))),
            era_number,
        ),
    ]
    return names_volume([text], volumes, [series_key(ERA_2 if era == ERA_1 else ERA_1)])


@pytest.mark.parametrize(
    ("text", "well_of_ascension", "alloy_of_law", "shadows_of_self"),
    [
        ("Mistborn 2", True, False, False),
        ("the second Mistborn book", True, False, False),
        ("Mistborn 4", False, True, False),  # the whole saga's number
        ("Mistborn 1", False, False, False),
        ("Mistborn Era 1 book 2", True, False, False),
        ("book 2 of Mistborn Era 1", True, False, False),
        ("Mistborn Era 2 book 1", False, True, False),
        ("book 2 of Mistborn Era 2", False, False, True),  # and not the second book of the saga
        ("book 2 of the Mistborn Era Two", False, False, True),
        ("book 4 of Mistborn Era 2", False, False, False),  # the last one, which is the saga's seventh
        ("Mistborn Era 2", False, False, False),
        ("The Mistborn Saga: The Original Trilogy, book 2", True, False, False),  # the name it had before
    ],
)
def test_the_everyday_name_goes_by_the_whole_series_and_an_eras_name_by_the_era(
    text, well_of_ascension, alloy_of_law, shadows_of_self
) -> None:
    assert _of_mistborn(text, saga=2, era=ERA_1, era_number=2) is well_of_ascension
    assert _of_mistborn(text, saga=4, era=ERA_2, era_number=1) is alloy_of_law
    assert _of_mistborn(text, saga=5, era=ERA_2, era_number=2) is shadows_of_self


def test_a_name_inside_a_longer_name_of_another_series_is_that_series() -> None:
    assert not _asked("book 3 of the First Law World", "The First Law", 3, others=("First Law World",))
    assert _asked("book 3 of the First Law", "The First Law", 3, others=("First Law World",))
    # The longer name elsewhere in the message takes nothing away.
    assert _asked("I know the First Law World. The First Law 3?", "The First Law", 3, others=("First Law World",))


def test_any_of_the_readers_messages_will_do_but_not_two_together() -> None:
    volume = [SeriesVolume(("cradle",), 7)]
    assert names_volume(["Hello", None, "Cradle 7"], volume)
    assert not names_volume(["Cradle", "7"], volume)
    assert not names_volume([], volume)


def test_without_a_name_or_a_number_there_is_nothing_to_find() -> None:
    assert not names_volume(["Cradle 7"], [])
    assert not names_volume([" 7", "book 7"], [SeriesVolume(("",), 7)])
    assert not names_volume(["Cradle 0"], [SeriesVolume(("cradle",), 0)])
    assert names_volume(["Longest Series 120"], [SeriesVolume(("longest series",), 120)])


@pytest.mark.parametrize(
    "text",
    [
        "cradle " * 5000,
        "cradle (" * 4000,
        "the third " * 4000,
        "book 7 " * 5000,
        "cradle book " * 4000,
        "book 7 of cradle cradle " * 2000,
        " " * 40000,
        "the seventh " + '"' * 20000 + " cradle",
        "the seventh cradle " + '"' * 20000 + " book",
        "cradle " + '"' * 20000 + " 7",
        "cradle " + " (" * 10000 + "7",
    ],
)
def test_a_pathological_message_is_cheap_to_read(text) -> None:
    """Python holds every other reader of the process while it matches."""
    started = time.perf_counter()
    names_volume([text], [SeriesVolume(("cradle", "the cradle of cradle"), 7)], ["cradle cradle"])
    assert time.perf_counter() - started < 2
