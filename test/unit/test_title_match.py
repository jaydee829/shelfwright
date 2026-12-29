"""`titles_match`: is the title the Librarian is using the title of the work id it sent?
(ADR-073.) Pure function. The negatives matter most: every one is a pair of DIFFERENT
books that a looser rule would let through."""

from __future__ import annotations

import pytest

from agentic_librarian.pitches.title_match import (
    BY_COLON,
    DIRECT,
    MAX_TITLE_CHARS,
    NO_MATCH,
    fold_title,
    is_title_of,
    match_strength,
    names_title,
    titles_match,
    without_series_label,
)

CRESS = "Cress (The Lunar Chronicles, #3)"
BABEL = "Babel: Or the Necessity of Violence: An Arcane History of the Oxford Translators' Revolution"


@pytest.mark.parametrize(
    "given,catalog",
    [
        # the same title
        ("Piranesi", "Piranesi"),
        (CRESS, CRESS),
        # case and whitespace
        ("  the  TAINTED cup ", "The Tainted Cup"),
        # a trailing series parenthetical left off, or added
        ("Cress", CRESS),
        ("Cinder (The Lunar Chronicles, #1)", "Cinder"),
        ("Cress [The Lunar Chronicles 3]", "Cress"),
        ("Cress", "Cress (The Lunar Chronicles, #3)."),  # punctuation after the parenthetical
        ("Foo", "Foo (Bar) (Baz)"),
        ("The Fifth Season", "The Fifth Season (The Broken Earth, #1)"),
        # a subtitle after a colon left off, or added
        ("Babel", BABEL),
        ("Babel: Or the Necessity of Violence", BABEL),
        (BABEL, "Babel"),
        ("Babel： An Arcane History", "Babel"),  # full-width colon
        # both at once
        ("Legends & Lattes", "Legends & Lattes: A Novel of High Fantasy and Low Stakes (Legends & Lattes, #1)"),
        # punctuation
        ("The Daughters War", "The Daughters' War"),
        ("The Handmaid’s Tale", "The Handmaid's Tale"),
        ("We Are Legion (We Are Bob)", "We are Legion; We are Bob"),
        ("Mr Penumbra's 24-Hour Bookstore", "Mr. Penumbra’s 24‑Hour Bookstore"),
        ("Eleanor Oliphant Is Completely Fine!", "Eleanor Oliphant is Completely Fine"),
        # leading articles
        ("Hobbit", "The Hobbit"),
        ("The Night Circus", "Night Circus"),
        ("Gentleman in Moscow", "A Gentleman in Moscow"),
        ("An Absolutely Remarkable Thing", "Absolutely Remarkable Thing"),
        # ampersand / and
        ("Legends and Lattes", "Legends & Lattes"),
        ("Jonathan Strange & Mr Norrell", "Jonathan Strange and Mr. Norrell"),
        # non-ASCII
        ("Les Miserables", "Les Misérables"),
        ("Bábel", "Babel"),
        ("雪国", "雪国"),
        ("Мастер и Маргарита", "мастер и маргарита"),
        # a title that is only an article, or only symbols, still matches itself
        ("A", "A"),
        ("The", "The"),
        ("???", "???"),
    ],
)
def test_same_book_matches(given, catalog):
    assert titles_match(given, catalog) is True


