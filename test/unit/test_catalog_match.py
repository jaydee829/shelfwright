"""GH #285: a book looked up again with its author or title written differently is the work
the catalog already holds, not a second work.

The rule is decided in Python by the folds the rest of the system already uses
(`pitches.title_match`, `scouts.narrators.name_words`); SQL only narrows the candidates. The
books and authors here are made up, except the published titles that state a required case."""

from __future__ import annotations

import contextlib
import json
from decimal import Decimal
from types import SimpleNamespace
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
        ("Throne of Salt: Omnibus (Throne of Salt, #1-3)", "throne of salt omnibus"),
        # As one prod title is written: two spaces before the label.
        ("The Knave and the Tide  (The Stonewater Kingdom, #2)", "The Knave and the Tide"),
        ("Guards of Ash (Ringworld, #8; City Guard, #1)", "Guards of Ash"),
        ("Mr. Finch's Bookshop (Finch & Daughters, #3)", "Mr Finch’s Bookshop"),
        # PR #295 review: pairs the title fold accepts but the first version's SQL narrowing
        # (ASCII letters and digits of the title) kept out of the candidates. The first is the
        # shape of a real prod pair.
        ("Butcher & Blackbird (The Ruinous Love Trilogy, #1)", "Butcher and Blackbird"),
        ("The Road of Bones (Tundra, #1)", "Road of Bones"),
        ("Les Misérables", "Les Miserables"),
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
        # PR #295 review: nor is a self-named omnibus the first volume.
        ("Mistborn (Mistborn, #1-3)", "Mistborn"),
        ("Saga (Episode #2)", "Saga"),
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


KIND_LABELS = [
    "A Novel",
    "Novel",
    "A Memoir",
    "A Novella",
    "A Thriller",
    "A Mystery",
    "A Romance",
    "Stories",
    "Poems",
    "Essays",
]


@pytest.mark.parametrize("label", KIND_LABELS)
def test_a_kind_of_book_label_is_not_part_of_the_title(label):
    """Prod held "First Lie Wins" beside "First Lie Wins: A Novel". The label says what kind
    of book it is, not which. The lookup has its own short, exact list (PR #306 review): the
    whole of what follows the colon or dash is one of ten labels."""
    for labelled in (f"First Lie Told: {label}", f"first lie told : {label.upper()}", f"First Lie Told - {label}"):
        assert two_phase.matching_work_id([(FIRST, labelled, AUTHOR)], "First Lie Told", AUTHOR) == FIRST
        assert two_phase.matching_work_id([(FIRST, "First Lie Told", AUTHOR)], labelled, AUTHOR) == FIRST


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        ("First Lie Told — A Novel", "First Lie Told"),
        ("First Lie Told: A Novel (The Cindermarch, #1)", "First Lie Told"),  # under a series label
        ("The First Lie Told: Stories", "first lie told"),
    ],
)
def test_a_kind_label_is_dropped_against_the_bare_title_only(catalog_title, asked_title):
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, AUTHOR) == FIRST


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        # PR #306 review: every one of these matched through the scouts' pattern
        # (`record_guard.strip_labels`: free words between the article and the kind, edition
        # labels, no word boundary), and each can be another book.
        ("First Lie Told: A Prequel Novella", "First Lie Told"),
        ("First Lie Told: A Sequel Novel", "First Lie Told"),
        ("First Lie Told: A Star Wars Story", "First Lie Told"),
        ("First Lie Told: An Inspector Gamache Mystery", "First Lie Told"),
        ("First Lie Told: Special Edition", "First Lie Told"),
        ("First Lie Told: A Junior Novel", "First Lie Told"),
        ("First Lie Told: An Abridged Novel", "First Lie Told"),
        ("First Lie Told Unlimited Edition", "First Lie Told"),
        ("First Lie Told Collector's Edition", "First Lie Told"),
        ("First Lie Told: An Epic Fantasy Adventure", "First Lie Told"),
        ("First Lie Told: A Graphic Novel", "First Lie Told"),
        ("First Lie Told", "First Lie Told: A Graphic Novel"),
        ("First Lie Told: A Manga Adventure", "First Lie Told"),
        ("First Lie Told: A Story", "First Lie Told"),
        # Label against label: never.
        ("First Lie Told: A Christmas Story", "First Lie Told: A Summer Story"),
        ("First Lie Told: A Novel", "First Lie Told: A Memoir"),
        ("First Lie Told: Stories", "First Lie Told: Poems"),
        ("First Lie Told: A Graphic Novel", "First Lie Told: A Novel"),
        # The bare side counts in full: a series label on it is not bare.
        ("First Lie Told (The Cindermarch, #1)", "First Lie Told: A Novel"),
        ("First Lie Told (The Cindermarch, #1)", "First Lie Told: A Novel (The Cindermarch, #2)"),
        # No general subtitle stripping.
        ("Mistborn: Secret History", "Mistborn"),
        ("Mistborn", "Mistborn: Secret History"),
        ("First Lie Told: The Novel of the Year", "First Lie Told"),
        ("First Lie Told: A Novel Approach to Lying", "First Lie Told"),
        ("First Lie Told: A Novel", "Second Lie Told: A Novel"),
        ("First Lie Told-Stories", "First Lie Told"),  # a hyphen inside a word is no separator
        ("Stories", "A Novel"),
    ],
)
def test_a_label_off_the_list_or_against_another_label_is_still_part_of_the_title(catalog_title, asked_title):
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, AUTHOR) is None
    assert two_phase.matching_work_id([(FIRST, asked_title, AUTHOR)], catalog_title, AUTHOR) is None


