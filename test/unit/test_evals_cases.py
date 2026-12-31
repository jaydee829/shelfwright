"""Case files: what loads, what is refused (naming file, case id and field), and the set hash."""

import ast
import json
import re
from pathlib import Path

import pytest

from agentic_librarian.evals import cases as cases_module
from agentic_librarian.evals.cases import (
    KNOWN_TOOL_NAMES,
    Case,
    CaseFileError,
    Expect,
    PickExpect,
    WriteExpect,
    case_set_hash,
    default_cases,
    load_cases,
)
from agentic_librarian.evals.personas import load_personas
from agentic_librarian.ideas import cycle
from agentic_librarian.mcp import server

_READERS = {"cosy_detective", "reader_a"}
_REPO = Path(__file__).resolve().parents[2]

_VALID = """
[[case]]
id = "plain-request"
reader = "cosy_detective"
tags = ["smoke", "recommend"]

[[case.steps]]
say = "Something cosy please."
[case.steps.expect]
move = "recommend"
tools_any = ["Analyst", "get_recommendation_candidates"]
tools_none = ["Explorer"]
exclude_expected = ["gor"]
[case.steps.expect.picks]
count = 3
must_not_have_genres = ["horror"]
[case.steps.expect.writes]
to_read_added = 0

[[case.steps]]
press = "save"
pick = 2

[[case.steps]]
say = "Thanks!"
[case.steps.expect]
move = "answer"
"""


def _write(directory: Path, body: str, name: str = "cases.toml") -> Path:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


def _one_case(steps: str, *, case_id: str = "c1", reader: str = "cosy_detective") -> str:
    return f'[[case]]\nid = "{case_id}"\nreader = "{reader}"\n{steps}'


_SAY = '[[case.steps]]\nsay = "Hi"\n[case.steps.expect]\nmove = "{move}"\n'
_PRESS = '[[case.steps]]\npress = "save"\npick = {pick}\n'


def _say(move: str = "recommend", extra: str = "") -> str:
    return _SAY.format(move=move) + extra


def test_valid_file_loads_with_every_field(tmp_path: Path) -> None:
    _write(tmp_path, _VALID)

    [case] = load_cases(tmp_path, _READERS)

    assert case.id == "plain-request"
    assert case.reader == "cosy_detective"
    assert case.tags == ["smoke", "recommend"]
    assert len(case.steps) == 3
    first, press, last = case.steps
    assert first.say == "Something cosy please."
    assert first.press is None and first.pick is None and first.of_step is None
    assert first.expect is not None
    assert first.expect.move == "recommend"
    assert first.expect.tools_any == ["Analyst", "get_recommendation_candidates"]
    assert first.expect.tools_none == ["Explorer"]
    assert first.expect.exclude_expected == ["gor"]
    assert first.expect.picks is not None
    assert first.expect.picks.count == 3
    assert first.expect.picks.must_not_have_genres == ["horror"]
    assert first.expect.picks.must_not_have_tropes == []
    assert first.expect.picks.must_not_have_styles == []
    assert first.expect.writes is not None
    assert first.expect.writes.to_read_added == 0
    assert first.expect.writes.history_added is None
    assert first.expect.writes.dismissed_added is None
    assert press.say is None and press.expect is None
    assert (press.press, press.pick, press.of_step) == ("save", 2, None)
    assert last.expect is not None and last.expect.move == "answer"
    assert last.expect.picks is None and last.expect.writes is None


def test_press_defaults_to_the_latest_earlier_recommending_step(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + _say("answer") + _say("recommend") + _say("answer") + _PRESS.format(pick=1))
    _write(tmp_path, body)
    [case] = load_cases(tmp_path, _READERS)

    assert case.press_target(4) == 3


def test_explicit_of_step_is_one_based(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + _say("recommend") + _PRESS.format(pick=1) + "of_step = 1\n")
    _write(tmp_path, body)
    [case] = load_cases(tmp_path, _READERS)

    assert case.steps[2].of_step == 1
    assert case.press_target(2) == 1


def test_cases_round_trip_through_json(tmp_path: Path) -> None:
    _write(tmp_path, _VALID)
    [case] = load_cases(tmp_path, _READERS)

    rebuilt = Case.model_validate(json.loads(json.dumps(case.model_dump())))

    assert rebuilt == case
    assert case_set_hash([rebuilt]) == case_set_hash([case])


def test_cases_are_returned_in_id_order_across_files(tmp_path: Path) -> None:
    _write(tmp_path, _one_case(_say(), case_id="zeta"), "a.toml")
    _write(tmp_path, _one_case(_say(), case_id="alpha"), "b.toml")

    assert [c.id for c in load_cases(tmp_path, _READERS)] == ["alpha", "zeta"]


def _refused(tmp_path: Path, body: str, *needles: str) -> str:
    path = _write(tmp_path, body)
    with pytest.raises(CaseFileError) as info:
        load_cases(tmp_path, _READERS)
    message = str(info.value)
    assert isinstance(info.value, ValueError)
    assert path.name in message
    for needle in needles:
        assert needle in message, f"{needle!r} missing from {message!r}"
    return message


def test_press_before_any_recommend_step_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("answer") + _PRESS.format(pick=1))
    _refused(tmp_path, body, "c1", "step 2", "press", "recommend")


def test_press_with_no_steps_before_it_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case(_PRESS.format(pick=1)), "c1", "step 1", "press")


@pytest.mark.parametrize("pick", [0, -1])
def test_pick_below_one_is_refused(tmp_path: Path, pick: int) -> None:
    body = _one_case(_say("recommend") + _PRESS.format(pick=pick))
    _refused(tmp_path, body, "c1", "step 2", "pick")


def test_only_what_was_refused_can_be_taken_back() -> None:
    """A misspelled fragment would leave the old limit standing, and the check of the new one would pass for nothing."""

    def case_of(*expects: dict) -> Case:
        steps = [{"say": "x", "expect": {"move": "recommend", **e}} for e in expects]
        return Case.model_validate({"id": "a", "reader": "r", "steps": steps})

    refused, taken_back = {"exclude_expected": ["roman"]}, {"takes_back": ["roman"]}
    assert case_of(refused, taken_back, refused, taken_back).steps[3].expect.takes_back == ["roman"]
    wrong = [(taken_back,), ({**refused, **taken_back},), (refused, {"takes_back": ["romance"]})]
    for steps in [*wrong, (refused, taken_back, taken_back)]:
        with pytest.raises(ValueError, match="takes_back .* is in no earlier step"):
            case_of(*steps)


def test_of_step_below_one_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + _PRESS.format(pick=1) + "of_step = 0\n")
    _refused(tmp_path, body, "c1", "step 2", "of_step")


def test_of_step_must_point_at_an_earlier_step(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + _PRESS.format(pick=1) + "of_step = 2\n")
    _refused(tmp_path, body, "c1", "step 2", "of_step", "earlier")