@pytest.mark.parametrize(
    "given,catalog",
    [
        # the incident: another volume of the same series
        ("Cinder", CRESS),
        ("Cinder (The Lunar Chronicles, #1)", CRESS),
        ("Scarlet", CRESS),
        # the series name alone is not a volume
        ("The Lunar Chronicles", CRESS),
        ("Lunar Chronicles", "Cinder (The Lunar Chronicles, #1)"),
        ("The Lunar Chronicles #3", CRESS),
        # titles that differ only by volume number
        ("Saga, Vol. 1", "Saga, Vol. 2"),
        ("Saga (Volume 1)", "Saga (Volume 2)"),
        ("Saga, Volume 1", "Saga (Volume 2)"),
        ("Monstress 1", "Monstress 2"),
        # two volumes that share only a short form
        ("Mistborn: The Final Empire", "Mistborn: The Well of Ascension"),
        ("The Lord of the Rings: The Two Towers", "The Lord of the Rings: The Fellowship of the Ring"),
        ("Dune (Dune, #1)", "Dune Messiah (Dune, #2)"),
        # prefix collisions
        ("Dune", "Dune Messiah"),
        ("Dune Messiah", "Dune"),
        ("Dune", "Dune Messiah (Dune, #2)"),
        ("The Fifth", "The Fifth Season"),
        ("It", "It Ends with Us"),
        ("Circe", "Circe's Daughter"),
        # same author, different books
        ("Scarlet", "Cinder"),
        ("The Way of Kings", "Words of Radiance (The Stormlight Archive, #2)"),
        # the subtitle or the parenthetical alone is not the title
        ("Or the Necessity of Violence", BABEL),
        ("A Novel", "Piranesi: A Novel"),
        # outside Latin script a mark is part of the word, not an accent
        ("かき", "がき"),
        ("ハハ", "パパ"),
        ("कमल", "कमला"),
        # over-long on either side
        ("A" * (MAX_TITLE_CHARS + 1), "A" * (MAX_TITLE_CHARS + 1)),
        # blank or unusable on either side
        ("", "Piranesi"),
        ("   ", "Piranesi"),
        ("Piranesi", ""),
        ("", ""),
        ("???", "Piranesi"),
        ("???", "!!!"),
        ("()", "Piranesi"),
        (None, "Piranesi"),
        ("Piranesi", None),
        (["Piranesi"], "Piranesi"),
        (7, "7"),
    ],
)
def test_different_books_do_not_match(given, catalog):
    assert titles_match(given, catalog) is False


@pytest.mark.parametrize(
    "a,b",
    [("Cress", CRESS), ("Cinder", CRESS), ("Babel", BABEL), ("Dune", "Dune Messiah"), ("Hobbit", "The Hobbit")],
)
def test_the_rule_is_symmetric(a, b):
    assert titles_match(a, b) is titles_match(b, a)


@pytest.mark.parametrize(
    "text,folded",
    [
        ("  The   Hobbit ", "hobbit"),
        ("Legends & Lattes", "legends and lattes"),
        ("The Daughters' War", "daughters war"),
        ("Les Misérables", "les miserables"),
        ("Cress (The Lunar Chronicles, #3)", "cress the lunar chronicles 3"),
        ("A", "a"),
        ("An", "an"),
        ("Theory of Everything", "theory of everything"),  # "the" only as a whole word
        ("???", ""),
        (None, ""),
    ],
)
def test_fold_title(text, folded):
    assert fold_title(text) == folded


@pytest.mark.parametrize(
    "given,catalog,strength",
    [
        ("Cress", CRESS, DIRECT),
        (CRESS, "Cress", DIRECT),
        ("cress", "Cress", DIRECT),
        ("Babel", BABEL, BY_COLON),
        (BABEL, "Babel", BY_COLON),
        # the shape the tools check against the catalog: a series name before a colon
        ("Dune", "Dune: House Atreides", BY_COLON),
        ("The Hunger Games: Catching Fire", "The Hunger Games", BY_COLON),
        ("Thrawn", "Thrawn: Alliances (Star Wars: Thrawn, #2)", BY_COLON),
        ("Cinder", CRESS, NO_MATCH),
        ("", "Cress", NO_MATCH),
    ],
)
def test_match_strength(given, catalog, strength):
    assert match_strength(given, catalog) == strength
    assert titles_match(given, catalog) is (strength != NO_MATCH)


@pytest.mark.parametrize("title", ["a:" * 250, ":" * 499 + "a", "(a)" * 160, "a (" * 160, "[" * 500])
def test_a_pathological_title_is_cheap_to_compare(title):
    """Titles are model text or web-derived catalog text, compared while the reader's
    presenting lock is held. The cuts per title are bounded, so this is fast."""
    import time

    started = time.perf_counter()
    match_strength(title, "b")
    match_strength("b", title)
    match_strength(title, title)
    assert time.perf_counter() - started < 0.5


