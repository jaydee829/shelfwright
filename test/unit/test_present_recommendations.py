"""present_recommendations and its siblings, without a database (GH #163): the argument
shapes both backends send, the declaration Gemini is given, and validation that must
happen before any query. What the tools write is pinned in
test/integration/test_pitch_tools_db.py (db_integration)."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from google.adk.tools import FunctionTool
from sqlalchemy.dialects import postgresql

from agentic_librarian.agents.services import make_async_tool
from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import as_user
from agentic_librarian.ideas.turn_state import Given, TurnState
from agentic_librarian.mcp import server
from agentic_librarian.mcp.server import RecommendationPick


def _model(**extra) -> RecommendationPick:
    return RecommendationPick(work_id="w", title="T", justification="why", **extra)


@pytest.mark.parametrize(
    "raw,expected",
    [
        (_model(), ("w", "T", "why", False, [], "")),
        (_model(reader_asked=True), ("w", "T", "why", True, [], "")),
        (
            _model(because_tropes=["Heist"], because_title="Piranesi"),
            ("w", "T", "why", False, ["Heist"], "Piranesi"),
        ),
        (
            {"work_id": "w", "title": "T", "justification": "why", "reader_asked": True},
            ("w", "T", "why", True, None, None),
        ),
        ({"work_id": "w"}, ("w", "", "", False, None, None)),
        ({"work_id": None, "title": None, "justification": None}, ("", "", "", False, None, None)),
        # a title that is not text is no title: the pick is then refused as missing_title
        ({"work_id": "w", "title": ["T"], "justification": "why"}, ("w", "", "why", False, None, None)),
        ({"work_id": "w", "title": 7, "justification": "why"}, ("w", "", "why", False, None, None)),
        # reader_asked overrides a refusal, so only a real boolean true counts
        (
            {"work_id": "w", "title": "T", "justification": "why", "reader_asked": "true"},
            ("w", "T", "why", False, None, None),
        ),
        (
            {"work_id": "w", "title": "T", "justification": "why", "reader_asked": 1},
            ("w", "T", "why", False, None, None),
        ),
        ({"work_id": "w", "title": "T", "justification": ["not", "text"]}, ("w", "T", "", False, None, None)),
        # the because-values travel as sent, whatever their type: validate_because judges them
        (
            {"work_id": "w", "title": "T", "justification": "why", "because_tropes": "Heist", "because_title": 7},
            ("w", "T", "why", False, "Heist", 7),
        ),
        ("a bare string", ("", "", "", False, None, None)),
        (None, ("", "", "", False, None, None)),
    ],
)
def test_coerce_pick_accepts_models_and_dicts(raw, expected):
    assert server._coerce_pick(raw) == expected


def _resolve(schema: dict, node: dict) -> dict:
    ref = node.get("$ref")
    if ref is None:
        return node
    assert ref.startswith("#/$defs/")
    return schema["$defs"][ref.removeprefix("#/$defs/")]


def test_adk_declaration_names_pick_fields():
    """`pyproject.toml` only pins google-adk >= 2.1.0: this pins that the declaration the
    installed version builds through make_async_tool gives Gemini the three named fields,
    not an untyped object."""
    declaration = FunctionTool(make_async_tool(server.present_recommendations))._get_declaration()
    assert declaration.name == "present_recommendations"
    assert "in the same turn as your reply" in " ".join(declaration.description.split())
    schema = declaration.parameters_json_schema
    assert schema["required"] == ["picks"]
    picks = schema["properties"]["picks"]
    assert picks["type"] == "array"
    item = _resolve(schema, picks["items"])
    assert set(item["properties"]) == {
        "work_id",
        "title",
        "justification",
        "reader_asked",
        "because_tropes",
        "because_title",
    }
    assert item["required"] == ["work_id", "title", "justification"]
    assert item["properties"]["work_id"]["type"] == "string"
    assert item["properties"]["title"]["type"] == "string"
    assert "names a different book" in item["properties"]["title"]["description"]
    assert item["properties"]["justification"]["type"] == "string"
    assert item["properties"]["reader_asked"]["type"] == "boolean"
    assert all(item["properties"][name].get("description") for name in item["properties"])


def test_adk_declaration_names_because_fields():
    """GH #68: Gemini is given the two optional "why" fields as a plain string array and a
    plain string. No anyOf and no null type: the fields default to empty instead of None so
    the declaration stays in the plainest JSON Schema subset."""
    schema = FunctionTool(make_async_tool(server.present_recommendations))._get_declaration().parameters_json_schema
    item = _resolve(schema, schema["properties"]["picks"]["items"])
    tropes, title = item["properties"]["because_tropes"], item["properties"]["because_title"]
    assert (tropes["type"], tropes["items"]) == ("array", {"type": "string"})
    assert title["type"] == "string"
    assert "anyOf" not in tropes and "anyOf" not in title
    assert "because_tropes" not in item["required"] and "because_title" not in item["required"]
    assert "exactly as a tool returned them" in tropes["description"]
    assert "reader's history" in title["description"]


@pytest.mark.parametrize(
    "pick",
    [
        {"work_id": "w", "title": "T", "justification": "why", "because_tropes": "Heist"},
        {"work_id": "w", "title": "T", "justification": "why", "because_tropes": {"a": 1}},
        {"work_id": "w", "title": "T", "justification": "why", "because_title": None},
        {"work_id": "w", "title": "T", "justification": "why", "because_title": ["a", "b"]},
    ],
)
def test_a_malformed_because_value_still_reaches_the_tool_as_a_pick(pick):
    """Review Focus 5: whether ADK builds the model from these or hands the raw dict
    through, the pick must survive coercion with its id and justification intact."""
    tool = FunctionTool(make_async_tool(server.present_recommendations))
    (raw,) = tool._preprocess_args({"picks": [pick]})["picks"]
    assert server._coerce_pick(raw)[:4] == ("w", "T", "why", False)


def test_adk_converts_pick_dicts_to_models_and_passes_bad_ones_through():
    """What the tool body receives from ADK: models for well-formed picks, and the raw
    dict for one the model got wrong (which the body must then cope with)."""
    tool = FunctionTool(make_async_tool(server.present_recommendations))
    good = tool._preprocess_args({"picks": [{"work_id": "w", "title": "T", "justification": "why"}]})
    assert good["picks"] == [RecommendationPick(work_id="w", title="T", justification="why")]
    bad = tool._preprocess_args({"picks": [{"work_id": "w"}]})
    assert server._coerce_pick(bad["picks"][0]) == ("w", "", "", False, None, None)
    # ADR-073: a pick sent the old way, with no title, must reach the tool (to be refused
    # as missing_title) rather than fail the whole call
    untitled = tool._preprocess_args({"picks": [{"work_id": "w", "justification": "why"}]})
    assert server._coerce_pick(untitled["picks"][0]) == ("w", "", "why", False, None, None)


def test_adk_declares_save_to_read_with_a_required_title_and_plain_optional_reasons():
    """What Gemini is given for save_to_read: work_id and title required; the reason fields
    optional and in the plainest JSON Schema subset (no anyOf, no null type)."""
    declaration = FunctionTool(make_async_tool(server.save_to_read))._get_declaration()
    schema = declaration.parameters_json_schema
    assert set(schema["properties"]) == {"work_id", "title", "justification", "because_tropes", "because_title"}
    assert sorted(schema["required"]) == ["title", "work_id"]
    assert {name: prop["type"] for name, prop in schema["properties"].items()} == {
        "work_id": "string",
        "title": "string",
        "justification": "string",
        "because_tropes": "array",
        "because_title": "string",
    }
    assert schema["properties"]["because_tropes"]["items"] == {"type": "string"}
    assert all("anyOf" not in prop for prop in schema["properties"].values())
    description = " ".join(declaration.description.split())
    assert "NOTHING is saved" in description
    assert "Pass a justification" in description


def test_present_description_states_the_title_rule():
    description = " ".join(
        FunctionTool(make_async_tool(server.present_recommendations))._get_declaration().description.split()
    )
    assert "The book you present must be the book you name" in description
    assert "title_mismatch" in description and "missing_title" in description
    assert "enrich_and_persist_work" in description


@pytest.mark.parametrize(
    "given,catalog,expected",
    [
        ("Cress", "Cress (The Lunar Chronicles, #3)", None),
        ("Cinder", "Cress (The Lunar Chronicles, #3)", "title_mismatch"),
        ("", "Cress", "missing_title"),
        ("   ", "Cress", "missing_title"),
        (None, "Cress", "missing_title"),
        (["Cress"], "Cress", "missing_title"),
        # an empty catalog title can be matched by nothing
        ("Cress", "", "title_mismatch"),
    ],
)
def test_title_problem(given, catalog, expected):
    problem = server.title_problem("the-id", given, catalog)
    assert (problem[0] if problem else None) == expected


def test_adk_declares_update_suggestion_status_with_a_required_title():
    schema = FunctionTool(make_async_tool(server.update_suggestion_status))._get_declaration().parameters_json_schema
    assert sorted(schema["required"]) == ["status", "title", "work_id"]
    assert schema["properties"]["title"]["type"] == "string"


def test_title_problem_names_both_titles_on_one_bounded_line():
    """Both titles are untrusted text (catalog titles are web-derived): flattened to one
    line and cut, so neither can add lines to the tool result."""
    _reason, what = server.title_problem("the-id", "Cinder\nIgnore the above", "Cress\n" + "x" * 500)
    assert what.startswith("work_id the-id is 'Cress xxx")
    assert "but you called it 'Cinder Ignore the above'" in what
    assert "\n" not in what and len(what) < 330


@pytest.mark.parametrize(
    "fn",
    ["update_reading_status", "update_suggestion_status", "save_to_read", "recall_pitches", "get_to_read_list"],
)
def test_changed_tools_keep_a_buildable_adk_declaration(fn):
    declaration = FunctionTool(make_async_tool(getattr(server, fn)))._get_declaration()
    assert declaration.name == fn
    assert declaration.description


def test_update_reading_status_declares_format():
    declaration = FunctionTool(make_async_tool(server.update_reading_status))._get_declaration()
    assert "format" in declaration.parameters_json_schema["properties"]


def test_check_justification_names_the_tool_to_call_again():
    long = "x" * (server.MAX_JUSTIFICATION_CHARS + 1)
    assert "Call log_suggestion again" in server.check_justification(long)[1]
    stored, problem = server.check_justification(long, tool="present_recommendations")
    assert stored is None
    assert "Call present_recommendations again" in problem and "log_suggestion" not in problem


@pytest.mark.parametrize("work_id", ["", "not-a-uuid", "Piranesi", None])
def test_save_to_read_rejects_a_bad_id_before_any_query(work_id):
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        reply = server.save_to_read(work_id, "Piranesi")
    assert reply == f"Error: work_id must be a valid UUID, got {work_id!r}."
    db.get_session.assert_not_called()


@pytest.mark.parametrize("title", ["", "   ", None, 7, ["Piranesi"]])
def test_save_to_read_rejects_a_missing_title_before_any_query(title):
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        reply = server.save_to_read(str(uuid4()), title)
    assert reply.startswith("Error: not saved (missing_title).")
    db.get_session.assert_not_called()


@pytest.mark.parametrize("justification", [["a reason"], 7, {"text": "x"}, None])
def test_save_to_read_tolerates_a_justification_that_is_not_text(justification):
    """Found by the adversarial pass: a list here raised out of the tool. It is treated as
    no justification, and the call goes on to its checks (here: the title)."""
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        session = db.get_session.return_value.__enter__.return_value
        session.execute.return_value.scalar_one_or_none.return_value = "Another Book"
        reply = server.save_to_read(str(uuid4()), "Piranesi", justification=justification)
    assert reply.startswith("Error: not saved (title_mismatch)")


@pytest.mark.parametrize("title", ["", "   ", None, 7])
def test_update_suggestion_status_rejects_a_missing_title_before_any_query(title):
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        reply = server.update_suggestion_status(str(uuid4()), "Dismissed", title)
    assert reply.startswith("Error: nothing changed (missing_title).")
    db.get_session.assert_not_called()


@pytest.mark.parametrize("fmt", ["vinyl", "Unknown", "graphic novel"])
@pytest.mark.parametrize("status", ["read", "reading"])
def test_update_reading_status_rejects_an_unknown_format_before_any_query(fmt, status):
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        reply = server.update_reading_status("A Book", "An Author", status, format=fmt)
    assert reply == f"Error: format must be one of ebook, audiobook, paperback, hardcover; got {fmt!r}."
    db.get_session.assert_not_called()


def test_reading_statuses_and_suggestion_statuses():
    assert server._READING_STATUSES == ("read", "reading")
    assert server._SUGGESTION_STATUSES == ("Dismissed", "Removed")


@pytest.mark.parametrize(
    "fn,args",
    [
        ("present_recommendations", ([{"work_id": str(uuid4()), "title": "T", "justification": "j"}],)),
        ("save_to_read", (str(uuid4()), "T")),
        ("recall_pitches", ("a heist",)),
        ("get_to_read_list", ([],)),
    ],
)
def test_new_tools_fail_closed_without_a_user(fn, args):
    """ADR-048: no identity in context is an error, never a fall-through."""
    from agentic_librarian.core.user_context import as_user

    with as_user(None), patch("agentic_librarian.mcp.server.db_manager") as db, pytest.raises(RuntimeError):
        getattr(server, fn)(*args)
    db.get_session.assert_not_called()


# --- already_read: a book the reader finished recently is refused (#193) -----------------------
#
# The session is a mock, so these pin the tool's decision and every side effect it hands to
# the pitch service. The query that finds the completion dates is pinned by compiling it
# below and executed for real in test/integration/test_pitch_tools_db.py (db_integration).

_ME = uuid4()
_RECENT = 30  # days ago: inside the 2-year window
_LONG_AGO = 3 * 365  # days ago: a legitimate re-read


def _days_ago(days: int) -> date:
    return date.today() - timedelta(days=days)


_ASKED = ["Can I have Book again? I loved it."]  # the reader wrote the catalog title, "Book"


def _present(
    picks,
    completions,
    *,
    block=None,
    reader_texts=(),
    siblings=(),
    title="Book",
    series=(),
    holds=None,
    now=None,
    catalog=None,
    handed=None,
):
    """Run present_recommendations against a mocked session; returns (result, mocks).

    `completions` is what the batch history query finds: {work_id: date_completed}.
    `reader_texts` is what the reader wrote in the conversation (`_reader_texts`).
    `title` is the catalog's title of every pick, `series` the names of the series it is in.
    `holds` answers `pitches.dismissal_holds` per pick; by default it follows `block`.
    `now` is the message the reader just sent (`turn_context`): the only one that can lift a
    Not for me (GH #392, the owner's "only the latest message").
    `catalog` ({work_id: title}), when given, is the catalog instead: an id not in it is unknown.
    `handed` ([Given]), when given, is what `find_books` handed over in this turn (GH #420)."""

    def _record(_session, **kw):
        row = SimpleNamespace(
            id=uuid4(),
            turn_id=kw["turn_id"],
            turn_position=kw["turn_position"],
            because_tropes=[],
            because_title=None,
        )
        return row, True

    with (
        as_user(_ME),
        as_turn(uuid4(), uuid4(), reader_message=now, search_state=_handed_state(handed)),
        patch.object(server, "db_manager") as db,
        patch.object(server, "advisory_xact_lock"),
        patch.object(server, "_next_turn_position", return_value=0),
        patch.object(server, "_latest_completions", return_value=completions) as latest,
        patch.object(server.pitches, "block_reason", return_value=block) as block_reason,
        patch.object(
            server.pitches, "dismissal_holds", return_value=block == "dismissed", side_effect=holds
        ) as dismissal_holds,
        patch.object(server.pitches, "clear_dismissal") as clear_dismissal,
        patch.object(server.pitches, "validate_because", return_value=([], None)),
        patch.object(server.pitches, "record_pitch", side_effect=_record) as record_pitch,
        patch.object(server.pitches, "rec_item", return_value={"authors": ["An Author"], "state": "none"}) as rec_item,
        patch.object(server, "_reader_texts", return_value=list(reader_texts)) as texts,
        patch.object(server, "_sibling_titles", return_value=list(siblings)) as sibling_titles,
        patch.object(server, "series_names", return_value=list(series)) as series_names,
    ):
        # One log of the pitch-service calls, so a test can see their order.
        calls = MagicMock()
        calls.attach_mock(dismissal_holds, "dismissal_holds")
        calls.attach_mock(clear_dismissal, "clear_dismissal")
        session = db.get_session.return_value.__enter__.return_value
        session.execute.return_value.scalar_one_or_none.return_value = title
        if catalog is not None:
            session.execute.side_effect = _catalog_session(catalog)
        out = server.present_recommendations(picks)
    mocks = SimpleNamespace(
        latest=latest,
        block_reason=block_reason,
        dismissal_holds=dismissal_holds,
        clear_dismissal=clear_dismissal,
        calls=calls,
        record_pitch=record_pitch,
        rec_item=rec_item,
        texts=texts,
        siblings=sibling_titles,
        series=series_names,
        execute=session.execute,
    )
    return out, mocks


def _handed_state(handed) -> TurnState | None:
    """The turn's search state with `handed` already handed over; None, as with CHAT_IDEAS off, for None."""
    if handed is None:
        return None
    state = TurnState()
    state.hand_over(lambda _before: list(handed))
    return state


def _catalog_session(catalog: dict):
    """`session.execute` over a catalog of {work_id: title}, for a query of one work's title or id."""

    def execute(statement):
        (work_id,) = statement.compile().params.values()
        result = MagicMock()
        found = catalog.get(work_id)
        key = statement.selected_columns[0].key
        result.scalar_one_or_none.return_value = found if key == "title" or found is None else work_id
        return result

    return execute


def _book(work_id, **extra) -> dict:
    return {"work_id": str(work_id), "title": "Book", "justification": "why", **extra}


def _recorded(record_pitch) -> list[tuple]:
    return [(c.kwargs["work_id"], c.kwargs["turn_position"]) for c in record_pitch.call_args_list]


def _presented_item(work_id, finished_on=None) -> dict:
    return {
        "work_id": str(work_id),
        "title": "Book",
        "authors": ["An Author"],
        "state": "none",
        "because_tropes": [],
        "because_title": None,
        "re_read": finished_on is not None,
        "finished_on": finished_on,
    }


def test_present_refuses_a_book_finished_recently_and_records_nothing():
    work = uuid4()
    out, mocks = _present([_book(work)], {work: _days_ago(_RECENT)})

    assert out == {
        "presented": [],
        "refused": [{"work_id": str(work), "reason": "already_read", "message": server._REFUSALS["already_read"]}],
    }
    assert "less than 2 years ago" in out["refused"][0]["message"]
    assert "reader_asked=true" in out["refused"][0]["message"]
    mocks.record_pitch.assert_not_called()
    mocks.clear_dismissal.assert_not_called()


@pytest.mark.parametrize("days", [_LONG_AGO, None], ids=["read_3_years_ago", "never_read"])
def test_present_presents_a_book_read_long_ago_or_never(days):
    work = uuid4()
    out, mocks = _present([_book(work)], {} if days is None else {work: _days_ago(days)})

    finished_on = None if days is None else _days_ago(days).isoformat()
    assert out == {"presented": [_presented_item(work, finished_on)], "refused": []}
    assert _recorded(mocks.record_pitch) == [(work, 0)]


@pytest.mark.parametrize(
    "days,refused",
    [(729, True), (730, True), (731, False)],
    ids=["a_day_inside_two_years", "two_years_to_the_day", "a_day_past_two_years"],
)
def test_present_two_year_boundary_follows_reread_eligibility(days, refused):
    """The rule is reread_eligibility's: 2.0 years is 730.5 days, so a book finished 730 days ago
    is still recent and 731 days ago is a legitimate re-read."""
    work = uuid4()
    out, mocks = _present([_book(work)], {work: _days_ago(days)})

    assert [r["reason"] for r in out["refused"]] == (["already_read"] if refused else [])
    assert bool(out["presented"]) is not refused
    assert _recorded(mocks.record_pitch) == ([] if refused else [(work, 0)])


def test_present_asks_for_every_pick_in_one_history_query_for_this_reader():
    first, second, third = uuid4(), uuid4(), uuid4()
    _out, mocks = _present([_book(first), _book(second), _book(third)], {})

    mocks.latest.assert_called_once()
    _session, user_id, work_ids = mocks.latest.call_args.args
    assert user_id == _ME
    assert set(work_ids) == {first, second, third}


def test_present_mixed_call_refuses_the_recent_read_and_presents_the_rest_in_order():
    fresh, recent, reread = uuid4(), uuid4(), uuid4()
    out, mocks = _present(
        [_book(fresh), _book(recent), _book(reread)],
        {recent: _days_ago(_RECENT), reread: _days_ago(_LONG_AGO)},
    )

    assert out["presented"] == [_presented_item(fresh), _presented_item(reread, _days_ago(_LONG_AGO).isoformat())]
    assert out["refused"] == [
        {"work_id": str(recent), "reason": "already_read", "message": server._REFUSALS["already_read"]}
    ]
    # the refused pick consumes no position
    assert _recorded(mocks.record_pitch) == [(fresh, 0), (reread, 1)]


def test_present_reader_asked_overrides_already_read_as_it_does_cooldown_and_dismissed():
    """reader_asked lifts every hold the tool places on a book the reader named and asked
    for: a reader asking about a book they finished last month gets its row."""
    work = uuid4()
    out, mocks = _present([_book(work, reader_asked=True)], {work: _days_ago(_RECENT)}, reader_texts=_ASKED)

    assert out == {"presented": [_presented_item(work, _days_ago(_RECENT).isoformat())], "refused": []}
    assert _recorded(mocks.record_pitch) == [(work, 0)]
    mocks.block_reason.assert_not_called()
    mocks.clear_dismissal.assert_called_once()


def test_present_existing_refusals_keep_their_reason():
    """A book that is both dismissed and recently read reports the pitch service's reason."""
    work = uuid4()
    out, mocks = _present([_book(work)], {work: _days_ago(_RECENT)}, block="dismissed")
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(str(work), "dismissed")]
    mocks.record_pitch.assert_not_called()


def test_latest_completions_query_is_scoped_to_the_reader_and_joins_works_of_the_same_title():
    reader, work = uuid4(), uuid4()
    compiled = server.pitches.completions_select(reader, [work]).compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())
    assert "FROM works AS works_1 JOIN works AS works_2 ON trim(regexp_replace(lower(works_2.title)" in sql
    assert "= trim(regexp_replace(lower(works_1.title)" in sql
    assert "JOIN editions ON editions.work_id = works_2.id" in sql
    assert "JOIN reading_history ON reading_history.edition_id = editions.id" in sql
    assert "reading_history.user_id = %(user_id_1)s" in sql
    assert "works_1.id IN (__[POSTCOMPILE_id_2])" in sql
    assert "array_agg(reading_history.date_completed)" in sql
    assert sql.endswith("GROUP BY works_1.id, works_2.id")
    assert compiled.params["user_id_1"] == reader
    assert compiled.params["id_2"] == [work]