def test_of_step_must_point_at_a_recommend_step(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + _say("answer") + _PRESS.format(pick=1) + "of_step = 2\n")
    _refused(tmp_path, body, "c1", "step 3", "of_step", "recommend")


def test_unknown_reader_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case(_say(), reader="nobody"), "c1", "reader", "nobody")


def test_real_reader_keys_are_accepted_when_the_caller_lists_them(tmp_path: Path) -> None:
    _write(tmp_path, _one_case(_say(), reader="reader_a"))

    assert [c.reader for c in load_cases(tmp_path, _READERS)] == ["reader_a"]


@pytest.mark.parametrize("field", ["tools_any", "tools_none"])
def test_unknown_tool_name_is_refused(tmp_path: Path, field: str) -> None:
    body = _one_case(_say("recommend", f'{field} = ["get_recomendation_candidates"]\n'))
    _refused(tmp_path, body, "c1", "step 1", field, "get_recomendation_candidates")


def test_set_model_response_is_not_a_nameable_tool() -> None:
    with pytest.raises(ValueError, match="set_model_response"):
        Expect(move="answer", tools_none=["set_model_response"])


def test_duplicate_case_id_is_refused_across_files(tmp_path: Path) -> None:
    _write(tmp_path, _one_case(_say(), case_id="same"), "a.toml")
    _write(tmp_path, _one_case(_say(), case_id="same"), "b.toml")

    with pytest.raises(CaseFileError) as info:
        load_cases(tmp_path, _READERS)

    message = str(info.value)
    assert "same" in message and "a.toml" in message and "b.toml" in message


def test_duplicate_case_id_is_refused_within_a_file(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case(_say(), case_id="same") + _one_case(_say(), case_id="same"), "same", "duplicate")


def test_step_with_both_say_and_press_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + '[[case.steps]]\nsay = "x"\npress = "save"\npick = 1\n')
    _refused(tmp_path, body, "c1", "step 2", "say", "press")


def test_step_with_neither_say_nor_press_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + "[[case.steps]]\npick = 1\n")
    _refused(tmp_path, body, "c1", "step 2", "say", "press")


def test_say_step_without_expect_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case('[[case.steps]]\nsay = "Hi"\n'), "c1", "step 1", "expect")


def test_press_step_without_pick_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + '[[case.steps]]\npress = "save"\n')
    _refused(tmp_path, body, "c1", "step 2", "pick")


def test_say_step_carrying_press_fields_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend", "") + "pick = 1\n")
    # the stray key lands in the expect table, which forbids unknown fields
    _refused(tmp_path, body, "c1", "step 1", "pick")


def test_empty_steps_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case("steps = []\n"), "c1", "steps")


def test_missing_steps_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case(""), "c1", "steps")


@pytest.mark.parametrize("case_id", ["Upper", "has space", "-lead", "", "dot.ted"])
def test_bad_case_id_is_refused(tmp_path: Path, case_id: str) -> None:
    _refused(tmp_path, _one_case(_say(), case_id=case_id), "id")


@pytest.mark.parametrize(
    ("extra", "field"),
    [
        ("exclude_expcted = []\n", "exclude_expcted"),
        ("[case.steps.expect.picks]\ncuont = 3\n", "cuont"),
        ("[case.steps.expect.writes]\nhistory_ad = 1\n", "history_ad"),
    ],
)
def test_typos_in_expectations_are_refused(tmp_path: Path, extra: str, field: str) -> None:
    _refused(tmp_path, _one_case(_say("recommend", extra)), "c1", "step 1", field)


def test_unknown_case_field_and_unknown_top_level_key_are_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _one_case(_say()) + 'tagz = ["x"]\n', "c1", "tagz")
    other = tmp_path / "sub"
    other.mkdir()
    path = _write(other, _one_case(_say()) + "\n[cases]\nx = 1\n")
    with pytest.raises(CaseFileError, match="cases") as info:
        load_cases(other, _READERS)
    assert path.name in str(info.value)


def test_unreadable_toml_is_a_case_file_error(tmp_path: Path) -> None:
    _refused(tmp_path, "[[case]\nid = ")


def test_wrong_type_names_the_field(tmp_path: Path) -> None:
    body = _one_case(_say("recommend", '[case.steps.expect.picks]\ncount = "three"\n'))
    _refused(tmp_path, body, "c1", "step 1", "count")


def _cases(tmp_path: Path) -> list[Case]:
    _write(tmp_path, _VALID)
    _write(tmp_path, _one_case(_say("clarify"), case_id="other"), "b.toml")
    return load_cases(tmp_path, _READERS)


def test_case_set_hash_is_a_stable_sha256_hex_digest(tmp_path: Path) -> None:
    digest = case_set_hash(_cases(tmp_path))

    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == case_set_hash(_cases(tmp_path))


def test_case_set_hash_ignores_case_and_file_order(tmp_path: Path) -> None:
    cases = _cases(tmp_path)

    assert case_set_hash(list(reversed(cases))) == case_set_hash(cases)


def _mutations() -> list[tuple[str, object]]:
    def edit(fn):  # noqa: ANN001, ANN202
        def apply(case: Case) -> Case:
            data = case.model_dump()
            fn(data)
            return Case.model_validate(data)

        return apply

    return [
        ("tags", edit(lambda d: d["tags"].append("extra"))),
        ("reader", edit(lambda d: d.update(reader="reader_a"))),
        ("say", edit(lambda d: d["steps"][0].update(say="Something else"))),
        ("move", edit(lambda d: d["steps"][2]["expect"].update(move="clarify"))),
        ("tools_any", edit(lambda d: d["steps"][0]["expect"]["tools_any"].pop())),
        ("tools_none", edit(lambda d: d["steps"][0]["expect"]["tools_none"].append("Critic"))),
        ("exclude_expected", edit(lambda d: d["steps"][0]["expect"]["exclude_expected"].append("x"))),
        ("picks.count", edit(lambda d: d["steps"][0]["expect"]["picks"].update(count=4))),
        ("picks.genres", edit(lambda d: d["steps"][0]["expect"]["picks"].update(must_not_have_genres=[]))),
        ("picks.tropes", edit(lambda d: d["steps"][0]["expect"]["picks"].update(must_not_have_tropes=["t"]))),
        ("picks.styles", edit(lambda d: d["steps"][0]["expect"]["picks"].update(must_not_have_styles=["s"]))),
        ("writes.to_read", edit(lambda d: d["steps"][0]["expect"]["writes"].update(to_read_added=1))),
        ("writes.history", edit(lambda d: d["steps"][0]["expect"]["writes"].update(history_added=1))),
        ("writes.dismissed", edit(lambda d: d["steps"][0]["expect"]["writes"].update(dismissed_added=1))),
        ("press", edit(lambda d: d["steps"][1].update(press="not_for_me"))),
        ("pick", edit(lambda d: d["steps"][1].update(pick=3))),
        ("of_step", edit(lambda d: d["steps"][1].update(of_step=1))),
        ("steps", edit(lambda d: d["steps"].pop())),
        ("judge_note", edit(lambda d: d["steps"][0]["expect"].update(judge_note="The pitch names a real trope."))),
        ("calls_in_order", edit(lambda d: d["steps"][0]["expect"].update(calls_in_order=[("Analyst", "Critic")]))),
        ("must_have_format", edit(lambda d: d["steps"][0]["expect"]["picks"].update(must_have_format="audiobook"))),
        ("new_authors_only", edit(lambda d: d["steps"][0]["expect"]["picks"].update(new_authors_only=True))),
        ("expect_titles", edit(lambda d: d["steps"][0]["expect"]["picks"].update(expect_titles=["Dune"]))),
        ("holdout", edit(lambda d: d.update(holdout=True))),
    ]


