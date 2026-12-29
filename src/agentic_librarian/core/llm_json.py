"""Finding the JSON payload in a model's answer, and mending what a model escaped twice in it.

Kept dependency-free so parsers that must not import the scouts module (which loads
``.env`` on import) can share it with ``LLMScout._safe_extract_json``.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from pydantic import BaseModel

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)
_BLOCK = re.compile(r"(\{.*\}|\[.*\])", re.DOTALL)


def json_payload(text: str) -> str:
    """The part of a model answer that should be JSON.

    Tolerates code fences and any prose a grounded model adds before or after the payload:
    the first fenced block when there is one, else everything from the first ``{`` or ``[``
    to the last ``}`` or ``]``, else the stripped text unchanged.
    """
    text = text.strip()
    fence = _FENCE.search(text)
    if fence:
        return fence.group(1).strip()
    block = _BLOCK.search(text)
    return block.group(1).strip() if block else text


# A letter a model escaped twice in its JSON: one decode leaves a backslash, "u" and four hex
# digits as typed characters. Not right after another backslash: that one is escaped itself.
_STRAY_ESCAPE = re.compile(
    r"(?<!\\)\\u(?:(?P<high>d[89ab][0-9a-f]{2})\\u(?P<low>d[c-f][0-9a-f]{2})|(?P<one>[0-9a-f]{4}))",
    re.IGNORECASE,
)


def _decoded_escape(found: re.Match[str]) -> str:
    if found.group("high"):
        high, low = int(found.group("high"), 16), int(found.group("low"), 16)
        return chr(0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00))
    point = int(found.group("one"), 16)
    character = chr(point)
    # A lone surrogate cannot be stored as UTF-8, and a control character (NUL above all, which
    # Postgres refuses in text) is no letter a model meant: both stay as written.
    if 0xD800 <= point <= 0xDFFF or unicodedata.category(character) == "Cc":
        return found.group(0)
    return character


def decode_stray_escapes(text: str) -> str:
    r"""`text` with each well-formed `\uXXXX` sequence, a surrogate pair included, turned into its
    character: what a model's JSON holds after one decode when it escaped a letter twice (the
    author `P. Djèlé Clark`, typed characters, in an evaluation run of 2026-12-28).
    Everything else is left as it is: real non-ASCII letters, a lone backslash, a short or
    non-hex sequence, a lone surrogate, a control character, and a `\u` right after another
    backslash.

    Never `unicode_escape` on the whole string, which mangles real non-ASCII text. The cost, by
    design: a title that really holds the six characters `è` is read as the letter.
    """
    if "\\" not in text:
        return text
    decoded = _STRAY_ESCAPE.sub(_decoded_escape, text)
    return text if decoded == text else decoded


def decode_stray_escapes_in(value: Any) -> Any:
    """`value` with `decode_stray_escapes` applied to every string in it: a pydantic model's fields,
    lists, tuples, and dict keys and values, at any depth. A value with nothing to decode is the
    same object."""
    if isinstance(value, str):
        return decode_stray_escapes(value)
    if isinstance(value, BaseModel):
        changed = {}
        for name in type(value).model_fields:
            old = getattr(value, name)
            new = decode_stray_escapes_in(old)
            if new is not old:
                changed[name] = new
        return value.model_copy(update=changed) if changed else value
    if isinstance(value, list | tuple):
        items = [decode_stray_escapes_in(item) for item in value]
        if all(new is old for new, old in zip(items, value, strict=True)):
            return value
        return type(value)(items)
    if isinstance(value, dict):
        pairs = [(decode_stray_escapes_in(key), decode_stray_escapes_in(item)) for key, item in value.items()]
        unchanged = zip(pairs, value.items(), strict=True)
        if all(new_key is key and new is item for (new_key, new), (key, item) in unchanged):
            return value
        return dict(pairs)
    return value
