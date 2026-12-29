"""Made-up records of ``find_books``, in the shape the runner stores them (GH #347, ADR-127).

``test_evals_ideas.py`` holds the shape against a real search, so that these cannot drift from it.
"""

from __future__ import annotations

from typing import Any

from agentic_librarian.evals.records import HelperCall, ToolCall

MODEL = "gemini-3.5-flash-lite"


def idea(*tropes: str, reach: str = "close", kind: str = "heist novel") -> dict[str, Any]:
    """One idea of the Analyst's answer."""
    what = f"A book of {', '.join(tropes)}."
    return {"reach": reach, "kind": kind, "book_like": what, "why": "They like it.", "tropes": [*tropes]}


IDEAS = (
    idea("The Heist", "Assembling the Crew", "The Masquerade"),
    idea("The Siege", "Last Stand", "Comrades"),
    idea("The Garden", "Old Letters", "A Late Friendship", reach="stretch"),
)


def handed(work_id: str, number: int | None = 1, *, web: bool = False, **row: Any) -> dict[str, Any]:
    """One book as the Librarian is handed it."""
    entry = {
        "work_id": work_id,
        "title": f"Title {work_id}",
        "idea": number,
        "from": "the web" if web else "our catalog",
    }
    return {**{key: value for key, value in entry.items() if value is not None}, **row}


def noted(
    number: int, *, reach: str = "close", beyond: bool | None = True, web: int = 1, **more: Any
) -> dict[str, Any]:
    """What the search notes of one idea."""
    return {
        "reach": reach,
        "beyond_profile": beyond,
        "good": 2,
        "web_named": web,
        "web_problem": None,
        "looked_up": min(web, 1),
        "dropped": {},
        "kept": "new" if web else None,
        **more,
    }


def search(
    *,
    avoid: Any = (),
    request: str = "Their next book.",
    ideas: tuple[dict, ...] = IDEAS,
    refused: tuple[str, ...] = (),
    held_to: tuple[str, ...] | None = None,
    books: tuple[dict, ...] = (),
    reserve: tuple[dict, ...] = (),
    nearest: tuple[dict, ...] = (),
    recent: bool = False,
    asked_for: tuple[str, ...] = (),
    did: dict[str, Any] | None = None,
    web: tuple[int, ...] = (1, 1, 0),
    started: int | None = None,
    ended: int | None = None,
    critic: dict[str, Any] | None = None,
    noted_more: dict[str, Any] | None = None,
) -> ToolCall:
    """One call of ``find_books``: what was passed, what came back, what it noted, and whom code asked.

    Args:
        avoid: What the Librarian passed on.
        request: Its reading.
        ideas: The Analyst's ideas; none for a search that fell back on today's.
        refused: What the Analyst read as refused.
        held_to: Every refusal in the answer; what was passed on and read by default.
        books: The books to present.
        reserve: The books in reserve.
        nearest: The nearest books of the ideas that found none, each with its ``idea``.
        recent: Whether the Analyst read a request for new books.
        asked_for: What the Analyst wrote down as wished for.
        did: The record on the span; one that goes with the rest by default.
        web: How many books the web named for each idea.
        started: When the call began, for the order of calls.
        ended: When it ended.
        critic: What the Critic's step did (`Record.critic`), and a Critic among the helpers; none without the step.
        noted_more: More of the record, laid over what goes with the rest (``scouts``, ``hardcover``, ``late``...).
    """
    passed = [avoid] if isinstance(avoid, str) else list(avoid)
    held_to = tuple(dict.fromkeys([*passed, *refused])) if held_to is None else held_to
    thought = {"asked_for": list(asked_for), "avoid": list(refused), "recent": recent, "ideas": list(ideas)}
    helpers = [HelperCall("Analyst", MODEL, thought if ideas else None, None if ideas else "failed", 1.8)]
    helpers += [HelperCall("Explorer", MODEL, {"books": [{}] * n}, None, 2.0) for n in web] if ideas else []
    helpers += [HelperCall("Critic", MODEL, {"books": [], "best_first": []}, None, 1.4)] if critic is not None else []
    by_idea: dict[int, list[dict]] = {}
    for near in nearest:
        by_idea.setdefault(near["idea"], []).append({key: value for key, value in near.items() if key != "idea"})
    result = {
        "books": list(books),
        "in_reserve": list(reserve),
        "ideas": [
            {"idea": n, "reach": one["reach"], "kind": one["kind"], "what": one["book_like"], "why": one["why"]}
            for n, one in enumerate(ideas, start=1)
        ],
        "nothing_found": [{"idea": number, "nearest": rows} for number, rows in by_idea.items()],
        "asked_for": [{"words": words, "our_tags_can_tell": "all"} for words in asked_for],
        "to_avoid": [{"words": words, "our_tags_can_tell": "all"} for words in held_to],
    }
    given = [*books, *reserve]
    record = {
        "call": 1,
        "request": {"open": True, "refusals_put_back": len(set(passed) - set(refused)), "to_avoid": len(held_to)},
        "ideas": [noted(n, reach=one["reach"], web=w) for n, (one, w) in enumerate(zip(ideas, web, strict=False), 1)],
        "seconds": {"prepare": 0.1, "analyst": 1.8, "catalog": 0.4, "web": 2.0, "look_up": 3.4, "whole": 7.5},
        "late": [],
        "failed": [],
        "books": {
            "presented": len(books),
            "in_reserve": len(reserve),
            "from_web_alone": sum("our catalog" not in str(row.get("from")) for row in given),
        },
        "reader_left": False,
        **({"critic": critic} if critic is not None else {}),
        **(noted_more or {}),
    }
    if critic is not None:
        record["seconds"]["critic"] = 1.4
    return ToolCall(
        agent="Librarian",
        name="find_books",
        tool_type="FunctionTool",
        args={"request": request, "avoid": avoid if isinstance(avoid, str) else list(avoid)},
        result={key: value for key, value in result.items() if value or key in ("books", "asked_for", "to_avoid")},
        started_ns=started,
        ended_ns=ended,
        span_id="00000000000000aa",
        did=record if did is None else did,
        helpers=tuple(helpers),
    )