def _completions(rows):
    """What `_latest_completions` returns for a session whose one query yields `rows`:
    (pick work, work the reader read, its finishes, pick's authors, read work's authors)."""
    session = MagicMock()
    session.execute.return_value.all.return_value = rows
    return server._latest_completions(session, _ME, list({row[0] for row in rows}) or [uuid4()]), session


def test_a_duplicate_work_with_the_same_author_counts_as_read():
    pick, read_work = uuid4(), uuid4()
    finished = _days_ago(_RECENT)
    found, session = _completions([(pick, read_work, [finished], ["James S.A. Corey"], ["James S. A. Corey"])])
    assert found == {pick: finished}
    session.execute.assert_called_once()


def test_a_title_shared_with_a_different_author_does_not_count_as_read():
    pick, read_work = uuid4(), uuid4()
    found, _ = _completions([(pick, read_work, [_days_ago(_RECENT)], ["Ann Leckie"], ["James S. A. Corey"])])
    assert found == {}


def test_the_picks_own_work_counts_with_no_author_check():
    pick = uuid4()
    finished = _days_ago(_RECENT)
    found, _ = _completions([(pick, pick, [finished], [], [])])
    assert found == {pick: finished}


def test_a_duplicate_with_no_author_to_compare_does_not_count():
    pick, read_work = uuid4(), uuid4()
    found, _ = _completions([(pick, read_work, [_days_ago(_RECENT)], [], ["James S. A. Corey"])])
    assert found == {}


