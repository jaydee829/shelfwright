"""The style scout's prompts as versioned files (GH #14, ADR-079).

Three guarantees are tested here:

* The move changed no byte the model sees: every builder, on representative inputs,
  renders exactly what the Python-string builders rendered (`style_prompt_golden.json`).
* A prompt text cannot change without a version bump: the committed manifest pins a
  sha256 for every (file, version).
* Every file is loadable through importlib.resources, which is how the installed package
  (the production image is a non-editable wheel) reads them.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

import pytest

from agentic_librarian.style_vocab import discriminator, memory, prompt_store, prompts, research
from agentic_librarian.style_vocab.prompt_store import PromptFile, PromptFileError
from agentic_librarian.style_vocab.vocabulary import Entity
from agentic_librarian.trope_vocab import discriminator as trope_discriminator
from test.unit.style_prompt_cases import CASES

REPO = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((REPO / "test" / "data" / "style_prompt_golden.json").read_text(encoding="utf-8"))
PROMPT_DIR = REPO / "src" / "agentic_librarian" / "style_vocab" / "prompt_files"
# The other packages whose prompt_files/ the version guard covers (ADR-096); the style
# scout's folder is the module-level API.
OTHER_PROMPT_PACKAGES = ["agentic_librarian.agents", "agentic_librarian.scouts"]


# --- byte-identical to the Python-string builders ------------------------------------------------------


def test_every_case_has_a_golden_text_and_every_golden_text_a_case():
    assert set(CASES) == set(GOLDEN["cases"])


@pytest.mark.parametrize("case", sorted(CASES))
def test_rendered_prompt_is_byte_identical_to_the_python_builders(case):
    """A prompt that has moved on is rendered at the captured version from its retired copy
    in ``prompt_files/history/``: the old text stays reproducible byte for byte."""
    build, names = CASES[case]
    golden = GOLDEN["cases"][case]
    assert sorted(golden["prompts"]) == sorted(names)
    with prompt_store.pinned(golden["prompts"]):
        assert prompt_store.versions(names) == golden["prompts"]
        assert build() == golden["text"]


def test_every_prompt_file_is_rendered_by_some_golden_case():
    """A prompt file no case renders is a prompt the byte-identity proof does not cover."""
    covered = {name for _build, names in CASES.values() for name in names}
    assert covered == set(prompt_store.names())


# --- the files and their loader -----------------------------------------------------------------------


def test_every_prompt_file_loads_through_importlib_resources():
    folder = resources.files("agentic_librarian.style_vocab").joinpath("prompt_files")
    on_disk = sorted(entry.name[: -len(".md")] for entry in folder.iterdir() if entry.name.endswith(".md"))
    assert on_disk == sorted(prompt_store.names())
    assert len(on_disk) == 23
    for name in on_disk:
        prompt = prompt_store.load(name)
        assert prompt.name == name
        assert isinstance(prompt.version, int) and prompt.version >= 1
        assert prompt.body.strip()
        assert prompt.sha256 == prompt_store.sha256_of(folder.joinpath(f"{name}.md").read_text(encoding="utf-8"))


def test_the_names_the_code_records_are_the_files_it_renders():
    expected = {
        *research.RESEARCH_PROMPTS.values(),
        *research.RESEARCH_JSON_PROMPTS.values(),
        research.RETRY_SEARCH_PROMPT,
        research.RETRY_REVIEWS_PROMPT,
        research.NARRATION_RETRY_PROMPT,
        prompts.CLASSIFY_PROMPT,
        *memory.PROBE_PROMPTS.values(),
        memory.MEMORY_CLASSIFY_PROMPT,
        *discriminator.PROMPTS,
        *trope_discriminator.PROMPTS,
    }
    assert expected == set(prompt_store.names())
    assert set(research.RESEARCH_PROMPTS) == set(research.RESEARCH_JSON_PROMPTS) == set(Entity)
    assert set(Entity) == set(memory.PROBE_PROMPTS)


def _identity_lines(text: str) -> list[str]:
    return re.findall(r"^(?:YEAR|SERIES|SERIES_POSITION|KNOWN_WORKS|KNOWN_RECORDINGS):.*$", text, re.MULTILINE)


@pytest.mark.parametrize("entity", [Entity.WORK, Entity.AUTHOR, Entity.NARRATOR])
def test_line_format_research_and_probe_ask_for_the_same_identity_lines(entity):
    """The memory gate compares the facts of the two answers by code, so both prompts must
    ask for exactly the same lines (they used to share one constant). The preserved JSON
    prompts ask for the same facts as keys (checked below)."""
    research_lines = _identity_lines(prompt_store.load(research.RESEARCH_PROMPTS[entity]).body)
    probe_lines = _identity_lines(prompt_store.load(memory.PROBE_PROMPTS[entity]).body)
    assert research_lines and research_lines == probe_lines


@pytest.mark.parametrize("entity", [Entity.WORK, Entity.AUTHOR, Entity.NARRATOR])
def test_json_research_asks_for_a_key_for_every_identity_line_the_probe_asks_for(entity):
    """The JSON research prompt names, as keys, exactly the facts the probe's lines give."""
    probe_lines = _identity_lines(prompt_store.load(memory.PROBE_PROMPTS[entity]).body)
    wanted = sorted(line.split(":", 1)[0].lower() for line in probe_lines)
    body = prompt_store.load(research.RESEARCH_JSON_PROMPTS[entity]).body
    asked = sorted(key for key in research.IDENTITY_KEYS if f'- "{key}":' in body)
    assert wanted and asked == wanted


