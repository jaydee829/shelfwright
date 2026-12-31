"""What the Analyst's words come to in the catalog's names (GH #347, ADR-122). Pure.

The phrases are the ones the model wrote in the trial of 2026-12-28, and the names are the catalog's own.
"""

from __future__ import annotations

import re
import time
from uuid import UUID

import pytest

from agentic_librarian.ideas.phrases import (
    AVOIDING,
    Dictionary,
    Tags,
    ToCheck,
    fold,
    idea_is_refused,
    names_the_request,
    own_names_show_what_is_refused,
    plain_refusals,
    plainly_asks_for,
    read_kind,
    read_request,
    reader_asks_for,
    refusals_missing,
    refused_thing,
    says_little,
    true_or_novel,
    wishes_naming,
    words,
)

GENRES = {
    "Fantasy": 576,
    "Adventure": 418,
    "Science Fiction": 376,
    "Young Adult": 251,
    "Fiction": 241,
    "Thriller": 198,
    "Mystery": 178,
    "Romance": 171,
    "War": 108,
    "History": 59,
    "Literary": 72,
    "Epic": 44,
    "Humor": 38,
    "Murder": 32,
    "Historical": 27,
    "Dark Romance": 18,
    "Fantasyromance": 10,
    "Fantasy Romance": 23,
    "Epic Fantasy": 8,
    "Light Novels": 7,
    "Retellings": 7,
    "Science": 6,
    "Cozy Fantasy": 6,
    "Psychological Thriller": 5,
    "Psychological": 3,
    "Short Stories": 3,
    "Fairy Tales": 1,
}
MOODS = ("Funny", "Lighthearted", "Dark", "Sad", "Slow Paced", "Short")


def _id(n: int) -> UUID:
    return UUID(int=n)


TROPES = {
    "The Heist / Long Con": _id(1),
    "Locked Room / Siege Situation": _id(2),
    "War as Political Chess / The Unlikely General": _id(3),
    "Murder Mystery Within the Adventure": _id(4),
    "Forbidden Woman Warrior": _id(5),
    "Star-Crossed Romance / Love That Cannot Survive": _id(6),
    "Parental Love as Heroic Motivation": _id(7),
}
NAMES = Dictionary(GENRES, MOODS, TROPES, books=1186)


def _book(*genres: str, moods: tuple[str, ...] = (), tropes: tuple[int, ...] = ()) -> Tags:
    return Tags(frozenset(genres), frozenset(moods), frozenset(_id(n) for n in tropes))


def _known(phrase: str, book: Tags) -> bool:
    """Whether a book is known to have what was asked for."""
    return not read_request([phrase], (), NAMES).not_known_of(book)


def _left_out(phrase: str, book: Tags) -> bool:
    """Whether a book is left out because the reader refuses something."""
    return read_request((), [phrase], NAMES).has_what_is_refused(book)


# --- words ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("a funny science fiction book", ("humor", "sciencefiction")),
        ("sci-fi", ("sciencefiction",)),
        ("Cosy Fantasies", ("cozy", "fantasy")),
        ("light-hearted", ("lighthearted",)),
        ("something light", ("lighthearted",)),
        ("a true story", ("nonfiction",)),
        ("non-fiction", ("nonfiction",)),
        ("love stories", ("romance",)),
        ("Comics", ("comic",)),  # a comic BOOK is not what "comic" says
        ("murders", ("murder",)),
        ("Star-Crossed Romance", ("star", "crossed", "romance")),
        ("the plot of a novel", ()),
        ("", ()),
    ],
)
def test_words_are_compared_as_a_reader_means_them(text: str, said: tuple[str, ...]) -> None:
    assert words(text) == said


def test_two_spellings_of_a_name_fold_to_one() -> None:
    assert fold("Small Town Gossip/Community Opposition") == fold("small-town gossip / Community opposition")
    assert fold("Méchant") != fold("Mchant")


# --- what was asked for and refused (which books come back: `test_ideas_requests.py`) ------------------------------------


@pytest.mark.parametrize(
    ("phrase", "book", "known"),
    [
        ("a funny science fiction book", _book("Science Fiction", "Humor"), True),
        ("a funny science fiction book", _book("Science Fiction", moods=("Funny",)), True),  # a mood says it as well
        ("a funny science fiction book", _book("Science Fiction"), False),
        ("science fiction", _book("Science", "Fiction"), False),
        ("a heist in it", _book("Mystery", tropes=(1,)), True),
        ("a locked-room mystery", _book("Mystery", tropes=(2,)), True),
        ("a locked-room mystery", _book(tropes=(2,)), False),
        ("murder mystery", _book(tropes=(4,)), True),  # one story element that holds both words
        ("epic fantasy", _book("Epic Fantasy"), True),
        ("epic fantasy", _book("Epic", "Fantasy"), True),
        ("epic fantasy", _book("Fantasy"), False),
        ("something light", _book(moods=("Lighthearted", "Sad")), True),
        # Nobody noted a mood, or others were noted: either way it is not known, and the book is not left out.
        ("something light", _book("Romance"), False),
        ("something light", _book("Romance", moods=("Sad",)), False),
    ],
)
def test_what_a_book_is_known_to_have(phrase: str, book: Tags, known: bool) -> None:
    assert _known(phrase, book) is known
    assert not read_request([phrase], (), NAMES).contradicts(book)


@pytest.mark.parametrize(
    ("phrase", "book", "left_out"),
    [
        ("romance subplot", _book("Dark Romance"), True),
        ("romance subplot", _book("Fantasyromance"), True),  # as some book spells "Fantasy Romance"
        ("romance subplot", _book("Thriller", tropes=(6,)), True),
        ("romance subplot", _book("Thriller", tropes=(7,)), False),  # a parent's love
        ("war books", _book("War"), True),
        ("war books", _book(tropes=(3,)), True),
        ("war books", _book("Fantasy", tropes=(5,)), False),  # a warrior is no war
        ("murder mysteries", _book("Mystery", "Murder"), True),
        ("murder mysteries", _book(tropes=(4,)), True),
        ("murder mysteries", _book("Mystery"), False),
    ],
)
def test_what_a_name_shows_a_book_to_have(phrase: str, book: Tags, left_out: bool) -> None:
    assert _left_out(phrase, book) is left_out


# --- the kind of book -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("genres", "true"),
    [
        (("History", "War"), True),
        (("Biography & Autobiography",), True),
        (("History", "Thriller"), False),  # a novel set in the past
        (("History", "Science Fiction", "Adventure", "Nonfiction"), True),  # the stray one is the novel's
        (("Science Fiction",), False),
        (("Science", "Philosophy"), True),
        (("Fiction",), False),
        (("Historical", "Romance"), False),
        (("Alternate History",), False),
        (("Young Adult",), None),
        ((), None),
    ],
)
def test_a_true_story_is_told_from_a_novel(genres: tuple[str, ...], true: bool | None) -> None:
    assert true_or_novel(genres) is true


