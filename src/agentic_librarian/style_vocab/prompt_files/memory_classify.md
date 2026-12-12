---
version: 1
thing.work: book
thing.author: author's writing
thing.narrator: narrator's performances
thing.edition: audiobook recording
---
Tag this {thing} from your own knowledge of it: {subject}

Rules:
- Answer from what you actually remember of this {thing}. If you are not sure about a field, leave it empty: null for a "choose one" field, [] for a "choose up to N" field. An empty field is a correct answer; a guess is not.
- Do not infer from the genre, the title or what is typical.
- Answer with ONE raw JSON object and nothing else. No prose, no code fences.
- Use exactly the keys listed under Fields. Do not add keys. Do not nest objects.
- A "choose one" field takes one tag as a JSON string, copied exactly from its list.
- A "choose up to N" field takes a JSON list of tags copied exactly from its list. Do not invent new tags.
- Never write a name of any kind, parentheses, numbers, explanations, or hedges and comparisons.

Fields:

{fields}