def _prompt(text: str, name: str = "example") -> PromptFile:
    return prompt_store.parse(name, text)


def test_front_matter_gives_the_version_and_named_values_and_the_body_is_kept_verbatim():
    prompt = _prompt('---\nversion: 3\nthing.work: one book\'s "writing"\n---\nLine {x}\n\n')
    assert prompt.version == 3
    assert prompt.values == {"thing.work": 'one book\'s "writing"'}
    assert prompt.body == "Line {x}\n\n"
    assert prompt.value("thing.work") == 'one book\'s "writing"'


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("version: 1\n---\nbody", "front matter"),
        ("---\nversion: 1\nbody with no closing line", "front matter"),
        ("---\nthing: x\n---\nbody", "version"),
        ("---\nversion: one\n---\nbody", "version"),
        ("---\nversion: 0\n---\nbody", "version"),
        ("---\nversion: 1\nversion: 2\n---\nbody", "twice"),
        ("---\nversion: 1\nnot a key line\n---\nbody", "key: value"),
        ("---\nversion: 1\n---\n", "empty"),
    ],
)
def test_a_malformed_file_is_refused_with_a_reason(text, message):
    with pytest.raises(PromptFileError, match=message):
        _prompt(text)


def test_render_substitutes_once_and_leaves_other_braces_alone():
    prompt = _prompt('---\nversion: 1\n---\n"{title}" by {authors}: {"json": [1]} {} { spaced } {Upper}\n')
    rendered = prompt.render(title="{authors}", authors="A {title}")
    # A value that looks like a placeholder is not substituted again.
    assert rendered == '"{authors}" by A {title}: {"json": [1]} {} { spaced } {Upper}\n'


@pytest.mark.parametrize(
    ("values", "message"),
    [({"title": "x"}, "authors"), ({"title": "x", "authors": "y", "extra": "z"}, "extra")],
)
def test_render_refuses_a_missing_or_an_unused_value(values, message):
    prompt = _prompt("---\nversion: 1\n---\n{title} by {authors}")
    with pytest.raises(PromptFileError, match=message):
        prompt.render(**values)


def test_a_missing_named_value_is_an_error():
    with pytest.raises(PromptFileError, match="subject.poem"):
        _prompt("---\nversion: 1\n---\nbody").value("subject.poem")


# --- the version guard --------------------------------------------------------------------------------


def test_the_committed_manifest_matches_every_prompt_file():
    """FAILS when a prompt file's text changed but its version did not. The message says
    what to do: bump `version:` in the file's front matter, then run
    `python -m agentic_librarian.style_vocab.prompt_store --update-manifest` (with
    `--package <package>` for another package's folder). Covers every prompt folder."""
    problems = prompt_store.manifest_problems(prompt_store.load_all(), prompt_store.read_manifest())
    for package in OTHER_PROMPT_PACKAGES:
        problems += prompt_store.PromptStore(package).problems()
    assert problems == [], "\n".join(problems)


def test_every_retired_copy_is_the_text_that_shipped_under_its_version():
    """A retired copy in history/ must hash to the manifest's pin for its version, so the
    old text a golden case renders is provably the one scout records name."""
    manifest = prompt_store.read_manifest()
    problems = prompt_store.history_problems(prompt_store.load_history(), prompt_store.load_all(), manifest)
    assert problems == [], "\n".join(problems)


