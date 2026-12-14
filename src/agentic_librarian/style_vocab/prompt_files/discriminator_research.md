---
version: 2
subject.book: how books are written
subject.narrator: how audiobook narrators perform
subject.edition: how audiobook recordings are cast and produced
query.book: book review writing style
query.narrator: audiobook narrator performance
query.edition: audiobook production
---
Run this web search first: "{term}" {query}

Then run at least one more web search for reviews or reader discussion that use the word "{term}" about {subject}.

From the pages those searches return, report, with a short line for each:
- Quotes: up to two short phrases, from different pages, that use "{term}" about {subject}
- Meaning: what the term means in those pages
- Usage: whether reviews, publisher copy or reader discussion use it that way, and how commonly
- Kind: whether it describes a quality of {subject}, or something else, such as a genre, a mood the reader feels, a plot element, praise or criticism, a person, a place, a series or a title
- Related terms: other terms those pages use for the same quality

End your answer with exactly these lines:
VERIFIED: true or false
SOURCES: the number of distinct web pages you actually drew on

Write VERIFIED: true only if your searches returned at least one page that uses "{term}" about {subject}. Answer only from those pages: where they say nothing about a point, write "not found" for that point.