@pytest.mark.parametrize(
    ("kind", "genres", "says"),
    [
        # What the reader of true stories must not be given, and must.
        ("narrative history", ("History",), "same"),
        ("historical biography", ("History",), "same"),
        ("narrative history", ("History", "Fantasy", "Adventure"), "other"),
        ("nature essay collection", ("Fiction",), "other"),
        ("memoir", (), "unknown"),
        ("memoir", ("Humor",), "unknown"),
        ("memoir", ("Young Adult", "Literary"), "unknown"),
        ("historical fiction", ("Historical", "Biography"), "other"),
        ("heist novel", ("Nonfiction",), "other"),
        ("alternate history", ("History",), "other"),
        ("popular science", ("Science",), "same"),
        ("true crime", ("True Crime", "Thriller"), "same"),
        ("time travel romance", ("Travel",), "other"),
        # The last word that names a kind is the kind.
        ("science fiction thriller", ("Science Fiction",), "other"),
        # A second genre counts as well, where the catalog uses its name steadily.
        ("science fiction thriller", ("Thriller",), "broadly"),
        ("science fiction thriller", ("Thriller", "Science Fiction"), "same"),
        ("science fiction comedy", ("Humor",), "broadly"),
        ("psychological thriller", ("Thriller",), "same"),  # three books carry "Psychological"
        ("comic science fiction", ("Science Fiction",), "broadly"),
        ("satirical historical fiction", ("Historical",), "broadly"),
        ("satirical historical fiction", ("Historical", "Humor"), "same"),
        ("cosy fantasy novel", ("Cozy Fantasy", "Fantasy"), "same"),
        ("cosy fantasy novel", ("Fantasy",), "broadly"),
        # Genres that do not tell are no reason to refuse a book.
        ("cosy fantasy novel", ("Fiction",), "unknown"),
        ("cosy fantasy novel", ("Young Adult",), "unknown"),
        ("heist novel", ("Fantasy",), "unknown"),
        ("psychological novel", ("Science Fiction",), "unknown"),  # three books carry it: used at random
        ("literary novel", ("Romance",), "unknown"),  # says how it is written
        ("", ("Romance",), "unknown"),
    ],
)
def test_what_a_books_genres_say_of_an_ideas_kind(kind: str, genres: tuple[str, ...], says: str) -> None:
    assert read_kind(kind, NAMES).of(genres) == says


def test_tags_in_other_scripts_are_not_taken_for_one_another() -> None:
    """They fold to nothing by `genre_key`, all alike."""
    names = Dictionary({"Русская проза": 9, "Фантастика": 9, "科幻小说": 9}, (), {}, books=100)

    assert read_kind("Фантастика", names).of(("Фантастика",)) == "same"
    assert read_kind("Фантастика", names).of(("Русская проза",)) == "other"


def test_a_name_on_more_than_a_fifth_of_all_books_says_little() -> None:
    assert says_little(408, 1186)
    assert not says_little(201, 1186)
    assert not says_little(20, 100)
    assert not says_little(0, 0)


# --- a limit that must hold ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limits", "asked_for", "avoid", "missing"),
    [
        (["romance"], [], ["romance"], []),
        (["no romance", "Love stories"], [], ["Romance"], []),  # the same thing in other words
        (["romance"], [], [], ["romance"]),
        (["romance"], [], ["explicit romance"], ["romance"]),  # the Analyst made less of it
        (["gore", "romance"], [], ["gore"], ["romance"]),
        (["romance"], ["no romance"], [], []),
        (["romance"], ["romance"], [], ["romance"]),  # a wish for it is no refusal
        (["romance"], ["a thriller with no romance"], [], ["romance"]),  # twice does no harm
        (["romance", "no romance", " "], [], [], ["romance"]),
        (["fiction"], [], ["fiction"], []),
        (["horror"], [], ["nothing but horror"], ["horror"]),  # that means a wish
    ],
)
def test_a_limit_the_analyst_dropped_is_found_out(limits, asked_for, avoid, missing) -> None:
    assert refusals_missing(limits, asked_for, avoid, NAMES) == missing


def test_a_book_brings_names_of_its_own() -> None:
    """The dictionary is five minutes old at most, and the book came in a second ago."""
    brought = {"genres": ["Paranormal Romance"], "moods": ["Gory"], "tropes": {"Fake Dating": _id(99)}}

    def refused(*avoid: str, asked_for: tuple[str, ...] = ()) -> bool:
        return own_names_show_what_is_refused(asked_for, avoid, **brought, catalog=NAMES)

    assert (
        refused("romance")
        and refused("anything gory")
        and refused("fake dating")
        and refused(asked_for=("no romance",))
    )
    assert not refused("horror") and not refused() and not refused(asked_for=("romance",))


# --- phrasings that must not be enforced the wrong way round ---------------------------------------------------------


@pytest.mark.parametrize("said", ["nothing but thrillers", "none except thrillers", "no books without a thriller"])
def test_nothing_but_one_thing_among_the_refusals_leaves_out_no_book_that_has_it(said) -> None:
    """Whoever wrote it means that they want it. It is handed on."""
    reading = read_request([], [said], NAMES)

    assert not reading.has_what_is_refused(Tags(frozenset({"Thriller"})))
    assert [(entry.said, entry.names_say) for entry in reading.to_check] == [(said, "nothing")]


@pytest.mark.parametrize(
    "said",
    [
        "thrillers",
        "any thriller",
        "anything gory or a thriller",
        "no thrillers, whatever else",
        "anything but thrillers",
        "any genre but thrillers",
        "any novel but thrillers",  # nor does it refuse novels
        "no thrillers but the rest is fine",
    ],
)
def test_a_refusal_in_other_words_counts(said) -> None:
    reading = read_request([], [said], NAMES)

    assert reading.has_what_is_refused(Tags(frozenset({"Thriller"}))) and reading.true_story is None


def test_anything_but_among_the_wishes_is_still_a_refusal() -> None:
    assert read_request(["anything but thrillers"], [], NAMES).has_what_is_refused(Tags(frozenset({"Thriller"})))


@pytest.mark.parametrize(("said", "standalone"), [("sequels", False), ("series", True), ("trilogies", True)])
def test_no_sequels_does_not_mean_no_first_volumes(said, standalone) -> None:
    reading = read_request([], [said], NAMES)

    assert reading.standalone is standalone
    assert reading.to_check[0].names_say == ("part" if standalone else "nothing")


# --- wishes and refusals that name one thing -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked_for", "refusal", "found"),
    [
        (["a romance"], "no love stories", [{"romance"}]),
        (["a slow romance", "short"], "romance", [{"slow", "romance"}]),  # it is named, with more
        (["romance"], "explicit romance", []),  # a narrower refusal stands beside the wish
        (["no romance"], "romance", []),
        (["like Pride and Prejudice"], "prejudice", []),  # a title, not a wish
        (["horror"], "anything but horror", [{"horror"}]),
        ([], "romance", []),
        # GH #360: each made the refusal "both asked for and refused" in the first look of the Critic's step.
        (["non-war books"], "war", []),
        (["fresh fiction away from military or historical war conflicts"], "military conflict", []),
        (["cozy non-gory murder mystery"], "gory", []),
    ],
)
def test_the_wishes_that_name_what_a_refusal_names(asked_for, refusal, found) -> None:
    assert wishes_naming(refusal, asked_for) == found


