"""The title a book is stored under (GH #300, ADR-129): a new book loses the series label its links carry, and
the lookup, which used to tell two volumes apart by their labels, asks the links.

Pure, or over a session that answers each statement from a small catalog. The statements run against Postgres
in test/integration/test_retitle_db.py. Real books; made-up ones where a case needs an exact shape."""

from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import SAWarning

from agentic_librarian.enrichment import alternative_titles, two_phase
from agentic_librarian.etl import persist
from agentic_librarian.series import stored_title
from agentic_librarian.series.display import LinkRow, label_says_another_volume
from agentic_librarian.series.names import series_key
from agentic_librarian.series.service import links_can_be_read as _readable  # the autouse fixture replaces it

WING, OTHER = UUID(int=1), UUID(int=2)
YARROS, SECOND_NAME = UUID(int=11), UUID(int=12)
LABELLED = "Fourth Wing (The Empyrean, #1)"


def _link(name: str, position=None, end=None, *, work: UUID = WING, **more) -> LinkRow:
    values = {
        "work_id": work,
        "series_id": uuid4(),
        "name": name,
        "match_key": series_key(name),
        "alias_keys": [],
        "main_books": 5,
        "position": None if position is None else Decimal(position),
        "position_end": None if end is None else Decimal(end),
        "is_compilation": end is not None,
    }
    return LinkRow(**{**values, **more})


class _Rows(list):
    def all(self):
        return list(self)

    def scalars(self):
        return [row[0] for row in self]


class _Session:
    """Answers the statements of the lookup and of the links read from a catalog of
    `{work id: (title, [credited names], [links])}`; keeps what was asked."""

    def __init__(self, works: dict[UUID, tuple[str, list[str], list[LinkRow]]]):
        self.works = works
        names = dict.fromkeys(name for _title, credited, _links in works.values() for name in credited)
        self.authors = {name: UUID(int=100 + index) for index, name in enumerate(names)}
        self.asked: list[str] = []
        # A database without the table of alternative titles (GH #373): the lookup as before it; the table's
        # rows are test_alternative_titles_lookup.py's.
        self.info = {alternative_titles.READABLE: False}

    def execute(self, statement, _params=None):
        sql = " ".join(str(statement).split())
        values = [
            v for value in statement.compile().params.values() for v in (value if isinstance(value, list) else [value])
        ]
        if "FROM work_series" in sql:
            self.asked.append("links")
            return _Rows(link for work, (_t, _c, links) in self.works.items() if work in values for link in links)
        if "works.title" in sql:
            self.asked.append("works")
            return _Rows(
                (work, title, name)
                for work, (title, credited, _links) in self.works.items()
                for name in credited
                if self.authors[name] in values
            )
        if "work_contributors.work_id" in sql:
            self.asked.append("credits")
            return _Rows((name,) for work in self.works if work in values for name in self.works[work][1])
        self.asked.append("authors")
        return _Rows((author_id, name) for name, author_id in self.authors.items())

    def flush(self):
        self.asked.append("flush")

    @contextmanager
    def begin_nested(self):
        yield


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    there = SimpleNamespace(exist=True)
    monkeypatch.setattr(two_phase.series_service, "links_can_be_read", lambda session: there.exist)
    return there


# --- a new book's title --------------------------------------------------------------------------------


def _shortened(title: str, links: list[LinkRow], *others: tuple[UUID, str, list[str]], credits=("Rebecca Yarros",)):
    session = _Session({WING: (title, list(credits), links), **{w: (t, names, []) for w, t, names in others}})
    work = SimpleNamespace(id=WING, title=title)
    changed = stored_title.shorten_new_title(session, work)
    assert changed == (work.title != title)
    return work.title, session


def test_a_new_book_loses_the_label_its_links_carry():
    title, session = _shortened(LABELLED, [_link("The Empyrean", "1")])
    assert title == "Fourth Wing"
    assert "flush" in session.asked


def test_the_new_title_has_no_space_too_many():
    assert _shortened(" Terms and  Conditions  (Dreamland Billionaires, #2)", [_link("Dreamland Billionaires", "2")])[
        0
    ] == ("Terms and Conditions")


def test_a_new_title_loses_a_zero_width_space_and_a_byte_order_mark():
    assert _shortened("﻿Fourth ​Wing (The Empyrean, #1)", [_link("The Empyrean", "1")])[0] == "Fourth Wing"
    assert stored_title.tidy("Out‍lander") == "Out‍lander"  # other format characters stay


