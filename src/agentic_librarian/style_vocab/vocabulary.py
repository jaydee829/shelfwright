"""Seed style vocabulary: the single source of truth for fields, scales, tags and definitions.

The scout prompts, the validator and (later) the migration that seeds the vocabulary table
all read this module. Two kinds of field exist:

* ``scale`` fields hold exactly one tag from a fixed, ordered, CLOSED list (low -> high).
  A scout may not propose a new scale tag.
* ``tags`` fields hold up to ``max_tags`` tags from a SEEDED list. A scout may propose a new
  tag; a proposal that passes the shape rules is recorded as ``proposed`` and stays invisible
  to consumers until the discriminator accepts it (``discriminator.py``). A ``closed`` list
  (``performance_type``) takes no proposals, like a scale: its tags change only through a
  migration the owner approves.

The seed holds approved tags only. ``TagStatus`` and ``Tag.alias_to`` exist so the same types
can describe the database vocabulary once it has proposed, rejected and aliased rows.

Design record: docs/superpowers/specs/2026-12-11-style-vocabulary-design.md.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class Entity(StrEnum):
    """What a style field describes."""

    WORK = "work"
    AUTHOR = "author"
    NARRATOR = "narrator"
    # An audiobook edition: how one recording was cast and produced.
    EDITION = "edition"


class FieldKind(StrEnum):
    """Single ordered scale versus pick-several tag list."""

    SCALE = "scale"
    TAGS = "tags"


class TagStatus(StrEnum):
    """Approval state of a vocabulary row. Consumers read ``APPROVED`` only."""

    APPROVED = "approved"
    PROPOSED = "proposed"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Tag:
    """One vocabulary value.

    Attributes:
        name: The stored value, Title Case, one to three words.
        definition: One-line meaning shown to the scout and to reviewers.
        status: Approval state.
        alias_to: For a rejected tag, the approved tag the same suggestion resolves to.
    """

    name: str
    definition: str
    status: TagStatus = TagStatus.APPROVED
    alias_to: str | None = None


@dataclass(frozen=True)
class StyleField:
    """One style field and its allowed values.

    Attributes:
        name: The attribute type, as stored on the link tables today.
        entities: Which entities carry this field.
        kind: ``scale`` (exactly one, ordered, closed) or ``tags`` (up to ``max_tags``, seeded).
        max_tags: Maximum tags per entity; always 1 for a scale.
        tags: Allowed values. For a scale the order is low -> high and is the scale position.
        description: What the field measures, shown in the prompt.
        radar_axis: Analysis radar axis this scale feeds, if any.
        cloud: Whether the Analysis style cloud counts this field.
        closed: A list field that takes no proposals (owner decision 2026-12-13 for
            ``performance_type``): the prompt does not invite one and the validator refuses one.
    """

    name: str
    entities: tuple[Entity, ...]
    kind: FieldKind
    max_tags: int
    tags: tuple[Tag, ...]
    description: str
    radar_axis: str | None = None
    cloud: bool = False
    closed: bool = False

    @property
    def is_scale(self) -> bool:
        return self.kind is FieldKind.SCALE

    @property
    def accepts_proposals(self) -> bool:
        """Whether a scout may propose a new tag here: a list field that is not closed."""
        return not self.is_scale and not self.closed

    @property
    def approved_tags(self) -> tuple[Tag, ...]:
        return tuple(t for t in self.tags if t.status is TagStatus.APPROVED)

    @property
    def approved_names(self) -> tuple[str, ...]:
        return tuple(t.name for t in self.approved_tags)

    def tag(self, name: str) -> Tag | None:
        """Exact, case-sensitive lookup of a tag row in any status."""
        return next((t for t in self.tags if t.name == name), None)

    def position(self, name: str) -> int | None:
        """Zero-based scale position of an approved tag; None for a tags field or unknown tag."""
        if not self.is_scale:
            return None
        names = self.approved_names
        return names.index(name) if name in names else None

    def position_score(self, name: str) -> float | None:
        """Radar scoring option B: scale position divided by (steps - 1), in [0, 1]."""
        pos = self.position(name)
        steps = len(self.approved_names)
        if pos is None or steps < 2:
            return None
        return pos / (steps - 1)


@dataclass(frozen=True)
class Vocabulary:
    """A set of style fields. Built from the seed here; later from the database table."""

    fields: tuple[StyleField, ...]
    _by_key: Mapping[tuple[Entity, str], StyleField] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_key: dict[tuple[Entity, str], StyleField] = {}
        for f in self.fields:
            for entity in f.entities:
                if (entity, f.name) in by_key:
                    raise ValueError(f"duplicate style field {f.name!r} for {entity.value}")
                by_key[(entity, f.name)] = f
        object.__setattr__(self, "_by_key", by_key)

    def fields_for(self, entity: Entity) -> tuple[StyleField, ...]:
        """Fields that apply to ``entity``, in prompt order."""
        return tuple(f for f in self.fields if entity in f.entities)

    def get(self, entity: Entity, name: str) -> StyleField | None:
        return self._by_key.get((entity, name))

    def words(self) -> frozenset[str]:
        """Every lower-cased word used by an approved tag. The name check treats these as
        ordinary vocabulary, so a title that happens to contain "Dark" does not veto a tag."""
        out: set[str] = set()
        for f in self.fields:
            for name in f.approved_names:
                out.update(split_words(name))
        return frozenset(out)


def split_words(value: str) -> list[str]:
    """Lower-cased words of a tag, splitting on spaces and hyphens."""
    return [w for w in value.lower().replace("-", " ").split() if w]


def _tags(pairs: Iterable[tuple[str, str]]) -> tuple[Tag, ...]:
    return tuple(Tag(name, definition) for name, definition in pairs)


_BOOK = (Entity.WORK, Entity.AUTHOR)
_NARRATOR = (Entity.NARRATOR,)
_EDITION = (Entity.EDITION,)


def _scale(
    name: str,
    entities: tuple[Entity, ...],
    description: str,
    pairs: Iterable[tuple[str, str]],
    radar_axis: str | None = None,
) -> StyleField:
    return StyleField(name, entities, FieldKind.SCALE, 1, _tags(pairs), description, radar_axis=radar_axis)


def _multi(
    name: str,
    entities: tuple[Entity, ...],
    max_tags: int,
    description: str,
    pairs: Iterable[tuple[str, str]],
    cloud: bool = False,
    closed: bool = False,
) -> StyleField:
    return StyleField(name, entities, FieldKind.TAGS, max_tags, _tags(pairs), description, cloud=cloud, closed=closed)


SEED_FIELDS: tuple[StyleField, ...] = (
    # --- Work and author: closed scales, low -> high, one per radar axis ---
    _scale(
        "pacing",
        _BOOK,
        "How quickly the story moves. Pick the dominant pace.",
        [
            ("Slow-Burn", "Events build gradually over long stretches."),
            ("Measured", "Steady and unhurried, without rush."),
            ("Brisk", "Moves quickly with little lingering."),
            ("Fast-Paced", "Constant forward drive and rapid scene turnover."),
        ],
        radar_axis="pace",
    ),
    _scale(
        "prose_density",
        _BOOK,
        "How much each sentence carries.",
        [
            ("Spare", "Few words and the barest detail."),
            ("Lean", "Economical and clear."),
            ("Balanced", "Neither stripped nor heavy."),
            ("Dense", "Packed sentences that ask for slow reading."),
            ("Ornate", "Elaborate, decorated sentences."),
        ],
        radar_axis="density",
    ),
    _scale(
        "thematic_depth",
        _BOOK,
        "How much weight the themes carry.",
        [
            ("Light", "Written to entertain."),
            ("Moderate", "Themes are present but secondary to the story."),
            ("Weighty", "Serious themes sit at the centre."),
            ("Philosophical", "Ideas and argument drive the book."),
        ],
        radar_axis="depth",
    ),
    _scale(
        "interiority",
        _BOOK,
        "How much of the book happens inside the characters' heads.",
        [
            ("Plot-Focused", "External action with little inner life shown."),
            ("Balanced Interiority", "Action and thought share the page."),
            ("Introspective", "Frequent access to the characters' thoughts."),
            ("Deeply Interior", "The narrative lives inside a mind."),
        ],
        radar_axis="inner_focus",
    ),
    _scale(
        "humor",
        _BOOK,
        "How much humor the book has (the amount, not the kind).",
        [
            ("Serious", "No intended humor."),
            ("Occasional Humor", "Light moments in a serious book."),
            ("Humorous", "Humor is a steady presence."),
            ("Comedic", "Written to be funny throughout."),
        ],
        radar_axis="humor",
    ),
    _scale(
        "emotional_distance",
        _BOOK,
        "How close the writing stands to its characters' feelings, from cold to warm.",
        [
            ("Clinical", "Cold and observational."),
            ("Detached", "Emotion is held at arm's length."),
            ("Restrained", "Feeling is present but understated."),
            ("Warm", "Affectionate toward its characters."),
            ("Intimate", "Very close emotional access."),
        ],
        radar_axis="warmth",
    ),
    _scale(
        "lexicon",
        _BOOK,
        "How demanding the vocabulary is.",
        [
            ("Plain", "Simple, common words."),
            ("Everyday", "Contemporary conversational vocabulary."),
            ("Elevated", "Literary, refined word choice."),
            ("Erudite", "Learned or rare vocabulary that may need a dictionary."),
        ],
        radar_axis="lexicon",
    ),
    _scale(
        "world_building",
        _BOOK,
        "How much of the setting is built on the page.",
        [
            ("Minimal", "The setting is barely sketched."),
            ("Light-Touch", "Enough setting to ground the story."),
            ("Immersive", "A richly realised setting."),
            ("Expansive", "Extensive histories, systems and cultures."),
        ],
        radar_axis="world_building",
    ),
    # --- Work and author: seeded pick-several lists ---
    _multi(
        "humor_style",
        _BOOK,
        2,
        "The kind of humor, when the book has any. Leave empty for a Serious book.",
        [
            ("Dry", "Understated and deadpan."),
            ("Witty", "Clever wordplay."),
            ("Satirical", "Mocks in order to criticise."),
            ("Slapstick", "Physical and farcical."),
            ("Dark Humor", "Jokes about grim subjects."),
            ("Snarky", "Sarcastic narration or banter."),
            ("Absurdist", "Comedy from the illogical."),
            ("Whimsical", "Gentle, fanciful, playful comedy."),
        ],
    ),
    _multi(
        "perspective",
        _BOOK,
        # Two grammatical persons (a book can be told in more than one), one viewpoint
        # count, and the two modifiers (Unreliable Narrator, Present Tense).
        5,
        "Who tells the story and through how many viewpoints. A book told in more than one person gets each.",
        [
            ("First-Person", "Told as I."),
            ("Second-Person", "Told as you."),
            ("Third-Person Limited", "Third person, confined to one character's view at a time."),
            ("Third-Person Omniscient", "An all-knowing narrator."),
            ("Single POV", "One viewpoint character throughout."),
            ("Dual POV", "Two alternating viewpoint characters."),
            ("Rotating POVs", "Three or more viewpoint characters in turn."),
            ("Ensemble Cast", "Many viewpoints with no single lead."),
            ("Unreliable Narrator", "The narrator's account cannot be fully trusted."),
            ("Present Tense", "Narrated in the present tense."),
        ],
        cloud=True,
    ),
    _multi(
        "narrative_structure",
        _BOOK,
        3,
        "How the book is put together.",
        [
            ("Linear", "Events in chronological order."),
            ("Nonlinear Timeline", "Events told out of order."),
            ("Dual Timeline", "Two time periods alternate."),
            ("Frame Story", "A story told inside another."),
            ("Epistolary", "Told through letters, diaries or similar."),
            ("Mixed Media", "Includes documents, transcripts, articles or lists."),
            ("Interludes", "Short breaks from the main thread."),
            ("Short Chapters", "Many brief chapters."),
            ("Episodic", "Self-contained episodes in sequence."),
            ("Braided Storylines", "Separate plot lines that converge."),
            ("Story Collection", "Separate stories in one volume."),
            ("Stream of Consciousness", "An unfiltered flow of thought."),
        ],
        cloud=True,
    ),
    _multi(
        "tone",
        _BOOK,
        3,
        "The attitude of the writing. Not the reader's mood, and not the genre.",
        [
            ("Dark", "Dwells on grim or disturbing material."),
            ("Grim", "Harsh and unsparing."),
            ("Atmospheric", "A strong sense of place and mood."),
            ("Brooding", "Darkly thoughtful."),
            ("Melancholic", "Sadly reflective."),
            ("Elegiac", "Mournful about loss."),
            ("Suspenseful", "Sustained tension about what comes next."),
            ("Foreboding", "A steady sense of coming harm."),
            ("Gritty", "Rough, unglamorous realism."),
            ("Cynical", "Distrustful of motives."),
            ("Irreverent", "Mocks what others hold sacred."),
            ("Playful", "Light and teasing."),
            ("Hopeful", "Expects good outcomes."),
            ("Heroic", "Celebrates courage."),
            ("Nostalgic", "Fond of a past time."),
            ("Earnest", "Sincere, without irony."),
            ("Emotionally Intense", "High emotional pressure."),
        ],
        cloud=True,
    ),
    _multi(
        "style",
        _BOOK,
        3,
        "The manner of the prose.",
        [
            ("Lyrical", "Musical, graceful sentences."),
            ("Flowery Prose", "Showy, decorative phrasing."),
            ("Transparent Prose", "Language that does not draw attention to itself."),
            ("Utilitarian Grammar", "Functional sentences that serve the plot."),
            ("Detailed Imagery", "Rich sensory description."),
            ("Cinematic", "Reads like scenes on a screen."),
            ("Minimalist", "Very few words, with much left unsaid."),
            ("Conversational", "Sounds like natural speech."),
            ("Journalistic", "Plain and factual, like reporting."),
            ("Scholarly", "Academic in manner."),
            ("Aphoristic", "Brief, quotable statements."),
            ("Figurative", "Heavy use of metaphor and simile."),
            ("Rhythmic", "A strong cadence."),
            ("Punchy", "Short, forceful sentences."),
            ("Discursive", "Wanders through tangents."),
            ("Fragmentary", "Built from incomplete pieces."),
            ("Experimental", "Breaks conventional form."),
            ("Formal", "Follows conventional, official standards."),
        ],
        cloud=True,
    ),
    _multi(
        "dialogue_style",
        _BOOK,
        2,
        "How the characters talk.",
        [
            ("Naturalistic", "Sounds like real people talking."),
            ("Witty Banter", "Quick, clever exchanges."),
            ("Dialogue-Heavy", "Much of the book is conversation."),
            ("Sparse Dialogue", "Little conversation; narration carries the book."),
            ("Terse", "Short, clipped exchanges."),
            ("Formal Dialogue", "Characters speak in a formal register."),
            ("Stylized Dialogue", "Deliberately heightened or theatrical speech."),
            ("Distinct Character Voices", "Each character speaks recognisably."),
            ("Subtext-Heavy", "Meaning sits under what is said."),
        ],
        cloud=True,
    ),
    # --- Narrator: closed scales ---
    _scale(
        "pacing",
        _NARRATOR,
        "The narrator's usual speed of delivery.",
        [
            ("Slow-Paced", "Deliberately slow."),
            ("Measured", "Even and unhurried."),
            ("Brisk", "Quick and energetic."),
            ("Rapid-Fire", "Very fast."),
        ],
    ),
    _scale(
        "voice_differentiation",
        _NARRATOR,
        "How far the narrator separates characters by voice.",
        [
            ("Unvoiced Reading", "One voice for everything."),
            ("Partially Voiced", "Main characters are distinct; the rest sound alike."),
            ("Fully Voiced", "Every character has a distinct voice."),
            ("Diverse Voices", "A very wide cast of clearly different voices."),
        ],
    ),
    _scale(
        "gender_range",
        _NARRATOR,
        "How the narrator handles characters of another gender.",
        [
            ("Own-Gender Focus", "Characters of other genders are lightly differentiated."),
            ("Cross-Gender Voices", "Characters of other genders are performed distinctly."),
        ],
    ),
    _scale(
        "consistency",
        _NARRATOR,
        "How well voices and tone hold over a long listen.",
        [
            ("Uneven", "Voices or tone drift within a book."),
            ("Steady", "Voices and tone hold across a book."),
            ("Unwavering", "Voices and tone hold across a long series."),
        ],
    ),
    # --- Narrator: seeded pick-several lists ---
    _multi(
        "accent_dialect",
        _NARRATOR,
        2,
        "How the narrator uses accents. Never name a country, region or language.",
        [
            ("Neutral Accent", "No marked regional accent."),
            ("Native Accent", "Reads in a marked accent of their own."),
            ("Multiple Accents", "Performs several accents."),
            ("Character Dialects", "Gives characters regional dialects."),
            ("Multilingual", "Performs in more than one language."),
        ],
    ),
    _multi(
        "pitch_tone",
        _NARRATOR,
        2,
        "The register and texture of the voice.",
        [
            ("Deep Voice", "A low register."),
            ("Mid-Range Voice", "A middle register."),
            ("Light Voice", "A high or light register."),
            ("Warm Timbre", "Soft and rounded."),
            ("Gravelly", "Rough-textured."),
            ("Smooth", "Silky and even."),
            ("Crisp", "Sharp articulation."),
            ("Resonant", "Full and booming."),
        ],
    ),
    _multi(
        "emotional_range",
        _NARRATOR,
        2,
        "The manner of delivery.",
        [
            ("Understated", "Low-key."),
            ("Deadpan", "Flat, for comic effect."),
            ("Expressive", "Emotion is clearly voiced."),
            ("Theatrical", "Large and dramatic."),
            ("Intimate", "Close and confiding."),
            ("Conversational", "Like talking to a friend."),
            ("Authoritative", "Confident and commanding."),
            ("Energetic", "Lively, with high energy."),
        ],
    ),
    # --- Audiobook edition: the recording, not the narrator ---
    _scale(
        "production_quality",
        _EDITION,
        "The technical quality of this recording.",
        [
            ("Rough Audio", "Noticeable noise, edits or level changes."),
            ("Clean Audio", "No distracting technical faults."),
            ("Studio Polish", "High-end recording and mastering."),
        ],
    ),
    # Closed (owner, 2026-12-13): the industry's production categories are all listed, so a
    # proposal here could only be a misspelling or a non-category. Four tags fit at once
    # (Dramatized + Full Cast + Sound Design + Abridged is a real combination). The last four
    # tags, and "Two" in Dual Narration, came with migration d0e1f2a3b4c5 (ADR-085).
    _multi(
        "performance_type",
        _EDITION,
        4,
        "How this recording is cast and produced.",
        [
            ("Solo Narration", "One narrator for the whole book."),
            ("Dual Narration", "Two narrators split sections by viewpoint."),
            ("Duet Narration", "Each narrator voices their own character throughout."),
            ("Full Cast", "A voice actor for each character."),
            ("Read by Author", "The author narrates."),
            ("Sound Design", "Music or sound effects."),
            ("Multicast", "Three or more narrators share the book, without a voice for each character."),
            ("Dramatized", "The book adapted into a script and performed as an audio drama."),
            ("AI Narration", "A synthetic or AI-generated voice."),
            ("Abridged", "A shortened version of the text."),
        ],
        closed=True,
    ),
)

SEED_VOCABULARY = Vocabulary(SEED_FIELDS)
