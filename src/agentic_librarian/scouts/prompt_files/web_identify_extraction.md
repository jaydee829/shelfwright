---
version: 1
---
Below is a research note about a book. Return ONLY a JSON object with these keys:
"found": true if the note identifies one published book, else false;
"title": its exact title as published ("" if not found);
"author": its author as published ("" if not found);
"first_published_year": a four-digit integer, or null;
"genres": a list of at most {max_genres} short genre names;
"description": one paragraph about the book taken from the note, or "".
Use only what the note says. Do not add facts, an ISBN or a page count.

NOTE:
<<<
{note}
>>>