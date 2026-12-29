"""Series whose volumes are written down here by hand, in the order they are to be read (GH #300, ADR-123).

The later-volume scorers (``scorers.no_later_volume``, ``scorers.no_volume_wrongly_refused``) ask this list
before the catalog's series data. With ``CHAT_SERIES_ORDER`` on, the presenting tool has already refused
what that data calls a later volume, so a check that asked the same data could only agree with the tool:
where a volume the reader finished has no series link, both would call the right next book a later one.

The list is therefore made without the catalog: by title and author, from the books' publication order.
It holds the series the recorded picks brought up most often, and those the tagged cases are about. A series
belongs here only when its order is not in dispute and the list is its widest numbering. A novella or a
collection between two volumes is not a volume and is left out, as a place like 2.5 is by the rule.

Residuals: it says nothing of any other series; it ages when a new volume comes out; and an omnibus is not
known here, so a reader who read volumes in one is taken to be behind.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from agentic_librarian.pitches.title_match import fold_title, without_series_label


class KnownSeries(NamedTuple):
    """One series.

    Attributes:
        name: Its name, for messages.
        author: Its author, as the catalog credits them.
        volumes: The titles in order, volume 1 first; a tuple where editions differ in title.
    """

    name: str
    author: str
    volumes: tuple[str | tuple[str, ...], ...]


KNOWN_SERIES: tuple[KnownSeries, ...] = (
    KnownSeries(
        "Cradle",
        "Will Wight",
        (
            "Unsouled",
            "Soulsmith",
            "Blackflame",
            "Skysworn",
            "Ghostwater",
            "Underlord",
            "Uncrowned",
            "Wintersteel",
            "Bloodline",
            "Reaper",
            "Dreadgod",
            "Waybound",
        ),
    ),
    KnownSeries(
        "The Last Horizon", "Will Wight", ("The Captain", "The Engineer", "The Knight", "The Pilot", "The Commander")
    ),
    KnownSeries(
        "Rivers of London",
        "Ben Aaronovitch",
        (
            ("Rivers of London", "Midnight Riot"),
            "Moon Over Soho",
            "Whispers Under Ground",
            "Broken Homes",
            "Foxglove Summer",
            "The Hanging Tree",
            "Lies Sleeping",
            "False Value",
            "Amongst Our Weapons",
            "Stone and Sky",
        ),
    ),
    KnownSeries(
        "The Dresden Files",
        "Jim Butcher",
        (
            "Storm Front",
            "Fool Moon",
            "Grave Peril",
            "Summer Knight",
            "Death Masks",
            "Blood Rites",
            "Dead Beat",
            "Proven Guilty",
            "White Night",
            ("Small Favor", "Small Favour"),
            "Turn Coat",
            "Changes",
            "Ghost Story",
            "Cold Days",
            "Skin Game",
            "Peace Talks",
            "Battle Ground",
            "Twelve Months",
        ),
    ),
    KnownSeries(
        "The Murderbot Diaries",
        "Martha Wells",
        (
            "All Systems Red",
            "Artificial Condition",
            "Rogue Protocol",
            "Exit Strategy",
            "Network Effect",
            "Fugitive Telemetry",
            "System Collapse",
            "Platform Decay",
        ),
    ),
    KnownSeries("Skyward", "Brandon Sanderson", ("Skyward", "Starsight", "Cytonic", "Defiant")),
    KnownSeries("The Empyrean", "Rebecca Yarros", ("Fourth Wing", "Iron Flame", "Onyx Storm")),
    KnownSeries(
        "Children of Time",
        "Adrian Tchaikovsky",
        ("Children of Time", "Children of Ruin", "Children of Memory", "Children of Strife"),
    ),
    KnownSeries(
        "Dungeon Crawler Carl",
        "Matt Dinniman",
        (
            "Dungeon Crawler Carl",
            "Carl's Doomsday Scenario",
            "The Dungeon Anarchist's Cookbook",
            "The Gate of the Feral Gods",
            "The Butcher's Masquerade",
            "The Eye of the Bedlam Bride",
            "This Inevitable Ruin",
            "A Parade of Horribles",
        ),
    ),
    KnownSeries(
        "Bobiverse",
        "Dennis E. Taylor",
        (
            ("We Are Legion (We Are Bob)", "We Are Legion"),
            "For We Are Many",
            "All These Worlds",
            "Heaven's River",
            "Not Till We Are Lost",
            "The Infinite Extent",
        ),
    ),
    KnownSeries(
        "The Expanse",
        "James S. A. Corey",
        (
            "Leviathan Wakes",
            "Caliban's War",
            "Abaddon's Gate",
            "Cibola Burn",
            "Nemesis Games",
            "Babylon's Ashes",
            "Persepolis Rising",
            "Tiamat's Wrath",
            "Leviathan Falls",
        ),
    ),
    KnownSeries(
        "Red Rising",
        "Pierce Brown",
        ("Red Rising", "Golden Son", "Morning Star", "Iron Gold", "Dark Age", "Light Bringer"),
    ),
    KnownSeries(
        "Amos Decker",
        "David Baldacci",
        ("Memory Man", "The Last Mile", "The Fix", "The Fallen", "Redemption", "Walk the Wire", "Long Shadows"),
    ),
)


def bare_title(title: str) -> str:
    """A title as it is compared: without a trailing "(Series, #N)" label, case, marks or a leading article."""
    return fold_title(without_series_label(title) or title)


def same_name(name: str) -> str:
    """A person's name as it is compared: "James S.A. Corey" is "James S. A. Corey"."""
    return " ".join(name.casefold().replace(".", " ").split())


def titles_of(volume: str | tuple[str, ...]) -> tuple[str, ...]:
    """A volume's titles, one or several."""
    return (volume,) if isinstance(volume, str) else volume


_BY_TITLE: dict[str, list[tuple[KnownSeries, int]]] = {}
for _series in KNOWN_SERIES:
    for _number, _volume in enumerate(_series.volumes, start=1):
        for _title in titles_of(_volume):
            _BY_TITLE.setdefault(bare_title(_title), []).append((_series, _number))


def place_by_hand(title: str, authors: Iterable[str] | None = None) -> tuple[KnownSeries, int] | None:
    """The known series a book is a volume of, and its number there.

    Args:
        title: The book's title, with or without a series label.
        authors: Its authors; None when they are not known, and then the title alone decides.

    Returns:
        None when the book is no volume of a series on the list.
    """
    names = None if authors is None else {same_name(author) for author in authors}
    for series, number in _BY_TITLE.get(bare_title(title), ()):
        if names is None or same_name(series.author) in names:
            return series, number
    return None


def volumes_read(series: KnownSeries, titles: Iterable[str], authors: Iterable[str]) -> set[int]:
    """The numbers of the volumes a reader has finished, by the titles and the authors of their history.

    A history gives its authors apart from its titles, so a book of the same title by someone else counts
    when the reader has also read another book by the series' author.
    """
    if same_name(series.author) not in {same_name(author) for author in authors}:
        return set()
    read = {bare_title(title) for title in titles}
    return {
        number
        for number, volume in enumerate(series.volumes, start=1)
        if any(bare_title(title) in read for title in titles_of(volume))
    }
