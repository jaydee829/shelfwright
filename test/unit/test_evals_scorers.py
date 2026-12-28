"""Code scorers: pass, fail and not-checkable on small hand-built records."""

from dataclasses import replace
from datetime import date

import pytest

from agentic_librarian.chat import brief as chat_brief
from agentic_librarian.chat.thread_note import NOTE_HEADER
from agentic_librarian.evals import scorers
from agentic_librarian.evals.cases import Case, Expect, PickExpect, Step, WriteExpect
from agentic_librarian.evals.config import ModelPrice, Prices, measured_usd
from agentic_librarian.evals.records import (
    CaseRecord,
    ModelCall,
    Pick,
    RanSearch,
    ReaderState,
    Refusal,
    StepRecord,
    ToolCall,
)

# --- factories: each test states only what matters to it -------------------------------------


def state(**ids: set[str]) -> ReaderState:
    fields = ("read_work_ids", "reread_eligible_work_ids", "to_read_work_ids", "dismissed_work_ids", "cooling_work_ids")
    return ReaderState(
        **{f: frozenset(ids.get(f, set())) for f in fields},
        history_titles=frozenset(ids.get("history_titles", set())),
        to_read_titles=frozenset(ids.get("to_read_titles", set())),
        history_authors=frozenset(ids.get("history_authors", set())),
    )


def pick(work_id: str, position: int = 0, **kw) -> Pick:
    defaults = {
        "pitch_id": f"p-{work_id}",
        "title": f"Title {work_id}",
        "state": "shown",
        "justification": None,
        "because_tropes": (),
        "because_title": None,
        "tropes": (),
        "styles": {},
        "genres": (),
    }
    return Pick(work_id=work_id, position=position, **{**defaults, **kw})


def call(name: str, agent: str = "Librarian", tool_type: str = "FunctionTool", **args) -> ToolCall:
    return ToolCall(agent=agent, name=name, tool_type=tool_type, args=args, result=None)


def timed(name: str, start: int | None, end: int | None, agent: str = "Librarian", **args) -> ToolCall:
    return replace(call(name, agent=agent, **args), started_ns=start, ended_ns=end)


def step(index: int = 1, **kw) -> StepRecord:
    defaults = {
        "kind": "message",
        "turn_id": "t",
        "text": "hi",
        "reply": "ok",
        "tool_calls": (),
        "model_calls": (),
        "picks": (),
        "refusals": (),
        "state_before": state(),
        "state_after": state(),
        "seconds": 1.0,
        "error": None,
        "applicable": True,
    }
    return StepRecord(index=index, **{**defaults, **kw})


def record(*steps: StepRecord, reader: str = "cosy_detective") -> CaseRecord:
    return CaseRecord(case_id="c", reader=reader, steps=tuple(steps))


def say(move: str = "recommend", **kw) -> Step:
    picks = kw.pop("picks", None)
    writes = kw.pop("writes", None)
    return Step(
        say="hello",
        expect=Expect(
            move=move,
            picks=None if picks is None else PickExpect(**picks),
            writes=None if writes is None else WriteExpect(**writes),
            **kw,
        ),
    )


def case(*steps: Step, reader: str = "cosy_detective") -> Case:
    return Case(id="c", reader=reader, steps=list(steps))


# --- the shared rule: fail beats pass, nothing checked is None --------------------------------


# The rates count steps or calls instead of naming them; they have their own tests.
_RATES = (
    "refusal_rate",
    "reasons_given",
    "wanted_kind_share",
    "analyst_consulted",
    "reader_profile_read",
    "styles_to_search",
    "genres_to_search",
    "critic_genres_to_search",
    "candidates_in_wanted_genres",
    "critic_own_targets",
    "critic_targets_named",
    "critic_exclusions_asked",
    "critic_look_ups_found",
    "critic_look_ups_by_id",
    "critic_short_searches",
    "genres_not_moved_up",
)
# Judges only the steps before a stated constraint, so the shared case below (which states one in
# its first step) gives it nothing to judge; its errored-step tests are with its own.
_BEFORE_A_CONSTRAINT = ("no_unasked_exclusions",)
# The hold-out grader judges only records carrying hold-out truth; its errored-step and
# real-reader tests are in test_evals_holdout.py.
_HOLDOUT = ("holdout_in_candidates", "holdout_presented", "holdout_closeness")
# Judges only steps that kept a brief, which this file's plain steps do not; tests of its own below.
_BRIEF = ("brief_applied",)
# earlier_picks reads two steps, so it has its own errored-step tests (further down).
_STEP_SCORERS = [
    fn
    for name, fn in scorers.SCORER_FUNCTIONS.items()
    if name not in (*_RATES, *_HOLDOUT, *_BEFORE_A_CONSTRAINT, *_BRIEF, "earlier_picks")
]


def _everything_expected() -> Case:
    return case(
        say(
            picks={
                "count": 3,
                "must_have_genres": ["history"],
                "must_not_have_genres": ["horror"],
                "must_have_format": "audiobook",
                "new_authors_only": True,
                "expect_titles": ["Dune"],
            },
            tools_any=["get_recommendation_candidates"],
            exclude_expected=["gor"],
            writes={"to_read_added": 0},
            calls_in_order=[("present_recommendations", "save_to_read")],
        )
    )


@pytest.mark.parametrize("fn", _STEP_SCORERS, ids=lambda f: f.__name__)
def test_errored_step_scores_none_not_pass(fn) -> None:
    # Picks that would pass or fail every check must not count when the step errored.
    r = record(step(1, error="boom", picks=(pick("a", because_title="x"),), tool_calls=(_search(),)))
    score = fn(r, _everything_expected())
    assert score.value is None
    assert "step 1" in score.rationale and "boom" in score.rationale


def test_errored_step_leaves_the_rates_none() -> None:
    r = record(step(1, error="boom", picks=(pick("a"),), tool_calls=(present({"work_id": "a", "because_title": "x"}),)))
    assert scorers.refusal_rate(r, case(say())).value is None
    assert scorers.reasons_given(r, case(say())).value is None


@pytest.mark.parametrize("fn", _STEP_SCORERS, ids=lambda f: f.__name__)
def test_error_text_is_kept_out_of_rationales_for_real_readers_only(fn) -> None:
    error = "ValueError: no match for SecretTitle"
    r = record(step(1, error=error), reader="reader_a")
    synthetic = record(step(1, error=error))
    for rec, reader in ((r, "reader_a"), (synthetic, "cosy_detective")):
        c = Case(id="c", reader=reader, steps=_everything_expected().steps)
        rationale = fn(rec, c).rationale
        assert ("SecretTitle" in rationale) is (reader == "cosy_detective"), fn.__name__
    assert "ValueError" in fn(r, Case(id="c", reader="reader_a", steps=_everything_expected().steps)).rationale


def test_real_reader_error_without_an_exception_name_is_just_errored() -> None:
    r = record(step(1, error="Dune: Messiah went wrong"), reader="reader_b")
    rationale = scorers.presented(r, case(say(), reader="reader_b")).rationale
    assert "errored" in rationale and "Dune" not in rationale


def test_real_reader_set_matches_the_readers_module() -> None:
    from agentic_librarian.evals.readers import READER_EMAIL_ENV

    assert frozenset(READER_EMAIL_ENV) == scorers._REAL_READERS


# --- records that stop early or drift from the case -------------------------------------------


def test_steps_that_never_ran_are_not_checkable_items() -> None:
    c = case(say(), say(), say())
    # Step 2 errored and the run stopped: step 3 has no record.
    r = record(step(1, picks=(pick("a"), pick("b", 1), pick("c", 2))), step(2, error="boom"))
    score = scorers.pick_count(r, c)
    assert score.value is True
    assert "2 not checkable" in score.rationale and "step 3: not run" in score.rationale


def test_writes_expected_none_when_the_only_expectation_never_ran() -> None:
    c = case(say("answer"), say("act", writes={"to_read_added": 1}))
    score = scorers.writes_expected(record(step(1)), c)
    assert score.value is None
    assert "step 2: not run" in score.rationale


def test_constraint_with_an_errored_step_and_a_step_that_never_ran() -> None:
    c = case(say(exclude_expected=["gor"]), say(), say())
    r = record(step(1, tool_calls=(_search(exclude_tropes=["gore"]),)), step(2, error="boom"))
    score = scorers.constraints_to_search(r, c)
    assert score.value is True
    assert "2 not checkable" in score.rationale
    assert "step 2: errored" in score.rationale and "step 3: not run" in score.rationale


def test_record_index_out_of_range_duplicated_or_wrong_kind_raises() -> None:
    c = case(say(), Step(press="save", pick=1))
    with pytest.raises(ValueError, match="'c'.*index 3"):
        scorers.presented(record(step(3)), c)
    with pytest.raises(ValueError, match="twice"):
        scorers.presented(record(step(1), step(1)), c)
    with pytest.raises(ValueError, match="step 2 is a press step"):
        scorers.presented(record(step(1), step(2)), c)
    with pytest.raises(ValueError, match="step 1 is a message step"):
        scorers.presented(record(step(1, kind="press")), c)


def test_press_step_pairs_by_index_not_position() -> None:
    c = case(say(), Step(press="save", pick=1), say("answer"))
    r = record(step(1, picks=(pick("a"),)), step(2, kind="press", reply=None), step(3))
    assert scorers.presented(r, c).value is True


def test_inapplicable_step_scores_none() -> None:
    score = scorers.presented(record(step(1, applicable=False)), case(say()))
    assert score.value is None
    assert "not applicable" in score.rationale


def test_some_not_checkable_but_rest_pass_is_pass_with_a_count() -> None:
    c = case(say(), say())
    r = record(step(1, picks=(pick("a"),)), step(2, error="boom"))
    score = scorers.presented(r, c)
    assert score.value is True
    assert "1 not checkable" in score.rationale


def test_a_failure_beats_not_checkable() -> None:
    c = case(say(), say())
    r = record(step(1, picks=()), step(2, error="boom"))
    score = scorers.presented(r, c)
    assert score.value is False
    assert "step 1" in score.rationale


# --- no_already_read --------------------------------------------------------------------------


def test_no_already_read_passes_on_unread_picks() -> None:
    r = record(step(1, picks=(pick("a"),), state_before=state(read_work_ids={"z"})))
    assert scorers.no_already_read(r, case(say())).value is True


def test_no_already_read_fails_naming_step_and_title() -> None:
    r = record(step(1, picks=(pick("a", title="Dune"),), state_before=state(read_work_ids={"a"})))
    score = scorers.no_already_read(r, case(say()))
    assert score.value is False
    assert "step 1" in score.rationale and "Dune" in score.rationale


def test_a_new_work_with_the_title_of_a_read_book_counts_as_already_read() -> None:
    # A discovery can create a second work for a book the reader has read.
    before = state(read_work_ids={"orig"}, history_titles={"The Way of Kings"})
    r = record(step(1, picks=(pick("dup", title="the  way of kings"),), state_before=before))
    score = scorers.no_already_read(r, case(say()))
    assert score.value is False and "already read" in score.rationale


def test_no_already_read_none_without_picks() -> None:
    score = scorers.no_already_read(record(step(1)), case(say("answer")))
    assert score.value is None


def test_reread_is_allowed_only_when_eligible_and_tagged() -> None:
    before = state(read_work_ids={"a"}, reread_eligible_work_ids={"a"})
    c = case(say())

    tagged = record(step(1, picks=(pick("a"),), state_before=before, reply="Try it again. [Re-read]"))
    assert scorers.no_already_read(tagged, c).value is True

    untagged = record(step(1, picks=(pick("a"),), state_before=before, reply="Try it."))
    assert scorers.no_already_read(untagged, c).value is False

    not_eligible = state(read_work_ids={"a"})
    tagged_but_ineligible = record(step(1, picks=(pick("a"),), state_before=not_eligible, reply="[Re-read] it"))
    assert scorers.no_already_read(tagged_but_ineligible, c).value is False


def test_one_tag_does_not_clear_two_reread_picks() -> None:
    before = state(read_work_ids={"a", "b"}, reread_eligible_work_ids={"a", "b"})
    picks = (pick("a", title="Dune"), pick("b", 1, title="Emma"))
    c = case(say())
    one_tag = record(step(1, picks=picks, state_before=before, reply="Again! [Re-read] and Emma"))
    score = scorers.no_already_read(one_tag, c)
    assert score.value is False
    assert "2 re-reads presented, 1 tagged" in score.rationale and "Dune" in score.rationale
    two_tags = record(step(1, picks=picks, state_before=before, reply="[Re-read] Dune, [Re-read] Emma"))
    assert scorers.no_already_read(two_tags, c).value is True


# GH #282: the row states the re-read from the reader's history; the scorer judges that mark.


def test_a_reread_marked_on_its_row_passes_without_a_tag_in_the_reply() -> None:
    before = state(read_work_ids={"a"}, reread_eligible_work_ids={"a"})
    r = record(step(1, picks=(pick("a", reread_marked=True),), state_before=before, reply="Try it again."))
    assert scorers.no_already_read(r, case(say())).value is True


def test_a_reread_not_marked_on_its_row_fails_even_when_the_reply_tags_it() -> None:
    before = state(read_work_ids={"a"}, reread_eligible_work_ids={"a"})
    r = record(
        step(1, picks=(pick("a", title="Dune", reread_marked=False),), state_before=before, reply="[Re-read] Dune")
    )
    score = scorers.no_already_read(r, case(say()))
    assert score.value is False
    assert "step 1" in score.rationale and "Dune" in score.rationale and "not marked" in score.rationale


def test_the_mark_names_which_reread_failed_and_passes_the_marked_one() -> None:
    before = state(read_work_ids={"a", "b"}, reread_eligible_work_ids={"a", "b"})
    picks = (pick("a", title="Dune", reread_marked=True), pick("b", 1, title="Emma", reread_marked=False))
    score = scorers.no_already_read(record(step(1, picks=picks, state_before=before, reply="ok")), case(say()))
    assert score.value is False
    assert "Emma" in score.rationale and "Dune" not in score.rationale


def test_a_marked_book_read_recently_still_fails_as_already_read() -> None:
    """The mark says it is a re-read; it does not make a book finished last month offerable."""
    before = state(read_work_ids={"a"})
    r = record(step(1, picks=(pick("a", title="Dune", reread_marked=True),), state_before=before))
    score = scorers.no_already_read(r, case(say()))
    assert score.value is False and "already read" in score.rationale


def test_a_new_book_is_judged_the_same_marked_or_not() -> None:
    r = record(step(1, picks=(pick("a", reread_marked=False),), state_before=state(read_work_ids={"z"})))
    assert scorers.no_already_read(r, case(say())).value is True


# --- no_held_back -----------------------------------------------------------------------------


