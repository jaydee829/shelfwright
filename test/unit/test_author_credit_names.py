"""The name rules behind the GH #203 author-credit repair: which author rows read as several
people's credits joined into one, and which two names on one work are one person.

These rules only shortlist. The planner then requires structural agreement from the catalog
(every part of a combined credit names an existing author row; a near-duplicate pair sits on
the same work), so the cases below are about what the text alone must never claim."""

from __future__ import annotations

import pytest

from agentic_librarian.etl.author_credit_names import (
    COMBINED,
    LAST_FIRST,
    ORGANIZATION,
    SINGLE,
    credit_shape,
    edit_distance,
    full_name_shaped,
    name_key,
    near_duplicate,
    well_formed,
)

# --- name hygiene ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("H.G. Parry", True),
        ("Hernan Diaz", True),
        ("Hernán Díaz", True),  # accents say nothing either way
        ("Abi Dare", True),
        ("Scarlett St Clair", True),
        ("bell hooks", True),  # lower case is a choice some authors make
        ("H. G. PARRY", False),  # all caps
        ("J. L. VAMPA", False),
        ("Scarlett St.  Clair", False),  # doubled space
        (" Andy Weir", False),
        ("Andy Weir ", False),
        ("Andy\tWeir", False),
        ("Andy Weir", False),  # no-break space
    ],
)
def test_well_formed(name, expected):
    assert well_formed(name) is expected


# --- combined credits -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "parts"),
    [
        ("James Patterson & Candice Fox", ("James Patterson", "Candice Fox")),
        ("James Patterson, David Ellis", ("James Patterson", "David Ellis")),
        ("Greer Hendricks, Sarah Pekkanen", ("Greer Hendricks", "Sarah Pekkanen")),
        ("James Patterson and Maxine Paetro", ("James Patterson", "Maxine Paetro")),
        ("James Patterson AND Maxine Paetro", ("James Patterson", "Maxine Paetro")),
        ("Tom Clancy, Steve Pieczenik and Jeff Rovin", ("Tom Clancy", "Steve Pieczenik", "Jeff Rovin")),
        ("Ilona Andrews & Jeff Dean & Gordon Andrews", ("Ilona Andrews", "Jeff Dean", "Gordon Andrews")),
        ("  Neil Gaiman ,  Terry Pratchett  ", ("Neil Gaiman", "Terry Pratchett")),
        # A suffix belongs to the name before it, not to a second person.
        (
            "Martin Luther King, Jr. and Coretta Scott King",
            ("Martin Luther King, Jr.", "Coretta Scott King"),
        ),
        ("Harry Connick, Jr., Branford Marsalis", ("Harry Connick, Jr.", "Branford Marsalis")),
        # A duplicated credit is combined even with one-word parts.
        ("Casualfarmer, CasualFarmer", ("Casualfarmer", "CasualFarmer")),
        ("Casualfarmer, CasualFarmer, casualfarmer", ("Casualfarmer", "CasualFarmer", "casualfarmer")),
    ],
)
def test_combined_credits_split_into_their_parts(name, parts):
    shape = credit_shape(name)
    assert shape.kind == COMBINED
    assert shape.parts == parts


@pytest.mark.parametrize(
    ("name", "duplicated"),
    [("Casualfarmer, CasualFarmer", True), ("James Patterson & Candice Fox", False)],
)
def test_a_duplicated_credit_is_marked(name, duplicated):
    assert credit_shape(name).duplicated is duplicated


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        # One person.
        ("Gabrielle Zevin", SINGLE),
        ("Andy Weir", SINGLE),
        ("Brandon Sanderson", SINGLE),
        ("Sandy Andrews", SINGLE),  # "and" inside a word is not a separator
        ("A&W Collective", SINGLE),  # "&" with no spaces around it is not a separator
        ("Martin Luther King, Jr.", SINGLE),
        ("Harry Connick, Jr", SINGLE),
        ("Sammy Davis, Jr., ", SINGLE),
        ("John Smith, III", SINGLE),
        ("Jane Doe, PhD", SINGLE),
        ("Jane Doe, M.D.", SINGLE),
        ("Casualfarmer", SINGLE),
        # "Last, First" is one person; a comma alone does not make two.
        ("Ware, Ruth", LAST_FIRST),
        ("Le Guin, Ursula K.", LAST_FIRST),
        ("Tolkien, J. R. R.", LAST_FIRST),
        ("Homer, Virgil", LAST_FIRST),
        # Organizations whose names hold "and", "&" or commas.
        ("Royston and District Local History Society", ORGANIZATION),
        ("Simon & Schuster Audio", ORGANIZATION),
        ("Barnes and Noble Classics", ORGANIZATION),
        ("Smith & Sons Publishing", ORGANIZATION),
        ("The Editors of Fine Cooking, Taunton Press", ORGANIZATION),
        ("Department of History and Archaeology", ORGANIZATION),
        ("Penguin Random House Audio, Inc.", ORGANIZATION),
    ],
)
def test_names_that_are_not_combined_credits(name, kind):
    shape = credit_shape(name)
    assert shape.kind == kind
    assert shape.parts == ()


