"""`titles_match`: is the title the Librarian is using the title of the work id it sent?
(ADR-073.) Pure function. The negatives matter most: every one is a pair of DIFFERENT
books that a looser rule would let through."""

from __future__ import annotations

import pytest

from agentic_librarian.pitches.title_match import fold_title, titles_match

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