def test_persist_stores_a_new_book_without_them(monkeypatch):
    """Also a book whose title keeps its label, or that has no series at all."""
    assert persist.stored_form("The ​Crown (Blood and Ash, #3)﻿") == "The Crown (Blood and Ash, #3)"
    assert persist.stored_form("  Outlander ") == "  Outlander "  # spaces are the retitle's to take


@pytest.mark.parametrize(
    ("title", "links"),
    [
        pytest.param(LABELLED, [], id="no link was stored"),
        pytest.param(LABELLED, [_link("The Empyrean", "2")], id="another number"),
        pytest.param(LABELLED, [_link("Another Series", "1")], id="another series"),
        pytest.param("Guards! Guards! (Discworld, #8; City Watch, #1)", [_link("Discworld", "8")], id="half a label"),
        pytest.param("Saga (Saga, #2)", [_link("Saga", "2")], id="it would name volume one"),
    ],
)
def test_a_new_book_whose_label_is_not_stored_whole_keeps_its_title_as_written(title, links):
    assert _shortened(title, links)[0] == title


def test_a_new_book_keeps_its_label_when_its_author_already_has_the_bare_title():
    """Two sets of one series: bare, they would be one book to every rule that goes by title and author."""
    links, title = [_link("Sword of Truth", "4", "6")], "Omnibus (Sword of Truth, #4-6)"
    assert _shortened(title, links, (OTHER, "Omnibus", ["Rebecca Yarros"]))[0] == title
    assert _shortened(title, links, (OTHER, "Omnibus (Sword of Truth, #1-3)", ["REBECCA YARROS"]))[0] == title
    # Somebody else's book of that title is another book.
    assert _shortened(title, links, (OTHER, "Omnibus", ["Terry Goodkind"]))[0] == "Omnibus"


def test_any_contributor_the_two_share_counts_as_the_lookup_counts_them():
    links, title = [_link("Fables", "4")], "March of the Wooden Soldiers (Fables, #4)"
    other = (OTHER, "March of the Wooden Soldiers", ["Mark Buckingham"])
    assert _shortened(title, links, other, credits=("Bill Willingham", "Mark Buckingham"))[0] == title


def test_a_title_with_no_label_costs_no_statement():
    title, session = _shortened("Project Hail Mary", [_link("Something", "1")])
    assert (title, session.asked) == ("Project Hail Mary", [])


def test_nothing_is_asked_of_series_tables_that_do_not_exist(tables):
    tables.exist = False
    title, session = _shortened(LABELLED, [_link("The Empyrean", "1")])
    assert (title, session.asked) == (LABELLED, [])
    assert stored_title.series_names(session, WING) == []


def test_the_names_of_a_books_series_are_all_it_goes_by():
    links = [_link("Mistborn Era 1", "1", alias_keys=["mistborn"]), _link("The Cosmere", "3")]
    session = _Session({WING: ("The Final Empire", ["Brandon Sanderson"], links)})
    assert stored_title.series_names(session, WING) == [
        "Mistborn Era 1",
        "mistborn era 1",
        "mistborn",
        "The Cosmere",
        "cosmere",
    ]


# --- persist: after the links, and never at the cost of the book ------------------------------------------


def test_persist_shortens_only_a_row_that_planned_links(monkeypatch):
    asked = []
    monkeypatch.setattr(stored_title, "shorten_new_title", lambda _session, work: asked.append(work))
    work = SimpleNamespace(id=WING, title=LABELLED)
    for row in ({}, {"work_series": []}, {"work_series": float("nan")}):
        persist._store_bare_title(_Session({}), work, row)
    assert asked == []
    persist._store_bare_title(_Session({}), work, {"work_series": ["a link"]})
    assert asked == [work]


def test_a_fault_while_shortening_costs_the_book_nothing(monkeypatch, caplog):
    def broken(_session, _work):
        raise ValueError("odd title")

    monkeypatch.setattr(stored_title, "shorten_new_title", broken)
    persist._store_bare_title(_Session({}), SimpleNamespace(id=WING, title=LABELLED), {"work_series": ["a link"]})
    assert str(WING) in caplog.text


def test_a_warning_of_sqlalchemy_is_not_swallowed(monkeypatch):
    def warns(_session, _work):
        raise SAWarning("found a bug")

    monkeypatch.setattr(stored_title, "shorten_new_title", warns)
    with pytest.raises(SAWarning):
        persist._store_bare_title(_Session({}), SimpleNamespace(id=WING, title=LABELLED), {"work_series": ["a link"]})


