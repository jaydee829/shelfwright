"""GH #201: before an ISBN is stored, a second source says what book it is.

The rule is in scouts/isbn_check.py: two sources agreeing is trusted with no call; otherwise a
source that did not supply the ISBN looks it up, and its answer is judged with the record
guard. Confirmed is stored, refuted is dropped, and an ISBN nobody else can speak to is kept as
it was before this check. These tests cover the decision, the merge it feeds (compared as whole
dicts: the check must change the ISBN and nothing else), Google Books' lookup, and the real
Open Library scout confirming and refuting through a real ScoutManager."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from agentic_librarian.scouts import isbn_check
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts.metadata_scout import SourceUnavailableError
from agentic_librarian.scouts.open_library import OpenLibraryScout, _Gate

TITLE, AUTHOR = "Cinder (The Lunar Chronicles, #1)", "Marissa Meyer"
ISBN_A, ISBN_B = "9780000000011", "9780000000022"
THE_BOOK = {"title": "Cinder", "contributors": [{"name": AUTHOR, "role": "Author"}]}
ANOTHER_BOOK = {"title": "Scarlet", "contributors": [{"name": AUTHOR, "role": "Author"}]}
OL_FIXTURES = Path(__file__).resolve().parents[1] / "data" / "open_library"


class Verifier(md_scout.BaseScout):
    """A source that answers ISBN lookups from a table; counts what it was asked."""

    def __init__(self, name: str, order: int, answers: dict | None = None, error: Exception | None = None):
        super().__init__()
        self.source_name = name
        self.isbn_lookup_order = order
        self.answers = answers or {}
        self.error = error
        self.asked: list[str] = []

    def search(self, title, author, **kwargs):
        return {}

    def lookup_isbn(self, isbn):
        self.asked.append(isbn)
        if self.error:
            raise self.error
        return self.answers.get(isbn)


def _check(candidates, *verifiers, **kwargs) -> isbn_check.Decision:
    return isbn_check.cross_check(candidates, list(verifiers), title=TITLE, author=AUTHOR, **kwargs)


# --- the decision -------------------------------------------------------------------------------


def test_two_sources_agreeing_is_trusted_without_a_lookup():
    ol = Verifier("OpenLibraryScout", 0, {ISBN_B: THE_BOOK})

    decision = _check([(ISBN_A, "HardcoverScout"), (ISBN_B, "GoogleBooksScout"), (ISBN_B, "OpenLibraryScout")], ol)

    assert decision == isbn_check.Decision(ISBN_B, isbn_check.AGREED, 0)
    assert ol.asked == []


def test_confirmed_by_a_source_that_did_not_supply_it():
    ol = Verifier("OpenLibraryScout", 0, {ISBN_A: THE_BOOK})
    google = Verifier("GoogleBooksScout", 1, {ISBN_A: THE_BOOK})

    decision = _check([(ISBN_A, "HardcoverScout")], google, ol)

    assert decision == isbn_check.Decision(ISBN_A, isbn_check.CONFIRMED, 1)
    assert (ol.asked, google.asked) == ([ISBN_A], [])  # Open Library first, whatever the list order


def test_the_supplier_is_never_asked_about_its_own_isbn():
    ol = Verifier("OpenLibraryScout", 0, {ISBN_A: THE_BOOK})
    google = Verifier("GoogleBooksScout", 1, {ISBN_A: THE_BOOK})

    decision = _check([(ISBN_A, "OpenLibraryScout")], ol, google)

    assert (decision.status, ol.asked, google.asked) == (isbn_check.CONFIRMED, [], [ISBN_A])


def test_refuted_is_dropped_and_the_next_sources_isbn_is_checked(caplog):
    ol = Verifier("OpenLibraryScout", 0, {ISBN_A: ANOTHER_BOOK, ISBN_B: THE_BOOK})

    with caplog.at_level(logging.WARNING):
        decision = _check([(ISBN_A, "HardcoverScout"), (ISBN_B, "GoogleBooksScout")], ol)

    assert decision == isbn_check.Decision(ISBN_B, isbn_check.CONFIRMED, 2, (ISBN_A,))
    assert f"ISBN {ISBN_A} from ['HardcoverScout'] dropped (title:" in caplog.text
    assert "'Scarlet'" in caplog.text


def test_every_candidate_refuted_stores_none():
    ol = Verifier("OpenLibraryScout", 0, {ISBN_A: ANOTHER_BOOK})

    assert _check([(ISBN_A, "HardcoverScout")], ol) == isbn_check.Decision(None, isbn_check.NONE, 1, (ISBN_A,))


@pytest.mark.parametrize(
    ("ol", "google", "lookups"),
    [
        pytest.param({}, {}, 2, id="no_source_has_a_record"),
        pytest.param(SourceUnavailableError("timeout"), {}, 2, id="open_library_down"),
        pytest.param(RuntimeError("unexpected"), SourceUnavailableError("429"), 2, id="both_fail"),
    ],
)
def test_an_isbn_nobody_else_can_speak_to_is_kept_unconfirmed(ol, google, lookups, caplog):
    def verifier(name, order, spec):
        return Verifier(name, order, error=spec) if isinstance(spec, Exception) else Verifier(name, order, spec)

    with caplog.at_level(logging.INFO):
        decision = _check(
            [(ISBN_A, "HardcoverScout")], verifier("OpenLibraryScout", 0, ol), verifier("GoogleBooksScout", 1, google)
        )

    assert decision == isbn_check.Decision(ISBN_A, isbn_check.UNCONFIRMED, lookups)
    assert f"ISBN {ISBN_A} from ['HardcoverScout'] kept unconfirmed" in caplog.text


def test_no_verifier_at_all_keeps_the_isbn():
    assert _check([(ISBN_A, "HardcoverScout")]) == isbn_check.Decision(ISBN_A, isbn_check.UNCONFIRMED, 0)


def test_a_weak_subtitle_answer_is_not_a_refutation():
    """The ISBN resolves to "Cinder: Book One" with no author listed: the guard would refuse
    such a subtitle match for want of evidence, which is not evidence of another book."""
    weak = {"title": "Cinder: Something Else Entirely"}
    ol = Verifier("OpenLibraryScout", 0, {ISBN_A: weak})
    google = Verifier("GoogleBooksScout", 1, {})

    decision = _check([(ISBN_A, "HardcoverScout")], ol, google)

    assert decision == isbn_check.Decision(ISBN_A, isbn_check.UNCONFIRMED, 2)
    assert google.asked == [ISBN_A]  # asked on, in case it can confirm


def test_lookups_stop_at_the_budget():
    ol = Verifier("OpenLibraryScout", 0, {ISBN_A: ANOTHER_BOOK})
    google = Verifier("GoogleBooksScout", 1, {})
    third = Verifier("ThirdScout", 2, {ISBN_B: ANOTHER_BOOK})

    decision = _check([(ISBN_A, "HardcoverScout"), (ISBN_B, "HardcoverScout2")], ol, google, third)

    # ISBN_A refuted by the first lookup; ISBN_B gets one (Open Library has nothing), then
    # the budget of two is spent and ISBN_B is kept unconfirmed. The third is never asked.
    assert decision == isbn_check.Decision(ISBN_B, isbn_check.UNCONFIRMED, 2, (ISBN_A,))
    assert third.asked == []


def test_an_audiobook_isbn_is_not_looked_up_where_no_audiobook_is_held():
    """Google Books has no audiobook volumes: asking it about an audiobook's ISBN always
    answers "no record" and spends its daily quota (audiobook-heavy Libby imports)."""
    ol = Verifier("OpenLibraryScout", 0, {})
    google = Verifier("GoogleBooksScout", 1, {ISBN_A: THE_BOOK})
    google.isbn_lookup_skips_audio = True

    audio = _check([(ISBN_A, "HardcoverScout")], ol, google, fmt="audiobook")
    print_book = _check([(ISBN_A, "HardcoverScout")], ol, google, fmt="paperback")

    assert audio == isbn_check.Decision(ISBN_A, isbn_check.UNCONFIRMED, 1)
    assert print_book == isbn_check.Decision(ISBN_A, isbn_check.CONFIRMED, 2)
    assert google.asked == [ISBN_A]  # once, for the paperback


def test_google_books_skips_audiobook_lookups_and_open_library_does_not():
    assert md_scout.GoogleBooksScout.isbn_lookup_skips_audio is True
    assert OpenLibraryScout.isbn_lookup_skips_audio is False


def test_the_merge_passes_the_format_to_the_cross_check():
    hardcover = Catalog("HardcoverScout", HARDCOVER_RECORD)
    google = Catalog("GoogleBooksScout", {}, order=1, answers={ISBN_A: THE_BOOK})
    google.isbn_lookup_skips_audio = True
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)
    manager.register_scout(google, priority=2)

    merged = manager.enrich(TITLE, AUTHOR, format="audiobook")

    assert merged["isbn_13"] == ISBN_A
    assert google.asked == []


def test_nothing_to_check():
    assert _check([]) == isbn_check.Decision(None, isbn_check.NONE, 0)


@pytest.mark.parametrize(
    ("record", "outcome", "reason"),
    [
        pytest.param(THE_BOOK, isbn_check.CONFIRMED, None, id="same_title"),
        pytest.param(
            {**THE_BOOK, "title": "Cinder", "subtitle": "Book One of the Lunar Chronicles"},
            isbn_check.CONFIRMED,
            None,
            id="series_label",
        ),
        pytest.param(
            {
                "title": "Cinder (Turtleback School & Library Binding Edition) (Lunar Chronicles)",
                "alternative_titles": ["Cinder"],
            },
            isbn_check.CONFIRMED,
            None,
            id="odd_edition_title_answered_by_the_work_title",
        ),
        pytest.param({**THE_BOOK, "subtitle": "Chapters 1-5"}, isbn_check.REFUTED, "derivative:", id="excerpt"),
        pytest.param(ANOTHER_BOOK, isbn_check.REFUTED, "title:", id="another_title"),
        pytest.param(
            # Same title, another listed name: a pen name, a spacing ("Casual Farmer" for
            # "Casualfarmer"), a translator listed alone. Not evidence of another book.
            {"title": "Cinder", "contributors": [{"name": "Someone Else"}]},
            isbn_check.UNKNOWN,
            "author:",
            id="another_author_is_not_a_refutation",
        ),
        pytest.param(
            {"title": "Cinder: A Different Subtitle"}, isbn_check.UNKNOWN, "subtitle match:", id="weak_subtitle"
        ),
        pytest.param({"title": None}, isbn_check.UNKNOWN, "title: the record has none", id="no_title"),
    ],
)
def test_judge_lookup(record, outcome, reason):
    got, why = isbn_check.judge_lookup(record, title=TITLE, author=AUTHOR)

    assert got == outcome
    assert (why is None) if reason is None else why.startswith(reason)


@pytest.mark.parametrize(
    ("title", "record"),
    [
        pytest.param(
            "Mistborn (Mistborn, #1)",
            {"title": "Mistborn", "subtitle": "The Final Empire", "contributors": [{"name": "Brandon Sanderson"}]},
            id="subtitle_behind_a_goodreads_parenthetical",
        ),
        pytest.param(
            "The Hobbit (Middle-earth Universe)",
            {"title": "The Hobbit, or There and Back Again", "contributors": [{"name": "J.R.R. Tolkien"}]},
            id="or_subtitle_behind_a_parenthetical",
        ),
    ],
)
def test_a_goodreads_parenthetical_does_not_refute_the_book(title, record):
    author = record["contributors"][0]["name"]

    assert isbn_check.judge_lookup(record, title=title, author=author) == (isbn_check.CONFIRMED, None)


@pytest.mark.parametrize(
    ("title", "also", "lookup_title", "lookup_subtitle"),
    [
        pytest.param("Cinder", [], "The Lunar Chronicles: Cinder", None, id="series_name_in_front"),
        pytest.param(
            "The Fellowship of the Ring",
            [],
            "The Lord of the Rings: The Fellowship of the Ring",
            None,
            id="saga_prefix",
        ),
        pytest.param(
            "Mistborn", ["Mistborn: The Final Empire"], "The Final Empire: Mistborn Book One", None, id="inverted"
        ),
        pytest.param("Dune", [], "Frank Herbert's Dune", None, id="possessive_author_prefix"),
        pytest.param("Red Rising", [], "Red Rising", "With Bonus Excerpt", id="bonus_excerpt"),
        pytest.param(
            "Golden Son",
            [],
            "Golden Son",
            "Book II of the Red Rising Saga (includes a preview of Morning Star)",
            id="includes_a_preview",
        ),
    ],
)
def test_noisy_edition_titles_of_the_book_are_not_refutations(title, also, lookup_title, lookup_subtitle):
    """Adversarial review, PR #216: a lookup source's edition titles are noisier than search
    records, and a refutation drops a correct ISBN. A title that holds the book's title as a
    run of words, with the same numbers, is at worst unconfirmed; a marketing note about a
    bonus excerpt or preview does not make the book a derivative."""
    record = {"title": lookup_title, "subtitle": lookup_subtitle, "contributors": [{"name": AUTHOR}]}

    assert isbn_check.judge_lookup(record, title=title, author=AUTHOR, also=also)[0] != isbn_check.REFUTED


@pytest.mark.parametrize(
    ("title", "lookup_title", "lookup_subtitle", "reason"),
    [
        pytest.param("Beware of Chicken", "Beware of Chicken 2", None, "title:", id="the_sequel"),
        pytest.param("Beware of Chicken 2", "Beware of Chicken", None, "title:", id="the_opener"),
        pytest.param("Cinder", "Scarlet", None, "title:", id="another_book"),
        pytest.param("Cinder", "Cinder", "Chapters 1-5", "derivative:", id="an_excerpt_edition"),
        pytest.param("Cinder", "Cinder: Spark Notes", None, "derivative:", id="a_study_guide"),
        pytest.param("Cinder", "The Lunar Chronicles Boxed Set", "Cinder, Scarlet, Cress", "derivative:", id="a_set"),
    ],
)
def test_true_refutations_still_drop(title, lookup_title, lookup_subtitle, reason):
    record = {"title": lookup_title, "subtitle": lookup_subtitle, "contributors": [{"name": AUTHOR}]}

    outcome, why = isbn_check.judge_lookup(record, title=title, author=AUTHOR)

    assert outcome == isbn_check.REFUTED and why.startswith(reason)


def test_a_verifier_that_skipped_itself_ends_the_lookups_for_that_isbn():
    """Adversarial review, PR #216: during a bulk import Open Library's own pacing skips most
    lookups; falling through to Google Books would spend its daily quota, which the fast
    pass's searches need, on about one call per book."""
    ol = Verifier("OpenLibraryScout", 0, error=md_scout.SourceSkippedError("next turn is 3.0s away"))
    google = Verifier("GoogleBooksScout", 1, {ISBN_A: THE_BOOK})

    decision = _check([(ISBN_A, "HardcoverScout")], ol, google)

    assert decision == isbn_check.Decision(ISBN_A, isbn_check.UNCONFIRMED, 1)
    assert google.asked == []


