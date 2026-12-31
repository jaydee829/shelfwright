"""Structured log lines for Gemini metering alerts (GH #193, ADR-089), one for an operator
(GH #304), and one for the Hardcover alerts (GH #322, ADR-107).

Each line is one JSON object on stdout, which Cloud Run and Cloud Run jobs parse into
``jsonPayload`` (``severity`` becomes the entry's severity):

* ``grounded_search`` (INFO), one per grounded Gemini call. On Gemini 3+ Google bills
  grounding per search QUERY, 5,000 a month free across the whole account, then $14 per
  1,000. Usage rows count calls, not searches, so the count is logged here and summed by a
  log-based metric. On the scouts' Interactions transport ``search_queries`` is the API's own
  ``usage.grounding_tool_count`` for google_search (else the queries its search steps list).
  On generateContent (the rollback transport, web_identify and the ADK Explorer) it is the
  number of queries in the grounding record, which leaves uncited searches out on Gemini 3+,
  so there it is a lower bound.
* ``gemini_model_rerouted`` (WARNING), when a response names a model that is not the one
  requested. Usage rows keep the REQUESTED name because the grounded budgets count rows by it
  (core/budgets); this line is how a silent reroute (gemini-2.5-flash -> 3.5 Flash-Lite,
  2026-12-01) gets noticed.
* ``audiobook_answer_discarded_no_search`` (INFO), when the audiobook scout drops an answer
  whose record proves no search ran (ADR-093's evidence rule), so an operator can see the
  rule firing. It names the book's catalog title (not reader data) and the scout path.
* ``edition_completion`` (INFO), one per fill the completion endpoint ran: the work id, the
  format and the result (``done``, ``empty`` or ``missing``). The response body is not in
  the request log, so without this line nobody can tell afterwards what a fill did; the
  edition sweep's runbook reads it (docs/runbooks/edition-fill-sweep-304.md). No reader.
  A log-based metric counts the ``gave_up`` lines by ``reason`` (GH #322).
* ``series_order`` (INFO), one per run of a new series' order question (GH #300, ADR-119): the
  series id, the status (enrichment/new_series_order.py names them; ``gave_up`` when the
  endpoint will not run the task again) and, where there is one, the reason. No reader.
* ``scout_request_failed`` (WARNING), one per request made through
  ``APIScout._make_request`` that got no usable answer, after the HTTP retries: the
  ``source`` (the scout's class name), the ``kind`` of failure (``scouts/metadata_scout.py``
  has the vocabulary) and the HTTP ``status`` when the source answered with one. That is
  every Hardcover request and the Google Books search. Open Library and the ISBN cross-check
  go through ``APIScout._fetch_json`` and write no such line.
  A log-based metric counts Hardcover's by ``kind``, which is
  how a refused key is told from a rate limit (the key expired unnoticed from 2026-12-20 to
  2026-12-23). Never the URL (Google Books carries its key there), a header, the error's
  text or anything about the book asked for.

* ``find_books`` (INFO), one per search for books by way of ideas (GH #347, ADR-124; ``CHAT_IDEAS``):
  for each idea its reach, how many good matches the catalog had, how many books the web named, how
  many were looked up and why some fell; how many books were handed over; seconds per part; and the
  parts that were late or failed (``ideas/record.py``). Counts only: no title, no word of the
  reader's, no reader.
* ``page_read`` (INFO), one per page a provider was asked to read for a link a reader pasted (GH #56, ADR-137):
  the site's domain, the status (``read``, ``unreadable:<status>`` or ``link_refused:<rule>``), how many entries came
  back, how many the page has, where the read started and the seconds. Never the full address (it may be private to
  the reader), the page's text or a title.
* ``alternative_title_match`` (INFO), one per catalog lookup that found a work through one of its
  alternative titles (GH #373, ADR-136): the work id and the title asked, nothing else (no reader, no
  conversation). A wrong alternative title attaches books to the wrong work and no tool moves them
  back; these lines are how its matches are counted and found.
* ``chat_route`` (INFO when the turn answered, WARNING otherwise), one per web chat turn of an account on the Claude
  allow-list (GH #190, ADR-148); an ordinary reader's turn writes none. The ``provider`` that was asked to answer
  (``anthropic``, ``gemini``, or ``none`` when the turn stopped before any was), ``why`` it had that route
  (``allow_listed``, ``chosen_standard`` or ``unavailable:<reason>``), the ``outcome`` (``answered``, ``stopped`` or
  ``left``: the reader went away), and for a stopped turn its ``kind`` (``untyped`` for an error without one) and
  whether the standard model was ``offered``. The switch-on runbook reads it as the proof that Claude answered.
  Nothing about the account, the reader or the message.

The lines are written directly, not through ``logging``: the app configures no logging, and
a later ``basicConfig`` or ``dictConfig`` (which disables existing loggers) must neither
duplicate nor silence them. Nothing here logs prompt text, query text or reader data; only the
discard line carries a title, the catalog title of the book being enriched.
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading

GROUNDED_SEARCH = "grounded_search"
MODEL_REROUTED = "gemini_model_rerouted"
AUDIOBOOK_DISCARDED = "audiobook_answer_discarded_no_search"
EDITION_COMPLETION = "edition_completion"
SERIES_ORDER = "series_order"
SCOUT_REQUEST_FAILED = "scout_request_failed"
FIND_BOOKS = "find_books"
PAGE_READ = "page_read"
ALTERNATIVE_TITLE_MATCH = "alternative_title_match"
CHAT_ROUTE = "chat_route"

_write_lock = threading.Lock()


def _emit(severity: str, message: str, fields: dict[str, object]) -> None:
    line = json.dumps({"severity": severity, "message": message, **fields}, sort_keys=True)
    try:
        with _write_lock:
            stream = sys.stdout
            stream.write(line + "\n")
            stream.flush()
    except (OSError, ValueError):  # a closed or broken stdout must not fail the model call
        pass


def log_grounded_search(
    *,
    requested_model: str,
    model_version: str | None,
    search_queries: int | None,
    grounding_record: str | None,
    caller: str,
) -> None:
    """Write one ``grounded_search`` line.

    Args:
        requested_model: The model the call asked for.
        model_version: The model the response says answered; None when it says nothing.
        search_queries: Searches the call ran, as the transport reports them (see the module
            docstring); 0 when none; None, and left out of the line, when the provider cannot
            report them.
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
    _emit("INFO", GROUNDED_SEARCH, fields)


