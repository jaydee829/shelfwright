"""One structured log line per grounded Gemini call, for a log-based metric (GH #193, ADR-089).

On Gemini 3+ Google bills grounding per search QUERY, 5,000 a month free across the whole
account, then $14 per 1,000. Usage rows count calls, not searches, so the search count is
logged here and summed by a Cloud Logging metric that an alert can watch.

The app configures no logging (uvicorn sets up only its own loggers), so this logger carries
its own handler: one JSON object per line on stdout, which Cloud Run and Cloud Run jobs parse
into ``jsonPayload`` (``severity`` becomes the entry's severity). Metric filter:
``jsonPayload.message="grounded_search"``; sum ``jsonPayload.search_queries``.

``search_queries`` is the number of queries in the response's grounding record. Google can
bill searches the record leaves out, so it is a lower bound on billed queries. Nothing here
logs prompt text, query text, titles or reader data.
"""

from __future__ import annotations

import json
import logging
import sys

EVENT = "grounded_search"
LOGGER_NAME = "agentic_librarian.grounded_search"


class _CloudJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"severity": record.levelname, "message": record.getMessage()}
        payload.update(getattr(record, "search_fields", {}))
        return json.dumps(payload, sort_keys=True)


class _StdoutHandler(logging.StreamHandler):
    """Writes to whatever ``sys.stdout`` is at emit time (pytest and uvicorn swap it)."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    @property
    def stream(self):  # type: ignore[override]
        return sys.stdout

    @stream.setter
    def stream(self, _value) -> None:
        pass


logger = logging.getLogger(LOGGER_NAME)
logger.setLevel(logging.INFO)
if not any(isinstance(handler, _StdoutHandler) for handler in logger.handlers):
    _handler = _StdoutHandler()
    _handler.setFormatter(_CloudJsonFormatter())
    logger.addHandler(_handler)


def log_grounded_search(
    *,
    requested_model: str,
    model_version: str | None,
    search_queries: int | None,
    grounding_record: str | None,
    caller: str,
) -> None:
    """Log one grounded call.

    Args:
        requested_model: The model the call asked for.
        model_version: The model the response says answered; None when it says nothing.
        search_queries: Queries in the grounding record (0 when it lists none); None, and
            left out of the line, when the provider cannot report them.
        grounding_record: ``absent``, ``empty`` or ``present`` (scouts.grounded_llm).
        caller: The code path that made the call, e.g. ``grounded_llm.generate``.
    """
    fields: dict[str, object] = {
        "requested_model": requested_model,
        "model_version": model_version,
        "grounding_record": grounding_record,
        "caller": caller,
    }
    if search_queries is not None:
        fields["search_queries"] = int(search_queries)
    logger.info(EVENT, extra={"search_fields": fields})
