"""Is a catalog source's record the book that was asked for? (GH #145, ADR-075)

Both API scouts search by words and can hand back a different book: a more-read series opener
for a sequel, a first hit that only shares a word, a study guide. Before this guard that
book's ISBN, page count, description and genres landed on the work asked for, and prod ended
up with one ISBN on several works. `ScoutManager.merge` (the second half of `enrich`) is the
only place a scout record enters a persisted row; it asks `judge_record` about each catalog
source's record and discards, whole, a record that is refused. A refusal of every source means "book not found",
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
      prefers a direct match, and a source that does not say gets no weaker match). Not asked
      of an "OR" ALTERNATIVE below;
    * the record lists contributors and one of them is the author;
    * the two titles hold the same numbers ("Saga: Volume 2" is not "Saga"). One exemption,
      record longer only: the record's only number is a decade inside a marketing subtitle
      ("...: A Completely Unputdownable 1920s Cozy Murder Mystery") and the title asked for
      holds none. "Fashion: The 1920s", a year, "World War 2", a range, two decades, and a
      decade beside any other number still count;
    * when the record's title is the longer one and the record is past position 1 of a
      series named like the title asked for, it is refused (asked "Mistborn", record
      "Mistborn: The Well of Ascension", position 2);
    * when the title ASKED FOR is the longer one, the source must say which series the
      record belongs to (`series_names`), and the record's title must not be one of them:
      a book that names its series, asked for with something after the colon, is taken to be
      another volume. A source with no series data (Google Books) gets no match this way.
- SERIES IN FRONT (GH #230): the record's part after its first colon is the title asked for
  and the source lists the part before it as one of the record's series ("Orris and Timble:
  The Beginning" for "The Beginning"). A subtitle match, under every condition above that is
  not about which title is longer. A source with no series data gets no match this way.
- "OR" ALTERNATIVE (eval 2026-12-29): the record's title is the title asked for, a ":", ";" or
  ",", then an alternative title whose first word is "or" ("Cast Away: or, the Surprising
  Adventures of Alexander Selkirk", "Twelfth Night, or What You Will", "Frankenstein; or, The
  Modern Prometheus"; `is_or_alternative`). One work under its full title, so a subtitle match
  under every condition above EXCEPT the first: a same-titled record among the source's
  results (often one that lists nobody) does not refuse it. The semicolon form was another
  book's title before.
- Anything else is another book.

AUTHORS are compared by `author_listed`: one name's words contain the other's, or the two
are one spelling by persist's author-row rule (`persist.same_author_spelling`: initials and
name particles written together or apart, "CG Drews" / "C.G. Drews"). That is NOT the
catalog lookup's author fold (`two_phase._author_key`), which is wider: it takes "Jo Walton"
as "J. O. Walton".

RESIDUALS, by design of a check on titles, names and what the source says about series:
- A name that is BOTH shortened and respelled is refused: "Ursula Le Guin" against "Ursula K.
  LeGuin" (the words rule needs the same words, the spelling rule the same letters).
- Initials in a name written all in capitals are not recognised ("CG DREWS" against "C.G.
  Drews"), as in persist's rule.
- The spelling rule equates more than initials: any words written together or apart ("De La
  Cruz" / "Delacruz", "St John" / "Stjohn", "Mary Ann Shaffer" / "Maryann Shaffer", "Li Na" /
  "Lina", "村上 春樹" / "村上春樹"), and a word in capitals is read as initials when the
  name also has lower case ("JO Walton" / "J. O. Walton", "ED Smith" / "E. D. Smith"). Two
  different people whose names are the same letters are one author to it. The title must
  still match for a record to be accepted.
- Selection ranks authors before titles (`candidate_rank`), so a hit by the author for
  ANOTHER book outranks the asked title with no author listed, and is then refused: no
  record from that source. So it was for an author spelled as the source spells them; it is
  now so for a respelled one too, where the title-only hit used to be picked and accepted
  (asked "Hazelthorn" by "CG Drews": hits "Hazelthorn" listing nobody and "Don't Let the
  Forest In" by "C.G. Drews").
- Two books with the same title and a matching author name pass as DIRECT.
- A same-titled result that lists nobody still refuses the author's own subtitled record when
  the subtitle does not begin with "or" ("X: A Subtitle" of the same book): the source then
  gives no record, the safe side. Selection ranks the author's record first, so it is the one
  refused.
- An author-listed "X, or Y" that is a DIFFERENT book ("Cast Away: Or Else", "Fear, or Love")
  is accepted beside a same-titled hit that lists nobody, unless digits or a series named as
  asked say otherwise; "or" titles with number words or a ": Book N" label pass the digits check.
- The numbers check reads digits only: "Saga: Volume Two" and "Dune: Part Two" hold no number.
  And the later-volume check needs a series named like the title asked for: "The Mistborn Saga"
  does not fold to "Mistborn".
- Google Books gives no series data. Asked for a short title that is also a series name,
  with only a later volume "Series: Volume Title" by the same author among its results and
  no direct match, the weaker match passes.
- Hardcover series data and alternative titles are trusted as given. An alternative title can
  make an adaptation a direct match: the comic "Robert Jordan's Wheel of Time: Eye of the World
  #1" lists "The Eye of the World: Book One of The Wheel of Time" (GH #230). Selection ranks a
  match by the book's own title above it, and `contradiction` below lets another source
  overrule it.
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


# Longer than any real title: no label is looked for in one (as `title_match.MAX_TITLE_CHARS`).
MAX_LABEL_TITLE_CHARS = 500


def strip_labels(title: str, *, series_label: bool = False) -> str:
    """`title` without trailing kind-of-book and edition labels, and for a record's title
    (`series_label`) without a trailing series label. A title that is nothing but a label
    is returned unchanged, and so is a title that carries none (the same string, so a caller
    can compare the answer with what it gave).

    The patterns run on the title with its whitespace collapsed, and not at all on a title
    longer than `MAX_LABEL_TITLE_CHARS` (PR #317 review; the class PR #306 fixed in the
    catalog lookup): on a title as written, 480 spaces inside a bracket took about four
    seconds a call, and the scouts call this for every candidate and every edition."""
    collapsed = " ".join(title.split())
    if len(collapsed) > MAX_LABEL_TITLE_CHARS:
        return title
    labels = (*_LABELS, _SERIES_LABEL) if series_label else _LABELS
    current = collapsed
    for _ in range(3):
        shorter = current
        for label in labels:
            shorter = label.sub("", shorter)
        if shorter == current or not shorter.strip():
            break
        current = shorter
    return title if current == collapsed else current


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


# A record's subtitle that sells the book rather than naming it: "A Completely Unputdownable
# 1920s Cozy Murder Mystery". The kind-of-book label's shape (`_LABELS`) with more words allowed,
# and holding exactly one number, a decade written in ASCII digits with a lower-case "s".
_MARKETING_SUBTITLE = re.compile(
    r"^\s*an?\s+(?:[^\s:]+\s+){0,6}(?:novel|novella|memoir|thriller|mystery|adventure|romance|story|stories)\s*$",
    re.IGNORECASE,
)
_ASCII_DECADE = re.compile(r"(?<![0-9])[0-9]{3}0s\b")


def _marketing_decade(record: str) -> bool:
    """Whether the record's only number is a decade inside a marketing subtitle after its first colon."""
    lead, colon, subtitle = record.partition(":")
    if not colon or _numbers(lead) or not _MARKETING_SUBTITLE.match(subtitle):
        return False
    return len(re.findall(r"\d+", unicodedata.normalize("NFKC", subtitle))) == 1 and bool(
        _ASCII_DECADE.search(subtitle)
    )


