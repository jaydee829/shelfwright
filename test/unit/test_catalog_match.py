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
from agentic_librarian.scouts import metadata_scout as md_scout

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


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        ("First Lie Told: A Novel", "First Lie Told"),
        ("First Lie Told", "First Lie Told: A Novel"),
        ("First Lie Told: a novel", "First Lie Told : A Novel"),
        ("First Lie Told: A Memoir", "First Lie Told"),
        ("First Lie Told: An Epic Fantasy Adventure", "First Lie Told"),
        ("First Lie Told: Stories", "First Lie Told"),
        ("First Lie Told Collector's Edition", "First Lie Told"),
        # The kind label under a series label, and against one.
        ("First Lie Told: A Novel (The Cindermarch, #1)", "First Lie Told"),
        ("First Lie Told (The Cindermarch, #1)", "First Lie Told: A Novel"),
    ],
)
def test_a_kind_of_book_label_is_not_part_of_the_title(catalog_title, asked_title):
    """Prod held "First Lie Wins" beside "First Lie Wins: A Novel". The label says what kind of
    book it is, not which: the closed list the scouts already use (`record_guard.strip_labels`)
    is dropped from both titles."""
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, AUTHOR) == FIRST


@pytest.mark.parametrize(
    ("catalog_title", "asked_title"),
    [
        # The same list also drops ": A Graphic Novel", which is another book: the scouts'
        # derivative check stands in front of it here as it does there.
        ("First Lie Told: A Graphic Novel", "First Lie Told"),
        ("First Lie Told", "First Lie Told: A Graphic Novel"),
        ("First Lie Told: A Graphic Novel", "First Lie Told: A Novel"),
        ("First Lie Told: A Manga Adventure", "First Lie Told"),
        ("First Lie Told: An Unofficial Companion Story", "First Lie Told"),
        # No general subtitle stripping.
        ("Mistborn: Secret History", "Mistborn"),
        ("Mistborn", "Mistborn: Secret History"),
        ("First Lie Told: The Novel of the Year", "First Lie Told"),
        ("First Lie Told: A Novel Approach to Lying", "First Lie Told"),
        ("First Lie Told: A Novel", "Second Lie Told: A Novel"),
        # Two volumes stay two books whatever label follows them.
        ("First Lie Told (The Cindermarch, #1)", "First Lie Told: A Novel (The Cindermarch, #2)"),
    ],
)
def test_a_label_that_names_another_book_or_a_real_subtitle_is_still_part_of_the_title(catalog_title, asked_title):
    rows = [(FIRST, catalog_title, AUTHOR)]

    assert two_phase.matching_work_id(rows, asked_title, AUTHOR) is None


def test_two_copies_of_the_same_graphic_novel_are_one_work():
    rows = [(FIRST, "First Lie Told: A Graphic Novel", AUTHOR)]

    assert two_phase.matching_work_id(rows, "first lie told: a graphic novel", AUTHOR) == FIRST


def test_a_whole_title_match_wins_over_a_match_without_the_kind_label():
    rows = [(FIRST, "First Lie Told: A Novel", AUTHOR), (SECOND, "First Lie Told", AUTHOR)]

    assert two_phase.matching_work_ids(rows, "first lie told", AUTHOR) == [SECOND, FIRST]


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
        ("First Lie Told (The Cindermarch, #1)", "First Lie Told: A Novel"),
        ("First Lie Told Collector's Edition", "First Lie Told: A Memoir"),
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


# --- a book published under two titles (GH #285) ------------------------------------------------
#
# The eval runs of 2026-12-16 asked for "Rivers of London" while the catalog held the book as
# "Midnight Riot". Made up here: "The Lantern Tide" (one country) / "Midnight Ferry" (another).

UK, US = "The Lantern Tide", "Midnight Ferry"
THIRD = UUID("00000000-0000-0000-0000-00000000000c")


