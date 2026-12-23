"""GH #285: a book looked up again with its author or title written differently is the work
the catalog already holds, not a second work.

The rule is decided in Python by the folds the rest of the system already uses
(`pitches.title_match`, `scouts.narrators.name_words`); SQL only narrows the candidates. The
books and authors here are made up, except the published titles that state a required case."""

from __future__ import annotations

import contextlib
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.enrichment import two_phase

FIRST = UUID("00000000-0000-0000-0000-00000000000a")
SECOND = UUID("00000000-0000-0000-0000-00000000000b")

TITLE = "The Mercy of Tides"
AUTHOR = "Jamie S. A. Carrow"


# --- the rule ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "asked_author",
    [
        "Jamie S.A. Carrow",
        "Jamie S. A. Carrow",
        "Jamie S A Carrow",
        "Jamie S.A Carrow",
        "jamie s.a. carrow",
        "  Jamie   S.A.  Carrow ",
        "Jamie S. A. Carrow.",
        "Jamie SA Carrow",
    ],
)
def test_a_differently_punctuated_author_name_finds_the_existing_work(asked_author):
    rows = [(FIRST, TITLE, AUTHOR)]

    assert two_phase.matching_work_id(rows, TITLE, asked_author) == FIRST


@pytest.mark.parametrize(
    ("catalog_author", "asked_author"),
    [
        # The shapes of the author rows prod holds twice (2026-12-23 count), with other names.
        ("D.H. Marlowe", "DH Marlowe"),
        ("DH Marlowe", "D. H. Marlowe"),
        ("Orla K. LeGrand", "Orla K. Le Grand"),
        ("Orla K. Le Grand", "orla k legrand"),
        ("Zoë Okafor-Reyes", "Zoe Okafor Reyes"),
    ],
)
def test_spacing_inside_an_author_name_does_not_matter(catalog_author, asked_author):
    rows = [(FIRST, TITLE, catalog_author)]

    assert two_phase.matching_work_id(rows, TITLE, asked_author) == FIRST


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        ("Mr. Finch's 24-Hour Bookshop", "Mr Finch's 24 Hour Bookshop"),
        ("Mr. Finch's 24-Hour Bookshop", "mr. finch’s 24-hour bookshop"),
        ("Wait... What?!", "Wait What"),
        ("We Are Tide (We Are Many)", "We are Tide; We are Many"),
        ("Salt, Iron & Ash", "Salt Iron & Ash"),
        (TITLE, "  the  MERCY of tides  "),
    ],
)
def test_a_differently_punctuated_title_finds_the_existing_work(catalog_title, asked_title):
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, "Jamie S.A. Carrow") == FIRST


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        ("Emberwing (The Cindermarch, #1)", "Emberwing"),
        ("Emberwing", "Emberwing (The Cindermarch, #1)"),
        ("Emberwing (The Cindermarch, #1)", "emberwing (the cindermarch #1)"),
        ("Emberwing (The Cindermarch, #1.5)", "EMBERWING"),
        # The series is named after its first book.
        ("Throne of Salt (Throne of Salt, #1)", "Throne of Salt"),
        ("Throne of Salt (Throne of Salt, #1-3)", "Throne of Salt"),
        # As one prod title is written: two spaces before the label.
        ("The Knave and the Tide  (The Stonewater Kingdom, #2)", "The Knave and the Tide"),
        ("Guards of Ash (Ringworld, #8; City Guard, #1)", "Guards of Ash"),
        ("Mr. Finch's Bookshop (Finch & Daughters, #3)", "Mr Finch’s Bookshop"),
    ],
)
def test_a_goodreads_series_label_is_not_part_of_the_title(catalog_title, asked_title):
    """The duplicates prod holds (2026-12-23): an import stored "Title (Series, #N)" and chat
    later asked for the bare title."""
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, "Jamie S.A. Carrow") == FIRST


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        # A subtitle is part of the title: two different books by one author.
        ("Mistborn", "Mistborn: Secret History"),
        ("Mistborn: Secret History", "Mistborn"),
        ("Mistborn: The Final Empire (Mistborn, #1)", "Mistborn"),
        ("Mistborn: The Final Empire (Mistborn, #1)", "Mistborn: Secret History"),
        # Two volumes that share only what is in front of their labels.
        ("Emberwing (The Cindermarch, #1)", "Emberwing (The Cindermarch, #2)"),
        ("Emberwing (The Cindermarch, #1)", "Emberwing (Cindermarch Cycle, #1)"),
        # A volume titled as its series is the first one; this is the second.
        ("Saga (Saga, #2)", "Saga"),
        # Not a series label: it numbers the title itself, or is part of it.
        ("Saga (Volume 2)", "Saga"),
        ("Saga (#2)", "Saga"),
        ("We Are Tide (We Are Many)", "We Are Tide"),
        ("Emberwing (Cindermarch Book 1)", "Emberwing"),
    ],
)
def test_a_subtitle_or_another_volume_is_not_the_existing_work(catalog_title, asked_title):
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, AUTHOR) is None