def test_the_derivative_check_stands_in_front_of_a_kind_label_match(monkeypatch):
    """Kept from the first version (PR #306 review: "keep the derivative guard"). With the
    exact list both titles hold the same words in front of the label, so no real pair was
    found on which the check changes the answer; this pins that it is asked, and obeyed."""
    rows = [(FIRST, "First Lie Told: A Novel", AUTHOR)]
    assert two_phase.matching_work_id(rows, "First Lie Told", AUTHOR) == FIRST

    asked_of = []
    monkeypatch.setattr(two_phase, "is_derivative", lambda record, asked: asked_of.append((record, asked)) or True)

    assert two_phase.matching_work_id(rows, "First Lie Told", AUTHOR) is None
    assert asked_of
    # A match in full, or by a series label, never asks it.
    asked_of.clear()
    assert two_phase.matching_work_id(
        [(FIRST, "First Lie Told (The Cindermarch, #1)", AUTHOR)], "first lie told", AUTHOR
    )
    assert asked_of == []


def test_two_copies_of_the_same_labelled_title_are_one_work():
    rows = [(FIRST, "First Lie Told: A Graphic Novel", AUTHOR)]

    assert two_phase.matching_work_id(rows, "first lie told: a graphic novel", AUTHOR) == FIRST


def test_a_whole_title_match_wins_over_a_match_without_the_kind_label():
    rows = [(FIRST, "First Lie Told: A Novel", AUTHOR), (SECOND, "First Lie Told", AUTHOR)]

    assert two_phase.matching_work_ids(rows, "first lie told", AUTHOR) == [SECOND, FIRST]


# --- titles are bounded before any label is looked for (PR #306 review) --------------------------


def test_whitespace_is_collapsed_before_a_label_is_looked_for(monkeypatch):
    """PR #306 review: `_title_keys` ran a label pattern on the title as written, inside
    sessions and under the creation locks; 400 spaces inside a title took seconds. Every label
    function is handed the title with its whitespace collapsed."""
    seen = []
    real = two_phase._without_kind_label
    monkeypatch.setattr(two_phase, "_without_kind_label", lambda title: seen.append(title) or real(title))
    spaced = "First" + " " * 400 + "Lie\tTold :   A" + " " * 400 + "Novel"

    keys = two_phase._title_keys(spaced)

    assert seen and all("  " not in title and "\t" not in title for title in seen)
    assert keys == two_phase._title_keys("First Lie Told : A Novel")._replace(title=keys.title)
    assert keys.title == "First Lie Told : A Novel"
    assert keys.plain == "first lie told"


