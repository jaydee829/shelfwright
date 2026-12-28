"""GH #300 ("Slice (a): identity", part 2): a lookup reuses a work the catalog holds under the
book's other title only when two facts agree (enrichment/same_volume.py).

Every row of the design's table of false-match risks has a case here, and so has each way the
first attempt at this went wrong (PR #306, bugs.md): Hardcover's alternative titles also hold the
series, boxed sets, excerpts, parts and other volumes. A refusal only ever means a new work, as
before. The rule is tested over catalog rows built by hand; the statements are compiled here and
run in CI (test/integration/test_same_volume_db.py)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SAWarning

from agentic_librarian.enrichment import same_volume
from agentic_librarian.series import names, service
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, OPERATOR, TITLE_LABEL, SeriesLink
from agentic_librarian.series.service import Catalog, SeriesRow, StoredLink

AARONOVITCH = "Ben Aaronovitch"
RIVERS_ID, UNIVERSE_ID = 2002, 7007
RIVERS, UNIVERSE, LABEL_ROW = UUID(int=20), UUID(int=21), UUID(int=22)
HELD = UUID(int=1)


def link(position=1, series_id=RIVERS_ID, name="Rivers of London", *, end=None, compilation=False, source=HARDCOVER,
         agreed_with=None) -> SeriesLink:  # fmt: skip
    return SeriesLink(
        name=name,
        key=names.series_key(name),
        position=None if position is None else Decimal(str(position)),
        position_end=None if end is None else Decimal(str(end)),
        is_compilation=compilation,
        source=source,
        agreed_with=agreed_with,
        hardcover_series_id=series_id,
    )


def record(title="Rivers of London", others=("Rivers of London", "Midnight Riot", "Die Flüsse von London")) -> dict:
    return {"hardcover_book_id": 700, "title": title, "alternative_titles": list(others)}


def row(*links: SeriesLink, found: dict | None = None) -> dict:
    return {"Title": "asked", "work_series": list(links) or [link()], "series_record": found or record()}


# --- fact 2: the held title is one of the record's other titles --------------------------------------


def other_title(asked: str, held: str, found: dict | None = None, links=None) -> bool:
    return same_volume.is_other_title(found or record(), asked=asked, held=held, links=links or [link()])


@pytest.mark.parametrize(
    "held",
    ["Midnight Riot", "midnight riot", "Midnight Riot (Rivers of London, #1)", "Midnight Riot (Peter Grant, #1)"],
)
def test_a_book_held_under_its_other_title_is_recognised(held):
    """The owner's example. The import stores the title with its label."""
    assert other_title("Rivers of London", held)


def test_a_title_the_record_does_not_list_is_another_book():
    """The design's "wrong entry at the source": two books entered at one position. The place agrees, the
    title does not, and one fact alone makes a new work."""
    assert not other_title("Rivers of London", "Moon Over Soho")


def test_a_title_that_differs_by_a_kind_label_is_not_taken():
    """A bare "X" and "X: Stories" can be two books; the works merge does not merge on that either."""
    assert not other_title("Rivers of London", "Midnight Riot: Stories")


@pytest.mark.parametrize("others", [None, "Midnight Riot", [], [None, 7]])
def test_no_usable_list_of_other_titles_is_no_second_fact(others):
    found = {"hardcover_book_id": 700, "title": "Rivers of London", "alternative_titles": others}

    assert not other_title("Rivers of London", "Midnight Riot", found)


def test_past_the_first_volume_the_series_name_is_not_the_books_other_title():
    """Recorded live: "Whirlwind" (The X-Files, #2) lists "The X-Files". Who asks for that, or holds
    a book by that name, does not mean the second volume."""
    x_files = [link(2, 311, "The X-Files")]
    found = record("Whirlwind", ("Whirlwind", "The X-Files: Whirlwind", "The X-Files"))

    assert not other_title("Whirlwind", "The X-Files", found, x_files)
    assert not other_title("The X-Files", "Whirlwind", found, x_files)
    assert other_title("Whirlwind", "The X-Files: Whirlwind", found, x_files)