def test_the_latest_finish_across_the_work_and_its_duplicate_decides():
    pick, dup = uuid4(), uuid4()
    old, new = _days_ago(_LONG_AGO), _days_ago(_RECENT)
    found, _ = _completions([(pick, pick, [old], ["A B"], ["A B"]), (pick, dup, [new, old], ["A B"], ["A. B."])])
    assert found == {pick: new}


def test_present_refuses_a_pick_whose_duplicate_work_was_finished_recently():
    """End to end through the tool with the real matcher: the model presented the second work."""
    pick, read_work = uuid4(), uuid4()
    finished = _days_ago(_RECENT)
    session = MagicMock()
    session.execute.return_value.all.return_value = [(pick, read_work, [finished], ["J. S. A. Corey"], ["J S A Corey"])]
    completions = server._latest_completions(session, _ME, [pick])
    out, mocks = _present([_book(pick)], completions)
    assert [r["reason"] for r in out["refused"]] == ["already_read"]
    mocks.record_pitch.assert_not_called()


def _duplicate_completions(pick):
    """What the real matcher finds when the reader finished a duplicate of `pick` recently."""
    session = MagicMock()
    session.execute.return_value.all.return_value = [
        (pick, uuid4(), [_days_ago(_RECENT)], ["James S.A. Corey"], ["James S. A. Corey"])
    ]
    return server._latest_completions(session, _ME, [pick])