# --- names_title: did the reader write this book's title? (GH #282) -------------------------------


@pytest.mark.parametrize(
    "texts,catalog",
    [
        (["Tell me about The Hollow Orrery again"], "The Hollow Orrery"),
        # folded as the app folds titles: case, punctuation, apostrophes, a leading article
        (["can I reread the hollow orrery?"], "The Hollow Orrery"),
        (["I want to re-read  HOLLOW ORRERY!"], "The Hollow Orrery"),
        (["Saint Ives's Clockwork, please"], "Saint Ives’s Clockwork"),
        # a trailing series parenthetical is not something a reader writes
        (["What about Unsung Gears"], "Unsung Gears (The Brass Cycle, #2)"),
        # any of the reader's messages in the conversation counts
        (["hello", "I loved Unsung Gears", "what next?"], "Unsung Gears (The Brass Cycle, #2)"),
        (["The Hollow Orrery"], "The Hollow Orrery"),
    ],
)
def test_names_title_finds_the_title_in_what_the_reader_wrote(texts, catalog):
    assert names_title(texts, catalog) is True


@pytest.mark.parametrize(
    "texts,catalog",
    [
        # the eval's failure: a series named, a volume already read presented
        (["What's the next Brass Cycle book I should read?"], "Unsung Gears (The Brass Cycle, #2)"),
        # a series name in front of a colon is the series, not the book
        (["Which Brass Cycle book should I listen to next?"], "Brass Cycle: Unsung Gears"),
        # only whole words: a title inside a longer word is not named
        (["I adore orreries"], "Orrer"),
        (["the hollow orrerys"], "The Hollow Orrery"),
        # described, not named
        (["the one with the clockwork observatory"], "The Hollow Orrery"),
        ([], "The Hollow Orrery"),
        ([None, "", "   "], "The Hollow Orrery"),
        (["anything"], ""),
        (["!!!"], "!!!"),
    ],
)
def test_names_title_refuses_what_does_not_name_the_book(texts, catalog):
    assert names_title(texts, catalog) is False


# Review of #289: a series named after its first book, a sequel containing the first book's
# title, a one-word title after "The", and catalog subtitles.


@pytest.mark.parametrize(
    "texts,catalog,siblings",
    [
        # a series word right after the title makes it the series, not the book
        (["What is the next Red Rising book?"], "Red Rising", ()),
        (["next in the Foundation series"], "Foundation (Foundation, #1)", ()),
        (["any more Hollow Orrery novels?"], "The Hollow Orrery", ()),
        # the reader named a longer title by the same author that contains this one
        (["I want Dune Messiah"], "Dune", ("Dune Messiah", "Children of Dune")),
        # "The" + one word: the article must be written
        (["what should I read on a road trip"], "The Road", ()),
        (["I can not stand slow books"], "The Stand", ()),
        # the part before the colon is another work's title by the same author
        (["Dune again please"], "Dune: House of Sand", ("Dune",)),
        # ... or the series name of a numbered volume
        (["the next mistborn please"], "Mistborn: The Final Empire (Mistborn, #1)", ()),
        # a volume-number subtitle whose head is also a sibling's head: the head is the series
        (["what's next in Saltglass Harbour?"], "Saltglass Harbour: Book 2", ("Saltglass Harbour: Book 1",)),
        (["more Cradle please"], "Cradle: Volume 2", ("Cradle: Volume 1",)),
    ],
)
def test_names_title_refuses_a_series_a_sequel_and_a_bare_common_word(texts, catalog, siblings):
    assert names_title(texts, catalog, siblings) is False


