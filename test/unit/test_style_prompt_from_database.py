"""The classify and memory prompts read the approved tags from the database (owner decision
2026-12-13, ADR-085), and with the seeded tags they render exactly what they rendered from
the seed constant.

The rows are built the way the migrations write them (a7b8c9d0e1f2's `seed_tag_rows`, then
d0e1f2a3b4c5's additions), so this is the proof the re-scout path is unchanged by the switch:
every prompt is compared with `test/data/style_prompt_golden.json`, whose work, author and
narrator texts were captured before this PR. The same comparison against a real migrated
database is in test/integration/test_style_vocabulary_decisions_db.py.
"""

from __future__ import annotations

import difflib
import importlib.util
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentic_librarian.style_vocab import memory, prompt_store
from agentic_librarian.style_vocab.prompts import build_classify_prompt
from agentic_librarian.style_vocab.service import vocabulary_from_rows
from agentic_librarian.style_vocab.validation import Rule, validate_scout_output
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from test.unit.style_prompt_cases import _NOTE, _subjects

REPO = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((REPO / "test" / "data" / "style_prompt_golden.json").read_text(encoding="utf-8"))
T0 = datetime(2026, 12, 12, tzinfo=UTC)


def _module(file_name: str):
    spec = importlib.util.spec_from_file_location(f"golden_{file_name[:-3]}", REPO / "alembic" / "versions" / file_name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class Row:
    id: UUID
    entity: str
    field: str
    name: str
    definition: str | None
    status: str
    alias_to: UUID | None
    scale_position: int | None
    created_at: datetime


def _rows(*, with_performance_type: bool = True) -> list[Row]:
    seed = _module("a7b8c9d0e1f2_style_tags.py")
    rows = [
        Row(
            r["id"],
            r["entity"],
            r["field"],
            r["name"],
            r["definition"],
            r["status"],
            None,
            r["scale_position"],
            T0,
        )
        for r in seed.seed_tag_rows(T0)
    ]
    if with_performance_type:
        later = _module("d0e1f2a3b4c5_performance_type_tags.py")
        changes = {name: new for name, _old, new in later.DEFINITION_CHANGES}
        rows = [
            replace(r, definition=changes[r.name]) if r.field == later.FIELD and r.name in changes else r for r in rows
        ]
        rows += [
            Row(later.tag_id(name), later.ENTITY, later.FIELD, name, definition, "approved", None, None, T0)
            for name, definition in later.TAGS
        ]
    # Rows arrive from the database in no particular order.
    return sorted(rows, key=lambda r: str(r.id))


def _classify(entity: Entity, vocabulary) -> str:
    with prompt_store.pinned(GOLDEN["cases"][f"classify/{entity.value}"]["prompts"]):
        return build_classify_prompt(entity, _NOTE, vocabulary)


def _memory(entity: Entity, vocabulary) -> str:
    with prompt_store.pinned(GOLDEN["cases"][f"memory_classify/{entity.value}/all"]["prompts"]):
        return memory.build_memory_classify_prompt(entity, _subjects()[entity], None, vocabulary)


@pytest.mark.parametrize("entity", list(Entity))
def test_the_database_vocabulary_renders_the_golden_classify_and_memory_prompts(entity):
    """THE proof: the seeded rows at head render byte for byte what the seed constant renders."""
    vocabulary = vocabulary_from_rows(_rows())
    assert _classify(entity, vocabulary) == GOLDEN["cases"][f"classify/{entity.value}"]["text"]
    assert _memory(entity, vocabulary) == GOLDEN["cases"][f"memory_classify/{entity.value}/all"]["text"]
    assert _classify(entity, vocabulary) == _classify(entity, SEED_VOCABULARY)


@pytest.mark.parametrize("entity", [Entity.WORK, Entity.AUTHOR, Entity.NARRATOR])
def test_book_and_narrator_prompts_are_what_they_were_before_this_pr(entity):
    """Nothing of PR D reaches a book or narrator prompt: the golden texts of these cases were
    captured before it, and the database at a7b8c9d0e1f2 alone renders them too."""
    assert f"classify/{entity.value}" not in GOLDEN["superseded"]["cases"]
    vocabulary = vocabulary_from_rows(_rows(with_performance_type=False))
    assert _classify(entity, vocabulary) == GOLDEN["cases"][f"classify/{entity.value}"]["text"]


@pytest.mark.parametrize(
    "case", ["classify/edition", "memory_classify/edition/all", "memory_classify/edition/no_name_subject"]
)
def test_the_edition_prompts_changed_only_in_the_performance_type_block(case):
    old = GOLDEN["superseded"]["cases"][case]["text"].splitlines()
    new = GOLDEN["cases"][case]["text"].splitlines()
    changed = [
        line[1:]
        for line in difflib.unified_diff(old, new, lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    block_start = next(i for i, line in enumerate(new) if line.startswith("performance_type ("))
    block = set(new[block_start:]) | set(
        old[next(i for i, line in enumerate(old) if line.startswith("performance_type (")) :]
    )
    assert changed and set(changed) <= block


def test_an_accepted_tag_is_offered_and_a_removed_one_is_not_and_its_alias_resolves():
    rows = _rows()
    dark = next(r for r in rows if r.field == "tone" and r.name == "Dark")
    gritty = next(r for r in rows if r.field == "tone" and r.name == "Gritty")
    cozy = Row(uuid4(), "book", "tone", "Cozy", "Comfortable and safe.", "approved", None, None, T0 + timedelta(1))
    proposed = Row(uuid4(), "book", "tone", "Spooky", None, "proposed", None, None, T0 + timedelta(1))
    removed = replace(gritty, status="rejected", alias_to=dark.id)
    vocabulary = vocabulary_from_rows([*[r for r in rows if r is not gritty], cozy, proposed, removed])

    prompt = build_classify_prompt(Entity.WORK, "a note", vocabulary)
    assert "  - Cozy: Comfortable and safe." in prompt
    # After every seeded tone tag: a later addition goes last.
    tone_block = prompt.split("tone (choose up to 3)")[1].split("\n\n")[0]
    assert tone_block.rstrip().endswith("  - Cozy: Comfortable and safe.")
    assert "Gritty" not in prompt and "Spooky" not in prompt

    result = validate_scout_output({"tone": ["Gritty", "Cozy", "Spooky"]}, Entity.WORK, vocabulary=vocabulary)
    assert result.accepted["tone"] == ["Dark", "Cozy"]
    assert result.proposed == {"tone": ["Spooky"]}


def test_a_closed_list_refuses_a_new_value_and_a_stale_proposal():
    rows = _rows()
    stale = Row(uuid4(), "edition", "performance_type", "Radio Play", None, "proposed", None, None, T0)
    vocabulary = vocabulary_from_rows([*rows, stale])
    result = validate_scout_output(
        {"performance_type": ["Dramatized", "Radio Play", "audio drama"]}, Entity.EDITION, vocabulary=vocabulary
    )
    assert result.accepted["performance_type"] == ["Dramatized"]
    assert result.proposed == {}
    assert {(r.value, r.rule) for r in result.rejections} == {
        ("Radio Play", Rule.CLOSED_FIELD),
        ("audio drama", Rule.CLOSED_FIELD),
    }


class _RecordingLLM:
    """Answers every call; records the prompts. Research answers carry a grounding record."""

    def __init__(self):
        self.prompts: list[str] = []

    def generate_with_grounding(self, prompt: str):
        from agentic_librarian.scouts.grounded_llm import GroundedAnswer

        self.prompts.append(prompt)
        note = "- Tone: cosy and gentle\nYEAR: 2019\nSERIES: none\nSERIES_POSITION: none\nVERIFIED: true\nSOURCES: 3\n"
        return GroundedAnswer(note, ("q1",), ("u1",), "present")

    def generate(self, prompt: str, grounded: bool = True) -> str:
        self.prompts.append(prompt)
        if "KNOWN:" in prompt:
            return "KNOWN: true\nYEAR: 2019\nSERIES: none\nSERIES_POSITION: none\nDETAIL: x\n"
        if prompt.startswith("Tag this book"):
            return '{"tone": ["Cozy"]}'
        return '{"pacing": "Brisk"}'


def test_the_pipeline_hands_the_database_vocabulary_to_every_prompt_and_to_the_validator():
    """The scout path end to end with a fake model: the vocabulary the caller read is the one
    the classify and memory prompts offer and the one the answers are validated against."""
    from agentic_librarian.style_vocab import pipeline
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    cozy = Row(uuid4(), "book", "tone", "Cozy", "Comfortable and safe.", "approved", None, None, T0 + timedelta(1))
    vocabulary = vocabulary_from_rows([*_rows(), cozy])
    llm = _RecordingLLM()
    scout = EvidenceStyleScout(api_key="fake", model_name="fake", llm=llm, classify_llm=llm)
    subject = pipeline.Subject(Entity.WORK, uuid4(), title="An Invented Book", authors=("Ann Author",))

    result = pipeline.scout_subject(scout, subject, vocabulary=vocabulary)

    classify_prompts = [p for p in llm.prompts if p.startswith("Below is an evidence note")]
    memory_prompts = [p for p in llm.prompts if p.startswith("Tag this book")]
    assert len(classify_prompts) == 3 and memory_prompts
    assert all("  - Cozy: Comfortable and safe." in p for p in classify_prompts + memory_prompts)
    # Memory may name only approved tags: Cozy is one, of the database's vocabulary.
    assert [(t.name, t.provenance, t.proposed) for t in result.merged.tags["tone"]] == [("Cozy", "memory", False)]
    assert [t.name for t in result.merged.tags["pacing"]] == ["Brisk"]
