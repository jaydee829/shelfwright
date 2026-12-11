"""Scout prompts built from the vocabulary, so the prompt and the validator cannot drift.

The work prompt asks for the book's own value on every field. It deliberately says nothing
about the author's other books: asking for differences from an author profile is what
produced "darker than baseline" values.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

_RULES = """Rules:
- Answer with ONE raw JSON object and nothing else. No prose, no code fences.
- Use exactly the keys listed under Fields. Do not add keys. Do not nest objects.
- A "choose one" field takes one tag as a JSON string, copied exactly from its list, or null if you cannot tell.
- A "choose up to N" field takes a JSON list of tags copied exactly from its list. Use [] if none applies or you cannot tell.
- Only when no listed tag fits a "choose up to N" field, you may put one new tag of your own in that list. A new tag is Title Case, one to three words, letters and hyphens only, and names a general quality that could apply to many books, narrators or recordings. You may never add a tag to a "choose one" field.
- Never write a name of any kind: no character, author, narrator, series, place or title.
- Never write parentheses, numbers, explanations, or hedges and comparisons such as "mostly", "somewhat", "usually" or "than". A tag applies or it does not.
- Do not report praise, criticism or what reviewers said."""


def _field_block(style_field: StyleField) -> str:
    choice = "choose one; listed from low to high" if style_field.is_scale else f"choose up to {style_field.max_tags}"
    lines = [f"{style_field.name} ({choice}): {style_field.description}"]
    lines.extend(f"  - {tag.name}: {tag.definition}" for tag in style_field.approved_tags)
    return "\n".join(lines)


def _fields_section(entity: Entity, vocabulary: Vocabulary) -> str:
    return "\n\n".join(_field_block(f) for f in vocabulary.fields_for(entity))


def _assemble(intro: str, entity: Entity, vocabulary: Vocabulary) -> str:
    return f"{intro}\n\n{_RULES}\n\nFields:\n\n{_fields_section(entity, vocabulary)}\n"


def build_work_prompt(
    title: str,
    authors: Sequence[str],
    series: str | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> str:
    """Prompt for one book, judged on its own.

    Args:
        title: The work's title.
        authors: Author names, used only to identify the book.
        series: Series name, used only to identify the book.
        vocabulary: Fields and approved tags to offer.

    Returns:
        The prompt text.
    """
    subject = [f"Title: {title}", f"Written by: {', '.join(authors) if authors else 'unknown'}"]
    if series:
        subject.append(f"Series: {series}")
    intro = (
        "Tag the literary style of this one book. Describe this book itself, in absolute terms, "
        "and give it a value for every field.\n\n" + "\n".join(subject)
    )
    return _assemble(intro, Entity.WORK, vocabulary)


def build_author_prompt(name: str, vocabulary: Vocabulary = SEED_VOCABULARY) -> str:
    """Prompt for an author's typical style. Used by the trial only, to compare a scouted
    author profile with one derived from the author's works."""
    intro = (
        "Tag the typical literary style of this author across their body of work, "
        f"and give a value for every field.\n\nAuthor: {name}"
    )
    return _assemble(intro, Entity.AUTHOR, vocabulary)


def build_narrator_prompt(name: str, vocabulary: Vocabulary = SEED_VOCABULARY) -> str:
    """Prompt for an audiobook narrator's usual performance style."""
    intro = (
        "Tag the usual performance style of this audiobook narrator across their recordings, "
        f"and give a value for every field.\n\nNarrator: {name}"
    )
    return _assemble(intro, Entity.NARRATOR, vocabulary)


def build_edition_prompt(
    title: str,
    authors: Sequence[str],
    narrators: Sequence[str],
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> str:
    """Prompt for one audiobook recording: how it was cast and produced."""
    subject = [
        f"Title: {title}",
        f"Written by: {', '.join(authors) if authors else 'unknown'}",
        f"Narrated by: {', '.join(narrators) if narrators else 'unknown'}",
    ]
    intro = (
        "Tag how this one audiobook recording was cast and produced, and give a value for every field.\n\n"
        + "\n".join(subject)
    )
    return _assemble(intro, Entity.EDITION, vocabulary)