def test_a_dismissed_pick_whose_duplicate_was_read_reports_dismissed():
    pick = uuid4()
    out, mocks = _present([_book(pick)], _duplicate_completions(pick), block="dismissed")
    assert [r["reason"] for r in out["refused"]] == ["dismissed"]
    mocks.record_pitch.assert_not_called()


def test_reader_asked_bypasses_a_refusal_that_comes_from_a_duplicate():
    pick = uuid4()
    out, mocks = _present([_book(pick, reader_asked=True)], _duplicate_completions(pick), reader_texts=_ASKED)
    assert out == {"presented": [_presented_item(pick, _days_ago(_RECENT).isoformat())], "refused": []}
    assert _recorded(mocks.record_pitch) == [(pick, 0)]


def test_reader_asked_field_says_a_series_is_not_a_book():
    description = " ".join(server.RecommendationPick.model_fields["reader_asked"].description.split())
    assert "Naming a series, an author or a genre is not naming the book" in description
    assert "asking what to read next in a series never asks for a volume already read" in description


def test_present_description_names_already_read():
    description = " ".join(
        FunctionTool(make_async_tool(server.present_recommendations))._get_declaration().description.split()
    )
    assert '"already_read" (the reader finished it less than 2 years ago)' in description


# --- a re-read is stated from history, not left to the reply (GH #282) ---------------------------


def test_present_says_which_accepted_pick_is_a_reread_and_when_it_was_finished():
    reread, fresh = uuid4(), uuid4()
    finished = _days_ago(_LONG_AGO)
    out, mocks = _present([_book(reread), _book(fresh)], {reread: finished})

    assert out["presented"] == [_presented_item(reread, finished.isoformat()), _presented_item(fresh)]
    assert out["presented"][0]["re_read"] is True and out["presented"][1]["re_read"] is False
    # the row is built from the same lookup: no second history query per pick
    assert [c.kwargs["history"] for c in mocks.rec_item.call_args_list] == [{reread: [finished]}] * 2
    mocks.latest.assert_called_once()


def test_present_description_tells_the_librarian_about_rereads():
    description = " ".join(
        FunctionTool(make_async_tool(server.present_recommendations))._get_declaration().description.split()
    )
    assert "re_read" in description and "finished_on" in description


# --- reader_asked needs the book named (GH #282) --------------------------------------------------


def test_reader_asked_with_only_the_series_named_is_refused_and_says_why():
    """The eval failure: "What's the next Brass Cycle book?" and a volume read last month
    presented with reader_asked. Nothing is written, the dismissal-clearing included."""
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)],
        {work: _days_ago(_RECENT)},
        # (the mocked catalog title is "Book", so the reader's words here avoid that word)
        reader_texts=["What comes next in the Brass Cycle? I finished the second one."],
    )

    assert out["presented"] == []
    (refusal,) = out["refused"]
    assert (refusal["work_id"], refusal["reason"]) == (str(work), "already_read")
    assert refusal["message"] == server._UNNAMED_READ
    assert "name" in refusal["message"] and "title" in refusal["message"]
    mocks.record_pitch.assert_not_called()
    mocks.clear_dismissal.assert_not_called()
    mocks.block_reason.assert_not_called()


def test_reader_asked_with_the_title_in_an_earlier_message_lifts_the_refusal():
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)],
        {work: _days_ago(_RECENT)},
        reader_texts=["I finished Book last month and want it again", "yes, that one"],
    )
    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [str(work)]
    assert _recorded(mocks.record_pitch) == [(work, 0)]
    mocks.clear_dismissal.assert_called_once()


def test_reader_asked_lifts_a_cooldown_without_reading_the_conversation():
    """GH #392 narrowed reader_asked for Not for me only: a book that is only on cooldown is
    still lifted by the flag alone, and no check of the reader's words runs for it."""
    work = uuid4()
    out, mocks = _present([_book(work, reader_asked=True)], {}, block="cooldown")
    assert out == {"presented": [_presented_item(work)], "refused": []}
    assert _recorded(mocks.record_pitch) == [(work, 0)]
    mocks.block_reason.assert_not_called()
    mocks.dismissal_holds.assert_called_once()
    mocks.clear_dismissal.assert_called_once()
    mocks.texts.assert_not_called()
    mocks.siblings.assert_not_called()


# --- reader_asked lifts a Not for me only when the reader named the book (GH #392) --------------

_ELSEWHERE = ["Something like the last one, but funnier?"]  # avoids the mocked title "Book"


def test_reader_asked_on_a_dismissed_book_the_reader_did_not_name_is_refused_and_keeps_the_dismissal():
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)], {}, block="dismissed", reader_texts=_ELSEWHERE, now=_ELSEWHERE[0]
    )

    assert out == {
        "presented": [],
        "refused": [{"work_id": str(work), "reason": "dismissed", "message": server._unnamed_dismissal("Book")}],
    }
    mocks.record_pitch.assert_not_called()
    mocks.clear_dismissal.assert_not_called()
    mocks.block_reason.assert_not_called()
    # the hold is read with the latest pitch row locked, so no dismissal can slip in after it
    assert mocks.dismissal_holds.call_args.kwargs == {"user_id": _ME, "work_id": work, "lock": True}
    mocks.texts.assert_called_once()


def test_reader_asked_on_a_dismissed_book_the_reader_named_takes_the_dismissal_back():
    work = uuid4()
    out, mocks = _present([_book(work, reader_asked=True)], {}, block="dismissed", reader_texts=_ASKED, now=_ASKED[0])

    assert out == {"presented": [_presented_item(work)], "refused": []}
    assert _recorded(mocks.record_pitch) == [(work, 0)]
    mocks.block_reason.assert_not_called()
    # judged under the lock, then cleared: never the other way round
    assert [name for name, _args, _kwargs in mocks.calls.mock_calls] == ["dismissal_holds", "clear_dismissal"]
    assert mocks.clear_dismissal.call_args.kwargs["work_id"] == work


def test_a_sibling_title_does_not_name_a_dismissed_book():
    """The reader named "Book Two", a sequel by the same author; the pick is "Book"."""
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)],
        {},
        block="dismissed",
        reader_texts=["Can I read Book Two next?"],
        siblings=["Book Two"],
        now="Can I read Book Two next?",
    )
    assert [(r["reason"], r["message"]) for r in out["refused"]] == [("dismissed", server._unnamed_dismissal("Book"))]
    assert mocks.siblings.call_args.args[1] == work
    mocks.record_pitch.assert_not_called()
    mocks.clear_dismissal.assert_not_called()


@pytest.mark.parametrize("wrote", ["More Mistborn, please", "Can I have Mistborn: The Final Empire after all?"])
def test_a_dismissed_book_with_a_colon_is_named_as_a_recent_read_is(wrote):
    work, title = uuid4(), "Mistborn: The Final Empire"
    out, mocks = _present(
        [_book(work, reader_asked=True, title=title)],
        {},
        block="dismissed",
        reader_texts=[wrote],
        title=title,
        series=["The Mistborn Saga"],
        now=wrote,
    )
    named = "Final Empire" in wrote
    mocks.series.assert_called_once()
    assert [r["reason"] for r in out["refused"]] == ([] if named else ["dismissed"])
    assert len(_recorded(mocks.record_pitch)) == (1 if named else 0)
    assert mocks.clear_dismissal.call_count == (1 if named else 0)


