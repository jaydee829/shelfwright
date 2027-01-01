"""The web chat's words cover every kind the server can stop a turn with (GH #192, slice 5).

The frontend's tables (`frontend/src/lib/chatOffer.ts` for a stop that offers the standard model, and
`frontend/src/api/client.ts` for a failure after a tool) are read as text here, because the Python CI runs on every
push while the frontend CI runs only when `frontend/` changes: a kind added to the server without its words fails here,
in the same push. A kind the page does not know still gets an honest generic line; these tests make sure no kind the
server sends today is left to it.
"""

from __future__ import annotations

import re
from pathlib import Path

from agentic_librarian.chat import routing, turn
from agentic_librarian.chat.backend import ERROR_KINDS

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _table_keys(source: str, name: str) -> set[str]:
    """The keys of a `const NAME: Record<string, ...> = { ... }` object literal in a TypeScript file."""
    match = re.search(rf"const {name}: Record<string, [^>]+> = \{{(.*?)\n\}}", source, re.S)
    assert match, f"{name} not found"
    return set(re.findall(r"^\s+([a-z_]+):", match.group(1), re.M))


def _offer_source() -> str:
    return (FRONTEND / "lib" / "chatOffer.ts").read_text(encoding="utf-8")


def _special_kinds(source: str) -> set[str]:
    """Kinds `chatOfferWords` answers before the tables, whoever's key it was."""
    return set(re.findall(r"kind === '([a-z_]+)'", source))


def test_every_offered_kind_has_words_of_its_own() -> None:
    source = _offer_source()
    covered = _table_keys(source, "APP_OFFERS") | _table_keys(source, "READER_OFFERS") | _special_kinds(source)
    assert turn.OFFER_KINDS - covered == set()


def test_a_reader_key_finding_and_the_daily_limit_offer_settings() -> None:
    source = _offer_source()
    reader = re.search(r"const READER_OFFERS: Record<string, OfferWords> = \{(.*?)\n\}", source, re.S)
    assert reader
    settings = set(re.findall(r"^\s+([a-z_]+): settings\(", reader.group(1), re.M))
    assert settings == routing.KEY_KINDS | {"daily_cap"}


def test_the_reader_only_stops_are_answered_whoever_the_frame_says() -> None:
    # `key_unread` stops every reader's message while the feature is on, key or none; `daily_cap` is only a reader's.
    assert {"key_unread", "daily_cap"} <= _special_kinds(_offer_source())


def test_every_failure_after_a_tool_has_a_sentence() -> None:
    client = (FRONTEND / "api" / "client.ts").read_text(encoding="utf-8")
    # Stops at routing (`daily_cap`, `key_unread`) never come after a tool: they are always offered.
    after_a_tool = ERROR_KINDS - {"daily_cap", "key_unread"}
    assert after_a_tool - _table_keys(client, "CHAT_ERROR_SENTENCES") == set()
    assert _table_keys(client, "READER_CHAT_ERROR_SENTENCES") == routing.KEY_KINDS