def test_every_superseded_version_of_a_current_prompt_has_a_retired_copy():
    """Each version below a prompt's current one that the manifest pins is kept in history/."""
    retired = {(prompt.name, prompt.version) for prompt in prompt_store.load_history()}
    manifest = prompt_store.read_manifest()
    for prompt in prompt_store.load_all():
        for version in manifest.get(prompt.name, {}):
            if int(version) < prompt.version:
                assert (prompt.name, int(version)) in retired
    for package in OTHER_PROMPT_PACKAGES:
        store = prompt_store.PromptStore(package)
        retired = {(prompt.name, prompt.version) for prompt in store.load_history()}
        manifest = store.read_manifest()
        for prompt in store.load_all():
            for version in manifest.get(prompt.name, {}):
                if int(version) < prompt.version:
                    assert (prompt.name, int(version)) in retired, package


@pytest.fixture
def prompt_folder(tmp_path, monkeypatch):
    """A prompt folder of its own: `greet` at version 2 with version 1 retired, `other` at 1."""
    (tmp_path / "history").mkdir()
    (tmp_path / "greet.md").write_text("---\nversion: 2\n---\nHello, {name}!\n", encoding="utf-8")
    (tmp_path / "history" / "greet.v1.md").write_text("---\nversion: 1\n---\nHi {name}.\n", encoding="utf-8")
    (tmp_path / "other.md").write_text("---\nversion: 1\n---\nOther.\n", encoding="utf-8")
    monkeypatch.setattr(prompt_store, "_folder", lambda: tmp_path)
    prompt_store.names.cache_clear()
    prompt_store._load.cache_clear()
    yield tmp_path
    prompt_store.names.cache_clear()
    prompt_store._load.cache_clear()


def test_a_retired_version_loads_from_history_and_pinning_renders_it(prompt_folder):
    current, retired = prompt_store.load("greet"), prompt_store.load("greet", 1)
    assert (current.version, current.render(name="Ann")) == (2, "Hello, Ann!\n")
    assert (retired.version, retired.render(name="Ann")) == (1, "Hi Ann.\n")
    assert [(p.name, p.version) for p in prompt_store.load_history()] == [("greet", 1)]
    with prompt_store.pinned({"greet": 1}):
        assert prompt_store.load("greet") == retired
        assert prompt_store.versions(["greet", "other"]) == {"greet": 1, "other": 1}
        # Nested pins add to the outer ones and restore them on the way out.
        with prompt_store.pinned({"other": 1}):
            assert prompt_store.load("greet") == retired
        assert prompt_store.load("greet") == retired
    assert prompt_store.load("greet") == current
    assert prompt_store.load("greet", 2) == current


@pytest.mark.parametrize(
    ("file_name", "text", "message"),
    [
        ("greet-old.md", "---\nversion: 1\n---\nx\n", "not named"),
        ("greet.v3.md", "---\nversion: 1\n---\nx\n", "says it is version 1"),
    ],
)
def test_a_misnamed_retired_copy_is_refused(prompt_folder, file_name, text, message):
    (prompt_folder / "history" / file_name).write_text(text, encoding="utf-8")
    with pytest.raises(PromptFileError, match=message):
        prompt_store.load_history()


def test_with_no_history_folder_there_is_no_retired_version(prompt_folder):
    for entry in (prompt_folder / "history").iterdir():
        entry.unlink()
    (prompt_folder / "history").rmdir()
    assert prompt_store.load_history() == []
    with pytest.raises(PromptFileError, match="greet version 1 has no file"):
        prompt_store.load("greet", 1)


def test_a_version_with_no_file_is_refused():
    with pytest.raises(PromptFileError, match="research_work version 99"):
        prompt_store.load("research_work", 99)


def _retired(name: str, version: int, body: str) -> PromptFile:
    return prompt_store.parse(name, f"---\nversion: {version}\n---\n{body}")


@pytest.mark.parametrize(
    ("retired", "pins", "message"),
    [
        # A retired copy that is not byte-identical to what shipped.
        (_retired("classify", 1, "edited later"), {"1": "aa", "2": "bb"}, "does not match"),
        # A retired copy of a version that never shipped.
        (_retired("classify", 1, "text"), {"2": "bb"}, "does not match"),
        # A retired copy at or above the current version.
        (
            _retired("classify", 2, "text"),
            {"1": "aa", "2": _retired("classify", 2, "text").sha256},
            "below the current",
        ),
    ],
)
def test_the_history_guard_reports_a_copy_that_is_not_what_shipped(retired, pins, message):
    current = _retired("classify", 2, "current text")
    (problem,) = prompt_store.history_problems([retired], [current], {"classify": pins})
    assert message in problem