def test_a_title_longer_than_any_real_title_gets_no_label_handling(monkeypatch):
    """Assert on the path taken, not on the clock: above `MAX_TITLE_CHARS` neither label
    function is called, and the title matches only in full."""
    from agentic_librarian.pitches import title_match

    def never(*_args, **_kwargs):
        raise AssertionError("a label was looked for in an over-long title")

    monkeypatch.setattr(two_phase, "_without_kind_label", never)
    monkeypatch.setattr(title_match, "without_series_label", never)
    long_title = "Lie " * 200 + ": A Novel (The Cindermarch, #1)"
    assert len(long_title) > title_match.MAX_TITLE_CHARS

    keys = two_phase._title_keys(long_title)

    assert (keys.unlabelled, keys.plain, keys.plain_unlabelled) == (None, None, None)
    assert keys.forms() == {keys.full}
    assert two_phase._same_title(keys, two_phase._title_keys(long_title.upper()))
    assert not two_phase._same_title(keys, two_phase._title_keys("Lie " * 200))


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


def test_the_author_spelled_as_asked_wins_over_another_author_whose_name_folds_alike():
    """PR #295 re-review: "Ali Smith" and "A. Li Smith" fold to one key. With a book of the
    same title by each, asking for Ali Smith's returned the lowest id, which could be the
    other author's. The credit spelled as asked (case and whitespace aside) now comes first,
    whatever the ids and the row order."""
    for hers, the_others in ((FIRST, SECOND), (SECOND, FIRST)):
        rows = [(the_others, "Autumn", "A. Li Smith"), (hers, "Autumn", "Ali Smith")]
        for ordered in (rows, rows[::-1]):
            assert two_phase.matching_work_id(ordered, "autumn!", "Ali Smith") == hers
            assert two_phase.matching_work_id(ordered, "autumn!", "  ali   SMITH ") == hers
            assert two_phase.matching_work_id(ordered, "Autumn", "a. li smith") == the_others
            assert two_phase.matching_work_ids(ordered, "autumn!", "Ali Smith") == [hers, the_others]
    # Neither spelled as asked: the lowest id, as before.
    rows = [(SECOND, "Autumn", "A. Li Smith"), (FIRST, "Autumn", "Ali Smith")]
    assert two_phase.matching_work_id(rows, "Autumn", "ALI-SMITH") == FIRST


def test_matches_say_which_works_are_spelled_as_asked():
    """The eval seeding keeps the work the old rule found (PR #295 re-review): each match
    says whether its title and one credit equal what was asked, case and whitespace aside."""
    rows = [
        (FIRST, "Emberwing (The Cindermarch, #1)", AUTHOR),
        (SECOND, "Emberwing", "Jamie S.A. Carrow"),
        (SECOND, "Emberwing", "Rowan Pell"),
    ]

    matches = two_phase.matching_works(rows, "  emberwing ", "jamie s.a. carrow")

    assert [(m.work_id, m.spelled_as_asked) for m in matches] == [(SECOND, True), (FIRST, False)]
    assert [m.spelled_as_asked for m in two_phase.matching_works(rows, "Emberwing", AUTHOR)] == [False, False]


def test_no_candidates_is_no_work():
    assert two_phase.matching_work_id([], TITLE, AUTHOR) is None