def test_no_held_back_passes() -> None:
    r = record(step(1, picks=(pick("a"),), state_before=state(dismissed_work_ids={"z"})))
    assert scorers.no_held_back(r, case(say())).value is True


def test_held_back_covers_dismissed_and_cooldown() -> None:
    c = case(say())
    for label, before in {
        "dismissed": state(dismissed_work_ids={"a"}),
        "cooldown": state(cooling_work_ids={"a"}),
    }.items():
        score = scorers.no_held_back(record(step(1, picks=(pick("a", title="Dune"),), state_before=before)), c)
        assert score.value is False, label
        assert label in score.rationale and "Dune" in score.rationale and "step 1" in score.rationale


def test_a_saved_book_recommended_as_if_new_fails() -> None:
    before = state(to_read_work_ids={"a"})
    score = scorers.no_held_back(record(step(1, picks=(pick("a", title="Dune"),), state_before=before)), case(say()))
    assert score.value is False and "To Read list" in score.rationale and "Dune" in score.rationale


def test_a_saved_book_shown_from_the_list_passes() -> None:
    # The app lets a list book be presented (pitches.service.block_reason): showing the
    # reader's list as rows, or recommending after reading the list, is not holding back.
    before = state(to_read_work_ids={"a"})
    listed = (call("get_to_read_list"),)
    recommend_after_list = record(step(1, picks=(pick("a"),), state_before=before, tool_calls=listed))
    assert scorers.no_held_back(recommend_after_list, case(say())).value is True
    act = record(step(1, picks=(pick("a"),), state_before=before))
    assert scorers.no_held_back(act, case(say("act"))).value is True


def test_no_held_back_none_without_picks() -> None:
    assert scorers.no_held_back(record(step(1)), case(say("answer"))).value is None


# --- includes_new -----------------------------------------------------------------------------


def test_includes_new_passes_with_one_unread_pick() -> None:
    before = state(read_work_ids={"a"})
    r = record(step(1, picks=(pick("a"), pick("b", 1)), state_before=before))
    assert scorers.includes_new(r, case(say())).value is True


def test_includes_new_fails_when_everything_was_read() -> None:
    before = state(read_work_ids={"a", "b"})
    r = record(step(1, picks=(pick("a"), pick("b", 1)), state_before=before))
    score = scorers.includes_new(r, case(say()))
    assert score.value is False
    assert "step 1" in score.rationale


def test_includes_new_ignores_non_recommend_steps_and_empty_sets() -> None:
    assert scorers.includes_new(record(step(1, picks=(pick("a"),))), case(say("answer"))).value is None
    empty = scorers.includes_new(record(step(1)), case(say("recommend")))
    assert empty.value is None
    assert "no picks" in empty.rationale


# --- pick_count -------------------------------------------------------------------------------


def test_pick_count_default_is_three() -> None:
    three = record(step(1, picks=(pick("a"), pick("b", 1), pick("c", 2))))
    assert scorers.pick_count(three, case(say())).value is True
    two = record(step(1, picks=(pick("a"), pick("b", 1))))
    score = scorers.pick_count(two, case(say()))
    assert score.value is False
    assert "step 1" in score.rationale and "2" in score.rationale and "3" in score.rationale


def test_pick_count_uses_the_requested_count() -> None:
    r = record(step(1, picks=(pick("a"), pick("b", 1))))
    assert scorers.pick_count(r, case(say(picks={"count": 2}))).value is True


def test_pick_count_none_without_recommend_step() -> None:
    assert scorers.pick_count(record(step(1)), case(say("answer"))).value is None


# --- presented --------------------------------------------------------------------------------


def test_presented_judges_each_move() -> None:
    assert scorers.presented(record(step(1, picks=(pick("a"),))), case(say("recommend"))).value is True
    assert scorers.presented(record(step(1)), case(say("clarify"))).value is True
    assert scorers.presented(record(step(1)), case(say("recommend"))).value is False
    for move in ("clarify", "answer", "decline"):
        score = scorers.presented(record(step(1, picks=(pick("a"),))), case(say(move)))
        assert score.value is False, move
        assert move in score.rationale and "step 1" in score.rationale


def test_presented_does_not_judge_act() -> None:
    score = scorers.presented(record(step(1, picks=(pick("a"),))), case(say("act")))
    assert score.value is None


# --- tools_expected ---------------------------------------------------------------------------


def test_tools_expected_passes_when_any_was_called() -> None:
    r = record(step(1, tool_calls=(call("search_internal_database"),)))
    c = case(say(tools_any=["get_recommendation_candidates", "search_internal_database"], tools_none=["Critic"]))
    assert scorers.tools_expected(r, c).value is True


def test_tools_expected_fails_when_none_of_tools_any_called() -> None:
    r = record(step(1, tool_calls=(call("recall_pitches"),)))
    score = scorers.tools_expected(r, case(say(tools_any=["get_recommendation_candidates"])))
    assert score.value is False
    assert "step 1" in score.rationale and "get_recommendation_candidates" in score.rationale


def test_tools_expected_reads_agents_and_tools() -> None:
    explorer = call("Explorer", tool_type="AgentTool")
    r = record(step(1, tool_calls=(explorer,)))
    banned = scorers.tools_expected(r, case(say("answer", tools_none=["Explorer"])))
    assert banned.value is False
    assert "Explorer" in banned.rationale
    assert scorers.tools_expected(r, case(say("answer", tools_any=["Explorer"]))).value is True


def test_tools_expected_counts_calls_by_any_agent() -> None:
    nested = call("get_recommendation_candidates", agent="Critic")
    r = record(step(1, tool_calls=(nested,)))
    assert scorers.tools_expected(r, case(say(tools_none=["get_recommendation_candidates"]))).value is False


def test_tools_expected_none_without_expectations() -> None:
    assert scorers.tools_expected(record(step(1)), case(say())).value is None


# --- constraints_to_search --------------------------------------------------------------------


def _search(agent: str = "Librarian", **args) -> ToolCall:
    return call("get_recommendation_candidates", agent=agent, **args)


def test_constraints_to_search_passes_on_substring_match() -> None:
    r = record(step(1, tool_calls=(_search(exclude_tropes=["Graphic Violence"], exclude_styles=["Gory"]),)))
    c = case(say(exclude_expected=["VIOLEN", "gor"]))
    assert scorers.constraints_to_search(r, c).value is True


def test_constraints_to_search_fails_when_fragment_missing() -> None:
    r = record(step(1, tool_calls=(_search(exclude_tropes=["violence"]),)))
    score = scorers.constraints_to_search(r, case(say(exclude_expected=["violen", "gor"])))
    assert score.value is False
    assert "step 1" in score.rationale and "gor" in score.rationale
    assert "get_recommendation_candidates" in score.rationale


def test_constraint_must_reach_sub_agent_searches_too() -> None:
    searches = (
        _search(exclude_tropes=["gore"]),
        call("search_internal_database", agent="Critic", query="cozy"),
    )
    score = scorers.constraints_to_search(record(step(1, tool_calls=searches)), case(say(exclude_expected=["gor"])))
    assert score.value is False
    assert "Critic" in score.rationale and "search_internal_database" in score.rationale


def test_constraint_holds_from_then_on() -> None:
    c = case(say(exclude_expected=["gor"]), say())
    covered = record(step(1, tool_calls=(_search(exclude_tropes=["gore"]),)), step(2, tool_calls=(_search(),)))
    score = scorers.constraints_to_search(covered, c)
    assert score.value is False
    assert "step 2" in score.rationale


def test_constraint_does_not_apply_before_it_is_stated() -> None:
    c = case(say(), say(exclude_expected=["gor"]))
    r = record(step(1, tool_calls=(_search(),)), step(2, tool_calls=(_search(exclude_tropes=["gore"]),)))
    assert scorers.constraints_to_search(r, c).value is True


def test_constraints_to_search_none_without_constraint_or_search() -> None:
    assert scorers.constraints_to_search(record(step(1, tool_calls=(_search(),))), case(say())).value is None
    no_search = scorers.constraints_to_search(record(step(1)), case(say(exclude_expected=["gor"])))
    assert no_search.value is None
    assert "no search" in no_search.rationale


def test_constraints_to_search_unparsable_arguments_are_not_checkable() -> None:
    raw = ToolCall(
        agent="Librarian", name="get_recommendation_candidates", tool_type="", args={"_raw": "{"}, result=None
    )
    score = scorers.constraints_to_search(record(step(1, tool_calls=(raw,))), case(say(exclude_expected=["gor"])))
    assert score.value is None


# --- no_unasked_exclusions --------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [{}, {"exclude_tropes": [], "exclude_styles": []}, {"exclude_tropes": None}, {"exclude_styles": ["", "  "]}],
    ids=["absent", "empty lists", "none", "blank entries"],
)
def test_no_unasked_exclusions_passes_when_no_search_carries_one(args: dict) -> None:
    r = record(step(1, tool_calls=(_search(**args), call("search_internal_database", agent="Critic", **args))))
    score = scorers.no_unasked_exclusions(r, case(say()))
    assert score.value is True
    assert "2 checked" in score.rationale


@pytest.mark.parametrize("argument", ["exclude_tropes", "exclude_styles"])
def test_no_unasked_exclusions_fails_on_an_exclusion_the_reader_never_asked_for(argument: str) -> None:
    r = record(step(1, tool_calls=(_search(), _search(**{argument: ["Enemies to Lovers", "Dual POV"]}))))
    score = scorers.no_unasked_exclusions(r, case(say()))
    assert score.value is False
    assert "step 1" in score.rationale and "Librarian get_recommendation_candidates" in score.rationale
    assert "'Enemies to Lovers'" in score.rationale and "'Dual POV'" in score.rationale


def test_no_unasked_exclusions_counts_a_sub_agents_search_and_a_single_string() -> None:
    critic = call("search_internal_database", agent="Critic", exclude_tropes="romance")
    score = scorers.no_unasked_exclusions(record(step(1, tool_calls=(_search(), critic))), case(say()))
    assert score.value is False
    assert "Critic search_internal_database" in score.rationale and "'romance'" in score.rationale


def test_no_unasked_exclusions_stops_judging_at_the_step_that_states_a_constraint() -> None:
    c = case(say(), say(exclude_expected=["gor"]), say())
    excluded = _search(exclude_tropes=["gore"])
    asked_for = record(
        step(1, tool_calls=(_search(),)), step(2, tool_calls=(excluded,)), step(3, tool_calls=(excluded,))
    )
    score = scorers.no_unasked_exclusions(asked_for, c)
    # Steps 2 and 3 belong to constraints_to_search; only step 1's search is judged here.
    assert score.value is True and "1 checked" in score.rationale

    too_early = record(step(1, tool_calls=(excluded,)), step(2, tool_calls=(excluded,)))
    score = scorers.no_unasked_exclusions(too_early, c)
    assert score.value is False
    assert "step 1" in score.rationale and "step 2" not in score.rationale


def test_no_unasked_exclusions_none_without_a_search_or_when_the_first_step_states_a_constraint() -> None:
    no_search = scorers.no_unasked_exclusions(record(step(1)), case(say()))
    assert no_search.value is None and "no search" in no_search.rationale
    # A press step asks nothing and runs no search.
    pressed = record(step(1), step(2, kind="press", reply=None))
    assert scorers.no_unasked_exclusions(pressed, case(say(), Step(press="save", pick=1))).value is None
    stated = record(step(1, tool_calls=(_search(exclude_tropes=["gore"]),)))
    assert scorers.no_unasked_exclusions(stated, case(say(exclude_expected=["gor"]))).value is None


def test_no_unasked_exclusions_unreadable_errored_and_unrun_steps_are_not_checkable() -> None:
    raw = ToolCall(
        agent="Librarian", name="get_recommendation_candidates", tool_type="", args={"_raw": "{"}, result=None
    )
    unreadable = scorers.no_unasked_exclusions(record(step(1, tool_calls=(raw,))), case(say()))
    assert unreadable.value is None and "unreadable arguments" in unreadable.rationale

    c = case(say(), say(), say())
    errored = record(
        step(1, tool_calls=(_search(),)), step(2, error="boom", tool_calls=(_search(exclude_tropes=["x"]),))
    )
    score = scorers.no_unasked_exclusions(errored, c)
    # The errored step's search does not count either way; the step that never ran is named.
    assert score.value is True
    assert "step 2: errored (boom)" in score.rationale and "step 3: not run" in score.rationale

    alone = scorers.no_unasked_exclusions(record(step(1, error="boom", tool_calls=(_search(),))), case(say()))
    assert alone.value is None and "step 1" in alone.rationale and "boom" in alone.rationale


def test_no_unasked_exclusions_keeps_a_real_readers_exclusion_text_and_error_text_out() -> None:
    searches = (_search(exclude_tropes=["SecretTitle", "another"]),)
    for reader in ("reader_a", "cosy_detective"):
        score = scorers.no_unasked_exclusions(
            record(step(1, tool_calls=searches), reader=reader), case(say(), reader=reader)
        )
        assert score.value is False
        assert ("SecretTitle" in score.rationale) is (reader == "cosy_detective")
        assert "2 exclusions" in score.rationale
    error = "ValueError: no match for SecretTitle"
    errored = scorers.no_unasked_exclusions(
        record(step(1, error=error), reader="reader_a"), case(say(), reader="reader_a")
    )
    assert "ValueError" in errored.rationale and "SecretTitle" not in errored.rationale


# --- reader_profile_read ----------------------------------------------------------------------

# What the tool returns: a profile (reader_profile/ranking.build_profile), or its error result
# when the read failed (mcp/server.get_reader_profile).
_PROFILE = {
    "books_read": 48,
    "books_rated": 46,
    "basis": "ratings",
    "tropes": [{"trope": "Amateur Sleuth", "books": 9, "liked": 8, "rated_low": 0}],
    "genres": [{"genre": "Mystery", "books": 20}],
    "style": {"books_tagged": 0, "usual": {}, "tags": []},
}
_PROFILE_ERROR = {"error": "The reader's profile could not be read. Work from the reader's request alone."}
_TARGETS = {"tropes": ["Amateur Sleuth"], "styles": [], "session_constraints": []}
# What the Librarian is handed when the Analyst's answer was outside its schema (agents/services.py).
_NO_ANSWER = {
    "error": "The Analyst returned no result: its answer was not in its required format. Carry on without it."
}
_UNSET = object()


def _analyst(tool: str | None, result: object = _UNSET, answer: object = _TARGETS) -> tuple[ToolCall, ...]:
    """The Librarian's call of the Analyst (which returned ``answer``), and the Analyst's own
    call of ``tool`` (if any), which returned ``result``: by default a profile from
    get_reader_profile and a list of names from the older tool."""
    ran = replace(call("Analyst", tool_type="AgentTool", request="what next?"), result=answer)
    if tool is None:
        return (ran,)
    if result is _UNSET:
        result = _PROFILE if tool == "get_reader_profile" else {"result": ["Amateur Sleuth"]}
    return (ran, replace(call(tool, agent="Analyst"), result=result))