def log_audiobook_discarded(*, caller: str, title: str, path: str) -> None:
    """Write one ``audiobook_answer_discarded_no_search`` line. Never raises.

    Args:
        caller: The scout, e.g. ``metadata_scout.direct_knowledge``.
        title: The catalog title the scout was asked about.
        path: ``schema`` or ``prompt_json_fallback``.
    """
    with contextlib.suppress(Exception):  # the line must not fail the scout
        _emit("INFO", AUDIOBOOK_DISCARDED, {"caller": caller, "title": title, "path": path})


def log_edition_completion(*, work_id: object, fmt: str, status: str, reason: str | None = None) -> None:
    """Write one ``edition_completion`` line. Never raises.

    Args:
        work_id: The work whose edition the fill was for.
        fmt: The edition's format, as the task named it.
        status: What the pass answered: ``done``, ``empty``, ``missing``, or
            ``source_unavailable`` (nothing stored; the queue delivers the task again); or
            ``gave_up`` for a task the endpoint will not run again.
        reason: Why, for ``source_unavailable`` and for a ``gave_up`` that followed one: the
            source outage (``hardcover_unavailable``). The line has no ``reason`` key
            otherwise.
    """
    with contextlib.suppress(Exception):  # the line must not fail the request it describes
        fields = {"work_id": str(work_id), "format": fmt, "status": status}
        if reason is not None:
            fields["reason"] = reason
        _emit("INFO", EDITION_COMPLETION, fields)


def log_series_order(*, series_id: object, status: str, reason: str | None = None) -> None:
    """Write one ``series_order`` line. Never raises.

    Args:
        series_id: The series the question was about.
        status: What the run did, or ``gave_up``.
        reason: Why the owner must rule, or what the last run of a given-up task met. The line
            has no ``reason`` key otherwise.
    """
    with contextlib.suppress(Exception):  # the line must not fail the request it describes
        fields = {"series_id": str(series_id), "status": status}
        if reason is not None:
            fields["reason"] = reason
        _emit("INFO", SERIES_ORDER, fields)


def log_alternative_title_match(*, work_id: object, title_asked: str) -> None:
    """Write one ``alternative_title_match`` line. Never raises.

    Args:
        work_id: The work the lookup found through an alternative title.
        title_asked: The title the lookup was asked for, as given.
    """
    with contextlib.suppress(Exception):  # the line must not fail the lookup it describes
        _emit("INFO", ALTERNATIVE_TITLE_MATCH, {"work_id": str(work_id), "title_asked": title_asked})