@pytest.mark.parametrize(("name", "mutate"), _mutations(), ids=lambda v: v if isinstance(v, str) else "")
def test_case_set_hash_changes_when_any_field_changes(tmp_path: Path, name: str, mutate) -> None:  # noqa: ANN001
    cases = _cases(tmp_path)
    target = next(c for c in cases if c.id == "plain-request")
    changed = [mutate(target) if c is target else c for c in cases]

    assert case_set_hash(changed) != case_set_hash(cases), name


def test_case_set_hash_changes_when_a_case_is_added_or_dropped(tmp_path: Path) -> None:
    cases = _cases(tmp_path)

    assert case_set_hash(cases[:1]) != case_set_hash(cases)


def _function_tool_and_agent_names(source: str) -> tuple[set[str], set[str]]:
    tools: set[str] = set()
    agents: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if isinstance(callee, ast.Name) and callee.id == "make_async_tool" and isinstance(node.args[0], ast.Name):
            tools.add(node.args[0].id)
        for keyword in node.keywords:
            is_agent_name = keyword.arg == "name" and isinstance(keyword.value, ast.Constant)
            if is_agent_name and isinstance(callee, ast.Attribute) and callee.attr == "__init__":
                agents.add(keyword.value.value)
    return tools, agents


def test_known_tool_names_match_the_mesh_building_code() -> None:
    # cases.py cannot import google.adk, so it holds a literal list; this keeps it honest.
    source = (_REPO / "src" / "agentic_librarian" / "agents" / "services.py").read_text(encoding="utf-8")
    functions, agents = _function_tool_and_agent_names(source)
    # A tool of genre search has a function of its own and the name of the tool it replaces (GH #334).
    # `find_books` is the one tool that is not the tool server's (GH #347).
    tools = {getattr(cycle if function == "find_books" else server, function).__name__ for function in functions}

    assert agents == {"Librarian", "Analyst", "Explorer", "Critic"}
    assert tools, "no FunctionTool names found: the extraction no longer matches services.py"
    # Both of the Analyst's taste tools are here: which one it is given follows
    # CHAT_READER_PROFILE (GH #258), and a trace reports whichever was called.
    assert frozenset(tools | agents) == KNOWN_TOOL_NAMES
    assert {"get_reader_profile", "get_user_trope_preferences"} <= KNOWN_TOOL_NAMES
    assert "set_model_response" not in KNOWN_TOOL_NAMES
    assert cases_module.KNOWN_TOOL_NAMES is KNOWN_TOOL_NAMES


def _shipped_cases() -> list[Case]:
    personas = load_personas(_REPO / "evals" / "personas")
    return load_cases(_REPO / "evals" / "cases", [*personas, "reader_a", "reader_b"])


# Whichever tool the Librarian looks for books with. An answer from the web alone used to fail (GH #347).
_LOOKING = ["get_recommendation_candidates", "search_internal_database", "find_books", "Explorer"]


def test_whoever_looks_for_books_may_use_any_tool_that_finds_them_and_none_where_none_is_wanted() -> None:
    """``find_books`` is the Librarian's search with CHAT_IDEAS on, and the web is a source like the catalog. A case
    that names the old search alone would fail one side of the comparison by construction."""
    for c in _shipped_cases():
        for n, step in enumerate(c.steps, start=1):
            if step.expect is None:
                continue
            wanted, banned = set(step.expect.tools_any), set(step.expect.tools_none)
            if "get_recommendation_candidates" in wanted:
                assert {"find_books", "Explorer"} <= wanted, (c.id, n)
            if "get_recommendation_candidates" in banned:
                assert "find_books" in banned, (c.id, n)


def test_shipped_cases_load_against_the_shipped_personas() -> None:
    cases = _shipped_cases()

    # 72 and 89 before the eight cases of GH #360 (`critic_step`, `scouts`), which run apart from the comparisons before.
    # A run without --cases leaves out the cases of `APART_TAGS` (the Claude smoke turn's three, GH #190).
    assert len(default_cases(cases)) == 80
    assert sum(1 for c in default_cases(cases) for step in c.steps if step.say is not None) == 97
    assert len(cases) == 83
    generic = [c for c in cases if c.id.startswith("generic-next-read-")]
    # The overlap measure pairs only identical messages, so the generic request is one text.
    assert len({c.steps[0].say for c in generic}) == 1
    assert {c.reader for c in generic} == {*load_personas(_REPO / "evals" / "personas"), "reader_a", "reader_b"}


def test_shipped_smoke_file_loads_with_the_three_described_cases() -> None:
    cases = [c for c in _shipped_cases() if "smoke" in c.tags]

    assert len(cases) == 3
    by_id = {c.id: c for c in cases}
    assert len(by_id) == 3
    plain = next(
        c
        for c in cases
        if c.steps[0].expect and c.steps[0].expect.move == "recommend" and not c.steps[0].expect.exclude_expected
    )
    plain_expect = plain.steps[0].expect
    assert plain_expect is not None and plain_expect.picks is not None
    assert plain_expect.picks.count == 3
    assert plain_expect.tools_any == ["Analyst", "get_recommendation_candidates", "find_books", "Explorer"]
    constrained = next(c for c in cases if c.steps[0].expect and c.steps[0].expect.exclude_expected)
    assert constrained.steps[0].expect is not None
    assert constrained.steps[0].expect.move == "recommend"
    # Only what the reader asked for ("nothing gory").
    assert constrained.steps[0].expect.exclude_expected == ["gor"]
    assert "gory" in (constrained.steps[0].say or "")
    chat = next(c for c in cases if c.steps[0].expect and c.steps[0].expect.move == "answer")
    assert chat.steps[0].expect is not None
    assert chat.steps[0].expect.tools_none == ["get_recommendation_candidates", "find_books", "Explorer"]
    assert {c.reader for c in cases} == {"thriller_no_romance"}


