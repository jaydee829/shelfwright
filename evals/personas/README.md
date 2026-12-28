# Personas

A persona is a synthetic test reader for the Librarian evaluation suite: a short taste
description and the books that define it. Each persona is one TOML file in this directory,
named `<key>.toml`. Seeding (`evals/readers.py`, `seed_template_reader`) turns each file into
a template user (`eval-template+<key>@example.invalid`) in the eval template database, and
every case then runs against its own fresh copy of that user.

Personas name books by title and author, never by catalog id, so the same file works
against every snapshot of the catalog.

## Example

An illustration of the format, written for the key of a shipped persona; the shipped
`thriller_no_romance.toml` holds a longer history.

```toml
key = "thriller_no_romance"
description = "Reads mysteries and thrillers with clever plots; no romance subplots."
likes = ["amateur sleuths", "twisty plots", "village settings"]
dislikes = ["romance", "graphic violence"]

[[history]]
title = "The Thursday Murder Club"
author = "Richard Osman"
rating = 5
days_ago = 40
format = "audiobook"

[[history]]
title = "The No. 1 Ladies' Detective Agency"
author = "Alexander McCall Smith"
rating = 4
days_ago = 800

[[to_read]]
title = "Murder on the Orient Express"
author = "Agatha Christie"
```

## Fields

| Field | Required | Meaning |
|---|---|---|
| `key` | yes | The persona's id, `[a-z0-9_]+`. Must match the file name. Case files name personas by this key. |
| `description` | yes | A few sentences on the reader's taste, for people reading cases and results. |
| `likes` | yes | What the reader enjoys (may be empty). |
| `dislikes` | yes | What the reader avoids (may be empty). |
| `history` | yes | Finished reads (may be empty for a reader with no history). |
| `history.title` | yes | The book's title as the catalog spells it (case and extra spaces do not matter). |
| `history.author` | yes | An author credited on the book (as "Author", not translator or editor). |
| `history.rating` | no | 1 to 5; leave it out for an unrated read. |
| `history.days_ago` | yes | How many days before the seed date the book was finished; 0 or more. |
| `history.format` | no | `ebook` (default), `audiobook`, `paperback` or `hardcover`; common spellings such as "Kindle" or "Audible" are accepted. |
| `to_read` | no | Books on the reader's To Read list, each a `title` and `author`. |
| `dismissed` | no | Books the reader said are not for them, each a `title` and `author`. |

Unknown fields are refused, so a typo such as `day_ago` fails loudly instead of being ignored.

## History dates are "days ago"

A history date is stored as `days_ago`, not as a calendar date. Seeding writes each read as
`seed date - days_ago`, and each case moves every date forward by the days between the seed
date and the day the suite runs. A book finished "800 days ago" is therefore 800 days old in
every run, so rules that depend on today's date (the pitch cooldown, the re-read window) see
the same reader next month as today.

A re-read is a second entry for the same book with a different `days_ago`. The same book
twice on the same day is refused.

## Resolving books

Seeding finds each book by exact title (ignoring case and repeated spaces) and an author
credited on the work. When several works match, the one with the most tropes is used and
the seed report lists the book as ambiguous. A read is logged against the work's edition in
the entry's format, or any edition of the work if it has none in that format. Seeding never
adds books to the catalog: pick books that are in the snapshot.

Seeding fails, and writes nothing, when more than 5% of a persona's history, or any To Read
or dismissed book, is not in the catalog; the error lists every missing title and author.
