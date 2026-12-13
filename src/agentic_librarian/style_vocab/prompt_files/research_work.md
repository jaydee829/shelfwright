---
version: 2
---
Search the web and report what reviews, publisher copy and reader discussion say about how this book is written.

Book: "{title}" by {authors}{series_line}

Run at least two separate web searches: one to confirm the details below, and at least one for reviews or reader discussion of its writing (for example: "{title} {authors} review writing style").

First confirm the book exists: find its year of first publication and its series (or that it is a standalone).

Then report only what the sources say about each of these points:
- Point of view and number of viewpoint characters
- Tense
- Structure (timeline, framing, chapter style, documents or letters)
- Prose (plain or ornate, sentence style, imagery)
- Pace
- Vocabulary
- Tone
- Humor (how much, and what kind)
- Dialogue
- How much of the book is the characters' inner thoughts
- Emotional closeness to the characters
- Weight of the themes
- How much setting and world detail is on the page

Answer with one JSON object and nothing else, with these keys in this order:
- "year": the year of first publication as a number, or null if unknown
- "series": the series name, or "none" for a standalone, or "unknown"
- "series_position": this book's number in the series as a number, or null
- "style_points": a list with one object for each point above, in the same order: {"point": the point as listed, "status": "found" or "not_found", "finding": a short line on what the sources say, "sources": ["the web address of each page that says it"]}
- "verified": true or false
- "source_count": the number of distinct web pages you actually drew on

Set "verified" to false if your search did not find this exact book, or found it but found nothing about how it is written. Do not fill gaps from memory or from what is typical of the genre: where the sources say nothing about a point, give that point "status": "not_found", an empty "finding" and no sources.