def _same_numbers(record: str, asked: str) -> bool:
    """Whether two titles hold the same numbers, for the subtitle tier. One exemption, on the
    record-longer side only: a record whose only number is a decade in a marketing subtitle
    (`_marketing_decade`) counts as holding none against a title asked for that holds none. A
    decade anywhere else is a number like any other: "Fashion: The 1920s" is a volume of a subject
    series, not "Fashion"."""
    record_numbers, asked_numbers = _numbers(record), _numbers(asked)
    if record_numbers == asked_numbers:
        return True
    return not asked_numbers and _marketing_decade(record)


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


# "Cast Away: or, the Surprising Adventures of ...", "Twelfth Night, or What You Will",
# "Frankenstein; or, The Modern Prometheus": the word "or" first after the cut, never "Orphans".
# Matched at each cut rather than as one pattern over the title: a lead of any length followed by
# optional whitespace backtracked quadratically on a long run of spaces (PR #387 review).
_OR_CUT = re.compile(r"[:;,]")
_OR_AFTER_CUT = re.compile(r"\s*or\b,?\s+\S", re.IGNORECASE)


def is_or_alternative(record: str | None, asked: str) -> bool:
    """Whether a record's title is the title asked for followed by an alternative title that
    begins with "or": one work under its full old-style title, not a sequel or an edition of
    another book. The cut is the first ":", ";" or "," that "or" follows. A title longer than
    `MAX_LABEL_TITLE_CHARS` is not looked at (no real title is; `strip_labels` leaves one as
    written)."""
    from agentic_librarian.pitches import title_match

    if not record or not isinstance(asked, str) or len(record) > MAX_LABEL_TITLE_CHARS:
        return False
    title = strip_labels(record, series_label=True)
    for cut in _OR_CUT.finditer(title):
        if _OR_AFTER_CUT.match(title, cut.end()):
            lead = title[: cut.start()].strip()
            return bool(lead) and title_match.match_strength(lead, strip_labels(asked)) == title_match.DIRECT
    return False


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
    """Whether `names` include `author`. Either of two rules says so:

    - one name's words contain the other's ("Dennis Taylor" / "Dennis E. Taylor", "R.F.
      Kuang" / "R. F Kuang");
    - the two are one spelling written with other spacing or punctuation, by the rule
      persist credits a book to an existing author row with (`persist.same_author_spelling`,
      GH #285; narrower than the catalog lookup's author fold): "CG Drews" is "C.G.
      Drews", "JRR Tolkien" is "J.R.R. Tolkien", "LeGuin" is "Le Guin". By words alone those
      are different names ("cg" is not "c" and "g"), and a source's record of the right book
      was refused for its author. That rule's negative cases stay negative here: "Jo Walton"
      is not "J. O. Walton", "Ali Smith" is not "A. Li Smith", "Homer" is not "H. Omer".

    Returns:
        None when there is nothing to compare: no author asked for, or no usable name listed.
    """
    wanted = _name_tokens(author)
    listed = [tokens for tokens in (_name_tokens(name) for name in names) if tokens]
    if not wanted or not listed:
        return None
    if any(tokens <= wanted or wanted <= tokens for tokens in listed):
        return True
    # Imported here: persist imports the scouts package.
    from agentic_librarian.etl.persist import same_author_spelling

    return any(isinstance(name, str) and same_author_spelling(author, name) for name in names)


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