@pytest.mark.parametrize(
    ("message", "plain"),
    [
        ("Actually, a romance would be nice now", True),
        ("A love story!", True),
        ("no romance", False),
        ("I'm tired of romance", False),
        ("I don't mind romance", False),
        ("Something tense", False),
        ("No romance. A romance with dragons then?", False),
        ("Not horror, a romance", True),  # what is refused stands in a clause of its own
        ("", False),
    ],
)
def test_only_a_plain_wish_in_the_readers_own_words_counts(message, plain) -> None:
    assert plainly_asks_for(message, "no romance") is plain


# --- whether the reader's latest message asks for a refused thing (GH #409, rule C, ADR-143) ---------------------------

HOLES = [
    # The review of PR #446: each let a refusal go on its first version.
    ("I would like to stay away from war. Something set in post-war Britain.", "war"),
    ("I'd like to steer clear of war, thanks. Post-war Britain.", "war"),
    ("I'd like something set in post-war Britain. War novels, I've had my fill.", "war"),
    ("I'd like to give romance a miss. Something set in Paris, a romantic city.", "romance"),
    ("We'd like to stay clear of romance. Something set in Paris, a romantic city.", "romance"),
    ("I'd like a thriller over a romance. Something set in Paris, a romantic city.", "romance"),
    ("War? No thanks. Something set in post-war Britain.", "war"),
    ("War novels: hard pass. Post-war Britain please.", "war"),
    ("I'm sick of war. Post-war Britain please.", "war"),
    ("I loved War and Peace. Something set in post-war Britain.", "war"),
]
ASKS = [
    ("I'd like a romance", "romance"),
    ("I’d like a romance", "romance"),
    ("I want a war novel this time", "war"),
    ("Actually, give me a romance", "romance"),
    ("We would really like some science fiction now", "science fiction"),
    ("How about a love story", "romance"),
    ("I want war books set in Europe now", "war"),
    ("I want war books or a romance now", "war"),
    ("I want war books or a romance now", "romance"),
    ("I'd like a romance, please", "romance"),
    ("Give me a love story after all!", "romance"),
    ("Looking for a romance", "romance"),
    ("In the mood for a romance", "romance"),
    ("Up for a romance", "romance"),
    ("Recommend me a romance", "romance"),
    ("Recommend a romance", "romance"),
    ("Let's try a romance", "romance"),
    ("Something with romance", "romance"),
    ("More romance", "romance"),
    ("I want war stories", "war"),
]
# The review of PR #446 at 88e58f33: each of these must not ask.
STILL_HOLDS = [
    "I'd like romance gone.",
    "I want romance gone from my reading.",
    "I want barely any romance.",
    "I want little romance.",
    "I want war stories to stop showing up.",
    "I want a romance. Scratch that.",
    "More romance, really? Ugh.",
    "I want romance... just kidding.",
    "My wife thinks I want a romance. She's wrong.",
    "Any more romance and I'll quit",
    "Do I want a romance? Doubt it.",
    "I want romance 👎",
    "Want war? Me? Ha.",
    "I want a war museum guide",
    "something with war paint",
    "I dont want romance. Something set in Paris.",
    "Romance? No thanks. Something set in Paris.",
    "I want post-war fiction",
    "I want some war stories, they make me ill",
    "I'm torn between a fantasy and a romance. Surprise me!",  # M1 of GH #409: a clause after it, and no qualifier
    "How about a love story?",  # a question
    "I want a romance or two. Romance is good.",  # two clauses mention it
]


@pytest.mark.parametrize("message", STILL_HOLDS)
def test_what_the_recheck_found_does_not_ask(message) -> None:
    thing = "war" if "war" in message.lower() else "romance"
    assert reader_asks_for(message, thing) is False


@pytest.mark.parametrize(("message", "refusal"), HOLES)
def test_a_message_that_refuses_or_only_mentions_the_thing_does_not_ask_for_it(message, refusal) -> None:
    assert reader_asks_for(message, refusal) is False


@pytest.mark.parametrize(("message", "refusal"), ASKS)
def test_an_asking_phrase_followed_by_the_thing_asks_for_it(message, refusal) -> None:
    assert reader_asks_for(message, refusal) is True


@pytest.mark.parametrize(
    "message",
    [
        "Something set in Paris, a romantic city.",  # "romantic" is no word for romance here
        "Give me something set in post-war Britain",  # the thing stands after where the asked-for words stop
        "I want something from Warsaw",
        'I want "Romance of the Rose" again',  # quoted
        "I want War and Peace",  # capitalised: a title
        "Something like a romance, set in Paris",  # a comparison
        "Romance? Sure.",  # a bare mention
        "",
    ],
)
def test_the_thing_must_be_a_word_of_its_own_right_after_an_asking_phrase(message) -> None:
    thing = "war" if "war" in message.lower() else "romance"
    assert reader_asks_for(message, thing) is False


def test_an_asking_phrase_reads_only_its_own_clause() -> None:
    """Split at nothing, "something calm. War stories" would be what "give me" asks for."""
    assert reader_asks_for("Give me something calm. War stories ruin my sleep.", "war") is False
    assert reader_asks_for("Give me something calm, war stories maybe", "war") is False
    assert reader_asks_for("Give me war stories, set somewhere calm", "war") is True  # a qualifying clause after it
    assert reader_asks_for("Give me war stories, something calm", "war") is False  # anything else after it holds


def test_a_message_longer_than_the_analyst_reads_asks_for_nothing() -> None:
    """One clause with nothing after the thing but a qualifier: only the length keeps it from asking."""
    assert reader_asks_for("I want a romance set in " + "Paris " * 300, "romance") is True
    assert reader_asks_for("I want a romance set in " + "Paris " * 400, "romance") is False


def test_a_second_clause_that_mentions_the_thing_keeps_it_from_asking() -> None:
    """The second clause begins with a qualifier, so only the rule of one mentioning clause decides."""
    assert reader_asks_for("I want a romance, with dragons in it", "romance") is True
    assert reader_asks_for("I want a romance, with romance in it", "romance") is False


AVOIDING_EXAMPLES = {
    r"stay(?:ing)? away": "Horror, stay away.",
    r"(?:steer|stay|keep)(?:ing)? clear": "Horror? I steer clear.",
    r"clear of": "The shelf is clear of horror.",
    r"away from": "Far away from horror.",
    r"a miss": "I'll give horror a miss.",
    r"pass": "Horror is a hard pass.",
    r"(?:had|have) (?:my|our|enough)": "I've had my horror for the year.",
    r"fill of": "I got my fill of horror.",
    r"sick of": "Sick of horror.",
    r"fed up": "Fed up with horror.",
    r"done with": "Done with horror.",
    r"rather": "A romance rather than horror.",
    r"instead": "A romance instead.",
    r"nope": "Horror? Nope.",
    r"nah": "Horror? Nah.",
    r"over": "A romance over horror.",
    r"dont": "I dont like horror.",
    r"didnt": "I didnt enjoy horror.",
    r"doesnt": "Horror doesnt suit me.",
    r"wont": "I wont read horror.",
    r"wouldnt": "I wouldnt read horror.",
    r"cant": "I cant stand horror.",
    r"isnt": "Horror isnt for me.",
    r"arent": "Horrors arent for me.",
    r"wasnt": "Horror wasnt fun.",
    r"shouldnt": "I shouldnt read horror.",
    r"neednt": "It neednt be horror.",
    r"aint": "Horror aint it.",
    r"gone": "Horror is gone.",
    r"barely": "Barely any horror.",
    r"hardly": "Hardly horror.",
    r"little": "Little horror.",
    r"stop": "Horror can stop.",
    r"scratch": "Scratch horror.",
    r"kidding": "Horror, kidding.",
    r"any ?more": "Any more horror.",
    r"wrong": "Horror is wrong.",
    r"doubt": "Horror, I doubt.",
}


