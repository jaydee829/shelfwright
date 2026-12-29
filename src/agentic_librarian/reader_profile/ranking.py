"""The reader profile's arithmetic (GH #258, ADR-103). Pure: no database, no model, no clock.

One ranked list serves as both "what this reader reads" and "what they liked". An item (a
trope, or a style tag) on the reader's books gets a score from two numbers:

* **How unusual it is for a reader.** The share of the reader's books that carry it, divided
  by the share of catalog books that carry it. This is the ranking the Analyst has had since
  #125 (``mcp.server._lift_ranked``), add-one smoothing included. When no catalog is given
  (style tags, and genres where they are rated), it is the reader's share alone.
* **How they rated those books.** The average, over the item's books, of each book's rating
  divided by the reader's baseline. An unrated book counts 1.

The **baseline** is the average rating of the reader's 50 most recently finished books, with
each unrated one counted as 3 stars (all of their books when they have fewer than 50). It is
what a rating is measured against, and because an unrated book counts 1 it also stands in for
unrated books. So a reader who rates nothing, or rates every book the same, gets 1 on every
item and today's order.

Items on two or more books come first, by score; items on a single book come after them, by
score. Nothing is removed because of a rating: a low average only moves an item down, and its
entry shows the counts (on N books, M liked, K rated low).

An entry the reader read but did not enjoy is marked ``disliked`` (``is_disliked``). The counts
alone cannot say it (GH #344, ADR-117): the baseline is the reader's own average, so whatever they
read most has many books under it, however content they are. Its average rating must be low too,
against the baseline and against everything the reader rated.

What this does not do, named so nobody assumes otherwise:

* It cannot say "this reader liked nothing": ratings are read against each other.
* The baseline moves with the last 50 books, so an old rating is measured against today's
  baseline, not the one of its time. For a reader who has become more generous, a kind they read
  little of since can be marked as disliked for it.
* Books that share a finish date at the edge of the 50 are taken in the order of their keys:
  stable from call to call, but arbitrary.
* Style tags are not compared with the catalog, so a tag most books carry ranks high for
  every reader who reads enough.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

# The owner's decision is a moving average over "the last 50 or 100" books with unrated ones
# at 3 stars; 50 is the starting window.
BASELINE_WINDOW = 50
UNRATED_STARS = 3
# "Liked" and "rated low" are at least this far above or below the baseline.
LIKED_MARGIN = 0.5
# The ends of the scale. A reader whose baseline is above 4.5 has no rating half a star above
# it, so a 5 above the baseline counts as liked whatever the margin; a 1 below it likewise
# counts as rated low.
TOP_RATING = 5
BOTTOM_RATING = 1
# One book is thin evidence: items on fewer books than this are listed after the rest.
ESTABLISHED_MIN_BOOKS = 2
THIN_BELOW_BOOKS = 15
RATINGS_BASIS_MIN_RATED = 5
MAX_TROPES = 15
MAX_GENRES = 6
MAX_STYLE_TAGS = 8
STYLE_MIN_BOOKS = 5
# A dislike (``is_disliked``) rests on at least this many books, the least a style tag is listed on.
DISLIKE_MIN_BOOKS = STYLE_MIN_BOOKS
# "About half" of an item's books rated low. 13 rated low and 2 liked of 28 is a dislike, which a
# limit at exactly half would miss.
ABOUT_HALF = 0.4
SCALE_MIN_WEIGHT_SHARE = 0.5
# About 600 tokens, read once per Analyst run.
MAX_PROFILE_CHARS = 2400
# With rated genres (GH #334): eight, so a liked kind that is read less than the kinds rated low
# is still listed, and room for their counts. On seven made-up readers the profiles took 2,565
# to 2,675 characters; at 2,400, two to four of the 15 tropes would have been dropped.
MAX_RATED_GENRES = 8
MAX_RATED_GENRES_PROFILE_CHARS = 2700
# No approved trope, genre or style tag is near this long; one that is would crowd out the rest.
MAX_NAME_CHARS = 80
# The Analysis page's signature tropes (GH #257, ADR-132): ranked as the profile ranks them, on at
# least 3 of the reader's books or 5% of them, whichever is more. Without it the most unusual
# tropes of a heavy reader are mostly ones on a single book; the chat keeps its own, looser rule.
SIGNATURE_MIN_BOOKS = 3
SIGNATURE_MIN_SHARE = 0.05
MAX_SIGNATURE_TROPES = 10

BASIS_THIN = "thin"
BASIS_READS_ONLY = "reads_only"
BASIS_RATINGS = "ratings"


@dataclass(frozen=True)
class Book:
    """One of the reader's books, counted once however often it was read.

    Attributes:
        finished: When the reader last finished it.
        rating: The rating on their latest rated read of it, 1 to 5; None when never rated.
    """

    finished: date
    rating: int | None = None


@dataclass(frozen=True)
class Catalog:
    """How common each item is across the catalog.

    Attributes:
        counts: For each item, how many catalog books carry it.
        books: How many catalog books carry any item.
    """

    counts: Mapping[str, int]
    books: int


@dataclass(frozen=True)
class RankedItem:
    """One entry of a ranked list.

    Attributes:
        name: The trope or style tag.
        books: How many of the reader's books carry it.
        liked: How many of those the reader rated at least half a star above their baseline,
            or 5 stars when the baseline is below 5.
        rated_low: How many they rated at least half a star below it, or 1 star when the
            baseline is above 1.
        unusual: The reader's share of books with it over the catalog's share; the reader's
            share alone when nothing was compared.
        rating: The average rating modifier of its books; 1 when none is rated.
        stars: The average of the ratings its books have; None when none is rated.
    """

    name: str
    books: int
    liked: int
    rated_low: int
    unusual: float
    rating: float
    stars: float | None = None

    @property
    def score(self) -> float:
        """What the entry is ranked by within its group."""
        return self.unusual * self.rating


@dataclass(frozen=True)
class ProfileInputs:
    """Everything the profile is built from, as the tool's queries give it.

    Attributes:
        reads: One ``(book, finished, rating)`` per row of the reader's history.
        trope_links: One ``(book, trope name)`` per approved, justified trope link of the
            reader's books.
        catalog: How common those tropes are across the catalog.
        genres_by_book: The catalog's genres for each of the reader's books.
        style_by_book: ``{field: [tag names]}`` for each of the reader's style-tagged books;
            a book that is absent is not tagged and has no style.
        scale_fields: The pick-one style fields, in the vocabulary's order.
        tag_fields: The pick-several style fields whose tags are listed.
    """

    reads: Sequence[tuple[Hashable, date, object]]
    trope_links: Sequence[tuple[Hashable, str]]
    catalog: Catalog
    genres_by_book: Mapping[Hashable, Iterable[object] | None]
    style_by_book: Mapping[Hashable, Mapping[str, Sequence[str]]]
    scale_fields: tuple[str, ...]
    tag_fields: tuple[str, ...]


def valid_rating(value: object) -> int | None:
    """A stored rating when it is a whole number from 1 to 5, otherwise None (unrated)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 5 else None


