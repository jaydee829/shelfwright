"""GH #300: whether a series' order matters, without a database.

The data rule ("is it a universe list?") is pinned on Hardcover's own answers to the
series-side request, recorded live on 2026-12-26 (test/data/series_order_live/), and on
made-up lists where a case needs an exact shape. The two deciders together are pinned one
case per row of the design's table ("How the flag is set"), every column asserted. The only
writer's statements are compiled for Postgres and their SQL asserted (CLAUDE.md rule 4); CI
executes them in test_series_order_db.py."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.series import order
from agentic_librarian.series.order import (
    DATA,
    DOES_NOT_MATTER,
    MATTERS,
    OWNER,
    SCOUT,
    UNIVERSE_LIST,
    UNSURE,
    DataVerdict,
    Decision,
    OtherLink,
    ScoutAnswer,
    SeriesBooks,
    Volume,
)

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "series_order_live"
SERIES = UUID(int=7)


def _recorded(name: str) -> list[dict]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["hardcover_response"]["data"]["series"]


def _books(name: str) -> SeriesBooks:
    rows = _recorded(name)
    return order.series_books_of(rows[0])


@pytest.mark.parametrize("name", sorted(path.stem for path in FIXTURES.glob("*.json")))
def test_a_recording_holds_no_credentials_or_addresses(name):
    text = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    for word in ("authorization", "bearer", "user-agent", "api_key", "apikey"):
        assert word not in text.lower()


# --- the data rule on recorded answers ------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "main", "in_smaller", "verdict"),
    [
        # 41 main volumes; every one but "The Amazing Maurice" (#28) opens or continues a
        # smaller Discworld series (Rincewind, Witches, Death, City Watch, ...).
        ("discworld", 41, 40, UNIVERSE_LIST),
        # Both Enderverse lists (the design's "one universe, two lists" residual).
        ("the_enderverse", 15, 15, UNIVERSE_LIST),
        ("enderverse_publication_order", 17, 15, UNIVERSE_LIST),
        # The blind spot the design names: an umbrella whose trilogies are read in order is
        # called a universe list. The scout's answer is the check on it.
        ("the_realm_of_the_elderlings", 16, 16, UNIVERSE_LIST),
        # A sub-series: its books are in Discworld, which is larger, not smaller.
        ("city_watch", 8, 0, None),
        # A loose series with few sub-series: the rule says nothing; that is the scout's job.
        ("hercule_poirot", 45, 13, None),
    ],
)
def test_the_universe_rule_on_hardcovers_recorded_answers(name, main, in_smaller, verdict):
    found = order.universe_verdict(_books(name))

    assert (found.verdict, found.main_volumes, found.in_smaller) == (verdict, main, in_smaller)
    assert found.reason == f"{in_smaller} of {main} main volumes are in smaller series"


def test_a_series_hardcover_marks_as_a_duplicate_gets_no_verdict():
    books = _books("star_wars_canon_books_duplicate")
    assert books.canonical_id == 6706

    found = order.universe_verdict(books)

    assert found.verdict is None
    assert found.reason == "Hardcover marks this series a duplicate of series 6706"


def test_an_id_hardcover_no_longer_has_answers_no_series():
    assert _recorded("no_such_series") == []


def test_the_parser_takes_a_duplicate_sub_series_as_its_canonical_series():
    raw = {
        "id": 1,
        "name": "Umbrella",
        "primary_books_count": 10,
        "canonical_id": None,
        "book_series": [
            {
                "position": 1,
                "compilation": False,
                "book": {
                    "id": 11,
                    "title": "One",
                    "book_series": [
                        {"position": 1, "compilation": False, "series": {"id": 1, "primary_books_count": 10}},
                        {
                            "position": 1,
                            "compilation": False,
                            "series": {
                                "id": 50,
                                "primary_books_count": None,
                                "canonical_id": 60,
                                "canonical": {"id": 60, "primary_books_count": 3},
                            },
                        },
                    ],
                },
            }
        ],
    }

    books = order.series_books_of(raw)

    assert books.volumes == (
        Volume(
            11, "One", Decimal(1), False, (OtherLink(1, Decimal(1), False, 10), OtherLink(60, Decimal(1), False, 3))
        ),
    )
    assert order.SeriesBooks.from_json(json.loads(json.dumps(books.to_json()))) == books


@pytest.mark.parametrize(
    "raw",
    [
        {"name": "no id", "book_series": []},
        {"id": 1, "name": "no list", "book_series": None},
        {"id": "1", "name": "id not a number", "book_series": []},
    ],
)
def test_a_series_row_of_the_wrong_shape_is_refused(raw):
    with pytest.raises(ValueError):
        order.series_books_of(raw)


# --- the data rule on made-up lists: the two numbers -----------------------------------------------


_OWN_SIZE = object()


def _list(size: int, inner: list[int], *, other_size: int | None = 3, primary: object = _OWN_SIZE) -> SeriesBooks:
    """A list of `size` main volumes; volume i (1-based) is also volume 1 of a series of
    `other_size` main books when i is in `inner`."""
    volumes = []
    for place in range(1, size + 1):
        others = (OtherLink(900 + place, Decimal(1), False, other_size),) if place in inner else ()
        volumes.append(Volume(place, f"Book {place}", Decimal(place), False, others))
    return SeriesBooks(1, "A list", size if primary is _OWN_SIZE else primary, None, tuple(volumes))


@pytest.mark.parametrize(
    ("books", "verdict"),
    [
        # At least four main volumes...
        (_list(4, [1, 2, 3]), UNIVERSE_LIST),
        (_list(3, [1, 2, 3]), None),
        # ...and MORE than half of them in a smaller series.
        (_list(4, [1, 2]), None),
        (_list(5, [1, 2, 3]), UNIVERSE_LIST),
        (_list(6, [1, 2, 3]), None),
        # A plain series.
        (_list(12, []), None),
        # Two lists of the same size (two numberings): neither is smaller.
        (_list(5, [1, 2, 3, 4, 5], other_size=5), None),
        # Sizes missing: the other series' size, or this list's own.
        (_list(5, [1, 2, 3, 4, 5], other_size=None), None),
        (_list(5, [1, 2, 3, 4, 5], primary=None), None),
    ],
)
def test_the_two_numbers_are_at_least_four_main_volumes_and_more_than_half(books, verdict):
    assert order.universe_verdict(books).verdict == verdict


def test_a_list_with_no_main_book_count_says_why():
    found = order.universe_verdict(_list(5, [1, 2, 3, 4, 5], primary=None))

    assert found == DataVerdict(None, 0, 0, "Hardcover gives no main-book count for this series")


def test_only_main_volumes_count_and_only_main_volumes_of_another_series():
    smaller = (OtherLink(50, Decimal(1), False, 3),)
    volumes = (
        Volume(1, "One", Decimal(1), False, smaller),
        Volume(2, "Two", Decimal(2), False, smaller),
        Volume(3, "Three", Decimal(3), False, smaller),
        Volume(4, "Four", Decimal(4), False, ()),
        # Not main volumes: a half position, position 0, no position, a compilation, and a
        # second book at a position already taken.
        Volume(5, "Novella", Decimal("4.5"), False, smaller),
        Volume(6, "Prequel", Decimal(0), False, smaller),
        Volume(7, "Unplaced", None, False, smaller),
        Volume(8, "Box set", Decimal(5), True, smaller),
        Volume(9, "Twin of Four", Decimal(4), False, smaller),
        # In another series only as a novella, a compilation, or with itself: not counted.
        Volume(10, "Five", Decimal(6), False, (OtherLink(50, Decimal("1.5"), False, 3),)),
        Volume(11, "Six", Decimal(7), False, (OtherLink(50, Decimal(2), True, 3),)),
        Volume(12, "Seven", Decimal(8), False, (OtherLink(1, Decimal(8), False, 2),)),
    )

    found = order.universe_verdict(SeriesBooks(1, "List", 20, None, volumes))

    assert (found.verdict, found.main_volumes, found.in_smaller) == (None, 7, 3)


def test_no_hardcover_id_gives_no_verdict():
    assert order.no_hardcover_verdict() == DataVerdict(None, 0, 0, "the series has no Hardcover id")


# --- the two deciders together: one case per row of the design's table ------------------------------

UNIVERSE = DataVerdict(UNIVERSE_LIST, 41, 40, "40 of 41 main volumes are in smaller series")
NOTHING = DataVerdict(None, 8, 0, "0 of 8 main volumes are in smaller series")


def _scout(answer: str, reason: str = "Each book stands alone.") -> ScoutAnswer:
    return ScoutAnswer(answer, reason, {"model": "fake-model", "prompt_version": 1})


@pytest.mark.parametrize(
    ("data", "scout", "expected"),
    [
        # universe list + does not matter: off, decided by the data rule.
        (UNIVERSE, _scout(DOES_NOT_MATTER), Decision(False, DATA, UNIVERSE.reason, None)),
        # universe list + matters: they disagree; order matters in force, nobody decided.
        (UNIVERSE, _scout(MATTERS), Decision(None, None, None, order.DISAGREE)),
        # nothing + does not matter: off, decided by the scout.
        (NOTHING, _scout(DOES_NOT_MATTER), Decision(False, SCOUT, "Each book stands alone.", None)),
        # nothing + matters: on, decided by the scout.
        (NOTHING, _scout(MATTERS, "Read in order."), Decision(True, SCOUT, "Read in order.", None)),
        # either + unsure: listed for the owner.
        (UNIVERSE, _scout(UNSURE), Decision(None, None, None, order.SCOUT_UNSURE)),
        (NOTHING, _scout(UNSURE), Decision(None, None, None, order.SCOUT_UNSURE)),
    ],
)
def test_the_deciders_together_one_row_of_the_table_each(data, scout, expected):
    assert order.decide(data, scout) == expected


@pytest.mark.parametrize("data", [UNIVERSE, NOTHING])
def test_no_valid_answer_from_the_scout_decides_and_stores_nothing(data):
    assert order.decide(data, None) is None


def test_the_evidence_keeps_both_answers():
    scout = _scout(MATTERS)

    evidence = order.evidence_of(UNIVERSE, scout)

    assert evidence == {
        "data": {"verdict": UNIVERSE_LIST, "main_volumes": 41, "in_smaller": 40, "reason": UNIVERSE.reason},
        "scout": {"answer": MATTERS, "reason": "Each book stands alone.", "model": "fake-model", "prompt_version": 1},
    }
    assert order.DataVerdict.from_json(evidence["data"]) == UNIVERSE
    assert order.ScoutAnswer.from_json(evidence["scout"]) == scout
    assert order.put_to_both(evidence) and not order.put_to_both({"data": evidence["data"]})
    assert not order.put_to_both(None)


@pytest.mark.parametrize(
    "raw",
    [
        {"answer": "maybe", "reason": "x"},
        {"answer": MATTERS, "reason": ""},
        {"answer": MATTERS},
        {"verdict": "universe_list"},
    ],
)
def test_a_stored_answer_of_the_wrong_shape_is_refused(raw):
    with pytest.raises(ValueError):
        if "verdict" in raw:
            DataVerdict.from_json(raw)
        else:
            ScoutAnswer.from_json(raw)


# --- the only writer: statements compiled for Postgres ---------------------------------------------


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_a_model_decision_may_only_decide_a_row_nobody_decided():
    for decider in (DATA, SCOUT):
        sql = _sql(order.decision_statement(SERIES, order_matters=False, decided_by=decider, reason="r", evidence={}))
        assert sql.startswith("UPDATE series SET order_matters=")
        for column in ("order_decided_by=", "order_decided_at=now()", "order_reason=", "order_evidence="):
            assert column in sql
        assert "series.order_decided_by IS NULL" in sql
        assert "series.not_a_series_at IS NULL" in sql


def test_the_owner_may_decide_any_row_and_must_name_what_it_replaces():
    sql = _sql(
        order.decision_statement(
            SERIES, order_matters=True, decided_by=OWNER, reason="r", evidence={}, was_decided_by=SCOUT
        )
    )
    assert "series.order_decided_by = %(order_decided_by_1)s" in sql
    assert "not_a_series_at" not in sql.split("WHERE", 1)[1]

    first = _sql(order.decision_statement(SERIES, order_matters=True, decided_by=OWNER, reason="r", evidence={}))
    assert "series.order_decided_by IS NULL" in first


def test_keeping_answers_writes_only_the_evidence_of_an_undecided_row():
    sql = _sql(order.answers_statement(SERIES, {"data": {}, "scout": {}}))

    assert sql.startswith("UPDATE series SET order_evidence=")
    assert "order_matters" not in sql and "order_decided_by=" not in sql
    assert "series.order_decided_by IS NULL" in sql and "series.not_a_series_at IS NULL" in sql


def test_the_owners_clear_puts_the_row_back_as_a_new_row_starts():
    sql = _sql(order.clear_statement(SERIES, was_decided_by=DATA))

    assert "order_matters=true" in sql
    for column in ("order_decided_by=NULL", "order_decided_at=NULL", "order_reason=NULL"):
        assert column in sql
    # The clear is stamped, so answers kept from before it are not replayed (etl/series_order.py).
    assert "order_evidence=jsonb_build_object(%(jsonb_build_object_1)s, now())" in sql
    assert "series.order_decided_by = %(order_decided_by_1)s" in sql


def test_the_rows_an_apply_writes_are_locked_and_read_with_explicit_columns():
    sql = _sql(order.lock_rows_statement([SERIES]))

    # FOR NO KEY UPDATE, not FOR UPDATE: a live book add's foreign-key check on the series row
    # (FOR KEY SHARE) must not wait behind the apply.
    assert sql.endswith("ORDER BY series.id FOR NO KEY UPDATE")
    assert "series.order_evidence" in sql and "series.*" not in sql


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"decided_by": "a model"}, "decided_by"),
        ({"decided_by": DATA, "reason": " "}, "reason"),
        ({"decided_by": DATA, "reason": "two\nlines"}, "reason"),
        ({"decided_by": DATA, "was_decided_by": SCOUT}, "only rows nobody decided"),
    ],
)
def test_the_writer_refuses_what_the_rules_forbid(kwargs, message):
    arguments = {"order_matters": True, "reason": "r", "evidence": {}, **kwargs}
    with pytest.raises(order.OrderWriteError, match=message):
        order.decision_statement(SERIES, **arguments)


def test_no_other_module_writes_the_order_columns():
    src = Path(__file__).resolve().parents[2] / "src" / "agentic_librarian"
    # A decision names its decider, so a write of the flag sets `order_decided_by` (or clears
    # it); `order_matters=` alone also names fields of the order tool's own dataclasses.
    writes = re.compile(r"\border_(decided_by|decided_at|reason|evidence)\s*=|values\([^)]*\border_matters\b")
    found = sorted(
        str(path.relative_to(src)).replace("\\", "/")
        for path in src.rglob("*.py")
        if writes.search(path.read_text(encoding="utf-8"))
    )

    assert found == ["series/order.py"]


# --- the data rule's guards on what counts as a smaller series ---------------------------------------


def _entry(place, book_id, links):
    return {
        "position": place,
        "compilation": False,
        "book": {"id": book_id, "title": f"B{book_id}", "book_series": links},
    }


def _link(series_id, place, count):
    return {"position": place, "compilation": False, "series": {"id": series_id, "primary_books_count": count}}


def test_a_series_with_no_main_books_is_not_a_smaller_series():
    raw = {
        "id": 1,
        "name": "S",
        "primary_books_count": 5,
        "book_series": [_entry(i, 100 + i, [_link(1, i, 5), _link(50 + i, 1, 0)]) for i in range(1, 6)],
    }

    assert order.universe_verdict(order.series_books_of(raw)).in_smaller == 0


def test_a_trilogy_opening_a_five_book_list_makes_it_a_universe_list():
    # The spec's rule as approved: 3 of 5 main volumes are main volumes of a series with fewer
    # main books (3 < 5), and 3 is more than half of 5.
    raw = {
        "id": 1,
        "name": "U",
        "primary_books_count": 5,
        "book_series": [
            _entry(i, 100 + i, [_link(1, i, 5)] + ([_link(2, i, 3)] if i <= 3 else [])) for i in range(1, 6)
        ],
    }

    found = order.universe_verdict(order.series_books_of(raw))

    assert (found.verdict, found.main_volumes, found.in_smaller) == (UNIVERSE_LIST, 5, 3)


def test_the_same_books_under_another_smaller_row_is_the_specs_named_blind_spot():
    # A near-duplicate row holding 9 of the 10 books, and a duplicate row Hardcover has not
    # marked canonical: each has fewer main books, so by the spec's rule each counts as a
    # smaller series and the list reads as a universe list. The spec names this blind spot
    # ("two numberings of the same books"); the scout's answer and the report's shared-books
    # list are its checks. A duplicate Hardcover DOES mark is read as its canonical series.
    near = {
        "id": 1,
        "name": "S",
        "primary_books_count": 10,
        "book_series": [
            _entry(i, 100 + i, [_link(1, i, 10)] + ([_link(2, i, 9)] if i <= 9 else [])) for i in range(1, 11)
        ],
    }
    twin = {
        "id": 1,
        "name": "S",
        "primary_books_count": 6,
        "book_series": [_entry(i, 100 + i, [_link(1, i, 6), _link(77, i, 5)]) for i in range(1, 7)],
    }

    assert order.universe_verdict(order.series_books_of(near)).in_smaller == 9
    assert order.universe_verdict(order.series_books_of(twin)).verdict == UNIVERSE_LIST


def test_a_position_of_absurd_size_is_no_position():
    raw = {"id": 1, "name": "S", "primary_books_count": 6, "book_series": [_entry("1e999999", 1, []), _entry(3, 2, [])]}

    books = order.series_books_of(raw)

    # Read as a number it would be a "main volume" whose text runs to a million digits.
    assert [v.position for v in books.volumes] == [None, Decimal(3)]


# --- a new series is asked about once: the claim (GH #300, the task of a new series) -----------------


def test_a_claim_takes_only_a_series_nobody_decided_ruled_out_or_is_asking_about():
    sql = _sql(order.claim_statement(SERIES, "a-token"))
    where = sql.split("WHERE", 1)[1]

    assert sql.startswith("UPDATE series SET order_evidence=") and sql.count("order_evidence=") == 1
    # Only the evidence is touched: a claim decides nothing.
    for column in ("order_matters", "order_decided_by=", "order_decided_at", "order_reason"):
        assert column not in sql
    assert "series.order_decided_by IS NULL" in where and "series.not_a_series_at IS NULL" in where
    # Free: no claim, or one older than the lease by the DATABASE's clock (two workers' own
    # clocks may differ).
    assert "IS NULL OR CAST(" in where and "AS TIMESTAMP WITH TIME ZONE) < now() - " in where


def test_a_claim_is_added_beside_what_the_row_keeps_and_is_not_part_of_it():
    """A row kept for the owner while it had no Hardcover id, or cleared by him, is asked again:
    a claim that replaced the evidence would lose both answers, or the clear, to a crash."""
    sql = _sql(order.claim_statement(SERIES, "a-token"))
    assert "||" in sql and "jsonb_typeof(series.order_evidence)" in sql

    kept = {"data": {"verdict": None}, "scout": {"answer": UNSURE}}
    claimed = {**kept, order.ASKING: {"token": "a-token", "at": "2026-12-28T10:00:00+00:00"}}
    assert order.without_claim(claimed) == kept
    assert order.without_claim({order.ASKING: {"token": "t"}}) is None  # as a new row: nothing kept
    assert order.without_claim(kept) == kept and order.without_claim(None) is None
    assert claimed[order.ASKING]["token"] == "a-token", "the caller's evidence is not changed"


@pytest.mark.parametrize(
    ("evidence", "token"),
    [
        (None, None),
        ({}, None),
        ({"cleared_at": "2026-12-28T10:00:00+00:00"}, None),
        ({"asking": "junk"}, None),
        ({"asking": {"token": "a-token", "at": "2026-12-28T10:00:00+00:00"}}, "a-token"),
    ],
)
def test_the_claim_that_stands_on_a_row_is_read_from_its_evidence(evidence, token):
    assert order.claim_of(evidence) == token


def test_a_claim_is_released_only_by_the_one_who_holds_it_and_never_on_a_decided_row():
    sql = _sql(order.release_statement(SERIES, "a-token"))
    where = sql.split("WHERE", 1)[1]

    assert sql.startswith("UPDATE series SET order_evidence=nullif(")
    assert "order_matters" not in sql
    assert "= %(param_" in where or "= %(order_evidence_" in where  # the holder's token
    assert "series.order_decided_by IS NULL" in where