@pytest.mark.parametrize(
    "texts,catalog,siblings",
    [
        (["show me Dune again"], "Dune", ("Dune Messiah",)),
        (["I'd like to re-read Red Rising"], "Red Rising", ()),
        # a longer title that is NOT given as a sibling (another author's) does not interfere
        (["I want Dune Messiah"], "Dune", ()),
        (["I want to reread The Road"], "The Road", ()),
        (["the stand, again please"], "The Stand", ()),
        # two or more words after the article may match without it
        (["memory called empire again"], "A Memory Called Empire", ()),
        # a generic subtitle: the part before the colon is the title
        (["I loved Project Hail Mary"], "Project Hail Mary: A Novel", ()),
        (["Babel please"], "Babel: Or the Necessity of Violence", ()),
        (["Saltglass Harbour again"], "Saltglass Harbour: Book 2", ()),
        # not generic, but no other work by the author has that title
        (["can I have Wayfarers again"], "Wayfarers: A Long Way Out", ("Record of a Spaceborn Few",)),
        # the full title still counts
        (["Mistborn: The Final Empire again"], "Mistborn: The Final Empire (Mistborn, #1)", ()),
        (["The Final Empire please"], "The Final Empire (Mistborn, #1)", ()),
    ],
)
def test_names_title_still_finds_a_named_book(texts, catalog, siblings):
    assert names_title(texts, catalog, siblings) is True


@pytest.mark.parametrize(
    ("text", "catalog", "series", "expected"),
    [
        # The catalog's title is bare; that "Mistborn" is a series is known from its links (ADR-129).
        ("the next mistborn please", "Mistborn: The Final Empire", ["Mistborn"], False),
        ("the next mistborn please", "Mistborn: The Final Empire", ["The Mistborn Saga"], False),
        ("the next mistborn please", "Mistborn: The Final Empire", ["Mistborn Era 1", "mistborn"], False),
        ("Mistborn: The Final Empire again", "Mistborn: The Final Empire", ["Mistborn"], True),
        # Another series says nothing of the part before the colon, and a series is no reason to refuse a title.
        ("can I have Wayfarers again", "Wayfarers: A Long Way Out", ["Galactic Commons"], True),
        ("I'd like to re-read Red Rising", "Red Rising", ["Red Rising Saga"], True),
        ("I loved Project Hail Mary", "Project Hail Mary: A Novel", ["Project Hail Mary"], True),
        # Without the series, the part before the colon counts as a title: why they are asked for.
        ("the next mistborn please", "Mistborn: The Final Empire", [], True),
    ],
)
def test_names_title_knows_a_series_name_from_the_books_links(text, catalog, series, expected):
    assert names_title([text], catalog, (), series) is expected


def test_names_title_residual_the_article_and_word_in_ordinary_prose():
    """A named limit (ADR-100): the article rule needs "the road" written, and ordinary
    prose can contain exactly that ("on the road trip"). Words alone cannot tell them apart."""
    assert names_title(["what should I read on the road trip"], "The Road") is True


@pytest.mark.parametrize(
    "texts,catalog,siblings,expected",
    [
        # a plain-generic subtitle keeps its head whatever same-author editions exist
        (["I loved Project Hail Mary"], "Project Hail Mary: A Novel", ("Project Hail Mary: The Graphic Novel",), True),
        # a volume marker beside a sibling volume: the head is the series
        (["what's next in Saltglass Harbour?"], "Saltglass Harbour: Book 2", ("Saltglass Harbour: Book 1",), False),
        (["more Cradle please"], "Cradle: Volume 2", ("Cradle: Volume 1",), False),
        # the volume itself, with or without the colon
        (["Cradle: Volume 2 again"], "Cradle: Volume 2", ("Cradle: Volume 1",), True),
        (["Cradle Volume 2 again"], "Cradle: Volume 2", ("Cradle: Volume 1",), True),
        (["re-read Red Rising"], "Red Rising", ("Red Rising: Sons of Ares",), True),
        (["I want Dune Messiah"], "Dune", ("Dune Messiah",), False),
    ],
)
def test_names_title_sibling_heads_only_block_a_series_head(texts, catalog, siblings, expected):
    assert names_title(texts, catalog, siblings) is expected