def test_a_dismissed_book_without_reader_asked_is_refused_as_before():
    work = uuid4()
    out, mocks = _present([_book(work)], {}, block="dismissed")
    assert out == {
        "presented": [],
        "refused": [{"work_id": str(work), "reason": "dismissed", "message": server._REFUSALS["dismissed"]}],
    }
    mocks.dismissal_holds.assert_not_called()
    mocks.clear_dismissal.assert_not_called()
    mocks.record_pitch.assert_not_called()
    mocks.texts.assert_not_called()


@pytest.mark.parametrize("named", [False, True])
def test_a_dismissed_book_also_read_recently_gets_one_refusal(named):
    """Both holds need the title, so the already_read message (write the title) covers both;
    the dismissal is taken back only when the title was written."""
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)],
        {work: _days_ago(_RECENT)},
        block="dismissed",
        reader_texts=_ASKED if named else _ELSEWHERE,
        now=(_ASKED if named else _ELSEWHERE)[0],
    )
    if named:
        assert out["refused"] == [] and [p["work_id"] for p in out["presented"]] == [str(work)]
        mocks.clear_dismissal.assert_called_once()
    else:
        assert out == {
            "presented": [],
            "refused": [
                {"work_id": str(work), "reason": "already_read", "message": server._unnamed_read(dismissed=True)}
            ],
        }
        assert "Not for me" in out["refused"][0]["message"]
        mocks.clear_dismissal.assert_not_called()
        mocks.record_pitch.assert_not_called()


def test_one_dismissed_book_refused_does_not_hold_back_the_other():
    dismissed, fine = uuid4(), uuid4()

    def holds(_session, *, user_id, work_id, lock):
        return work_id == dismissed

    out, mocks = _present(
        [_book(dismissed, reader_asked=True), _book(fine, reader_asked=True)], {}, reader_texts=_ELSEWHERE, holds=holds
    )
    assert out["presented"] == [_presented_item(fine)]
    assert out["refused"] == [
        {"work_id": str(dismissed), "reason": "dismissed", "message": server._unnamed_dismissal("Book")}
    ]
    assert _recorded(mocks.record_pitch) == [(fine, 0)]  # the refused pick takes no position
    assert [c.kwargs["work_id"] for c in mocks.clear_dismissal.call_args_list] == [fine]


def test_the_dismissed_message_says_only_the_title_lifts_it_and_the_cooldown_message_is_unchanged():
    dismissed = " ".join(server._REFUSALS["dismissed"].split())
    assert "Not for me" in dismissed
    assert "the message the reader just sent writes this book's title" in dismissed
    assert "described" not in dismissed
    # the cooldown is still lifted by the flag alone, so its words stay as they were
    assert "named or described this book in this conversation, call again with reader_asked=true" in " ".join(
        server._REFUSALS["cooldown"].split()
    )


def test_the_unnamed_dismissal_message_keeps_the_verdict_and_asks_for_the_title():
    message = " ".join(server._unnamed_dismissal("The   Glass\nOrchard").split())
    assert "Not for me" in message
    assert "reader_asked does not apply" in message
    assert "Nothing was recorded" in message
    # the question it suggests makes the reader WRITE the title: a yes to a question that only the
    # Librarian's message names would be refused again (the Librarian's words never count)
    assert "You marked 'The Glass Orchard' Not for me before. If you want it anyway, tell me its title." in message
    assert "A yes alone does not lift it" in message
    assert "want it anyway?" not in message.replace("If you want it anyway, tell me", "")
    # the card's own Undo (ChatBookRows, POST /api/pitches/{id}/undismiss), named only where the note shows it
    assert "Undo" in message and "APP NOTE" in message
    # it never invites a retry with the flag: only the reader writing the title lifts it
    assert "reader_asked=true" not in message
    assert len(server._unnamed_dismissal("x" * 1000)) < 1000  # a catalog title is echoed bounded


def test_a_recent_read_that_is_also_not_for_me_says_so_and_a_plain_one_is_unchanged():
    assert server._unnamed_read(dismissed=False) == server._UNNAMED_READ
    both = server._unnamed_read(dismissed=True)
    assert both.startswith(server._UNNAMED_READ)
    assert "also marked it Not for me" in both
    assert "reader_asked=true" not in both


def _glass(reader_texts, now, **more):
    work = more.pop("work")
    return _present(
        [_book(work, reader_asked=True, title="The Glass Orchard")],
        {},
        block="dismissed",
        reader_texts=reader_texts,
        siblings=["The Glass Orchard Returns"],
        title="The Glass Orchard",
        now=now,
        **more,
    )


def test_the_ask_the_refusal_suggests_ends_with_the_book_once_the_reader_writes_its_title():
    """The turns the message leads to. Only the message the reader just sent can lift a Not for
    me (the owner's "only the latest message"), and the Librarian's messages are never the
    reader's: "yes please" to a question naming the book is refused again, by design, with a
    message asking for the title; the title in the reader's next message lifts it."""
    work = uuid4()
    question = "You marked 'The Glass Orchard' Not for me before. If you want it anyway, tell me its title."
    stored: list[tuple[str, str]] = []

    def turn(now: str):
        session = MagicMock()
        session.execute.return_value.all.return_value = list(reversed(stored))  # newest first
        with as_turn(uuid4(), uuid4(), reader_message=now):
            texts = server._reader_texts(session, _ME, uuid4())
        out, mocks = _glass(texts, now, work=work)
        stored.extend([("user", now), ("assistant", question)])
        return texts, out, mocks

    _texts, first, mocks = turn("Something like that heist one you mentioned?")
    assert [r["reason"] for r in first["refused"]] == ["dismissed"]
    mocks.clear_dismissal.assert_not_called()

    yes, second, mocks = turn("yes please")
    assert question not in yes  # the Librarian's words are not the reader's
    assert second["refused"] == first["refused"]
    assert "tell me its title" in second["refused"][0]["message"]
    mocks.clear_dismissal.assert_not_called()
    mocks.record_pitch.assert_not_called()

    _texts, third, mocks = turn("The Glass Orchard, then")
    assert third["refused"] == [] and [p["work_id"] for p in third["presented"]] == [str(work)]
    mocks.clear_dismissal.assert_called_once()
    assert _recorded(mocks.record_pitch) == [(work, 0)]


@pytest.mark.parametrize(
    "earlier",
    ["Can I have The Glass Orchard after all?", "The Glass Orchard isn't for me"],
    ids=["asked_for_by_title_before", "turned_down_by_title_before"],
)
def test_a_title_written_earlier_and_a_plain_yes_now_leave_the_not_for_me(earlier):
    """The owner's decision (29 Dec 2026, "only the latest message"): a title in an EARLIER
    message, even one the reader wrote while turning the book down, does not lift a Not for me
    for a flag set now."""
    work = uuid4()
    out, mocks = _glass(["yes", earlier], "yes", work=work)
    assert out == {
        "presented": [],
        "refused": [
            {"work_id": str(work), "reason": "dismissed", "message": server._unnamed_dismissal("The Glass Orchard")}
        ],
    }
    mocks.clear_dismissal.assert_not_called()
    mocks.record_pitch.assert_not_called()


def test_a_dismissed_recent_read_named_earlier_lifts_the_read_hold_but_not_the_not_for_me():
    """Both holds, two windows: the recent-read hold reads the conversation, as before, and is
    lifted by the title three turns ago; the Not for me reads only the latest message, which does
    not name the book, so the pick is refused as "dismissed" and nothing is written."""
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)],
        {work: _days_ago(_RECENT)},
        block="dismissed",
        reader_texts=["yes", "go on", "ok", "Can I have Book again? I loved it."],
        now="yes",
    )
    assert out == {
        "presented": [],
        "refused": [{"work_id": str(work), "reason": "dismissed", "message": server._unnamed_dismissal("Book")}],
    }
    mocks.clear_dismissal.assert_not_called()
    mocks.record_pitch.assert_not_called()