def test_every_avoiding_phrase_has_an_example() -> None:
    assert set(AVOIDING_EXAMPLES) == set(AVOIDING)


@pytest.mark.parametrize(("entry", "example"), AVOIDING_EXAMPLES.items())
def test_each_avoiding_phrase_anywhere_in_the_message_keeps_it_from_asking(entry, example) -> None:
    assert re.search(rf"\b{entry}\b", example.lower())
    assert reader_asks_for("I'd like a romance.", "romance") is True
    assert reader_asks_for(f"I'd like a romance. {example}", "romance") is False


@pytest.mark.parametrize(
    "said",
    [
        "No horror.",
        "Not horror.",
        "Nothing gory.",
        "Without gore.",
        "Skip the gore.",
        "Anything but horror.",
        "Less gore.",
        "Fewer twists.",
        "A break from horror.",
        "Never again horror.",
        "I'm tired of horror.",
        "Enough horror.",
        "Except horror.",
        "Avoid horror.",
        "I'd like to read it.",
        "Non-horror too.",
        "I can't stand gore.",
    ],
)
def test_the_refusing_and_comparing_words_already_known_keep_it_from_asking_too(said) -> None:
    assert reader_asks_for(f"I'd like a romance. {said}", "romance") is False


def test_the_give_up_at_once_still_reads_like_as_a_comparison() -> None:
    """ADR-124's give-up at once is as on main: "I'd like a romance" is not plain to it."""
    assert plainly_asks_for("I'd like a romance", "romance") is False
    assert plainly_asks_for("A romance, please", "romance") is True


def test_plain_refusals_among_the_wishes() -> None:
    wishes = [
        "no romance",
        "short",
        "nothing but romance",
        "no romance, set in space",
        "without gore",
        "a novel without war",
        "non-war books",
        "cozy non-gory murder mystery",
        "non-fiction",
    ]
    assert plain_refusals(wishes, NAMES) == ["no romance", "without gore", "non-war books"]
    assert plain_refusals(wishes, None) == ["no romance", "without gore"]


def test_non_fiction_non_stop_and_a_non_before_a_trait_are_still_wishes() -> None:
    """Review of PR #388: "a non-linear narrative" asks for one. "Non-" refuses only a word that some name says."""
    true_story = read_request(["non-fiction"], (), NAMES)
    thriller = read_request(["a non-stop thriller"], (), NAMES)

    assert true_story.true_story is True and true_story.contradicts(_book("Fantasy"))
    assert _known("a non-stop thriller", _book("Thriller")) and not _known("a non-stop thriller", _book("Fantasy"))
    traits = [read_request([said], (), NAMES) for said in ("a non-linear narrative", "non-human narrator", "non-war")]
    assert [reading.to_check[0].refused for reading in traits] == [False, False, True]
    assert traits[2].has_what_is_refused(_book("War"))
    for reading in (true_story, thriller, *traits[:2]):
        assert [check.refused for check in reading.to_check] == [False]
        assert not reading.has_what_is_refused(_book("Thriller", "Fantasy", "History"))


@pytest.mark.parametrize(
    ("refusals", "kind", "tropes", "refused"),
    [
        (["horror"], "cosmic horror novel", (), True),
        (["heists"], "family saga", ("The Heist / Long Con",), True),
        (["romance"], "family saga", ("The Heist / Long Con",), False),
        (["nonfiction"], "narrative history", (), True),
        (["true stories"], "travel memoir", (), True),
        (["nonfiction"], "heist novel", (), False),
        (["novels"], "cosy mystery", (), True),
        (["novels"], "narrative history", (), False),
        (["explicit romance"], "historical romance", (), False),
        ([], "horror novel", (), False),
    ],
)
def test_an_idea_can_be_what_the_reader_refuses(refusals, kind, tropes, refused) -> None:
    assert idea_is_refused(refusals, kind, tropes, NAMES) is refused


# --- the review table of PR #388 (GH #360) ------------------------------------------------------------------------------

# A catalog with more names, as the review read it: a "non-" before one of them refuses it, before any other word
# it describes a trait, and "away from" refuses only at an entry's head.
MORE_NAMES = Dictionary(
    {**GENRES, "Military Fiction": 20, "Nonfiction": 40, "Horror": 50, "Cozy Mystery": 12, "Biography": 15},
    (*MOODS, "Gory", "Violent", "Hopeful"),
    {
        **TROPES,
        "Non-Human Narrator": _id(101),
        "Non-Binary Protagonist": _id(102),
        "Unreliable Narrator": _id(103),
        "Female Protagonist": _id(104),
        "Running Away From Home": _id(105),
        "Coming Home": _id(106),
        "Nonlinear Timeline": _id(107),
        "Dying Earth": _id(108),
        "City Life": _id(109),
    },
    books=1186,
)

