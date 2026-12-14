"""Step two of the two-step style scout: map an evidence note onto the vocabulary.

The classify prompt is built from the vocabulary, so the prompt and the validator cannot
drift. It names no book, author or narrator: the model sees only the evidence note from
``research.py`` and is told to leave a field empty when the note says nothing about it.
That is what stops it tagging from an author's reputation or a title's sound.

It also says nothing about an author's other books: asking for differences from an author
profile is what produced "darker than baseline" values.

The wording is ``prompt_files/classify.md`` (ADR-079), whose front matter holds the few
words that name each kind of subject; the field listing is computed here, from the
vocabulary the caller passes. Production passes the database's (``service.load_vocabulary``),
so a tag the discriminator accepts is offered from the next scout on and a removed one is not
(ADR-085); with the seeded tags only, the listing is byte-identical to the seed's.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

CLASSIFY_PROMPT = "classify"


def _field_block(style_field: StyleField) -> str:
    if style_field.is_scale:
        choice = "choose one; listed from low to high"
    elif style_field.closed:
        # The classify file's rules invite one new tag in a "choose up to N" list; a closed
        # list says here, on its own line, that it takes none (the validator refuses one too).
        choice = f"choose up to {style_field.max_tags}; a closed list: never add a tag of your own"
    else:
        choice = f"choose up to {style_field.max_tags}"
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
    prompt = prompt_store.load(CLASSIFY_PROMPT)
    return prompt.render(
        subject=prompt.value(f"subject.{entity.value}"),
        fields=fields_block(entity, vocabulary),
        evidence=evidence.strip(),
    )
