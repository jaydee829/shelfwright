"""Is a catalog source's record the book that was asked for? (GH #145, ADR-075)

Both API scouts search by words and can hand back a different book: a more-read series opener
for a sequel, a first hit that only shares a word, a study guide. Before this guard that
book's ISBN, page count, description and genres landed on the work asked for, and prod ended
up with one ISBN on several works. `ScoutManager.enrich` is the only place a scout record
enters a persisted row; it asks `judge_record` about each catalog source's record and
discards, whole, a record that is refused. A refusal of every source means "book not found",
so the rule has to accept the ways one book's title is commonly written. The shapes below
were checked against live Hardcover and Google Books responses (test/data/scout_live).

THE RULE. The record's title is its title plus its subtitle where the source gives one apart
(Google Books; Hardcover's `subtitle` is not used, it holds things like "Chapters 1-5").
Labels that do not change which book it is are dropped first (`strip_labels`): from both
titles a kind of book (": A Novel", ": A LitRPG/Gamelit Adventure") and an edition label
("Collector's Edition"); from the record's title also a series label (": Book One of the
Lunar Chronicles").

- DERIVATIVE: a record that is a study guide, summary, excerpt, boxed set and the like
  (`is_derivative`) is never the book, unless the title asked for says the same thing.
- DIRECT: the titles are equal under `pitches.title_match` folding, or equal once a trailing
  series parenthetical is removed; or the title asked for equals one of the record's
  alternative titles (Hardcover: "Harry Potter and the Sorcerer's Stone" for "... the
  Philosopher's Stone"); or the title asked for is a series label that points at the
  record ("Dungeon Crawler Carl Book 4" for position 4 of that series). Accepted unless the record lists contributors and none of them is
  the author.
- SUBTITLE: one title equals the other's part before a colon or before ", or" ("The Hobbit" /
  "The Hobbit, or There and Back Again"), or both carry subtitles, their lead parts are
  equal and one subtitle contains the other ("Babel: An Arcane History" / "Babel, or The
  Necessity of Violence: An Arcane History of the Oxford Translators' Revolution"). A series
  name in front of a colon has the first shape ("Dune" / "Dune: House Atreides"), so this
  weaker match is accepted only when ALL of:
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
- Hardcover series data and alternative titles are trusted as given.
- The derivative words are a list; a guide titled without any of them is not recognised.
- Mirrored titles ("Of Dawn and Darkness" / "Of Darkness and Dawn") are refused only because
  they are different strings; nothing here knows they are a pair.
"""

from __future__ import annotations

import re
import unicodedata

from agentic_librarian.core.formats import canonical_format

NO_MATCH, SUBTITLE, DIRECT = 0, 1, 2

_NUMBER_WORD = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
# Trailing labels that say nothing about WHICH book it is. Small and explicit on purpose.
_LABELS = (
    # A kind of book: ": A Novel", ": Stories", ": An Epic Fantasy Adventure" (up to three
    # words between the article and the kind). ": The Final Empire" is a title, not a label.
    re.compile(
        r"\s*:\s*(?:an?\s+(?:[^\s:]+\s+){0,3})?"
        r"(?:novel|novella|memoir|thriller|mystery|adventure|romance|story|stories)\s*$",
        re.IGNORECASE,
    ),
    # An edition label: "Babel Collector's Edition", "... - Ravenclaw Edition", ": Deluxe Edition".
    re.compile(
        r"\s*[:\-–—]?\s*(?:collector['’]?s|deluxe|special|illustrated|anniversary|limited|exclusive|signed|gift"
        r"|ravenclaw|gryffindor|slytherin|hufflepuff)\s+edition\s*$",
        re.IGNORECASE,
    ),
)
# A series label, as sources append it to a record's title: ": Book One of the Lunar
# Chronicles", ": Dungeon Crawler Carl, Book 3". Dropped from a RECORD's title only: in a
# title asked for, "Dungeon Crawler Carl: Book 2" says which volume is meant.
_SERIES_LABEL = re.compile(rf"\s*:\s*(?:[^:]*\s)?book\s+{_NUMBER_WORD}(?:\s+of\s+[^:]+)?\s*$", re.IGNORECASE)
# A title asked for that is a series label: "Dungeon Crawler Carl Book 4", "Saga, Vol. 2".
_ASKED_SERIES_LABEL = re.compile(
    r"^\s*(?P<series>.+?)[,:]?\s+(?:book|vol\.?|volume|#)\s*(?P<number>\d+)\s*$", re.IGNORECASE
)
# "The Hobbit, or There and Back Again"
_OR_SUBTITLE = re.compile(r",\s+or[\s,]", re.IGNORECASE)
_SUBTITLE_START = re.compile(r":|,\s+or[\s,]", re.IGNORECASE)
_TRAILING_BRACKET = re.compile(r"\s*[(\[][^()\[\]]*[)\]][\s.,;!]*$")