# --- the lookup, where the stored title no longer says which volume it is ----------------------------------


def _found(asked: str, stored: str, *links: LinkRow, author: str = "Rebecca Yarros") -> tuple[bool, list[str]]:
    session = _Session({WING: (stored, ["Rebecca Yarros"], list(links))})
    return two_phase.find_existing_works(session, asked, author) == [WING], session.asked


def test_an_import_finds_the_bare_book_and_the_bare_title_finds_the_labelled_one():
    empyrean = _link("The Empyrean", "1")
    assert _found(LABELLED, "Fourth Wing", empyrean)[0]
    assert _found("Fourth Wing", "Fourth Wing", empyrean)[0]
    assert _found("Fourth Wing", LABELLED, empyrean)[0]
    assert _found(LABELLED, LABELLED, empyrean)[0]


@pytest.mark.parametrize(
    ("asked", "links", "same"),
    [
        ("Omnibus (Sword of Truth, #4-6)", [_link("Sword of Truth", "1", "3")], False),
        ("Omnibus (Sword of Truth, #1-3)", [_link("Sword of Truth", "1", "3")], True),
        ("Omnibus (Sword of Truth, #1-4)", [_link("Sword of Truth", "1", "3")], False),
        # A set whose last volume is not known: nothing says that it is another one.
        ("Omnibus (Sword of Truth, #1-3)", [_link("Sword of Truth", "1", is_compilation=True)], True),
        ("Omnibus (Sword of Truth, #1)", [_link("Sword of Truth", "1", "3")], False),
        # A set that Hardcover records at the place of its first volume: the same book, as it was before ADR-129.
        ("The Complete Harbor (Harbor Days, #1-3)", [_link("Harbor Days", "1")], True),
        ("The Complete Harbor (Harbor Days, #2-4)", [_link("Harbor Days", "1")], False),
        ("Mistborn (Mistborn Trilogy, #2)", [_link("The Mistborn Saga", "1")], False),
        # Two sources number a prequel differently; that is one book.
        ("Beneath (Conform, #0)", [_link("Conform", "0.5")], True),
        ("Beneath (Conform, #0)", [_link("Conform", None)], True),
        # The label names a series the catalog does not have the book in.
        ("Archer's Voice (Pelion Lake, #1)", [_link("Where Love Meets Destiny", "3")], True),
        ("Archer's Voice (Pelion Lake, #1)", [], True),
        # One entry that fits is enough.
        ("Mort (Discworld, #4; Death, #2)", [_link("Discworld", "4"), _link("Death", "1")], True),
        ("Mort (Death, #2)", [_link("Discworld", "4"), _link("Death", "1")], False),
        ("Mort (Death, #1)", [_link("Discworld - Death", "2", alias_keys=["death"])], False),
        ("Mort", [_link("Death", "1")], True),
    ],
)
def test_the_label_asked_for_is_compared_with_the_books_links(asked, links, same):
    assert label_says_another_volume(asked, links) is not same
    stored = asked.split(" (")[0]
    assert _found(asked, stored, *links)[0] is same


def test_a_stored_title_that_kept_its_label_is_still_compared_by_it():
    """ "Beneath (Conform, #2)" imported twice is one book, whatever its link says."""
    assert _found("Beneath (Conform, #2)", "Beneath (Conform, #2)", _link("Conform", "1"))[0]
    assert not _found("Beneath (Conform, #2)", "Beneath (Conform, #1)", _link("Conform", "2"))[0]


def test_only_a_label_that_meets_a_bare_title_costs_the_links(tables):
    empyrean = _link("The Empyrean", "1")
    assert _found("Fourth Wing", "Fourth Wing", empyrean)[1] == ["authors", "works"]
    assert _found(LABELLED, LABELLED, empyrean)[1] == ["authors", "works"]
    assert _found(LABELLED, "Another Book", empyrean)[1] == ["authors", "works"]
    assert _found(LABELLED, "Fourth Wing", empyrean)[1] == ["authors", "works", "links"]
    # An eval template from before the series tables.
    tables.exist = False
    assert _found("Omnibus (S, #4-6)", "Omnibus", _link("S", "1", "3")) == (True, ["authors", "works"])


