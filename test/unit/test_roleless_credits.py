"""GH #399: a name that only a source without roles lists is no author unless a second source agrees.

Google Books' `authors` and Open Library's `author_name` list every name on a volume with no
role: translators, publishers, narrators and the author again in another spelling all came
back as Authors, and the merge stored each as one (#347, point 5: "Elena Grau" on
"Endurance"). Hardcover names each credit's role. `ScoutManager.merge` now stores a name from a
source without roles as an Author only when another source lists the same person (by the
merge's own comparison: `person_key` or `persist.same_author_spelling`) or a source with roles
lists them as an Author. The Author asked for is the merge's first credit and is never
dropped. A name dropped is not stored under any other role, and one warning line counts them.

Cases from the answers recorded live under test/data/scout_live and test/data/open_library
where one exists (Aethon and ACTUS, Nicol Williamson, David Wyllie); the others are the shapes
the issue lists, which no recorded answer holds, written as the sources would answer.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout

DATA = Path(__file__).resolve().parents[1] / "data"
GOOGLE, OPEN_LIBRARY, HARDCOVER = "GoogleBooksScout", "OpenLibraryScout", "HardcoverScout"


class Source(md_scout.BaseScout):
    """A catalog source answering with one record, named as one of the real sources: the rule
    goes by the source's name, as `work_rebuild`'s recorded stand-ins are named."""

    catalog_record = True

    def __init__(self, name: str, title: str, names: list, *, roles: list | None = None, **extra):
        super().__init__()
        self.source_name = name
        roles = roles or ["Author"] * len(names)
        self.record = {
            "title": title,
            "contributors": [{"name": n, "role": r} for n, r in zip(names, roles, strict=True)],
            **extra,
        }

    def search(self, title, author, **kwargs):
        return json.loads(json.dumps(self.record))


def _merge(title: str, author: str, *sources: md_scout.BaseScout, fmt: str = "paperback") -> dict:
    manager = md_scout.ScoutManager()
    for place, source in enumerate(sources, start=1):
        manager.register_scout(source, priority=place)
    return manager.enrich(title, author, format=fmt)


def _credits(merged: dict) -> list[tuple[str, str]]:
    return [(c["name"], c["role"]) for c in merged["contributors"]]


def _dropped_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == md_scout.logger.name and r.levelno == logging.WARNING and "GH #399" in r.getMessage()
    ]


# --- the shapes the issue lists --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "author", "extra"),
    [
        pytest.param("Endurance", "Alfred Lansing", "Elena Grau", id="endurance_translator"),
        pytest.param("An Unwanted Guest", "Shari Lapena", "Jesús de la Torre", id="unwanted_guest_translator"),
        pytest.param("Some Book", "Ann Writer", "Olid;", id="junk_punctuation"),
    ],
)
def test_a_name_only_google_books_lists_is_not_stored(caplog, title, author, extra):
    hardcover = Source(HARDCOVER, title, [author], genres=["history"])
    google = Source(GOOGLE, title, [author, extra], description="From Google Books.", genres=["Biography"])
    open_library = Source(OPEN_LIBRARY, title, [author])

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        merged = _merge(title, author, hardcover, google, open_library)

    assert _credits(merged) == [(author, "Author")]
    # Only the name is left out: the record itself still counts and gives what it gives.
    assert merged["source_priority"] == [HARDCOVER, GOOGLE, OPEN_LIBRARY]
    assert merged["description"] == "From Google Books."
    assert sorted(merged["genres"]) == ["Biography", "history"]
    (line,) = _dropped_lines(caplog)
    assert repr(title) in line and "1 name" in line and repr(extra) in line and GOOGLE in line


def test_a_translator_hardcover_names_stays_a_translator_and_is_not_also_an_author():
    """ "One Day in the Life of Ivan Denisovich": Google Books and Open Library list the
    translator among the authors. Hardcover's own role for the person wins over the blanket
    "Author" of the sources without roles, even when both of those agree; and Open Library's
    capitalised, differently transliterated spelling of the author, which the merge's comparison
    does not see as the same person, is a name only one source lists."""
    title = "One Day in the Life of Ivan Denisovich"
    hardcover = Source(HARDCOVER, title, ["Aleksandr Solzhenitsyn", "H. T. Willetts"], roles=["Author", "Translator"])
    google = Source(GOOGLE, title, ["Aleksandr Solzhenitsyn", "H. T. Willetts"])
    open_library = Source(OPEN_LIBRARY, title, ["ALEXANDER SOLZHENITSYN", "Aleksandr Solzhenitsyn", "H.T. Willetts"])

    merged = _merge(title, "Aleksandr Solzhenitsyn", hardcover, google, open_library)

    assert _credits(merged) == [("Aleksandr Solzhenitsyn", "Author"), ("H. T. Willetts", "Translator")]
    assert merged["source_priority"] == [HARDCOVER, GOOGLE, OPEN_LIBRARY]


@pytest.mark.parametrize(
    ("asked", "variant", "source"),
    [
        pytest.param("Darrin Lunde", "Darrin P. Lunde", GOOGLE, id="lunde_middle_initial"),
        pytest.param("Earl Emerson", "Earl W. Emerson", OPEN_LIBRARY, id="emerson_middle_initial"),
    ],
)
def test_the_author_in_a_second_spelling_from_one_source_is_not_a_second_author(asked, variant, source):
    title = "A Book"
    merged = _merge(title, asked, Source(HARDCOVER, title, [asked]), Source(source, title, [variant]))

    assert _credits(merged) == [(asked, "Author")]


def test_residual_a_second_spelling_two_sources_list_is_still_a_second_author():
    """Not widened here (GH #399 keeps the merge's comparison): "Darrin P. Lunde" is not
    "Darrin Lunde" to it, so when two sources both list it, that is agreement."""
    title = "A Book"
    merged = _merge(
        title,
        "Darrin Lunde",
        Source(GOOGLE, title, ["Darrin P. Lunde"]),
        Source(OPEN_LIBRARY, title, ["Darrin P. Lunde"]),
    )

    assert _credits(merged) == [("Darrin Lunde", "Author"), ("Darrin P. Lunde", "Author")]


# --- the shapes recorded live ----------------------------------------------------------------------


def _google_volume(fixture: str, index: int) -> tuple[md_scout.GoogleBooksScout, str]:
    """The real Google Books scout answering with one recorded volume, and that volume's title."""
    recorded = json.loads((DATA / "scout_live" / f"{fixture}.json").read_text(encoding="utf-8"))
    answer = {**recorded["google_responses"][0]}
    answer["items"] = [answer["items"][index]]
    scout = md_scout.GoogleBooksScout(api_key="replayed")
    scout._make_request = lambda method, url, **kwargs: answer
    return scout, answer["items"][0]["volumeInfo"]["title"]


@pytest.mark.parametrize(
    ("fixture", "index", "author", "listed"),
    [
        pytest.param(
            "dungeon_crawler_carl",
            3,
            "Matt Dinniman",
            ["Matt Dinniman", "Aethon", "ACTUS"],
            id="publisher_aethon_actus",
        ),
        pytest.param("dungeon_crawler_carl", 2, "Matt Dinniman", ["Matt Dinniman", "Aethon"], id="publisher_aethon"),
        pytest.param("the_hobbit", 4, "J.R.R. Tolkien", ["J. R. R. Tolkien", "Nicol* Williamson"], id="narrator"),
    ],
)
def test_recorded_google_books_volumes_give_only_the_author(caplog, fixture, index, author, listed):
    """Recorded 2026-12-11: the volume lists a publisher (Aethon; ACTUS) or the cassette's
    narrator beside the author. Google Books was the only source to answer."""
    google, title = _google_volume(fixture, index)
    assert google.search(title, author)["contributors"] == [{"name": n, "role": "Author"} for n in listed]

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        merged = _merge(title, author, google, fmt="ebook")

    assert _credits(merged) == [(author, "Author")]
    assert merged["source_priority"] == [GOOGLE]
    (line,) = _dropped_lines(caplog)
    assert f"{len(listed) - 1} name" in line


def test_a_recorded_open_library_translator_is_not_stored():
    """Recorded 2026-12-13 (test/data/open_library/the_trial_paperback.json): the work "Franz
    Kafka : The Metamorphosis and the Trial" lists its translator, David Wyllie."""
    from agentic_librarian.scouts import open_library
    from agentic_librarian.scouts.open_library import OpenLibraryScout, _Gate

    recorded = json.loads((DATA / "open_library" / "the_trial_paperback.json").read_text(encoding="utf-8"))
    search, *rest = recorded["responses"]
    doc = search["body"]["docs"][2]
    assert doc["author_name"] == ["Franz Kafka", "David Wyllie"]
    queue = [{**search, "body": {**search["body"], "docs": [doc]}}, *rest]

    class Response:
        def __init__(self, status, body):
            self.status_code, self._body, self.headers = status, body, {}

        def json(self):
            return self._body

    scout = OpenLibraryScout(gate=_Gate(who=open_library.identity({}), min_interval=0.0))
    scout._send = lambda method, url, **kwargs: Response(queue[0]["status"], queue.pop(0)["body"])

    merged = _merge(doc["title"], "Franz Kafka", scout)

    assert _credits(merged) == [("Franz Kafka", "Author")]
    assert merged["source_priority"] == [OPEN_LIBRARY]


def test_a_name_one_source_lists_several_times_is_still_one_source(caplog):
    """Open Library's search lists one name four times beside the author on a recorded work
    (test/data/finding_scouts/open_library_ideas.json, "Miguel Marquès", recorded with a broken
    letter), and another name once."""
    title = "Ghost Soldiers"
    names = ["Hampton Sides", "Arthur Morey", "Miguel Marquès", "Miguel Marquès", "Miguel Marquès", "Miguel Marquès"]

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        merged = _merge(title, "Hampton Sides", Source(OPEN_LIBRARY, title, names))

    assert _credits(merged) == [("Hampton Sides", "Author")]
    (line,) = _dropped_lines(caplog)
    assert "2 name(s)" in line and line.count("Miguel") == 1


# --- what must not change --------------------------------------------------------------------------


def test_a_real_co_author_two_sources_without_roles_agree_on_is_kept(caplog):
    title = "Good Omens"
    google = Source(GOOGLE, title, ["Terry Pratchett", "Neil Gaiman"])
    open_library = Source(OPEN_LIBRARY, title, ["Neil  Gaiman", "Terry Pratchett"])

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        merged = _merge(title, "Terry Pratchett", google, open_library)

    assert _credits(merged) == [("Terry Pratchett", "Author"), ("Neil Gaiman", "Author")]
    assert _dropped_lines(caplog) == []


def test_agreement_counts_a_spelling_the_merge_already_calls_the_same_person():
    title = "The Book"
    google = Source(GOOGLE, title, ["Ann Writer", "C.G. Drews"])
    open_library = Source(OPEN_LIBRARY, title, ["Ann Writer", "CG Drews"])

    merged = _merge(title, "Ann Writer", google, open_library)

    assert _credits(merged) == [("Ann Writer", "Author"), ("C.G. Drews", "Author")]


def test_a_co_author_hardcover_names_as_author_is_kept_whoever_else_lists_them():
    title = "Good Omens"
    hardcover = Source(HARDCOVER, title, ["Terry Pratchett", "Neil Gaiman"])
    google = Source(GOOGLE, title, ["Terry Pratchett"])

    merged = _merge(title, "Terry Pratchett", hardcover, google)

    assert _credits(merged) == [("Terry Pratchett", "Author"), ("Neil Gaiman", "Author")]


def test_a_name_google_books_shares_with_hardcovers_author_credit_is_one_author():
    """Hardcover lists the co-author with the role Author, so Google Books' copy of the name is
    vouched for, and the merge keeps one spelling (the higher-priority source's)."""
    title = "Good Omens"
    google = Source(GOOGLE, title, ["Terry Pratchett", "Neil Gaiman"])
    hardcover = Source(HARDCOVER, title, ["Terry Pratchett", "Neil Gaiman"])

    merged = _merge(title, "Terry Pratchett", google, hardcover)

    assert _credits(merged) == [("Terry Pratchett", "Author"), ("Neil Gaiman", "Author")]


def test_a_hardcover_credit_with_no_role_counts_as_an_author():
    """The real scout reads a missing `contribution` as "Author" (Hardcover's search documents
    carry `contribution: null` for the main credit); such a credit is a role-carrying source's
    Author credit, so a co-author only Hardcover lists that way is kept."""
    scout = md_scout.HardcoverScout(api_key="replayed")
    book = {
        "title": "Good Omens",
        "contributions": [
            {"author": {"name": "Terry Pratchett"}, "contribution": None},
            {"author": {"name": "Neil Gaiman"}},
        ],
        "editions": [],
    }
    record = scout._book_to_metadata(book, "paperback")
    assert record["contributors"] == [
        {"name": "Terry Pratchett", "role": "Author"},
        {"name": "Neil Gaiman", "role": "Author"},
    ]

    hardcover = Source(HARDCOVER, "Good Omens", [c["name"] for c in record["contributors"]])
    hardcover.record["contributors"] = record["contributors"]

    assert _credits(_merge("Good Omens", "Terry Pratchett", hardcover)) == [
        ("Terry Pratchett", "Author"),
        ("Neil Gaiman", "Author"),
    ]


def test_roles_hardcover_gives_are_stored_as_before():
    title = "The Book"
    hardcover = Source(
        HARDCOVER,
        title,
        ["Ann Writer", "Ivy Drawer", "Tom Turner", "Ed Itor"],
        roles=["Author", "Illustrator", "Translator", "Editor"],
    )

    merged = _merge(title, "Ann Writer", hardcover)

    assert _credits(merged) == [
        ("Ann Writer", "Author"),
        ("Ivy Drawer", "Illustrator"),
        ("Tom Turner", "Translator"),
        ("Ed Itor", "Editor"),
    ]


def test_a_single_author_book_is_unchanged(caplog):
    title = "The Shadow of the Gods"
    sources = [Source(name, title, ["John Gwynne"]) for name in (HARDCOVER, GOOGLE, OPEN_LIBRARY)]

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        merged = _merge(title, "John Gwynne", *sources)

    assert _credits(merged) == [("John Gwynne", "Author")]
    assert _dropped_lines(caplog) == []


# --- the Author asked for ---------------------------------------------------------------------------


def test_the_author_asked_for_is_kept_when_a_single_source_without_roles_answers(caplog):
    """Only Google Books answered: its other names have no second source and are dropped; the
    Author asked for, which the record guard found on the record, stays."""
    title = "Endurance"
    google = Source(GOOGLE, title, ["Elena Grau", "Alfred Lansing"])

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        merged = _merge(title, "Alfred Lansing", google)

    assert _credits(merged) == [("Alfred Lansing", "Author")]
    (line,) = _dropped_lines(caplog)
    assert repr("Elena Grau") in line and "1 name" in line


def test_the_author_asked_for_is_kept_even_when_only_that_source_names_them():
    """The Cinder canary (recorded): asked under a publisher's name, Google Books' volume that
    lists only that name is accepted, and the name asked for is stored as before. Whether the
    credit is right is the record guard's and the completion pass's question, not this rule's."""
    google, title = _google_volume("cinder_the_lunar_chronicles_1", 0)

    merged = _merge(title, "Perfection Learning Corporation", google, fmt="ebook")

    assert _credits(merged) == [("Perfection Learning Corporation", "Author")]
    assert merged["source_priority"] == [GOOGLE]


def test_a_dropped_name_is_not_stored_under_another_role():
    title = "The Book"
    google = Source(GOOGLE, title, ["Ann Writer", "Some Reader"], roles=["Author", "Narrator"])

    merged = _merge(title, "Ann Writer", google)

    assert _credits(merged) == [("Ann Writer", "Author")]