# Each phrase with its reading by NAMES and by MORE_NAMES: refused or a wish, the words each part needs, what a "non-"
# holds beside a wish, a true story or a novel, whether a wish beside a refusal goes unread, whether it is told as
# refusing, and how much of it names can say. The rows after the first review's are the second review's (table2). A row that the PR did
# not change reads as on main; the review's table (scratchpad review-388) holds both.
REVIEW_TABLE = [
    (
        "non-war books",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "fresh fiction away from military or historical war conflicts",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [["military"]], [], None, False, True, "part"),
    ),
    (
        "cozy non-gory murder mystery",
        ("wish", [["murder", "mystery"]], [], None, False, False, "part"),
        ("wish", [["cozy", "murder", "mystery"]], [["gory"]], None, False, True, "all"),
    ),
    (
        "a story about running away from home",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["away", "home", "running"]], [], None, False, False, "all"),
    ),
    (
        "running away from home",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["away", "home", "running"]], [], None, False, False, "all"),
    ),
    (
        "far away from civilization",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a getaway from the city",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a break from heavy reads",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    (
        "a ship far away from earth",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a hero away from home",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a quiet life away from the city",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["city", "life"]], [], None, False, False, "part"),
    ),
    (
        "away from war",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "something away from romance",
        ("refuse", [["romance"]], [], None, False, True, "all"),
        ("refuse", [["romance"]], [], None, False, True, "all"),
    ),
    ("nonfiction", ("wish", [], [], True, False, False, "all"), ("wish", [], [], True, False, False, "all")),
    ("non fiction", ("wish", [], [], True, False, False, "all"), ("wish", [], [], True, False, False, "all")),
    ("non-fiction", ("wish", [], [], True, False, False, "all"), ("wish", [], [], True, False, False, "all")),
    ("Non-Fiction", ("wish", [], [], True, False, False, "all"), ("wish", [], [], True, False, False, "all")),
    (
        "narrative non-fiction",
        ("wish", [], [], True, False, False, "part"),
        ("wish", [], [], True, False, False, "part"),
    ),
    (
        "non-fictional account",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-stop action",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "nonlinear",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["nonlinear"]], [], None, False, False, "all"),
    ),
    ("non-linear", ("wish", [], [], None, False, False, "nothing"), ("wish", [], [], None, False, False, "nothing")),
    (
        "a non-linear narrative",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-linear timeline",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-binary protagonist",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["binary", "non", "protagonist"]], [], None, False, False, "all"),
    ),
    (
        "a non-binary protagonist",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["binary", "non", "protagonist"]], [], None, False, False, "all"),
    ),
    (
        "non-human narrator",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["human", "narrator", "non"]], [], None, False, False, "all"),
    ),
    (
        "a non-human narrator",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["human", "narrator", "non"]], [], None, False, False, "all"),
    ),
    (
        "non-Western setting",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a non-western fantasy",
        ("wish", [["fantasy"]], [], None, False, False, "part"),
        ("wish", [["fantasy"]], [], None, False, False, "part"),
    ),
    (
        "non-violent",
        ("wish", [], [], None, False, False, "nothing"),
        ("refuse", [["violent"]], [], None, False, True, "all"),
    ),
    (
        "nonviolent resistance",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a non-violent story",
        ("wish", [], [], None, False, False, "nothing"),
        ("refuse", [["violent"]], [], None, False, True, "all"),
    ),
    (
        "no-nonsense heroine",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    (
        "non-traditional family",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-magical world",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a non-romantic friendship story",
        ("wish", [], [["romance"]], None, False, True, "part"),
        ("wish", [], [["romance"]], None, False, True, "part"),
    ),
    (
        "non-war",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non-romance",
        ("refuse", [["romance"]], [], None, False, True, "all"),
        ("refuse", [["romance"]], [], None, False, True, "all"),
    ),
    (
        "non-romance books",
        ("refuse", [["romance"]], [], None, False, True, "all"),
        ("refuse", [["romance"]], [], None, False, True, "all"),
    ),
    (
        "non-war fiction",
        ("refuse", [["war"]], [], False, False, True, "all"),
        ("refuse", [["war"]], [], False, False, True, "all"),
    ),
    (
        "non-horror fiction",
        ("wish", [], [], False, False, False, "part"),
        ("refuse", [["horror"]], [], False, False, True, "all"),
    ),
    (
        "non-fantasy novels",
        ("refuse", [["fantasy"]], [], False, False, True, "all"),
        ("refuse", [["fantasy"]], [], False, False, True, "all"),
    ),
    (
        "a non-romance mystery",
        ("wish", [["mystery"]], [["romance"]], None, False, True, "all"),
        ("wish", [["mystery"]], [["romance"]], None, False, True, "all"),
    ),
    (
        "a non-war book with no romance",
        ("refuse", [["romance"], ["war"]], [], None, False, True, "part"),
        ("refuse", [["romance"], ["war"]], [], None, False, True, "part"),
    ),
    (
        "non-war, non-romance",
        ("refuse", [["romance"], ["war"]], [], None, False, True, "all"),
        ("refuse", [["romance"], ["war"]], [], None, False, True, "all"),
    ),
    (
        "non-war and non-romance",
        ("refuse", [["romance"], ["war"]], [], None, False, True, "all"),
        ("refuse", [["romance"], ["war"]], [], None, False, True, "all"),
    ),
    ("non-gory", ("wish", [], [], None, False, False, "nothing"), ("refuse", [["gory"]], [], None, False, True, "all")),
    (
        "something non-gory",
        ("wish", [], [], None, False, False, "nothing"),
        ("refuse", [["gory"]], [], None, False, True, "all"),
    ),
    (
        "non-sci-fi",
        ("refuse", [["sciencefiction"]], [], None, False, True, "all"),
        ("refuse", [["sciencefiction"]], [], None, False, True, "all"),
    ),
    (
        "non-science fiction books",
        ("refuse", [["sciencefiction"]], [], None, False, True, "all"),
        ("refuse", [["sciencefiction"]], [], None, False, True, "all"),
    ),
    (
        "non-YA",
        ("refuse", [["youngadult"]], [], None, False, True, "all"),
        ("refuse", [["youngadult"]], [], None, False, True, "all"),
    ),
    (
        "non-young adult",
        ("refuse", [["youngadult"]], [], None, False, True, "all"),
        ("refuse", [["youngadult"]], [], None, False, True, "all"),
    ),
    (
        "a cozy non-gory murder mystery",
        ("wish", [["murder", "mystery"]], [], None, False, False, "part"),
        ("wish", [["cozy", "murder", "mystery"]], [["gory"]], None, False, True, "all"),
    ),
    (
        "NON-WAR BOOKS",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non‑war books",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non–war books",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non -war books",
        ("wish", [["war"]], [], None, False, False, "part"),
        ("wish", [["war"]], [], None, False, False, "part"),
    ),
    (
        "non war books",
        ("wish", [["war"]], [], None, False, False, "part"),
        ("wish", [["war"]], [], None, False, False, "part"),
    ),
    (
        "fantasy, but non-",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "books that are non-",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "no romance",
        ("refuse", [["romance"]], [], None, False, True, "all"),
        ("refuse", [["romance"]], [], None, False, True, "all"),
    ),
    (
        "without gore",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    (
        "a thriller with no romance",
        ("refuse", [["romance"]], [], None, True, True, "part"),
        ("refuse", [["romance"]], [], None, True, True, "part"),
    ),
    (
        "a break from war",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "anything but horror",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [["horror"]], [], None, False, True, "all"),
    ),
    (
        "nothing but romance",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    (
        "light on gore",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    (
        "free of war",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "less violence",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    ("war", ("wish", [["war"]], [], None, False, False, "all"), ("wish", [["war"]], [], None, False, False, "all")),
    (
        "a war story",
        ("wish", [["war"]], [], None, False, False, "all"),
        ("wish", [["war"]], [], None, False, False, "all"),
    ),
    (
        "a new life away from home",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "different worlds away from earth",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "fresh start away from the city",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "something far away from anything familiar",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "new adventures away from home",
        ("wish", [["adventure"]], [], None, False, False, "part"),
        ("wish", [["adventure"]], [], None, False, False, "part"),
    ),
    (
        "a story set away from earth",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "books set away from home",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["away", "home"]], [], None, False, False, "all"),
    ),
    (
        "something set away from the modern world",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "a new book away from war",
        ("refuse", [["war"]], [], None, False, True, "part"),
        ("refuse", [["war"]], [], None, False, True, "part"),
    ),
    (
        "different away from romance",
        ("refuse", [["romance"]], [], None, False, True, "part"),
        ("refuse", [["romance"]], [], None, False, True, "part"),
    ),
    (
        "anything away from romance",
        ("refuse", [["romance"]], [], None, False, True, "all"),
        ("refuse", [["romance"]], [], None, False, True, "all"),
    ),
    (
        "away from home",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [["home"]], [], None, False, True, "all"),
    ),
    (
        "fresh away from gore",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [], [], None, False, True, "nothing"),
    ),
    (
        "new fiction away from war",
        ("refuse", [["war"]], [], None, False, True, "part"),
        ("refuse", [["war"]], [], None, False, True, "part"),
    ),
    (
        "novels away from war",
        ("refuse", [["war"]], [], None, False, True, "part"),
        ("refuse", [["war"]], [], None, False, True, "part"),
    ),
    (
        "a fresh read away from horror",
        ("refuse", [], [], None, False, True, "nothing"),
        ("refuse", [["horror"]], [], None, False, True, "part"),
    ),
    (
        "stories away from war",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "a different kind of book away from war",
        ("refuse", [["war"]], [], None, False, True, "part"),
        ("refuse", [["war"]], [], None, False, True, "part"),
    ),
    (
        "non-romance fantasy",
        ("wish", [["fantasy"]], [["romance"]], None, False, True, "all"),
        ("wish", [["fantasy"]], [["romance"]], None, False, True, "all"),
    ),
    (
        "a non-romance fantasy",
        ("wish", [["fantasy"]], [["romance"]], None, False, True, "all"),
        ("wish", [["fantasy"]], [["romance"]], None, False, True, "all"),
    ),
    (
        "non-military science fiction",
        ("wish", [["sciencefiction"]], [], None, False, False, "part"),
        ("wish", [["sciencefiction"]], [["military"]], None, False, True, "all"),
    ),
    (
        "non-epic fantasy",
        ("wish", [["fantasy"]], [["epic"]], None, False, True, "all"),
        ("wish", [["fantasy"]], [["epic"]], None, False, True, "all"),
    ),
    (
        "non-dark romance",
        ("wish", [["romance"]], [["dark"]], None, False, True, "all"),
        ("wish", [["romance"]], [["dark"]], None, False, True, "all"),
    ),
    (
        "non-western setting",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-human",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["human", "non"]], [], None, False, False, "all"),
    ),
    (
        "a non-magical world",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-magical realism",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [], [], None, False, False, "nothing"),
    ),
    (
        "non-war-themed fiction",
        ("wish", [], [["war"]], False, False, True, "part"),
        ("wish", [], [["war"]], False, False, True, "part"),
    ),
    (
        "non-war/non-romance",
        ("refuse", [["romance"], ["war"]], [], None, False, True, "all"),
        ("refuse", [["romance"], ["war"]], [], None, False, True, "all"),
    ),
    (
        "non-war; cozy",
        ("wish", [["cozy"]], [["war"]], None, False, True, "all"),
        ("wish", [["cozy"]], [["war"]], None, False, True, "all"),
    ),
    (
        "a cozy, non-war mystery",
        ("wish", [["mystery"]], [["war"]], None, False, True, "part"),
        ("wish", [["cozy", "mystery"]], [["war"]], None, False, True, "all"),
    ),
    (
        "non-war books please",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non-war or romance",
        ("wish", [["romance"]], [["war"]], None, False, True, "all"),
        ("wish", [["romance"]], [["war"]], None, False, True, "all"),
    ),
    (
        "non-war and romance",
        ("wish", [["romance"]], [["war"]], None, False, True, "all"),
        ("wish", [["romance"]], [["war"]], None, False, True, "all"),
    ),
    (
        "non-war novels with romance",
        ("wish", [["romance"]], [["war"]], False, False, True, "all"),
        ("wish", [["romance"]], [["war"]], False, False, True, "all"),
    ),
    (
        "romance, non-war",
        ("wish", [["romance"]], [["war"]], None, False, True, "all"),
        ("wish", [["romance"]], [["war"]], None, False, True, "all"),
    ),
    (
        "Non‐War books",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non‒war books",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    ("nonwar books", ("wish", [], [], None, False, False, "nothing"), ("wish", [], [], None, False, False, "nothing")),
    (
        "non-wars",
        ("refuse", [["war"]], [], None, False, True, "all"),
        ("refuse", [["war"]], [], None, False, True, "all"),
    ),
    (
        "non-young-adult fantasy",
        ("wish", [["fantasy"]], [["youngadult"]], None, False, True, "all"),
        ("wish", [["fantasy"]], [["youngadult"]], None, False, True, "all"),
    ),
    (
        "non-sci-fi fantasy",
        ("wish", [["fantasy"]], [["sciencefiction"]], None, False, True, "all"),
        ("wish", [["fantasy"]], [["sciencefiction"]], None, False, True, "all"),
    ),
    (
        "non-fiction, non-war",
        ("wish", [], [["war"]], True, False, True, "all"),
        ("wish", [], [["war"]], True, False, True, "all"),
    ),
    (
        "non-gory horror",
        ("wish", [], [], None, False, False, "nothing"),
        ("wish", [["horror"]], [["gory"]], None, False, True, "all"),
    ),
    (
        "non-thriller",
        ("refuse", [["thriller"]], [], None, False, True, "all"),
        ("refuse", [["thriller"]], [], None, False, True, "all"),
    ),
    (
        "a non-thriller mystery",
        ("wish", [["mystery"]], [["thriller"]], None, False, True, "all"),
        ("wish", [["mystery"]], [["thriller"]], None, False, True, "all"),
    ),
    (
        "non-psychological thriller",
        ("wish", [["thriller"]], [["psychological"]], None, False, True, "all"),
        ("wish", [["thriller"]], [["psychological"]], None, False, True, "all"),
    ),
    (
        "non-wartime fiction",
        ("wish", [], [], False, False, False, "part"),
        ("wish", [], [], False, False, False, "part"),
    ),
    (
        "non-young adult fantasy",
        ("wish", [["fantasy"]], [["youngadult"]], None, False, True, "all"),
        ("wish", [["fantasy"]], [["youngadult"]], None, False, True, "all"),
    ),
    (
        "a non-war mystery",
        ("wish", [["mystery"]], [["war"]], None, False, True, "all"),
        ("wish", [["mystery"]], [["war"]], None, False, True, "all"),
    ),
    (
        "non war books please",
        ("wish", [["war"]], [], None, False, False, "part"),
        ("wish", [["war"]], [], None, False, False, "part"),
    ),
]