# A record's series name in front of a colon. Only the first colon is a cut.
SERIES_IN_FRONT = "series"


def _series_in_front(record: str | None, asked: str, series_names: object) -> bool | None:
    """Whether a record titled "<lead>: <rest>" is the title asked for with its series named
    in front (GH #230; seen live: Hardcover's "Orris and Timble: The Beginning" for "The
    Beginning" by Kate DiCamillo, in the series "Orris and Timble").

    Returns:
        None when the record's part after its first colon is not the title asked for (not
        this shape). Otherwise whether the lead is one of the record's series names; False
        too when the source gives no series data (Google Books, Open Library).
    """
    from agentic_librarian.pitches import title_match

    if not record or not isinstance(asked, str):
        return None
    lead, colon, rest = strip_labels(record, series_label=True).partition(":")
    if not colon or not lead.strip() or not rest.strip():
        return None
    if title_match.match_strength(rest.strip(), strip_labels(asked)) != title_match.DIRECT:
        return None
    if not isinstance(series_names, list):
        return False
    folded = title_match.fold_title(lead)
    return any(isinstance(name, str) and title_match.fold_title(name) == folded for name in series_names)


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
    if tier == NO_MATCH and (_series_in_front(full_title, asked, series_names) or is_or_alternative(full_title, asked)):
        tier = SUBTITLE
    listed = author_listed(author, names)
    plain = bool(full_title) and strip_labels(full_title, series_label=True) == full_title
    # Not searched past the cap: on a long run of spaces the pattern is quadratic (PR #387 review).
    plain = plain and (len(full_title) > MAX_LABEL_TITLE_CHARS or not _TRAILING_BRACKET.search(full_title))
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


