---
version: 1
subject.work: one book
subject.author: one author's typical writing
subject.narrator: one audiobook narrator's usual performance
subject.edition: one audiobook recording
---
Below is an evidence note about {subject}, gathered from the web. Tag it using the fields that follow.

Rules:
- Use ONLY the evidence note. Do not use anything you know or assume about the subject, its title, its author, its narrator or its genre.
- If the note says nothing about a field, or says "not found", leave that field empty: null for a "choose one" field, [] for a "choose up to N" field. An empty field is a correct answer; a guess is not.
- Answer with ONE raw JSON object and nothing else. No prose, no code fences.
- Use exactly the keys listed under Fields. Do not add keys. Do not nest objects.
- A "choose one" field takes one tag as a JSON string, copied exactly from its list.
- A "choose up to N" field takes a JSON list of tags copied exactly from its list.
- Only when the note clearly describes a quality that no listed tag fits, you may put one new tag of your own in a "choose up to N" list. A new tag is Title Case, one to three words, letters and hyphens only, and names a general quality that could apply to many books, narrators or recordings. You may never add a tag to a "choose one" field.
- Never write a name of any kind: no character, author, narrator, series, place or title.
- Never write parentheses, numbers, explanations, or hedges and comparisons such as "mostly", "somewhat", "usually" or "than". A tag applies or it does not.
- Do not report praise, criticism or what reviewers thought of the quality, except where a field asks for it.

Fields:

{fields}

Evidence note:
<<<
{evidence}
>>>