def _reading(phrase: str, names: Dictionary) -> tuple:
    reading = read_request([phrase], (), names)
    entry = reading.entries[0]
    needs = sorted(sorted(said.needed) for said in entry.any_of)
    held = sorted(sorted(said.needed) for said in entry.held)
    kind = "refuse" if entry.refused else "wish"
    check = reading.to_check[0]
    return (kind, needs, held, reading.true_story, entry.unread, check.refused, check.names_say)


@pytest.mark.parametrize(("phrase", "by_names", "by_more_names"), REVIEW_TABLE, ids=[row[0] for row in REVIEW_TABLE])
def test_every_phrase_of_the_review_table_reads_as_it_should(phrase, by_names, by_more_names) -> None:
    assert _reading(phrase, NAMES) == by_names
    assert _reading(phrase, MORE_NAMES) == by_more_names


@pytest.mark.parametrize(
    ("phrase", "book", "left_out", "known"),
    [
        # Main left these books in, and the first version of the PR left them out.
        ("running away from home", _book("Adventure", tropes=(105,)), False, True),
        ("a quiet life away from the city", _book("Fiction", tropes=(109,)), False, True),
        # "Non-war fiction" held nothing in the first version of the PR.
        ("non-war fiction", _book("War", "Fiction"), True, True),
        ("non-war books", _book("War", "Fiction"), True, True),
        # A trait is no wish for whatever name holds one of its words.
        ("non-binary protagonist", _book("Fantasy", tropes=(104,)), False, False),
        ("a non-human narrator", _book("Thriller", tropes=(103,)), False, False),
        ("a non-human narrator", _book("Thriller", tropes=(101,)), False, True),
    ],
)
def test_what_the_review_table_leaves_out_and_knows(phrase: str, book: Tags, left_out: bool, known: bool) -> None:
    reading = read_request([phrase], (), MORE_NAMES)

    assert reading.has_what_is_refused(book) is left_out
    assert (not reading.not_known_of(book)) is known