def test_a_verifier_that_failed_still_hands_over_to_the_next():
    ol = Verifier("OpenLibraryScout", 0, error=SourceUnavailableError("HTTP 503"))
    google = Verifier("GoogleBooksScout", 1, {ISBN_A: THE_BOOK})

    assert _check([(ISBN_A, "HardcoverScout")], ol, google).status == isbn_check.CONFIRMED


def test_the_suppliers_own_title_for_the_book_answers_too():
    """Live #197 case: asked "Harry Potter and the Sorcerer's Stone", Hardcover's accepted
    record is "... the Philosopher's Stone" (by its alternative title) and supplies the UK
    ebook's ISBN, which any other source files under "Philosopher's Stone". That is not
    another book."""
    asked = "Harry Potter and the Sorcerer's Stone"
    record = {"title": "Harry Potter and the Philosopher's Stone", "contributors": [{"name": "J.K. Rowling"}]}

    assert isbn_check.judge_lookup(record, title=asked, author="J.K. Rowling")[0] == isbn_check.REFUTED
    assert isbn_check.judge_lookup(
        record, title=asked, author="J.K. Rowling", also=["Harry Potter and the Philosopher's Stone"]
    ) == (isbn_check.CONFIRMED, None)


def test_the_merge_lends_the_accepted_records_titles_to_the_cross_check():
    asked = "Harry Potter and the Sorcerer's Stone"
    hardcover_record = {
        "title": "Harry Potter and the Philosopher's Stone",
        "alternative_titles": [asked],
        "contributors": [{"name": "J.K. Rowling", "role": "Author"}],
        "isbn_13": ISBN_A,
    }
    ol = Catalog(
        "OpenLibraryScout",
        {},
        order=0,
        answers={
            ISBN_A: {"title": "Harry Potter and the Philosopher's Stone", "contributors": [{"name": "J. K. Rowling"}]}
        },
    )
    manager = md_scout.ScoutManager()
    manager.register_scout(Catalog("HardcoverScout", hardcover_record), priority=1)
    manager.register_scout(ol, priority=2)

    merged = manager.enrich(asked, "J.K. Rowling", format="ebook")

    assert merged["isbn_13"] == ISBN_A
    assert ol.asked == [ISBN_A]