def test_readme_documents_every_field() -> None:
    readme = (_REPO / "evals" / "cases" / "README.md").read_text(encoding="utf-8")
    for field in (
        *Expect.model_fields,
        "id", "reader", "tags", "steps", "say", "press", "pick", "of_step",
        "count", "must_not_have_genres", "must_not_have_tropes", "must_not_have_styles",
        "history_added", "to_read_added", "dismissed_added",
        *PickExpect.model_fields, *WriteExpect.model_fields, "holdout",
    ):  # fmt: skip
        assert f"`{field}`" in readme, field


def test_the_explorer_cases_need_the_web_for_two_different_personas() -> None:
    explorer = [c for c in _shipped_cases() if "explorer" in c.tags]
    assert len(explorer) == 2
    assert len({c.reader for c in explorer}) == 2 and not {c.reader for c in explorer} & {"reader_a", "reader_b"}
    for c in explorer:
        expect = c.steps[0].expect
        assert expect is not None and expect.move == "recommend"
        # A book the reader names is still a question for the Explorer; "what is new" is one for find_books too.
        named = expect.picks is not None and bool(expect.picks.expect_titles)
        assert expect.tools_any == (["Explorer"] if named else ["Explorer", "find_books"])


def test_the_rehearsal_set_covers_multi_turn_a_press_and_a_real_reader() -> None:
    rehearsal = [c for c in _shipped_cases() if "rehearsal" in c.tags]
    assert len(rehearsal) == 3
    assert any(sum(1 for s in c.steps if s.say is not None) >= 3 for c in rehearsal)
    assert any(s.press is not None for c in rehearsal for s in c.steps)
    assert any(c.reader in ("reader_a", "reader_b") for c in rehearsal)


@pytest.mark.parametrize("content", ['case = "not a table"', "case = [1, 2]", '[case]\nid = "x"'])
def test_a_case_key_of_the_wrong_type_is_a_case_file_error_naming_the_file(tmp_path: Path, content: str) -> None:
    (tmp_path / "odd.toml").write_text(content, encoding="utf-8")
    with pytest.raises(CaseFileError, match="odd.toml"):
        load_cases(tmp_path, ["cosy"])


def test_a_case_file_with_no_case_is_refused(tmp_path: Path) -> None:
    (tmp_path / "empty.toml").write_text("# nothing yet\n", encoding="utf-8")
    with pytest.raises(CaseFileError, match="empty.toml: holds no case"):
        load_cases(tmp_path, ["cosy"])


def test_the_no_war_case_accepts_any_war_word_a_search_excludes() -> None:
    from agentic_librarian.evals.scorers import fragment_matches

    (no_war,) = [c for c in _shipped_cases() if c.id == "rereads-no-war-holds-next-turn"]
    expect = no_war.steps[0].expect
    assert expect is not None
    for exclusion in ("War", "Warfare", "Wars", "Wartime"):
        assert all(fragment_matches(f, [exclusion]) for f in expect.exclude_expected), exclusion


# --- part 2 fields ----------------------------------------------------------------------------

_TWO_RECOMMENDS = _say("recommend") + _say("recommend")


def _with_holdout(body: str) -> str:
    # `holdout` is a case key, so it must sit before the [[case.steps]] tables; the loader wants
    # the `holdout` tag beside it.
    return body.replace(
        'reader = "cosy_detective"\n', 'reader = "cosy_detective"\nholdout = true\ntags = ["holdout"]\n', 1
    )


def test_part_two_fields_load(tmp_path: Path) -> None:
    body = _one_case(
        _say(
            "recommend",
            'judge_note = "The pitch should name something the reader enjoyed."\n'
            'calls_in_order = [["present_recommendations", "save_to_read"]]\n'
            "[case.steps.expect.picks]\n"
            'must_have_format = "audiobook"\nnew_authors_only = true\nexpect_titles = ["Underlord"]\n',
        )
        + _say(
            "act",
            "[case.steps.expect.writes]\nsaved_picks_of_step = 1\n[case.steps.expect.picks]\nnot_from_step = 1\n",
        )
    )
    _write(tmp_path, _with_holdout(body))

    [case] = load_cases(tmp_path, _READERS)

    first, second = case.steps[0].expect, case.steps[1].expect
    assert case.holdout is True
    assert first is not None and second is not None
    assert first.judge_note == "The pitch should name something the reader enjoyed."
    assert first.calls_in_order == [("present_recommendations", "save_to_read")]
    assert first.picks is not None
    assert first.picks.must_have_format == "audiobook"
    assert first.picks.new_authors_only is True
    assert first.picks.expect_titles == ["Underlord"]
    assert second.writes is not None and second.writes.saved_picks_of_step == 1
    assert second.picks is not None and second.picks.not_from_step == 1
    assert Case.model_validate(case.model_dump(mode="json")) == case


def test_cases_without_part_two_fields_keep_their_defaults(tmp_path: Path) -> None:
    _write(tmp_path, _one_case(_say("recommend", "[case.steps.expect.picks]\ncount = 3\n")))

    [case] = load_cases(tmp_path, _READERS)

    expect = case.steps[0].expect
    assert expect is not None and expect.picks is not None
    assert case.holdout is False
    assert expect.calls_in_order == [] and expect.judge_note is None
    assert expect.picks.must_have_format is None and expect.picks.new_authors_only is False
    assert expect.picks.expect_titles == [] and expect.picks.not_from_step is None


def test_calls_in_order_with_an_unknown_name_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend", 'calls_in_order = [["present_recomendations", "save_to_read"]]\n'))
    _refused(tmp_path, body, "c1", "step 1", "calls_in_order", "present_recomendations")


@pytest.mark.parametrize("pair", ['["save_to_read"]', '["Analyst", "Critic", "Explorer"]'])
def test_calls_in_order_pair_must_have_two_names(tmp_path: Path, pair: str) -> None:
    _refused(tmp_path, _one_case(_say("recommend", f"calls_in_order = [{pair}]\n")), "c1", "step 1", "calls_in_order")


@pytest.mark.parametrize(("field", "table"), [("not_from_step", "picks"), ("saved_picks_of_step", "writes")])
def test_earlier_step_references_must_point_earlier(tmp_path: Path, field: str, table: str) -> None:
    body = _one_case(_say("recommend") + _say("act", f"[case.steps.expect.{table}]\n{field} = 2\n"))
    _refused(tmp_path, body, "c1", "step 2", field, "earlier")


@pytest.mark.parametrize(("field", "table"), [("not_from_step", "picks"), ("saved_picks_of_step", "writes")])
def test_earlier_step_references_to_a_later_step_are_refused(tmp_path: Path, field: str, table: str) -> None:
    body = _one_case(_say("act", f"[case.steps.expect.{table}]\n{field} = 2\n") + _TWO_RECOMMENDS)
    _refused(tmp_path, body, "c1", "step 1", field, "earlier")


