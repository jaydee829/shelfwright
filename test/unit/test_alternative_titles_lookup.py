"""GH #373 slice 1: a book known under two titles is found under either (ADR-136).

The owner adds an alternative title to a work ("Mistborn" is also "The Final Empire" and "Mistborn: The Final
Empire"); the catalog lookup then compares it exactly like the stored title, under the lookup's one rule (folding,
a series label, ": A Novel"), and never by a rule of its own. Pure, or over a session that answers each statement
from a small catalog. The statements run against Postgres in test/integration/test_alternative_titles_db.py (CI).
Real books; made-up ones where a case needs an exact shape."""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.core import search_log
from agentic_librarian.enrichment import alternative_titles, two_phase
from agentic_librarian.series.display import LinkRow
from agentic_librarian.series.names import series_key

MISTBORN, SECRET, OTHER = UUID(int=1), UUID(int=2), UUID(int=3)
SANDERSON = "Brandon Sanderson"
ALSO = ("The Final Empire", "Mistborn: The Final Empire")


def _link(name: str, position=None, *, work: UUID = MISTBORN) -> LinkRow:
    return LinkRow(
        work_id=work,
        series_id=uuid4(),
        name=name,
        match_key=series_key(name),
        alias_keys=[],
        main_books=3,
        position=None if position is None else Decimal(position),
        position_end=None,
        is_compilation=False,
    )


class _Rows(list):
    def all(self):
        return list(self)

    def scalars(self):
        return [row[0] for row in self]


class _Session:
    """Answers the statements of the lookup from a catalog of `{work id: (title, [credited], [links], [also])}`
    and keeps what was asked, in order."""

    def __init__(self, works: dict, *, table: bool = True):
        self.works = works
        names = dict.fromkeys(name for _t, credited, _l, _a in works.values() for name in credited)
        self.authors = {name: UUID(int=100 + index) for index, name in enumerate(names)}
        self.asked: list[str] = []
        self.info = {alternative_titles.READABLE: table}

    def execute(self, statement, _params=None):
        sql = " ".join(str(statement).split())
        values = [
            v for value in statement.compile().params.values() for v in (value if isinstance(value, list) else [value])
        ]
        if "FROM work_series" in sql:
            self.asked.append("links")
            return _Rows(link for work, (_t, _c, links, _a) in self.works.items() if work in values for link in links)
        if "work_alternative_titles" in sql:
            assert self.info[alternative_titles.READABLE], "read the table of alternative titles where it is not"
            self.asked.append("alternatives")
            return _Rows(
                (work, also, name)
                for work, (_t, credited, _l, alsos) in self.works.items()
                for name in credited
                if self.authors[name] in values
                for also in alsos
            )
        if "works.title" in sql:
            self.asked.append("works")
            return _Rows(
                (work, title, name)
                for work, (title, credited, _l, _a) in self.works.items()
                for name in credited
                if self.authors[name] in values
            )
        if "work_contributors.work_id" in sql:
            self.asked.append("credits")
            return _Rows((name,) for work in self.works if work in values for name in self.works[work][1])
        self.asked.append("authors")
        return _Rows((author_id, name) for name, author_id in self.authors.items())


@pytest.fixture(autouse=True)
def series_tables(monkeypatch):
    monkeypatch.setattr(two_phase.series_service, "links_can_be_read", lambda session: True)


def _catalog(*, links=(), also=ALSO, others=()) -> dict:
    return {
        MISTBORN: ("Mistborn", [SANDERSON], list(links), list(also)),
        SECRET: ("Mistborn: Secret History", [SANDERSON], [], []),
        **{work: (title, [SANDERSON], [], []) for work, title in others},
    }


def _found(asked: str, *, author: str = SANDERSON, **catalog) -> list[UUID]:
    return two_phase.find_existing_works(_Session(_catalog(**catalog)), asked, author)


# --- the rule: an alternative title is compared like the stored title, and only so --------------------------------


@pytest.mark.parametrize(
    "asked",
    [
        "The Final Empire",
        "Mistborn: The Final Empire",
        "The Final Empire (Mistborn, #1)",
        "the final empire",
        "Final Empire",  # one leading article does not matter: the lookup's fold
        "The Final Empire: A Novel",  # the lookup's kind-of-book label
        "Mistborn: The Final Empire (Mistborn, #1)",
    ],
)
def test_a_title_the_owner_added_finds_the_stored_book(asked):
    assert _found(asked, links=[_link("Mistborn", "1")]) == [MISTBORN]


def test_without_the_alternative_titles_those_requests_find_nothing():
    """The failure the issue is about: today each of them makes a second work."""
    for asked in ("The Final Empire", "Mistborn: The Final Empire", "The Final Empire (Mistborn, #1)"):
        assert _found(asked, also=()) == [], asked