def collapse_reads(reads: Iterable[tuple[Hashable, date, object]]) -> dict[Hashable, Book]:
    """One ``Book`` per book: finished at its latest read, rated as on its latest rated read.

    Two rated reads of one book on the same date give the higher rating, so the result does
    not depend on the order the rows arrive in.

    Args:
        reads: ``(book, finished, rating)`` per history row. A rating that is not 1 to 5 is
            an unrated read.
    """
    finished: dict[Hashable, date] = {}
    rated: dict[Hashable, tuple[date, int]] = {}
    for book, when, stored in reads:
        if book not in finished or when > finished[book]:
            finished[book] = when
        rating = valid_rating(stored)
        if rating is not None and (book not in rated or (when, rating) > rated[book]):
            rated[book] = (when, rating)
    return {book: Book(when, rated[book][1] if book in rated else None) for book, when in finished.items()}


def baseline(books: Mapping[Hashable, Book], window: int = BASELINE_WINDOW) -> float:
    """The reader's baseline: the average rating of their most recently finished books.

    Args:
        books: The reader's books.
        window: How many of the most recent count; all of them when there are fewer.

    Returns:
        The average with each unrated book counted as 3 stars. Exactly 3 for a reader with
        no books or no ratings, and exactly the rating for a reader who gives every book the
        same one. Never below 1.
    """
    recent = sorted(books.items(), key=lambda item: (-item[1].finished.toordinal(), str(item[0])))[:window]
    if not recent:
        return float(UNRATED_STARS)
    return sum(UNRATED_STARS if book.rating is None else book.rating for _, book in recent) / len(recent)