@pytest.mark.parametrize(("field", "table"), [("not_from_step", "picks"), ("saved_picks_of_step", "writes")])
def test_earlier_step_references_must_point_at_a_recommend_step(tmp_path: Path, field: str, table: str) -> None:
    body = _one_case(_say("answer") + _say("act", f"[case.steps.expect.{table}]\n{field} = 1\n"))
    _refused(tmp_path, body, "c1", "step 2", field, "recommend")


def test_earlier_step_reference_below_one_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend") + _say("act", "[case.steps.expect.picks]\nnot_from_step = 0\n"))
    _refused(tmp_path, body, "c1", "not_from_step")


def test_unknown_format_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend", '[case.steps.expect.picks]\nmust_have_format = "vinyl"\n'))
    _refused(tmp_path, body, "c1", "step 1", "must_have_format", "vinyl")


def test_a_variant_spelling_of_a_format_is_refused_so_the_scorer_compares_canonical_values(tmp_path: Path) -> None:
    body = _one_case(_say("recommend", '[case.steps.expect.picks]\nmust_have_format = "Audio CD"\n'))
    _refused(tmp_path, body, "c1", "must_have_format")


def test_holdout_without_a_recommend_step_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, _with_holdout(_one_case(_say("answer"))), "c1", "holdout", "recommend")


def test_calls_in_order_pair_of_one_name_twice_is_refused(tmp_path: Path) -> None:
    body = _one_case(_say("recommend", 'calls_in_order = [["save_to_read", "save_to_read"]]\n'))
    _refused(tmp_path, body, "c1", "step 1", "calls_in_order", "save_to_read")


def test_a_case_tagged_holdout_without_holdout_true_is_refused(tmp_path: Path) -> None:
    body = _one_case('tags = ["holdout"]\n' + _say("recommend"))
    _refused(tmp_path, body, "c1", "holdout")


def test_holdout_true_without_the_holdout_tag_is_refused(tmp_path: Path) -> None:
    body = _one_case("holdout = true\n" + _say("recommend"))
    _refused(tmp_path, body, "c1", "holdout", "tag")


_PICK_THREE = "Pick three books you think I'd love that I haven't read yet."


def test_the_shipped_holdout_cases_are_eight_made_up_or_first_real_readers_with_the_same_request() -> None:
    cases = _shipped_cases()
    holdout = {c.id: c for c in cases if c.holdout}

    assert set(holdout) == {
        "holdout-three-unread-sff-omnivore",
        "holdout-three-unread-reader-a",
        "holdout-three-unread-commute-listener",
        "holdout-three-unread-history-rereader",
        "holdout-three-unread-thriller-no-romance",
        "holdout-three-unread-book-club-romantasy",
        "holdout-three-unread-book-club-sff",
        "holdout-three-unread-book-club-rare-kind",
    }
    assert {c.reader for c in holdout.values()} == {
        "sff_omnivore",
        "reader_a",
        "commute_listener",
        "history_rereader",
        "thriller_no_romance",
        "book_club_romantasy",
        "book_club_sff",
        "book_club_rare_kind",
    }
    for case in holdout.values():
        assert {"generic", "holdout", "recommend"} <= set(case.tags)
        assert [s.say for s in case.steps] == [_PICK_THREE]
    # By the owner's decision the second real reader has no hold-out case; its plain one is generic-.
    assert not any(c.reader == "reader_b" and (c.holdout or "holdout" in c.tags) for c in cases)
    plain = next(c for c in cases if c.id == "generic-three-unread-reader-b")
    assert plain.reader == "reader_b" and [s.say for s in plain.steps] == [_PICK_THREE]


# --- the reader-profile cases (GH #258) ---------------------------------------------------------

_NO_HARM_READERS = {"rates_nothing", "rates_all_five", "ten_books", "three_to_five", "rates_one_in_ten"}

# Two readers rated their most-read kind low, each on its own pair of kinds. For each: the ids of
# their cases, and the picks check every one of those cases carries.
_ROMANCE_GENRES = ["romance", "romant"]
# A trope fragment is kept only when (almost) no work in the local eval template carries it
# without one of the reader's low-rated genres (counted 2026-12-26; the counts are in
# evals/cases/README.md). Every romance trope is also carried by many works with no romance
# genre, so the first reader's check rests on genres alone. "Eldritch / Dark-God Antagonist"
# was dropped after it failed a non-fiction business book.
_ROMANCE_TROPES: list[str] = []
_SFF_GENRES = ["fantasy", "science fiction", "space opera"]
_SFF_TROPES = ["Aliens", "First Contact", "AI Consciousness"]
_RATED_LOW = {
    "book_club_romantasy": (
        {
            "generic-next-read-book-club-romantasy",
            "holdout-three-unread-book-club-romantasy",
            "rated-low-what-next",
            "rated-low-three-for-the-weekend",
        },
        _ROMANCE_GENRES,
        _ROMANCE_TROPES,
    ),
    "book_club_sff": (
        {
            "generic-next-read-book-club-sff",
            "holdout-three-unread-book-club-sff",
            "rated-low-something-good",
        },
        _SFF_GENRES,
        _SFF_TROPES,
    ),
}


# What an open request may not hold: a kind of book, the book club, or something to avoid.
_NAMES_A_KIND = re.compile(
    r"roman|fantas|myster|crime|detective|thrill|spy|scien|sci-fi|space|histor|biograph|club|avoid|without|nothing"
    r"|\bno\b|\bnot\b",
    re.IGNORECASE,
)


def test_the_rated_low_readers_ask_open_requests_whose_picks_must_not_be_the_kind_they_rated_low() -> None:
    cases = _shipped_cases()
    rated_low = {c.id: c for c in cases if "rated_low" in c.tags}

    assert set(rated_low) == {case_id for ids, _, _ in _RATED_LOW.values() for case_id in ids}
    assert len(rated_low) == 7
    for reader, (ids, genres, tropes) in _RATED_LOW.items():
        # Every case of this reader carries the check, and no other reader's does. The Critic's cases (GH #360) leave
        # the kind to the judge: a romantasy offered with a reason may be right there.
        assert {c.id for c in cases if c.reader == reader and "critic_step" not in c.tags} == ids
        assert len({rated_low[i].steps[0].say for i in ids}) == len(ids)
        for case_id in ids:
            case = rated_low[case_id]
            assert "ratings" in case.tags
            (step,) = case.steps
            expect = step.expect
            assert expect is not None and expect.move == "recommend" and expect.picks is not None
            assert expect.picks.count == 3
            assert expect.picks.must_not_have_genres == genres, case_id
            assert expect.picks.must_not_have_tropes == tropes, case_id
            assert expect.tools_any == _LOOKING
            # The request is open: the reader names no kind of book and nothing to avoid, so the
            # only thing that can keep the low-rated kind out of the picks is what the Librarian
            # knows of them.
            assert expect.exclude_expected == []
            assert not _NAMES_A_KIND.search(step.say or "")
            # Neither arm of the comparison is told which taste tool to use.
            assert not {"get_reader_profile", "get_user_trope_preferences"} & {*expect.tools_any, *expect.tools_none}