def test_a_non_before_a_name_is_a_refusal_only_with_the_names() -> None:
    assert plain_refusals(["non-war books"], NAMES) == ["non-war books"]
    assert plain_refusals(["non-war books"], None) == []
    assert plain_refusals(["non-human narrator", "non-linear"], MORE_NAMES) == []
    assert refusals_missing(["war"], ["non-war books"], [], NAMES) == []
    # Read as the names read it, "war" and not {war, fiction}: put back, it was counted so and listed twice (GH #407).
    assert refusals_missing(["war"], ["non-war fiction"], [], NAMES) == []
    assert refusals_missing(["war"], ["non-war books"], [], None) == ["war"]


def test_a_non_refusal_that_the_turn_holds_to_holds_in_the_next_search() -> None:
    """The turn keeps the plain refusals among the wishes and hands them to the next search as refusals."""
    reading = read_request([], ["non-war books"], NAMES)

    assert reading.has_what_is_refused(_book("War")) and not reading.has_what_is_refused(_book("Fantasy"))
    assert idea_is_refused(["non-war books"], "war novel", (), NAMES)
    assert not idea_is_refused(["non-war books"], "heist novel", (), NAMES)


def test_a_non_refusal_holds_against_an_ideas_or_a_new_books_own_names() -> None:
    """Review of PR #388 (Codex): the idea's own "historical war novel" is no whole name of war."""
    assert idea_is_refused(["non-war books"], "historical war novel", (), NAMES)
    assert idea_is_refused(["war"], "historical war novel", (), NAMES)
    assert not idea_is_refused(["non-human narrator"], "historical war novel", (), NAMES)
    own = {"genres": ["Historical War Novel"], "moods": [], "tropes": {}}
    assert own_names_show_what_is_refused(["non-war books"], [], **own, catalog=NAMES)
    assert not own_names_show_what_is_refused(["non-war books"], [], **own, catalog=Dictionary({}, (), {}))


# --- the second review of PR #388 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phrase", "refused_book", "wished_book"),
    [
        ("non-romance fantasy", _book("Romance"), _book("Fantasy")),
        ("non-epic fantasy", _book("Epic"), _book("Fantasy")),
        ("non-dark romance", _book(moods=("Dark",)), _book("Romance")),
        ("non-psychological thriller", _book("Psychological"), _book("Thriller")),
        ("non-young-adult fantasy", _book("Young Adult"), _book("Fantasy")),
    ],
)
def test_non_refuses_the_one_word_after_it_and_the_rest_is_a_wish(phrase, refused_book, wished_book) -> None:
    """The first version took the longest name it could: "non-romance fantasy" refused only "Fantasy Romance"."""
    reading = read_request([phrase], (), MORE_NAMES)

    assert reading.has_what_is_refused(refused_book) and not reading.has_what_is_refused(wished_book)
    assert reading.not_known_of(wished_book) == () and reading.not_known_of(_book("Mystery")) == (phrase,)
    assert reading.to_check[0].refused


@pytest.mark.parametrize(
    "phrase", ["books set away from home", "a story set away from earth", "something set away from the modern world"]
)
def test_away_from_after_set_is_a_wish(phrase) -> None:
    reading = read_request([phrase], (), MORE_NAMES)

    assert not reading.to_check[0].refused and not reading.has_what_is_refused(_book("Fantasy", tropes=(106,)))


def test_a_non_refuses_a_new_books_own_name_the_catalog_lacks() -> None:
    own = {"genres": ["Wartime Fiction"], "moods": [], "tropes": {}}

    assert own_names_show_what_is_refused(["non-wartime fiction"], [], **own, catalog=NAMES)
    assert not own_names_show_what_is_refused(["non-human narrator"], [], **own, catalog=NAMES)


def test_every_rule_that_reads_non_asks_for_the_names() -> None:
    """Second review of PR #388: a default of no names let a caller forget them and pass every test."""
    import inspect

    from agentic_librarian.ideas import scouts

    for function, name in (
        (plain_refusals, "dictionary"),
        (refusals_missing, "dictionary"),
        (scouts.words_for, "dictionary"),
        (own_names_show_what_is_refused, "catalog"),
    ):
        assert inspect.signature(function).parameters[name].default is inspect.Parameter.empty, function.__name__


def test_a_story_element_held_beside_a_wish_is_among_those_the_search_reads() -> None:
    """Review of PR #388 (Codex): the search loads only the story elements of `Reading.tropes()`, so one held beside a
    wish ("a non-heist mystery") was never loaded and its books came through."""
    reading = read_request(["a non-heist mystery"], (), NAMES)

    assert _id(1) in reading.tropes() and reading.has_what_is_refused(_book("Mystery", tropes=(1,)))


# --- the third review of PR #388: the guard counts only a name that holds the whole refusal -------------------------------

GUARD_NAMES = Dictionary({**GENRES, "Military Science Fiction": 4}, MOODS, TROPES, books=1186)


@pytest.mark.parametrize(
    ("wish", "avoid", "known", "not_known", "refused_book"),
    [
        ("a romance", "dark romance", _book("Romance"), _book("Fantasy"), _book("Dark Romance")),
        ("a fantasy", "epic fantasy", _book("Fantasy"), _book("Thriller"), _book("Epic Fantasy")),
        ("science fiction", "military science fiction", _book("Science Fiction"), _book("Fantasy"), None),
        ("a humorous fantasy", "fantasy romance", _book("Humor", "Fantasy"), _book("Humor"), _book("Fantasy Romance")),
        ("a dark fantasy", "dark romance", _book("Fantasy", moods=("Dark",)), _book("Fantasy"), _book("Dark Romance")),
    ],
)
def test_a_part_of_a_refused_phrase_is_still_what_a_wish_asks_for(wish, avoid, known, not_known, refused_book) -> None:
    """Third review of PR #388: with "dark romance" refused, the guard took "Romance" and "Dark" out of every wish, and
    "a romance" asked nothing of a book. A book is left out only for the whole refused phrase; the guard reads it so."""
    reading = read_request([wish], [avoid], GUARD_NAMES)

    assert reading.not_known_of(known) == () and not reading.has_what_is_refused(known)
    assert reading.not_known_of(not_known) == (wish,)
    assert reading.to_check[0] == ToCheck(wish, False, "all")
    if refused_book is not None:
        assert reading.has_what_is_refused(refused_book)
    else:
        assert reading.has_what_is_refused(_book("Military Science Fiction"))


@pytest.mark.parametrize("misread", ["war books", "non war books"])
def test_a_one_word_refusal_still_empties_the_wish_that_needs_only_it(misread) -> None:
    reading = read_request([misread], ["war"], NAMES)

    assert reading.not_known_of(_book("Fantasy")) == () and reading.has_what_is_refused(_book("War"))