def average_rating(books: Mapping[Hashable, Book]) -> float:
    """The average of every rating the reader gave, however long ago; 3 when they gave none.

    Unlike ``baseline`` it leaves unrated books out. Counted as 3 stars, a few hundred imported
    without a rating would pull it down until hardly any kind could average under it.
    """
    ratings = [book.rating for book in books.values() if book.rating is not None]
    return sum(ratings) / len(ratings) if ratings else float(UNRATED_STARS)


def rating_modifier(rating: int | None, baseline: float) -> float:
    """How much one book counts: its rating over the baseline, and 1 when it is unrated."""
    return 1.0 if rating is None else rating / baseline


def is_liked(rating: int | None, baseline: float) -> bool:
    """Whether a rating is clearly above the reader's baseline.

    At least half a star above it; or the top of the scale and above it at all. A reader who
    gives every book the same rating has that rating as their baseline, so none of theirs is.
    """
    if rating is None:
        return False
    return rating >= baseline + LIKED_MARGIN or (rating == TOP_RATING and rating > baseline)


def is_rated_low(rating: float | None, baseline: float) -> bool:
    """Whether a rating, or an average of ratings, is clearly below the reader's baseline (the
    mirror of ``is_liked``)."""
    if rating is None:
        return False
    return rating <= baseline - LIKED_MARGIN or (rating == BOTTOM_RATING and rating < baseline)


def _average_is_low(average: float, usual: float) -> bool:
    """``is_rated_low`` for a computed average, whose last bits are a rounding error.

    Without the rounding an average of all 1-star books, and without the allowance one at exactly
    half a star under ``usual``, would be low or not by the last bit of a division. An average of
    whole ratings is never this near the line without being on it, short of thousands of books.
    """
    return is_rated_low(round(average, 6), usual + 1e-6)


def is_disliked(item: RankedItem, baseline: float, overall: float) -> bool:
    """Whether the reader read an item's books but did not enjoy them.

    On ``DISLIKE_MIN_BOOKS`` books or more, with more of them rated low than liked, about half of
    them or more rated low, and an average rating that is half a star or more under the reader's
    own, or exactly 1 star and under it at all. The average must be that low twice:

    * against ``baseline``, with an unrated book counted at the baseline;
    * against ``overall``, by its ratings alone. The baseline is of the last 50 books and the item
      of all of its books, so by the first alone a reader who has become more generous would have
      the kind they always read held against them, for its old ratings. Against everything they
      rated, a kind that is over seven eighths of it can never be half a star low.

    This is the one definition of a dislike. It says nothing for a reader whose profile does not
    rest on ratings (``basis``), which the caller checks.

    Args:
        item: The item, as ``rank_items`` counted it against ``baseline``.
        baseline: The reader's baseline.
        overall: The average of all their ratings (``average_rating``).
    """
    return (
        item.books >= DISLIKE_MIN_BOOKS
        and item.rated_low > item.liked
        and item.rated_low >= ABOUT_HALF * item.books
        and _average_is_low(item.rating * baseline, baseline)
        and item.stars is not None
        and _average_is_low(item.stars, overall)
    )