# --- the merge ------------------------------------------------------------------------------------


class Catalog(md_scout.BaseScout):
    catalog_record = True

    def __init__(self, name: str, record: dict, order: int | None = None, answers: dict | None = None):
        super().__init__()
        self.source_name = name
        self.record = record
        self.isbn_lookup_order = order
        self.answers = answers or {}
        self.asked: list[str] = []

    def search(self, title, author, **kwargs):
        return dict(self.record)

    def lookup_isbn(self, isbn):
        self.asked.append(isbn)
        return self.answers.get(isbn)


HARDCOVER_RECORD = {
    "title": "Cinder",
    "contributors": [{"name": AUTHOR, "role": "Author"}],
    "isbn_13": ISBN_A,
    "page_count": 400,
    "description": "A cyborg.",
    "genres": {"young-adult"},
    "moods": {"adventurous"},
    "publication_date": "2012-01-03",
    "original_publication_date": "2012-01-03",
}


def _merged(isbn: str | None, sources: list[str]) -> dict:
    merged = {
        "title": "Cinder",
        "contributors": [{"name": AUTHOR, "role": "Author"}],
        "genres": ["young-adult"],
        "moods": ["adventurous"],
        "source_priority": sources,
        "narrator_names": [],
        "narrator_source": None,
        "enriched_tropes": [],
        "page_count": 400,
        "description": "A cyborg.",
        "publication_date": "2012-01-03",
        "original_publication_year": 2012,
    }
    if isbn:
        merged["isbn_13"] = isbn
    return merged


