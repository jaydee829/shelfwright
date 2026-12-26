"""The one-time question to a scout: does this series' order matter? (GH #300, ADR-111)

The grounded model that scouts a book's tropes, through the same call (`generate_json` with an
enforced answer shape, `SeriesOrderAnswer`); a web search is offered, not required. It is
shown the series' name, its authors and the titles and positions known, and NOT the data
rule's verdict (`series/order.py`): `ask` takes none, so its answer is its own and the two can
be compared.

It answers `matters`, `does_not_matter` or `unsure`, with one line of reason. An answer
outside that shape, an empty or multi-line reason, or a provider that refuses the schema is
NO VALID ANSWER (None): nothing is stored and the next run asks again. Unlike the trope
scout there is no prompt-JSON fallback, on purpose: an answer stored as a decision must have
come through the enforced shape. A provider error (key, quota, outage) is raised for the
caller to count.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from agentic_librarian.scouts import scout_prompts
from agentic_librarian.scouts.grounded_llm import SchemaUnsupportedError
from agentic_librarian.scouts.metadata_scout import LLMScout
from agentic_librarian.scouts.schemas import SeriesOrderAnswer
from agentic_librarian.series.order import OrderWriteError, ScoutAnswer, clean_reason

logger = logging.getLogger(__name__)

# Titles shown, at most: enough to place the series, bounded for a very long list.
MAX_TITLES = 40
MAX_AUTHORS = 5
MAX_EVIDENCE_ITEMS = 10


@dataclass(frozen=True)
class Volume:
    """A title of the series and its position as text (None when the position is not known)."""

    position: str | None
    title: str


class SeriesOrderScout(LLMScout):
    """Asks the grounded model whether a series must be read in order."""

    caller = "series.order_scout"

    def search(self, title: str, author: str, **kwargs) -> dict:  # pragma: no cover - not a book scout
        raise NotImplementedError("SeriesOrderScout asks about a series: use ask()")

    @staticmethod
    def question(name: str, authors: Sequence[str], volumes: Sequence[Volume]) -> str:
        """The prompt, as sent. Pure: the same series gives the same text (the order tool's
        checkpoint reuses an answer only for the same question)."""
        shown = list(volumes)[:MAX_TITLES]
        lines = [f"- {'#' + v.position if v.position else '(no position)'} {v.title}" for v in shown]
        if len(volumes) > MAX_TITLES:
            lines.append(f"- ... and {len(volumes) - MAX_TITLES} more")
        return scout_prompts.render(
            scout_prompts.SERIES_ORDER,
            series=name,
            authors=", ".join(list(authors)[:MAX_AUTHORS]) or "unknown",
            books="\n".join(lines) or "- (none known)",
        )

    @staticmethod
    def prompt_version() -> int:
        return scout_prompts.SCOUT_PROMPTS.load(scout_prompts.SERIES_ORDER).version

    def ask(self, name: str, authors: Sequence[str], volumes: Sequence[Volume]) -> ScoutAnswer | None:
        """One question, one call. Call with no database session open.

        Returns:
            The valid answer with its evidence, or None when there is no valid answer.

        Raises:
            Exception: Whatever the provider raised (key, quota, outage), for the caller to count.
        """
        prompt = self.question(name, authors, volumes)
        try:
            answer = self._llm.generate_json(prompt, SeriesOrderAnswer, grounded=True, caller=self.caller)
        except SchemaUnsupportedError:
            logger.warning("%s: the provider refused the answer shape; no valid answer", self.caller)
            return None
        if answer.data is None:
            return None
        try:
            reason = clean_reason(answer.data.reason)
        except OrderWriteError:
            return None

        def listed(items: object) -> list[str] | None:
            return None if items is None else [str(item) for item in list(items)[:MAX_EVIDENCE_ITEMS]]

        return ScoutAnswer(
            answer.data.answer,
            reason,
            {
                "model": self.model_name,
                "prompt": scout_prompts.SERIES_ORDER,
                "prompt_version": self.prompt_version(),
                "searched": answer.searched,
                "search_queries": listed(answer.search_queries),
                "source_uris": listed(answer.source_uris),
            },
        )