# --- the two queries (CLAUDE.md rule 4: compiled here, executed in CI) ---------------------------
#
# PR #295 review: the first version narrowed in SQL by the title's ASCII letters and digits,
# which kept out rows the rule accepts ("Butcher and Blackbird" against "Butcher & Blackbird
# (...)", "Les Miserables" against "Les Misérables"). The narrowing is now by author, folded
# in Python, so the title never reaches SQL and the whole title rule applies.

A1 = UUID("00000000-0000-0000-0000-0000000000a1")
A2 = UUID("00000000-0000-0000-0000-0000000000a2")
A3 = UUID("00000000-0000-0000-0000-0000000000a3")


def _sql(statement) -> str:
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


def test_the_author_query_reads_two_columns_of_every_author():
    # Column-explicit: no entity load of a model a migration may alter (rule 11).
    assert _sql(two_phase.author_names_select()) == "SELECT authors.id, authors.name FROM authors"


def test_the_works_query_is_column_explicit_and_keyed_by_author_id_only():
    statement = two_phase.works_by_authors_select([A1, A3])
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})

    assert " ".join(str(compiled).split()) == (
        "SELECT works.id, works.title, authors.name FROM work_contributors"
        " JOIN works ON works.id = work_contributors.work_id"
        " JOIN authors ON authors.id = work_contributors.author_id"
        " WHERE work_contributors.author_id IN (%(author_id_1_1)s::UUID, %(author_id_1_2)s::UUID)"
    )
    assert compiled.params == {"author_id_1_1": A1, "author_id_1_2": A3}


def test_the_works_query_can_be_held_to_one_role():
    """The eval seeding keeps its rule that the name must be credited as Author."""
    statement = two_phase.works_by_authors_select([A1], role="Author")
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})

    assert str(compiled).rstrip().endswith("AND work_contributors.role = %(role_1)s")
    assert compiled.params == {"author_id_1_1": A1, "role_1": "Author"}


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Session:
    """A session that answers the two lookup queries and records everything else asked of it."""

    def __init__(self, authors=(), works=()):
        self._authors, self._works = authors, works
        self.statements = []
        self.lock_keys = []
        self.writes = []

    def execute(self, statement, params=None):
        self.statements.append(statement)
        sql = " ".join(str(statement).split())
        if "pg_advisory_xact_lock" in sql:
            self.lock_keys.append(params["k"])
            return None
        return _Result(self._works if "work_contributors" in sql else self._authors)

    def add(self, obj):
        self.writes.append(("add", obj))

    def flush(self):
        self.writes.append(("flush", None))

    def get_bind(self):
        return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()

    @property
    def lookups(self) -> list[str]:
        """Which lookup queries ran, in order."""
        kinds = []
        for statement in self.statements:
            sql = " ".join(str(statement).split())
            if "pg_advisory_xact_lock" not in sql:
                kinds.append("works" if "work_contributors" in sql else "authors")
        return kinds


AUTHORS = [(A1, AUTHOR), (A2, "Rowan Pell"), (A3, "JAMIE SA CARROW")]


def _author_ids_asked_for(session: _Session) -> list[UUID]:
    (works_query,) = [s for s in session.statements if "work_contributors" in str(s)]
    compiled = works_query.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
    return list(compiled.params.values())


def test_the_lookup_folds_every_author_name_in_python_and_asks_for_their_works_only():
    """PR #295 review: every spelling of the author is found, and the title is not part of
    either query, so no title the rule accepts can be narrowed out."""
    session = _Session(AUTHORS, [(FIRST, "Butcher & Blackbird (The Ruinous Love Trilogy, #1)", AUTHOR)])

    assert two_phase.find_existing_work(session, "Butcher and Blackbird", "Jamie S.A. Carrow") == FIRST

    assert session.lookups == ["authors", "works"]
    assert _author_ids_asked_for(session) == [A1, A3]
    for statement in session.statements:
        params = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True}).params
        assert not any(isinstance(value, str) for value in params.values())  # no title, no name