def log_scout_request_failed(*, source: str, kind: str, status: int | None) -> None:
    """Write one ``scout_request_failed`` line. Never raises.

    Args:
        source: The scout that made the request, by class name (``HardcoverScout``).
        kind: The kind of failure, from a fixed vocabulary (``scouts/metadata_scout.py``).
        status: The HTTP status the request ended on. None, and left out of the line, when
            the source sent no answer (a timeout, a refused connection) or the status is not
            known at the place that writes the line.
    """
    with contextlib.suppress(Exception):  # the line must not change what the request answers
        fields: dict[str, object] = {"source": source, "kind": kind}
        if isinstance(status, int) and not isinstance(status, bool):
            fields["status"] = status
        _emit("WARNING", SCOUT_REQUEST_FAILED, fields)


def log_chat_route(
    *, provider: str, why: str, outcome: str, kind: str | None = None, offered: bool | None = None
) -> None:
    """Write one ``chat_route`` line. Never raises.

    Args:
        provider: The vendor asked to answer (``anthropic``, ``gemini``), or ``none``.
        why: Why the turn had its route (``allow_listed``, ``chosen_standard``, ``unavailable:<reason>``).
        outcome: ``answered``, ``stopped`` or ``left``.
        kind: For a stopped turn, the failure's kind; left out of the line when None.
        offered: For a stopped turn, whether the standard model was offered; left out of the line when None.
    """
    with contextlib.suppress(Exception):  # the line must not change what the turn does
        fields: dict[str, object] = {"provider": provider, "why": why, "outcome": outcome}
        if kind is not None:
            fields["kind"] = kind
        if offered is not None:
            fields["offered"] = offered
        _emit("INFO" if outcome == "answered" else "WARNING", CHAT_ROUTE, fields)


def log_find_books(fields: dict[str, object]) -> str:
    """Write one ``find_books`` line. Never raises.

    Args:
        fields: What the search did (``ideas.record.Record.fields``).

    Returns:
        The fields as JSON, for the turn's trace; empty when they cannot be written so.
    """
    with contextlib.suppress(Exception):  # the line must not cost the reader the books
        _emit("INFO", FIND_BOOKS, fields)
        return json.dumps(fields, sort_keys=True)
    return ""


def log_page_read(*, domain: str, status: str, entries: int, on_page: int, start_at: int, seconds: float) -> None:
    """Write one ``page_read`` line. Never raises: the line must not cost the reader the books.

    Args:
        domain: The link's host, lower case (``ideas.page.LinkCheck.domain``); never the address.
        status: ``read``, ``unreadable:<status>`` or ``link_refused:<rule>``.
        entries: Entries that came back, after the cap.
        on_page: How many the page lists in all, as far as the reader could tell; 0 when nothing came back.
        start_at: The entry the read began at.
        seconds: How long the read took.
    """
    fields: dict[str, object] = {
        "domain": domain,
        "status": status,
        "entries": int(entries),
        "on_page": int(on_page),
        "start_at": int(start_at),
        "seconds": round(float(seconds), 2),
    }
    with contextlib.suppress(Exception):
        _emit("INFO", PAGE_READ, fields)


def response_model_version(response) -> str | None:
    """``response.model_version`` when it is a non-empty string, else None."""
    version = getattr(response, "model_version", None)
    return version if isinstance(version, str) and version else None


def _bare(model: str) -> str:
    return model.removeprefix("models/")


def is_rerouted(requested_model: str, model_version: str) -> bool:
    """Whether ``model_version`` names another model than ``requested_model``.

    The same model is the exact name or the name plus a version suffix that starts with a
    digit (``-002``, ``-09-2025``), ignoring a leading ``models/``. A prefix match is not
    enough: ``gemini-3.5-flash`` answered by ``gemini-3.5-flash-lite`` (a sibling model) and
    ``-preview`` builds are reroutes.
    """
    requested, version = _bare(requested_model), _bare(model_version)
    if version == requested:
        return False
    suffix = version[len(requested) + 1 :] if version.startswith(requested + "-") else ""
    return not suffix[:1].isdigit()


def warn_if_rerouted(requested_model: str, response, caller: str) -> None:
    """Write a ``gemini_model_rerouted`` WARNING line when the response names another model
    than ``requested_model`` (`is_rerouted`). Silent when the response names no model. Never
    raises."""
    try:
        version = response_model_version(response)
        if version is None or not is_rerouted(requested_model, version):
            return
        _emit(
            "WARNING",
            MODEL_REROUTED,
            {"requested_model": requested_model, "model_version": version, "caller": caller},
        )
    except Exception:  # noqa: BLE001 - metering must not fail the call it describes
        pass