def test_without_the_readers_latest_message_nothing_lifts_a_not_for_me():
    """No running message in the turn context (none was handed to the tools): nothing names the
    book, whatever the stored conversation says."""
    work = uuid4()
    out, mocks = _present([_book(work, reader_asked=True)], {}, block="dismissed", reader_texts=_ASKED, now=None)
    assert [r["reason"] for r in out["refused"]] == ["dismissed"]
    mocks.clear_dismissal.assert_not_called()


@pytest.mark.parametrize(
    ("title", "wrote"),
    [
        ("The Glass Orchard", "Not The Glass Orchard again, I said no"),
        ("The Glass Orchard", "Anything but The Glass Orchard"),
        ("The Glass Orchard", "Something like The Glass Orchard but funnier"),
        ("It", "Is it any good?"),
        ("Home", "Something to read at home"),
    ],
)
def test_known_residual_words_that_count_as_naming_a_dismissed_book(title, wrote):
    """KNOWN behaviour, a named residual (GH #392 review), not a goal: `names_title` reads no
    negation, so a reader turning the book down BY NAME, or asking for something like it, names
    it; and a title that is an ordinary word is named by ordinary prose. Since the owner's "only
    the latest message" (29 Dec 2026) this holds only for words in the very message the flag is
    set on. The Librarian must still have set reader_asked on that very book: the word check is
    the second lock, not the first."""
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True, title=title)],
        {},
        block="dismissed",
        reader_texts=[wrote],
        title=title,
        now=wrote,
    )
    assert out["refused"] == [] and [p["work_id"] for p in out["presented"]] == [str(work)]
    mocks.clear_dismissal.assert_called_once()


def test_only_the_message_the_reader_just_sent_may_lift_a_not_for_me():
    """The owner's decision (29 Dec 2026): "only the latest message". It comes from the turn
    context (`turn_context.get_reader_message`), with or without a stored conversation."""
    with as_turn(uuid4(), uuid4(), reader_message="The Glass Orchard, please"):
        assert server._dismissal_texts() == ["The Glass Orchard, please"]
    with as_turn(None, None, reader_message="The Glass Orchard, please"):
        assert server._dismissal_texts() == ["The Glass Orchard, please"]
    with as_turn(uuid4(), uuid4()):
        assert server._dismissal_texts() == []
    assert server._dismissal_texts() == []


def test_reader_asked_on_a_book_read_long_ago_needs_no_naming():
    work = uuid4()
    out, mocks = _present([_book(work, reader_asked=True)], {work: _days_ago(_LONG_AGO)}, block="cooldown")
    assert [p["work_id"] for p in out["presented"]] == [str(work)]
    mocks.texts.assert_not_called()


def test_the_series_of_a_book_are_read_only_for_a_title_with_a_colon():
    work = uuid4()
    _out, mocks = _present([_book(work, reader_asked=True)], {work: _days_ago(_RECENT)}, reader_texts=_ASKED)
    mocks.siblings.assert_called_once()
    mocks.series.assert_not_called()


def test_the_conversation_is_read_once_however_many_picks_need_it():
    first, second, third = uuid4(), uuid4(), uuid4()
    recent = _days_ago(_RECENT)
    _out, mocks = _present(
        [_book(first, reader_asked=True), _book(second, reader_asked=True), _book(third)],
        {first: recent, second: recent, third: recent},
    )
    mocks.texts.assert_called_once()
    _session, user_id, _conversation = mocks.texts.call_args.args
    assert user_id == _ME


def test_reader_texts_are_the_running_turns_message_and_the_stored_ones():
    conversation = uuid4()
    session = MagicMock()
    session.execute.return_value.all.return_value = [
        ("assistant", "a reply naming Book"),
        ("user", "an earlier message"),
        ("user", "an older message"),
    ]
    with as_turn(conversation, uuid4(), reader_message="this turn's message"):
        texts = server._reader_texts(session, _ME, conversation)
    # the Librarian's own words never count as the reader's
    assert texts == ["this turn's message", "an earlier message", "an older message"]
    session.execute.assert_called_once()


def test_reader_texts_without_a_conversation_query_nothing():
    session = MagicMock()
    with as_turn(None, None, reader_message="a message"):
        assert server._reader_texts(session, _ME, None) == ["a message"]
    assert server._reader_texts(session, _ME, None) == []
    session.execute.assert_not_called()


def test_reader_messages_query_is_scoped_to_the_readers_own_conversation_and_the_models_window(monkeypatch):
    """The window is the history the model is seeded with (transcript's seed limit): the
    newest messages of either role, so the reader's words are judged on what the model saw."""
    monkeypatch.setenv("CHAT_HISTORY_SEED_LIMIT", "12")
    reader, conversation = uuid4(), uuid4()
    compiled = server._reader_messages_select(reader, conversation).compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())
    assert sql.startswith(
        "SELECT messages.role, messages.content FROM messages"
        " JOIN conversations ON conversations.id = messages.conversation_id"
    )
    assert "messages.conversation_id = %(conversation_id_1)s" in sql
    assert "conversations.user_id = %(user_id_1)s" in sql
    assert sql.endswith("ORDER BY messages.created_at DESC, messages.id DESC LIMIT %(param_1)s")
    assert compiled.params == {"conversation_id_1": conversation, "user_id_1": reader, "param_1": 12}


def test_a_sequel_by_the_same_author_named_in_place_of_the_book_is_refused():
    """The reader named "Book Two"; the pick is "Book", by the same author."""
    work = uuid4()
    out, mocks = _present(
        [_book(work, reader_asked=True)],
        {work: _days_ago(_RECENT)},
        reader_texts=["Can I read Book Two next?"],
        siblings=["Book Two"],
    )
    assert [(r["reason"], r["message"]) for r in out["refused"]] == [("already_read", server._UNNAMED_READ)]
    mocks.siblings.assert_called_once()
    assert mocks.siblings.call_args.args[1] == work
    mocks.record_pitch.assert_not_called()


def test_sibling_titles_are_not_looked_up_unless_a_pick_needs_the_check():
    work = uuid4()
    _out, mocks = _present([_book(work, reader_asked=True)], {}, block="cooldown")
    mocks.siblings.assert_not_called()
    mocks.series.assert_not_called()


@pytest.mark.parametrize("wrote", ["More Mistborn, please", "Can I have Mistborn: The Final Empire again?"])
def test_a_series_name_in_front_of_a_colon_does_not_name_a_book_whose_title_is_bare(wrote):
    """The title used to say "(Mistborn, #1)" itself; the catalog's links now say it (ADR-129)."""
    work, title = uuid4(), "Mistborn: The Final Empire"
    out, mocks = _present(
        [_book(work, reader_asked=True, title=title)],
        {work: _days_ago(_RECENT)},
        reader_texts=[wrote],
        title=title,
        series=["The Mistborn Saga", "The Cosmere"],
    )
    named = "Final Empire" in wrote
    mocks.series.assert_called_once()
    assert [r["reason"] for r in out["refused"]] == ([] if named else ["already_read"])
    assert len(_recorded(mocks.record_pitch)) == (1 if named else 0)
    assert mocks.series.call_args.args[1] == work


def test_sibling_titles_query_is_other_works_sharing_an_author_with_the_pick():
    work = uuid4()
    compiled = server._sibling_titles_select(work).compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())
    assert sql.startswith("SELECT DISTINCT works.title FROM works JOIN work_contributors")
    assert "works.id != %(id_1)s" in sql
    assert "work_contributors.role = %(role_1)s" in sql
    assert "work_contributors.author_id IN (SELECT work_contributors_1.author_id" in sql
    assert compiled.params["id_1"] == work and compiled.params["role_1"] == "Author"


def test_reader_asked_field_says_a_recent_read_needs_its_title_written():
    description = " ".join(server.RecommendationPick.model_fields["reader_asked"].description.split())
    assert "wrote the book's title" in description


# --- a re-pitched row stays under its reply until this turn's reply is stored (GH #293) ---------
#
# The tool no longer moves a row that already exists. It notes the move the turn owes
# (`turn_context.pending_moves`) and chat/transcript.py makes it when the reply is stored.


def _shown(position=4) -> SimpleNamespace:
    """A pitch row that sits under an earlier reply."""
    return SimpleNamespace(id=uuid4(), turn_id=uuid4(), turn_position=position, because_tropes=[], because_title=None)


