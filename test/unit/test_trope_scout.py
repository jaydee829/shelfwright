import json

import pytest
from pydantic import ValidationError

from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.scouts.grounded_llm import RECORD_EMPTY, RECORD_PRESENT, SchemaUnsupportedError, StructuredAnswer
from agentic_librarian.scouts.metadata_scout import LLMTropeScout
from agentic_librarian.scouts.schemas import TropeList


class _FakeLLM:
    """A GroundedLLM that validates its canned text against the schema it is asked for, as the
    real providers do; ``searched`` is what the provider reports about the search tool."""

    def __init__(self, text: str, searched: bool | None = True, schema_error: Exception | None = None):
        self._text = text
        self._searched = searched
        self._schema_error = schema_error
        self.json_calls: list[dict] = []
        self.generate_calls: list[dict] = []

    def generate(self, prompt: str, grounded: bool = True) -> str:
        self.generate_calls.append({"prompt": prompt, "grounded": grounded})
        return self._text

    def generate_json(self, prompt, schema, grounded=True, caller="grounded_llm.generate_json"):
        self.json_calls.append({"prompt": prompt, "schema": schema, "grounded": grounded, "caller": caller})
        if self._schema_error is not None:
            raise self._schema_error
        try:
            data = schema.model_validate_json(json_payload(self._text))
        except ValidationError:
            data = None
        record = RECORD_PRESENT if self._searched else RECORD_EMPTY
        return StructuredAnswer(data, self._searched, ("q",) if self._searched else (), (), record, self._text)


_FOUND_FAMILY = {
    "trope_name": "Found Family",
    "description": "A group of people who are not related by blood but form a deep familial bond.",
    "relevance_score": 0.9,
    "justification": "The crew of the Rocinante forms a tight-knit family unit throughout the series.",
}


def _payload(*tropes: dict) -> str:
    return json.dumps({"tropes": list(tropes)})


def test_llm_trope_scout():
    scout = LLMTropeScout(api_key="fake-key", llm=_FakeLLM(_payload(_FOUND_FAMILY)))
    res = scout.search("Leviathan Wakes", "James S.A. Corey")
    assert "tropes" in res
    assert len(res["tropes"]) == 1
    assert res["tropes"][0]["trope_name"] == "Found Family"
    assert res["tropes"][0]["relevance_score"] == 0.9


def test_tropes_use_schema():
    llm = _FakeLLM(_payload(_FOUND_FAMILY))
    LLMTropeScout(api_key="fake-key", llm=llm).search("Leviathan Wakes", "James S.A. Corey")

    assert len(llm.json_calls) == 1
    call = llm.json_calls[0]
    assert call["schema"] is TropeList
    assert call["caller"] == "metadata_scout.tropes"
    assert call["grounded"] is True
    assert "Leviathan Wakes" in call["prompt"] and "James S.A. Corey" in call["prompt"]
    assert "json" not in call["prompt"].lower()
    assert "cannot verify" in call["prompt"].lower()
    assert llm.generate_calls == []


def test_tropes_returned_as_dicts():
    """Persist reads each trope as a dict with these four keys."""
    second = {**_FOUND_FAMILY, "trope_name": "Space Opera Politics", "relevance_score": 0.4}
    res = LLMTropeScout(api_key="fake-key", llm=_FakeLLM(_payload(_FOUND_FAMILY, second))).search("LW", "JSAC")

    assert res == {"tropes": [_FOUND_FAMILY, second]}
    assert all(type(t) is dict for t in res["tropes"])


def test_tropes_out_of_range_score_is_rejected_by_schema():
    bad = {**_FOUND_FAMILY, "relevance_score": 1.5}
    assert LLMTropeScout(api_key="fake-key", llm=_FakeLLM(_payload(bad))).search("LW", "JSAC") == {}


def test_tropes_empty_list_is_falsy():
    """GH #98: an empty list means the model could not verify the book."""
    assert LLMTropeScout(api_key="fake-key", llm=_FakeLLM(_payload())).search("Ghost Book", "Nobody") == {}


def test_tropes_without_search_are_still_used():
    """Tropes of a well-known book are fine from memory; only the audiobook facts need a search."""
    res = LLMTropeScout(api_key="fake-key", llm=_FakeLLM(_payload(_FOUND_FAMILY), searched=False)).search("LW", "J")
    assert res == {"tropes": [_FOUND_FAMILY]}


def test_tropes_schema_unsupported_falls_back_to_prompt_json():
    llm = _FakeLLM(_payload(_FOUND_FAMILY), schema_error=SchemaUnsupportedError("gemini-x rejected the schema"))
    res = LLMTropeScout(api_key="fake-key", llm=llm).search("LW", "JSAC")

    assert res == {"tropes": [_FOUND_FAMILY]}
    assert len(llm.generate_calls) == 1
    assert llm.generate_calls[0]["grounded"] is True
    assert "json" in llm.generate_calls[0]["prompt"].lower()


def test_tropes_provider_error_propagates():
    llm = _FakeLLM(_payload(_FOUND_FAMILY), schema_error=RuntimeError("quota exceeded"))
    with pytest.raises(RuntimeError, match="quota exceeded"):
        LLMTropeScout(api_key="fake-key", llm=llm).search("LW", "JSAC")


def test_tropes_fallback_invalid_trope_is_empty():
    """The fallback validates with TropeList: one out-of-range score loses the whole answer
    (named as a follow-up in ADR-092)."""
    bad = {**_FOUND_FAMILY, "relevance_score": 1.5}
    llm = _FakeLLM(_payload(_FOUND_FAMILY, bad), schema_error=SchemaUnsupportedError("rejected"))
    assert LLMTropeScout(api_key="fake-key", llm=llm).search("LW", "JSAC") == {}
    assert len(llm.generate_calls) == 1


def test_tropes_fallback_empty_list_is_falsy():
    """GH #98 on the fallback path too."""
    llm = _FakeLLM(_payload(), schema_error=SchemaUnsupportedError("rejected"))
    assert LLMTropeScout(api_key="fake-key", llm=llm).search("Ghost Book", "Nobody") == {}
    assert len(llm.generate_calls) == 1
