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

# The kinds `chatOfferWords` answers before either table, whoever's key: only routing's stops for a reader reach them.
READER_ONLY = {"key_unread", "daily_cap"}


def _table_keys(source: str, name: str) -> set[str]:
    """The keys of a `const NAME: Record<string, ...> = { ... }` object literal in a TypeScript file."""
    return set(re.findall(r"^\s+([a-z_]+):", _table_body(source, name), re.M))


def _table_body(source: str, name: str) -> str:
    match = re.search(rf"const {name}: Record<string, [^>]+> = \{{(.*?)\n\}}", source, re.S)
    assert match, f"{name} not found"
    return match.group(1)


def _offer_source() -> str:
    return (FRONTEND / "lib" / "chatOffer.ts").read_text(encoding="utf-8")


def _special_kinds(source: str) -> set[str]:
    """Kinds `chatOfferWords` answers before the tables, whoever's key it was."""
    return set(re.findall(r"kind === '([a-z_]+)'", source))


def test_the_special_cases_are_the_reader_only_stops() -> None:
    assert _special_kinds(_offer_source()) == READER_ONLY
    assert turn.OFFER_KINDS >= READER_ONLY


def test_every_offered_kind_has_words_on_the_apps_key() -> None:
    # A stop that does not say it was on the reader's key reads the app's table: every kind but the reader-only ones
    # must be there, whatever the reader's table holds.
    assert turn.OFFER_KINDS - READER_ONLY - _table_keys(_offer_source(), "APP_OFFERS") == set()


def test_every_offered_kind_has_words_on_the_readers_key() -> None:
    source = _offer_source()
    covered = _table_keys(source, "READER_OFFERS") | _table_keys(source, "APP_OFFERS") | _special_kinds(source)
    assert turn.OFFER_KINDS - covered == set()
    # The reader's table holds only kinds the server can offer.
    assert _table_keys(source, "READER_OFFERS") <= turn.OFFER_KINDS


def test_a_reader_key_finding_and_the_daily_limit_offer_settings_and_a_retry() -> None:
    source = _offer_source()
    settings = set(re.findall(r"^\s+([a-z_]+): settings\(", _table_body(source, "READER_OFFERS"), re.M))
    assert settings == routing.KEY_KINDS | {"daily_cap"}
    # Nothing else uses the helper, and no entry spells the action out by hand.
    assert len(re.findall(r"\bsettings\(", source)) == len(settings)
    assert len(re.findall(r"action: 'settings'", source)) == 1
    # The block shows "Try again" beside "Open Settings": the mended key or the raised limit answers the message.
    block = (FRONTEND / "components" / "ChatOffer.tsx").read_text(encoding="utf-8")
    assert "(action === 'retry' || action === 'settings') &&" in block


def test_every_failure_after_a_tool_has_a_sentence() -> None:
    client = (FRONTEND / "api" / "client.ts").read_text(encoding="utf-8")
    # Stops at routing (`daily_cap`, `key_unread`) never come after a tool: they are always offered.
    after_a_tool = ERROR_KINDS - READER_ONLY
    assert after_a_tool - _table_keys(client, "CHAT_ERROR_SENTENCES") == set()
    assert _table_keys(client, "READER_CHAT_ERROR_SENTENCES") == routing.KEY_KINDS