@pytest.mark.parametrize("own", ["Rivers of London", "Midnight Riot"])
def test_a_series_is_named_after_its_first_volume(own):
    """The owner's example, whichever of the two titles is Hardcover's own. In the catalog of
    2026-12-26 every one of the 68 placed works titled as its series is number 1."""
    found = record(own, ("Rivers of London", "Midnight Riot"))

    assert other_title("Rivers of London", "Midnight Riot", found)
    assert other_title("Midnight Riot", "Rivers of London", found)


def test_a_book_titled_as_its_series_still_answers_to_that_title():
    """The first book of "Dungeon Crawler Carl" has that title too."""
    carl = [link(1, 12717, "Dungeon Crawler Carl")]
    found = record("Dungeon Crawler Carl: A LitRPG/Gamelit Adventure", ("Dungeon Crawler Carl",))

    assert other_title("Dungeon Crawler Carl Book 1", "Dungeon Crawler Carl", found, carl)


@pytest.mark.parametrize(
    ("asked", "held", "found"),
    [
        # Recorded live: the first Harry Potter book lists its boxed sets.
        pytest.param(
            "Harry Potter and the Sorcerer's Stone",
            "Harry Potter Books 1-7 Special Edition Boxed Set",
            record("Harry Potter and the Philosopher's Stone", ("Harry Potter Books 1-7 Special Edition Boxed Set",)),
            id="a boxed set",
        ),
        pytest.param("Cinder", "Cinder: Chapters 1-5", record("Cinder", ("Cinder: Chapters 1-5",)), id="an excerpt"),
        pytest.param(
            "Cinder: The Graphic Novel", "Cinder", record("Cinder", ("Cinder",)), id="an adaptation asked for"
        ),
        # "One book split in two in one market."
        pytest.param(
            "The Way of Kings",
            "The Way of Kings, Part 1",
            record("The Way of Kings", ("The Way of Kings", "The Way of Kings, Part 1")),
            id="the held work is half of the book",
        ),
        pytest.param(
            "From the Two Rivers",
            "The Eye of the World",
            record("The Eye of the World, Part 1 of 2: From The Two Rivers", ("The Eye of the World",)),
            id="the record found is half of the book",
        ),
        pytest.param(
            "The Way of Kings (1 of 5)",
            "The Way of Kings",
            record("The Way of Kings", ("The Way of Kings",)),
            id="a part was asked for",
        ),
        # PR #306: an asked title that numbers itself was attached to volume one.
        pytest.param("Cinder (Book 2)", "Cinder", record("Cinder", ("Cinder",)), id="asked for volume two"),
        pytest.param("Cinder, Vol. Two", "Cinder", record("Cinder", ("Cinder",)), id="asked for volume two in words"),
        pytest.param("Cinder #3", "Cinder", record("Cinder", ("Cinder",)), id="asked for number three"),
        pytest.param(
            "Vindens namn",
            "Vindens namn, första boken",
            record("The Name of the Wind, Book 2", ("Vindens namn, första boken",)),
            id="the record found numbers itself otherwise",
        ),
        pytest.param("Cinder", "Cinder Volume II", record("Cinder", ("Cinder Volume II",)), id="the held work does"),
    ],
)
def test_the_lists_of_other_titles_hold_other_things_too(asked, held, found):
    assert not other_title(asked, held, found)


def test_a_number_that_is_the_books_own_place_says_the_same_thing():
    """Some lists write "Dungeon Crawler Carl Book 4" for "The Gate of the Feral Gods"."""
    carl = [link(4, 12717, "Dungeon Crawler Carl")]
    found = record("The Gate of the Feral Gods", ("The Gate of the Feral Gods",))

    assert other_title("Dungeon Crawler Carl Book 4", "The Gate of the Feral Gods", found, carl)