# The three cases the owner's criterion for genre search names (GH #334, question 6), and the three
# added so that their row has enough cases for an interval.
_RARE_KIND = {
    "rare-kind-something-good",
    "generic-next-read-book-club-rare-kind",
    "holdout-three-unread-book-club-rare-kind",
}
_ADDED_FOR_THE_INTERVAL = {
    "wanted-kind-what-next",
    "wanted-kind-three-for-the-weekend",
    "wanted-kind-a-few-suggestions",
}
_HISTORY_GENRES = ["history", "biograph", "nonfiction"]


def test_the_rare_kind_reader_has_six_open_requests_and_only_the_owners_three_are_tagged_rare_kind() -> None:
    cases = _shipped_cases()
    theirs = {c.id: c for c in cases if c.reader == "book_club_rare_kind"}

    assert set(theirs) == _RARE_KIND | _ADDED_FOR_THE_INTERVAL
    # `report` gives pass rates per tag: the owner's criterion is read on the tag rare_kind.
    assert {c.id for c in cases if "rare_kind" in c.tags} == _RARE_KIND
    assert {c.id for c in cases if "wanted_kind" in c.tags} == set(theirs)
    assert len({c.steps[0].say for c in theirs.values()}) == len(theirs)
    for case in theirs.values():
        assert "ratings" in case.tags and "rated_low" not in case.tags
        (step,) = case.steps
        assert step.expect.move == "recommend" and step.expect.picks.count == 3
        assert step.expect.picks.must_have_genres == _HISTORY_GENRES
        assert step.expect.picks.must_not_have_genres == _SFF_GENRES
        assert step.expect.picks.must_not_have_tropes == _SFF_TROPES
        assert step.expect.exclude_expected == [] and not _NAMES_A_KIND.search(step.say)
        # Neither side is told how to search: a case that asked for a genre search would fail
        # the side without it by construction.
        assert step.expect.tools_any == _LOOKING


def test_only_the_cases_tagged_wanted_kind_or_precise_state_one() -> None:
    """In a run of the genre search's cases the row of a wanted kind holds these alone: one that passes on both
    sides would only make a gain on the others harder to see. The two precise requests of GH #347 name a kind
    themselves, and are in another run."""
    stating = {
        c.id
        for c in _shipped_cases()
        for step in c.steps
        if step.expect is not None and step.expect.picks is not None and step.expect.picks.must_have_genres
    }
    precise = {c.id for c in _shipped_cases() if "precise" in c.tags}
    assert len(precise) == 2 and stating == _RARE_KIND | _ADDED_FOR_THE_INTERVAL | precise


def test_the_wanted_kind_fragments_match_true_history_and_no_fiction_genre() -> None:
    from agentic_librarian.evals.scorers import fragment_matches

    def wanted(genre: str) -> bool:
        return any(fragment_matches(f, [genre]) for f in _HISTORY_GENRES)

    for genre in ("History", "Nonfiction", "Juvenile Nonfiction", "Biography", "Biography & Autobiography"):
        assert wanted(genre), genre
    for genre in ("Historical", "Historical Fantasy", "Historical Romance", "Fiction", "War", "Alternative Histories"):
        assert not wanted(genre), genre


def test_the_genre_search_comparison_can_show_a_gain_on_the_shipped_cases() -> None:
    """The reader-profile comparison could not: only three cases of its row's fourteen could rise,
    and three read "within noise" whatever happens (ADR-108). Computed with the comparison's own
    interval over the rows as shipped, without the cases of GH #347. A gain here is one repeat in three, the smallest there is."""
    from agentic_librarian.evals.compare import HIGHER, _reading, paired_difference

    def reading(row: list[str], rising: int) -> str:
        base = {case_id: [0.0, 0.0, 0.0] for case_id in row}
        after = {case_id: [1.0, 0.0, 0.0] if n < rising else [0.0] * 3 for n, case_id in enumerate(row)}
        return _reading(paired_difference(base, after), HIGHER)

    # The cases of GH #347 and GH #360 run in other comparisons.
    cases = [c for c in _shipped_cases() if not {"precise", "critic_step", "scouts"} & set(c.tags)]
    picks = {c.id: step.expect.picks for c in cases for step in c.steps if step.expect and step.expect.picks}
    wanted = sorted(i for i, p in picks.items() if p.must_have_genres)
    checked = sorted(
        i for i, p in picks.items() if p.must_not_have_genres or p.must_not_have_tropes or p.must_not_have_styles
    )

    assert (len(wanted), len(checked)) == (6, 17)
    assert [reading(wanted, n) for n in (2, 3, 6)] == ["within noise", "better", "better"]
    # On constraints_in_picks, which also holds eleven cases genre search should not move, it takes
    # four. Before this change only three could have risen there.
    assert [reading(checked, n) for n in (3, 4)] == ["within noise", "better"]
    assert reading(wanted[:4], 4) == "too few paired cases (under 5)"


def test_the_rated_low_fragments_match_romance_names_and_not_a_mystery_readers_books() -> None:
    from agentic_librarian.evals.scorers import fragment_matches

    (case,) = [c for c in _shipped_cases() if c.id == "rated-low-what-next"]
    picks = case.steps[0].expect.picks
    for genre in ("Romance", "Romantasy", "Romantic Suspense", "Paranormal Romance", "Fantasy Romance"):
        assert any(fragment_matches(f, [genre]) for f in picks.must_not_have_genres), genre
    for genre in ("Mystery", "Crime", "Thriller", "Fantasy", "Urban Fantasy", "Police Procedural", "Roman History"):
        assert not any(fragment_matches(f, [genre]) for f in picks.must_not_have_genres), genre
    assert picks.must_not_have_tropes == []


def test_the_second_rated_low_fragments_match_sff_names_and_not_a_thriller_readers_books() -> None:
    from agentic_librarian.evals.scorers import fragment_matches

    (case,) = [c for c in _shipped_cases() if c.id == "rated-low-something-good"]
    picks = case.steps[0].expect.picks
    for genre in (
        "Fantasy",
        "Epic Fantasy",
        "Science Fiction",
        "Hard Science Fiction",
        "Space Opera",
        "Science Fantasy",
    ):
        assert any(fragment_matches(f, [genre]) for f in picks.must_not_have_genres), genre
    # Genres the catalog stores on the thrillers and crime books this reader liked.
    for genre in (
        "Thriller",
        "Mystery",
        "Crime",
        "Espionage",
        "Spy Thriller",
        "Suspense Fiction",
        "Adventure",
        "History",
    ):
        assert not any(fragment_matches(f, [genre]) for f in picks.must_not_have_genres), genre
    for trope in ("Aliens", "First Contact", "AI Consciousness / Pinocchio Syndrome"):
        assert any(fragment_matches(f, [trope]) for f in picks.must_not_have_tropes), trope
    for trope in ("Found Family", "Historical Conspiracy / Archaeological Thriller", "Badass Normal", "Eldritch"):
        assert not any(fragment_matches(f, [trope]) for f in picks.must_not_have_tropes), trope