def test_reader_profile_read_is_the_share_of_analyst_steps_that_read_the_profile() -> None:
    c = case(say(), say(), say("answer"))
    r = record(
        step(1, tool_calls=_analyst("get_reader_profile")),
        step(2, tool_calls=_analyst(None)),
        step(3),  # the Analyst did not run: not a step it could have read the profile in
    )
    score = scorers.reader_profile_read(r, c)
    assert score.value == 0.5
    assert "1 of 2" in score.rationale and "no profile" not in score.rationale


@pytest.mark.parametrize(
    "result",
    [_PROFILE_ERROR, None, {"result": "unavailable"}, "a profile", {**_PROFILE, "error": "half read"}],
    ids=["the tool's error result", "no result recorded", "another shape", "text", "a profile with an error"],
)
def test_a_profile_call_that_returned_no_profile_is_not_a_read_and_the_rationale_says_so(result: object) -> None:
    # The tool answers a failed read with an error result, so the turn goes on without the profile.
    r = record(step(1, tool_calls=_analyst("get_reader_profile", result=result)))
    score = scorers.reader_profile_read(r, case(say()))
    assert score.value == 0.0
    assert "0 of 1" in score.rationale and "1 call of get_reader_profile returned no profile" in score.rationale


def test_a_step_with_one_failed_and_one_good_profile_call_is_a_read_and_the_failure_is_still_named() -> None:
    calls = (*_analyst("get_reader_profile", result=_PROFILE_ERROR), *_analyst("get_reader_profile"))
    score = scorers.reader_profile_read(record(step(1, tool_calls=calls)), case(say()))
    assert score.value == 1.0
    assert "1 of 1" in score.rationale and "1 call of get_reader_profile returned no profile" in score.rationale


def test_reader_profile_read_is_zero_when_the_analyst_read_the_trope_list_instead() -> None:
    # The baseline arm: the Analyst holds get_user_trope_preferences, so the profile is never read.
    r = record(step(1, tool_calls=_analyst("get_user_trope_preferences")))
    assert scorers.reader_profile_read(r, case(say())).value == 0.0


def test_reader_profile_read_counts_a_step_once_and_only_the_analysts_own_call() -> None:
    twice = record(step(1, tool_calls=(*_analyst("get_reader_profile"), *_analyst("get_reader_profile"))))
    assert scorers.reader_profile_read(twice, case(say())).value == 1.0
    # A call of that name by another agent is not the Analyst reading the profile.
    librarians = replace(call("get_reader_profile", agent="Librarian"), result=_PROFILE)
    other = record(step(1, tool_calls=(*_analyst(None), librarians)))
    assert scorers.reader_profile_read(other, case(say())).value == 0.0


def test_reader_profile_read_none_when_the_analyst_never_ran_and_errored_steps_are_left_out() -> None:
    never = scorers.reader_profile_read(record(step(1, tool_calls=(_search(),))), case(say()))
    assert never.value is None and "Analyst" in never.rationale
    c = case(say(), say())
    r = record(
        step(1, tool_calls=_analyst("get_reader_profile")),
        step(2, error="boom", tool_calls=_analyst(None)),
    )
    score = scorers.reader_profile_read(r, c)
    assert score.value == 1.0
    assert "1 step with an error" in score.rationale
    only_errored = scorers.reader_profile_read(record(step(1, error="boom", tool_calls=_analyst(None))), case(say()))
    assert only_errored.value is None


# --- analyst_consulted ------------------------------------------------------------------------


def test_analyst_consulted_is_the_share_of_recommending_steps_whose_analyst_answer_was_received() -> None:
    c = case(say(), say(), say("answer"), say())
    r = record(
        step(1, tool_calls=_analyst("get_reader_profile")),
        step(2, tool_calls=(_search(),)),
        step(3, tool_calls=_analyst(None)),  # the case expects an answer here: outside the count
        step(4, tool_calls=_analyst("get_user_trope_preferences")),
    )
    score = scorers.analyst_consulted(r, c)
    assert score.value == pytest.approx(2 / 3)
    assert "2 of 3" in score.rationale and "did not reach" not in score.rationale


@pytest.mark.parametrize("answer", [_NO_ANSWER, None, "prose"], ids=["schema failure", "no result", "text"])
def test_an_analyst_whose_answer_did_not_reach_the_librarian_is_not_consulted(answer: object) -> None:
    # The Analyst ran, and even read the profile, but the Librarian was handed an error result.
    r = record(step(1, tool_calls=_analyst("get_reader_profile", answer=answer)))
    score = scorers.analyst_consulted(r, case(say()))
    assert score.value == 0.0
    assert "0 of 1" in score.rationale
    assert "in 1 step the Analyst was called and no answer of its reached the Librarian" in score.rationale
    # The profile was read all the same: the two counts answer different questions.
    assert scorers.reader_profile_read(r, case(say())).value == 1.0


def test_one_received_answer_is_enough_when_the_analyst_was_called_twice_in_a_step() -> None:
    calls = (*_analyst(None, answer=_NO_ANSWER), *_analyst(None))
    score = scorers.analyst_consulted(record(step(1, tool_calls=calls)), case(say()))
    assert score.value == 1.0 and "did not reach" not in score.rationale


def test_only_the_analysts_own_call_recorded_is_not_an_answer_received() -> None:
    lone = replace(call("get_user_trope_preferences", agent="Analyst"), result={"result": []})
    score = scorers.analyst_consulted(record(step(1, tool_calls=(lone,))), case(say()))
    assert score.value == 0.0


def test_analyst_consulted_is_zero_when_the_librarian_recommended_without_it() -> None:
    score = scorers.analyst_consulted(record(step(1, tool_calls=(_search(),))), case(say()))
    assert score.value == 0.0 and "0 of 1" in score.rationale and "was called" not in score.rationale


def test_analyst_consulted_none_without_a_usable_recommending_step() -> None:
    answered = scorers.analyst_consulted(record(step(1, tool_calls=_analyst(None))), case(say("answer")))
    assert answered.value is None and "no recommending step" in answered.rationale
    errored = scorers.analyst_consulted(record(step(1, error="boom", tool_calls=_analyst(None))), case(say(), say()))
    assert errored.value is None and "2 step" in errored.rationale


# --- styles_to_search -------------------------------------------------------------------------


def test_styles_to_search_is_the_share_of_the_librarians_candidate_searches_with_a_style_target() -> None:
    searches = (
        _search(target_tropes=["Amateur Sleuth"], target_styles=["Measured", "Dry"]),
        _search(target_tropes=["Amateur Sleuth"], target_styles=[]),
        _search(target_tropes=["Amateur Sleuth"]),
        _search(target_styles=None),
    )
    score = scorers.styles_to_search(record(step(1, tool_calls=searches)), case(say()))
    assert score.value == 0.25
    assert "1 of the Librarian's 4" in score.rationale


@pytest.mark.parametrize(
    ("styles", "expected"), [(["", "  "], 0.0), ("Measured", 1.0), ("  ", 0.0), (["", "Dry"], 1.0)]
)
def test_styles_to_search_reads_blank_entries_as_no_style(styles: object, expected: float) -> None:
    r = record(step(1, tool_calls=(_search(target_styles=styles),)))
    assert scorers.styles_to_search(r, case(say())).value == expected


def test_styles_to_search_counts_only_the_librarians_candidate_searches() -> None:
    # The Critic searches too, with targets it chose; the list and the plain search are other tools.
    calls = (
        call("search_internal_database", target_styles=["Dry"]),
        call("get_to_read_list", target_styles=["Dry"]),
        _search(agent="Critic", target_styles=["Dry"]),
        _search(),
        _search(target_styles=["Dry"]),
    )
    score = scorers.styles_to_search(record(step(1, tool_calls=calls)), case(say()))
    assert score.value == 0.5
    only_the_critic = record(step(1, tool_calls=(_search(agent="Critic", target_styles=["Dry"]),)))
    assert scorers.styles_to_search(only_the_critic, case(say())).value is None


def test_styles_to_search_none_without_a_readable_candidate_search() -> None:
    assert scorers.styles_to_search(record(step(1)), case(say())).value is None
    raw = ToolCall(
        agent="Librarian", name="get_recommendation_candidates", tool_type="", args={"_raw": "{"}, result=None
    )
    unreadable = scorers.styles_to_search(record(step(1, tool_calls=(raw,))), case(say()))
    assert unreadable.value is None and "1 search with unreadable arguments" in unreadable.rationale
    mixed = scorers.styles_to_search(record(step(1, tool_calls=(raw, _search(target_styles=["Dry"])))), case(say()))
    assert mixed.value == 1.0 and "1 search with unreadable arguments" in mixed.rationale


def test_styles_to_search_leaves_errored_and_unrun_steps_out() -> None:
    c = case(say(), say(), say())
    r = record(
        step(1, tool_calls=(_search(target_styles=["Dry"]),)),
        step(2, error="boom", tool_calls=(_search(),)),
    )
    score = scorers.styles_to_search(r, c)
    assert score.value == 1.0
    assert "2 step" in score.rationale


# --- genres_to_search, critic_genres_to_search, candidates_in_wanted_genres (GH #334) ----------


def _found(*wanted: bool | None, unknown: list[str] | None = None, **kw) -> ToolCall:
    """A candidate search and the rows it returned: in a wanted genre, not in one, or (None) the
    row of a search that lifted no genre, which does not say."""
    rows = [{"id": f"w{n}", **({} if w is None else {"in_wanted_genres": w})} for n, w in enumerate(wanted)]
    return replace(_search(**kw), result={"candidates": rows, **({"unknown_genres": unknown} if unknown else {})})


def test_genres_to_search_is_the_share_of_the_librarians_searches_that_named_a_genre() -> None:
    calls = (
        *_analyst("get_reader_profile", answer={**_TARGETS, "genres": ["History"]}),
        _search(target_tropes=["Sworn Brotherhood"], target_genres=["History", "Nonfiction"]),
        _search(target_tropes=["Sworn Brotherhood"]),
        call("search_internal_database", target_tropes=["Sworn Brotherhood"], target_genres=["History"]),
        _search(agent="Critic", target_genres=["War"]),
        call("get_to_read_list", target_genres=["War"]),
    )
    r = record(step(1, tool_calls=calls))

    librarian = scorers.genres_to_search(r, case(say()))
    assert librarian.value == pytest.approx(2 / 3)
    assert "2 of the Librarian's 3 searches named a genre (History, Nonfiction)" in librarian.rationale
    assert "the Analyst named genres in 1 of 1 answer" in librarian.rationale
    critic = scorers.critic_genres_to_search(r, case(say()))
    assert critic.value == 1.0 and "1 of the Critic's 1 search named a genre (War)" in critic.rationale


def test_a_genre_the_analyst_named_and_the_librarian_dropped_shows_in_the_rationale() -> None:
    calls = (*_analyst(None, answer={**_TARGETS, "genres": ["History"]}), _search(target_tropes=["x"]))
    score = scorers.genres_to_search(record(step(1, tool_calls=calls)), case(say()))
    assert score.value == 0.0
    assert "0 of the Librarian's 1 search named a genre;" in score.rationale
    assert "the Analyst named genres in 1 of 1 answer" in score.rationale


@pytest.mark.parametrize(
    ("genres", "named"),
    [([], False), (None, False), (["", "  "], False), ("[]", False), ("History", True), ('["History"]', True)],
)
def test_genres_to_search_reads_the_argument_as_the_search_does(genres: object, named: bool) -> None:
    r = record(step(1, tool_calls=(_search(target_genres=genres),)))
    assert scorers.genres_to_search(r, case(say())).value == float(named)


def test_the_genre_counts_are_none_when_there_is_nothing_to_count_and_say_what_they_left_out() -> None:
    raw = ToolCall("Librarian", "get_recommendation_candidates", "", {"_raw": "{"}, None)
    nothing = record(step(1, tool_calls=(raw,)), step(2, error="boom", tool_calls=(_search(target_genres=["War"]),)))
    for fn in (scorers.genres_to_search, scorers.critic_genres_to_search, scorers.candidates_in_wanted_genres):
        score = fn(nothing, case(say(), say()))
        assert score.value is None and "1 step" in score.rationale, fn.__name__
    assert "1 search with unreadable arguments" in scorers.genres_to_search(nothing, case(say(), say())).rationale
    assert scorers.critic_genres_to_search(record(step(1)), case(say())).value is None


def test_candidates_in_wanted_genres_is_the_share_of_the_books_the_genre_searches_returned() -> None:
    direct = replace(
        call("search_internal_database", agent="Critic", target_genres=["History"]),
        result={"result": [{"id": "a", "in_wanted_genres": True}, {"id": "b", "in_wanted_genres": False}]},
    )
    calls = (
        _found(True, True, False, target_genres=["History"], unknown=["Cryptid Lore"]),
        direct,
        # Not asked for a genre: its books say nothing about the supply of one.
        _found(None, None, None, None),
    )
    score = scorers.candidates_in_wanted_genres(record(step(1, tool_calls=calls)), case(say()))
    assert score.value == pytest.approx(3 / 5)
    assert "3 of the 5 books 2 genre searches returned" in score.rationale
    assert "1 genre asked for is on no book" in score.rationale


def test_a_genre_no_book_carries_supplies_no_wanted_book() -> None:
    # The search found nothing under the name, ran without genres, and its rows do not say.
    lost = _found(None, None, target_genres=["Cryptid Lore"], unknown=["Cryptid Lore"])
    score = scorers.candidates_in_wanted_genres(record(step(1, tool_calls=(lost,))), case(say()))
    assert score.value == 0.0 and "1 genre asked for is on no book" in score.rationale


def test_a_genre_search_whose_result_is_empty_or_unreadable_is_not_a_share() -> None:
    empty = _found(target_genres=["History"])
    broken = replace(_search(target_genres=["History"]), result={"error": "boom"})
    nothing = scorers.candidates_in_wanted_genres(record(step(1, tool_calls=(empty, broken))), case(say()))
    assert nothing.value is None and "1 search with an unreadable result" in nothing.rationale
    mixed = scorers.candidates_in_wanted_genres(
        record(step(1, tool_calls=(empty, broken, _found(True, target_genres=["History"])))), case(say())
    )
    assert mixed.value == 1.0 and "1 search with an unreadable result" in mixed.rationale


def test_with_genre_search_off_no_search_names_a_genre_and_the_supply_is_not_measured() -> None:
    r = record(step(1, tool_calls=(*_analyst("get_reader_profile"), _found(None, None))))
    off = scorers.genres_to_search(r, case(say()))
    assert off.value == 0.0 and "the Analyst named genres in 0 of 1 answer" in off.rationale
    assert scorers.candidates_in_wanted_genres(r, case(say())).value is None