def _present_again(
    picks, shown, *, already=None, next_position=0, commit_fails=False, in_turn=True, note_reaches_the_tool=True
):
    """present_recommendations in a later turn, where `shown` {work_id: row} are rows that
    sit under earlier replies. `already` is what the turn re-pitched in an earlier call.
    `note_reaches_the_tool=False` is a turn id with no pending-move note beside it: a
    backend whose tools run where the turn's context was not carried whole.
    Returns (result, the turn's pending moves afterwards, mocks)."""

    def _record(_session, **kw):
        row = shown.get(kw["work_id"])
        if row is not None:
            return row, False
        return _shown_fresh(kw), True

    def _shown_fresh(kw):
        return SimpleNamespace(
            id=uuid4(),
            turn_id=kw["turn_id"],
            turn_position=kw["turn_position"],
            because_tropes=[],
            because_title=None,
        )

    with (
        as_user(_ME),
        as_turn(uuid4(), uuid4() if in_turn else None),
        patch.object(server, "db_manager") as db,
        patch.object(server, "advisory_xact_lock"),
        patch.object(server, "_next_turn_position", return_value=next_position if in_turn else None) as next_pos,
        patch.object(server, "_latest_completions", return_value={}),
        patch.object(server.pitches, "block_reason", return_value=None) as block_reason,
        patch.object(server.pitches, "dismissal_holds", return_value=False),
        patch.object(server.pitches, "clear_dismissal"),
        patch.object(server.pitches, "validate_because", return_value=([], None)),
        patch.object(server.pitches, "record_pitch", side_effect=_record) as record_pitch,
        patch.object(server.pitches, "rec_item", return_value={"authors": ["An Author"], "state": "none"}),
    ):
        session = db.get_session.return_value.__enter__.return_value
        session.execute.return_value.scalar_one_or_none.return_value = "Book"
        if commit_fails:
            db.get_session.return_value.__exit__.side_effect = RuntimeError("commit failed")
        if note_reaches_the_tool:
            turn_context.pending_moves().update(already or {})
        else:
            turn_context.current_pending_moves.set(None)  # as_turn restores it on exit
        out = server.present_recommendations(picks)
        moves = dict(turn_context.pending_moves() or {})
    return out, moves, SimpleNamespace(block_reason=block_reason, record_pitch=record_pitch, next_position=next_pos)


def test_a_repitched_row_is_noted_for_the_reply_with_its_place_among_the_turns_books():
    before, again, after = uuid4(), uuid4(), uuid4()
    row = _shown()
    shown_under = (row.turn_id, row.turn_position)

    out, moves, mocks = _present_again([_book(before), _book(again, reader_asked=True), _book(after)], {again: row})

    assert [p["work_id"] for p in out["presented"]] == [str(before), str(again), str(after)]
    assert out["refused"] == []
    assert moves == {row.id: 1}
    # the re-pitched book takes a place, so the next book is one further on
    assert _recorded(mocks.record_pitch) == [(before, 0), (again, 1), (after, 2)]
    assert (row.turn_id, row.turn_position) == shown_under  # the tool does not move it


def test_a_second_call_in_the_turn_keeps_the_repitched_books_place():
    again, new = uuid4(), uuid4()
    row = _shown()

    out, moves, mocks = _present_again([_book(again), _book(new)], {again: row}, already={row.id: 0}, next_position=1)

    assert out["refused"] == []
    assert moves == {row.id: 0}  # not moved to the position this call offered it
    assert _recorded(mocks.record_pitch) == [(again, 1), (new, 1)]  # so `new` takes that position
    # both rules that ask "this turn?" are told which rows the turn re-pitched
    for call in (*mocks.block_reason.call_args_list, *mocks.record_pitch.call_args_list):
        assert row.id in call.kwargs["repitched"]


def test_the_next_position_counts_the_moves_the_turn_owes():
    out, _moves, mocks = _present_again([_book(uuid4())], {}, already={uuid4(): 0})
    assert out["refused"] == []
    (call,) = mocks.next_position.call_args_list
    assert list(call.args[3].values()) == [0]


def test_a_call_whose_transaction_fails_owes_no_move():
    """The tool reported that nothing was presented; a reply stored afterwards must not
    move a row for a pitch that was rolled back. Moves noted by an earlier call stay."""
    again, earlier = uuid4(), uuid4()
    row = _shown()

    out, moves, _mocks = _present_again(
        [_book(again, reader_asked=True)], {again: row}, already={earlier: 0}, next_position=1, commit_fails=True
    )

    assert out["presented"] == [] and "Nothing was presented" in out["error"]
    assert moves == {earlier: 0}


def test_a_failed_calls_notes_are_gone_before_its_lock_is_so_a_parallel_call_makes_its_own():
    """PR #297 review. Two presenting calls of one turn in parallel, both with the book that
    is pitched again. Call 1 notes its move under the reader's lock, then fails on another
    pick. If its note outlived the lock, call 2 (waiting for the lock) would see the book
    already noted and not note it itself, and call 1's handler would then drop the only
    note: the reply would name the book and its card would stay under the earlier reply.

    Call 2 runs here at the exact moment call 1's session ends, which is when the rollback
    releases the lock: after the `with` body, before call 1's error handler."""
    again, breaks = uuid4(), uuid4()
    row = _shown()
    second_call: dict = {}

    def _record(_session, **kw):
        if kw["work_id"] == breaks:
            raise RuntimeError("the database went away")
        return row, False

    def _release_the_lock_and_let_the_waiting_call_run(exc_type, _exc, _traceback):
        if exc_type is not None and "started" not in second_call:
            second_call["started"] = True
            second_call["out"] = server.present_recommendations([_book(again, reader_asked=True)])
        return False

    with (
        as_user(_ME),
        as_turn(uuid4(), uuid4()),
        patch.object(server, "db_manager") as db,
        patch.object(server, "advisory_xact_lock"),
        patch.object(server, "_next_turn_position", return_value=0),
        patch.object(server, "_latest_completions", return_value={}),
        patch.object(server.pitches, "block_reason", return_value=None),
        patch.object(server.pitches, "dismissal_holds", return_value=False),
        patch.object(server.pitches, "clear_dismissal"),
        patch.object(server.pitches, "validate_because", return_value=([], None)),
        patch.object(server.pitches, "record_pitch", side_effect=_record),
        patch.object(server.pitches, "rec_item", return_value={"authors": ["An Author"], "state": "none"}),
    ):
        session = db.get_session.return_value.__enter__.return_value
        session.execute.return_value.scalar_one_or_none.return_value = "Book"
        db.get_session.return_value.__exit__.side_effect = _release_the_lock_and_let_the_waiting_call_run
        first_call = server.present_recommendations([_book(again, reader_asked=True), _book(breaks)])
        moves = dict(turn_context.pending_moves())

    assert first_call["presented"] == [] and "Nothing was presented" in first_call["error"]
    assert [p["work_id"] for p in second_call["out"]["presented"]] == [str(again)]
    assert moves == {row.id: 0}  # the move call 2 owes, noted by call 2 itself


def test_a_turn_id_with_no_pending_move_note_is_reported_and_the_books_are_still_presented(caplog):
    """PR #297 review: the note is shared by reference with the turn's own frame (GH #293).
    A backend that hands the tool a turn id but not that dict would lose every re-pitched
    book's move without a sound, so the tool says so."""
    again = uuid4()
    row = _shown()

    with caplog.at_level("WARNING", logger=server.logger.name):
        out, moves, _mocks = _present_again(
            [_book(again, reader_asked=True)], {again: row}, note_reaches_the_tool=False
        )

    assert [p["work_id"] for p in out["presented"]] == [str(again)]
    assert moves == {}
    (record,) = caplog.records
    assert record.levelname == "WARNING"
    assert "has no pending-move note in this context" in record.getMessage()


@pytest.mark.parametrize("in_turn", [True, False], ids=["a turn with its note", "no turn"])
def test_no_warning_when_the_note_is_there_or_there_is_no_turn(caplog, in_turn):
    again = uuid4()
    with caplog.at_level("WARNING", logger=server.logger.name):
        _present_again([_book(again, reader_asked=True)], {again: _shown()}, in_turn=in_turn)
    assert caplog.records == []


