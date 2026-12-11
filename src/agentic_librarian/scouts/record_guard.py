"""Is a catalog source's record the book that was asked for? (GH #145, ADR-075)

Both API scouts search by words and can hand back a different book: a more-read series opener
for a sequel, a first hit that only shares a word. Before this guard that book's ISBN, page
count, description and genres landed on the work asked for, and prod ended up with one ISBN on
several works. `ScoutManager.enrich` is the only place a scout record enters a persisted row;
it asks `judge_record` about each catalog source's record and discards, whole, a record that
is refused. A refusal of every source means "book not found", so the rule has to accept the
ways one book's title is commonly written.

THE RULE. The record's title is its title plus its subtitle where the source gives one
separately. Generic descriptor subtitles (": A Novel", ": A LitRPG/Gamelit Adventure") are
dropped from both titles first. Then:

- DIRECT: the titles are equal under `pitches.title_match` folding, or equal once a trailing
  series parenthetical is removed. The record is accepted unless it lists contributors and
  none of them is the author.
- SUBTITLE: one title equals the other's part before a colon or before ", or" ("The Hobbit" /
  "The Hobbit, or There and Back Again"). A series name in front of a colon has the same
  shape ("Dune" / "Dune: House Atreides"), so this weaker match is accepted only when ALL of:
    * the source's own results held no direct match (`direct_candidate` is False; selection
      prefers a direct match, and a source that does not say gets no weaker match);
    * the record lists contributors and one of them is the author;
    * the two titles hold the same numbers ("Saga: Volume 2" is not "Saga");
    * when the record's title is the longer one and the record is past position 1 of a
      series named like the title asked for, it is refused (asked "Mistborn", record
      "Mistborn: The Well of Ascension", position 2);
    * when the title ASKED FOR is the longer one, the source must say which series the
      record belongs to (`series_names`), and the record's title must not be one of them:
      a book that names its series, asked for with something after the colon, is taken to be
      another volume. A source with no series data (Google Books) gets no match this way.
- Anything else is another book.

RESIDUALS, by design of a check on titles, names and what the source says about series:
- Two books with the same title and a matching author name pass as DIRECT.
- Google Books gives no series data. Asked for a short title that is also a series name,
  with only a later volume "Series: Volume Title" by the same author among its results and
  no direct match, the weaker match passes.
- Hardcover series data is trusted as given; a record with no series listed is treated as
  not being a series opener.
- Mirrored titles ("Of Dawn and Darkness" / "Of Darkness and Dawn") are refused only because
  they are different strings; nothing here knows they are a pair.
- The edition's format is not checked.
"""

from __future__ import annotations

import re
import unicodedata

NO_MATCH, SUBTITLE, DIRECT = 0, 1, 2

# A trailing subtitle that only says what kind of book it is. Small and explicit on purpose:
# ": A Novel", ": Stories", ": An Epic Fantasy Adventure" (up to three words between the
# article and the kind). ": The Final Empire" is a title, not a descriptor.
_DESCRIPTOR = re.compile(
    r"\s*:\s*(?:an?\s+(?:[^\s:]+\s+){0,3})?"
    r"(?:novel|novella|memoir|thriller|mystery|adventure|romance|story|stories)\s*$",
    re.IGNORECASE,
)
# "The Hobbit, or There and Back Again"
_OR_SUBTITLE = re.compile(r",\s+or[\s,]", re.IGNORECASE)


def strip_descriptor(title: str) -> str:
    """`title` without a trailing generic descriptor subtitle; unchanged if that is all it is."""
    stripped = _DESCRIPTOR.sub("", title)
    return stripped if stripped.strip() else title


def record_title(title: object, subtitle: object = None) -> str | None:
    """A record's full title: `title: subtitle` when the source gives the subtitle apart."""
    if not isinstance(title, str) or not title.strip():
        return None
    if isinstance(subtitle, str) and subtitle.strip():
        return f"{title}: {subtitle}"
    return title


def _numbers(title: str) -> frozenset[str]:
    return frozenset(re.findall(r"\d+", unicodedata.normalize("NFKC", title)))


