"""What of the Librarian's reply the reader gets.

The model writes a web link now and then: 41 of 565 recorded replies with books, made-up readers only. Nobody asks
it to, and nothing checks them. Six held our own book id in the address of another site, so they lead nowhere. The
chat draws every link as its raw text, "[Emma](https://...)". So a link becomes its words. Links to shops and
libraries are on the book's card, from the catalog. An address on its own, without words, is left as it is: a reader
may have asked for one.
"""

from __future__ import annotations

import re

# "[words](https://address)": the words may hold brackets of their own ("[[New] Emma]"), the address too
# ("Origin_(Brown_novel)"), one level deep, and a title in quotes may follow it. The quantifiers never give back
# what they took (`+` after them), so a long odd text costs no more than its length.
_LINK = re.compile(
    r"\[(?P<words>(?:[^\[\]\n]|\[[^\[\]\n]{0,80}\]){1,300}+)\]"
    r"\(https?://(?:[^()\s]|\([^()\s]{0,200}\)){0,2000}+(?:[ ][\"'][^\"'\n]{0,200}[\"'])?\)"
)


def without_links(reply: str) -> str:
    """The reply with each markdown web link replaced by its words."""
    return _LINK.sub(lambda link: link["words"], reply)