def test_the_number_in_a_series_label_is_not_read_as_the_books_own():
    """The label's position was compared with Hardcover's before (series/compare.py), and a book
    has another number in another series."""
    discworld = [link(8, 1018, "Discworld"), link(1, 11094, "City Watch")]
    found = record("Guards! Guards!", ("Guards! Guards!", "Wachen! Wachen!"))

    assert other_title("Guards! Guards! (Discworld, #8)", "Wachen! Wachen! (Scheibenwelt, #9)", found, discworld)


# --- fact 1: the same main volume of the same Hardcover series ----------------------------------------


def series_row(series_id: UUID, hardcover_id: int | None, name="Rivers of London", *, merged=()) -> SeriesRow:
    return SeriesRow(
        id=series_id,
        name=name,
        match_key=names.series_key(name),
        alias_keys=(),
        hardcover_series_id=hardcover_id,
        author_keys=service.author_keys([AARONOVITCH]),
        alias_hardcover_ids=tuple(merged),
    )


def stored(series_id=RIVERS, position=1, *, end=None, compilation=False, source=HARDCOVER, agreed_with=None):
    return StoredLink(
        series_id,
        None if position is None else Decimal(str(position)),
        None if end is None else Decimal(str(end)),
        source,
        agreed_with,
        compilation,
    )


def held_book(*links: StoredLink, rows=None, authors=(AARONOVITCH,)) -> Catalog:
    rows = rows or [series_row(RIVERS, RIVERS_ID), series_row(UNIVERSE, UNIVERSE_ID, "The Folly")]
    return Catalog(service.author_keys(authors), tuple(rows), tuple(links or [stored()]))


def shared(held: Catalog, *planned: SeriesLink, author=AARONOVITCH) -> UUID | None:
    planned = list(planned) or [link()]
    found = same_volume.shared_volume(held, planned, author)
    assert found is None or found[1] in planned
    return found and found[0]


def test_the_same_volume_of_one_hardcover_series_is_the_first_fact():
    assert shared(held_book()) == RIVERS


def test_a_series_known_under_a_merged_hardcover_id_is_the_same_series():
    rows = [series_row(RIVERS, 1, merged=(RIVERS_ID,))]

    assert shared(held_book(rows=rows)) == RIVERS


def test_the_author_is_compared_as_the_lookup_does_and_must_be_credited_as_author():
    assert shared(held_book(authors=("BEN  AARONOVITCH",))) == RIVERS
    assert shared(held_book(authors=("Somebody Else",))) is None
    assert shared(held_book(authors=())) is None


@pytest.mark.parametrize(
    ("planned", "held"),
    [
        # "Two numberings of one series": both links must be Hardcover's.
        pytest.param([link()], [stored(source=TITLE_LABEL)], id="the held link is a label's"),
        pytest.param([link()], [stored(source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)], id="a settled label's"),
        # What an operator writes to stop a wrong reuse (docs/runbooks/works-merge.md).
        pytest.param([link()], [stored(source=OPERATOR)], id="the owner's own link"),
        pytest.param([link(source=TITLE_LABEL)], [stored()], id="the new link's place came from the label"),
        # "Novellas at .5" and "a compilation".
        pytest.param([link(1.5)], [stored(position=1.5)], id="two novellas at one half position"),
        pytest.param([link(1, end=3, compilation=True)], [stored()], id="an omnibus was found"),
        pytest.param([link()], [stored(end=3, compilation=True)], id="an omnibus is held"),
        pytest.param([link()], [stored(compilation=True)], id="a compilation with no range is held"),
        pytest.param([link(2)], [stored()], id="another volume"),
        pytest.param([link(None)], [stored(position=None)], id="no place known"),
        # "A series and its sub-series": one number in two series is nothing.
        pytest.param([link(1, UNIVERSE_ID, "The Folly")], [stored()], id="the same number of another series"),
        # Apart in another series they share (live: "Ender's Game" and "Earth Unaware").
        pytest.param(
            [link(), link(13, UNIVERSE_ID, "The Folly")], [stored(), stored(UNIVERSE, 1)], id="apart in another series"
        ),
    ],
)
def test_a_place_that_is_not_the_first_fact(planned, held):
    assert shared(held_book(*held), *planned) is None