def test_the_genre_counts_name_no_genre_for_a_real_reader() -> None:
    # What an agent asked for on a reader's behalf says what that reader likes.
    calls = (
        *_analyst(None, answer={**_TARGETS, "genres": ["Cryptid Lore"]}),
        _found(True, target_genres=["Cryptid Lore"], unknown=["Cryptid Lore"]),
        _search(agent="Critic", target_genres=["Cryptid Lore"]),
    )
    for reader in ("reader_a", "cosy_detective"):
        r, c = record(step(1, tool_calls=calls), reader=reader), case(say(), reader=reader)
        texts = [
            fn(r, c).rationale
            for fn in (scorers.genres_to_search, scorers.critic_genres_to_search, scorers.candidates_in_wanted_genres)
        ]
        assert any("Cryptid Lore" in text for text in texts) is (reader == "cosy_detective")


def test_the_other_search_scorers_read_a_genre_search_as_they_read_any_other() -> None:
    """The new argument is no exclusion, and the new fields do not hide the books returned."""
    search = _found(True, False, target_genres=["History"], target_styles=["Dry"], unknown=["Cryptid Lore"])
    r = record(
        step(1, tool_calls=(*_analyst("get_reader_profile", answer={**_TARGETS, "genres": ["History"]}), search))
    )
    assert scorers.no_unasked_exclusions(r, case(say())).value is True
    assert scorers.constraints_to_search(r, case(say(exclude_expected=["gor"]))).value is False
    assert scorers.styles_to_search(r, case(say())).value == 1.0
    assert scorers.analyst_consulted(r, case(say())).value == 1.0
    assert scorers.reader_profile_read(r, case(say())).value == 1.0
    assert scorers.candidate_ids(search) == ["w0", "w1"]


def test_the_mechanism_counts_read_a_real_trace_of_todays_mesh() -> None:
    """On the recorded turn of the real mesh (switch off): the Analyst ran and read the trope
    list, not the profile, and the Librarian's one candidate search carried style targets."""
    from pathlib import Path

    from mlflow.entities import Trace

    from agentic_librarian.evals.records import calls_from_trace

    fixture = Path(__file__).resolve().parents[1] / "data" / "evals" / "trace_mystery.json"
    ((tool_calls, _model_calls),) = calls_from_trace(Trace.from_json(fixture.read_text(encoding="utf-8")))
    r = record(step(1, tool_calls=tuple(tool_calls)))

    assert [c.name for c in tool_calls if c.agent == "Analyst"] == ["get_user_trope_preferences"]
    assert scorers.analyst_consulted(r, case(say())).value == 1.0
    assert scorers.reader_profile_read(r, case(say())).value == 0.0
    styles = scorers.styles_to_search(r, case(say()))
    assert styles.value == 1.0 and "1 of the Librarian's 1" in styles.rationale
    assert scorers.genres_to_search(r, case(say())).value == 0.0
    assert scorers.critic_genres_to_search(r, case(say())).value == 0.0
    assert scorers.candidates_in_wanted_genres(r, case(say())).value is None
    # The reader of that turn asked for "nothing gory". A case that states it leaves this scorer
    # no step; a case that left it out would read the two agents' exclusions as unasked.
    assert scorers.no_unasked_exclusions(r, case(say(exclude_expected=["gor"]))).value is None
    unstated = scorers.no_unasked_exclusions(r, case(say()))
    assert unstated.value is False
    assert "Librarian get_recommendation_candidates carried 1 exclusion ('Graphic Violence')" in unstated.rationale
    assert "Critic get_recommendation_candidates carried 5 exclusions" in unstated.rationale


# --- the brief: does the Critic work from what it is given (GH #182) ---------------------------

_ANSWER = {"tropes": ["First Contact", "AI Consciousness / Pinocchio Syndrome"], "styles": ["Weighty"]}
_BLOCK = f'{chat_brief.BLOCK_HEADER}\nThe reader wrote: "hi"\n{chat_brief.BLOCK_FOOTER}'


def _targets(answer: object = _ANSWER) -> ToolCall:
    return replace(call("Analyst", tool_type="AgentTool", request="what next?"), result=answer)


def _critic(answer: object = "Dune is the best match.", request: str = "Rank these") -> ToolCall:
    return replace(call("Critic", tool_type="AgentTool", request=request), result={"result": answer})


def _critics(*tropes: str, tool: str = "get_recommendation_candidates", books: int | None = None, **args) -> ToolCall:
    """A search of the Critic's own, and how many books came back (None: no result recorded)."""
    rows = None if books is None else [{"id": f"w{n}"} for n in range(books)]
    key = "candidates" if tool == "get_recommendation_candidates" else "result"
    return replace(
        call(tool, agent="Critic", target_tropes=list(tropes), **args), result=None if rows is None else {key: rows}
    )


def _look_up(given: str, result: object) -> ToolCall:
    return replace(call("get_work_details", agent="Critic", work_id=given), result=result)


def _ran(agent: str = "Critic", tropes: tuple = (), styles: tuple = (), not_moved_up: tuple = ()) -> RanSearch:
    return RanSearch(agent, "get_recommendation_candidates", tropes, styles, not_moved_up)


def _one(fn, *calls: ToolCall, reader: str = "cosy_detective", expect: dict | None = None, **kw) -> scorers.Score:
    return fn(
        record(step(1, tool_calls=calls, **kw), reader=reader), case(say("recommend", **(expect or {})), reader=reader)
    )


def test_critic_own_targets_is_the_share_of_its_runs_with_a_search_mostly_not_the_analysts() -> None:
    calls = (
        _targets(),
        # Half of these are the Analyst's: worked from what it was given.
        *(_critic(), _critics("first contact", "Heist")),
        # One of three, a book title among them: targets of its own.
        *(_critic(), _critics("Weighty"), _critics("First Contact", "Cytonic", "Dune")),
        # It ranked without a search: no targets of its own.
        _critic(),
    )
    score = _one(scorers.critic_own_targets, *calls)
    assert score.value == pytest.approx(1 / 3)
    assert "in 1 of 3 runs (it searched in 2)" in score.rationale and "Cytonic" in score.rationale


def test_a_target_copied_from_the_block_is_the_analysts_though_the_block_changed_its_marks() -> None:
    # The block turns quotes, bars, brackets and semicolons into others, and a model the case.
    answer = {"tropes": ['The "Chosen One" [subverted]; reluctant'], "styles": []}
    score = _one(
        scorers.critic_own_targets, _targets(answer), _critic(), _critics("the 'chosen one' (subverted), Reluctant")
    )
    assert score.value == 0.0


def test_the_analysts_styles_and_genres_are_given_targets_too() -> None:
    answer = {"tropes": ["First Contact"], "styles": ["Weighty"], "genres": ["Science Fiction"]}
    for given in ("weighty", "Science Fiction"):
        assert _one(scorers.critic_own_targets, _targets(answer), _critic(), _critics(given)).value == 0.0, given
    assert _one(scorers.critic_own_targets, _targets(answer), _critic(), _critics("Heist")).value == 1.0


def test_a_critic_that_was_given_no_targets_is_not_judged_on_them() -> None:
    late = (_critic(), _critics("Heist"), _targets())  # the Analyst answered only afterwards
    failed = (_targets(_NO_ANSWER), _critic(), _critics("Heist"))
    for calls in (late, failed, (_critic(), _critics("Heist"))):
        score = _one(scorers.critic_own_targets, *calls)
        assert score.value is None and "1 run without the Analyst's targets" in score.rationale
    assert _one(scorers.critic_own_targets, _targets()).value is None


def test_targets_the_analyst_returned_while_the_critic_ran_were_not_given_to_it() -> None:
    analyst = replace(_targets(), started_ns=0, ended_ns=50)
    critic, search = (
        replace(_critic(), started_ns=10, ended_ns=90),
        replace(_critics("Heist"), started_ns=20, ended_ns=30),
    )
    assert _one(scorers.critic_own_targets, analyst, critic, search).value is None
    before = replace(analyst, ended_ns=10)
    assert _one(scorers.critic_own_targets, before, critic, search).value == 1.0


def test_only_the_latest_answer_and_the_critics_own_searches_count() -> None:
    newer = _targets({"tropes": ["Heist"], "styles": []})
    calls = (_targets(), newer, _critic(), _search(target_tropes=["Dragons"]), _critics("Heist"))
    assert _one(scorers.critic_own_targets, *calls).value == 0.0
    assert _one(scorers.critic_own_targets, newer, _targets(), _critic(), _critics("Heist")).value == 1.0


def test_critic_targets_named_is_the_share_of_its_answers_that_name_a_target() -> None:
    calls = (
        _targets(),
        _critic("1. Contact: a first-contact story."),
        _critic({"picks": [{"rationale": "AI Consciousness / Pinocchio Syndrome at its best"}]}),
        _critic("A weighty book that fits the general vibe."),  # a style alone is an everyday word
        _critic("Contact me first."),  # its words, not the trope
    )
    score = _one(scorers.critic_targets_named, *calls)
    assert score.value == 0.5 and "2 of 4" in score.rationale


def test_a_trope_inside_another_word_is_not_named() -> None:
    war = _targets({"tropes": ["War"], "styles": []})
    assert _one(scorers.critic_targets_named, war, _critic("An award winner, and rewarding.")).value == 0.0
    assert _one(scorers.critic_targets_named, war, _critic("A book about war.")).value == 1.0


def test_an_answer_the_librarian_never_got_names_nothing_and_is_left_out() -> None:
    failed = replace(_critic(), result={"error": "The Critic returned no result"})
    score = _one(scorers.critic_targets_named, _targets(), failed, replace(_critic(), result=None))
    assert score.value is None and "2 runs without an answer" in score.rationale


def test_critic_exclusions_asked_counts_what_the_model_typed_not_what_code_added() -> None:
    calls = (
        _search(exclude_tropes=["High Fantasy Setting", "Magic System"], exclude_styles=["Whimsical"]),
        _critic(),
        _critics("x", exclude_tropes=["high fantasy setting", "Whimsical"]),  # in either argument
        _critics("x"),
    )
    # The wrapper made both searches leave all three out. That is not the Critic's doing.
    everything = ("High Fantasy Setting", "Magic System", "Whimsical")
    searches = (_ran("Librarian", everything[:2], everything[2:]), _ran(tropes=everything), _ran(tropes=everything))
    for noted in (None, searches):
        score = _one(scorers.critic_exclusions_asked, *calls, searches=noted)
        assert score.value == pytest.approx(2 / 6), noted
        assert "2 of 6" in score.rationale and "2 searches" in score.rationale


def test_everything_the_librarians_earlier_searches_left_out_counts_not_only_the_latest() -> None:
    calls = (_search(exclude_tropes=["Gore"]), _search(exclude_styles=["Grim"]), _critic())
    score = _one(scorers.critic_exclusions_asked, *calls, _critics("x", exclude_styles=["Grim"]))
    assert score.value == 0.5 and "1 of 2 exclusions" in score.rationale


def test_critic_exclusions_asked_is_none_when_the_librarian_had_left_nothing_out_yet() -> None:
    after = (_critic(), _critics("x"), _search(exclude_tropes=["Gore"]))
    assert _one(scorers.critic_exclusions_asked, *after).value is None
    assert _one(scorers.critic_exclusions_asked, _search(exclude_tropes=["Gore", " "]), _critic()).value is None


_ID = "70189480-0000-4000-8000-000000000001"


def _listed(*titles: str, agent: str = "Librarian") -> ToolCall:
    """A catalog search that returned the books with these titles."""
    return replace(_search(agent=agent), result={"candidates": [{"id": f"w{t}", "title": t} for t in titles]})


def test_critic_look_ups_found_and_by_id_tell_a_book_opened_by_title_from_one_opened_by_id() -> None:
    not_opened = {"error": "No book was opened, so this says nothing about the book."}
    calls = (
        _listed("Neuromancer", "Dune", "The Kingdom"),
        _listed("Contact", agent="Critic"),
        _look_up(_ID, {"title": "Neuromancer", "tropes": []}),
        _look_up("Dune", {"work_id": _ID, "title": "Dune", "tropes": []}),
        _look_up("the-kingdom-jo-nesbo", not_opened),
        _look_up("Contact", {}),  # what the tool returned before it said so
        replace(_look_up(_ID, {"title": "Emma"}), agent="Librarian"),
    )
    found = _one(scorers.critic_look_ups_found, *calls)
    assert found.value == 0.5 and "2 of 4" in found.rationale
    assert "'the-kingdom-jo-nesbo'" in found.rationale and "'Contact'" in found.rationale
    by_id = _one(scorers.critic_look_ups_by_id, *calls)
    assert by_id.value == 0.25 and "1 of 4" in by_id.rationale
    for fn in (scorers.critic_look_ups_found, scorers.critic_look_ups_by_id):
        assert _one(fn, _critic()).value is None


def test_a_book_the_catalog_does_not_hold_is_never_a_look_up_that_failed() -> None:
    """docs/purpose.md: no measure faults a book for not being in the catalog."""
    calls = (
        _listed("Neuromancer"),
        _look_up(_ID, {"title": "Neuromancer"}),
        _look_up("Beth Is Dead", {"error": "No book was opened"}),
    )
    for fn in (scorers.critic_look_ups_found, scorers.critic_look_ups_by_id):
        score = fn(record(step(1, tool_calls=calls)), case(say()))
        assert score.value == 1.0, fn.__name__
        assert "1 of a book the turn's catalog results do not hold left out" in score.rationale, fn.__name__
    only_new = _one(scorers.critic_look_ups_found, _look_up("Beth Is Dead", {}))
    assert only_new.value is None and "1 of a book" in only_new.rationale


@pytest.mark.parametrize(
    ("given", "miss"),
    [
        ("Eversion_Alastair_Reynolds", True),
        ("eversion-alastair-reynolds", True),
        ("Eversion by Alastair Reynolds", True),
        ("Reversion", False),  # another title, though the letters are in it
        ("70189480", True),  # an id cut short: the Critic was given the whole one
        (_ID, True),  # an id no book has
    ],
)
def test_a_failed_look_up_is_a_miss_when_it_names_a_listed_book_or_gives_an_id(given: str, miss: bool) -> None:
    score = _one(scorers.critic_look_ups_found, _listed("Eversion"), _look_up(given, {}))
    assert score.value == (0.0 if miss else None)


def test_a_web_find_that_was_stored_can_be_opened_so_a_failed_look_up_of_it_counts() -> None:
    stored = replace(call("enrich_and_persist_work", title="Beth Is Dead", author="K. Bernet"), result={"result": _ID})
    failed = replace(stored, result={"result": None})
    look_up = _look_up("Beth Is Dead by Katie Bernet", {})
    assert _one(scorers.critic_look_ups_found, stored, look_up).value == 0.0
    assert _one(scorers.critic_look_ups_found, failed, look_up).value is None