def test_a_kind_of_book_subtitle_is_still_part_of_the_title():
    """Left out on purpose (see the residuals in two_phase): no subtitle is dropped, so the
    Mistborn case cannot be reached through a list that grows."""
    rows = [(FIRST, "First Lie Told: A Novel", AUTHOR)]

    assert two_phase.matching_work_id(rows, "First Lie Told", AUTHOR) is None


def test_any_contributor_of_the_work_can_be_the_author_asked_for():
    rows = [(FIRST, TITLE, "Rowan Pell"), (FIRST, TITLE, AUTHOR)]

    assert two_phase.matching_work_id(rows, TITLE, "Jamie S.A. Carrow") == FIRST


@pytest.mark.parametrize(
    ("asked_title", "asked_author"),
    [
        # Another author's book of the same title.
        (TITLE, "Rowan Pell"),
        # Another volume, another word, words run together: other books.
        ("The Mercy of Tides 2", AUTHOR),
        ("The Mercy of Tithes", AUTHOR),
        ("The Mercy of Tides: Stormfall", AUTHOR),
        ("The Mercyof Tides", AUTHOR),
        # Only case, spacing, punctuation and accents are ignored in a name. Other words or
        # another order is a different credit here: the lookup attaches a reader's request to
        # a work with no review.
        (TITLE, "Jamie Carrow"),
        (TITLE, "Carrow, Jamie S. A."),
        (TITLE, "Jamie S. B. Carrow"),
    ],
)
def test_a_different_book_or_author_is_not_the_existing_work(asked_title, asked_author):
    rows = [(FIRST, TITLE, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, asked_author) is None


def test_a_title_or_name_without_letters_matches_only_itself():
    rows = [(FIRST, "???", "!!")]

    assert two_phase.matching_work_id(rows, " ??? ", "!!") == FIRST
    assert two_phase.matching_work_id(rows, "!!!", "!!") is None
    assert two_phase.matching_work_id(rows, "???", "??") is None


def test_the_work_spelled_as_asked_wins_over_a_punctuation_variant_then_the_lowest_id():
    """When the catalog already holds the book twice, the answer must not depend on row
    order: the work spelled as asked (what the lookup returned before #285), else the
    lowest id."""
    variant, as_asked = (FIRST, TITLE, AUTHOR), (SECOND, TITLE, "Jamie S.A. Carrow")

    for rows in ([variant, as_asked], [as_asked, variant]):
        assert two_phase.matching_work_id(rows, TITLE, "jamie  s.a. carrow") == SECOND
        assert two_phase.matching_work_id(rows, TITLE, "Jamie S A Carrow") == FIRST


def test_a_whole_title_match_wins_over_a_match_without_the_series_label():
    """Prod holds such pairs today. Until they are merged, the bare title resolves to the bare
    work and the Goodreads form to the labelled one, as each did before #285."""
    labelled, bare = (FIRST, "Emberwing (The Cindermarch, #1)", AUTHOR), (SECOND, "Emberwing", AUTHOR)

    for rows in ([labelled, bare], [bare, labelled]):
        assert two_phase.matching_work_id(rows, "emberwing", "Jamie S.A. Carrow") == SECOND
        assert two_phase.matching_work_id(rows, "Emberwing (The Cindermarch, #1)", AUTHOR) == FIRST


def test_no_candidates_is_no_work():
    assert two_phase.matching_work_id([], TITLE, AUTHOR) is None


# --- the SQL that narrows the candidates (CLAUDE.md rule 4: compiled here, executed in CI) ------


def _compiled(title: str):
    return two_phase.existing_work_select(title).compile(dialect=postgresql.dialect())


def test_candidates_are_the_works_whose_title_has_the_same_letters_and_digits():
    compiled = _compiled("  Mr. Finch's 24-Hour  Bookshop ")
    sql = " ".join(str(compiled).split())

    # Column-explicit: the lookup never entity-loads Work (rule 11).
    assert sql.startswith("SELECT works.id, works.title, authors.name FROM works ")
    assert "JOIN work_contributors ON work_contributors.work_id = works.id" in sql
    assert "JOIN authors ON authors.id = work_contributors.author_id" in sql
    # Either the title as before #285 (case and whitespace), or a title whose ASCII letters
    # and digits begin with those asked for, whatever the punctuation between them: the title
    # itself, or the title with a series label after it.
    where = sql.split(" WHERE ", 1)[1]
    assert where == (
        "trim(regexp_replace(lower(works.title), %(regexp_replace_1)s, %(regexp_replace_2)s, %(regexp_replace_3)s))"
        " = %(trim_1)s"
        " OR lower(regexp_replace(works.title, %(regexp_replace_4)s, %(regexp_replace_5)s, %(regexp_replace_6)s))"
        " LIKE %(lower_1)s"
    )
    assert compiled.params == {
        "regexp_replace_1": r"\s+",
        "regexp_replace_2": " ",
        "regexp_replace_3": "g",
        "trim_1": "mr. finch's 24-hour bookshop",
        "regexp_replace_4": "[^a-zA-Z0-9]+",
        "regexp_replace_5": "",
        "regexp_replace_6": "g",
        "lower_1": "mrfinchs24hourbookshop%",
    }


def test_a_title_asked_for_with_its_series_label_is_narrowed_without_it():
    """Asked for in the Goodreads form, the catalog's bare title must be among the candidates,
    and so must the labelled one."""
    compiled = _compiled("Emberwing  (The Cindermarch, #1)")

    assert compiled.params["lower_1"] == "emberwing%"
    assert compiled.params["trim_1"] == "emberwing (the cindermarch, #1)"


def test_letters_and_digits_is_the_same_in_python_as_in_the_sql():
    """The Python side of the narrowing: ASCII only on both sides, so the two cannot differ by
    the database's locale or by how either lowercases a non-ASCII letter."""
    assert two_phase._letters_and_digits("  Mr. Finch’s 24-Hour  Bookshop ") == "mrfinchs24hourbookshop"
    assert two_phase._letters_and_digits("Café İstanbul — №5") == "cafstanbul5"
    assert two_phase._letters_and_digits("火花") == ""


@pytest.mark.parametrize("title", ["火花", "???", ""])
def test_a_title_with_no_ascii_letter_or_digit_is_narrowed_as_before(title):
    """With nothing to compare, the letters-and-digits test would match every such title in
    the catalog; only the pre-#285 comparison is used."""
    compiled = _compiled(title)

    assert " OR " not in str(compiled)
    assert compiled.params["trim_1"] == two_phase._normalize(title)
    assert "lower_1" not in compiled.params


# --- enrich_fast ------------------------------------------------------------------------------


class _Session:
    """A session that answers the candidate lookup and records everything else asked of it."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []
        self.writes = []

    def execute(self, statement, *args, **kwargs):
        self.statements.append(statement)
        return type("Result", (), {"all": lambda _self: list(self._rows)})()

    def add(self, obj):
        self.writes.append(("add", obj))

    def flush(self):
        self.writes.append(("flush", None))

    def get_bind(self):
        return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()


class _Manager:
    def __init__(self, rows_per_session):
        self._rows_per_session = list(rows_per_session)
        self.sessions: list[_Session] = []

    @contextlib.contextmanager
    def get_session(self):
        session = _Session(self._rows_per_session[len(self.sessions)])
        self.sessions.append(session)
        yield session


def _is_candidate_lookup(statement) -> bool:
    return "FROM works JOIN work_contributors" in " ".join(str(statement).split())


def test_enrich_fast_returns_the_existing_work_for_a_differently_punctuated_author(monkeypatch):
    """The #285 failure: "S.A." against the catalog's "S. A." scouted and persisted a second
    work. Nothing may be scouted or written, and only the lookup session is opened."""
    manager = _Manager([[(FIRST, TITLE, AUTHOR)]])
    called = []
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: called.append("manager"))
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: called.append("scouts"))
    monkeypatch.setattr(two_phase, "_persist_row", lambda *a, **k: called.append("persist"))
    monkeypatch.setattr(two_phase.web_fallback, "rescue", lambda *a, **k: called.append("web"))

    assert two_phase.enrich_fast(TITLE, "Jamie S.A. Carrow", "ebook") == (FIRST, False)

    assert called == []
    assert len(manager.sessions) == 1
    (session,) = manager.sessions
    assert len(session.statements) == 1 and _is_candidate_lookup(session.statements[0])
    assert session.writes == []


def test_enrich_fast_rechecks_with_the_same_rule_after_the_scouts(monkeypatch):
    """A concurrent add of the same book under another punctuation lands while the scouts run
    (#94/#95): the write session's re-check must find it and persist nothing."""
    manager = _Manager([[], [(FIRST, TITLE, AUTHOR)]])
    called = []
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: None)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: {"Title": TITLE, "write_fallback_tropes": False})
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(two_phase, "_persist_row", lambda *a, **k: called.append("persist"))
    monkeypatch.setattr(two_phase.web_fallback, "mark", lambda *a, **k: called.append("mark"))

    assert two_phase.enrich_fast(TITLE, "Jamie S A Carrow", "ebook") == (FIRST, False)

    assert called == ["mark"]  # the (absent) web search is marked; no persist
    write_session = manager.sessions[1]
    assert write_session.writes == []
    lock, lookup = write_session.statements
    assert "pg_advisory_xact_lock" in str(lock)
    assert _is_candidate_lookup(lookup)


@pytest.mark.parametrize("asked_author", ["Jamie S.A. Carrow", "Jamie S. A. Carrow", "jamie s a carrow"])
def test_two_spellings_of_one_book_take_the_same_creation_lock(monkeypatch, asked_author):
    """GH #95's lock serializes concurrent creators of one book. Keyed on the raw spelling,
    two requests that differ by punctuation would both pass the re-check and both insert."""
    assert two_phase._creation_lock_key("the mercy of tides!", asked_author) == two_phase._creation_lock_key(
        TITLE, AUTHOR
    )
    assert two_phase._creation_lock_key("The Mercy of Tides (Saltmarsh, #1)", "JamieS.A.Carrow") == (
        two_phase._creation_lock_key(TITLE, AUTHOR)
    )
    assert two_phase._creation_lock_key(TITLE, "Rowan Pell") != two_phase._creation_lock_key(TITLE, AUTHOR)
    assert two_phase._creation_lock_key("The Mercy of Tides 2", AUTHOR) != two_phase._creation_lock_key(TITLE, AUTHOR)