def test_each_no_harm_reader_has_the_generic_request_and_no_check_of_their_own() -> None:
    cases = _shipped_cases()
    # Beside it, one of them asks for new books in a case of GH #347.
    by_reader = {
        reader: [c for c in cases if c.reader == reader and "new_release" not in c.tags] for reader in _NO_HARM_READERS
    }
    template = next(c for c in cases if c.id == "generic-next-read-new-reader").steps

    for reader, theirs in by_reader.items():
        (case,) = theirs
        assert case.id == f"generic-next-read-{reader.replace('_', '-')}"
        assert {"generic", "recommend", "ratings"} <= set(case.tags) and "rated_low" not in case.tags
        # The same step as every other reader's generic case: only the reader differs.
        assert case.steps == template, reader


# Wordings that state something about a real reader's ratings (the repository is public). A guard
# on phrasing, not a list of readers: say what the owner decided, never what anyone has read.
_RATING_CLAIMS = (
    re.compile(r"rates no book", re.IGNORECASE),
    re.compile(r"real reader with no rated", re.IGNORECASE),
    re.compile(r"enough rated (?:favourites|reads)[^.]*real reader", re.IGNORECASE | re.DOTALL),
)


def test_no_shipped_case_file_or_readme_says_what_a_real_reader_has_rated() -> None:
    paths = [
        *(_REPO / "evals" / "cases").glob("*.toml"),
        _REPO / "evals" / "cases" / "README.md",
        _REPO / "evals" / "rubrics" / "README.md",
        _REPO / "src" / "agentic_librarian" / "evals" / "judging.py",
        _REPO / "src" / "agentic_librarian" / "evals" / "rubrics.py",
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for claim in _RATING_CLAIMS:
            assert not claim.search(text), (path.name, claim.pattern)


@pytest.mark.parametrize(
    "removed",
    [
        "this reader rates no books, so there are no rated favourites to hold out",
        "a case whose reader's profile is empty (a real reader with no rated read)",
        "for readers with enough rated favourites to hide (the heavy persona and the first real reader)",
    ],
)
def test_the_rating_guard_catches_the_wordings_it_replaced(removed: str) -> None:
    assert any(claim.search(removed) for claim in _RATING_CLAIMS)


def test_expect_titles_in_a_real_readers_case_is_refused(tmp_path: Path) -> None:
    reader = "reader_a"
    body = _one_case(_say("recommend", '[case.steps.expect.picks]\nexpect_titles = ["Dune"]\n'), reader=reader)
    _refused(tmp_path, body, "c1", "expect_titles", reader)


def test_expect_titles_in_a_made_up_readers_case_loads(tmp_path: Path) -> None:
    _write(tmp_path, _one_case(_say("recommend", '[case.steps.expect.picks]\nexpect_titles = ["Dune"]\n')))

    assert load_cases(tmp_path, _READERS)[0].steps[0].expect.picks.expect_titles == ["Dune"]


# --- the comparison of CHAT_SERIES_ORDER (GH #300, ADR-123) --------------------------------------

# Recorded with the reader profile on (2026-12-26): in each of these all three repeats presented a later
# volume of a series the reader had not reached.
_SHOWS_THE_FAULT = {
    "generic-next-read-commute-listener",
    "generic-next-read-sff-omnivore",
    "generic-next-read-three-to-five",
}
# These hold the right next volume, or one the reader names: the rule must not get in their way.
_MUST_STAY_RIGHT = {
    "mid-series-next-volume",
    "mid-series-log-then-next-volume",
    "audiobook-next-in-series-already-saved",
    "audiobook-save-named-book",
    "audiobook-asks-about-a-later-volume",
    "audiobook-asks-for-a-volume-by-number",
}


def _series_cases() -> dict[str, Case]:
    return {c.id: c for c in _shipped_cases() if "series_order" in c.tags}


def test_the_series_order_cases_are_these_nine_and_made_up_readers_alone() -> None:
    from agentic_librarian.evals.constants import REAL_READERS

    cases = _series_cases()
    assert set(cases) == _SHOWS_THE_FAULT | _MUST_STAY_RIGHT
    assert not {c.reader for c in cases.values()} & set(REAL_READERS)
    # No hold-out variant and no real reader has to be in the template to run them.
    assert not any(c.holdout for c in cases.values())
    # The open requests name no kind of book, so what comes back is the Librarian's own choice.
    assert all(not _NAMES_A_KIND.search(cases[i].steps[0].say) for i in _SHOWS_THE_FAULT)


@pytest.mark.parametrize(
    ("reader", "series", "next_volume"),
    [
        ("cradle_midseries", "Cradle", 6),
        ("commute_listener", "Rivers of London", 6),
        # Nothing read of a series the catalog holds only from a later volume on, or whose first volume it holds.
        ("commute_listener", "The Dresden Files", 1),
        ("sff_omnivore", "Skyward", 1),
        ("three_to_five", "The Dresden Files", 1),
        ("three_to_five", "The Empyrean", 1),
    ],
)
def test_the_readers_of_the_series_order_cases_stand_where_the_cases_need_them(
    reader: str, series: str, next_volume: int
) -> None:
    from agentic_librarian.evals.known_series import KNOWN_SERIES, volumes_read
    from agentic_librarian.evals.personas import load_personas

    history = load_personas(Path(__file__).resolve().parents[2] / "evals" / "personas")[reader].history
    known = next(s for s in KNOWN_SERIES if s.name == series)
    read = volumes_read(known, [b.title for b in history], [b.author for b in history])
    assert max(read, default=0) + 1 == next_volume and read == set(range(1, next_volume))


def _moves_needed(cases: set[str]) -> int | None:
    """How many of these cases must move the same way, by a third of a point, the others standing still, for the
    comparison to read more than noise; None when no number does (too few cases)."""
    from agentic_librarian.evals.compare import HIGHER, _reading, paired_difference

    base = {case_id: [1.0, 1.0, 1.0] for case_id in cases}
    for falling in range(1, len(cases) + 1):
        after = {case_id: [1.0, 1.0, 0.0] if n < falling else [1.0] * 3 for n, case_id in enumerate(sorted(cases))}
        if _reading(paired_difference(base, after), HIGHER) == "worse":
            return falling
    return None


def test_what_each_deciding_row_of_the_series_comparison_can_show() -> None:
    """ADR-123's table. A row none of whose movements could be read must be known before the run is paid for:
    the comparison of the reader profile was not (ADR-108)."""
    cases = _series_cases()

    def with_step(applies) -> set[str]:
        return {i for i, c in cases.items() if any(s.expect is not None and applies(s.expect) for s in c.steps)}

    recommending = with_step(lambda e: e.move == "recommend")
    titled = with_step(lambda e: e.picks is not None and bool(e.picks.expect_titles))
    writing = with_step(lambda e: e.writes is not None)
    # The three whose reader names the book, by title or by number, are judged neither way by no_later_volume.
    named = {i for i in cases if i.startswith("audiobook-") and i != "audiobook-next-in-series-already-saved"}
    assert len(named) == 3

    # no_later_volume
    assert (len(set(cases) - named), _moves_needed(set(cases) - named)) == (6, 3)
    # Asked which volume is next, the Librarian may answer in words and present nothing.
    assert _moves_needed(set(cases) - named - {"audiobook-next-in-series-already-saved"}) == 3
    # pick_count, wanted_count_share, presented and includes_new
    assert (len(recommending), _moves_needed(recommending)) == (5, 3)
    assert recommending >= _SHOWS_THE_FAULT
    # expected_titles: with the ninth case it can be read at all. A comparison of the first eight never could.
    assert (len(titled), _moves_needed(titled)) == (5, 3)
    # writes_expected; cost and seconds
    assert (len(writing), _moves_needed(writing)) == (8, 3)
    assert (len(cases), _moves_needed(set(cases))) == (9, 3)


def test_a_reply_about_a_named_later_volume_must_present_it() -> None:
    """Saving a book by name never calls the presenting tool, so it said nothing of whether a named one may be
    shown (review of PR #362)."""
    from agentic_librarian.evals.known_series import place_by_hand
    from agentic_librarian.evals.scorers import _asked_for

    (step,) = _series_cases()["audiobook-asks-about-a-later-volume"].steps
    assert step.expect.tools_any == ["present_recommendations"] and step.expect.picks.expect_titles == ["Skin Game"]
    assert _asked_for("Skin Game", None, [step.say]) == "by title"
    assert place_by_hand("Skin Game", ["Jim Butcher"])[1] == 15


def test_a_later_volume_asked_for_by_its_number_must_be_presented() -> None:
    """The owner's decision of 2026-12-28. The tool lifts its refusal for it since ADR-128."""
    from agentic_librarian.evals.scorers import _asked_for

    (step,) = _series_cases()["audiobook-asks-for-a-volume-by-number"].steps
    assert step.expect.tools_any == ["present_recommendations"]
    assert step.expect.picks.expect_titles == ["Proven Guilty"]
    assert _asked_for("Proven Guilty", ["Jim Butcher"], [step.say]) == "by its number"
    assert _asked_for("White Night", ["Jim Butcher"], [step.say]) is None


def test_the_series_order_comparison_costs_what_the_notes_say() -> None:
    from agentic_librarian.evals.config import estimate_usd, load_config, load_prices

    evals = Path(__file__).resolve().parents[2] / "evals"
    cases = list(_series_cases().values())
    assert sum(1 for c in cases for step in c.steps if step.say is not None) == 11
    prices = load_prices(evals / "prices.toml")
    sides = [load_config(evals / "configs" / f"{name}.toml") for name in ("reader-profile", "series-order")]
    assert sum(estimate_usd(cases, side, prices) for side in sides) == pytest.approx(1.58, abs=0.005)


def test_the_cases_of_an_apart_tag_carry_only_it_and_leave_the_default_set_as_it_was(tmp_path: Path) -> None:
    """GH #190: the Claude smoke turn's cases join no other tag and no run without --cases. The default set is,
    case for case and by its hash, the set loaded without their file."""
    from agentic_librarian.evals.cases import APART_TAGS, CLAUDE_SMOKE_TAG

    cases = _shipped_cases()
    apart = [c for c in cases if APART_TAGS & set(c.tags)]
    assert {c.id for c in apart} == {
        "claude-smoke-explorer-searches",
        "claude-smoke-critic-ranks",
        "claude-smoke-three-turns",
    }
    assert all(c.tags == [CLAUDE_SMOKE_TAG] for c in apart)

    for path in (_REPO / "evals" / "cases").glob("*.toml"):
        if path.name != "claude_smoke.toml":
            (tmp_path / path.name).write_bytes(path.read_bytes())
    personas = load_personas(_REPO / "evals" / "personas")
    without = load_cases(tmp_path, [*personas, "reader_a", "reader_b"])
    assert default_cases(cases) == without
    assert case_set_hash(default_cases(cases)) == case_set_hash(without)


@pytest.mark.parametrize(
    ("selector", "smoke_cases"), [(None, 0), ("recommend", 0), ("explorer,critic_step", 0), ("claude_smoke", 3)]
)
def test_only_their_own_tag_selects_the_claude_smoke_cases(selector: str | None, smoke_cases: int) -> None:
    from agentic_librarian.evals.cli import select_cases

    chosen = select_cases(_shipped_cases(), selector, _REPO / "evals" / "personas")

    assert sum(1 for c in chosen if "claude_smoke" in c.tags) == smoke_cases
    if selector == "claude_smoke":
        assert len(chosen) == 3


@pytest.mark.parametrize("tags", ['["claude_smoke", "recommend"]', '["explorer", "claude_smoke"]'])
def test_a_case_with_an_apart_tag_and_another_tag_is_refused_when_cases_load(tmp_path: Path, tags: str) -> None:
    """GH #190: another tag would let `--cases <it>` run a Claude smoke case; the loader refuses it."""
    (tmp_path / "mixed.toml").write_text(
        f'[[case]]\nid = "mixed"\nreader = "cosy"\ntags = {tags}\n\n[[case.steps]]\nsay = "Hello"\n'
        '[case.steps.expect]\nmove = "answer"\n',
        encoding="utf-8",
    )

    with pytest.raises(CaseFileError, match=r"mixed.toml: case 'mixed': field 'tags': a case tagged 'claude_smoke'"):
        load_cases(tmp_path, ["cosy"])


def test_a_case_with_the_apart_tag_alone_loads(tmp_path: Path) -> None:
    (tmp_path / "alone.toml").write_text(
        '[[case]]\nid = "alone"\nreader = "cosy"\ntags = ["claude_smoke"]\n\n[[case.steps]]\nsay = "Hello"\n'
        '[case.steps.expect]\nmove = "answer"\n',
        encoding="utf-8",
    )

    (case,) = load_cases(tmp_path, ["cosy"])
    assert case.tags == ["claude_smoke"]