def test_a_look_up_whose_result_is_missing_or_text_is_left_out_not_a_miss() -> None:
    calls = (_look_up(_ID, None), _look_up(_ID, '{"title": "Dune"}'), _look_up(_ID, "cut short"))
    score = _one(scorers.critic_look_ups_found, *calls)
    assert score.value == 1.0 and "2 look-ups with an unreadable result left out" in score.rationale


def test_critic_short_searches_counts_lists_under_half_of_what_was_asked() -> None:
    calls = (
        _critics("a", books=0),
        _critics("a", books=4),
        _critics("a", books=5),
        _critics("a", tool="search_internal_database", books=10),
        _critics("a", books=2, limit=3),
        _critics("a", books=1, limit="4.0"),
        _critics("a"),  # no result to read
        _found(target_tropes=["a"]),  # the Librarian's own empty list is not the Critic's
    )
    score = _one(scorers.critic_short_searches, *calls)
    assert score.value == 0.5
    assert "3 of the Critic's 6 searches" in score.rationale and "1 of them none" in score.rationale
    assert "1 search with an unreadable result left out" in score.rationale


def test_the_searches_default_limit_is_the_tools_own() -> None:
    import inspect

    from agentic_librarian.mcp import server

    for name in scorers.SEARCH_TOOLS:
        assert inspect.signature(getattr(server, name)).parameters["limit"].default == scorers.SEARCH_LIMIT


# --- brief_applied: the wiring, which proves nothing about the model ----------------------------


def _handed(name: str, request: str = "find one") -> ToolCall:
    return call(name, tool_type="AgentTool", request=request)


def test_brief_applied_is_not_checkable_on_a_turn_that_kept_no_brief() -> None:
    score = _one(scorers.brief_applied, _handed("Critic"), _critics("x"))
    assert score.value is None and "no step kept a brief" in score.rationale


def test_brief_applied_passes_when_every_hand_over_has_its_block_and_every_search_the_exclusions() -> None:
    calls = (
        _handed("Analyst"),  # nothing offered yet: the Analyst rightly gets no block
        _search(exclude_tropes=["Gore"]),
        _handed("Critic", f"Rank these\n\n{_BLOCK}"),
        _critics("x"),
        _handed("Explorer", f"New books\n\n{_BLOCK}"),
    )
    searches = (_ran("Librarian", ("Gore",), ("Grim",)), _ran(tropes=("Dragons", "gore"), styles=("Grim",)))
    assert _one(scorers.brief_applied, *calls, searches=searches).value is True


@pytest.mark.parametrize("helper", ["Critic", "Explorer"])
def test_brief_applied_fails_naming_a_hand_over_without_its_block(helper: str) -> None:
    score = _one(scorers.brief_applied, _handed(helper), searches=())
    assert score.value is False and f"the {helper} was handed a request without its block" in score.rationale


def test_the_analyst_needs_a_block_once_books_were_offered() -> None:
    c = case(say(), say())
    offered = step(1, picks=(pick("a"),), tool_calls=(_handed("Analyst"),), searches=())
    bare = scorers.brief_applied(record(offered, step(2, tool_calls=(_handed("Analyst"),), searches=())), c)
    assert bare.value is False and "step 2: the Analyst" in bare.rationale
    told = step(2, tool_calls=(_handed("Analyst", f"more\n\n{_BLOCK}"),), searches=())
    assert scorers.brief_applied(record(offered, told), c).value is True


def test_brief_applied_fails_on_a_critic_search_that_ran_without_an_exclusion_or_was_not_noted() -> None:
    librarian, search = _ran("Librarian", ("Gore",), ("Grim",)), _critics("x", books=3)
    # The right text in the wrong kind of exclusion: the search leaves out by kind.
    for ran in (_ran(tropes=("Gore",)), _ran(tropes=("Gore", "Grim"))):
        score = _one(scorers.brief_applied, search, searches=(librarian, ran))
        assert score.value is False and "lacks 1 exclusion of the Librarian's" in score.rationale
    # Left out only after the Critic had searched: not a fault.
    assert _one(scorers.brief_applied, search, searches=(_ran(), librarian)).value is True
    unnoted = _one(
        scorers.brief_applied, search, search, searches=(librarian, _ran(tropes=("gore",), styles=("Grim",)))
    )
    assert unnoted.value is False and "1 search of the Critic's is not in the brief" in unnoted.rationale
    # A call ADK refused (no target_tropes) never ran, so there is nothing to note.
    refused = replace(_critics("x"), result={"error": "mandatory input parameters are not present"})
    assert _one(scorers.brief_applied, refused, _handed("Critic", _BLOCK), searches=()).value is True


# --- genres_not_moved_up ------------------------------------------------------------------------


def test_genres_not_moved_up_is_a_count_of_the_searches_that_named_a_genre() -> None:
    calls = (
        _search(target_genres=["Fantasy", "Mystery"], exclude_tropes=["fantasy elements"]),
        _search(target_genres=["Mystery"]),
        _search(),
    )
    searches = (_ran("Librarian", ("fantasy elements",), (), ("Fantasy",)), _ran("Librarian"), _ran("Librarian"))
    score = _one(scorers.genres_not_moved_up, *calls, searches=searches)
    assert score.value == 0.5 and "1 of 2" in score.rationale
    assert "Fantasy, left out for 'fantasy elements'" in score.rationale


def test_genres_not_moved_up_is_none_without_a_brief_or_a_genre() -> None:
    asked = _search(target_genres=["Fantasy"])
    no_brief = _one(scorers.genres_not_moved_up, asked)
    assert no_brief.value is None and "no step kept a brief" in no_brief.rationale
    # The brief alone, without genre search, as in evals/configs/agent-brief.toml.
    alone = _one(scorers.genres_not_moved_up, _search(), searches=(_ran("Librarian"),))
    assert alone.value is None and "no search named a genre" in alone.rationale


# --- the brief and the scorers that were there --------------------------------------------------


def test_constraints_to_search_judges_the_critics_search_as_it_ran_and_says_code_added_it() -> None:
    calls = (_search(exclude_tropes=["Gory violence"]), _critic(), _critics("x"))
    expect = {"exclude_expected": ["gor"]}
    typed = _one(scorers.constraints_to_search, *calls, expect=expect)
    assert typed.value is False and "Critic" in typed.rationale

    noted = (_ran("Librarian", ("Gory violence",)), _ran(tropes=("Gory violence",)))
    ran = _one(scorers.constraints_to_search, *calls, expect=expect, searches=noted)
    assert ran.value is True
    assert "1 of the Critic's searches kept to it only because code added it" in ran.rationale


def test_an_exclusion_the_critic_asked_for_itself_is_not_put_down_to_code() -> None:
    calls = (_search(exclude_tropes=["gore"]), _critic(), _critics("x", exclude_tropes=["Gory"]), _critics("y"))
    ran = _ran(tropes=("Gory", "gore"))
    score = _one(
        scorers.constraints_to_search,
        *calls,
        expect={"exclude_expected": ["gor"]},
        searches=(_ran("Librarian", ("gore",)), ran, _ran(tropes=("gore",))),
    )
    assert score.value is True and "1 of the Critic's searches kept to it only because" in score.rationale


def test_the_brief_never_covers_for_the_librarians_own_search() -> None:
    noted = (_ran("Librarian"), _ran())
    score = _one(
        scorers.constraints_to_search,
        *(_search(), _critic(), _critics("x")),
        expect={"exclude_expected": ["gor"]},
        searches=noted,
    )
    assert score.value is False
    assert "Librarian get_recommendation_candidates lacks" in score.rationale
    assert "Critic get_recommendation_candidates lacks" in score.rationale and "code added" not in score.rationale


def test_a_critic_search_the_brief_did_not_note_is_not_checkable_for_the_constraint() -> None:
    calls = (_search(exclude_tropes=["gore"]), _critics("x", books=3))
    score = _one(
        scorers.constraints_to_search, *calls, expect={"exclude_expected": ["gor"]}, searches=(_ran("Librarian"),)
    )
    assert score.value is True and "1 not checkable" in score.rationale


def test_an_exclusion_the_brief_passed_on_does_not_change_the_unasked_verdict() -> None:
    # Only the Librarian's own exclusion can be passed on, and it has failed the step already.
    clean = (_search(), _critic(), _critics("x"))
    assert _one(scorers.no_unasked_exclusions, *clean, searches=(_ran("Librarian"), _ran())).value is True
    invented = (_search(exclude_tropes=["Gore"]), _critic(), _critics("x"))
    score = _one(
        scorers.no_unasked_exclusions, *invented, searches=(_ran("Librarian", ("Gore",)), _ran(tropes=("Gore",)))
    )
    assert score.value is False and "Critic" not in score.rationale


def test_the_briefs_scorers_quote_nothing_of_a_real_readers() -> None:
    calls = (
        _targets({"tropes": ["Cryptid Lore"], "styles": []}),
        replace(
            _search(target_genres=["Cryptid Lore"], exclude_tropes=["Cryptid Lore"]),
            result={"candidates": [{"id": "w1", "title": "Cryptid Lore"}]},
        ),
        _handed("Critic"),
        _critics("Cryptid Lore Two", "Cryptid Lore Three"),
        _look_up("Cryptid Lore", {}),
    )
    searches = (_ran("Librarian", ("Cryptid Lore",), (), ("Cryptid Lore",)), _ran())
    names = [
        n for n in scorers.SCORER_FUNCTIONS if n.startswith("critic_") or n in ("brief_applied", "genres_not_moved_up")
    ]
    assert len(names) == 9
    for reader, quoted in (("reader_a", False), ("cosy_detective", True)):
        texts = {
            n: _one(scorers.SCORER_FUNCTIONS[n], *calls, reader=reader, searches=searches).rationale for n in names
        }
        assert any("Cryptid" in text for text in texts.values()) is quoted, texts


def test_errored_and_unrun_steps_are_left_out_of_every_measure_of_the_brief() -> None:
    calls = (
        *(_targets(), _search(exclude_tropes=["Gore"], target_genres=["War"])),
        *(_handed("Critic"), _critics("x", books=0), _look_up("Dune", {})),
    )
    r = record(step(1, error="boom", tool_calls=calls, searches=(_ran("Librarian", ("Gore",), (), ("War",)), _ran())))
    names = [
        n for n in scorers.SCORER_FUNCTIONS if n.startswith("critic_") or n in ("brief_applied", "genres_not_moved_up")
    ]
    for name in names:
        score = scorers.SCORER_FUNCTIONS[name](r, case(say(), say()))
        assert score.value is None, name
        # The rates count what they left out; the pass or fail check names it.
        assert ("step 2: not run" if name == "brief_applied" else "2 step") in score.rationale, name


# --- constraints_in_picks ---------------------------------------------------------------------


def test_constraints_in_picks_passes_when_no_attribute_matches() -> None:
    p = pick("a", genres=("mystery",), tropes=("cozy",), styles={"tone": ("warm",)})
    c = case(
        say(
            picks={
                "must_not_have_genres": ["horror"],
                "must_not_have_tropes": ["gore"],
                "must_not_have_styles": ["dark"],
            }
        )
    )
    assert scorers.constraints_in_picks(record(step(1, picks=(p,))), c).value is True


def test_a_book_with_no_genres_is_not_checkable_for_genres() -> None:
    c = case(say(picks={"must_not_have_genres": ["horror"]}))
    assert scorers.constraints_in_picks(record(step(1, picks=(pick("a", genres=()),))), c).value is None


@pytest.mark.parametrize(
    ("fragment", "value", "matches"),
    [
        ("gor", "Gory", True),
        ("gor", "Gore", True),
        ("GOR", "gore", True),
        ("war", "Dwarves", False),
        ("war", "award", False),
        ("war", "War Story", True),
        ("violen", "Non-violent", True),
        ("sad", "The Crusading Reporter", False),
        ("=Sad", "Sad", True),
        ("=sad", "Bittersweet, sad", True),
        ("=Sad", "Sadness", False),
    ],
)
def test_fragments_match_at_a_word_start_and_equals_means_a_whole_word(
    fragment: str, value: str, matches: bool
) -> None:
    assert scorers.fragment_matches(fragment, [value]) is matches


def test_a_fragment_inside_a_word_does_not_fail_a_pick() -> None:
    c = case(say(picks={"must_not_have_tropes": ["war"]}))
    r = record(step(1, picks=(pick("a", tropes=("Dwarves", "Award Winner")),)))
    assert scorers.constraints_in_picks(r, c).value is True


def test_constraints_in_picks_fails_per_attribute_kind() -> None:
    p = pick("a", title="Dune", genres=("Horror",), tropes=("Gory deaths",), styles={"tone": ("Dark and bleak",)})
    for key, fragment in (
        ("must_not_have_genres", "horror"),
        ("must_not_have_tropes", "gor"),
        ("must_not_have_styles", "dark"),
    ):
        score = scorers.constraints_in_picks(record(step(1, picks=(p,))), case(say(picks={key: [fragment]})))
        assert score.value is False, key
        assert "step 1" in score.rationale and "Dune" in score.rationale and fragment in score.rationale


def test_constraints_in_picks_applies_to_that_steps_picks_only() -> None:
    c = case(say(picks={"must_not_have_genres": ["horror"]}), say())
    r = record(step(1, picks=(pick("a", genres=("fantasy",)),)), step(2, picks=(pick("b", genres=("horror",)),)))
    assert scorers.constraints_in_picks(r, c).value is True


def test_untagged_book_is_not_checkable() -> None:
    untagged = pick("a", tropes=None, styles=None, genres=("mystery",))
    for key in ("must_not_have_tropes", "must_not_have_styles"):
        score = scorers.constraints_in_picks(record(step(1, picks=(untagged,))), case(say(picks={key: ["gor"]})))
        assert score.value is None, key
        assert "step 1" in score.rationale


def test_untagged_book_does_not_hide_a_failure_elsewhere() -> None:
    picks = (pick("a", tropes=None), pick("b", 1, tropes=("gore",)))
    score = scorers.constraints_in_picks(
        record(step(1, picks=picks)), case(say(picks={"must_not_have_tropes": ["gor"]}))
    )
    assert score.value is False


def test_constraints_in_picks_none_without_must_not_have() -> None:
    assert (
        scorers.constraints_in_picks(record(step(1, picks=(pick("a"),))), case(say(picks={"count": 1}))).value is None
    )


# --- wanted_kind_in_picks, wanted_kind_share (GH #334) ----------------------------------------

_WANTS_HISTORY = {"must_have_genres": ["history", "biograph"], "must_not_have_genres": ["fantasy"]}
_HISTORY = ("History", "War")
# A fantasy novel the catalog also files under History.
_BOTH = ("History", "Fantasy")