# Works ABOUT or CUT FROM a book, and sets of several books. Matched on whole words in the
# record's title; seen live as "... : Spark Notes", "... -- Summary & More!", "The Writer's
# Study Guide: ...", "Cinder: Chapters 1-5", "... Ultimate Trivia Test", "... Boxed Set: ...",
# "...: 3 Books Collection Set".
_DERIVATIVE = re.compile(
    r"\b(?:spark\s?notes|cliffs?\s?notes|study\s+guide|reading\s+guide|teacher'?s?\s+guide|literature\s+guide"
    r"|discussion\s+guide|summary|summaries|analysis|sampler|excerpts?|preview|chapters?\s+\d+|workbook|companion"
    r"|colou?ring\s+book|trivia|quiz|conversation\s+starters|box(?:ed)?\s+set|collection\s+set"
    r"|books?\s+collection|\d+\s+books?|books?\s+\d+\s*[-–—]\s*\d+|omnibus|unofficial"
    r"|graphic\s+novel|manga|comics?|adaptation|screenplay|cassettes?)\b",
    re.IGNORECASE,
)


def strip_labels(title: str, *, series_label: bool = False) -> str:
    """`title` without trailing kind-of-book and edition labels, and for a record's title
    (`series_label`) without a trailing series label. A title that is nothing but a label
    is returned unchanged."""
    labels = (*_LABELS, _SERIES_LABEL) if series_label else _LABELS
    current = title
    for _ in range(3):
        shorter = current
        for label in labels:
            shorter = label.sub("", shorter)
        if shorter == current or not shorter.strip():
            break
        current = shorter
    return current


def search_title(title: str) -> str:
    """The title to send to a search: without trailing series parentheticals and labels.
    "Cinder (The Lunar Chronicles, #1)" searches as "Cinder"; sent whole, Hardcover answers
    with the boxed sets first and Google Books with nothing by that title."""
    current = title
    for _ in range(4):
        shorter = _TRAILING_BRACKET.sub("", current)
        if shorter == current or not shorter.strip():
            break
        current = shorter
    return strip_labels(current).strip() or title


def record_title(title: object, subtitle: object = None) -> str | None:
    """A record's full title: `title: subtitle` when the source gives the subtitle apart."""
    if not isinstance(title, str) or not title.strip():
        return None
    if isinstance(subtitle, str) and subtitle.strip():
        return f"{title}: {subtitle}"
    return title


def is_derivative(record: str | None, asked: str, *, compilation: object = False) -> bool:
    """Whether a record is a work about, cut from or bundling the book (a study guide, an
    excerpt, a boxed set) rather than the book.

    Args:
        record: The record's full title.
        asked: The title asked for. A derivative word that the asked title also carries does
            not count: asking for "The Hobbit Companion" may find it.
        compilation: The source's own flag for a bundle of several books (Hardcover).
    """
    if not record:
        return False
    asked_words = {found.casefold() for found in _DERIVATIVE.findall(asked if isinstance(asked, str) else "")}
    if any(found.casefold() not in asked_words for found in _DERIVATIVE.findall(record)):
        return True
    return compilation is True and not asked_words


def _numbers(title: str) -> frozenset[str]:
    return frozenset(re.findall(r"\d+", unicodedata.normalize("NFKC", title)))


def _split_subtitle(title: str) -> tuple[str, str] | None:
    cut = _SUBTITLE_START.search(title)
    if not cut:
        return None
    lead, subtitle = title[: cut.start()], title[cut.end() :]
    return (lead, subtitle) if lead.strip() and subtitle.strip() else None


def _phrase_within(short: list[str], long: list[str]) -> bool:
    return bool(short) and any(long[i : i + len(short)] == short for i in range(len(long) - len(short) + 1))