# --- a Goodreads series label (GH #285) ----------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "base"),
    [
        ("Fourth Wing (The Empyrean, #1)", "Fourth Wing"),
        ("Cress (The Lunar Chronicles, #3)", "Cress"),
        ("Throne of Glass (Throne of Glass, #1)", "Throne of Glass"),
        ("The Knave and the Moon  (The Stonewater Kingdom, #2)", "The Knave and the Moon"),
        ("The Assassin's Blade (Throne of Glass, #0.5)", "The Assassin's Blade"),
        ("Guards! Guards! (Discworld, #8; City Watch, #1)", "Guards! Guards!"),
        ("The Stonewater Omnibus (The Stonewater Kingdom, #1-3)", "The Stonewater Omnibus"),
        ("Cinder (Lunar Chronicles #1).", "Cinder"),
        ("Cinder （The Lunar Chronicles, ＃1）", "Cinder"),
        ("We Are Legion (We Are Bob) (Bobiverse, #1)", "We Are Legion (We Are Bob)"),
        ("Saga (Saga, #1; Other Cycle, #4)", "Saga"),
        ("The Book of Tides (The Book, #2)", "The Book of Tides"),
    ],
)
def test_without_series_label_removes_a_trailing_goodreads_label(title, base):
    assert without_series_label(title) == base


@pytest.mark.parametrize(
    "title",
    [
        "Fourth Wing",
        "Mistborn: Secret History",
        # A number with no series name numbers the title itself.
        "Saga (Volume 2)",
        "Saga (#2)",
        "Nineteen Eighty-Four (1984)",
        # No "#": another wording, left alone (see the module's residuals).
        "Cress (Lunar Chronicles Book 3)",
        "We Are Legion (We Are Bob)",
        "Cooking Basics (2nd Edition)",
        # The label is not at the end, or is all there is.
        "(The Empyrean, #1) Fourth Wing",
        "(The Empyrean, #1)",
        # A volume titled as its series is the first one: these are later volumes.
        "Saga (Saga, #2)",
        "Saga (Saga, #1.5)",
        # Whichever entry of the label says so.
        "Saga (Saga, #2; Other Cycle, #1)",
        "Saga (Other Cycle, #1; Saga, #2)",
        # A "series" that is only a volume word numbers the title.
        "Saga (Book #2)",
        "Saga (Vol. #2)",
        "Saga (Other Cycle, #1; Book #2)",
        # PR #295 review: more words that number the title itself.
        "Saga (Episode #2)",
        "Saga (Chapter #2)",
        "Saga (Bk #2)",
        "Saga (Bk. #2)",
        "Saga (Season #2)",
        # PR #295 review: a self-named omnibus is the whole series, never its first volume.
        "Mistborn (Mistborn, #1-3)",
        "The Lord of the Rings (The Lord of the Rings, #1–3)",
        "Mistborn (Mistborn, #1-3; Cosmere, #4)",
        "x" * (MAX_TITLE_CHARS + 1) + " (Series, #1)",
        "",
        None,
        7,
    ],
)
def test_without_series_label_leaves_every_other_title_alone(title):
    assert without_series_label(title) is None


@pytest.mark.parametrize(
    "title", ["(a" * 250, "(" + "a" * 499, " " * 500, "(a, #" * 100, "(" + "a, " * 160 + "#", "a (b, #1" * 60]
)
def test_a_pathological_title_is_cheap_to_strip(title):
    """Catalog titles are web-derived text and this runs on every candidate of a lookup."""
    import time

    started = time.perf_counter()
    without_series_label(title)
    assert time.perf_counter() - started < 0.5


# --- is this the title of that one book, with or without its author? (GH #182) -----------------
#
# Used to open a book when no id came with the title, so nothing else checks which book it is.

COREY = ("James S. A. Corey",)
# As the catalog credits it: one record that mixes Nesbø's book with another of the same title.
KINGDOM = ("Clive Cussler", "Grant Blackwood", "Jo Nesbø")
OMENS = ("Neil Gaiman", "Terry Pratchett")