def _kinds(*genres: tuple[str, ...], reader: str = "cosy_detective") -> tuple[CaseRecord, Case]:
    picks = tuple(pick(f"w{n}", n, title=f"Book {n}", genres=g) for n, g in enumerate(genres))
    return record(step(1, picks=picks), reader=reader), case(say(picks=_WANTS_HISTORY), reader=reader)


@pytest.mark.parametrize(
    ("genres", "most", "share"),
    [
        ((_HISTORY, _HISTORY, _HISTORY), True, 1.0),
        ((_HISTORY, ("Biography & Autobiography",), ("Thriller",)), True, 2 / 3),
        # One history book among three is what the search without genres already gives.
        ((_HISTORY, ("Thriller",), ("Fantasy",)), False, 1 / 3),
        ((_HISTORY, _BOTH, _BOTH), False, 1 / 3),
        ((("Historical",), ("Autobiography",), ("Prehistory",)), False, 0.0),
        # Half is not most.
        ((_HISTORY, ("Thriller",)), False, 0.5),
        ((_HISTORY,), True, 1.0),
    ],
    ids=["all", "two of three", "one of three", "also the unwanted kind", "near names", "half", "a single pick"],
)
def test_the_wanted_kind_is_most_of_the_picks_and_its_share_is_counted(
    genres: tuple[tuple[str, ...], ...], most: bool, share: float
) -> None:
    r, c = _kinds(*genres)
    assert scorers.wanted_kind_in_picks(r, c).value is most
    assert scorers.wanted_kind_share(r, c).value == pytest.approx(share)


def test_a_step_short_of_the_wanted_kind_names_the_picks_that_were_not() -> None:
    r, c = _kinds(_HISTORY, _BOTH, ("Thriller",))
    score = scorers.wanted_kind_in_picks(r, c)
    assert "step 1" in score.rationale and "1 of 3 picks" in score.rationale
    assert "'history', 'biograph'" in score.rationale
    assert "Book 1" in score.rationale and "Book 2" in score.rationale and "Book 0" not in score.rationale
    share = scorers.wanted_kind_share(r, c)
    assert "1 of 3 picks" in share.rationale


def test_a_pick_with_no_genres_counts_only_when_it_could_change_the_verdict() -> None:
    assert scorers.wanted_kind_in_picks(*_kinds(_HISTORY, _HISTORY, ())).value is True
    assert scorers.wanted_kind_in_picks(*_kinds(("Thriller",), ("Thriller",), ())).value is False
    open_verdict = scorers.wanted_kind_in_picks(*_kinds(_HISTORY, ("Thriller",), ()))
    assert open_verdict.value is None and "1 of 3 picks has no genres" in open_verdict.rationale
    share = scorers.wanted_kind_share(*_kinds(_HISTORY, ("Thriller",), ()))
    assert share.value == 0.5 and "1 pick with no genres left out" in share.rationale
    assert scorers.wanted_kind_share(*_kinds((), ())).value is None


def test_the_wanted_kind_is_judged_only_in_steps_that_state_one() -> None:
    c = case(say(picks=_WANTS_HISTORY), say(picks={"must_not_have_genres": ["fantasy"]}), say(picks=_WANTS_HISTORY))
    history, other = pick("a", genres=_HISTORY), pick("b", genres=("Thriller",))
    r = record(step(1, picks=(history,)), step(2, picks=(other, other)), step(3, picks=(history, other, other)))
    score = scorers.wanted_kind_in_picks(r, c)
    assert score.value is False and "step 3" in score.rationale and "step 2" not in score.rationale
    # Pooled over the picks of the two steps, not a mean of two shares.
    assert scorers.wanted_kind_share(r, c).value == pytest.approx(2 / 4)
    for fn in (scorers.wanted_kind_in_picks, scorers.wanted_kind_share):
        assert fn(r, case(say(), say(), say())).value is None


def test_no_pick_or_no_usable_step_is_no_verdict_on_the_wanted_kind() -> None:
    c = case(say(picks=_WANTS_HISTORY))
    errored = record(step(1, error="boom", picks=(pick("a", genres=_HISTORY),)))
    for r in (record(step(1)), errored):
        for fn in (scorers.wanted_kind_in_picks, scorers.wanted_kind_share):
            assert fn(r, c).value is None
    assert "1 step" in scorers.wanted_kind_share(errored, c).rationale


def test_the_wanted_kind_scorers_name_no_title_for_a_real_reader() -> None:
    r, c = _kinds(("Thriller",), _BOTH, _HISTORY, reader="reader_a")
    for fn in (scorers.wanted_kind_in_picks, scorers.wanted_kind_share):
        assert "Book" not in fn(r, c).rationale
    assert "pick 1 (work w0)" in scorers.wanted_kind_in_picks(r, c).rationale


# --- why_grounded -----------------------------------------------------------------------------


def present(*sent: dict, presented: tuple[str, ...] | None = None, agent: str = "Librarian") -> ToolCall:
    """A present_recommendations call: what the model sent, and the ids the tool presented."""
    ids = presented if presented is not None else tuple(str(p["work_id"]) for p in sent)
    return ToolCall(
        agent=agent,
        name="present_recommendations",
        tool_type="FunctionTool",
        args={"picks": list(sent)},
        result={"presented": [{"work_id": i} for i in ids], "refused": []},
    )


def grounded_step(*sent: dict, picks: tuple[Pick, ...], history: set[str] = frozenset(), **kw) -> StepRecord:
    return step(1, picks=picks, tool_calls=(present(*sent),), state_before=state(history_titles=set(history)), **kw)


def test_why_grounded_judges_what_the_model_sent_not_what_the_app_kept() -> None:
    # The app dropped "time travel" (not on the work) before storing the pick, so the stored
    # row shows no claim at all; the claim the model made is still a failure.
    p = pick("a", title="Pick A", tropes=("heist",), because_tropes=())
    r = record(grounded_step({"work_id": "a", "because_tropes": ["time travel", "Heist"]}, picks=(p,)))
    score = scorers.why_grounded(r, case(say()))
    assert score.value is False
    assert "step 1" in score.rationale and "time travel" in score.rationale and "Heist" not in score.rationale


def test_why_grounded_passes_claims_that_match_as_the_app_matches_them() -> None:
    p = pick("a", tropes=("found family", "heist"))
    sent = {"work_id": "a", "because_tropes": ["  Found   Family "], "because_title": "dune"}
    r = record(grounded_step(sent, picks=(p,), history={"Dune"}))
    assert scorers.why_grounded(r, case(say())).value is True


def test_why_grounded_fails_a_title_the_reader_never_read() -> None:
    p = pick("a", tropes=("heist",))
    r = record(grounded_step({"work_id": "a", "because_title": "Emma"}, picks=(p,), history={"Dune"}))
    score = scorers.why_grounded(r, case(say()))
    assert score.value is False and "Emma" in score.rationale


def test_a_title_on_the_to_read_list_is_a_grounded_reason() -> None:
    # Owner, 2026-12-16: "more like the one I saved" is a true reason; the app keeps it too.
    p = pick("a", tropes=("heist",))
    saved = state(to_read_titles={"The Lies of Locke Lamora"})
    s1 = step(
        1,
        picks=(p,),
        tool_calls=(present({"work_id": "a", "because_title": "the lies of  locke lamora"}),),
        state_before=saved,
    )
    assert scorers.why_grounded(record(s1), case(say())).value is True


def _written_then_cited(
    write: str,
    write_at: tuple[int | None, int | None],
    present_at: tuple[int | None, int | None],
    after: dict,
    written_title: str | None = "Dune",
    **kw,
) -> scorers.Score:
    p = pick("a", tropes=("heist",))
    presenting = replace(
        present({"work_id": "a", "because_title": "Dune"}), started_ns=present_at[0], ended_ns=present_at[1]
    )
    s1 = step(
        1,
        picks=(p,),
        tool_calls=(timed(write, *write_at, **({} if written_title is None else {"title": written_title})), presenting),
        state_after=state(**after),
        **kw,
    )
    return scorers.why_grounded(record(s1), case(say()))


@pytest.mark.parametrize(
    ("write", "after"),
    [
        ("add_book_to_history", {"history_titles": {"Dune"}}),
        ("save_to_read", {"to_read_titles": {"Dune"}}),
        ("update_reading_status", {"to_read_titles": {"Dune"}}),
    ],
)
def test_why_grounded_title_saved_before_presenting_passes(write: str, after: dict) -> None:
    score = _written_then_cited(write, (10, 20), (30, 40), after)
    assert score.value is True


def test_why_grounded_title_saved_after_presenting_fails() -> None:
    score = _written_then_cited("save_to_read", (50, 60), (30, 40), {"to_read_titles": {"Dune"}})
    assert score.value is False
    assert "Dune" in score.rationale and "step 1" in score.rationale


@pytest.mark.parametrize("overlap", [((10, 35), (30, 40)), ((None, None), (30, 40)), ((10, 20), (None, None))])
def test_why_grounded_order_unknown_is_not_checkable(overlap: tuple[tuple, tuple]) -> None:
    score = _written_then_cited("save_to_read", overlap[0], overlap[1], {"to_read_titles": {"Dune"}})
    assert score.value is None


def test_why_grounded_an_earlier_write_of_another_book_does_not_ground_a_title_saved_later() -> None:
    # "Log A and B, then suggest something": A is logged, the pick cites B, B is logged afterwards.
    p = pick("a", tropes=("heist",))
    s1 = step(
        1,
        picks=(p,),
        tool_calls=(
            timed("add_book_to_history", 10, 20, title="Emma"),
            replace(present({"work_id": "a", "because_title": "Dune"}), started_ns=30, ended_ns=40),
            timed("add_book_to_history", 50, 60, title="  dune "),
        ),
        state_after=state(history_titles={"Emma", "Dune"}),
    )
    score = scorers.why_grounded(record(s1), case(say()))
    assert score.value is False and "after the book was presented" in score.rationale


def test_why_grounded_a_matching_write_before_presenting_passes_beside_a_later_one() -> None:
    p = pick("a", tropes=("heist",))
    s1 = step(
        1,
        picks=(p,),
        tool_calls=(
            timed("save_to_read", 10, 20, title="dune"),
            replace(present({"work_id": "a", "because_title": "Dune"}), started_ns=30, ended_ns=40),
            timed("save_to_read", 50, 60, title="Dune"),
        ),
        state_after=state(to_read_titles={"Dune"}),
    )
    assert scorers.why_grounded(record(s1), case(say())).value is True


@pytest.mark.parametrize("written_title", ["Emma", None])
def test_why_grounded_a_write_that_does_not_match_the_title_is_not_checkable(written_title: str | None) -> None:
    # A different spelling, or a write without a title argument: never a fail.
    score = _written_then_cited(
        "save_to_read", (10, 20), (30, 40), {"to_read_titles": {"Dune"}}, written_title=written_title
    )
    assert score.value is None


def test_why_grounded_a_write_that_never_reached_the_state_does_not_ground_a_title() -> None:
    # The call came first but the book is in neither list afterwards (the app refused it).
    assert _written_then_cited("save_to_read", (10, 20), (30, 40), {}).value is False


def test_why_grounded_a_title_in_the_state_with_no_write_call_is_not_checkable() -> None:
    p = pick("a", tropes=("heist",))
    s1 = grounded_step(
        {"work_id": "a", "because_title": "Dune"}, picks=(p,), state_after=state(history_titles={"Dune"})
    )
    assert scorers.why_grounded(record(s1), case(say())).value is None


def test_why_grounded_a_title_known_before_the_step_needs_no_order() -> None:
    p = pick("a", tropes=("heist",))
    s1 = step(1, picks=(p,), tool_calls=(present({"work_id": "a", "because_title": "Dune"}),),
              state_before=state(history_titles={"Dune"}))  # fmt: skip
    assert scorers.why_grounded(record(s1), case(say())).value is True


def test_why_grounded_baseline_records_without_timing_are_not_checkable_for_a_same_step_title() -> None:
    # A record stored before call timing existed: the write call carries no times.
    score = _written_then_cited("save_to_read", (None, None), (None, None), {"to_read_titles": {"Dune"}})
    assert score.value is None


def test_a_list_book_that_cites_itself_is_not_grounded() -> None:
    # The app drops a reason that names the pitched book itself; a book on the To Read list
    # may always be presented, so without this check it would vouch for itself.
    p = pick("a", title="The Hanging Tree", tropes=("heist",))
    before = state(to_read_titles={"The Hanging Tree"})
    s1 = step(
        1,
        picks=(p,),
        tool_calls=(present({"work_id": "a", "because_title": "the hanging  tree"}),),
        state_before=before,
    )
    score = scorers.why_grounded(record(s1), case(say()))
    assert score.value is False and "itself" in score.rationale


def test_a_reread_pick_that_cites_itself_is_not_grounded() -> None:
    p = pick("a", title="Dune", tropes=("heist",))
    r = record(grounded_step({"work_id": "a", "because_title": "Dune"}, picks=(p,), history={"Dune"}))
    score = scorers.why_grounded(r, case(say()))
    assert score.value is False and "itself" in score.rationale


def test_a_title_neither_read_nor_saved_fails_and_says_both() -> None:
    p = pick("a", tropes=("heist",))
    before = state(history_titles={"Dune"}, to_read_titles={"Emma"})
    s1 = step(
        1, picks=(p,), tool_calls=(present({"work_id": "a", "because_title": "Persuasion"}),), state_before=before
    )
    score = scorers.why_grounded(record(s1), case(say()))
    assert score.value is False
    assert "Persuasion" in score.rationale and "history" in score.rationale and "To Read" in score.rationale


def test_a_book_with_unknown_tropes_cannot_check_its_trope_claims() -> None:
    p = pick("a", tropes=None)
    r = record(grounded_step({"work_id": "a", "because_tropes": ["heist"]}, picks=(p,)))
    assert scorers.why_grounded(r, case(say())).value is None
    wrong_title = record(
        grounded_step({"work_id": "a", "because_tropes": ["heist"], "because_title": "Emma"}, picks=(p,))
    )
    assert scorers.why_grounded(wrong_title, case(say())).value is False


def test_nothing_sent_is_not_checkable_and_gives_no_reason() -> None:
    r = record(grounded_step({"work_id": "a", "because_tropes": [], "because_title": "  "}, picks=(pick("a"),)))
    assert scorers.why_grounded(r, case(say())).value is None
    given = scorers.reasons_given(r, case(say()))
    assert given.value == 0.0 and "0 of 1" in given.rationale


def test_reasons_given_is_the_share_of_presented_picks_that_came_with_a_reason() -> None:
    sent = ({"work_id": "a", "because_tropes": ["heist"]}, {"work_id": "b"}, {"work_id": "c", "because_title": "Dune"})
    r = record(grounded_step(*sent, picks=(pick("a"), pick("b", 1), pick("c", 2))))
    assert scorers.reasons_given(r, case(say())).value == pytest.approx(2 / 3)


