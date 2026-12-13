"""Finding the JSON payload in a model's answer.

Kept dependency-free so parsers that must not import the scouts module (which loads
``.env`` on import) can share it with ``LLMScout._safe_extract_json``.
"""

from __future__ import annotations

import re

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
