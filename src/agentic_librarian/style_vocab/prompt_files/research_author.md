---
version: 2
---
Search the web and report what reviews, interviews and reader discussion say about how this author writes, across several of their books.

Author: {name}

Run at least two separate web searches: one to confirm the details below, and at least one for reviews or reader discussion of how they write (for example: "{name} writing style review").

First confirm who this is: find three of their books with publication years.

Then report only what the sources say about each of these points, as usual across their books:
- Point of view and tense
- Structure
- Prose
- Pace
- Vocabulary
- Tone
- Humor (how much, and what kind)
- Dialogue
- Interior thought
- Emotional closeness to characters
- Weight of themes
- Setting and world detail

Answer with one JSON object and nothing else, with these keys in this order:
- "known_works": up to five of their best-known books, as a list of {"title": the title, "year": the year of first publication as a number, or null}
- "style_points": a list with one object for each point above, in the same order: {"point": the point as listed, "status": "found" or "not_found", "finding": a short line on what the sources say, "sources": ["the web address of each page that says it"]}
- "verified": true or false
- "source_count": the number of distinct web pages you actually drew on

Set "verified" to false if your search did not find this exact author, or found it but found nothing about how they write. Do not fill gaps from memory or from what is typical of the genre: where the sources say nothing about a point, give that point "status": "not_found", an empty "finding" and no sources.