def _enrich(*scouts: md_scout.BaseScout) -> dict:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager.enrich(TITLE, AUTHOR, format="paperback")


@pytest.mark.parametrize(
    ("answers", "expected_isbn"),
    [
        pytest.param({ISBN_A: THE_BOOK}, ISBN_A, id="confirmed"),
        pytest.param({}, ISBN_A, id="unconfirmed_kept"),
        pytest.param({ISBN_A: ANOTHER_BOOK}, None, id="refuted_dropped"),
    ],
)
def test_the_cross_check_changes_the_isbn_and_nothing_else(answers, expected_isbn):
    hardcover = Catalog("HardcoverScout", HARDCOVER_RECORD)
    ol = Catalog("OpenLibraryScout", {}, order=0, answers=answers)

    merged = _enrich(hardcover, ol)

    assert merged == _merged(expected_isbn, ["HardcoverScout"])
    assert ol.asked == [ISBN_A]


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        pytest.param("R.F. Kuang", "R. F. Kuang", ["R.F. Kuang"], id="initials_spacing"),
        pytest.param("J.K. Rowling", "J. K. ROWLING", ["J.K. Rowling"], id="case_and_spacing"),
        # Another name to the merge's comparison, which only Open Library lists: since GH #399
        # it needs a second source to be an Author.
        pytest.param("Dennis Taylor", "Dennis E. Taylor", ["Dennis Taylor"], id="another_name"),
    ],
)
def test_one_person_spelled_two_ways_is_one_contributor(first, second, expected):
    """Adversarial review, PR #216: Open Library spells "R. F. Kuang" where Hardcover and the
    reader write "R.F. Kuang"; persist would create a second author row and link."""
    hardcover = Catalog("HardcoverScout", {**HARDCOVER_RECORD, "contributors": [{"name": first, "role": "Author"}]})
    ol = Catalog("OpenLibraryScout", {**HARDCOVER_RECORD, "contributors": [{"name": second, "role": "Author"}]})
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)
    manager.register_scout(ol, priority=2)

    merged = manager.enrich("Cinder", first, format="paperback")

    assert merged["contributors"] == [{"name": name, "role": "Author"} for name in expected]