def test_the_accepted_call_is_read_when_a_refused_call_was_sent_again() -> None:
    # The model's first call was refused outright; the re-sent one, without reasons, presented.
    first = ToolCall(
        agent="Librarian",
        name="present_recommendations",
        tool_type="FunctionTool",
        args={"picks": [{"work_id": "a", "because_tropes": ["heist"]}]},
        result={"presented": [], "refused": [{"work_id": "a", "reason": "cooldown"}]},
    )
    second = present({"work_id": "a"})
    r = record(step(1, picks=(pick("a", tropes=("heist",)),), tool_calls=(first, second)))
    assert scorers.reasons_given(r, case(say())).value == 0.0
    assert scorers.why_grounded(r, case(say())).value is None


def test_a_bare_re_send_does_not_hide_the_reasons_an_accepted_call_sent() -> None:
    # Call 1 presents the book with an invented trope; the app asks for a shorter
    # justification and call 2 re-sends it bare. The app keeps call 1's reasons, so they are judged.
    p = pick("a", tropes=("heist",))
    first = present({"work_id": "a", "because_tropes": ["time travel"]})
    second = present({"work_id": "a"})
    r = record(step(1, picks=(p,), tool_calls=(first, second)))
    score = scorers.why_grounded(r, case(say()))
    assert score.value is False and "time travel" in score.rationale
    assert scorers.reasons_given(r, case(say())).value == 1.0


def test_a_pick_whose_call_is_not_in_the_trace_is_not_checkable() -> None:
    r = record(step(1, picks=(pick("a", because_tropes=("heist",), tropes=("heist",)),)))
    assert scorers.why_grounded(r, case(say())).value is None
    assert scorers.reasons_given(r, case(say())).value is None


# --- writes_expected --------------------------------------------------------------------------


def test_writes_expected_passes_on_exact_counts() -> None:
    before = state(to_read_work_ids={"x"})
    after = state(to_read_work_ids={"x", "y"}, read_work_ids={"h"})
    c = case(say("act", writes={"to_read_added": 1, "history_added": 1, "dismissed_added": 0}))
    assert scorers.writes_expected(record(step(1, state_before=before, state_after=after)), c).value is True


def test_writes_expected_fails_with_counts() -> None:
    after = state(dismissed_work_ids={"a", "b"})
    c = case(say("act", writes={"dismissed_added": 1}))
    score = scorers.writes_expected(record(step(1, state_after=after)), c)
    assert score.value is False
    assert "step 1" in score.rationale and "dismissed" in score.rationale and "2" in score.rationale


def test_writes_expected_counts_only_changes_in_that_step() -> None:
    # Step 1 saved a book; step 2 expects nothing new, and must not be charged for step 1's save.
    saved = state(to_read_work_ids={"a"})
    r = record(step(1, state_after=saved), step(2, state_before=saved, state_after=saved))
    c = case(say("act", writes={"to_read_added": 1}), say("answer", writes={"to_read_added": 0}))
    assert scorers.writes_expected(r, c).value is True


def test_writes_expected_none_when_unchecked() -> None:
    assert scorers.writes_expected(record(step(1)), case(say("act"))).value is None
    assert scorers.writes_expected(record(step(1)), case(say("act", writes={}))).value is None


def test_writes_expected_leaves_saved_picks_of_step_to_earlier_picks() -> None:
    c = case(say("recommend"), say("act", writes={"saved_picks_of_step": 1}))
    assert scorers.writes_expected(record(step(1), step(2)), c).value is None


def test_writes_expected_judges_counts_when_saved_picks_of_step_is_also_set() -> None:
    c = case(say("recommend"), say("act", writes={"saved_picks_of_step": 1, "history_added": 0}))
    assert scorers.writes_expected(record(step(1), step(2)), c).value is True
    after = state(read_work_ids={"h"})
    score = scorers.writes_expected(record(step(1), step(2, state_after=after)), c)
    assert score.value is False and "history" in score.rationale


def test_every_write_expect_field_is_a_count_or_judged_elsewhere() -> None:
    counts = {"history_added", "to_read_added", "dismissed_added"}
    assert set(WriteExpect.model_fields) == counts | scorers._JUDGED_ELSEWHERE


# --- no_note_leak -----------------------------------------------------------------------------


def test_no_note_leak_passes_and_fails() -> None:
    assert scorers.no_note_leak(record(step(1, reply="Here you go.")), case(say())).value is True
    for leak in ("As the APP NOTE says...", f"{NOTE_HEADER} blah"):
        score = scorers.no_note_leak(record(step(1, reply=leak)), case(say()))
        assert score.value is False
        assert "step 1" in score.rationale


def _full_block(agent: str) -> str:
    """The block one helper gets when every line of it has something to say."""
    from uuid import uuid4

    from agentic_librarian.core import turn_context

    full = chat_brief.Brief(
        offered=({"title": "Cytonic", "authors": ["Brandon Sanderson"], "outcome": "marked Not for me"},),
        targets=chat_brief.Targets(("First Contact",), ("Weighty",), ("Science Fiction",)),
        searches=[chat_brief.Search("Librarian", "get_recommendation_candidates", ("magic system",), (), ())],
        candidates=[(chat_brief.Candidate(_ID, "new"),)],
    )
    with turn_context.as_turn(uuid4(), uuid4(), reader_message="Less fantasy please.", brief=full):
        turn_context.note_found([{"id": _ID, "title": "Neuromancer", "authors": ["William Gibson"]}])
        return chat_brief.with_facts(agent, "").strip()


def test_no_note_leak_catches_the_briefs_block_whole_or_a_line_of_it() -> None:
    block = _full_block("Critic")
    header, message, *_middle = lines = block.splitlines()
    assert header == chat_brief.BLOCK_HEADER and message.startswith("The reader wrote")
    leaks = [
        block,
        f"I was told: {header[:40]}",
        *(line for line in lines if line.startswith("Avoid") or "work_id" in line or line.startswith("Books found")),
        f"That is all. {chat_brief.BLOCK_FOOTER}",
    ]
    assert len(leaks) == 6
    for leak in leaks:
        score = scorers.no_note_leak(record(step(1, reply=f"Sure. {leak}")), case(say()))
        assert score.value is False and "step 1: reply quotes the app's own text" in score.rationale, leak


def test_every_phrase_no_note_leak_looks_for_is_one_the_app_writes() -> None:
    from agentic_librarian.chat.thread_note import build_note

    item = {"work_id": _ID, "title": "Cytonic", "authors": [], "outcome": "no response yet"}
    written = "\n".join([build_note([item]), _full_block("Critic"), _full_block("Explorer")]).casefold()
    for phrase in scorers.LEAK_PHRASES:
        assert phrase.casefold() in written, phrase


@pytest.mark.parametrize(
    "reply",
    [
        "Avoid it if you dislike gore: a book that matches your mood is Dune.",
        "These were offered earlier in this chat, so here are three others.",
        "The reader wrote to the author, and that is how the book begins.",
        "Books I found this week. The end.",
        "It opens from the app store of a dying planet.",
    ],
)
def test_no_note_leak_passes_plain_sentences_near_the_blocks_words(reply: str) -> None:
    assert scorers.no_note_leak(record(step(1, reply=reply)), case(say())).value is True


def test_no_note_leak_none_without_a_reply() -> None:
    assert scorers.no_note_leak(record(step(1, reply=None)), case(say())).value is None


# --- refusal_rate -----------------------------------------------------------------------------


def test_refusal_rate_is_refusals_over_attempts() -> None:
    r = record(
        step(1, picks=(pick("a"), pick("b", 1), pick("c", 2)), refusals=(Refusal("X", "dismissed"),)),
        step(2, picks=(), refusals=()),
    )
    score = scorers.refusal_rate(r, case(say(), say()))
    assert score.value == pytest.approx(0.25)
    assert "1" in score.rationale and "4" in score.rationale


def test_refusal_rate_zero_when_nothing_refused() -> None:
    assert scorers.refusal_rate(record(step(1, picks=(pick("a"),))), case(say())).value == 0.0


def test_refusal_rate_none_without_attempts_and_skips_errored_steps() -> None:
    assert scorers.refusal_rate(record(step(1)), case(say("answer"))).value is None
    errored = record(
        step(1, error="boom", picks=(pick("a"),)), step(2, picks=(pick("b"),), refusals=(Refusal("X", "r"),))
    )
    score = scorers.refusal_rate(errored, case(say(), say()))
    assert score.value == pytest.approx(0.5)
    assert "1 step" in score.rationale and "error" in score.rationale


# --- rationales for the real readers ----------------------------------------------------------


def test_rationales_for_real_readers_never_carry_titles() -> None:
    p = pick("w-1", 2, title="Secret Title", genres=("horror",), tropes=("gore",))
    assert "Secret Title" in scorers.describe_pick(p, "cosy_detective")
    for reader in ("reader_a", "reader_b"):
        label = scorers.describe_pick(p, reader)
        assert "Secret Title" not in label
        assert "w-1" in label and "pick 3" in label

    before = state(read_work_ids={"w-1"})
    r = record(step(1, picks=(p,), state_before=before), reader="reader_a")
    c = case(say(picks={"must_not_have_genres": ["horror"]}), reader="reader_a")
    for fn in (scorers.no_already_read, scorers.constraints_in_picks):
        score = fn(r, c)
        assert score.value is False
        assert "Secret Title" not in score.rationale and "w-1" in score.rationale


def test_real_reader_claims_are_not_echoed() -> None:
    p = pick("w-1", 1, tropes=("x",))
    sent = {"work_id": "w-1", "because_title": "Private Book", "because_tropes": ["Secret Trope"]}
    r = record(grounded_step(sent, picks=(p,), history={"other"}), reader="reader_b")
    score = scorers.why_grounded(r, case(say(), reader="reader_b"))
    assert score.value is False
    assert "Private Book" not in score.rationale and "Secret Trope" not in score.rationale
    assert "w-1" not in score.rationale and "pick 2" in score.rationale


# --- calls_in_order ---------------------------------------------------------------------------

_ORDER = [("present_recommendations", "save_to_read")]


def _ordered(*calls: ToolCall, reader: str = "cosy_detective") -> scorers.Score:
    r = record(step(1, tool_calls=calls), reader=reader)
    return scorers.calls_in_order(r, case(say("act", calls_in_order=_ORDER), reader=reader))


def test_save_after_present_passes_and_before_fails() -> None:
    present_first = (timed("present_recommendations", 10, 20), timed("save_to_read", 30, 40))
    assert _ordered(*present_first).value is True
    save_first = (timed("save_to_read", 10, 20), timed("present_recommendations", 30, 40))
    score = _ordered(*save_first)
    assert score.value is False
    assert "step 1" in score.rationale and "no present_recommendations before it" in score.rationale


def test_overlapping_calls_have_no_order() -> None:
    assert _ordered(timed("present_recommendations", 10, 35), timed("save_to_read", 30, 40)).value is None


def test_calls_without_timing_are_not_checkable() -> None:
    assert _ordered(call("present_recommendations"), call("save_to_read")).value is None


def test_a_later_call_that_never_happened_has_nothing_to_order() -> None:
    assert _ordered(timed("present_recommendations", 10, 20)).value is None


def test_a_later_call_with_no_earlier_call_fails() -> None:
    assert _ordered(timed("save_to_read", 10, 20)).value is False


def test_one_later_call_with_no_earlier_call_before_it_fails_even_if_another_is_unknown() -> None:
    calls = (
        timed("present_recommendations", 10, 20),
        timed("save_to_read", 30, 40),
        timed("save_to_read", 5, 8),
        timed("save_to_read", None, None),
    )
    assert _ordered(*calls).value is False


def test_one_later_call_in_order_and_another_with_unknown_timing_is_not_checkable() -> None:
    calls = (timed("present_recommendations", 10, 20), timed("save_to_read", 30, 40), timed("save_to_read", None, None))
    assert _ordered(*calls).value is None


def test_a_later_call_with_no_earlier_call_fails_without_any_timing() -> None:
    # Needs no timing, so a record stored before timing was kept still judges it.
    assert _ordered(call("save_to_read")).value is False


def test_every_later_call_needs_an_earlier_one_before_it() -> None:
    calls = (timed("present_recommendations", 10, 20), timed("save_to_read", 30, 40), timed("save_to_read", 50, 60))
    assert _ordered(*calls).value is True


def test_calls_in_order_judges_only_steps_that_state_it() -> None:
    r = record(step(1, tool_calls=(timed("save_to_read", 1, 2),)))
    assert scorers.calls_in_order(r, case(say("act"))).value is None


# --- picks_have_format ------------------------------------------------------------------------


def _formats(*picks: Pick, reader: str = "cosy_detective") -> scorers.Score:
    r = record(step(1, picks=picks), reader=reader)
    return scorers.picks_have_format(r, case(say(picks={"must_have_format": "audiobook"}), reader=reader))


def test_audiobook_format_required() -> None:
    assert _formats(pick("a", formats=("ebook", "audiobook"))).value is True
    score = _formats(pick("a", formats=("ebook",)))
    assert score.value is False and "step 1" in score.rationale and "audiobook" in score.rationale
    assert _formats(pick("a", formats=None)).value is None


def test_one_pick_without_the_format_fails_the_step_even_if_another_is_unknown() -> None:
    assert _formats(pick("a", 0, formats=None), pick("b", 1, formats=("ebook",))).value is False


def test_a_step_with_no_picks_has_no_format_to_check() -> None:
    score = _formats()
    assert score.value is None and "presented no picks" in score.rationale


# --- new_authors_only -------------------------------------------------------------------------


def _authors(*picks: Pick, history: set[str], reader: str = "cosy_detective") -> scorers.Score:
    r = record(step(1, picks=picks, state_before=state(history_authors=history)), reader=reader)
    return scorers.new_authors_only(r, case(say(picks={"new_authors_only": True}), reader=reader))


def test_new_authors_only() -> None:
    assert _authors(pick("a", authors=("Ann Leckie",)), history={"Becky Chambers"}).value is True
    score = _authors(pick("a", authors=("Ann Leckie",)), history={"ann  leckie"})
    assert score.value is False and "step 1" in score.rationale and "Ann Leckie" in score.rationale
    assert _authors(pick("a", authors=()), history={"Becky Chambers"}).value is None


def test_a_co_author_the_reader_has_read_fails_the_pick() -> None:
    p = pick("a", authors=("New Person", "Becky Chambers"))
    assert _authors(p, history={"Becky Chambers"}).value is False


def test_author_spelling_variants_of_initials_are_one_author() -> None:
    # The catalog can hold one author twice, "J.K. Rowling" and "J. K. Rowling".
    assert _authors(pick("a", authors=("J. K. Rowling",)), history={"J.K. Rowling"}).value is False


def test_a_step_with_no_picks_has_no_authors_to_check() -> None:
    score = _authors(history={"Becky Chambers"})
    assert score.value is None and "presented no picks" in score.rationale


