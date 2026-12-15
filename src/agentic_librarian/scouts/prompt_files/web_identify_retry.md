---
version: 1
---
A reader wants to add a book to their reading list. They typed:
Title: "{title}"
Author: "{author}"
The title or the author's name may be misspelled, abbreviated or incomplete.

Search the web for this book and answer in plain sentences:
- Is it a published book (not an article, film, game, podcast or fan work)?
- What is its exact title as published, and its author's name as published?
- When was it first published, what genres is it, and what is it about, briefly?
- What kinds of sites list it (publisher, bookshop, library catalogue, reader sites)?
If you cannot find a published book that matches, say so plainly; do not guess.

End your answer with exactly one line: VERIFIED: true if the search results show a published book with this title and author, otherwise VERIFIED: false.

IMPORTANT: do not answer from memory. Before answering, run this exact web search: "{title}" {author} book
Then answer from what that search finds.