"""A fake evidence scout for the style write-path tests (GH #72). No model, search or
embedding call: every answer is built here from the seed vocabulary.

By default every subject gets a verified research note, the same tags from all three
classify runs (six evidence fields on a work, so it is not thin), a memory probe that
agrees with the research, and one field from memory. `behaviour` overrides that per
subject key (the title for a work or edition, the name for an author or narrator):

    "not_verified"      the research finds nothing: not enough evidence
    "no_search"         the search never fires
    "thin"              only two fields get a tag
    an Exception        the research call raises it
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace

from agentic_librarian.style_vocab.memory import MemoryProbe, parse_memory_probe
from agentic_librarian.style_vocab.research import LINES, MissedSearch, ResearchNote, parse_research_note
from agentic_librarian.style_vocab.vocabulary import Entity

# What the real scout records for a subject whose three research calls all came back with no
# grounding record (`EvidenceStyleScout._research`).
NO_SEARCH_MISSES = tuple(MissedSearch(n, "absent", LINES, 0, 0, 120) for n in (1, 2, 3))

WORK_TAGS = {
    "pacing": "Brisk",
    "prose_density": "Lean",
    "thematic_depth": "Moderate",
    "humor": "Serious",
    "tone": ["Dark"],
    "perspective": ["First-Person"],
}
NARRATOR_TAGS = {
    "pacing": "Measured",
    "voice_differentiation": "Fully Voiced",
    "gender_range": "Cross-Gender Voices",
    "consistency": "Steady",
    "accent_dialect": ["Multiple Accents"],
}
EDITION_TAGS = {"production_quality": "Clean Audio", "performance_type": ["Solo Narration"]}
CLASSIFY = {
    Entity.WORK: WORK_TAGS,
    Entity.AUTHOR: WORK_TAGS,
    Entity.NARRATOR: NARRATOR_TAGS,
    Entity.EDITION: EDITION_TAGS,
}
MEMORY_TAGS = {
    Entity.WORK: {"lexicon": "Everyday"},
    Entity.AUTHOR: {"lexicon": "Everyday"},
    Entity.NARRATOR: {"pitch_tone": ["Deep Voice"]},
    Entity.EDITION: {},
}

_FOOTERS = {
    Entity.WORK: "YEAR: 2019\nSERIES: none\nSERIES_POSITION: none\n",
    Entity.AUTHOR: "KNOWN_WORKS: First Invented Book (2015); Second Invented Book (2018)\n",
    Entity.NARRATOR: "KNOWN_RECORDINGS: First Invented Book; Second Invented Book\n",
    Entity.EDITION: "",
}


class FakeScout:
    """Thread-safe scripted scout. `calls` lists (method, subject key) in call order."""

    def __init__(
        self, behaviour: dict[str, object] | None = None, on_call: Callable[[str, str], None] | None = None
    ) -> None:
        self.behaviour = dict(behaviour or {})
        self.calls: list[tuple[str, str]] = []
        self._on_call = on_call
        self._lock = threading.Lock()
        self._subject_of_note: dict[str, str] = {}

    def _record(self, method: str, key: str) -> None:
        with self._lock:
            self.calls.append((method, key))
        if self._on_call:
            self._on_call(method, key)

    def count(self, method: str, key: str | None = None) -> int:
        with self._lock:
            return sum(1 for m, k in self.calls if m == method and (key is None or k == key))

    def researched(self) -> list[str]:
        with self._lock:
            return [k for m, k in self.calls if m == "research"]

    def _note(self, entity: Entity, key: str) -> ResearchNote:
        self._record("research", key)
        how = self.behaviour.get(key)
        if isinstance(how, Exception):
            raise how
        text = f"Reviews of {key} say plenty about how it is written.\n{_FOOTERS[entity]}"
        if how == "not_verified":
            return parse_research_note(f"{text}VERIFIED: false\nSOURCES: 0\n", ("q",), (), 1)
        if how == "no_search":
            # As the real scout reports it: three calls, none with a grounding record.
            note = parse_research_note(f"{text}VERIFIED: true\nSOURCES: 3\n", (), (), 3)
            return replace(note, missed_attempts=NO_SEARCH_MISSES)
        note = parse_research_note(
            f"{text}VERIFIED: true\nSOURCES: 3\n", (f"{key} reviews", f"{key} prose style"), ("u1", "u2", "u3"), 1
        )
        with self._lock:
            self._subject_of_note[note.text] = key
        return note

    def research_work_style(self, title, authors, series=None, *, before_retry=None):
        return self._note(Entity.WORK, title)

    def research_author_style(self, name, *, before_retry=None):
        return self._note(Entity.AUTHOR, name)

    def research_narrator_style(self, name, *, before_retry=None):
        return self._note(Entity.NARRATOR, name)

    def research_edition_style(self, title, authors, narrators, *, before_retry=None):
        return self._note(Entity.EDITION, title)

    def classify_style_evidence(self, entity, note, vocabulary=None):
        key = self._subject_of_note.get(note.text, "?")
        self._record("classify", key)
        tags = dict(CLASSIFY[entity])
        if self.behaviour.get(key) == "thin":
            tags = dict(list(tags.items())[:2])
        return tags

    def probe_style_memory(self, entity, title=None, authors=(), name=None) -> MemoryProbe:
        self._record("probe", title or name or "?")
        if entity is Entity.EDITION:
            return parse_memory_probe("KNOWN: false\n")
        return parse_memory_probe(f"KNOWN: true\n{_FOOTERS[entity]}DETAIL: an invented detail\n")

    def classify_style_from_memory(self, entity, subject, only=None, vocabulary=None):
        self._record("memory", subject)
        return {name: value for name, value in MEMORY_TAGS[entity].items() if only is None or name in only}


class ApiError(Exception):
    """Shaped like google.genai.errors.APIError: an HTTP status in `code`."""

    def __init__(self, code: int, message: str = "provider said no"):
        super().__init__(f"{code} {message}")
        self.code = code
        self.message = message
        self.status = "ERROR"