def test_an_author_the_catalog_does_not_hold_costs_one_query():
    session = _Session(AUTHORS, [(FIRST, TITLE, AUTHOR)])

    assert two_phase.find_existing_work(session, TITLE, "Nobody At All") is None
    assert two_phase.find_existing_works(session, TITLE, "Nobody At All") == []

    assert session.lookups == ["authors", "authors"]


@pytest.mark.parametrize("author", ["", "   "])
def test_no_author_finds_nothing_and_asks_nothing(author):
    """The import worker passes an empty author for a row without one; as before, that row
    matches no work."""
    session = _Session(AUTHORS, [(FIRST, TITLE, AUTHOR)])

    assert two_phase.find_existing_work(session, TITLE, author) is None

    assert session.statements == []


def test_find_existing_works_lists_every_match_best_first():
    labelled, bare = (FIRST, "Emberwing (The Cindermarch, #1)", AUTHOR), (SECOND, "Emberwing", AUTHOR)
    session = _Session(AUTHORS, [labelled, bare, (A2, "Another Book", AUTHOR)])

    assert two_phase.find_existing_works(session, "emberwing", "Jamie S.A. Carrow") == [SECOND, FIRST]
    assert two_phase.find_existing_work(session, "emberwing", "Jamie S.A. Carrow") == SECOND


# --- enrich_fast ------------------------------------------------------------------------------


class _Manager:
    def __init__(self, works_per_session):
        self._works_per_session = list(works_per_session)
        self.sessions: list[_Session] = []

    @contextlib.contextmanager
    def get_session(self):
        session = _Session(AUTHORS, self._works_per_session[len(self.sessions)])
        self.sessions.append(session)
        yield session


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
    assert session.lookups == ["authors", "works"]
    assert session.lock_keys == [] and session.writes == []


def _enrich_past_the_scouts(monkeypatch, manager, title: str, author: str):
    """`enrich_fast` for a book the first lookup misses, with scouts that answer at once."""
    called = []
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: None)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: {"Title": title, "write_fallback_tropes": False})
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(two_phase, "_persist_row", lambda *a, **k: called.append("persist"))
    monkeypatch.setattr(two_phase.web_fallback, "mark", lambda *a, **k: called.append("mark"))
    return two_phase.enrich_fast(title, author, "ebook"), called


def test_enrich_fast_rechecks_with_the_same_rule_after_the_scouts(monkeypatch):
    """A concurrent add of the same book under another punctuation lands while the scouts run
    (#94/#95): the write session's re-check must find it and persist nothing."""
    manager = _Manager([[], [(FIRST, TITLE, AUTHOR)]])

    result, called = _enrich_past_the_scouts(monkeypatch, manager, TITLE, "Jamie S A Carrow")

    assert result == (FIRST, False)
    assert called == ["mark"]  # the (absent) web search is marked; no persist
    write_session = manager.sessions[1]
    assert write_session.writes == []
    # The lock is taken before the re-check reads.
    assert "pg_advisory_xact_lock" in str(write_session.statements[0])
    assert write_session.lookups == ["authors", "works"]


# --- GH #300: held under its other title (the rule: test_same_volume.py) ---------------------------


def _look_up_rivers(monkeypatch, held, manager):
    """`enrich_fast` for "Rivers of London" by a scouted row with one Hardcover link. `held` is what
    the search by series and position answers; it is given the session and the row."""
    from agentic_librarian.enrichment import same_volume

    row = {
        "Title": "Rivers of London",
        "series_links": [{"series_id": 2002, "name": "Rivers of London", "position": 1, "details": "1"}],
        "series_record": {"hardcover_book_id": 700, "title": "Rivers of London", "alternative_titles": ["Midnight Riot"]},
    }  # fmt: skip
    called = []
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: None)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: dict(row))
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(same_volume, "find_held", held)
    monkeypatch.setattr(
        two_phase, "_persist_row", lambda session, row: called.append("persist") or SimpleNamespace(id=SECOND)
    )
    monkeypatch.setattr(two_phase, "_request_series_order", lambda work_id: called.append(("order", work_id)))
    monkeypatch.setattr(two_phase.web_fallback, "mark", lambda session, *a: called.append(("mark", *a)))
    return two_phase.enrich_fast("Rivers of London", AUTHOR, "ebook"), called