def test_both_titles_of_a_book_wait_for_each_other():
    """A creator of the labelled book and one of the bare title share a lock (GH #95)."""
    asked = two_phase._creation_lock_keys(LABELLED, "Rebecca Yarros")
    assert set(two_phase._creation_lock_keys("Fourth Wing", "Rebecca  Yarros")) <= set(asked)


# --- the write that follows a scout pass --------------------------------------------------------------------


class _Exact:
    """`session.query(Work)...first()`: the work with exactly this title, or None."""

    def __init__(self, session: _Session, stored: str):
        self.session, self.stored, self.wanted = session, stored, []

    def join(self, _model):
        return self

    def filter(self, condition):
        self.wanted.extend(condition.compile().params.values())
        return self

    def first(self):
        return "exact" if self.stored in self.wanted else None


@pytest.mark.parametrize("asked", [LABELLED, "Fourth Wing", "  Fourth Wing "])
def test_a_row_with_the_old_title_finds_the_work_and_makes_no_second_one(monkeypatch, asked):
    """A deep pass that began before the retitle, and a history file that is loaded again."""
    session = _Session({WING: ("Fourth Wing", ["Rebecca Yarros"], [_link("The Empyrean", "1")])})
    monkeypatch.setattr(session, "query", lambda _model: _Exact(session, "Fourth Wing"), raising=False)
    monkeypatch.setattr(session, "no_autoflush", session.begin_nested(), raising=False)
    monkeypatch.setattr(session, "get", lambda _model, work_id: work_id, raising=False)
    found = persist._find_work(session, {"Title": asked, "Author_1": "Rebecca Yarros"})
    assert found == ("exact" if asked == "Fourth Wing" else WING)


def test_a_row_with_no_author_finds_nothing(monkeypatch):
    session = _Session({WING: ("Fourth Wing", ["Rebecca Yarros"], [])})
    monkeypatch.setattr(session, "query", lambda _model: _Exact(session, "Fourth Wing"), raising=False)
    monkeypatch.setattr(session, "no_autoflush", session.begin_nested(), raising=False)
    assert persist._find_work(session, {"Title": LABELLED, "Author_1": float("nan")}) is None


def test_whether_the_links_can_be_read_is_asked_once_a_session(monkeypatch):
    from agentic_librarian.series import service

    asked = []
    monkeypatch.setattr(service, "tables_exist", lambda _session: asked.append("tables") or True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda _session: asked.append("columns") or True)
    one, other = SimpleNamespace(info={}), SimpleNamespace(info={})
    assert [_readable(s) for s in (one, one, other)] == [True, True, True]
    assert asked == ["tables", "columns", "tables", "columns"]


# --- a character that cannot be seen, in the title asked for and in the one stored ----------------------------------


def test_a_zero_width_space_or_a_byte_order_mark_folds_to_nothing():
    from agentic_librarian.pitches.title_match import fold_title

    assert fold_title("Glass​house Nights") == fold_title("Glasshouse Nights") == "glasshouse nights"
    assert fold_title("﻿Glasshouse Nights") == "glasshouse nights"
    assert fold_title("Glass‍house") == "glass house"  # another format character is no part of the fold's word


def test_a_title_with_one_inside_a_word_finds_the_work_it_was_stored_as():
    """New books are stored without it (`persist.stored_form`): asked for again with it, it is the same book."""
    stored = persist.stored_form("Glass​house Nights")
    rows = [(WING, stored, "Mara Ellison")]
    assert two_phase.matching_work_ids(rows, "Glass​house Nights", "Mara Ellison") == [WING]
    assert two_phase._creation_lock_keys("Glass​house Nights", "Mara Ellison") == two_phase._creation_lock_keys(
        stored, "Mara Ellison"
    )


@pytest.mark.parametrize(
    "stored",
    [
        "A ​Court of Silver Flames (A Court of Thorns and Roses, #5)",  # as production holds it
        "A Court of Silver Flames",  # after the retitle
    ],
)
@pytest.mark.parametrize(
    "asked",
    [
        "A ​Court of Silver Flames (A Court of Thorns and Roses, #5)",
        "A Court of Silver Flames (A Court of Thorns and Roses, #5)",
        "A ​Court of Silver Flames",
        "A Court of Silver Flames",
    ],
)
def test_a_stored_title_that_has_one_is_found_by_either_spelling_before_and_after_the_retitle(stored, asked):
    assert two_phase.matching_work_ids([(WING, stored, "Sarah J. Maas")], asked, "Sarah J. Maas") == [WING]