def _lookup(works, title: str, also) -> list[two_phase.WorkMatch]:
    return two_phase.find_work_matches(_Session(AUTHORS, works), title, AUTHOR, also=also)


def test_a_book_is_found_under_its_other_title():
    assert _lookup([(FIRST, US, AUTHOR)], UK, [US]) == [two_phase.WorkMatch(FIRST, spelled_as_asked=False)]
    assert _lookup([(FIRST, US, AUTHOR)], UK, []) == []


def test_the_other_title_is_matched_by_the_same_rule_as_the_title_asked_for():
    """Folded, and with or without a series or kind label; and by the same author only."""
    assert [m.work_id for m in _lookup([(FIRST, "Midnight Ferry (Low Tide, #1)", AUTHOR)], UK, ["midnight ferry"])] == [
        FIRST
    ]
    assert [m.work_id for m in _lookup([(FIRST, "Midnight Ferry: A Novel", AUTHOR)], UK, [US])] == [FIRST]
    assert _lookup([(FIRST, US, "Rowan Pell")], UK, [US]) == []


@pytest.mark.parametrize(
    "stored",
    [
        "Midnight Ferry: The Crossing",  # another book whose title begins with the other title
        "Midnight Ferry 2",
        "Midnight",
        "The Ferry",
    ],
)
def test_the_other_title_matches_in_full_only(stored):
    assert _lookup([(FIRST, stored, AUTHOR)], UK, [US]) == []


def test_works_found_under_the_title_asked_for_come_first_then_the_other_titles_in_order():
    works = [(THIRD, "The Night Boat", AUTHOR), (SECOND, US, AUTHOR), (FIRST, UK, AUTHOR), (FIRST, US, AUTHOR)]

    matches = _lookup(works, UK, [US, "The Night Boat", US])

    assert matches == [
        two_phase.WorkMatch(FIRST, spelled_as_asked=True),
        two_phase.WorkMatch(SECOND, spelled_as_asked=False),
        two_phase.WorkMatch(THIRD, spelled_as_asked=False),
    ]


def test_other_titles_cost_no_further_query():
    session = _Session(AUTHORS, [(FIRST, US, AUTHOR)])

    two_phase.find_existing_work(session, UK, AUTHOR, also=[US, "The Night Boat", "La marea del farol"])

    assert session.lookups == ["authors", "works"]


def test_the_creation_lock_covers_every_title_the_recheck_looks_under():
    """Whatever the re-check can match holds a key the creator of that work held: it stored
    the title it asked for, and its keys were that title's forms."""
    keys = two_phase._creation_lock_keys(UK, AUTHOR, [US, "Midnight Ferry: A Novel (Low Tide, #1)"])

    assert keys == sorted(keys)
    assert set(two_phase._creation_lock_keys(UK, AUTHOR)) < set(keys)
    assert set(two_phase._creation_lock_keys(US, "Jamie S.A. Carrow")) < set(keys)
    assert set(two_phase._creation_lock_keys("midnight ferry (Low Tide, #1)", AUTHOR)) & set(keys)
    assert not set(two_phase._creation_lock_keys("The Night Boat", AUTHOR)) & set(keys)
    assert two_phase._creation_lock_keys(UK, AUTHOR, []) == two_phase._creation_lock_keys(UK, AUTHOR)


class Hardcover(md_scout.BaseScout):
    """A catalog scout answering with one recorded-style record: the keys `HardcoverScout.search`
    returns, `alternative_titles` among them, as Hardcover lists a first volume."""

    catalog_record = True

    def __init__(self, open_sessions):
        super().__init__()
        self._open_sessions = open_sessions
        self.sessions_open_during_search: list[int] = []

    def search(self, title, author, **kwargs):
        self.sessions_open_during_search.append(self._open_sessions())
        return {
            "title": UK,
            "contributors": [{"name": AUTHOR, "role": "Author"}],
            "isbn_13": None,
            "page_count": 392,
            "description": "A ferryman who works nights.",
            "genres": ["Fantasy"],
            "moods": [],
            "series_names": ["Low Tide"],
            "series_position": 1.0,
            "alternative_titles": ["Die Laternenflut", US, "Low Tide", "The Lantern Tide Books 1-3 Boxed Set", UK],
            "compilation": False,
            "direct_candidate": True,
        }