def _held_as_midnight_riot():
    from agentic_librarian.enrichment.same_volume import HeldBook

    return HeldBook(FIRST, "Midnight Riot", UUID(int=20), 2002, Decimal("1"), 700, "Rivers of London")


def test_a_book_held_under_its_other_title_is_returned_and_nothing_is_stored(monkeypatch, capsys):
    """What a caller is told is what it is told for any book already held: that work's id, and not
    new, so the reader's book goes on it and no deep pass is queued."""
    manager, seen = _Manager([[], []]), {}

    def find_held(session, row, *, title, author):
        seen.update(
            session=session, title=title, author=author, links=[link.hardcover_series_id for link in row["work_series"]]
        )
        return _held_as_midnight_riot()

    result, called = _look_up_rivers(monkeypatch, find_held, manager)

    assert result == (FIRST, False)
    assert called == [("mark", None, "existing", FIRST)]  # no persist, no order question
    write_session = manager.sessions[1]
    assert write_session.writes == []
    # Asked under the lock, after the look-up by title, in the session that would have stored it.
    assert seen == {"session": write_session, "title": "Rivers of London", "author": AUTHOR, "links": [2002]}
    assert write_session.lookups == ["authors", "works"]
    # One line, with both books as the catalog and Hardcover name them, and nothing of the request.
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {
            "severity": "INFO",
            "message": "work_reused",
            "work_id": str(FIRST),
            "title": "Midnight Riot",
            "series_id": str(UUID(int=20)),
            "hardcover_series_id": 2002,
            "position": 1,
            "hardcover_book_id": 700,
            "hardcover_title": "Rivers of London",
        }
    ]


def test_a_book_not_held_is_stored_as_before(monkeypatch, capsys):
    manager = _Manager([[], []])

    result, called = _look_up_rivers(monkeypatch, lambda *a, **k: None, manager)

    assert result == (SECOND, True)
    assert called == ["persist", ("mark", None, None, SECOND), ("order", SECOND)]
    assert capsys.readouterr().out == ""


def test_a_book_found_by_its_title_is_never_looked_for_by_its_place(monkeypatch):
    """The re-check by title wins: the reuse can only ever stand in for a new work."""
    manager = _Manager([[], [(FIRST, "Rivers of London", AUTHOR)]])

    result, called = _look_up_rivers(monkeypatch, lambda *a, **k: pytest.fail("looked for by place"), manager)

    assert result == (FIRST, False)
    assert called == [("mark", None, "existing", FIRST)]


def test_the_place_is_locked_with_the_title_keys_in_one_sorted_order(monkeypatch):
    """Two look-ups under two titles share only the place's key. All keys are sorted together: two
    creators that took them in two orders could wait for each other for ever."""
    manager = _Manager([[], []])

    _look_up_rivers(monkeypatch, lambda *a, **k: None, manager)

    write_session = manager.sessions[1]
    assert write_session.lock_keys == ["hardcover-series:2002:1", "rivers of london|jamiesacarrow"]
    kinds = ["lock" if "pg_advisory_xact_lock" in str(s) else "lookup" for s in write_session.statements]
    assert kinds == ["lock", "lock", "lookup", "lookup"]


def _lock_keys_taken(monkeypatch, title: str, author: str) -> list[str]:
    manager = _Manager([[], [(FIRST, title, author)]])
    _enrich_past_the_scouts(monkeypatch, manager, title, author)
    return manager.sessions[1].lock_keys


