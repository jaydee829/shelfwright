"""Finding the JSON payload in a model's answer, and mending what a model escaped twice in it.

Kept dependency-free so parsers that must not import the scouts module (which loads
``.env`` on import) can share it with ``LLMScout._safe_extract_json``.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

from pydantic import BaseModel

logger = logging.getLogger(__name__)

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


_KEPT_AS_WRITTEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_COMBINING = frozenset({"Mn", "Mc", "Me"})


def _decoded_escape(found: re.Match[str]) -> str:
    if found.group("high"):
        high, low = int(found.group("high"), 16), int(found.group("low"), 16)
        character = chr(0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00))
    else:
        character = chr(int(found.group("one"), 16))
    category = unicodedata.category(character)
    # Stay as written: a lone surrogate (no UTF-8), a control character (NUL above all, which
    # Postgres refuses in text), and anything a reader would not see or that has no meaning: a
    # format character (a right-to-left override, a byte order mark), a private or unassigned code
    # point, a line or paragraph separator. A combining mark with nothing before it has no letter
    # to sit on (PR #389 review).
    if category in _KEPT_AS_WRITTEN or (category in _COMBINING and found.start() == 0):
        return found.group(0)
    return character


def decode_stray_escapes(text: str) -> str:
    r"""`text` with each well-formed `\uXXXX` sequence, a surrogate pair included, turned into its
    character: what a model's JSON holds after one decode when it escaped a letter twice (an
    author's accented letters arrived as a backslash, "u" and four hex digits each, in an
    evaluation run of 2026-12-28).
    Everything else is left as it is: real non-ASCII letters, a lone backslash, a short or
    non-hex sequence, a lone surrogate, a control, format, private-use, unassigned or separator
    character, a combining mark at the very start, and a `\u` right after another
    backslash.

    Never `unicode_escape` on the whole string, which mangles real non-ASCII text. The cost, by
    design: a title that really holds such six typed characters is read as the letter.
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
        # A named tuple takes its fields as positional arguments; a list or tuple takes one iterable.
        return type(value)(*items) if hasattr(value, "_fields") else type(value)(items)
    if isinstance(value, dict):
        pairs = [(decode_stray_escapes_in(key), decode_stray_escapes_in(item)) for key, item in value.items()]
        unchanged = zip(pairs, value.items(), strict=True)
        if all(new_key is key and new is item for (new_key, new), (key, item) in unchanged):
            return value
        decoded = dict(pairs)
        if len(decoded) < len(pairs):
            logger.warning("decode_stray_escapes_in: %d dict keys decode to the same text; the last kept", len(pairs))
        return decoded
    return value