class _CountingManager(_Manager):
    """`_Manager` that knows how many of its sessions are open."""

    open = 0

    @contextlib.contextmanager
    def get_session(self):
        with super().get_session() as session:
            self.open += 1
            try:
                yield session
            finally:
                self.open -= 1


def _enrich_through_the_real_merge(monkeypatch, manager: _CountingManager, title: str):
    """`enrich_fast` with the real `_run_scouts` and `ScoutManager.enrich` around one catalog
    record; only persist, the embedding warm-up and the web-search mark are replaced."""
    scout = Hardcover(lambda: manager.open)
    scouts = md_scout.ScoutManager()
    scouts.register_scout(scout, priority=1)
    persisted = []
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: scouts)
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(two_phase, "_persist_row", lambda session, row: persisted.append(dict(row)))
    monkeypatch.setattr(two_phase.web_fallback, "mark", lambda *a, **k: None)
    return two_phase.enrich_fast(title, AUTHOR, "ebook"), scout, persisted


@pytest.mark.parametrize(("asked", "stored"), [(UK, US), (US, UK)])
def test_enrich_fast_finds_the_book_the_catalog_holds_under_its_other_title(monkeypatch, asked, stored):
    """The whole path at unit level: the first lookup misses, the scouts run with no session
    open (#94), the accepted record names the other title, and the re-check under the creation
    lock finds the stored work. Nothing is persisted."""
    stored_work = [(FIRST, stored, AUTHOR)]
    manager = _CountingManager([stored_work, stored_work])

    result, scout, persisted = _enrich_through_the_real_merge(monkeypatch, manager, asked)

    assert result == (FIRST, False)
    assert persisted == []
    assert scout.sessions_open_during_search == [0]
    read_session, write_session = manager.sessions
    assert read_session.lookups == ["authors", "works"] and read_session.lock_keys == []
    assert write_session.writes == []
    # Every lock is taken before the re-check reads, and the stored title's key is among them.
    kinds = ["lock" if "pg_advisory_xact_lock" in str(s) else "lookup" for s in write_session.statements]
    assert kinds == ["lock"] * len(write_session.lock_keys) + ["lookup", "lookup"]
    assert write_session.lock_keys == sorted(write_session.lock_keys)
    assert set(two_phase._creation_lock_keys(stored, AUTHOR)) <= set(write_session.lock_keys)
    assert set(two_phase._creation_lock_keys(asked, AUTHOR)) <= set(write_session.lock_keys)


def test_enrich_fast_does_not_take_a_series_name_or_a_boxed_set_for_the_book(monkeypatch):
    """The record lists its series ("Low Tide") and a boxed set among its alternative titles.
    A stored book titled like either is another work: the new book is created."""
    other_books = [(FIRST, "Low Tide", AUTHOR), (SECOND, "The Lantern Tide Books 1-3 Boxed Set", AUTHOR)]
    manager = _CountingManager([other_books, other_books])

    result, _scout, persisted = _enrich_through_the_real_merge(monkeypatch, manager, UK)

    assert result is None  # the stand-in persist returns no work
    assert len(persisted) == 1
    row = persisted[0]
    assert row["Title"] == UK
    assert "other_titles" not in row and "alternative_titles" not in row
    assert not any("low tide|" in key or "boxed" in key for key in manager.sessions[1].lock_keys)


def test_enrich_fast_with_no_other_title_takes_the_locks_and_looks_up_as_before(monkeypatch):
    manager = _Manager([[], []])

    _enrich_past_the_scouts(monkeypatch, manager, TITLE, AUTHOR)

    assert manager.sessions[1].lock_keys == two_phase._creation_lock_keys(TITLE, AUTHOR)
