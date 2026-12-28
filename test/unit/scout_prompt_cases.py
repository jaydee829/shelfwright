"""Every prompt the metadata and web-identification scouts send, for a set of inputs.

Each case drives the real scout code with a fake model that records the prompt, so a golden
digest proves what the model receives, not what a helper returns. Used by
``test_scout_prompt_files.py``; the digests there were captured from these cases on main
before the prompts moved to files (GH #14, ADR-096).
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

from agentic_librarian.scouts import web_identify
from agentic_librarian.scouts.grounded_llm import SchemaUnsupportedError
from agentic_librarian.scouts.metadata_scout import DirectKnowledgeScout, LLMTropeScout
from agentic_librarian.scouts.series_order_scout import SeriesOrderScout, Volume


class _RecordingLLM:
    """A grounded model that records each prompt and answers nothing; ``schema_refused``
    makes ``generate_json`` raise as a provider that rejects the schema does, so the scout
    sends its pre-schema prompt."""

    def __init__(self, *, schema_refused: bool = False) -> None:
        self.schema_refused = schema_refused
        self.prompts: list[str] = []

    def generate_json(self, prompt: str, schema: object, *, grounded: bool, caller: str) -> SimpleNamespace:
        self.prompts.append(prompt)
        if self.schema_refused:
            raise SchemaUnsupportedError("schema refused")
        # An answer with no valid data: the scout returns {} without reading anything else.
        return SimpleNamespace(data=None, searched=None)

    def generate(self, prompt: str, grounded: bool = False) -> str:
        self.prompts.append(prompt)
        return ""


def _sent(scout_class: type, title: object, author: object, *, schema_refused: bool) -> str:
    llm = _RecordingLLM(schema_refused=schema_refused)
    scout_class(api_key="unused", llm=llm).search(title, author)
    # Schema refused: the schema prompt was offered first, then the fallback was sent.
    assert len(llm.prompts) == (2 if schema_refused else 1)
    return llm.prompts[-1]


# (title, author): every metadata and web-identification prompt takes these two strings and
# has no conditional fragment, so the cases cover awkward values rather than branches.
NAMES: dict[str, tuple[object, object]] = {
    "plain": ("Piranesi", "Susanna Clarke"),
    "braces": ("{title} of {author} {} {{x}}", 'A {author} {"tropes": []}'),
    "quotes": ('The "Quoted" Book', "Flann O'Brien"),
    "newline": ("Line one\nLine two", "Author\n"),
    "non_ascii": ("Les Misérables — 日本語", "Émile Zola"),
    "empty": ("", ""),
    "none": (None, None),
}

# (series, authors, volumes) for the series-order question (GH #300; captured when the file
# was added, not moved: there was no f-string before it).
SERIES: dict[str, tuple[str, list[str], tuple[Volume, ...]]] = {
    "plain": (
        "Discworld - Ankh-Morpork City Watch",
        ["Terry Pratchett"],
        (Volume("1", "Guards! Guards!"), Volume("2", "Men at Arms"), Volume(None, "The Watch Companion")),
    ),
    "braces": ("{series} {books}", ["{authors}", 'A "B"'], (Volume("1.5", "{title} {}"),)),
    "non_ascii": ("Les Rougon-Macquart — 日本語", ["Émile Zola"], (Volume("1", "La Fortune des Rougon\nTwo"),)),
    "empty": ("", [], ()),
}


def _asked(name: str, authors: list[str], volumes: tuple[Volume, ...]) -> str:
    llm = _RecordingLLM()
    SeriesOrderScout(api_key="unused", llm=llm).ask(name, authors, volumes)
    assert len(llm.prompts) == 1
    return llm.prompts[0]


NOTES: dict[str, str] = {
    "plain": "Piranesi is a 2020 fantasy novel by Susanna Clarke.\nVERIFIED: true",
    "braces": '{note} {title} {"found": true} {}',
    "awkward": "Quotes \"and\" 'apostrophes'\n\n>>> <<< — Émile 日本語\n",
    "empty": "",
}


def _cases() -> dict[str, Callable[[], str]]:
    cases: dict[str, Callable[[], str]] = {}
    for key, (title, author) in NAMES.items():
        cases[f"audiobook_facts/{key}"] = lambda t=title, a=author: _sent(
            DirectKnowledgeScout, t, a, schema_refused=False
        )
        cases[f"audiobook_facts_json/{key}"] = lambda t=title, a=author: _sent(
            DirectKnowledgeScout, t, a, schema_refused=True
        )
        cases[f"tropes/{key}"] = lambda t=title, a=author: _sent(LLMTropeScout, t, a, schema_refused=False)
        cases[f"tropes_json/{key}"] = lambda t=title, a=author: _sent(LLMTropeScout, t, a, schema_refused=True)
        cases[f"web_research/{key}"] = lambda t=title, a=author: web_identify.research_prompt(t, a)
        cases[f"web_retry/{key}"] = lambda t=title, a=author: web_identify.retry_prompt(t, a)
    for key, note in NOTES.items():
        cases[f"web_extraction/{key}"] = lambda n=note: web_identify.extraction_prompt(n)
    for key, (name, authors, volumes) in SERIES.items():
        cases[f"series_order/{key}"] = lambda n=name, a=authors, v=volumes: _asked(n, a, v)
    return cases


CASES = _cases()
