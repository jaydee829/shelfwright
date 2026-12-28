"""Backend-neutral pure helpers for the recommendation pipeline: parse the Analyst/Explorer
structured outputs and gather internal candidate ids. No ADK / Claude imports — both backends
reuse these."""

from __future__ import annotations

import json
import re

from agentic_librarian.mcp.server import (
    get_excluded_work_ids,
    get_read_status,
    read_reader_records,
    search_catalog,
    search_internal_database,
)


def coerce_schema_value(value) -> dict:
    """An LlmAgent output_schema/output_key result may arrive in state as a dict, a JSON string,
    or a Pydantic model. Normalize to a plain dict."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        # LLMs (incl. the Explorer, which has no output_schema) often wrap JSON in a ```json ... ```
        # fence despite instructions — strip it before parsing.
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            return {}
        # A valid JSON string can decode to a list/scalar; the callers always do .get(), and the
        # annotation promises a dict, so coerce anything non-dict to {}.
        return parsed if isinstance(parsed, dict) else {}
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return {}


def extract_candidate_ids(state: dict) -> list[str]:
    """Gather internal DB candidates from the Analyst's targets, de-duplicated, order preserved.
    The Analyst's session_constraints become negative retrieval targets (#125: 'less fantasy'
    must exclude structurally), and books the pitch-memory rule holds back (on the To Read
    list, marked Not for me, pitched recently) never re-enter a fresh set."""
    targets = coerce_schema_value(state.get("targets"))
    tropes = targets.get("tropes") or []
    styles = targets.get("styles") or []
    constraints = targets.get("session_constraints") or []
    if not tropes and not styles:
        return []
    rows = search_internal_database(
        target_tropes=tropes,
        target_styles=styles,
        exclude_tropes=constraints or None,
        exclude_styles=constraints or None,
    )
    held_back = get_excluded_work_ids()
    seen: list[str] = []
    for r in rows:
        wid = r.get("id")
        if wid and wid not in seen and wid not in held_back:
            seen.append(wid)
    return seen


def _candidate_view(r: dict) -> dict:
    """Normalize a search row into the common candidate shape."""
    return {
        "id": r.get("id"),
        "title": r.get("title"),
        "authors": r.get("authors") or [],
        "genres": r.get("genres") or [],
        "description": r.get("description") or "",
        "tropes": r.get("tropes") or [],
        **({"in_wanted_genres": r["in_wanted_genres"]} if "in_wanted_genres" in r else {}),
    }


def curate_candidates(
    target_tropes: list[str],
    target_styles: list[str] | None = None,
    limit: int = 10,
    exclude_tropes: list[str] | None = None,
    exclude_styles: list[str] | None = None,
    target_genres: list[str] | None = None,
    reader_record: bool = False,
) -> dict:
    """Deterministic, read-status-aware candidate set for recommendations (spec A1/A3 + #125).
    Vector-searches the catalog (relevance-ranked, negative targets honored), DROPS books
    finished <2y ago AND books the pitch-memory rule holds back (on the To Read list, marked
    Not for me, or pitched within the cooldown), orders unread-first, and reports has_unread
    so the caller can fall back to the Explorer for a fresh discovery.

    With target_genres (GH #334) the search moves books of those genres up, each candidate says
    whether it is in one (in_wanted_genres), and unknown_genres names those no book carries.

    With reader_record (GH #334, ADR-115) each returned candidate also says how this reader rated
    the books they have read that are like it; none does when that could not be read."""
    search = {
        "target_tropes": target_tropes,
        "target_styles": target_styles,
        "limit": limit,
        "exclude_tropes": exclude_tropes,
        "exclude_styles": exclude_styles,
    }
    unknown: dict[str, list[str]] = {}
    if target_genres:
        found = search_catalog(**search, target_genres=target_genres)
        rows = found.rows
        if found.unknown_genres:
            unknown = {"unknown_genres": found.unknown_genres}
    else:
        rows = search_internal_database(**search)
    held_back = get_excluded_work_ids()
    by_id: dict[str, dict] = {}
    for r in rows:
        wid = r.get("id")
        if wid and wid not in by_id and wid not in held_back:
            by_id[wid] = r
    if not by_id:
        return {"candidates": [], "has_unread": False, "unread_count": 0, "reread_count": 0, **unknown}

    status = get_read_status(list(by_id.keys()))
    unread: list[dict] = []
    reread: list[dict] = []
    for wid, r in by_id.items():
        st = status.get(wid) or {}
        if st.get("status") == "Read":
            if not st.get("is_re_read_candidate"):
                continue  # finished <2y ago: neither new nor a valid re-read — drop
            reread.append(
                {
                    **_candidate_view(r),
                    "read_status": "reread",
                    "last_read": st.get("last_read"),
                    "rating": st.get("rating"),
                }
            )
        else:
            unread.append({**_candidate_view(r), "read_status": "new", "last_read": None, "rating": None})

    candidates_out = (unread + reread)[:limit]
    records = read_reader_records([c["id"] for c in candidates_out]) if reader_record and candidates_out else {}
    for candidate in candidates_out:
        if candidate["id"] in records:
            candidate["reader_record"] = records[candidate["id"]]
    return {
        "candidates": candidates_out,
        "has_unread": bool(unread),
        "unread_count": len(unread),
        "reread_count": len(reread),
        **unknown,
    }


def extract_discovery_pairs(state: dict) -> list[tuple[str, str]]:
    """Pull (title, author) pairs out of the Explorer's structured discoveries."""
    disc = coerce_schema_value(state.get("discoveries"))
    pairs = []
    for raw in disc.get("books") or []:
        book = raw if isinstance(raw, dict) else coerce_schema_value(raw)
        title, author = book.get("title"), book.get("author")
        if title and author:
            pairs.append((title, author))
    return pairs


def extract_verdict(value) -> tuple[str, list[tuple[str, str]]]:
    """Split the one-shot Critic's output into (reply text, [(work_id, justification), ...]).

    Args:
        value: The Critic's result — a CriticVerdict as a dict, JSON string or model, or plain
            prose when the model ignored the format.

    Returns:
        The user-facing recommendation and the picks that name a work. Prose yields no picks:
        nothing in it says which book a sentence belongs to, and the pipeline does not guess.
    """
    verdict = coerce_schema_value(value)
    if not verdict:
        return (value.strip() if isinstance(value, str) else ""), []
    recommendation = str(verdict.get("recommendation") or "")
    if not recommendation:
        return "", []  # no reply reached the user, so there is no pick to record
    raw_picks = verdict.get("picks")
    picks: list[tuple[str, str]] = []
    for raw in raw_picks if isinstance(raw_picks, list) else []:
        pick = raw if isinstance(raw, dict) else coerce_schema_value(raw)
        work_id = pick.get("work_id")
        if work_id:
            picks.append((str(work_id), str(pick.get("justification") or "")))
    return recommendation, picks
