---
version: 2
---
Search the web and report what listeners and critics say about this audiobook narrator's performances, across several titles.

Narrator: {name}

Run at least two separate web searches: one to confirm the details below, and at least one for reviews or reader discussion of their narration (for example: "{name} narrator review").

Look at Audible listings and listener reviews, AudioFile Magazine reviews, Libro.fm, r/audiobooks and similar listener discussion.

First confirm who this is: find three audiobooks they narrated.

Then report only what the sources say about each of these points:
- Speed of delivery
- How distinctly they voice different characters
- How they voice characters of another gender
- Accents and dialects (describe the skill, do not just list places)
- Pitch and texture of the voice
- Manner of delivery (understated, theatrical, conversational and so on)
- Whether voices and tone stay consistent across a long book or series. Report this only if reviews say something about it.

Answer with one JSON object and nothing else, with these keys in this order:
- "known_recordings": up to five audiobooks they narrated, as a list of titles
- "style_points": a list with one object for each point above, in the same order: {"point": the point as listed, "status": "found" or "not_found", "finding": a short line on what the sources say, "sources": ["the web address of each page that says it"]}
- "verified": true or false
- "source_count": the number of distinct web pages you actually drew on

Set "verified" to false if your search did not find this exact narrator, or found it but found nothing about how they perform. Do not fill gaps from memory or from what is typical of the genre: where the sources say nothing about a point, give that point "status": "not_found", an empty "finding" and no sources.