def _shared_lead_and_subtitle(record: str, asked: str) -> bool:
    """Both titles carry a subtitle, the parts before it are the same title, and one subtitle
    holds the other as a run of words."""
    from agentic_librarian.pitches import title_match

    record_parts, asked_parts = _split_subtitle(record), _split_subtitle(asked)
    if not record_parts or not asked_parts:
        return False
    if title_match.match_strength(record_parts[0], asked_parts[0]) != title_match.DIRECT:
        return False
    record_words = title_match.fold_title(record_parts[1]).split()
    asked_words = title_match.fold_title(asked_parts[1]).split()
    return _phrase_within(asked_words, record_words) or _phrase_within(record_words, asked_words)


def title_tier(record: str | None, asked: str) -> tuple[int, str | None]:
    """How a record's full title names the title asked for.

    Args:
        record: The record's full title (`record_title`).
        asked: The title the scouts were asked for.

    Returns:
        The tier (DIRECT, SUBTITLE or NO_MATCH) and, for a SUBTITLE match where only one
        title carries the subtitle, which one is the longer: "record" or "asked".
    """
    # Imported here: title_match imports enrichment.two_phase, which imports the scouts.
    from agentic_librarian.pitches import title_match

    if not record or not isinstance(asked, str):
        return NO_MATCH, None
    record, asked = strip_labels(record, series_label=True), strip_labels(asked)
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
    if _shared_lead_and_subtitle(record, asked):
        return SUBTITLE, None
    return NO_MATCH, None


def is_alias(alternative_titles: object, asked: str) -> bool:
    """Whether the title asked for is one of the record's alternative titles, in full."""
    if not isinstance(alternative_titles, list):
        return False
    return any(isinstance(alias, str) and title_tier(alias, asked)[0] == DIRECT for alias in alternative_titles)


