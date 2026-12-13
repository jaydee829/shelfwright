---
version: 1
subject.book: how books are written
subject.narrator: how audiobook narrators perform
subject.edition: how audiobook recordings are cast and produced
query.book: book review writing style
query.narrator: audiobook narrator performance
query.edition: audiobook production
---
Search the web and report how reviewers, critics, publishers and readers use the term "{term}" when they describe {subject}.

Run at least one web search for the term in that sense (for example: "{term}" {query}).

Then report, with a short line for each, only what the sources say:
- Meaning: what the term means when it is used about {subject}
- Usage: whether reviews, publisher copy or reader discussion use it that way, and how commonly
- Kind: whether it describes a quality of {subject}, or something else, such as a genre, a mood the reader feels, a plot element, praise or criticism, a person, a place, a series or a title
- Related terms: other terms the sources use for the same quality

End your answer with exactly these lines:
VERIFIED: true or false
SOURCES: the number of distinct web pages you actually drew on

Write VERIFIED: false if your searches found no page that uses this term about {subject}. Do not fill gaps from memory: where the sources say nothing about a point, write "not found" for that point.