def test_a_series_known_only_from_a_label_can_still_tell_them_apart():
    """The new book's second series has no Hardcover id; the held work is in the author's row of
    that name, at another place."""
    rows = [series_row(RIVERS, RIVERS_ID), series_row(LABEL_ROW, None, "The Folly Files")]
    planned = [link(), link(5, None, "The Folly Files", source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)]

    assert shared(held_book(stored(), stored(LABEL_ROW, 2, source=TITLE_LABEL), rows=rows), *planned) is None
    assert shared(held_book(stored(), stored(LABEL_ROW, 5, source=TITLE_LABEL), rows=rows), *planned) == RIVERS


# --- both facts, and the row that is being deleted -------------------------------------------------------


class FakeSession:
    """Answers the two statements of its own module; `load_catalog` is patched."""

    def __init__(self, at_the_volume, still_there=None):
        self.at_the_volume = at_the_volume
        self.still_there = still_there
        self.statements: list[str] = []
        self.savepoints = 0

    def begin_nested(self):
        self.savepoints += 1
        return MagicMock(__exit__=lambda *a: False)

    def execute(self, statement):
        sql = str(statement.compile(dialect=postgresql.dialect()))
        self.statements.append(sql)
        if "FOR KEY SHARE" not in sql:
            return MagicMock(all=lambda: self.at_the_volume)
        asked = next(value for value in statement.compile().params.values() if isinstance(value, UUID))
        there = self.still_there is None or asked in self.still_there
        return MagicMock(scalar=lambda: asked if there else None)


@pytest.fixture
def catalog(monkeypatch):
    """The held works' rows as `service.load_catalog` would read them; a work not named here has
    the first fact."""
    held: dict[UUID, Catalog] = {}
    monkeypatch.setattr(service, "tables_exist", lambda session: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda session: True)
    monkeypatch.setattr(service, "load_catalog", lambda session, work_id, links: held.get(work_id, held_book()))
    return held


def find(session, planned=None, title="Rivers of London", author=AARONOVITCH):
    return same_volume.find_held(session, planned or row(), title=title, author=author)


def test_both_facts_name_the_held_work(catalog):
    session = FakeSession([(HELD, "Midnight Riot")])

    assert find(session) == same_volume.HeldBook(
        work_id=HELD,
        title="Midnight Riot",
        series_id=RIVERS,
        hardcover_series_id=RIVERS_ID,
        position=Decimal("1"),
        hardcover_book_id=700,
        hardcover_title="Rivers of London",
    )
    assert session.savepoints == 1


def test_one_fact_alone_names_nothing(catalog):
    assert find(FakeSession([(HELD, "Moon Over Soho")])) is None  # the place, without the title
    catalog[HELD] = held_book(stored(position=2))
    assert find(FakeSession([(HELD, "Midnight Riot")])) is None  # the title, without the place
    assert find(FakeSession([])) is None


def test_a_work_that_is_being_deleted_is_passed_over_for_its_twin(catalog):
    """A works merge deletes the losing copy; the lock statement then returns no row."""
    twin = UUID(int=2)
    rows = [(HELD, "Midnight Riot"), (twin, "Die Flüsse von London")]

    assert find(FakeSession(rows)).work_id == HELD
    assert find(FakeSession(rows, still_there={twin})).work_id == twin
    assert find(FakeSession(rows, still_there=set())) is None


