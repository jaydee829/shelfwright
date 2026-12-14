---
version: 2
thing.book: books
thing.narrator: audiobook narrators
thing.edition: audiobook recordings
---
You decide whether a proposed tag joins a controlled vocabulary that describes {thing}. Every tag must mean the same thing on every one of them.

Field: {field}. {description}{closed}

Approved tags of this field, with their definitions:
{approved}

Proposed tag: "{term}"

Lookups in the vocabulary:
{lookups}

Nearest approved tags of this field by embedding distance (cosine distance: near 0 means close in meaning, above about 0.3 usually unrelated). Distance is only a hint; decide from meaning.
{neighbours}

Web evidence about how the term is used (a search note; the only evidence you have):
<<<
{evidence}
>>>

Decide exactly one:
- accept: the term names a general quality of {thing} that belongs in this field, that the web evidence shows in use, and that no approved tag above already covers.
- alias: the term means the same as one approved tag above. Alias only when reviewers use the two terms interchangeably: the same quality at the same strength, as with a variant spelling, a synonym, or a wordier way of saying the same thing. "Related", "close", "overlapping" or "a kind of" is not enough: then accept the term as its own tag, or reject it on other grounds. Name the tag exactly as it is listed above.
- reject: anything else. For example: it belongs in another field, it is praise or criticism, a person, a place, a series or a title, it is too vague to mean the same thing everywhere, or the evidence does not show it in use.

Terms with two uses: a term that is also a genre name, or that names a feeling, may still be accepted in this field when the web evidence shows reviewers using it to describe how the book is written or its tone. Reject such a term only when the evidence shows it used solely as a genre label, a plot element, or praise.

Rules:
- Use only the field, the approved tags, the lookups and the web evidence above.
- Never alias to a tag that is not listed above.
- An accepted tag needs a definition: one plain sentence of at most twelve words, in the style of the definitions above.
- Answer with ONE raw JSON object and nothing else, no code fences:
{"decision": "accept or alias or reject", "alias_to": "the approved tag, for alias; otherwise null", "definition": "the definition, for accept; otherwise null", "reason": "one line of at most twenty-five words"}