@pytest.mark.parametrize(
    "given,catalog,authors",
    [
        ("Cibola Burn", "Cibola Burn", COREY),
        # as the Critic wrote titles in the recorded runs
        ("Cibola Burn by James S. A. Corey", "Cibola Burn", COREY),
        ("Cibola Burn - James S. A. Corey", "Cibola Burn", COREY),
        ("Cibola Burn-James S.A. Corey", "Cibola Burn", COREY),
        ("Cibola Burn (James S. A. Corey)", "Cibola Burn", COREY),
        ("cibola-burn-james-s-a-corey", "Cibola Burn", COREY),
        ("cibola_burn_corey", "Cibola Burn", COREY),
        ("the_cornwalls_are_gone_dubois_patterson", "The Cornwalls Are Gone", ("James Patterson", "Brendan DuBois")),
        ("The Kingdom by Jo Nesbø", "The Kingdom", KINGDOM),
        ("mondays-not-coming-jackson", "Monday's Not Coming", ("Tiffany D. Jackson",)),
        # two authors, with and without a joining word; one credit can hold both names
        ("Good Omens by Neil Gaiman and Terry Pratchett", "Good Omens", OMENS),
        ("Good Omens by Terry Pratchett & Neil Gaiman", "Good Omens", OMENS),
        ("Good Omens - Gaiman and Pratchett", "Good Omens", OMENS),
        ("Good Omens by Neil Gaiman, Terry Pratchett", "Good Omens", OMENS),
        ("The Return by A. Ash, B. Birch and C. Cole", "The Return", ("A. Ash", "B. Birch", "C. Cole")),
        ("Relic by Preston and Child", "Relic", ("Douglas Preston and Lincoln Child",)),
        # case, punctuation, stray spaces
        ("the BOOK that wouldnt burn", "The Book That Wouldn't Burn ", ("Mark Lawrence",)),
        ("Dear Girls - Intimate Tales", "Dear Girls: Intimate Tales", ("Ali Wong",)),
        # the catalog's own series label, given or left off
        ("The Final Gambit", "The Final Gambit (The Inheritance Games, #3)", ("Jennifer Lynn Barnes",)),
        (
            "The Final Gambit (Jennifer Lynn Barnes)",
            "The Final Gambit (The Inheritance Games, #3)",
            ("Jennifer Lynn Barnes",),
        ),
        ("The Final Gambit (The Inheritance Games, #3)", "The Final Gambit (The Inheritance Games, #3)", ()),
        # a subtitle that only says what kind of book it is, on either side
        ("First Lie Wins", "First Lie Wins: A Novel", ("Ashley Elston",)),
        ("First Lie Wins: A Novel", "First Lie Wins", ("Ashley Elston",)),
        ("First Lie Wins: A Novel by Ashley Elston", "First Lie Wins", ("Ashley Elston",)),
        ("First Lie Wins (A Novel)", "First Lie Wins", ("Ashley Elston",)),
        ("First Lie Wins: A Novel - Ashley Elston", "First Lie Wins: A Novel", ("Ashley Elston",)),
        ("first-lie-wins-a-novel", "First Lie Wins: A Novel", ("Ashley Elston",)),
        ("Legends & Lattes", "Legends & Lattes: A Novel (Legends & Lattes, #1)", ("Travis Baldree",)),
        # a title with "by" in it, and one that is a number
        ("Stand by Me", "Stand by Me", ("Judi Curtin",)),
        ("1984 by George Orwell", "1984", ("George Orwell",)),
    ],
)
def test_is_title_of_the_book_it_names(given, catalog, authors):
    assert is_title_of(given, catalog, authors) is True