def _subtitle_refusal(
    record: dict, *, full_title: str, title: str, longer: str | None, or_alternative: bool = False
) -> str | None:
    from agentic_librarian.pitches.title_match import fold_title

    # An "or" alternative title names the same work, so a plain record of the title among the
    # results is no sign of another book; every other check below still runs.
    if not or_alternative and record.get("direct_candidate") is not False:
        return "the source had a direct title match among its results, or does not say"
    if not _same_numbers(strip_labels(full_title, series_label=True), strip_labels(title)):
        return "the two titles hold different numbers"
    if longer == SERIES_IN_FRONT:
        return None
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
    # Only a lead the source lists as the record's series makes it this shape (as in
    # `candidate_rank`); without that proof it stays another book's, which the ISBN
    # cross-check reads as a refutation (PR #331 review).
    if tier == NO_MATCH and _series_in_front(full_title, title, record.get("series_names")):
        tier, longer = SUBTITLE, SERIES_IN_FRONT
    or_alternative = tier != DIRECT and is_or_alternative(full_title, title)
    if or_alternative:
        tier, longer = SUBTITLE, "record"
    if tier == NO_MATCH:
        return "title: it is another book's"
    listed = author_listed(author, contributor_names(record))
    if listed is False:
        return "author: the title matches but none of the record's contributors is the author"
    if tier == DIRECT:
        return None
    if listed is None:
        return "subtitle match: the record lists no author to confirm it"
    reason = _subtitle_refusal(record, full_title=full_title, title=title, longer=longer, or_alternative=or_alternative)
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


# --- an edition whose source gives it no language (GH #304) ------------------------------------
#
# Hardcover leaves the language empty on many editions. Its country names are the ones it sends
# (seen in test/data/scout_live). Short on purpose: an English edition published anywhere else
# is refused with the translations, which costs a detail and never stores a wrong one.
ENGLISH_SPEAKING_COUNTRIES = frozenset(
    {
        "United States of America",
        "United Kingdom of Great Britain and Northern Ireland",
        "United Kingdom",
        "Canada",
        "Australia",
        "New Zealand",
        "Ireland",
    }
)

# How a translation's title says so in a bracket. Three shapes, all lists: a language or a
# word that is not on them is not recognised.
#
# 1. An English language name with "edition", "translation" or "version", anywhere in the
#    title: "Dune (German Edition)", "Dune (Japanese Edition) (Vol. 1)".
_OTHER_LANGUAGES = (
    "afrikaans|albanian|arabic|armenian|basque|bengali|bulgarian|catalan|chinese|croatian|czech|danish|dutch"
    "|esperanto|estonian|filipino|finnish|french|galician|georgian|german|greek|gujarati|hebrew|hindi|hungarian"
    "|icelandic|indonesian|irish|italian|japanese|korean|latin|latvian|lithuanian|macedonian|malay|marathi"
    "|norwegian|persian|polish|portuguese|punjabi|romanian|russian|scots|serbian|slovak|slovenian|spanish|swahili"
    "|swedish|tagalog|tamil|telugu|thai|turkish|ukrainian|urdu|vietnamese|welsh"
)
_OTHER_LANGUAGE_BRACKET = re.compile(
    rf"[(\[][^()\[\]]*\b(?:{_OTHER_LANGUAGES})(?:[\s-]+language)?\s+(?:edition|translation|version)\b[^()\[\]]*[)\]]",
    re.IGNORECASE,
)
# 2. Another language's own word for an edition, or for itself, anywhere in a bracket:
#    "Dune (Deutsche Ausgabe)", "Dune (Edición española)", "Dune (Version française)".
_FOREIGN_EDITION_WORDS = (
    "ausgabe|deutsche|edición|edicion|española|espanola|édition|française|francaise|edizione|italiana"
    "|edição|edicao|portuguesa|versión|versione|versão|uitgave|nederlandse|wydanie|издание"
)
_FOREIGN_EDITION_BRACKET = re.compile(rf"[(\[][^()\[\]]*\b(?:{_FOREIGN_EDITION_WORDS})\b[^()\[\]]*[)\]]", re.IGNORECASE)
# 3. A language's name alone in the LAST bracket: "Dune (French)", "Dune [German]".
_OWN_LANGUAGE_NAMES = "deutsch|français|francais|español|espanol|italiano|português|portugues|nederlands"
_BARE_LANGUAGE_BRACKET = re.compile(
    rf"[(\[]\s*(?:{_OTHER_LANGUAGES}|{_OWN_LANGUAGE_NAMES})\s*[)\]][\s.,;!]*$", re.IGNORECASE
)