def rank_items(
    carriers: Mapping[str, Collection[Hashable]],
    books: Mapping[Hashable, Book],
    baseline: float,
    *,
    population: int,
    catalog: Catalog | None = None,
) -> list[RankedItem]:
    """Rank tropes or style tags for one reader (the module docstring has the rule).

    Args:
        carriers: For each item, the reader's books that carry it. A book not in ``books``
            is ignored, and a book listed twice counts once.
        books: The reader's books.
        baseline: The reader's baseline.
        population: How many books the reader's share is taken over: all of their books for
            tropes, their style-tagged books for style tags.
        catalog: How common each item is across the catalog; None to rank by the reader's
            share alone.

    Returns:
        Items on two or more books by score, then items on one book by score. Ties break by
        the number of books (more first), then by name. Empty when there is nothing to
        divide by (no books, or a catalog with none).
    """
    if population <= 0 or (catalog is not None and catalog.books <= 0):
        return []
    ranked: list[RankedItem] = []
    for name, listed in carriers.items():
        ratings = [books[book].rating for book in set(listed) if book in books]
        if not ratings:
            continue
        count = len(ratings)
        given = [rating for rating in ratings if rating is not None]
        # Add-one smoothing, as today: a trope the catalog barely has cannot divide by almost
        # nothing. With no catalog the reader's share stands as it is.
        catalog_share = 1.0 if catalog is None else (catalog.counts.get(name, 0) + 1) / (catalog.books + 1)
        ranked.append(
            RankedItem(
                name=name,
                books=count,
                liked=sum(1 for r in ratings if is_liked(r, baseline)),
                rated_low=sum(1 for r in ratings if is_rated_low(r, baseline)),
                unusual=(count / population) / catalog_share,
                # fsum: the same books in another order must give the same score to the last bit.
                rating=math.fsum(rating_modifier(r, baseline) for r in ratings) / count,
                stars=sum(given) / len(given) if given else None,
            )
        )
    ranked.sort(key=lambda item: (item.books < ESTABLISHED_MIN_BOOKS, -item.score, -item.books, item.name))
    return ranked


def rank_tropes(
    trope_links: Iterable[tuple[Hashable, str]],
    books: Mapping[Hashable, Book],
    baseline: float,
    catalog: Catalog,
) -> list[RankedItem]:
    """The reader's tropes, ranked against the catalog: the one trope ranking.

    The chat's profile (``build_profile``) and the Analysis page (``signature_tropes``) both rank
    with it, so both order tropes alike. Their lists still differ: the page keeps only tropes on
    ``signature_min_books`` or more books, the profile tropes on two (single-book ones last).

    Args:
        trope_links: ``(book, trope name)`` per approved, justified link. A book not in
            ``books`` (logged between two queries) and a name that cannot be listed are left out.
        books: The reader's books.
        baseline: The reader's baseline.
        catalog: How common each trope is across the catalog.
    """
    carriers: dict[str, set[Hashable]] = {}
    for book, trope in trope_links:
        if book in books and _usable(trope):
            carriers.setdefault(trope, set()).add(book)
    return rank_items(carriers, books, baseline, population=len(books), catalog=catalog)


def signature_min_books(books_read: int) -> int:
    """The fewest of the reader's books a signature trope is on: 3, or 5% of them when more."""
    return max(SIGNATURE_MIN_BOOKS, math.ceil(SIGNATURE_MIN_SHARE * books_read))


def signature_tropes(
    reads: Iterable[tuple[Hashable, date, object]],
    trope_links: Iterable[tuple[Hashable, str]],
    catalog: Catalog,
    *,
    top_n: int = MAX_SIGNATURE_TROPES,
) -> tuple[int, list[RankedItem]]:
    """The reader's signature tropes for the Analysis page (GH #257).

    Args:
        reads: ``(book, finished, rating)`` per history row; a re-read counts once.
        trope_links: ``(book, trope name)`` per approved, justified link of the reader's books.
        catalog: How common those tropes are across the catalog.
        top_n: The most to return.

    Returns:
        The minimum number of books (``signature_min_books`` of the books read), and the tropes
        on at least that many, in the profile's order, at most ``top_n``. A reader with few books
        gets few or none: nothing below the minimum is put in to fill the list.
    """
    books = collapse_reads(reads)
    minimum = signature_min_books(len(books))
    ranked = rank_tropes(trope_links, books, baseline(books), catalog)
    return minimum, [item for item in ranked if item.books >= minimum][:top_n]