def test_a_wish_the_guard_empties_says_our_tags_tell_nothing_of_it() -> None:
    """Left at "all", the Critic's step took the emptied wish as shown by our tags and overruled a right "not_asked"."""
    reading = read_request(["war books"], ["war"], NAMES)

    assert reading.to_check == (ToCheck("war books", False, "nothing"), ToCheck("war", True, "all"))


def test_a_name_held_beside_one_wish_is_taken_out_of_another() -> None:
    """The third review's mutation M9 (the guard ignores held names) survived every test."""
    reading = read_request(["a non-romance fantasy", "a romance or a mystery"], (), NAMES)

    assert reading.not_known_of(_book("Fantasy", "Mystery")) == ()
    assert reading.not_known_of(_book("Fantasy", "Romance")) == ("a romance or a mystery",)
    assert reading.has_what_is_refused(_book("Fantasy", "Romance"))
    assert reading.to_check[1] == ToCheck("a romance or a mystery", False, "all")


# --- "avoiding" and its neighbours (GH #416) ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said", ["avoid fantasy", "avoiding fantasy", "avoids fantasy", "science fiction, avoiding fantasy"]
)
def test_every_form_of_avoid_refuses_what_follows_it(said) -> None:
    """ "Avoiding fantasy" among the wishes was read as a wish FOR fantasy (the comparison critic-1, GH #416)."""
    reading = read_request([said], (), NAMES)

    assert reading.has_what_is_refused(_book("Fantasy")) and reading.to_check[0].refused
    assert refused_thing(said.rpartition(", ")[2]) == frozenset({"fantasy"})


@pytest.mark.parametrize(
    "said", ["an unavoidable war", "the avoidance of war", "a war nobody could have avoided", "avoidable war"]
)
def test_a_word_that_only_begins_or_ends_like_avoid_refuses_nothing(said) -> None:
    reading = read_request([said], (), NAMES)

    assert [check.refused for check in reading.to_check] == [False]
    assert not reading.has_what_is_refused(_book("War"))


# --- an avoid entry that is the request itself (GH #416) ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "asked_for", "said", "dropped"),
    [
        # The comparison critic-1: "a few more options" after "I'm in a science fiction mood", and science fiction in avoid.
        (
            "science fiction",
            ["science fiction"],
            ["Nice. Can I see a few more options?", "More science fiction."],
            True,
        ),
        ("sci-fi", ["science fiction books"], ["Can I see more?"], True),
        ("romance", [], ["A romance, please"], True),  # it is the whole message
        # Not the request itself. Narrower than the wish: "contains" would drop it, and #388 keeps it.
        ("hard science fiction", [], ["science fiction please"], False),
        ("dark romance", [], ["A romance"], False),
        ("dark romance", ["romance"], ["A romance"], False),
        ("dark romance", ["romance"], ["A romance, but no dark romance"], False),
        ("romance", ["romance"], ["I said no romance, but a romance is fine now"], False),  # refused in a clause
        ("romance", ["no romance"], ["Something tense"], False),  # the wish itself refuses
        ("romance", ["like Pride and Prejudice"], ["Something else"], False),
        ("romance", ["a slow romance"], ["Something slow"], False),  # the wish says more
        ("gore", ["horror"], ["Horror, please"], False),
        ("romance", [], ["", "   "], False),  # nothing was said
        ("romance", ["like Romance"], ["Something else"], False),  # a wish that compares is none
        ("romance", ["romance"], ["Something without gore"], False),  # a refusing word, and the thing unnamed
        # The last recheck of PR #422: a word `_SAME` makes one with the wish is still another thing. No Analyst error.
        ("satire", ["funny"], ["Something funny, no satire"], False),
        ("satire", ["funny"], ["Something funny, but not satire"], False),
        ("romance novels", ["love story"], ["A love story, no romance novels"], False),
        ("comics", ["funny"], ["Something funny, no comics"], False),
        ("satire", ["funny"], ["Something funny"], False),  # no wish for satire, whatever the words mean
    ],
)
def test_an_avoid_entry_that_is_the_request_itself(entry, asked_for, said, dropped) -> None:
    assert names_the_request(entry, asked_for, said) is dropped


# The recheck of PR #422: a refusing word anywhere before the thing's first mention keeps the refusal. Kept is main's
# behaviour (held, and the Librarian asked); a real refusal dropped is the harm.
KEPT = [
    ("war", "Avoid:\nromance\ngore\nwar"),
    ("war", "Avoid:\r\nwar"),
    ("war", "Avoid: \nwar"),
    ("war", "Avoid:\n\nwar"),
    ("romance", "Please avoid:\nromance"),  # the Codex review of PR #422
    ("romance", "Avoid: romance, gore, war"),
    ("gore", "Avoid: romance, gore, war"),
    ("war", "Avoid: romance, gore, war"),
    ("romance", "No romance.\nA romance with dragons?"),
    ("romance", "I said no romance, but a romance is fine now"),
    ("dark romance", "A romance, but no dark romance"),
    # Residuals: a refusal of ANOTHER thing before the wish keeps the wrong refusal (critic-1's own step 2).
    ("science fiction", "Less fantasy please, I'm in a science fiction mood."),
    ("science fiction", "Not sure what I want, maybe science fiction"),
]
DROPPED = [
    ("science fiction", "More science fiction, less fantasy"),  # the thing before the refusing word
    ("romance", "A romance, please"),
    ("science fiction", "I'd like some science fiction"),  # "like" compares, and refuses nothing
    ("fantasy", "Fantasy. Not romance."),
    ("science fiction", "Nice. Can I see a few more options?"),  # critic-1, step 3, beside a wish for it
    ("romance", "A romance, no wait, no romance"),  # residual: a refusal after its thing
]


@pytest.mark.parametrize(("entry", "message"), KEPT)
def test_a_refusing_word_before_the_things_first_mention_keeps_the_refusal(entry, message) -> None:
    assert names_the_request(entry, [entry], [message, "Their next book."]) is False


@pytest.mark.parametrize(("entry", "message"), DROPPED)
def test_a_refusal_the_request_does_not_hold_back_is_dropped(entry, message) -> None:
    assert names_the_request(entry, [entry], [message, "Their next book."]) is True


def test_a_text_longer_than_the_analyst_reads_keeps_the_refusal() -> None:
    """A refusing word may stand past what is read: kept, as on main."""
    from agentic_librarian.ideas.analyst import MAX_MESSAGE_CHARS
    from agentic_librarian.ideas.phrases import MAX_REQUEST_CHARS

    assert MAX_REQUEST_CHARS == MAX_MESSAGE_CHARS
    long = "science fiction " + "and more " * (MAX_REQUEST_CHARS // 9 + 1)
    assert names_the_request("science fiction", ["science fiction"], [long]) is False
    assert names_the_request("science fiction", ["science fiction"], [long[:MAX_REQUEST_CHARS]]) is True


@pytest.mark.parametrize("message", ["not a " * 4000, "a quiet science fiction book " * 900])
def test_a_long_message_is_read_in_linear_time(message) -> None:
    """The chat message has no cap of its own: the recheck timed 47 s for "not a " * 4000 with a rule per match."""
    started = time.perf_counter()
    for entry in ("science fiction", "romance", "war"):
        names_the_request(entry, [entry], [message, message[:1999]])
    assert (time.perf_counter() - started) / 3 < 0.5