def title_tier(record: str | None, asked: str) -> tuple[int, str | None]:
    """How a record's full title names the title asked for.

    Args:
        record: The record's full title (`record_title`).
        asked: The title the scouts were asked for.

    Returns:
        The tier (DIRECT, SUBTITLE or NO_MATCH) and, for SUBTITLE, which title is the longer
        one: "record" or "asked".
    """
    # Imported here: title_match imports enrichment.two_phase, which imports the scouts.
    from agentic_librarian.pitches import title_match

    if not record or not isinstance(asked, str):
        return NO_MATCH, None
    record, asked = strip_descriptor(record), strip_descriptor(asked)
    strength = title_match.match_strength(record, asked)
    if strength == title_match.DIRECT:
        return DIRECT, None
    if strength == title_match.BY_COLON:
        longer = len(title_match.fold_title(record)) > len(title_match.fold_title(asked))
        return SUBTITLE, "record" if longer else "asked"
    for long_title, short_title, longer in ((record, asked, "record"), (asked, record, "asked")):
        cut = _OR_SUBTITLE.search(long_title)
        if cut and title_match.match_strength(long_title[: cut.start()], short_title) == title_match.DIRECT:
            return SUBTITLE, longer
    return NO_MATCH, None


def _name_tokens(name: object) -> frozenset[str]:
    """A person's name as a set of lowercase words, without accents or punctuation."""
    if not isinstance(name, str):
        return frozenset()
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", name) if not unicodedata.combining(ch))
    return frozenset(re.sub(r"[^\w]+", " ", plain.casefold()).split())


def author_listed(author: str, names: list) -> bool | None:
    """Whether `names` include `author`: one name's words contain the other's ("Dennis
    Taylor" / "Dennis E. Taylor").

    Returns:
        None when there is nothing to compare: no author asked for, or no usable name listed.
    """
    wanted = _name_tokens(author)
    listed = [tokens for tokens in (_name_tokens(name) for name in names) if tokens]
    if not wanted or not listed:
        return None
    return any(tokens <= wanted or wanted <= tokens for tokens in listed)


def contributor_names(record: dict) -> list:
    """The names a record lists, whatever shape a scout gave its contributors."""
    contributors = record.get("contributors")
    if not isinstance(contributors, list):
        return []
    return [c.get("name") for c in contributors if isinstance(c, dict)]


def is_direct_candidate(title: object, subtitle: object, names: list, *, asked: str, author: str) -> bool:
    """Whether one search result is a direct match for the book asked for: its title matches
    directly and its listed authors, if any, include the author. Selection reports whether
    any result was one (`direct_candidate`), which decides if a weaker match may be used."""
    tier, _longer = title_tier(record_title(title, subtitle), asked)
    return tier == DIRECT and author_listed(author, names) is not False


def _folded_series(record: dict) -> set[str] | None:
    from agentic_librarian.pitches.title_match import fold_title

    series = record.get("series_names")
    if not isinstance(series, list):
        return None
    return {folded for folded in (fold_title(name) for name in series) if folded}


def _subtitle_refusal(record: dict, *, full_title: str, title: str, longer: str | None) -> str | None:
    from agentic_librarian.pitches.title_match import fold_title

    if record.get("direct_candidate") is not False:
        return "the source had a direct title match among its results, or does not say"
    if _numbers(strip_descriptor(full_title)) != _numbers(strip_descriptor(title)):
        return "the two titles hold different numbers"
    series = _folded_series(record)
    if longer == "asked":
        if series is None:
            return "the title asked for is the longer one and the source gives no series to rule out another volume"
        if fold_title(strip_descriptor(full_title)) in series:
            return "the record names its series, so the longer title asked for looks like another volume"
        return None
    position = record.get("series_position")
    past_first = isinstance(position, int | float) and not isinstance(position, bool) and position > 1
    if past_first and series and fold_title(strip_descriptor(title)) in series:
        return "the record is a later volume of the series the title asked for names"
    return None


def judge_record(record: dict, *, title: str, author: str) -> str | None:
    """Decide whether a catalog source's record is the book asked for. See the module docstring.

    Args:
        record: One scout's result. Besides `title`, `subtitle` and `contributors` it may
            carry what selection learned: `direct_candidate`, `series_names`,
            `series_position`.
        title: The title the scouts were asked for (the work's title).
        author: The author the scouts were asked for.

    Returns:
        None when the record is the book; otherwise why it is refused, starting with the tier
        that failed ("title:", "author:" or "subtitle match:").
    """
    full_title = record_title(record.get("title"), record.get("subtitle"))
    if full_title is None:
        return "title: the record has none"
    tier, longer = title_tier(full_title, title)
    if tier == NO_MATCH:
        return "title: it is another book's"
    listed = author_listed(author, contributor_names(record))
    if listed is False:
        return "author: the title matches but none of the record's contributors is the author"
    if tier == DIRECT:
        return None
    if listed is None:
        return "subtitle match: the record lists no author to confirm it"
    reason = _subtitle_refusal(record, full_title=full_title, title=title, longer=longer)
    return f"subtitle match: {reason}" if reason else None


def record_agrees(record: dict, *, title: str, author: str) -> bool:
    """Whether a scout record is the book asked for (`judge_record` found no reason to refuse)."""
    return judge_record(record, title=title, author=author) is None