@pytest.mark.parametrize(
    "given,catalog,authors",
    [
        # the same title by somebody else
        ("The Return by Nicholas Sparks", "The Return", ("Rachel Harrison",)),
        ("The Return by Rachel Caine", "The Return", ("Rachel Harrison",)),
        ("The Return by Rachel Harrison", "The Return", ()),
        # a series name, or another volume: what a cut at the colon would let through
        ("Mistborn", "Mistborn: Secret History", ("Brandon Sanderson",)),
        ("Dune", "Dune: House Atreides", ("Brian Herbert",)),
        ("Something Is Killing the Children", "Something Is Killing the Children: Hope Is a Knife", ()),
        ("Red Rising: Golden Son", "Red Rising", ("Pierce Brown",)),
        ("Impact Winter: Season 2", "Impact Winter", ()),
        # a bracket that numbers the title itself
        ("Saga", "Saga (Volume 2)", ()),
        ("Saga", "Saga (Saga, #2)", ()),
        ("Mistborn", "Mistborn (Mistborn, #1-3)", ()),
        # a label the catalog title does not carry: "Insatiable" is also another author's book
        ("Insatiable (The Edge of Darkness, #1)", "Insatiable", ("Meg Cabot",)),
        # a longer title that starts with this one, whatever the author is called
        ("Dune Messiah", "Dune", ("Frank Herbert",)),
        ("Dune Messiah by Frank Herbert", "Dune", ("Frank Herbert",)),
        ("Throne of Glass Stories", "Throne of Glass", ("Sarah J. Maas",)),
        ("Now or Never", "Now", ("Antoine Laurain",)),
        # a volume number that is also one of the author's initials, or a part of the name
        ("Vicious V", "Vicious", ("V. E. Schwab",)),
        ("Vicious V - V. E. Schwab", "Vicious", ("V. E. Schwab",)),
        ("Vicious II", "Vicious", ("Henry Adams II",)),
        # another title made of this one and a word of the author's name
        ("Emma Jane by Austen", "Emma", ("Jane Austen",)),
        ("Love, Grace and Hope", "Love", ("Grace Hope",)),
        # "and" joins two credited people, nothing else
        ("Good Omens by Neil Gaiman and", "Good Omens", OMENS),
        ("Good Omens and Terry Pratchett", "Good Omens", OMENS),
        ("Good Omens by Neil and Gaiman", "Good Omens", OMENS),
        ("Good Omens by Neil Gaiman and and Terry Pratchett", "Good Omens", OMENS),
        ("Dune by Frank Herbert and Brian Herbert", "Dune", ("Frank Herbert",)),
        # two different kinds of book
        ("Insatiable: A Memoir", "Insatiable: A Novel", ()),
        ("Insatiable: A Memoir by Meg Cabot", "Insatiable: A Novel", ("Meg Cabot",)),
        ("Insatiable: A Thriller", "Insatiable: A Novel (The Edge, #1)", ()),
        # a title that ends in a kind: no mark sets it off, so it is no subtitle
        ("How to Write", "How to Write a Novel", ()),
        ("How to Write a Novel", "How to Write", ()),
        ("how-to-write-a-novel", "How to Write", ()),
        ("This Is Not a Memoir", "This Is Not a Novel", ("David Markson",)),
        ("Hunger: A Novel Approach", "Hunger", ()),
        # words nobody can vouch for
        ("cold-days-dresden-14", "Cold Days", ("Jim Butcher",)),
        ("The-Captain-UUID", "The Captain", ("Will Wight",)),
        # nothing after "by", an id, blanks, and what is no text at all
        ("Cibola Burn by", "Cibola Burn", COREY),
        ("7a810f84-1809-467a-a681-37f2a136ec26", "Cibola Burn", COREY),
        ("", "Cibola Burn", COREY),
        ("???", "???", ()),
        ("Cibola Burn", "", COREY),
        (None, "Cibola Burn", COREY),
        ("Cibola Burn", None, COREY),
        (["Cibola Burn"], "Cibola Burn", COREY),
        ("x" * (MAX_TITLE_CHARS + 1), "x" * (MAX_TITLE_CHARS + 1), ()),
    ],
)
def test_is_title_of_refuses_what_may_be_another_book(given, catalog, authors):
    assert is_title_of(given, catalog, authors) is False


def test_is_title_of_ignores_an_author_that_is_no_text():
    assert is_title_of("Cibola Burn by Corey", "Cibola Burn", (None, 7, *COREY)) is True
    assert is_title_of("Cibola Burn by None", "Cibola Burn", (None,)) is False