# How many other titles of one book are carried. Hardcover lists dozens of translations and the
# cap is filled in the source's order, so a real other title past it is lost: a miss.
MAX_OTHER_TITLES = 20
# An alternative title made only of these words and of numbers names no book: "Book 1",
# "Volume Two", "A Novel", "Unabridged". A number alone is none either; a number word alone
# ("Eleven") can be a title.
_GENERIC_TITLE_WORDS = frozenset(
    {
        "book", "books", "bk", "vol", "volume", "part", "no", "number", "issue", "episode", "chapter", "season",
        "series", "novel", "novella", "story", "stories", "memoir", "edition", "unabridged", "abridged",
        "audiobook", "ebook", "paperback", "hardcover", "untitled",
    }
)  # fmt: skip
_NUMBER_WORDS = frozenset(
    {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"}
)


def _names_no_book(folded: str) -> bool:
    words = folded.split()
    if all(word.isdigit() for word in words):
        return True
    return any(word in _GENERIC_TITLE_WORDS for word in words) and all(
        word in _GENERIC_TITLE_WORDS or word in _NUMBER_WORDS or word.isdigit() for word in words
    )


def other_titles(record: dict, asked: str) -> list[str]:
    """The other titles a record gives the book asked for (GH #285): a book published as
    "Rivers of London" in one country and "Midnight Riot" in another is in the catalog under
    one of them and asked for under the other.

    The re-check for an existing work attaches a request to whatever work is stored under one
    of these (`two_phase.find_existing_work(also=)`), with no review. So a title is offered
    only when both hold: the record IS the book asked for, and the title names that one book.
    Everything else is left out; a title left out is a miss (a second work, as before), a
    title wrongly offered is a request attached to another book (PR #306 review).

    NOTHING is offered when:

    - the guard accepted the record only on a subtitle match (`title_tier` SUBTITLE and no
      alternative title or series position names it): asked "Mistborn", record "Mistborn:
      Secret History";
    - the title asked for is neither the record's own title nor a pointer at its series
      position, and would itself be left out as an alternative title (below): the guard
      accepts a record for anything the source lists among its alternative titles, and
      Hardcover lists the series there, so "The Lunar Chronicles" is accepted for "Cinder";
    - the title asked for is itself a derivative (an excerpt, a guide, a set: "Cinder:
      Chapters 1-5", also listed there);
    - the record's own title is a derivative of the title asked for or of a title it would
      offer: a tie-in never lends its parent's title.

    The record's OWN title is its full title only (`record_title`: with the subtitle where the
    source gives it apart). Never the bare `title` field: Google Books and Open Library split
    "Mistborn: Secret History" into "Mistborn" and "Secret History", and the bare field is
    another book.

    An ALTERNATIVE title is left out when it:

    - is a derivative of the title asked for (boxed sets, excerpts, graphic novels);
    - is one of the record's series names, or holds a series, volume, kind or edition word
      ("Saga", "Chronicles", "Part", "Book", "Edition", "Unabridged", ...) that the record's
      own title does not: the series under a name the source does not list as one, half of
      the book ("The Hobbit, Part One", seen live), an edition;
    - stands in a subtitle relation to the record's own title (one is the other's part before
      a colon): the series or the parent book in front of the colon;
    - holds other numbers than the record's own title: another volume ("... (Series, Livro
      2)", seen live on volume three), a numbered edition;
    - is a list of titles ("A ; B ; C": a set);
    - is made only of volume and kind words and numbers ("Book 1", "A Novel"), has no letter
      or digit, or is longer than any real title.

    Any title, own or alternative, that stands in a subtitle relation to the title ASKED FOR
    is left out too, and so is one that is the title asked for, or one already listed, once
    folded and without a Goodreads series label or the labels `strip_labels` drops.

    RESIDUAL: what is left is trusted as the source gives it. A wrong alternative title that
    passes every rule above (another book's plain title filed under this record) becomes a
    wrong name for the book.

    Args:
        record: One catalog scout's result, accepted by `judge_record` for `asked`.
        asked: The title the scouts were asked for.

    Returns:
        At most MAX_OTHER_TITLES titles as written (whitespace collapsed), the record's own
        first, then the alternatives in the source's order: a later one past the cap is lost.
    """
    from agentic_librarian.pitches.title_match import MAX_TITLE_CHARS, SERIES_WORDS, fold_title, without_series_label

    def written(title: object) -> str | None:
        """A title as one line, or None when it is no usable title."""
        if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
            return None
        return " ".join(title.split()) or None

    def forms(title: str) -> set[str]:
        """The title folded, in full and without its series label, each without a kind,
        edition or ": Book N of ..." label."""
        return {
            fold_title(strip_labels(form, series_label=True)) for form in (title, without_series_label(title)) if form
        } - {""}

    asked_title = written(asked)
    own = written(record_title(record.get("title"), record.get("subtitle")))
    if asked_title is None or own is None or _DERIVATIVE.search(asked_title):
        return []
    series = _folded_series(record) or set()
    own_words = set(fold_title(own).split())

    def names_this_book(title: str, folded: str) -> bool:
        """What every alternative title must pass, whether it is offered or was asked for."""
        if folded in series or ";" in title or _numbers(title) != _numbers(own):
            return False
        return not (set(folded.split()) & (SERIES_WORDS | _GENERIC_TITLE_WORDS)) - own_words

    alternatives = record.get("alternative_titles")
    by_title_or_position = title_tier(own, asked_title)[0] == DIRECT or names_series_position(
        asked_title, record.get("series_names"), record.get("series_position")
    )
    # Not the record's own title and not a pointer at its series position: the guard can only
    # have accepted it as one of the record's alternative titles. Then it has to pass as one
    # itself, or the series, a set or another volume that the source lists there would be
    # attached to this book.
    as_an_alternative = is_alias(alternatives, asked_title) and names_this_book(asked_title, fold_title(asked_title))
    if not by_title_or_position and not as_an_alternative:
        return []
    if is_derivative(own, asked_title):
        return []

    candidates = [(own, True)]
    candidates += [(written(alias), False) for alias in (alternatives if isinstance(alternatives, list) else [])]
    seen = forms(asked_title)
    out: list[str] = []
    for title, is_own in candidates:
        if title is None:
            continue
        folded = fold_title(title)
        if not folded or _names_no_book(folded) or forms(title) & seen:
            continue
        if title_tier(title, asked_title)[0] == SUBTITLE:
            continue
        if not is_own:
            if not names_this_book(title, folded) or is_derivative(title, asked_title):
                continue
            if title_tier(title, own)[0] == SUBTITLE:
                continue
            if is_derivative(own, title):
                return []
        seen |= forms(title)
        out.append(title)
    return out[:MAX_OTHER_TITLES]


def _name_tokens(name: object) -> frozenset[str]:
    """A person's name as a set of lowercase words, without accents or punctuation."""
    if not isinstance(name, str):
        return frozenset()
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", name) if not unicodedata.combining(ch))
    return frozenset(re.sub(r"[^\w]+", " ", plain.casefold()).split())


def person_key(name: object) -> frozenset[str] | object:
    """One key per person for de-duplicating contributors: the name's words (`_name_tokens`),
    or the name itself when it has none."""
    return _name_tokens(name) or name


def author_listed(author: str, names: list) -> bool | None:
    """Whether `names` include `author`: one name's words contain the other's ("Dennis
    Taylor" / "Dennis E. Taylor", "R.F. Kuang" / "R. F Kuang").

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


def names_series_position(asked: str, series_names: object, series_position: object) -> bool:
    """Whether the title asked for is a series label that points at this record: "Dungeon
    Crawler Carl Book 4" for the book at position 4 of the series "Dungeon Crawler Carl"
    (titled "The Gate of the Feral Gods"). Catalogs built from audiobook listings hold such
    titles."""
    from agentic_librarian.pitches.title_match import fold_title

    label = _ASKED_SERIES_LABEL.match(asked) if isinstance(asked, str) else None
    if not label or not isinstance(series_names, list):
        return False
    if not isinstance(series_position, int | float) or isinstance(series_position, bool):
        return False
    wanted = fold_title(label.group("series"))
    return float(label.group("number")) == float(series_position) and any(
        isinstance(name, str) and fold_title(name) == wanted for name in series_names
    )


def _direct_by_other_name(
    asked: str, *, alternative_titles: object, series_names: object, series_position: object
) -> bool:
    return is_alias(alternative_titles, asked) or names_series_position(asked, series_names, series_position)


def candidate_rank(
    title: object,
    subtitle: object,
    names: list,
    *,
    asked: str,
    author: str,
    alternative_titles: object = None,
    compilation: object = False,
    series_names: object = None,
    series_position: object = None,
) -> tuple[bool, int, int, bool, bool]:
    """Order search results by how likely each is the book asked for; higher is better.

    Returns:
        (not a derivative; authors: 2 the author is listed, 1 nobody is listed, 0 others
        are; title tier; tier reached by the title itself and not by an alternative title or
        series position; the title carries no edition or kind label).
    """
    full_title = record_title(title, subtitle)
    tier, _longer = title_tier(full_title, asked)
    by_title = tier == DIRECT
    if not by_title and _direct_by_other_name(
        asked, alternative_titles=alternative_titles, series_names=series_names, series_position=series_position
    ):
        tier = DIRECT
    listed = author_listed(author, names)
    plain = bool(full_title) and strip_labels(full_title, series_label=True) == full_title
    plain = plain and not _TRAILING_BRACKET.search(full_title or "")
    return (
        not is_derivative(full_title, asked, compilation=compilation),
        {True: 2, None: 1, False: 0}[listed],
        tier,
        by_title,
        plain,
    )


def is_direct_candidate(rank: tuple[bool, int, int, bool, bool]) -> bool:
    """Whether a search result (`candidate_rank`) is a direct match for the book asked for:
    not a derivative, its listed authors (if any) include the author, and its title, an
    alternative title or its series position matches directly. Selection reports whether any
    result was one (`direct_candidate`), which decides if a weaker match may be used."""
    genuine, authors, tier, _by_title, _plain = rank
    return genuine and authors >= 1 and tier == DIRECT


def _folded_series(record: dict) -> set[str] | None:
    from agentic_librarian.pitches.title_match import fold_title

    series = record.get("series_names")
    if not isinstance(series, list):
        return None
    return {folded for folded in (fold_title(name) for name in series if isinstance(name, str)) if folded}


def _subtitle_refusal(record: dict, *, full_title: str, title: str, longer: str | None) -> str | None:
    from agentic_librarian.pitches.title_match import fold_title

    if record.get("direct_candidate") is not False:
        return "the source had a direct title match among its results, or does not say"
    if _numbers(strip_labels(full_title, series_label=True)) != _numbers(strip_labels(title)):
        return "the two titles hold different numbers"
    series = _folded_series(record)
    if longer == "asked":
        if series is None:
            return "the title asked for is the longer one and the source gives no series to rule out another volume"
        if fold_title(strip_labels(full_title, series_label=True)) in series:
            return "the record names its series, so the longer title asked for looks like another volume"
        return None
    if longer == "record":
        position = record.get("series_position")
        past_first = isinstance(position, int | float) and not isinstance(position, bool) and position > 1
        if past_first and series and fold_title(strip_labels(title)) in series:
            return "the record is a later volume of the series the title asked for names"
    return None


def judge_record(record: dict, *, title: str, author: str) -> str | None:
    """Decide whether a catalog source's record is the book asked for. See the module docstring.

    Args:
        record: One scout's result. Besides `title`, `subtitle` and `contributors` it may
            carry what selection learned: `direct_candidate`, `series_names`,
            `series_position`, `alternative_titles`, `compilation`.
        title: The title the scouts were asked for (the work's title).
        author: The author the scouts were asked for.

    Returns:
        None when the record is the book; otherwise why it is refused, starting with the
        check that failed ("title:", "derivative:", "author:" or "subtitle match:").
    """
    full_title = record_title(record.get("title"), record.get("subtitle"))
    if full_title is None:
        return "title: the record has none"
    if is_derivative(full_title, title, compilation=record.get("compilation")):
        return "derivative: the record is a guide to, an excerpt of or a set containing a book, not the book"
    tier, longer = title_tier(full_title, title)
    if tier != DIRECT and _direct_by_other_name(
        title,
        alternative_titles=record.get("alternative_titles"),
        series_names=record.get("series_names"),
        series_position=record.get("series_position"),
    ):
        tier, longer = DIRECT, None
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


# --- editions ---------------------------------------------------------------------------------

AUDIO, EBOOK, PRINT = "audio", "ebook", "print"
_AUDIO_WORDS = ("audio", "audible", "cassette", "mp3", "cd")
_EBOOK_WORDS = ("ebook", "e-book", "kindle", "epub", "digital", "nook", "kobo")
_PRINT_WORDS = ("paperback", "hardcover", "hardback", "mass market", "library binding", "board book", "print")
_READING_FORMATS = {"listened": AUDIO, "ebook": EBOOK, "read": PRINT}
_CANONICAL_MEDIUM = {"audiobook": AUDIO, "ebook": EBOOK, "paperback": PRINT, "hardcover": PRINT}


def medium(format_text: object, reading_format: object = None) -> str | None:
    """Audio, ebook or print, from a format as a reader or a source writes it.

    Args:
        format_text: "ebook", "Audiobook", "Kindle Edition", "Mass Market Paperback", ...
        reading_format: Hardcover's own class for an edition ("Read", "Ebook", "Listened"),
            used only when the format text says nothing. It is wrong often enough (an
            "Audiobook" edition filed as "Read") that the text wins.

    Returns:
        None when neither says: such an edition matches no requested format. "Web Novel"
        is one on purpose (1500 "pages" and no ISBN).
    """
    # The catalog's own four formats and their known spellings first (core.formats, ADR-074);
    # the word check below covers what sources write beyond those ("OverDrive Listen audiobook").
    known = _CANONICAL_MEDIUM.get(canonical_format(format_text))
    if known:
        return known
    text = format_text.casefold() if isinstance(format_text, str) else ""
    words = set(re.findall(r"[a-z0-9-]+", text))
    for kind, markers in ((AUDIO, _AUDIO_WORDS), (EBOOK, _EBOOK_WORDS), (PRINT, _PRINT_WORDS)):
        if any((marker in words) if len(marker) <= 3 else (marker in text) for marker in markers):
            return kind
    if "web" in words:
        return None
    return _READING_FORMATS.get(reading_format.casefold()) if isinstance(reading_format, str) else None


# ISBN-13 prefixes of the English-language registration groups: 978-0 and 978-1, and 979-8
# (United States).
_ENGLISH_ISBN_PREFIXES = ("9780", "9781", "9798")


def english_isbn(isbn: object) -> str | None:
    """`isbn` if it is a 13-digit ISBN of an English-language registration group, else None.

    The last check on an ISBN, after edition language and medium: a source's language label
    can be wrong. Seen live: Hardcover files 9783748087328 (978-3, the German-language group)
    under an edition it labels English, US and Audible, and holds the value 2928377129521,
    which is no ISBN. The group says where the publisher registered, not what language the
    text is in, so this also drops the ISBN of an English book from a publisher registered
    elsewhere (Germany, the Netherlands, India). Blank is the safe side: nothing reads the
    ISBN but the completion pass and the works-merge report.
    """
    if not isinstance(isbn, str):
        return None
    digits = isbn.replace("-", "").strip()
    if len(digits) != 13 or not digits.isdigit() or not digits.startswith(_ENGLISH_ISBN_PREFIXES):
        return None
    return digits