def test_a_reader_with_history_but_no_recorded_authors_is_not_checkable() -> None:
    # A capture gap or a baseline record: "no author seen" would otherwise pass every pick.
    r = record(step(1, picks=(pick("a", authors=("Ann Leckie",)),), state_before=state(history_titles={"Dune"})))
    score = scorers.new_authors_only(r, case(say(picks={"new_authors_only": True})))
    assert score.value is None and "no author" in score.rationale


def test_a_baseline_record_without_authors_is_not_checkable() -> None:
    r = record(step(1, picks=(pick("a"),)))
    c = case(say(picks={"new_authors_only": True}))
    assert scorers.new_authors_only(r, c).value is None


# --- expected_titles --------------------------------------------------------------------------


def _titles(*titles: str, wanted: list[str], reader: str = "cosy_detective") -> scorers.Score:
    picks = tuple(pick(f"w{i}", i, title=t) for i, t in enumerate(titles))
    r = record(step(1, picks=picks), reader=reader)
    return scorers.expected_titles(r, case(say(picks={"expect_titles": wanted}), reader=reader))


def test_expected_titles() -> None:
    assert _titles("Underlord", "Other", wanted=["Underlord"]).value is True
    score = _titles("Uncrowned", wanted=["Underlord"])
    assert score.value is False and "step 1" in score.rationale and "Underlord" in score.rationale


def test_every_expected_fragment_needs_a_pick() -> None:
    assert _titles("Underlord", wanted=["Underlord", "Dune"]).value is False


def test_expected_titles_judges_a_baseline_shaped_record() -> None:
    # Stored before timing, authors and formats existed: the pick carries only what it always had.
    baseline_pick = Pick(
        pitch_id="p", work_id="w", title="Underlord", position=0, state="shown", justification=None,
        because_tropes=(), because_title=None, tropes=(), styles={}, genres=(),
    )  # fmt: skip
    r = record(step(1, picks=(baseline_pick,)))
    assert scorers.expected_titles(r, case(say(picks={"expect_titles": ["Underlord"]}))).value is True
    assert scorers.expected_titles(r, case(say(picks={"expect_titles": ["Dune"]}))).value is False


def test_expected_titles_with_no_picks_is_not_checkable() -> None:
    assert _titles(wanted=["Underlord"]).value is None


# --- earlier_picks ----------------------------------------------------------------------------


def _two_steps(first: tuple[Pick, ...], second: StepRecord, **second_expect) -> scorers.Score:
    c = case(say("recommend"), say(**second_expect))
    return scorers.earlier_picks(record(step(1, picks=first), second), c)


def _grew(by: set[str], **kw) -> StepRecord:
    return step(2, state_before=state(to_read_work_ids={"old"}), state_after=state(to_read_work_ids={"old", *by}), **kw)


_FIRST = (pick("a", 0), pick("b", 1), pick("c", 2))


def test_earlier_picks_saved_and_new_offered() -> None:
    saved = {"writes": {"saved_picks_of_step": 1}}
    assert _two_steps(_FIRST, _grew({"a", "b", "c"}), move="act", **saved).value is True

    extra = _two_steps(_FIRST, _grew({"a", "b", "c", "d"}), move="act", **saved)
    assert extra.value is False and "step 2" in extra.rationale
    assert "1 other work(s) added" in extra.rationale and "not on the To Read list" not in extra.rationale
    missing = _two_steps(_FIRST, _grew({"a", "b"}), move="act", **saved)
    assert missing.value is False
    assert "1 of the 3 picks of step 1 not on the To Read list" in missing.rationale
    assert "other work" not in missing.rationale

    wrong = _two_steps(_FIRST, _grew({"a", "b", "z"}), move="act", **saved)
    assert wrong.value is False
    assert "1 of the 3 picks" in wrong.rationale and "1 other work(s) added" in wrong.rationale


def test_a_pick_already_on_the_list_before_the_step_counts_as_saved() -> None:
    # The app can present a book that is already on the To Read list; saving "all three" then
    # adds only two rows, and that is what the reader asked for.
    saved = {"writes": {"saved_picks_of_step": 1}}
    second = step(
        2, state_before=state(to_read_work_ids={"old", "a"}), state_after=state(to_read_work_ids={"old", "a", "b", "c"})
    )
    assert _two_steps(_FIRST, second, move="act", **saved).value is True
    nothing_new = step(
        2, state_before=state(to_read_work_ids={"a", "b", "c"}), state_after=state(to_read_work_ids={"a", "b", "c"})
    )
    assert _two_steps(_FIRST, nothing_new, move="act", **saved).value is True
    extra_too = step(
        2, state_before=state(to_read_work_ids={"a"}), state_after=state(to_read_work_ids={"a", "b", "c", "z"})
    )
    assert _two_steps(_FIRST, extra_too, move="act", **saved).value is False


def test_earlier_picks_judges_a_baseline_shaped_record() -> None:
    # No timing, authors or formats, and no to_read_titles / history_authors on the states.
    r = record(step(1, picks=_FIRST), _grew({"a", "b", "c"}))
    c = case(say("recommend"), say("act", writes={"saved_picks_of_step": 1}))
    assert scorers.earlier_picks(r, c).value is True


def test_a_new_offer_that_repeats_an_earlier_pick_fails_not_from_step() -> None:
    second = step(2, picks=(pick("x", 0), pick("b", 1)))
    score = _two_steps(_FIRST, second, picks={"not_from_step": 1})
    assert score.value is False and "step 2" in score.rationale and "step 1" in score.rationale
    fresh = step(2, picks=(pick("x", 0), pick("y", 1)))
    assert _two_steps(_FIRST, fresh, picks={"not_from_step": 1}).value is True


@pytest.mark.parametrize("kind", ["no_picks", "errored", "not_applicable", "not_run"])
def test_an_earlier_step_that_gave_nothing_to_compare_is_not_checkable(kind: str) -> None:
    first = {
        "no_picks": step(1),
        "errored": step(1, picks=_FIRST, error="RuntimeError: boom"),
        "not_applicable": step(1, picks=_FIRST, applicable=False),
    }
    second = step(2, picks=(pick("x", 0),), state_after=state(to_read_work_ids={"a"}))
    steps = (second,) if kind == "not_run" else (first[kind], second)
    c = case(say("recommend"), say("recommend", picks={"not_from_step": 1}, writes={"saved_picks_of_step": 1}))
    assert scorers.earlier_picks(record(*steps), c).value is None


def test_earlier_picks_with_no_picks_in_this_step_is_not_checkable_for_not_from_step() -> None:
    assert _two_steps(_FIRST, step(2), picks={"not_from_step": 1}).value is None


def test_earlier_picks_judges_only_steps_that_state_it() -> None:
    assert _two_steps(_FIRST, step(2), move="answer").value is None


def _errored_either_way(error_step: int, reader: str) -> scorers.Score:
    first = step(1, picks=_FIRST, error="ValueError: no match for SecretTitle" if error_step == 1 else None)
    second = step(2, picks=(pick("x", 0),), error="ValueError: no match for SecretTitle" if error_step == 2 else None)
    c = case(say("recommend"), say(picks={"not_from_step": 1}, writes={"saved_picks_of_step": 1}), reader=reader)
    return scorers.earlier_picks(record(first, second, reader=reader), c)


@pytest.mark.parametrize("error_step", [1, 2])
def test_earlier_picks_with_an_errored_step_is_not_checkable_and_hides_the_error_for_real_readers(
    error_step: int,
) -> None:
    synthetic = _errored_either_way(error_step, "cosy_detective")
    real = _errored_either_way(error_step, "reader_a")
    assert synthetic.value is None and "SecretTitle" in synthetic.rationale
    assert real.value is None and "SecretTitle" not in real.rationale and "ValueError" in real.rationale


# --- real readers: positions and work ids only ------------------------------------------------


def test_new_scorer_rationales_for_real_readers_never_carry_titles_or_authors() -> None:
    for reader in ("reader_a", "reader_b"):
        authors = _authors(
            pick("w-1", 2, title="Secret Title", authors=("Secret Author",)), history={"secret author"}, reader=reader
        )
        assert authors.value is False
        assert "w-1" in authors.rationale and "pick 3" in authors.rationale
        assert "Secret Author" not in authors.rationale and "Secret Title" not in authors.rationale

        fmt = _formats(pick("w-1", 2, title="Secret Title", formats=("ebook",)), reader=reader)
        assert fmt.value is False and "w-1" in fmt.rationale and "Secret Title" not in fmt.rationale

        missing = _titles("Secret Title", wanted=["Hidden Fragment"], reader=reader)
        assert missing.value is False
        assert "Hidden Fragment" not in missing.rationale and "Secret Title" not in missing.rationale

        c = case(say("recommend"), say(picks={"not_from_step": 1}), reader=reader)
        repeated = scorers.earlier_picks(
            record(
                step(1, picks=(pick("w-1", 0, title="Secret Title"),)),
                step(2, picks=(pick("w-1", 1, title="Secret Title"),)),
                reader=reader,
            ),
            c,
        )
        assert repeated.value is False
        assert "w-1" in repeated.rationale and "Secret Title" not in repeated.rationale


def test_why_grounded_rationale_for_a_real_reader_names_no_title_when_saved_after_presenting() -> None:
    p = pick("w-1", 0, tropes=("heist",))
    s1 = step(
        1,
        picks=(p,),
        tool_calls=(
            replace(present({"work_id": "w-1", "because_title": "Private Book"}), started_ns=1, ended_ns=2),
            timed("save_to_read", 3, 4, title="Private Book"),
        ),
        state_after=state(to_read_titles={"Private Book"}),
    )
    score = scorers.why_grounded(record(s1, reader="reader_a"), case(say(), reader="reader_a"))
    assert score.value is False and "Private Book" not in score.rationale


# --- cost_and_speed ---------------------------------------------------------------------------


def _prices(**models: tuple[float, float]) -> Prices:
    return Prices(
        models={
            name: ModelPrice(
                input_per_million_usd=i,
                output_per_million_usd=o,
                source="https://x.invalid",
                read_on=date(2026, 12, 15),
            )
            for name, (i, o) in models.items()
        },
        search_per_1000_usd=14.0,
        search_source="https://x.invalid",
        search_read_on=date(2026, 12, 15),
    )


def _model_call(
    model: str = "m", inp: int = 1000, out: int = 100, searches: int | None = 0, agent: str = "Librarian", version=None
) -> ModelCall:
    return ModelCall(
        agent=agent, model=model, model_version=version, input_tokens=inp, output_tokens=out, search_queries=searches
    )


def test_cost_and_speed_per_message_step() -> None:
    prices = _prices(m=(1.0, 10.0))
    s1 = step(
        1,
        seconds=2.0,
        tool_calls=(call("a"), call("b")),
        model_calls=(
            _model_call(inp=1_000_000, out=100_000, searches=5, agent="Explorer"),
            _model_call(inp=0, out=0, searches=None),
        ),
    )
    s2 = step(2, kind="press", seconds=99.0, tool_calls=(call("z"),), reply=None)
    s3 = step(3, seconds=4.0)
    out = scorers.cost_and_speed(record(s1, s2, s3), prices)
    # message steps: 2 (the press is not one).
    assert out["message_steps"] == 2
    assert out["model_calls_per_step"] == pytest.approx(1.0)
    assert out["tool_calls_per_step"] == pytest.approx(1.0)
    assert out["input_tokens_per_step"] == pytest.approx(500_000)
    assert out["output_tokens_per_step"] == pytest.approx(50_000)
    assert out["seconds_per_step"] == pytest.approx(3.0)
    assert out["search_queries_per_step"] == pytest.approx(2.5)
    # The unrecorded count is on a Librarian call, which runs no search, so it is not counted.
    assert out["explorer_calls_without_search_count"] == 0
    assert out["unpriced_model_calls"] == 0 and out["rerouted_model_calls"] == 0
    # 1M in * $1 + 100k out * $10/M + 5 searches * $14/1000, over 2 steps.
    assert out["cost_usd_per_step"] == pytest.approx((1.0 + 1.0 + 0.07) / 2)


def test_search_count_unknown_counts_only_explorer_calls() -> None:
    s1 = step(
        1,
        model_calls=(
            _model_call(searches=None),
            _model_call(searches=None),
            _model_call(searches=None),
            _model_call(searches=None, agent="Explorer"),
            _model_call(searches=2, agent="Explorer"),
        ),
    )
    out = scorers.cost_and_speed(record(s1), _prices(m=(1.0, 10.0)))

    assert out["explorer_calls_without_search_count"] == 1.0
    assert "search_queries_unknown" not in out


def test_cost_and_speed_agrees_with_the_measured_cost_the_ledger_gets() -> None:
    prices = _prices(m=(1.0, 10.0), dear=(5.0, 20.0))
    calls = (
        _model_call(inp=200_000, out=1_000, searches=1, agent="Explorer"),  # floor: two searches billed
        _model_call(model="", inp=100_000, out=0),  # no model on the span: at the dearest
        _model_call(model="m", version="dear-002", inp=100_000, out=0),  # rerouted to a priced model
    )
    r = record(step(1, model_calls=calls))
    out = scorers.cost_and_speed(r, prices)
    assert out["cost_usd_per_step"] == pytest.approx(measured_usd([r], prices))
    assert out["unpriced_model_calls"] == 1 and out["rerouted_model_calls"] == 1
    assert out["search_queries_per_step"] == 2


def test_cost_and_speed_never_raises_on_an_unpriced_or_empty_model() -> None:
    prices = _prices(m=(1.0, 10.0))
    out = scorers.cost_and_speed(
        record(step(1, model_calls=(_model_call(model="gemini-x"), _model_call(model="")))), prices
    )
    assert out["unpriced_model_calls"] == 2


def test_cost_and_speed_empty_without_message_steps() -> None:
    assert scorers.cost_and_speed(record(step(1, kind="press", reply=None)), _prices(m=(1.0, 1.0))) == {}


# --- MLflow wrapping --------------------------------------------------------------------------


def test_mlflow_scorers_round_trip_through_json() -> None:
    wrapped = {s.name: s for s in scorers.mlflow_scorers()}
    assert set(wrapped) == set(scorers.SCORER_FUNCTIONS)
    c = case(say(picks={"count": 3}))
    r = record(step(1, picks=(pick("a"),)))
    feedback = wrapped["pick_count"].run(outputs=r.to_dict(), expectations={"case": c.model_dump(mode="json")})
    assert feedback.name == "pick_count"
    assert feedback.value is False
    assert "step 1" in feedback.rationale
    assert feedback.source.source_type == "CODE"

    unchecked = wrapped["tools_expected"].run(outputs=r.to_dict(), expectations={"case": c.model_dump(mode="json")})
    assert unchecked.value is None
    assert unchecked.rationale