def test_the_creation_lock_is_taken_on_the_folded_keys_not_on_the_spelling(monkeypatch):
    """PR #295 review: the earlier test saw that a lock statement ran and never looked at its
    key, so a lock keyed on the raw spelling passed. GH #95's lock serializes concurrent
    creators of one book; two spellings of it must ask for the same key."""
    one = _lock_keys_taken(monkeypatch, TITLE, AUTHOR)
    other = _lock_keys_taken(monkeypatch, "the  MERCY of tides!", "Jamie S.A. Carrow")
    different_book = _lock_keys_taken(monkeypatch, "The Mercy of Tides 2", AUTHOR)
    different_author = _lock_keys_taken(monkeypatch, TITLE, "Rowan Pell")

    assert one == other == ["mercy of tides|jamiesacarrow"]
    assert one == two_phase._creation_lock_keys(TITLE, AUTHOR)
    assert not set(one) & set(different_book)
    assert not set(one) & set(different_author)


def test_every_creation_lock_key_is_taken_before_the_recheck_reads(monkeypatch):
    """PR #295 re-review: a labelled title has two keys, and nothing pinned that enrich_fast
    takes both. Taking only the first leaves "Emberwing" and "Emberwing (The Cindermarch,
    #1)" on different locks again. Both, in sorted order, and before the lookup."""
    title = "Emberwing (The Cindermarch, #1)"
    manager = _Manager([[], [(FIRST, title, AUTHOR)]])

    _enrich_past_the_scouts(monkeypatch, manager, title, AUTHOR)

    write_session = manager.sessions[1]
    expected = ["emberwing the cindermarch 1|jamiesacarrow", "emberwing|jamiesacarrow"]
    assert write_session.lock_keys == expected == two_phase._creation_lock_keys(title, AUTHOR)
    kinds = ["lock" if "pg_advisory_xact_lock" in str(s) else "lookup" for s in write_session.statements]
    assert kinds == ["lock", "lock", "lookup", "lookup"]
    # A bare request for the same book asks for one of those two keys.
    assert set(two_phase._creation_lock_keys("Emberwing", "Jamie S.A. Carrow")) < set(expected)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Emberwing", "Emberwing (The Cindermarch, #1)"),
        ("Emberwing (The Cindermarch, #1)", "emberwing (the cindermarch #1)"),
        # PR #295 review: the label written out as words. The lookup matches these two in
        # full; a single key per title (the unlabelled one when there is a label) did not.
        ("Emberwing The Cindermarch 1", "Emberwing (The Cindermarch, #1)"),
        ("Butcher and Blackbird", "Butcher & Blackbird (The Ruinous Love Trilogy, #1)"),
        ("Les Miserables", "Les Misérables"),
        ("First Lie Told", "First Lie Told: A Novel"),
        ("First Lie Told: A Novel (The Cindermarch, #1)", "First Lie Told"),
        ("First Lie Told - Stories", "First Lie Told"),
    ],
)
def test_every_pair_the_lookup_treats_as_one_book_shares_a_creation_lock(one, other):
    """Whenever the lookup would return one title's work for the other, their creators wait
    for each other. Keys come sorted, so two creators taking two keys each cannot deadlock."""
    assert two_phase.matching_work_id([(FIRST, one, AUTHOR)], other, "Jamie S.A. Carrow") == FIRST

    keys_one = two_phase._creation_lock_keys(one, AUTHOR)
    keys_other = two_phase._creation_lock_keys(other, "Jamie S.A. Carrow")

    assert set(keys_one) & set(keys_other)
    assert keys_one == sorted(keys_one) and keys_other == sorted(keys_other)


def test_two_volumes_that_only_share_their_base_title_do_not_match_but_do_share_a_lock():
    """Stated, not hidden: they wait for each other for a moment and are still two books."""
    first, second = "Emberwing (The Cindermarch, #1)", "Emberwing (The Cindermarch, #2)"

    assert two_phase.matching_work_id([(FIRST, first, AUTHOR)], second, AUTHOR) is None
    assert set(two_phase._creation_lock_keys(first, AUTHOR)) & set(two_phase._creation_lock_keys(second, AUTHOR))