def test_an_accepted_records_respelled_author_is_not_a_second_author_of_the_row():
    """Independent review of PR #320. The guard now accepts a record whose author is the one
    asked for in another spelling, and the merge compared contributors by their words only:
    the row carried "CG Drews" AND "C.G. Drews" as Authors. The first spelling held is
    kept: the one asked for (what the lookup and persist find the work and its author row
    by), then the higher-priority source's."""
    hardcover = Catalog(
        "HardcoverScout",
        {
            **HARDCOVER_RECORD,
            "contributors": [
                {"name": "C.G. Drews", "role": "Author"},
                {"name": "MK Lee", "role": "Illustrator"},
                {"name": "C.G. Drews", "role": "Illustrator"},  # another role is another credit
                {"name": "J. O. Walton", "role": "Author"},  # not "Jo Walton" to the merge
            ],
        },
    )
    ol = Catalog(
        "OpenLibraryScout",
        {
            **HARDCOVER_RECORD,
            "contributors": [
                {"name": "C. G. Drews", "role": "Author"},
                {"name": "M. K. Lee", "role": "Illustrator"},
                # Not "J. O. Walton" to the merge, and only Open Library lists it (GH #399).
                {"name": "Jo Walton", "role": "Author"},
            ],
        },
    )
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)
    manager.register_scout(ol, priority=2)

    merged = manager.enrich("Cinder", "CG Drews", format="paperback")

    assert merged["source_priority"] == ["HardcoverScout", "OpenLibraryScout"]
    assert merged["contributors"] == [
        {"name": "CG Drews", "role": "Author"},
        {"name": "MK Lee", "role": "Illustrator"},
        {"name": "C.G. Drews", "role": "Illustrator"},
        {"name": "J. O. Walton", "role": "Author"},
    ]