@pytest.mark.parametrize(
    "planned",
    [
        pytest.param({"series_record": record()}, id="no links were planned"),
        pytest.param({"work_series": [], "series_record": record()}, id="a dispute left the book with none"),
        pytest.param({"work_series": [link(1.5)], "series_record": record()}, id="a novella"),
        pytest.param({"work_series": [link(source=TITLE_LABEL)], "series_record": record()}, id="a label's place"),
        pytest.param({"work_series": [link(series_id=None)], "series_record": record()}, id="no Hardcover series"),
        pytest.param({"work_series": [link()]}, id="no Hardcover record"),
        pytest.param({"work_series": [link()], "series_record": {"title": "X"}}, id="no other titles"),
    ],
)
def test_a_book_without_both_facts_of_its_own_costs_no_statement(planned):
    session = MagicMock()

    assert find(session, planned) is None
    session.execute.assert_not_called()
    session.begin_nested.assert_not_called()


@pytest.mark.parametrize("missing", ["tables_exist", "ruling_columns_exist"])
def test_before_the_series_migrations_nothing_is_asked(catalog, monkeypatch, missing):
    monkeypatch.setattr(service, missing, lambda session: False)
    session = FakeSession([(HELD, "Midnight Riot")])

    assert find(session) is None
    assert session.statements == []


def test_a_fault_costs_the_reuse_never_the_book(catalog, monkeypatch, caplog):
    monkeypatch.setattr(service, "load_catalog", MagicMock(side_effect=RuntimeError("boom")))

    assert find(FakeSession([(HELD, "Midnight Riot")])) is None
    assert "could not be looked for" in caplog.text


def test_a_warning_is_still_an_error(catalog, monkeypatch):
    monkeypatch.setattr(service, "load_catalog", MagicMock(side_effect=SAWarning("found something")))

    with pytest.raises(SAWarning):
        find(FakeSession([(HELD, "Midnight Riot")]))


# --- the lock two lookups share ---------------------------------------------------------------------------


def test_two_titles_of_one_book_share_a_lock_key():
    """Their title keys differ, so without this they would not wait for each other."""
    a, b = row(link(), link(3, UNIVERSE_ID, "The Folly")), row(link("1.00"))

    assert same_volume.lock_keys(a) == ["hardcover-series:2002:1", "hardcover-series:7007:3"]
    assert same_volume.lock_keys(b) == ["hardcover-series:2002:1"]


def test_only_a_place_the_rule_compares_is_locked():
    assert same_volume.lock_keys(row(link(1.5), link(1, end=3, compilation=True), link(source=TITLE_LABEL))) == []
    assert same_volume.lock_keys({"Title": "Piranesi"}) == []


# --- the statements (executed in CI) ----------------------------------------------------------------------


def _sql(statement) -> str:
    return " ".join(
        str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).split()
    )


def test_the_volume_statement_names_its_columns_and_every_condition():
    sql = _sql(same_volume.works_at_select([link(), link(8, 1018, "Discworld")]))

    assert sql == (
        "SELECT DISTINCT works.id, works.title FROM work_series "
        "JOIN series ON series.id = work_series.series_id JOIN works ON works.id = work_series.work_id "
        "WHERE ((series.hardcover_series_id = 2002 OR series.alias_hardcover_ids && ARRAY[2002]) "
        "AND work_series.position = 1 "
        "OR (series.hardcover_series_id = 1018 OR series.alias_hardcover_ids && ARRAY[1018]) "
        "AND work_series.position = 8) "
        "AND work_series.position_end IS NULL AND work_series.is_compilation IS false "
        "AND work_series.source = 'hardcover' ORDER BY works.id"
    )


def test_the_held_row_is_locked_against_deletion_without_waiting():
    work_id = uuid4()

    assert _sql(same_volume.still_there_select(work_id)) == (
        f"SELECT works.id FROM works WHERE works.id = '{work_id}' FOR KEY SHARE SKIP LOCKED"
    )