@pytest.mark.parametrize("name", ["", "   ", ",", " and ", " & ", ", ,"])
def test_empty_and_separator_only_names_are_single(name):
    assert credit_shape(name).kind == SINGLE


@pytest.mark.parametrize(
    ("segment", "expected"),
    [
        ("Candice Fox", True),
        ("Ursula K. Le Guin", True),
        ("Ursula K.", False),  # ends in an initial: the tail of a "Last, First" name
        ("Ware", False),
        ("J.", False),
        ("Jr.", False),
    ],
)
def test_full_name_shape(segment, expected):
    assert full_name_shaped(segment) is expected


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("James Patterson", "james patterson"),
        ("James  Patterson", "James Patterson "),
        ("Casualfarmer", "CasualFarmer"),
    ],
)
def test_name_key_is_case_and_space_insensitive(a, b):
    assert name_key(a) == name_key(b)


# --- near-duplicates on one work ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "basis"),
    [
        ("Edward Robertson", "Edward W. Robertson", "initials"),
        ("Edward W Robertson", "Edward W. Robertson", "punctuation"),
        ("J.R.R. Tolkien", "J. R. R. Tolkien", "punctuation"),
        ("Kevin Anderson", "Kevin J. Anderson", "initials"),
        ("Dennis Taylor", "Dennis E. Taylor", "initials"),
        ("Grabrielle Zevin", "Gabrielle Zevin", "spelling"),
        ("Brandon Sandersen", "Brandon Sanderson", "spelling"),
        ("Gabrielle Zevin", "Gabrielle Zevín", "punctuation"),  # accents folded
        ("Robertson, Edward", "Edward Robertson", "word_order"),
        ("Patrick O'Brian", "Patrick OBrian", "punctuation"),
        ("Jean-Luc Picard", "Jean Luc Picard", "punctuation"),
    ],
)
def test_near_duplicates(a, b, basis):
    assert near_duplicate(a, b) == basis
    assert near_duplicate(b, a) == basis


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # Different people who can share a book.
        ("Ilona Andrews", "Gordon Andrews"),
        ("Frank Herbert", "Brian Herbert"),
        ("Mike Carey", "Linda Carey"),
        ("Jane Smith", "John Smith"),
        ("Anne Smith", "Ann Smith"),  # short given names: too little to call a typo
        ("Mason Cole", "Jason Cole"),  # one letter apart, different first letter
        # A suffix marks a different generation.
        ("Martin Luther King", "Martin Luther King Jr."),
        ("John Smith", "John Smith III"),
        # Different initials are different people.
        ("Edward W. Robertson", "Edward Q. Robertson"),
        ("J. Smith", "K. Smith"),
        # A surname with only initials is too little to merge on.
        ("J. Smith", "Smith"),
        # An initial against a full given name is left alone.
        ("E. Robertson", "Edward Robertson"),
        # Unrelated.
        ("Brian Azzarello", "Gabrielle Zevin"),
        ("Harper L. Woods", "Edward W. Robertson"),
        ("Casualfarmer", "Casualfarmers"),  # one word only
    ],
)
def test_not_near_duplicates(a, b):
    assert near_duplicate(a, b) is None
    assert near_duplicate(b, a) is None


@pytest.mark.parametrize(
    ("a", "b", "distance"),
    [
        ("grabrielle", "gabrielle", 1),
        ("sanderson", "sandersen", 1),
        ("abcd", "abdc", 1),  # a swap counts once
        ("kitten", "sitting", 3),
        ("same", "same", 0),
        ("", "abc", 3),
    ],
)
def test_edit_distance(a, b, distance):
    assert edit_distance(a, b) == distance