def test_agreeing_sources_need_no_lookup_and_their_isbn_is_stored():
    hardcover = Catalog("HardcoverScout", HARDCOVER_RECORD)
    google = Catalog(
        "GoogleBooksScout", {**HARDCOVER_RECORD, "page_count": 999}, order=1, answers={ISBN_A: ANOTHER_BOOK}
    )

    merged = _enrich(hardcover, google)

    assert merged == _merged(ISBN_A, ["HardcoverScout", "GoogleBooksScout"])
    assert google.asked == []


def test_a_refuted_first_isbn_gives_way_to_the_next_sources():
    hardcover = Catalog("HardcoverScout", HARDCOVER_RECORD)
    google = Catalog(
        "GoogleBooksScout", {**HARDCOVER_RECORD, "isbn_13": ISBN_B}, order=1, answers={ISBN_A: ANOTHER_BOOK}
    )
    ol = Catalog("OpenLibraryScout", {}, order=0, answers={ISBN_A: ANOTHER_BOOK, ISBN_B: THE_BOOK})

    merged = _enrich(hardcover, google, ol)

    assert merged == _merged(ISBN_B, ["HardcoverScout", "GoogleBooksScout"])


def test_a_discarded_records_isbn_is_never_a_candidate():
    """The record guard runs first: another book's record supplies nothing, so its ISBN is
    neither stored nor looked up."""
    other = Catalog("HardcoverScout", {**HARDCOVER_RECORD, "title": "Scarlet", "isbn_13": ISBN_B})
    google = Catalog("GoogleBooksScout", HARDCOVER_RECORD, order=1)
    ol = Catalog("OpenLibraryScout", {}, order=0, answers={ISBN_A: THE_BOOK})

    merged = _enrich(other, google, ol)

    assert merged == _merged(ISBN_A, ["GoogleBooksScout"])
    assert ol.asked == [ISBN_A]


def test_nothing_found_sends_no_lookup():
    ol = Catalog("OpenLibraryScout", {}, order=0, answers={ISBN_A: THE_BOOK})

    assert _enrich(Catalog("HardcoverScout", {}), ol) == {}
    assert ol.asked == []


# --- Google Books' lookup --------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int, body: object = None):
        self.status_code = status_code
        self._body = body
        self.headers = {}

    def json(self):
        return self._body


def _google(status: int, body: object = None, key: str | None = "key") -> tuple[md_scout.GoogleBooksScout, list]:
    scout = md_scout.GoogleBooksScout(api_key=key)
    sent = []

    def send(method, url, **kwargs):
        sent.append((method, url, kwargs.get("params")))
        return FakeResponse(status, body)

    scout._send = send
    return scout, sent


def _volume(title: str, isbn: str, authors: list[str], subtitle: str | None = None) -> dict:
    info = {"title": title, "authors": authors, "industryIdentifiers": [{"type": "ISBN_13", "identifier": isbn}]}
    if subtitle:
        info["subtitle"] = subtitle
    return {"volumeInfo": info}