def test_a_faithful_retired_copy_has_no_problem():
    retired, current = _retired("classify", 1, "old"), _retired("classify", 2, "new")
    manifest = {"classify": {"1": retired.sha256, "2": current.sha256}}
    assert prompt_store.history_problems([retired], [current], manifest) == []


def _file(name: str, version: int, body: str) -> PromptFile:
    return prompt_store.parse(name, f"---\nversion: {version}\n---\n{body}")


def test_a_text_change_without_a_version_bump_is_reported_with_what_to_do():
    old = _file("classify", 2, "old text")
    manifest = {"classify": {"1": "aa", "2": old.sha256}}

    (problem,) = prompt_store.manifest_problems([_file("classify", 2, "new text")], manifest)

    assert "classify.md changed but its version is still 2" in problem
    assert "version: 3" in problem
    assert "--update-manifest" in problem


@pytest.mark.parametrize(
    ("version", "manifest", "message"),
    [
        (3, {"classify": {"1": "aa", "2": "bb"}}, "--update-manifest"),  # bumped, manifest not updated
        (1, {}, "--update-manifest"),  # a new file
        (1, {"classify": {"1": "aa", "2": "bb"}}, "only go up"),  # went back to an old version
    ],
)
def test_the_guard_reports_a_version_the_manifest_does_not_pin(version, manifest, message):
    (problem,) = prompt_store.manifest_problems([_file("classify", version, "text")], manifest)
    assert message in problem


def test_an_unchanged_file_at_its_pinned_version_has_no_problem():
    current = _file("classify", 2, "text")
    assert prompt_store.manifest_problems([current], {"classify": {"1": "aa", "2": current.sha256}}) == []


def test_update_manifest_adds_a_new_version_and_keeps_the_history(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"classify": {"1": "aa"}}), encoding="utf-8")
    current = _file("classify", 2, "text")

    added = prompt_store.update_manifest([current], path)

    assert added == ["classify v2"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"classify": {"1": "aa", "2": current.sha256}}


@pytest.mark.parametrize(
    ("pinned", "message"),
    [({"classify": {"2": "something else"}}, "bump"), ({"classify": {"3": "cc"}}, "only go up")],
)
def test_update_manifest_never_repins_a_version(tmp_path, pinned, message):
    """The tool only adds (file, version) pairs: it cannot be used to make the guard pass
    for a changed text that kept its version."""
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(pinned), encoding="utf-8")

    with pytest.raises(PromptFileError, match=message):
        prompt_store.update_manifest([_file("classify", 2, "text")], path)
    assert json.loads(path.read_text(encoding="utf-8")) == pinned


# --- packaging ----------------------------------------------------------------------------------------


def test_the_prompt_files_live_inside_the_package_the_wheel_ships():
    """The production image installs the wheel (Dockerfile.api, non-editable), which ships
    every file under `packages` that git tracks. A prompt file outside the package, or a
    wheel `exclude`/`only-include` that drops `.md` files, would leave production without
    its prompts; the image workflow also loads them from the built image."""
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    wheel = pyproject.split("[tool.hatch.build.targets.wheel]", 1)[1].split("\n[", 1)[0]
    assert 'packages = ["src/agentic_librarian"]' in wheel
    assert "exclude" not in wheel and "only-include" not in wheel
    assert PROMPT_DIR.is_dir()
    assert sorted(p.stem for p in PROMPT_DIR.glob("*.md")) == sorted(prompt_store.names())
    # The image workflow checks the built image holds every prompt file; its count must move
    # with the folder (it went stale once when the preserved JSON prompts were added).
    workflow = (REPO / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")
    (count,) = re.findall(r"assert len\(files\) == (\d+)", workflow)
    assert int(count) == len(prompt_store.names())
    retired = sorted(p.name for p in (PROMPT_DIR / "history").glob("*.md"))
    assert retired == sorted(f"{p.name}.v{p.version}.md" for p in prompt_store.load_history())
    gitignore = (REPO / ".gitignore").read_text(encoding="utf-8")
    assert not re.search(r"^\*\.md$|^\*\.json$|prompt_files", gitignore, re.MULTILINE)
