"""The vocabulary prompts list exactly the seed's tags, and the new scout methods are additive."""

import json

import pytest

from agentic_librarian.scouts.metadata_scout import StyleScout
from agentic_librarian.style_vocab.prompts import (
    build_author_prompt,
    build_edition_prompt,
    build_narrator_prompt,
    build_work_prompt,
)
from agentic_librarian.style_vocab.vocabulary import SEED_FIELDS, SEED_VOCABULARY, Entity

WORK_PROMPT = build_work_prompt("The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive")
AUTHOR_PROMPT = build_author_prompt("Brandon Sanderson")
NARRATOR_PROMPT = build_narrator_prompt("Kate Reading")
EDITION_PROMPT = build_edition_prompt("The Way of Kings", ["Brandon Sanderson"], ["Kate Reading", "Michael Kramer"])
_PROMPT_BY_ENTITY = {Entity.WORK: WORK_PROMPT, Entity.NARRATOR: NARRATOR_PROMPT, Entity.EDITION: EDITION_PROMPT}
_EDITION_TAGS = [(f.name, t.name, t.definition) for f in SEED_VOCABULARY.fields_for(Entity.EDITION) for t in f.tags]

_BOOK_TAGS = [(f.name, t.name, t.definition) for f in SEED_VOCABULARY.fields_for(Entity.WORK) for t in f.tags]
_NARRATOR_TAGS = [(f.name, t.name, t.definition) for f in SEED_VOCABULARY.fields_for(Entity.NARRATOR) for t in f.tags]
_NARRATOR_ONLY = sorted(
    {t.name for f in SEED_VOCABULARY.fields_for(Entity.NARRATOR) for t in f.tags}
    - {t.name for f in SEED_VOCABULARY.fields_for(Entity.WORK) for t in f.tags}
)


class _RecordingLLM:
    def __init__(self, text: str):
        self._text = text
        self.calls: list[tuple[str, bool]] = []

    def generate(self, prompt: str, grounded: bool = True) -> str:
        self.calls.append((prompt, grounded))
        return self._text


@pytest.mark.parametrize(("field_name", "tag", "definition"), _BOOK_TAGS)
def test_work_and_author_prompts_offer_every_book_tag_with_its_definition(field_name, tag, definition):
    line = f"  - {tag}: {definition}"
    assert line in WORK_PROMPT
    assert line in AUTHOR_PROMPT


@pytest.mark.parametrize(("field_name", "tag", "definition"), _NARRATOR_TAGS)
def test_narrator_prompt_offers_every_narrator_tag_with_its_definition(field_name, tag, definition):
    assert f"  - {tag}: {definition}" in NARRATOR_PROMPT


@pytest.mark.parametrize(("field_name", "tag", "definition"), _EDITION_TAGS)
def test_edition_prompt_offers_every_edition_tag_and_names_the_recording(field_name, tag, definition):
    assert f"  - {tag}: {definition}" in EDITION_PROMPT
    assert "Narrated by: Kate Reading, Michael Kramer" in EDITION_PROMPT
    assert "consistency (" not in EDITION_PROMPT


def test_narrator_prompt_no_longer_asks_about_the_recording():
    assert "production_quality (" not in NARRATOR_PROMPT
    assert "performance_type (" not in NARRATOR_PROMPT
    assert "consistency (choose one; listed from low to high):" in NARRATOR_PROMPT


def test_scout_edition_vocab_sends_the_edition_prompt():
    llm = _RecordingLLM('{"production_quality": "Clean Audio"}')
    scout = StyleScout(api_key="fake-key", llm=llm)
    out = scout.scout_edition_vocab("The Way of Kings", ["Brandon Sanderson"], ["Kate Reading", "Michael Kramer"])
    assert out == {"production_quality": "Clean Audio"}
    assert llm.calls == [(EDITION_PROMPT, True)]


@pytest.mark.parametrize("tag", _NARRATOR_ONLY)
def test_work_prompt_offers_no_narrator_only_tag(tag):
    assert f"  - {tag}:" not in WORK_PROMPT


@pytest.mark.parametrize("style_field", SEED_FIELDS, ids=lambda f: f"{f.entities[0].value}:{f.name}")
def test_each_field_states_how_many_tags_it_takes(style_field):
    prompt = _PROMPT_BY_ENTITY[style_field.entities[0]]
    choice = "choose one; listed from low to high" if style_field.is_scale else f"choose up to {style_field.max_tags}"
    assert f"{style_field.name} ({choice}):" in prompt


@pytest.mark.parametrize("forbidden", ["baseline", "usual", "typical", "differ", "other books", "compared"])
def test_work_prompt_never_asks_for_a_comparison_with_the_author(forbidden):
    # "usually"/"than" appear only inside the rule that bans them, quoted.
    body = WORK_PROMPT.replace('"mostly", "somewhat", "usually" or "than"', "")
    assert forbidden not in body.lower()


def test_work_prompt_identifies_the_book_and_demands_strict_json():
    assert "Title: The Way of Kings" in WORK_PROMPT
    assert "Written by: Brandon Sanderson" in WORK_PROMPT
    assert "Series: The Stormlight Archive" in WORK_PROMPT
    assert "ONE raw JSON object" in WORK_PROMPT
    assert "Never write a name of any kind" in WORK_PROMPT
    assert "Do not nest objects" in WORK_PROMPT


def test_work_prompt_omits_the_series_line_when_there_is_none():
    assert "Series:" not in build_work_prompt("Piranesi", ["Susanna Clarke"])


def test_scout_work_vocab_sends_the_vocabulary_prompt_and_returns_raw_json():
    raw = {"pacing": "Brisk", "James Patterson": {"tone": ["Dark"]}}
    llm = _RecordingLLM(json.dumps(raw))
    scout = StyleScout(api_key="fake-key", llm=llm)
    out = scout.scout_work_vocab("The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive", grounded=False)
    # Returned untouched: the nested key is NOT hoisted the way _flatten_style_map would.
    assert out == raw
    assert llm.calls == [(WORK_PROMPT, False)]


def test_scout_author_and_narrator_vocab_use_their_own_prompts_and_default_to_grounded():
    llm = _RecordingLLM('{"pacing": "Brisk"}')
    scout = StyleScout(api_key="fake-key", llm=llm)
    assert scout.scout_author_vocab("Brandon Sanderson") == {"pacing": "Brisk"}
    assert scout.scout_narrator_vocab("Kate Reading") == {"pacing": "Brisk"}
    assert llm.calls == [(AUTHOR_PROMPT, True), (NARRATOR_PROMPT, True)]


@pytest.mark.parametrize("text", ["", "I could not find this book.", '["Brisk"]'])
def test_unparseable_response_returns_none(text):
    scout = StyleScout(api_key="fake-key", llm=_RecordingLLM(text))
    assert scout.scout_work_vocab("Piranesi", ["Susanna Clarke"]) is None


def test_production_search_still_uses_the_free_text_prompts():
    llm = _RecordingLLM('{"pacing": "fast"}')
    scout = StyleScout(api_key="fake-key", llm=llm)
    scout.search("Piranesi", "Susanna Clarke", narrators=["Chiwetel Ejiofor"])
    prompts = [p for p, _ in llm.calls]
    assert len(prompts) == 3
    assert all("Fields:" not in p and "choose one" not in p for p in prompts)
    assert "typical style baseline" in prompts[1]
