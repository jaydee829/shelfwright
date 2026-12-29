"""What of the Librarian's reply the reader gets.

The model writes a web link now and then: 41 of 565 recorded replies with books, made-up readers only. Nobody asks
it to, and nothing checks them. Six held our own book id in the address of another site, so they lead nowhere. It also
makes links up that lead nowhere at all: "[analysis still running](javascript:void(0))" three times in the first look at
the search by ideas (#347). The chat draws every link as its raw text, "[Emma](https://...)". So any markdown link,
whatever it points at, becomes its words, and an image its alt words. Links to shops and libraries are on the book's
card, from the catalog. An address on its own, without words, is left as it is: a reader may have asked for one.
"""

from __future__ import annotations

import re

# "[words](target)" and "![alt](target)": the words may hold brackets of their own ("[[New] Emma]"), the target too
# ("Origin_(Brown_novel)", "javascript:void(0)"), one level deep, and a title in quotes may follow it. A target holds no
# space, as in CommonMark, so "[a note](see below)" is no link. The quantifiers never give back what they took (`+`
# after them), and each is capped, so an attempt at one "[" reads at most one link's length (300 parts of the words of
# 82 characters at most, 2,000 of the target of 202 at most) and stops at the first character a link cannot hold: a long
# odd text costs its length times that at the very worst, and its length as a rule.
_LINK = re.compile(
    r"!?\[(?P<words>(?:[^\[\]\n]|\[[^\[\]\n]{0,80}\]){0,300}+)\]"
    r"\((?:[^()\s]|\([^()\s]{0,200}\)){0,2000}+(?:[ ][\"'][^\"'\n]{0,200}[\"'])?\)"
)

# A link's words may hold one level of brackets, so a pass leaves the link that was inside them: "[![cover](a)](b)"
# becomes "![cover](a)", and "[[a](b)](c)" becomes "[a](b)". What a model writes nests a link in a link at most once
# (a shop's badge: a link around an image), which takes two passes and a third to see nothing change. Each level deeper
# takes one pass more, so the cap keeps a hostile reply to four times the cost of one pass; past it, raw text is left.
_PASSES = 4


def without_links(reply: str) -> str:
    """The reply with each markdown link replaced by its words, and each image by its alt words.

    Args:
        reply: What the model wrote.

    Returns:
        The same text without a link that the chat would show as raw markdown.
    """
    for _ in range(_PASSES):
        cleaned = _LINK.sub(lambda link: link["words"], reply)
        if cleaned == reply:
            break
        reply = cleaned
    return reply