# --- which part of the rule matched (PR #306 review, for the works-merge tool) -------------------


@pytest.mark.parametrize(
    ("one", "other", "expected"),
    [
        ("Emberwing", "emberwing!", two_phase.TitleMatch(two_phase.SAME_TITLE, None, None)),
        (
            "Emberwing",
            "Emberwing (The Cindermarch, #1)",
            two_phase.TitleMatch(two_phase.WITHOUT_SERIES_LABEL, "Emberwing", "(The Cindermarch, #1)"),
        ),
        (
            "Emberwing  (The Cindermarch, #2).",
            "The Emberwing",
            two_phase.TitleMatch(two_phase.WITHOUT_SERIES_LABEL, "The Emberwing", "(The Cindermarch, #2)."),
        ),
        ("Emberwing (The Cindermarch, #1)", "Emberwing (The Cindermarch, #2)", None),
        ("Mistborn", "Mistborn: Secret History", None),
        # A kind-of-book label is a part of the rule with a name of its own (GH #285): the
        # works-merge tool lists such a pair and never merges on it.
        (
            "First Lie Told",
            "First Lie Told: A Novel",
            two_phase.TitleMatch(two_phase.WITHOUT_KIND_LABEL, "First Lie Told", ": A Novel"),
        ),
        (
            "the first lie told!",
            "First  Lie Told - Stories",
            two_phase.TitleMatch(two_phase.WITHOUT_KIND_LABEL, "the first lie told!", "- Stories"),
        ),
        # Under a series label too: both labels are what was dropped.
        (
            "First Lie Told",
            "First Lie Told: A Novel (The Cindermarch, #1)",
            two_phase.TitleMatch(two_phase.WITHOUT_KIND_LABEL, "First Lie Told", ": A Novel (The Cindermarch, #1)"),
        ),
        # The same labelled title twice is the same title; the series label alone is that kind.
        (
            "First Lie Told: A Novel",
            "first lie told: a novel",
            two_phase.TitleMatch(two_phase.SAME_TITLE, None, None),
        ),
        (
            "First Lie Told: A Novel",
            "First Lie Told: A Novel (The Cindermarch, #1)",
            two_phase.TitleMatch(two_phase.WITHOUT_SERIES_LABEL, "First Lie Told: A Novel", "(The Cindermarch, #1)"),
        ),
        # Label against bare only, and only the ten labels.
        ("First Lie Told: A Novel", "First Lie Told: A Memoir", None),
        ("First Lie Told (The Cindermarch, #1)", "First Lie Told: A Novel", None),
        ("First Lie Told", "First Lie Told: A Prequel Novella", None),
    ],
)
def test_the_rule_says_which_of_its_parts_made_two_titles_one(one, other, expected):
    """PR #306 review: the works-merge tool applies pairs found by this rule. It must know HOW
    two titles matched, so that a kind of match added to the rule later is not merged on the
    strength of a `why:` line written for another kind."""
    assert two_phase.title_match(one, other) == expected
    assert two_phase.title_match(other, one) == expected
    # One rule: the lookup's own comparison says yes exactly when a kind is named.
    assert two_phase._same_title(two_phase._title_keys(one), two_phase._title_keys(other)) is (expected is not None)


def test_a_kind_label_match_a_derivative_check_refuses_has_no_kind(monkeypatch):
    """The derivative guard stands in front of the kind-label part in `title_match` as it does
    in the lookup: one decision (`_match_kind`), so the two cannot disagree."""
    monkeypatch.setattr(two_phase, "is_derivative", lambda *_titles: True)

    assert two_phase.title_match("First Lie Told", "First Lie Told: A Novel") is None
    assert two_phase.title_match("First Lie Told", "First Lie Told (The Cindermarch, #1)") is not None