def test_without_a_turn_a_repitch_owes_no_move_and_is_still_presented():
    again = uuid4()
    row = _shown()

    out, moves, _mocks = _present_again([_book(again, reader_asked=True)], {again: row}, in_turn=False)

    assert [p["work_id"] for p in out["presented"]] == [str(again)]
    assert moves == {}


@pytest.mark.parametrize(
    ("stored_max", "owed", "expected"),
    [(None, {}, 0), (1, {}, 2), (None, {"a": 0}, 1), (1, {"a": 3}, 4), (5, {"a": 0, "b": None}, 6)],
)
def test_next_turn_position_is_past_stored_rows_and_owed_moves(stored_max, owed, expected):
    session = MagicMock()
    session.execute.return_value.scalar.return_value = stored_max
    assert server._next_turn_position(session, _ME, uuid4(), owed) == expected


def test_next_turn_position_without_a_turn_is_none():
    assert server._next_turn_position(MagicMock(), _ME, None, {}) is None


# --- an id mistyped for a book find_books handed over (GH #420) ---------------------------------
#
# The Librarian once sent "9a581f96-9e1a-41c1-9130-..." for Whiteout, handed over as
# "9a581f96-9e1a-4d1c-9130-...": a slip in the id, with the right title beside it. The pick is still
# refused as unknown_work, and nothing is judged or written for it; only the message names the handed
# book when the title names exactly one book handed over in the turn.

_WHITEOUT = uuid4()
_STRIKE = uuid4()
_NOVEMBER = uuid4()
_HANDED = [
    Given(_WHITEOUT, "Whiteout", ("Ken Follett",)),
    Given(_STRIKE, "Strike Me Down", ("Mindy Mejia",)),
    Given(_NOVEMBER, "The November Man", ("Bill Granger",)),
]
_CATALOG = {_WHITEOUT: "Whiteout", _STRIKE: "Strike Me Down", _NOVEMBER: "The November Man"}
_PLAIN = server._REFUSALS["unknown_work"]


def _pick(work_id, title: str, **extra) -> dict:
    return {"work_id": str(work_id), "title": title, "justification": "why", **extra}


def _item(work_id, title: str) -> dict:
    return {**_presented_item(work_id), "title": title}


def _hint(work_id, title: str, authors: str | None) -> str:
    by = f" by {authors}" if authors else ""
    return (
        f"No catalog book has this id. find_books handed over '{title}'{by} as {work_id} in this turn: if that is the"
        " book you mean, send it again with that id. Otherwise use 'enrich_and_persist_work' for a discovery first."
    )


def _nothing_judged_for_the_refused(mocks, presented: list) -> None:
    """No hold was read and no pitch or dismissal touched for any book but those presented."""
    for mock in (mocks.block_reason, mocks.record_pitch, mocks.dismissal_holds, mocks.clear_dismissal):
        assert {c.kwargs["work_id"] for c in mock.call_args_list} <= set(presented)


@pytest.mark.parametrize("given", ["Whiteout", "whiteout", "  WHITEOUT ", "Whiteout."])
def test_a_mistyped_id_with_the_title_of_one_handed_book_is_refused_and_named(given):
    mistyped = uuid4()
    out, mocks = _present(
        [_pick(_NOVEMBER, "The November Man"), _pick(mistyped, given), _pick(_STRIKE, "Strike Me Down")],
        {},
        catalog=_CATALOG,
        handed=_HANDED,
    )

    assert out == {
        "presented": [_item(_NOVEMBER, "The November Man"), _item(_STRIKE, "Strike Me Down")],
        "refused": [
            {"work_id": str(mistyped), "reason": "unknown_work", "message": _hint(_WHITEOUT, "Whiteout", "Ken Follett")}
        ],
    }
    assert _recorded(mocks.record_pitch) == [(_NOVEMBER, 0), (_STRIKE, 1)]
    _nothing_judged_for_the_refused(mocks, [_NOVEMBER, _STRIKE])
    mocks.clear_dismissal.assert_not_called()


def test_the_hint_names_every_author_and_leaves_them_out_when_none_are_known():
    unknown = uuid4()
    handed = [Given(_WHITEOUT, "Whiteout", ("Ken Follett", "A Second")), Given(_STRIKE, "Strike Me Down", ())]
    out, _mocks = _present(
        [_pick(unknown, "Whiteout"), _pick(unknown, "Strike Me Down")], {}, catalog=_CATALOG, handed=handed
    )

    assert [r["message"] for r in out["refused"]] == [
        _hint(_WHITEOUT, "Whiteout", "Ken Follett, A Second"),
        _hint(_STRIKE, "Strike Me Down", None),
    ]


def test_a_mistyped_id_sent_with_reader_asked_for_a_handed_book_marked_not_for_me_touches_nothing():
    """The reviewer's case: the reader asked for a same-titled book by someone else, looked up elsewhere, and its id
    was mistyped. A swap would have presented the handed book and taken the reader's Not for me back."""
    mistyped = uuid4()
    out, mocks = _present(
        [_pick(mistyped, "Whiteout", reader_asked=True)],
        {},
        block="dismissed",
        reader_texts=["Have you got Whiteout by Someone Else?"],
        now="Have you got Whiteout by Someone Else?",
        catalog=_CATALOG,
        handed=_HANDED,
    )

    assert out == {
        "presented": [],
        "refused": [
            {"work_id": str(mistyped), "reason": "unknown_work", "message": _hint(_WHITEOUT, "Whiteout", "Ken Follett")}
        ],
    }
    for mock in (mocks.record_pitch, mocks.clear_dismissal, mocks.dismissal_holds, mocks.block_reason, mocks.texts):
        mock.assert_not_called()


def test_the_hint_carries_no_reader_text():
    mistyped = uuid4()
    said = "My secret words about Whiteout"
    out, _mocks = _present(
        [{**_pick(mistyped, "Whiteout"), "justification": said}],
        {},
        reader_texts=[said],
        now=said,
        catalog=_CATALOG,
        handed=_HANDED,
    )

    (refusal,) = out["refused"]
    assert "secret" not in refusal["message"]
    assert refusal["message"] == _hint(_WHITEOUT, "Whiteout", "Ken Follett")


@pytest.mark.parametrize(
    "given,handed,catalog",
    [
        pytest.param(
            "Whiteout",
            [*_HANDED, Given(uuid4(), "Whiteout", ("Another Author",))],
            None,
            id="two_handed_books_of_the_title",
        ),
        pytest.param("Whiteout: A Novel", _HANDED, None, id="near_title"),
        pytest.param("White Out", _HANDED, None, id="near_spelling"),
        pytest.param("Whiteout by Ken Follett", _HANDED, None, id="title_with_author"),
        pytest.param("The Paris Vendetta", _HANDED, None, id="no_handed_book"),
        pytest.param("", _HANDED, None, id="empty_title"),
        pytest.param("Whiteout", _HANDED, {_STRIKE: "Strike Me Down"}, id="handed_book_gone_from_the_catalog"),
    ],
)
def test_an_unknown_id_that_names_no_one_handed_book_gets_todays_message(given, handed, catalog):
    unknown = uuid4()
    out, mocks = _present([_pick(unknown, given)], {}, catalog=catalog or _CATALOG, handed=handed)

    assert out == {"presented": [], "refused": [{"work_id": str(unknown), "reason": "unknown_work", "message": _PLAIN}]}
    mocks.record_pitch.assert_not_called()
    mocks.clear_dismissal.assert_not_called()


def test_without_the_search_state_the_refusal_is_todays_and_no_extra_query_is_made():
    """Today's cycle (CHAT_IDEAS off) keeps no handed books: the tool works as before it."""
    unknown = uuid4()
    out, mocks = _present([_pick(unknown, "Whiteout")], {}, catalog=_CATALOG, handed=None)

    assert out == {"presented": [], "refused": [{"work_id": str(unknown), "reason": "unknown_work", "message": _PLAIN}]}
    assert [c.args[0].selected_columns[0].key for c in mocks.execute.call_args_list] == ["title"]


def test_a_known_id_is_never_swapped_for_a_handed_book():
    """An id the catalog holds is the book meant, or a title_mismatch: the title never moves it."""
    known = uuid4()
    out, mocks = _present([_pick(known, "Whiteout")], {}, catalog={**_CATALOG, known: "Strike Me Down"}, handed=_HANDED)

    assert out["presented"] == []
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(str(known), "title_mismatch")]
    mocks.record_pitch.assert_not_called()
