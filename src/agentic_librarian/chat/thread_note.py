"""The app note (GH #163): what the Librarian is told, before each turn, about the books it
pitched in this conversation and what the reader did with them.

The mesh is rebuilt every turn from text-only history, so the Librarian never sees its own
earlier tool calls. This note is therefore the only place it can learn the work ids of
books it pitched in previous turns ("save the second one") and the only way it sees a tap
on Save or Not for me.

The note is prefixed to the message handed to the agent and exists nowhere else: it is
never a `messages` row, never returned to the client, never counted as a chat turn.

Titles and authors come from the catalog, which is web-derived. They are flattened to one
line, stripped of the characters the note's own structure uses, and cut short, so catalog
text cannot add a line, close the note early or fake a field.
"""

from __future__ import annotations

NOTE_HEADER = "[APP NOTE - written by the app, not by the reader. Never quote or mention it.]"
NOTE_INTRO = "Books you pitched in this conversation and what the reader did, newest first:"
# ADR-073: the Librarian once took a work id from this list for a book that was not on it.
NOTE_TITLES = (
    "The titles are the catalog titles of the books that were presented. When the reader names a book,"
    " match it by title, not by position; a book that is not listed here has no work_id here."
)
NOTE_FOOTER = "[END APP NOTE]"
CHANGED_MARKER = ", changed since your last reply"

MAX_NOTE_ITEMS = 20
MAX_FIELD_CHARS = 120

# The characters the note's structure is made of: quotes around the title, the field
# separator, and the brackets of the header and footer.
_STRUCTURAL = str.maketrans({'"': "'", "|": "/", "[": "(", "]": ")"})


def clean_field(text: object, limit: int = MAX_FIELD_CHARS) -> str:
    """Catalog or reader text as one short line that cannot be mistaken for the note's structure.
    The brief (chat/brief.py) writes its lines with it too."""
    return " ".join(str(text or "").translate(_STRUCTURAL).split())[:limit]


def build_note(items: list[dict]) -> str:
    """Render thread-state items (pitches.service.thread_state) as the app note.

    Args:
        items: Newest first; each has work_id, title, authors, outcome, changed.

    Returns:
        The note, or "" when there is nothing to say (a new conversation).
    """
    if not items:
        return ""
    lines = [NOTE_HEADER, NOTE_TITLES, NOTE_INTRO]
    for item in items[:MAX_NOTE_ITEMS]:
        authors = clean_field(", ".join(str(a) for a in item.get("authors") or [])) or "unknown author"
        changed = CHANGED_MARKER if item.get("changed") else ""
        lines.append(
            f'- "{clean_field(item.get("title"))}" by {authors} | work_id={item["work_id"]} | {item["outcome"]}{changed}'
        )
    lines.append(NOTE_FOOTER)
    return "\n".join(lines)


def compose_agent_message(note: str, message: str) -> str:
    """What the agent receives for this turn: the note, a blank line, then the reader's
    message exactly as typed. With no note, the message alone."""
    return f"{note}\n\n{message}" if note else message