def test_google_lookup_returns_the_volume_that_lists_the_isbn():
    body = {
        "items": [
            _volume("Cinder: Chapters 1-5", "9781466805880", [AUTHOR]),
            _volume("Cinder", "9781466800113", [AUTHOR], subtitle="Book One of the Lunar Chronicles"),
        ]
    }
    scout, sent = _google(200, body)

    assert scout.lookup_isbn("9781466800113") == {
        "title": "Cinder",
        "subtitle": "Book One of the Lunar Chronicles",
        "contributors": [{"name": AUTHOR, "role": "Author"}],
    }
    assert sent == [
        (
            "GET",
            "https://www.googleapis.com/books/v1/volumes",
            {"q": "isbn:9781466800113", "maxResults": 3, "key": "key"},
        )
    ]


@pytest.mark.parametrize(
    ("status", "body"),
    [
        pytest.param(200, {"totalItems": 0}, id="no_items"),
        pytest.param(200, {"items": [_volume("Cinder", "9780000000099", [AUTHOR])]}, id="only_another_isbn"),
        pytest.param(404, None, id="not_found"),
    ],
)
def test_google_lookup_without_the_isbn_is_no_record(status, body):
    scout, _sent = _google(status, body)

    assert scout.lookup_isbn("9781466800113") is None


@pytest.mark.parametrize("status", [429, 500, 403])
def test_google_lookup_failure_is_unavailable(status):
    scout, _sent = _google(status, {"error": {}})

    with pytest.raises(SourceUnavailableError, match=f"HTTP {status}"):
        scout.lookup_isbn("9781466800113")


def test_google_lookup_without_a_key_sends_none(monkeypatch):
    monkeypatch.delenv("GOOGLE_BOOKS_API_KEY", raising=False)  # the scout falls back to it
    scout, sent = _google(200, {}, key=None)

    scout.lookup_isbn("9781466800113")

    assert sorted(sent[0][2]) == ["maxResults", "q"]


def test_only_open_library_and_google_books_look_isbns_up():
    assert OpenLibraryScout.isbn_lookup_order < md_scout.GoogleBooksScout.isbn_lookup_order
    assert md_scout.HardcoverScout.isbn_lookup_order is None
    assert md_scout.BaseScout.isbn_lookup_order is None


# --- the real Open Library scout through a real ScoutManager ---------------------------------------


def _ol_replaying(name: str) -> OpenLibraryScout:
    fixture = json.loads((OL_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    queue = list(fixture["responses"])
    scout = OpenLibraryScout(gate=_Gate(min_interval=0.0))

    def send(method, url, **kwargs):
        if url.endswith("/search.json") and "isbn" not in (kwargs.get("params") or {}):
            return FakeResponse(200, {"docs": []})  # its own search finds nothing here
        response = queue.pop(0)
        assert kwargs.get("params") == response["params"]
        return FakeResponse(response["status"], response["body"])

    scout._send = send
    return scout


@pytest.mark.parametrize(
    ("fixture", "isbn", "expected"),
    [
        pytest.param("isbn_cinder_ebook", "9781466800113", "9781466800113", id="open_library_confirms"),
        pytest.param("isbn_cinder_excerpt", "9781466805880", None, id="open_library_files_it_under_an_excerpt"),
    ],
)
def test_open_library_cross_checks_another_sources_isbn(fixture, isbn, expected):
    hardcover = Catalog("HardcoverScout", {**HARDCOVER_RECORD, "isbn_13": isbn})

    merged = _enrich(hardcover, _ol_replaying(fixture))

    assert merged == _merged(expected, ["HardcoverScout"])


@pytest.mark.parametrize(
    ("record", "author"),
    [
        pytest.param(
            {"title": "Saga 2: Origins", "contributors": [{"name": "Ann Author"}]}, "Ann Author", id="same_author"
        ),
        pytest.param(
            {"title": "Saga 2: Origins", "contributors": [{"name": "Bob Other"}]}, "Ann Author", id="other_author"
        ),
    ],
)
def test_a_record_that_puts_a_name_in_front_of_the_title_is_still_another_book_without_series_proof(record, author):
    """PR #331 review: the series-in-front tier (GH #230) needs the source to list the name
    in front as the record's series. An ISBN lookup's record carries no series, so "Saga 2:
    Origins" asked as "Origins" is refuted as another book, as before that tier existed."""
    verdict, reason = isbn_check.judge_lookup(record, title="Origins", author=author)
    assert (verdict, reason) == ("refuted", "title: it is another book's")
