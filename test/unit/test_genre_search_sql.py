"""The statements a genre search adds, compiled for Postgres and read (GH #334).

They use pgvector, `unnest` and `regexp_replace`, so they run only in CI
(`test_genre_search_db.py`). Here: that each says what the design's statement says. `compiled`
also fails on a FROM list that joins nothing, which the engine would warn about when it runs.
"""

from __future__ import annotations

import re

from agentic_librarian.mcp import server
from test.unit.search_harness import READER, compiled, trope_id, work_id

VEC = [0.1, 0.2, 0.3]
NEAR = [trope_id(1), trope_id(2)]
WANTED = {work_id(1), work_id(2)}
HELD = [work_id(8), work_id(9)]


def _flat(statement: object) -> str:
    return re.sub(r"\s+", " ", compiled(statement).sql)


def test_the_pre_query_folds_each_tag_and_names_the_works_that_carry_an_asked_key() -> None:
    statement = server._genre_carriers_select(["history", "sciencefiction"])
    sql = _flat(statement)

    fold = r"regexp_replace\(lower\(tag\), %\(\w+\)s, %\(\w+\)s, %\(\w+\)s\)"
    assert re.match(
        rf"SELECT works\.id, {fold} AS key FROM works, unnest\(works\.genres\) AS tag WHERE {fold} IN ", sql
    )
    params = compiled(statement).params
    assert ["history", "sciencefiction"] in params.values()
    assert list(params.values()).count("[^0-9a-z]") == 2 and "g" in params.values()


def test_the_trope_statement_computes_each_tropes_distance_once() -> None:
    sql = _flat(server._genre_trope_rank_select(VEC, NEAR, WANTED, 30, HELD))

    with_part, select_part = sql.split(") SELECT ")
    assert with_part.startswith("WITH d AS MATERIALIZED (SELECT tropes.id AS id, tropes.embedding <=> ")
    # A NULL distance would reach the score maps as None; an unapproved trope is read by nobody.
    assert "tropes.embedding IS NOT NULL AND tropes.status = " in with_part
    assert sql.count("<=>") == 1
    assert "d.dist" in select_part and "tropes.embedding" not in select_part


def test_the_trope_statement_orders_by_the_lifted_score_and_returns_the_raw_one() -> None:
    statement = server._genre_trope_rank_select(VEC, NEAR, WANTED, 30, HELD)
    sql, params = _flat(statement), compiled(statement).params

    best = r"min\(d\.dist \* \(%\(\w+\)s - work_tropes\.relevance_score\)\)"
    wanted = r"work_tropes\.work_id IN \(__\[POSTCOMPILE_(\w+)\]\)"
    near = r"work_tropes\.trope_id IN \(__\[POSTCOMPILE_(\w+)\]\)"
    score = re.search(rf"{best} \* CASE WHEN \({wanted}\) THEN %\((\w+)\)s ELSE %\((\w+)\)s END AS score", sql)
    assert score, sql
    assert params[score[1]] == sorted(str(w) for w in WANTED)
    assert (params[score[2]], params[score[3]]) == (server.GENRE_FACTOR, 1.0)
    # Today's score where the work has a link among the nearest; its best link where it has none.
    raw = re.search(rf"coalesce\({best} FILTER \(WHERE {near}\), {best}\) AS raw_score", sql)
    assert raw, sql
    assert params[raw[1]] == sorted(str(t) for t in NEAR)


def test_the_trope_statement_reaches_every_trope_of_a_wanted_work_and_holds_back_before_the_limit() -> None:
    statement = server._genre_trope_rank_select(VEC, NEAR, WANTED, 30, HELD)
    sql, params = _flat(statement), compiled(statement).params

    where = re.search(
        r"WHERE \(work_tropes\.trope_id IN \(__\[POSTCOMPILE_(\w+)\]\) OR work_tropes\.work_id IN"
        r" \(__\[POSTCOMPILE_(\w+)\]\)\) AND \(work_tropes\.work_id NOT IN \(__\[POSTCOMPILE_(\w+)\]\)\)"
        r" GROUP BY work_tropes\.work_id ORDER BY score, work_tropes\.work_id LIMIT %\((\w+)\)s$",
        sql,
    )
    assert where, sql
    assert params[where[1]] == sorted(str(t) for t in NEAR)
    assert params[where[2]] == sorted(str(w) for w in WANTED)
    assert params[where[3]] == sorted(str(w) for w in HELD)
    assert params[where[4]] == 30


def test_without_a_pool_limit_the_trope_statement_is_the_same_but_for_the_limit() -> None:
    """What reads the wanted books past the pool (ADR-114): the same scores, the same order."""
    cut = compiled(server._genre_trope_rank_select(VEC, NEAR, WANTED, 30, HELD))
    whole = compiled(server._genre_trope_rank_select(VEC, NEAR, WANTED, None, HELD))
    text, limit = re.fullmatch(r"(.*?)\s*LIMIT %\((\w+)\)s", cut.sql, re.DOTALL).groups()
    assert whole.sql.rstrip() == text
    assert whole.params == {name: value for name, value in cut.params.items() if name != limit}


def test_the_trope_statement_names_no_held_back_work_when_there_is_none() -> None:
    assert "NOT IN" not in _flat(server._genre_trope_rank_select(VEC, NEAR, WANTED, 30, []))


def test_the_latest_read_of_each_work_is_read_for_one_reader() -> None:
    statement = server._latest_reads_select(READER)
    sql = _flat(statement)

    assert "max(reading_history.date_completed)" in sql
    assert "reading_history.user_id = " in sql and str(READER) in compiled(statement).params.values()
    assert sql.endswith("GROUP BY editions.work_id")


def test_the_factor_and_the_share_are_the_ones_the_owner_approved() -> None:
    assert (server.GENRE_FACTOR, server.WANTED_SHARE) == (0.8, 0.5)