def genre_counts(genres_by_book: Mapping[Hashable, Iterable[object] | None]) -> list[tuple[str, int]]:
    """How many books carry each genre, most first, then by name. A book counts once per genre."""
    counts: dict[str, int] = {}
    for genres in genres_by_book.values():
        for genre in {g for g in genres or () if isinstance(g, str) and g.strip()}:
            counts[genre] = counts.get(genre, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def usual_scale_tags(
    style_by_book: Mapping[Hashable, Mapping[str, Sequence[str]]],
    books: Mapping[Hashable, Book],
    baseline: float,
    scale_fields: Sequence[str],
) -> dict[str, str]:
    """The reader's usual tag on each style scale, where they have one.

    Each book with a tag on a scale counts with its rating modifier. A scale's tag is named
    when it alone holds the most weight, that is at least half of the scale's weight, and at
    least five of the reader's books carry it. Unlike a mean position, a named tag cannot
    turn "half slow, half fast" into "medium".

    Args:
        style_by_book: ``{field: [tag names]}`` per style-tagged book.
        books: The reader's books.
        baseline: The reader's baseline.
        scale_fields: The scales to look at, in the order to report them.

    Returns:
        ``{field: tag}`` for the scales that have a usual tag.
    """
    usual: dict[str, str] = {}
    for field_name in scale_fields:
        modifiers: dict[str, list[float]] = {}
        for book, fields in style_by_book.items():
            for tag in set(fields.get(field_name, ())):
                modifiers.setdefault(tag, []).append(rating_modifier(books[book].rating, baseline))
        if not modifiers:
            continue
        weight = {tag: math.fsum(values) for tag, values in modifiers.items()}
        top = max(weight.values())
        leaders = [tag for tag, value in weight.items() if value == top]
        if len(leaders) != 1:
            continue
        (leader,) = leaders
        enough_weight = top >= SCALE_MIN_WEIGHT_SHARE * math.fsum(weight.values())
        # A tag whose name cannot be listed still holds its weight: the scale then has no
        # nameable usual tag, rather than its runner-up being named in its place.
        if enough_weight and len(modifiers[leader]) >= STYLE_MIN_BOOKS and _usable(leader):
            usual[field_name] = leader
    return usual


def basis(books_read: int, books_rated: int) -> str:
    """What the profile rests on: ``thin`` (few books), ``ratings`` or ``reads_only``."""
    if books_read < THIN_BELOW_BOOKS:
        return BASIS_THIN
    return BASIS_RATINGS if books_rated >= RATINGS_BASIS_MIN_RATED else BASIS_READS_ONLY


def _entry(key: str, item: RankedItem) -> dict:
    return {key: item.name, "books": item.books, "liked": item.liked, "rated_low": item.rated_low}


def _mark_dislikes(
    entries: Iterable[dict], key: str, ranked: Iterable[RankedItem], baseline: float, overall: float
) -> None:
    """Add ``"disliked": True`` to each entry whose item is one; the others get nothing."""
    names = {item.name for item in ranked if is_disliked(item, baseline, overall)}
    for entry in entries:
        if entry[key] in names:
            entry["disliked"] = True


def _size(profile: Mapping) -> int:
    return len(json.dumps(profile, ensure_ascii=False))


def cap_size(profile: Mapping, max_chars: int = MAX_PROFILE_CHARS) -> dict:
    """``profile``, with entries dropped from the ends of its lists until it fits.

    The lowest-ranked entry of the longest list goes first (a style tag before a genre before
    a trope when lists are equally long), so the lists shrink together and keep their order.
    The size is that of the profile as JSON text.

    Args:
        profile: A profile as ``build_profile`` shapes it; not changed.
        max_chars: The most characters the result may take.

    Returns:
        A profile of at most ``max_chars`` characters, provided the counts and the usual
        style tags alone fit.
    """
    style = profile["style"]
    capped = {
        **profile,
        "tropes": list(profile["tropes"]),
        "genres": list(profile["genres"]),
        "style": {**style, "usual": dict(style["usual"]), "tags": list(style["tags"])},
    }
    lists = [capped["style"]["tags"], capped["genres"], capped["tropes"]]
    while _size(capped) > max_chars and any(lists):
        max(lists, key=len).pop()
    while _size(capped) > max_chars and capped["style"]["usual"]:
        capped["style"]["usual"].popitem()
    return capped


def _rated_genres(
    genres_by_book: Mapping[Hashable, Iterable[object] | None], books: Mapping[Hashable, Book], baseline: float
) -> list[RankedItem]:
    """The reader's genres, ranked and counted like tropes but not compared with the catalog.

    Compared with it, tags the catalog barely has would come first (GH #334). A genre read
    often can therefore stand high although it was rated low, which its counts show.
    """
    carriers: dict[str, set[Hashable]] = {}
    for book, genres in genres_by_book.items():
        for genre in genres or ():
            if _usable(genre) and genre.strip():
                carriers.setdefault(genre, set()).add(book)
    return rank_items(carriers, books, baseline, population=len(books))


def build_profile(inputs: ProfileInputs, *, rated_genres: bool = False) -> dict:
    """The reader's profile: names and counts only, at most ``MAX_PROFILE_CHARS`` characters
    before its marks.

    Args:
        inputs: What the tool's queries returned. Anything about a book that is not in the
            reader's history (logged between two of the queries) is left out.
        rated_genres: List up to 8 genres ranked and rated as tropes are, instead of up to 6
            by count, in at most ``MAX_RATED_GENRES_PROFILE_CHARS`` characters
            (``CHAT_GENRE_SEARCH`` on, GH #334).

    Returns:
        ``books_read``, ``books_rated``, ``basis``, ``tropes`` (at most 15, ranked),
        ``genres`` (at most 6, by count) and ``style``: ``books_tagged``, ``usual`` (the
        usual tag per scale) and ``tags`` (at most 8 other tags on five or more books,
        ranked like tropes over the tagged books). No title, author or date. When ``basis`` is
        ``ratings``, an entry with counts that the reader did not enjoy also has ``disliked``:
        True (``is_disliked``). The marks are added after the size cap, 18 characters each, so
        that no entry is dropped for one.
    """
    books = collapse_reads(inputs.reads)
    base = baseline(books)
    rated = sum(1 for book in books.values() if book.rating is not None)

    tropes = rank_tropes(inputs.trope_links, books, base, inputs.catalog)

    genres_by_book = {b: g for b, g in inputs.genres_by_book.items() if b in books}
    ranked_genres: list[RankedItem] = []
    if rated_genres:
        ranked_genres = _rated_genres(genres_by_book, books, base)
        genres = [_entry("genre", item) for item in ranked_genres[:MAX_RATED_GENRES]]
    else:
        counted = [(genre, count) for genre, count in genre_counts(genres_by_book) if _usable(genre)]
        genres = [{"genre": genre, "books": count} for genre, count in counted[:MAX_GENRES]]

    styled = {book: fields for book, fields in inputs.style_by_book.items() if book in books}
    tag_carriers: dict[str, set[Hashable]] = {}
    for book, fields in styled.items():
        for field_name in inputs.tag_fields:
            for tag in fields.get(field_name, ()):
                if _usable(tag):
                    tag_carriers.setdefault(tag, set()).add(book)
    listed = {tag: on for tag, on in tag_carriers.items() if len(on) >= STYLE_MIN_BOOKS}
    tags = rank_items(listed, books, base, population=len(styled))

    profile = cap_size(
        {
            "books_read": len(books),
            "books_rated": rated,
            "basis": basis(len(books), rated),
            "tropes": [_entry("trope", item) for item in tropes[:MAX_TROPES]],
            "genres": genres,
            "style": {
                "books_tagged": len(styled),
                "usual": usual_scale_tags(styled, books, base, inputs.scale_fields),
                "tags": [_entry("tag", item) for item in tags[:MAX_STYLE_TAGS]],
            },
        },
        MAX_RATED_GENRES_PROFILE_CHARS if rated_genres else MAX_PROFILE_CHARS,
    )
    if profile["basis"] == BASIS_RATINGS:
        overall = average_rating(books)
        _mark_dislikes(profile["tropes"], "trope", tropes, base, overall)
        _mark_dislikes(profile["genres"], "genre", ranked_genres, base, overall)
        _mark_dislikes(profile["style"]["tags"], "tag", tags, base, overall)
    return profile


def _usable(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_NAME_CHARS
