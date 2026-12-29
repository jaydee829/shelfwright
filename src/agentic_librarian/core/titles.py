"""Characters a stored title is kept free of (GH #300, ADR-129).

A zero-width space and a byte-order mark come in with titles copied from web pages and exports. They cannot be seen,
and they make two equal titles differ by their bytes. Other format characters stay: in some scripts they are part of
the word (the joiners of Arabic and the Indic scripts).
"""

INVISIBLE = "​﻿"
_GONE = str.maketrans("", "", INVISIBLE)


def without_invisible(text: str) -> str:
    """`text` without a zero-width space or a byte-order mark."""
    return text.translate(_GONE)