def names_another_language(title: object) -> bool:
    """Whether a title says, in a bracket, that it is an edition in a language other than
    English (the three shapes above). The title comparison drops a trailing bracket
    (`title_tier`), so without this such an edition is the book itself.

    Not recognised, by design of a check on words: a bracket that holds the translation's
    own series name or subtitle ("Cinder (Luna-Chroniken, Band 1)", "Cinder (Chroniques
    lunaires)"), and any language or word the lists lack."""
    if not isinstance(title, str) or len(title) > MAX_LABEL_TITLE_CHARS:
        return False
    return bool(
        _OTHER_LANGUAGE_BRACKET.search(title)
        or _FOREIGN_EDITION_BRACKET.search(title)
        or _BARE_LANGUAGE_BRACKET.search(title)
    )


# --- another source contradicts a record (GH #230) --------------------------------------------
#
# Seen live: asked for the novel "The Eye of the World" by Robert Jordan, Hardcover's lookup
# answered with the first issue of its comic adaptation. The guard accepts that record (it
# lists Robert Jordan, and carries the novel's title among its alternative titles), while
# Google Books and Open Library both described the novel, listing Robert Jordan alone.
#
# THE RULE (`contradiction`). Another source's record, itself accepted as the book and
# listing the author, contradicts a record when ALL of:
#   * the two do not share an English ISBN (a shared one says they are one book);
#   * the record's genres name comics, a graphic novel or manga, the other record HAS genres
#     and none of them does, and the title asked for names none of them;
#   * the record lists a contributor the other record does not (the adapter or artist), and
#     the other record lists someone.
# Each marker alone separates pairs that are one book: a co-authored novel that one source
# credits to one author (extra contributor, no comics genre), a comics genre a reader tagged
# on a novel (no extra contributor), a graphic novel a source files under "Fiction" (no extra
# contributor when both list the artist). Publication years are not compared: Google Books
# dates are often a reprint's. Open Library's records carry no genres, so in practice the
# other source is Google Books.
# Whole genres only, as slugs: Hardcover's tags come as slugs ("science-fiction", sometimes
# with an id appended), its search documents and Google Books as names ("Comics", "Comics &
# Graphic Novels"), and both fold to the same slug. A word inside another genre does not count:
# "comic-fantasy", "Comic Novel" and "comical" are not comics (PR #331 review).
_GRAPHIC_GENRES = frozenset(
    {
        "comic",
        "comics",
        "comic-book",
        "comic-books",
        "graphic-novel",
        "graphic-novels",
        "manga",
        "comics-graphic-novels",
        "graphic-novels-comics",
        "comics-and-graphic-novels",
        "graphic-novels-and-comics",
    }
)
_SLUG_ID = re.compile(r"-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_GRAPHIC_TITLE = re.compile(r"\b(?:comics?|graphic\s+novels?|manga)\b", re.IGNORECASE)


def _genre_slug(genre: str) -> str:
    return _SLUG_ID.sub("", re.sub(r"[^a-z0-9]+", "-", genre.casefold().replace("&", " ")).strip("-"))


def _graphic_genres(genres: object) -> bool | None:
    """Whether genres name comics, a graphic novel or manga; None when there are none."""
    if not isinstance(genres, list | set | tuple | frozenset):
        return None
    names = [genre for genre in genres if isinstance(genre, str) and genre.strip()]
    if not names:
        return None
    return any(_genre_slug(genre) in _GRAPHIC_GENRES for genre in names)


def contradiction(record: dict, other: dict, *, title: str) -> str | None:
    """Why another source's accepted record of the book says `record` is a different work
    (an adaptation), or None when it does not. See THE RULE above.

    Args:
        record: The record in question (Hardcover's, in `ScoutManager.collect`).
        other: Another catalog source's record that the guard accepts and that lists the
            author asked for.
        title: The title asked for.
    """
    own_isbn, other_isbn = english_isbn(record.get("isbn_13")), english_isbn(other.get("isbn_13"))
    if own_isbn and own_isbn == other_isbn:
        return None
    if isinstance(title, str) and _GRAPHIC_TITLE.search(title):
        return None
    if _graphic_genres(record.get("genres")) is not True or _graphic_genres(other.get("genres")) is not False:
        return None
    other_names = [name for name in contributor_names(other) if isinstance(name, str) and name.strip()]
    if not other_names:
        return None
    extra = [
        name
        for name in contributor_names(record)
        if isinstance(name, str) and name.strip() and author_listed(name, other_names) is not True
    ]
    if not extra:
        return None
    return (
        f"its genres name comics or a graphic novel and the other record's do not, and it lists "
        f"{', '.join(extra)}, whom the other record does not"
    )
