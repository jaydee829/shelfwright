"""Step two of the two-step style scout: map an evidence note onto the vocabulary.

The classify prompt is built from the vocabulary, so the prompt and the validator cannot
drift. It names no book, author or narrator: the model sees only the evidence note from
``research.py`` and is told to leave a field empty when the note says nothing about it.
That is what stops it tagging from an author's reputation or a title's sound.

It also says nothing about an author's other books: asking for differences from an author
profile is what produced "darker than baseline" values.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

_SUBJECT = {
    Entity.WORK: "one book",
    Entity.AUTHOR: "one author's typical writing",
    Entity.NARRATOR: "one audiobook narrator's usual performance",
    Entity.EDITION: "one audiobook recording",
}

_RULES = """Rules:
- Use ONLY the evidence note. Do not use anything you know or assume about the subject, its title, its author, its narrator or its genre.
- If the note says nothing about a field, or says "not found", leave that field empty: null for a "choose one" field, [] for a "choose up to N" field. An empty field is a correct answer; a guess is not.
- Answer with ONE raw JSON object and nothing else. No prose, no code fences.
- Use exactly the keys listed under Fields. Do not add keys. Do not nest objects.
- A "choose one" field takes one tag as a JSON string, copied exactly from its list.
- A "choose up to N" field takes a JSON list of tags copied exactly from its list.
- Only when the note clearly describes a quality that no listed tag fits, you may put one new tag of your own in a "choose up to N" list. A new tag is Title Case, one to three words, letters and hyphens only, and names a general quality that could apply to many books, narrators or recordings. You may never add a tag to a "choose one" field.
- Never write a name of any kind: no character, author, narrator, series, place or title.
- Never write parentheses, numbers, explanations, or hedges and comparisons such as "mostly", "somewhat", "usually" or "than". A tag applies or it does not.
- Do not report praise, criticism or what reviewers thought of the quality, except where a field asks for it."""


def _field_block(style_field: StyleField) -> str:
    choice = "choose one; listed from low to high" if style_field.is_scale else f"choose up to {style_field.max_tags}"
    lines = [f"{style_field.name} ({choice}): {style_field.description}"]
    lines.extend(f"  - {tag.name}: {tag.definition}" for tag in style_field.approved_tags)
    return "\n".join(lines)


def fields_block(entity: Entity, vocabulary: Vocabulary = SEED_VOCABULARY, only: Sequence[str] | None = None) -> str:
    """The "Fields" section of a prompt: each field, how many tags it takes, and its tags
    with definitions. ``only`` narrows it to the named fields."""
    return "\n\n".join(_field_block(f) for f in vocabulary.fields_for(entity) if only is None or f.name in only)


def build_classify_prompt(entity: Entity, evidence: str, vocabulary: Vocabulary = SEED_VOCABULARY) -> str:
    """Prompt that maps an evidence note onto the entity's fields.

    Args:
        entity: What the note describes; selects the fields offered.
        evidence: The research note text.
        vocabulary: Fields and approved tags to offer.

    Returns:
        The prompt text.
    """
    fields = fields_block(entity, vocabulary)
    return (
        f"Below is an evidence note about {_SUBJECT[entity]}, gathered from the web. "
        "Tag it using the fields that follow.\n\n"
        f"{_RULES}\n\n"
        f"Fields:\n\n{fields}\n\n"
        "Evidence note:\n<<<\n"
        f"{evidence.strip()}\n"
        ">>>\n"
    )