def test_a_label_for_another_volume_is_still_another_book():
    """The volume check holds for an alternative title as for the stored one: the links say volume 1."""
    assert _found("The Final Empire (Mistborn, #2)", links=[_link("Mistborn", "1")]) == []
    assert _found("The Final Empire (Mistborn, #1)", links=[_link("Mistborn", "1")]) == [MISTBORN]


def test_no_subtitle_is_cut_from_the_title_asked_nor_from_an_alternative_one():
    assert _found("Mistborn: Secret History") == [SECRET]
    assert _found("The Final Empire Returns") == []
    assert _found("Mistborn: The Final Empire Revisited") == []
    # Nor is "The Final Empire" taken out of a longer alternative title.
    assert _found("The Final Empire", also=["Mistborn: The Final Empire"]) == []


def test_another_author_does_not_find_it():
    assert _found("The Final Empire", author="Someone Else") == []


def test_a_match_by_the_stored_title_comes_before_one_by_an_alternative_title():
    """Another work whose STORED title is "The Final Empire" ranks first, whatever the ids."""
    for other in (UUID(int=0), UUID(int=9)):
        found = _found("The Final Empire", others=[(other, "The Final Empire")])
        assert found == [other, MISTBORN]
    rows = [(OTHER, "The Final Empire", SANDERSON)]
    matches = two_phase.matching_works(
        rows, "The Final Empire", SANDERSON, [(UUID(int=0), "The Final Empire", SANDERSON)]
    )
    assert [(m.work_id, m.by_alternative, m.spelled_as_asked) for m in matches] == [
        (OTHER, False, True),
        (UUID(int=0), True, False),
    ]


def test_a_labelled_match_through_an_alternative_title_does_not_put_a_full_stored_match_in_doubt():
    """The volume check reads the links only for a work whose BEST match needs the label dropped. A work found in
    full by its stored title stays found, whatever one of its alternative titles would need."""
    labelled = "Fourth Wing (The Empyrean, #2)"
    (match,) = two_phase.matching_works(
        [(MISTBORN, labelled, SANDERSON)], labelled, SANDERSON, [(MISTBORN, "Fourth Wing", SANDERSON)]
    )
    assert (match.by_asked_label, match.by_alternative) == (False, False)


def test_a_work_found_by_both_titles_counts_as_found_by_its_stored_title():
    matches = two_phase.matching_works(
        [(MISTBORN, "Mistborn", SANDERSON)], "Mistborn", SANDERSON, [(MISTBORN, "Mistborn", SANDERSON)]
    )
    assert [(m.work_id, m.by_alternative, m.spelled_as_asked) for m in matches] == [(MISTBORN, False, True)]


def test_the_stored_titles_alone_answer_as_before():
    """`matching_works` called as before #373 (no alternative rows) gives what it gave."""
    rows = [(MISTBORN, "Mistborn", SANDERSON)]
    assert two_phase.matching_works(rows, "Mistborn", SANDERSON) == [two_phase.WorkMatch(MISTBORN, True, False)]
    assert two_phase.matching_works(rows, "The Final Empire", SANDERSON) == []


def test_other_works_titled_counts_an_alternative_title_as_a_title():
    """A new book stored as "The Final Empire (Mistborn, #1)" keeps its label: bare, it would be one book with
    Mistborn to every reader of a title (`series/stored_title.py`)."""
    session = _Session(_catalog(others=[(OTHER, "The Final Empire (Mistborn, #1)")]))
    assert two_phase.other_works_titled(session, OTHER, "The Final Empire") == [MISTBORN]
    assert two_phase.other_works_titled(session, MISTBORN, "The Final Empire") == [OTHER]
    # Its own alternative titles are not another work's.
    assert two_phase.other_works_titled(session, MISTBORN, "Mistborn: The Final Empire") == []


# --- the log line ----------------------------------------------------------------------------------------------


def test_a_match_through_an_alternative_title_writes_one_line_with_the_work_and_the_title_asked(capsys):
    _found("The Final Empire (Mistborn, #1)", links=[_link("Mistborn", "1")])
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines == [
        {
            "severity": "INFO",
            "message": search_log.ALTERNATIVE_TITLE_MATCH,
            "work_id": str(MISTBORN),
            "title_asked": "The Final Empire (Mistborn, #1)",
        }
    ]


def test_a_match_by_the_stored_title_or_none_writes_no_line(capsys):
    _found("Mistborn")
    _found("Mistborn: Secret History")
    _found("A Book Nobody Wrote")
    _found("The Final Empire (Mistborn, #2)", links=[_link("Mistborn", "1")])  # excluded by the volume check
    assert capsys.readouterr().out == ""


def test_no_line_when_the_match_used_is_by_a_stored_title(capsys):
    """The line is for the match the caller USES, the first: an alternative-title match ranked behind a stored-title
    match attaches nothing (PR #402 review)."""
    assert _found("The Final Empire", others=[(OTHER, "The Final Empire")]) == [OTHER, MISTBORN]
    assert capsys.readouterr().out == ""


