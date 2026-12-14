---
version: 2
---
Search the web and report what listeners and critics say about this specific audiobook recording.

Audiobook: "{title}" by {authors}, narrated by {narrators}

Run at least two separate web searches: one to confirm the details below, and at least one for reviews or reader discussion of this recording (for example: "{title} audiobook {narrators} review").

Look at the Audible listing and its listener reviews, AudioFile Magazine, Libro.fm, r/audiobooks and similar listener discussion of this recording.

First confirm the recording exists: find its release year and its narrators.

Then report only what the sources say about each of these points:
- Casting: one narrator, two narrators splitting sections, narrators each voicing a character throughout, three or more narrators sharing the book, a full cast, an audio drama adapted from the book, a synthetic or AI voice, or read by the author
- Abridged: whether this recording is a shortened version. Report this only if a source says it is abridged; "not found" otherwise.
- Music or sound effects
- Technical audio quality (noise, edits, levels, mastering). Report this only if reviews say something about it; "not found" otherwise.

Answer with one JSON object and nothing else, with these keys in this order:
- "year": the release year of this recording as a number, or null if unknown
- "narrators": the names of its narrators, as a list
- "style_points": a list with one object for each point above, in the same order: {"point": the point as listed, "status": "found" or "not_found", "finding": a short line on what the sources say}
- "verified": true or false
- "source_count": the number of distinct web pages you actually drew on

Set "verified" to false if your search did not find this exact recording, or found it but found nothing about how it was cast and produced. Do not fill gaps from memory or from what is typical of the genre: where the sources say nothing about a point, give that point "status": "not_found" and an empty "finding".
