"""What one search for books did, in counts and seconds (GH #347, ADR-124).

For the log, one line a search (`core.search_log.log_find_books`), and for the turn's trace, which the eval reads. No
title, no author and no word that a reader or a model wrote is in it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from agentic_librarian.core.search_log import log_find_books

logger = logging.getLogger(__name__)

TRACE_ATTRIBUTE = "shelfwright.find_books"


@dataclass
class Record:
    """What a search did, in counts and seconds: for the log and the trace, so no title and no word of the reader's.

    Attributes:
        call: Which search of the turn it was.
        request: What was asked, as counts: whether it was open, whether new books were wanted, how many wishes and
            refusals, how many refusals the Analyst had dropped.
        ideas: For each idea its reach, whether it leaves the reader's profile (None: that could not be read), its
            good matches and those of the web, how many were looked up, what was kept and why the others fell.
        seconds: How long each part took. Of the parts that ran once for each idea, the longest.
        late: The parts that did not answer in time.
        failed: The parts that broke off.
        books: How many were handed over, in reserve, from the web alone, new to the catalog, read before.
        critic: What the Critic did (`critic.counts`). Empty, and then not in the line, when it is no step of the search.
        scouts: With ``CHAT_FINDING_SCOUTS`` on, for each source that finds books (the web, Hardcover, Open Library): for
            how many ideas it was asked, how many books it named, how many of the kept finds it had named, its longest
            answer in seconds, and how often it was late, failed or was not asked. Each idea's own counts are under its
            ``scouts``. Empty, and then not in the line, with the switch off.
        hardcover: With the switch on, Hardcover's requests of the search by who sent them (``scouts``, ``look_ups``):
            how many were sent, refused with a 429, or failed otherwise (`core.request_tally`). Empty without the switch.
        reader_left: Whether the turn ended before the search did. What is late then was not slow.
    """

    call: int
    request: dict[str, Any] = field(default_factory=dict)
    ideas: list[dict[str, Any]] = field(default_factory=list)
    seconds: dict[str, float] = field(default_factory=dict)
    late: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    books: dict[str, int] = field(default_factory=dict)
    critic: dict[str, Any] = field(default_factory=dict)
    scouts: dict[str, Any] = field(default_factory=dict)
    hardcover: dict[str, Any] = field(default_factory=dict)
    reader_left: bool = False
    _started: float = field(default_factory=time.monotonic)

    def elapsed(self) -> float:
        """Seconds since the search began."""
        return round(time.monotonic() - self._started, 2)

    def missed(self, part: str, *, late: bool) -> None:
        """Note a part that gave nothing."""
        (self.late if late else self.failed).append(part)

    def fields(self) -> dict[str, Any]:
        """The record for the log line."""
        return {
            "call": self.call,
            "request": self.request,
            "ideas": self.ideas,
            "seconds": dict(self.seconds),  # a part that is late may still write its own
            "late": self.late,
            "failed": self.failed,
            "books": self.books,
            "reader_left": self.reader_left,
            **({"critic": self.critic} if self.critic else {}),
            **({"scouts": self.scouts} if self.scouts else {}),
            **({"hardcover": self.hardcover} if self.hardcover else {}),
        }


def publish(record: Record) -> None:
    """One log line, and the same on the turn's trace when it is recorded. Never raises."""
    line = log_find_books(record.fields())
    try:
        from opentelemetry import trace  # comes with the agent framework; a provider without it has no trace here

        span = trace.get_current_span()
        if span.is_recording():
            span.set_attribute(TRACE_ATTRIBUTE, line)
    except Exception as error:  # noqa: BLE001 - a note on a trace must not cost the reader the books
        logger.debug("could not note the search on the trace (%s)", type(error).__name__)