def test_the_line_never_fails_the_lookup(monkeypatch):
    monkeypatch.setattr(search_log, "_emit", lambda *a: (_ for _ in ()).throw(OSError("closed")))
    assert _found("The Final Empire") == [MISTBORN]


# --- before the migration: nothing changes (CLAUDE.md rule 11) -------------------------------------------------


@pytest.mark.parametrize(
    "asked", ["Mistborn", "mistborn (Mistborn, #1)", "The Final Empire", "Mistborn: Secret History", "Elantris"]
)
def test_without_the_table_the_lookup_asks_and_answers_as_today(asked):
    catalog = _catalog(also=())
    today = _Session(catalog, table=False)
    expected = two_phase.matching_works(
        [(w, t, n) for w, (t, names, _l, _a) in catalog.items() for n in names], asked, SANDERSON
    )
    found = two_phase.find_work_matches(today, asked, SANDERSON)
    assert found == expected
    assert "alternatives" not in today.asked


def test_other_works_titled_asks_whether_the_table_is_there_before_reading_it():
    """`series/stored_title.py` asks it while a new book is stored, also on a database from before the migration."""
    session = _Session(_catalog(others=[(OTHER, "Elantris")]), table=False)
    assert two_phase.other_works_titled(session, OTHER, "The Final Empire") == []
    assert two_phase.other_works_titled(session, OTHER, "Mistborn") == [MISTBORN]
    assert "alternatives" not in session.asked


def test_whether_the_table_is_there_is_asked_once_a_session(monkeypatch):
    asked = []

    class _Inspector:
        def has_table(self, name):
            asked.append(name)
            return True

    monkeypatch.setattr(alternative_titles, "sa_inspect", lambda _connection: _Inspector())
    one = SimpleNamespace(info={}, connection=lambda: None)
    other = SimpleNamespace(info={}, connection=lambda: None)
    assert [alternative_titles.readable(s) for s in (one, one, other)] == [True, True, True]
    assert asked == ["work_alternative_titles", "work_alternative_titles"]


def test_a_table_that_is_not_there_is_remembered_for_the_session(monkeypatch):
    monkeypatch.setattr(alternative_titles, "sa_inspect", lambda _c: SimpleNamespace(has_table=lambda _n: False))
    session = SimpleNamespace(info={}, connection=lambda: None)
    assert alternative_titles.readable(session) is False
    assert session.info[alternative_titles.READABLE] is False


# --- the creation lock -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "asked", ["The Final Empire", "the final empire!", "The Final Empire (Mistborn, #1)", "The Final Empire: A Novel"]
)
def test_the_lock_keys_of_an_alternative_title_and_of_a_request_under_it_intersect(asked):
    """The apply takes `_creation_lock_keys(title, author)` for each alternative title and each credited name:
    a creation under that title in flight waits for it, and its second check sees the new title."""
    applied = alternative_titles.creation_lock_keys(["The Final Empire"], [SANDERSON, "Someone Credited"])
    requested = two_phase._creation_lock_keys(asked, "Brandon  Sanderson")
    assert set(applied) & set(requested)
    assert applied == sorted(set(applied))
    assert set(two_phase._creation_lock_keys("The Final Empire", "Someone Credited")) <= set(applied)


def test_the_lock_keys_of_another_book_do_not_intersect():
    applied = alternative_titles.creation_lock_keys(["The Final Empire"], [SANDERSON])
    assert not set(applied) & set(two_phase._creation_lock_keys("The Well of Ascension", SANDERSON))
    assert not set(applied) & set(two_phase._creation_lock_keys("The Final Empire", "Someone Else"))


# --- the statements (executed in CI) ------------------------------------------------------------------------------


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
    return " ".join(str(compiled).split())


def test_the_lookups_read_names_its_columns_and_goes_by_author_id_only():
    a1, a2 = UUID(int=11), UUID(int=12)
    assert _sql(alternative_titles.by_authors_select([a1, a2])) == (
        "SELECT work_alternative_titles.work_id, work_alternative_titles.title, authors.name FROM work_contributors"
        " JOIN work_alternative_titles ON work_alternative_titles.work_id = work_contributors.work_id"
        " JOIN authors ON authors.id = work_contributors.author_id"
        " WHERE work_contributors.author_id IN (%(author_id_1_1)s::UUID, %(author_id_1_2)s::UUID)"
    )
    held = alternative_titles.by_authors_select([a1], role="Author")
    assert _sql(held).endswith("AND work_contributors.role = %(role_1)s")
    params = held.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True}).params
    assert params == {"author_id_1_1": a1, "role_1": "Author"}  # no title reaches SQL


def test_the_read_of_a_works_titles_names_its_columns():
    assert _sql(alternative_titles.of_works_select()) == (
        "SELECT work_alternative_titles.work_id, work_alternative_titles.title FROM work_alternative_titles"
    )
    assert _sql(alternative_titles.of_works_select([MISTBORN])).endswith(
        "WHERE work_alternative_titles.work_id IN (%(work_id_1_1)s::UUID)"
    )
