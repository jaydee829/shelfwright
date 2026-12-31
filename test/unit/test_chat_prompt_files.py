"""The chat agents' prompts as versioned files (GH #14, ADR-096).

The move is a relocation: the golden digests below prove that every prompt the web chat and
the one-shot pipeline send is byte-identical to what the Python strings built, and that the
Claude backend's Librarian says the same words as before.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import subprocess
import sys
from importlib import resources
from pathlib import Path
from uuid import UUID

import pytest

from agentic_librarian.agents import prompts
from agentic_librarian.agents.genre_list import SEED_GENRES
from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.prompt_store import PromptFileError, PromptStore

REPO = Path(__file__).resolve().parents[2]
CHAT_PACKAGE = "agentic_librarian.agents"
CHAT_DIR = REPO / "src" / "agentic_librarian" / "agents" / "prompt_files"
_UNFILLED = re.compile(r"\{[a-z][a-z0-9_]*\}")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _words(text: str) -> str:
    return " ".join(text.split())


# --- the identity proof -------------------------------------------------------------------------------

# sha256 of each prompt exactly as the code built it, taken from main at commit 183e103 before the
# move (the four specialists' constants in agents/prompts.py and services.ADK_LIBRARIAN_INSTRUCTION).
# The Claude backend's LIBRARIAN_INSTRUCTION is pinned by the sha256 of its whitespace-normalised
# text (" ".join(text.split())): its words are unchanged, its whitespace now follows the file.
# Rendered at version 1 so the proof keeps holding once a prompt moves on (history/ keeps v1).
GOLDEN_SHA256 = {
    "analyst": "95a5dc40bcd8105b6a486a277e4fe0de7967105d366b385bbcd41284a74b0223",
    "explorer": "75aebcf4fe4cf02390f9b9781cd0179087df93eee8c86ddbfe2716d4a8afbbb9",
    "critic": "f65145a42f06c2e6a3079f784f379d5c8018021d199c483c09d658477e9fbed6",
    "critic_verdict": "91d77105f18a8825ac9d3ad44e63305e27cb5db3725140fa03ee709924afec29",
    "librarian_adk": "b51c9a152889a4d5561fdf1469d52f6ae645e89e18e33735075f8b3230658ef0",
}
GOLDEN_CLAUDE_LIBRARIAN_WORDS_SHA256 = "8e0c42eb149b1f799f929e8f51f99c7b1253c8c1d95af537a281259cb0c4c00d"


@pytest.mark.parametrize("name", ["analyst", "explorer", "critic", "critic_verdict"])
def test_each_specialist_prompt_renders_byte_identical_to_main(name):
    assert _sha(prompts.render_chat_prompt(name, version=1)) == GOLDEN_SHA256[name]


def test_the_web_chat_librarian_renders_byte_identical_to_main():
    assert _sha(prompts.render_librarian("adk", version=1)) == GOLDEN_SHA256["librarian_adk"]


def test_the_claude_librarian_says_the_same_words_as_main():
    assert _sha(_words(prompts.render_librarian("claude", version=1))) == GOLDEN_CLAUDE_LIBRARIAN_WORDS_SHA256


def test_the_public_names_are_the_current_renderings():
    """Every import site (services, the Claude backend, the one-shot pipeline) reads these."""
    from agentic_librarian.agents import services

    assert prompts.render_chat_prompt("analyst") == prompts.ANALYST_INSTRUCTION
    assert prompts.render_chat_prompt("analyst_profile") == prompts.ANALYST_PROFILE_INSTRUCTION
    assert prompts.analyst_instruction(reader_profile=True) == prompts.ANALYST_PROFILE_INSTRUCTION
    assert prompts.analyst_instruction(reader_profile=False) == prompts.ANALYST_INSTRUCTION
    assert prompts.render_chat_prompt("analyst_profile_genres") == prompts.ANALYST_PROFILE_GENRES_INSTRUCTION
    assert (
        prompts.analyst_instruction(reader_profile=True, genre_tags=SEED_GENRES)
        == prompts.ANALYST_PROFILE_GENRES_INSTRUCTION
    )
    assert prompts.render_chat_prompt("critic_genres") == prompts.CRITIC_GENRES_INSTRUCTION
    assert prompts.render_librarian("adk", genre_search=True) == prompts.ADK_LIBRARIAN_GENRES_INSTRUCTION
    assert prompts.render_chat_prompt("explorer") == prompts.EXPLORER_INSTRUCTION
    assert prompts.render_chat_prompt("critic") == prompts.CRITIC_INSTRUCTION
    assert prompts.render_chat_prompt("critic_verdict") == prompts.CRITIC_VERDICT_INSTRUCTION
    assert prompts.render_librarian("claude") == prompts.LIBRARIAN_INSTRUCTION
    assert prompts.render_librarian("adk") == services.ADK_LIBRARIAN_INSTRUCTION
    assert prompts.render_librarian("adk", ideas=True) == prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
    # Genre search has no effect then, so it cannot choose the text either.
    assert prompts.render_librarian("adk", ideas=True, genre_search=True) == prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
    with_critic = prompts.render_librarian("adk", ideas=True, cycle_critic=True)
    assert with_critic == prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION
    assert prompts.render_librarian("adk", cycle_critic=True) == prompts.ADK_LIBRARIAN_INSTRUCTION


def test_librarian_version_2_differs_from_version_1_only_in_the_because_title_rule():
    """2026-12-16: a saved book may be a pick's reason. Version 1 stays byte-identical to main's
    (the golden tests above render it from history/); nothing else in the prompt moved."""
    old = _words(prompts.render_librarian("adk", version=1))
    new = _words(prompts.render_librarian("adk", version=2))
    assert new == old.replace(
        "only a book from the reader's history, by its exact title.",
        "only a book from the reader's history or their To Read list, by its exact title.",
    )
    assert new != old


def test_librarian_version_3_differs_from_version_2_only_in_the_already_read_and_reader_asked_rules():
    """2026-12-16: present_recommendations refuses a book finished less than 2 years ago, and
    reader_asked is not set by naming a series, an author or a genre."""
    old = _words(prompts.render_librarian("adk", version=2))
    new = _words(prompts.render_librarian("adk", version=3))
    assert new == old.replace(
        "they marked it Not for me.",
        'they marked it Not for me; "already_read" means they finished it less than 2 years ago.',
    ).replace(
        'mentioned"). Never set it to get around a refusal.',
        'mentioned"). Naming a series, an author or a genre is not naming the book, and asking what to read next'
        " in a series never asks for a volume the reader has already read. Never set it to get around a refusal.",
    )
    assert new != old


def test_librarian_version_4_differs_from_version_3_only_in_the_recent_read_title_rule():
    """GH #282: for a book the reader finished recently, present_recommendations lifts
    already_read only when the reader wrote its title, so "described" no longer counts there."""
    old = _words(prompts.render_librarian("adk", version=3))
    new = _words(prompts.render_librarian("adk", version=4))
    assert new == old.replace(
        'mentioned"). Naming a series,',
        'mentioned"). For a book the reader finished recently, only its title, written by the reader, counts.'
        " Naming a series,",
    )
    assert new != old


# GH #429 (ADR-142): inside a chat turn, add_book_to_history with no format no longer logs an ebook. Each Librarian's next
# version changes that one clause and nothing else.
FORMAT_CLAUSE_BEFORE = "hardcover; defaults to ebook, and any other value is refused)"
FORMAT_CLAUSE_AFTER = (
    "hardcover; with none, the read takes the format on their To Read entry or is logged without one, and any other"
    " value is refused)"
)


@pytest.mark.parametrize(
    ("name", "version"),
    [("librarian", 5), ("librarian_genres", 2), ("librarian_ideas", 3), ("librarian_ideas_critic", 4)],
)
def test_each_librarians_new_version_differs_only_in_the_format_clause(name, version):
    store = PromptStore(CHAT_PACKAGE)
    old, new = (_words(store.load(name, v).body) for v in (version - 1, version))
    assert old.count(FORMAT_CLAUSE_BEFORE) == 1
    assert new == old.replace(FORMAT_CLAUSE_BEFORE, FORMAT_CLAUSE_AFTER) != old
    assert store.load(name).version == version
    assert prompts.chat_prompt_versions(trope_names=[])[name].version == version


# --- the Analyst's second file (GH #258) ---------------------------------------------------------------

ANALYST_TOOL_LINE = "Use the 'get_user_trope_preferences' tool to understand the user's historical taste."
# Appendix B of the design (docs/superpowers/specs/2026-12-23-ratings-and-profile-in-picks-design.md),
# the text the owner approved on 2026-12-24, word for word except three points changed after
# review on PR #316:
# - The appendix had "build targets from entries near the top with more liked than rated_low":
#   for a reader who rates nothing, or rates everything the same, every entry has
#   liked = rated_low = 0, so that wording left them no trope to build from.
# - It ruled out every entry "with more rated_low than liked". One 1-star book among thirty
#   unrated ones gives liked 0, rated_low 1: the rule cut a trope whose score had kept 98%,
#   which the design's anti-goals forbid. The rule is now proportional.
# - Its "reads_only" point said the reader had rated too few books to show dislikes, which
#   contradicted the rule above for the entries that do have ratings.
# Version 2 (GH #344): code decides what is a dislike and marks the entry, so the text reads the
# mark. By the counts alone a reader's main kind of book could be held against them.
ANALYST_PROFILE_TOOL_TEXT = """
Call 'get_reader_profile' once to see this reader's taste. It is built from the books they
have read and how they rated them.
- The reader's request comes first. When they say what they want, take your targets from
  the request. Use the profile only to fill in what the request leaves open.
- tropes is one list, strongest evidence of liking first. Each entry gives three counts:
  books (how many of the reader's books carry it), liked (how many of those they rated
  above their usual) and rated_low (how many they rated below it). The tags in the style
  section are ordered and counted the same way.
- When the request is open ("what next?"), build targets from entries near the top and
  from the style section, preferring entries with more liked than rated_low. An entry
  with liked and rated_low both 0 is unrated, not disliked: it still says what the
  reader reads. Choose a few that belong together; do not list them all.
- An entry marked "disliked": true is something the reader read but did not enjoy. Do not
  choose such an entry as a target. An unmarked entry with more rated_low than liked is
  mixed or thin evidence: it is not ruled out, but prefer others. Do NOT add a marked or
  low-rated entry to session_constraints: only things the reader says they want to avoid
  in this conversation go there.
- An entry with books = 1 rests on a single book: weak evidence.
- genres says what the reader reads most, not what they liked.
- When basis is "reads_only", the reader has rated few books: most entries have no
  ratings, and for them the order means "reads often".
- When basis is "thin", the reader has few books and the profile is weak evidence. Lean
  on the request.
"""


def test_the_profile_analyst_prompt_is_the_analyst_prompt_with_only_its_tool_line_replaced():
    """Change `analyst.md` and this fails until `analyst_profile.md` follows: the two are one
    text apart from the lines about the tool."""
    analyst = _words(prompts.ANALYST_INSTRUCTION)
    assert analyst.count(ANALYST_TOOL_LINE) == 1
    assert _words(prompts.ANALYST_PROFILE_INSTRUCTION) == analyst.replace(
        ANALYST_TOOL_LINE, _words(ANALYST_PROFILE_TOOL_TEXT)
    )
    store = PromptStore(CHAT_PACKAGE)
    assert store.load("analyst_profile").version == 2
    # Same layout as analyst.md: every line of the new text sits at the prompt's indent.
    added = set(prompts.ANALYST_PROFILE_INSTRUCTION.splitlines()) - set(prompts.ANALYST_INSTRUCTION.splitlines())
    assert len(added) == len(ANALYST_PROFILE_TOOL_TEXT.strip().splitlines())
    assert all(line.startswith(" " * 12) and not line.startswith(" " * 15) for line in added)


def test_the_profile_analyst_prompt_names_the_tool_and_every_field_it_explains():
    text = prompts.ANALYST_PROFILE_INSTRUCTION
    assert "'get_reader_profile'" in text and "get_user_trope_preferences" not in text
    for field in ("tropes", "books", "liked", "rated_low", "genres", "basis", '"reads_only"', '"thin"', "style"):
        assert field in text, field
    # Steer, never hide (the owner's decision 2): a disliked or low-rated entry is never an exclusion.
    assert "Do NOT add a marked or low-rated entry to session_constraints" in _words(text)
    # The reader's request wins over the profile.
    assert "The reader's request comes first." in text


def test_the_profile_analyst_prompt_leaves_an_unrated_readers_tropes_usable():
    """Most readers rate little or nothing, and for them every entry has liked = rated_low = 0.
    The only entries the prompt rules out are the marked ones; "more liked than rated_low" is a
    preference, never the condition for using an entry."""
    words = _words(prompts.ANALYST_PROFILE_INSTRUCTION)
    assert "An entry with liked and rated_low both 0 is unrated, not disliked" in words
    assert "preferring entries with more liked than rated_low" in words
    assert "entries near the top with more liked than rated_low" not in words


_DISLIKE_IN_WORDS = (
    "- An entry is something the reader read but did not enjoy only when rated_low is more than liked AND"
    " rated_low is about half of its books or more. Do not choose such an entry as a target. One or two low"
    " ratings on an entry with many books are not a dislike. Do NOT add a low-rated entry to"
    " session_constraints: only things"
)
_DISLIKE_AS_MARKED = (
    '- An entry marked "disliked": true is something the reader read but did not enjoy. Do not choose such an'
    " entry as a target. An unmarked entry with more rated_low than liked is mixed or thin evidence: it is not"
    " ruled out, but prefer others. Do NOT add a marked or low-rated entry to session_constraints: only things"
)


@pytest.mark.parametrize("name", ["analyst_profile", "analyst_profile_genres"])
def test_profile_analyst_version_2_differs_from_version_1_only_in_reading_the_mark(name):
    """GH #344: the prompt no longer asks the model to work out a dislike from the counts, which
    held a reader's main kind of book against them. Code does it (`ranking.is_disliked`)."""
    old, new = (_words(prompts.render_chat_prompt(name, version=version)) for version in (1, 2))
    assert old.count(_DISLIKE_IN_WORDS) == 1
    assert new == old.replace(_DISLIKE_IN_WORDS, _DISLIKE_AS_MARKED)
    assert prompts.chat_prompt_versions()[name].version == 2


def test_the_profile_analyst_prompt_rules_out_marked_entries_and_no_others():
    """One low rating must not sink a trope the reader has read many times (a design anti-goal),
    and the "reads_only" point must not contradict the rule. Nor may the text say that an unmarked
    entry was enjoyed: a new reader's seven 1-star books of a kind are not marked, for want of evidence."""
    words = _words(prompts.ANALYST_PROFILE_INSTRUCTION)
    assert words.count("Do not choose") == 1
    assert "about half" not in words
    assert "too few books to show likes and dislikes" not in words
    assert (
        'When basis is "reads_only", the reader has rated few books: most entries have no ratings,'
        ' and for them the order means "reads often".'
    ) in words


# --- the three files of genre search (GH #334) ----------------------------------------------------------
#
# Appendix A of docs/superpowers/specs/2026-12-26-genres-in-candidate-search-design.md, as
# (what the original says, what the copy says). Each copy is its original with exactly these
# changes: edit one file of a pair and its test fails until the other follows.

ANALYST_GENRES_CHANGES = [
    (
        "- genres says what the reader reads most, not what they liked.",
        "- genres is counted like tropes. A genre the reader reads often can stand high although they rated it"
        " low, so go by the counts: more liked than rated_low is a kind they enjoy.",
    ),
    (
        "Respond with the structured fields tropes, styles, session_constraints.",
        "Respond with the structured fields tropes, styles, genres, session_constraints.",
    ),
]
ANALYST_GENRES_ADDED = """
GENRES: in genres, name the kinds of book to look for, at most three, as exact tags from the
list below. When the request names a kind ("a history book"), use that; if it is not on the
list, write it in the user's words. When the request leaves the kind open, choose from the
profile's genres with more liked than rated_low. If neither points to a kind, leave genres
empty. Genres move matching books up and exclude nothing: never put a kind to avoid there.
Genre tags:
"""
LIBRARIAN_GENRES_CHANGES = [
    ("structured trope/style targets", "structured trope/style/genre targets"),
    (
        "read-status-tagged, novelty-balanced candidates plus a has_unread flag.",
        "read-status-tagged, novelty-balanced candidates plus a has_unread flag. Pass the {analyst}'s genres as"
        " target_genres, and any kind of book the user names. They move matching books up and exclude nothing.",
    ),
    (
        "Give the {critic} the session constraints too",
        "Give the {critic} the target genres and the session constraints too",
    ),
]
CRITIC_GENRES_CHANGES = [
    (
        "with the target tropes and styles to get",
        "with the target tropes, styles and genres (target_genres, also on 'search_internal_database') to get",
    ),
    (
        "You may also use 'search_internal_database' for extra nuance.",
        "You may also use 'search_internal_database' for extra nuance. in_wanted_genres marks a book of a kind the"
        " reader wants; a book without it is not disqualified.",
    ),
]


@pytest.mark.parametrize(
    ("copy", "version", "original", "changes", "added"),
    [
        (
            "analyst_profile_genres",
            2,
            "analyst_profile",
            ANALYST_GENRES_CHANGES,
            ANALYST_GENRES_ADDED + "{genre_tags}",
        ),
        ("librarian_genres", 2, "librarian", LIBRARIAN_GENRES_CHANGES, ""),
        ("critic_genres", 1, "critic", CRITIC_GENRES_CHANGES, ""),
    ],
)
def test_a_genre_search_prompt_is_its_original_with_only_the_approved_changes(copy, version, original, changes, added):
    store = PromptStore(CHAT_PACKAGE)
    before, after = store.load(original).body, store.load(copy).body
    expected = _words(before)
    for old, new in changes:
        assert expected.count(old) == 1, old
        expected = expected.replace(old, new)
    assert _words(after) == _words(f"{expected} {added}")
    assert store.load(copy).version == version
    # Same layout: every line the copy does not share sits at the prompt's indent, and the text
    # ends the way the original does.
    fresh = [line for line in after.splitlines() if line not in before.splitlines() and line != "{genre_tags}"]
    assert fresh and all(line.startswith(" " * 12) and line == line.rstrip() for line in fresh)
    assert max(len(line) for line in fresh) <= max(len(line) for line in before.splitlines())
    assert (after[-1] == "\n") == (before[-1] == "\n")


def test_the_genre_analyst_prompt_lists_the_genres_it_is_given():
    rendered = prompts.analyst_instruction(reader_profile=True, genre_tags=("History", "Science Fiction"))
    assert rendered.endswith("Genre tags:\n" + " " * 14 + "History, Science Fiction\n")
    assert prompts.style_tag_list(indent=" " * 14) in rendered
    seeded = prompts.ANALYST_PROFILE_GENRES_INSTRUCTION
    assert seeded.endswith("Genre tags:\n" + " " * 14 + ", ".join(SEED_GENRES) + "\n")


def test_genres_are_written_only_for_an_analyst_with_the_reader_profile():
    """Without the profile there is no such prompt: genre search needs both switches."""
    with pytest.raises(ValueError, match="reader profile"):
        prompts.analyst_instruction(genre_tags=SEED_GENRES)


# --- the Librarian that finds books with one tool (GH #347) ----------------------------------------------

# What the copy says in the place of its original, outside the section on finding books.
# Version 2 of both ideas texts (GH #360, the first look of the Critic's step): the Librarian answered "What would you
# recommend?" from a reader with a history with a question (docs/purpose.md: it recommends), and passed no 'avoid' for
# "I need a break from war books", the refusal being in the very message that asked. Each pair is version 1 against 2.
IDEAS_VERSION_2_CHANGES = [
    (
        "go into 'avoid' of every later 'find_books' call unless they have taken it back since,",
        "go into 'avoid' of this 'find_books' call and every later one, also when said with the request (\"a break"
        ' from war books"), unless they have taken it back since,',
    ),
    (
        "keep it in 'avoid' of every later 'find_books' call.",
        "keep it in 'avoid' of this and every later 'find_books' call.",
    ),
    (
        "Keep them short and purposeful.",
        "Keep them short and purposeful. A reader who asks for their next book and says no more is not vague: look"
        " first; 'find_books' reads their history.",
    ),
]


def _at_version_2(text: str) -> str:
    for before, after in IDEAS_VERSION_2_CHANGES:
        text = text.replace(before, after)
    return text


# What the copy says in the place of its original, outside the section on finding books.
LIBRARIAN_IDEAS_CHANGES = [
    (
        "become exclude_tropes/exclude_styles on the next retrieval, and a deflected book is never pitched again"
        " (the candidate tools already hold back books",
        _at_version_2(
            "go into 'avoid' of every later 'find_books' call unless they have taken it back since, and a deflected"
            " book is never pitched again (the app holds back books"
        ),
    ),
    (
        "- You may run MULTIPLE ROUNDS with the {analyst}, {critic}, and {explorer} until you are satisfied the set"
        " makes sense in the broader context of the conversation. If the first candidate set fights the user's"
        " constraints, refine the targets and exclusions and go again rather than presenting weak matches. ",
        "",
    ),
    (
        "carry it as a session constraint for the REST of the conversation: give it to the {analyst} and pass it as"
        " exclude_tropes/exclude_styles on every later retrieval.",
        _at_version_2(
            "it holds for the REST of the conversation unless they take it back: keep it in 'avoid' of every later"
            " 'find_books' call."
        ),
    ),
    ("Keep them short and purposeful.", _at_version_2("Keep them short and purposeful.")),
]
_FINDING = ("DELEGATION STRATEGY (internal-first", "FINDING BOOKS: ")
_AFTER_FINDING = "A different volume is a different work with its own id"


def test_the_librarian_that_finds_books_with_one_tool_says_the_same_about_everything_else():
    """Change `librarian.md` and this fails until `librarian_ideas.md` follows."""
    store = PromptStore(CHAT_PACKAGE)
    before, after = (_words(store.load(name).body) for name in ("librarian", "librarian_ideas"))
    for old, new in LIBRARIAN_IDEAS_CHANGES:
        assert before.count(old) == 1, old
        before = before.replace(old, new)

    (head, _, rest), (new_head, _, new_rest) = before.partition(_FINDING[0]), after.partition(_FINDING[1])
    assert new_head == head and head
    assert new_rest.partition(_AFTER_FINDING)[2] == rest.partition(_AFTER_FINDING)[2] != ""


@pytest.mark.parametrize("name", ["librarian_ideas", "librarian_ideas_critic"])
def test_the_ideas_librarians_version_2_differs_from_version_1_in_exactly_three_sentences(name):
    store = PromptStore(CHAT_PACKAGE)
    old, new = (_words(store.load(name, version).body) for version in (1, 2))

    for before, after in IDEAS_VERSION_2_CHANGES:
        assert old.count(before) == 1 and new.count(after) == 1, before
    assert new == _at_version_2(old) != old


def test_the_librarian_that_finds_books_with_one_tool_is_told_no_step_that_code_does():
    ideas, today = prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION, prompts.ADK_LIBRARIAN_INSTRUCTION

    assert len(ideas) < len(today)
    for step in (
        "Analyst",
        "get_recommendation_candidates",
        "exclude_",
        "has_unread",
        "read_status",
        "MULTIPLE ROUNDS",
        "trope/style targets",
        "at least one whose",
    ):
        assert step in today or step == "exclude_" and "exclude_tropes" in today, step
        assert step not in ideas, step
    assert _UNFILLED.search(ideas) is None and "{" not in ideas


# --- the Librarian of the search that checks its books itself (GH #360) ----------------------------------------


def test_the_librarian_whose_books_are_checked_has_a_shorter_text_that_differs_only_where_the_critic_was():
    """Change `librarian_ideas.md` and this fails until `librarian_ideas_critic.md` follows."""
    store = PromptStore(CHAT_PACKAGE)
    before = _words(store.load("librarian_ideas").body)
    after = _at_critic_version_2(_words(store.load("librarian_ideas_critic").body))
    pasted = " or the {critic}'s full answer into it"
    assert before.count(pasted) == 1
    before = before.replace(pasted, " into it")

    parts = ("- CHECK 'asked_for' AND", "- 'shares_with_idea' is why", "- Present all the", 'Never drop a "stretch"')
    head, rest = before.split(parts[0])
    new_head, new_rest = after.split("- A helper has held the books")
    assert new_head == head
    assert (
        new_rest[new_rest.index(parts[1]) : new_rest.index(parts[2])]
        == rest[rest.index(parts[1]) : rest.index(parts[2])]
    )
    critics = rest[rest.index("- {delegate} '{critic}'") : rest.index("SERIES: when you")]
    assert new_rest[new_rest.index(parts[3]) :] == rest[rest.index(parts[3]) :].replace(critics, "")

    with_critic, without = prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION, prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
    # Shorter where the Critic was; version 3's mends (GH #415) are not in the other text, and are left out of the count.
    assert len(_at_critic_version_2(_words(with_critic))) < len(_words(without))
    assert "Critic" not in with_critic and "Critic" in without
    assert _UNFILLED.search(with_critic) is None and "{" not in with_critic


# The comparison critic-1 (GH #415, GH #416, 30 Dec): the Librarian under version 2 named books it never presented, tagged
# re-reads from nothing (twice with a literal "YYYY"), searched without 'rereads' for a re-read, went round the search to
# the Explorer for "new this year", left the reserve unused and kept passing a refusal the reader had taken back. The
# owner, the same day: three books is the usual number, not a rule. Version 3 changes these sentences and nothing else.
CRITIC_LIBRARIAN_VERSION_3_CHANGES = [
    (
        "not for a question about one book. A second call",
        "not for a question about one book; with 'rereads' true when they ask for books they have read before. A"
        " second call",
    ),
    (
        "unless they have taken it back since. The thing alone,",
        'unless they have taken it back since: asking for it again ("some fantasy now") takes it back. The thing'
        " alone,",
    ),
    (
        "For one that fails take the first of 'in_reserve'.",
        "Replace one that fails, or any book you leave out, by the next of 'in_reserve' that suits them.",
    ),
    (
        "- Present all the 'books', in their order.",
        "- Present the 'books', in their order, in one 'present_recommendations' call for the set (call again only"
        " as PRESENTING says, for a refused or noted pick): recommend no book in your reply that it does not list.",
    ),
    (
        'TAG each as "[New]" or "[Re-read: last read YYYY]".',
        """TAG each as "[New]", unless its 're_read' here or in what 'present_recommendations' returns says they"""
        """ read it: then "[Re-read: last read " and the year it gives "]", or "[Re-read]" when it gives none.""",
    ),
    (
        "it differs. Fewer books than asked for is fine.",
        "it differs. - A number the reader named holds. With none, three is usual, not a rule: two or four is fine when"
        " that is the honest set by the books' order and what you read of them; never pad with a weak book. Say so"
        " when you have fewer than they asked for, or only one or none.",
    ),
    (
        '("is there a new one out?").',
        '("is there a new one out?"), never for books to choose from: new books of this month or year come from'
        " 'find_books' too.",
    ),
    (
        "by its exact title. Both are shown",
        "by its exact title. A book shown earlier in this chat is not one, unless they saved or read it. Both are"
        " shown",
    ),
]


def _at_critic_version_2(text: str) -> str:
    for before, after in CRITIC_LIBRARIAN_VERSION_3_CHANGES:
        text = text.replace(after, before)
    return text


def test_the_checked_librarians_version_3_differs_from_version_2_only_in_the_mended_sentences():
    store = PromptStore(CHAT_PACKAGE)
    old, new = (_words(store.load("librarian_ideas_critic", version).body) for version in (2, 3))
    for before, after in CRITIC_LIBRARIAN_VERSION_3_CHANGES:
        assert old.count(before) == 1 and new.count(after) == 1, before
        old = old.replace(before, after)
    assert new == old


# Each fault of critic-1 by a phrase of version 3 that says the rule (GH #415).
CRITIC_LIBRARIAN_VERSION_3_RULES = {
    "a re-read tag only from the book's own field": "unless its 're_read' here or in what 'present_recommendations'"
    " returns says they read it",
    "a re-read request is searched as one": "'rereads' true when they ask for books they have read before",
    "every book recommended is presented": "recommend no book in your reply that it does not list",
    "a refused or noted pick may be presented again": "call again only as PRESENTING says, for a refused or noted pick",
    "a book left out is replaced from the reserve": "or any book you leave out, by the next of 'in_reserve'",
    "too few is said": "Say so when you have fewer than they asked for, or only one or none.",
    "three is usual, a named number holds": "A number the reader named holds. With none, three is usual, not a rule",
    "new books come from the search": "new books of this month or year come from 'find_books' too",
    "a book shown earlier is no reason": "A book shown earlier in this chat is not one",
    "a refusal asked for again is taken back": 'asking for it again ("some fantasy now") takes it back',
}


@pytest.mark.parametrize("rule", list(CRITIC_LIBRARIAN_VERSION_3_RULES))
def test_the_checked_librarian_says_each_rule_that_critic_1_found_missing(rule):
    phrase = CRITIC_LIBRARIAN_VERSION_3_RULES[rule]
    store = PromptStore(CHAT_PACKAGE)
    assert phrase in _words(prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION)
    assert phrase not in _words(store.load("librarian_ideas_critic", 2).body)


def test_the_checked_librarian_writes_no_placeholder_year():
    assert "YYYY" not in prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION
    assert "YYYY" in PromptStore(CHAT_PACKAGE).load("librarian_ideas_critic", 2).body


def test_the_texts_production_reads_do_not_move_with_the_checked_librarians():
    """Both switches are off in production: today's Librarian and the one without the Critic's step stay as they were
    (each moved one version for GH #429's format clause only, `test_each_librarians_new_version_differs_only_in_the_format_clause`)."""
    store = PromptStore(CHAT_PACKAGE)
    assert {name: store.load(name).version for name in ("librarian", "librarian_genres", "librarian_ideas")} == {
        "librarian": 5,
        "librarian_genres": 2,
        "librarian_ideas": 3,
    }
    assert prompts.render_librarian("adk") == prompts.ADK_LIBRARIAN_INSTRUCTION
    assert prompts.render_librarian("adk", cycle_critic=True) == prompts.ADK_LIBRARIAN_INSTRUCTION
    # The text the comparison critic-1 ran stays renderable, byte for byte as pinned.
    assert (
        store.load("librarian_ideas_critic", 2).sha256
        == "def89b6a6d2ad126526da7fb16a882fae1f7562a1c08c882ce656e49f4cc4057"
    )


# The first trial of the Critic (GH #360, 29 Dec): it took a book marked Not for me for a refusal, and a wish that no fact
# can show (when a book is set) for one that every book missed. Version 2 changes these sentences and nothing else.
CRITIC_IDEAS_CHANGES = [
    (
        "it has what an entry under REFUSED names.",
        "it has what an entry under REFUSED names. Only those entries count.",
    ),
    (
        "it is plainly not what an entry under ASKED FOR says. That something is not known of a book is no reason.",
        "its facts plainly show the opposite of what an entry under ASKED FOR says. When they do not say, it stays, and"
        " check says that it cannot be told.",
    ),
    ("It is never left out for that.", 'It is never left out for that, not even as "refused".'),
]


def test_the_critics_version_2_differs_from_version_1_only_in_three_sentences():
    store = PromptStore(CHAT_PACKAGE)
    old, new = (_words(store.load("critic_ideas", version).body) for version in (1, 2))
    for before, after in CRITIC_IDEAS_CHANGES:
        assert old.count(before) == 1, before
        old = old.replace(before, after)
    assert new == old and store.load("critic_ideas").version == 2


# --- one Librarian file, two renderings ---------------------------------------------------------------


@pytest.mark.parametrize("backend", ["adk", "claude"])
def test_no_librarian_placeholder_is_left_unfilled(backend):
    text = prompts.render_librarian(backend)
    assert _UNFILLED.search(text) is None
    assert "{" not in text and "}" not in text


def test_the_two_renderings_differ_only_in_how_they_name_the_specialists():
    adk, claude = prompts.render_librarian("adk"), prompts.render_librarian("claude")
    assert "'Analyst'" in adk and "'analyst'" not in adk
    assert "'analyst' agent" in claude and "Analyst" not in claude and "Call the" not in claude
    # Same layout: only the backend terms change the line contents, never the line count.
    assert adk.count("\n") == claude.count("\n")


def test_render_librarian_refuses_an_unknown_backend():
    with pytest.raises(ValueError, match="gemini"):
        prompts.render_librarian("gemini")  # type: ignore[arg-type]


def test_the_backend_terms_fill_exactly_the_librarian_placeholders():
    """render refuses a missing or unused value; checked here as data so a new placeholder in
    the file without a term for both backends fails by name."""
    placeholders = prompt_store.PromptStore(CHAT_PACKAGE).load("librarian").placeholders()
    assert set(prompts.LIBRARIAN_TERMS["adk"]) == set(prompts.LIBRARIAN_TERMS["claude"]) == placeholders


@pytest.mark.parametrize(
    ("name", "rendered"),
    [("analyst", prompts.ANALYST_INSTRUCTION), ("analyst_profile", prompts.ANALYST_PROFILE_INSTRUCTION)],
)
def test_the_analyst_style_list_is_filled_at_render_time(name, rendered):
    analyst = PromptStore(CHAT_PACKAGE).load(name)
    assert analyst.placeholders() == {"style_tags"}
    assert analyst.body.endswith("Approved style tags:\n{style_tags}\n")
    assert rendered.endswith(prompts.style_tag_list(indent="              ") + "\n")


@pytest.mark.parametrize("name", ["explorer", "critic_verdict"])
def test_literal_json_braces_survive_rendering(name):
    """The JSON shapes in these prompts are not placeholders: the store leaves them alone."""
    prompt = PromptStore(CHAT_PACKAGE).load(name)
    assert prompt.placeholders() == frozenset()
    assert '{"' in prompt.body
    assert prompts.render_chat_prompt(name) == prompt.body


def test_adk_session_state_templating_sees_what_it_saw_before():
    """ADK substitutes ``{identifier}`` in an instruction from session state. The prompts that
    contain braces only have JSON (``{"books": ...}``), which ADK's pattern matches but leaves
    as is because the inside is not a valid state name. That was true on main too: this pins it,
    so a future placeholder-like brace in a chat prompt is noticed here, not in production."""
    adk_state_var = re.compile(r"(?<![\$\{\\]){+\s*[A-Za-z_][A-Za-z0-9_:]*\??\s*}+")
    texts = [
        prompts.ANALYST_INSTRUCTION,
        prompts.ANALYST_PROFILE_INSTRUCTION,
        prompts.EXPLORER_INSTRUCTION,
        prompts.CRITIC_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION,
        prompts.render_librarian("adk"),
        prompts.ANALYST_PROFILE_GENRES_INSTRUCTION,
        prompts.CRITIC_GENRES_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION,
        prompts.ADK_LIBRARIAN_GENRES_INSTRUCTION,
        prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION,
    ]
    for text in texts:
        assert adk_state_var.search(text) is None


# --- the version record the eval runner keeps ---------------------------------------------------------


def test_chat_prompt_versions_names_every_chat_prompt_with_its_rendered_text():
    versions = prompts.chat_prompt_versions()
    assert list(versions) == [
        "analyst",
        "analyst_profile",
        "explorer",
        "critic",
        "critic_verdict",
        "librarian",
        "analyst_profile_genres",
        "critic_genres",
        "librarian_genres",
    ]
    expected_text = {
        "analyst": prompts.ANALYST_INSTRUCTION,
        "analyst_profile": prompts.ANALYST_PROFILE_INSTRUCTION,
        "explorer": prompts.EXPLORER_INSTRUCTION,
        "critic": prompts.CRITIC_INSTRUCTION,
        "critic_verdict": prompts.CRITIC_VERDICT_INSTRUCTION,
        "librarian": prompts.render_librarian("adk"),
        "analyst_profile_genres": prompts.ANALYST_PROFILE_GENRES_INSTRUCTION,
        "critic_genres": prompts.CRITIC_GENRES_INSTRUCTION,
        "librarian_genres": prompts.ADK_LIBRARIAN_GENRES_INSTRUCTION,
    }
    store = PromptStore(CHAT_PACKAGE)
    for key, record in versions.items():
        assert isinstance(record, prompts.PromptVersion)
        assert record.name == key
        assert record.version == store.load(key).version
        assert record.text == expected_text[key]
        assert record.sha256 == _sha(record.text)


def test_the_texts_of_the_search_by_ideas_are_listed_for_a_run_that_names_the_catalogs_tropes():
    """The Analyst's holds the names, so without them there is no text that it was given (GH #360)."""
    from agentic_librarian.ideas import analyst, critic, page, web
    from agentic_librarian.ideas.names import CatalogNames

    names = CatalogNames({"The Heist": UUID(int=1), "The Siege": UUID(int=2)}, {}, {}, {}, 9)
    today = prompts.chat_prompt_versions()
    versions = prompts.chat_prompt_versions(trope_names=names.listed)

    assert {name: versions[name] for name in today} == today
    store = PromptStore(CHAT_PACKAGE)
    assert {name: version.text for name, version in versions.items() if name not in today} == {
        "librarian_ideas": prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION,
        "librarian_ideas_critic": prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION,
        analyst.PROMPT: analyst.instructions(names),
        analyst.PROMPT_WITH_WORDS: analyst.instructions(names, with_words=True),
        web.PROMPT: store.load(web.PROMPT).render(),
        critic.PROMPT: store.load(critic.PROMPT).render(),
        page.PROMPT: store.load(page.PROMPT).render(),
    }
    assert versions["analyst_ideas"].text.endswith("The Heist\nThe Siege\n") and set(versions) == set(store.names())
    assert all(record.sha256 == _sha(record.text) and record.name == name for name, record in versions.items())


def test_chat_prompt_versions_records_the_genre_list_it_is_given():
    plain, given = prompts.chat_prompt_versions(), prompts.chat_prompt_versions(genre_tags=("History",))
    assert given["analyst_profile_genres"].text == prompts.analyst_instruction(
        reader_profile=True, genre_tags=("History",)
    )
    assert {name for name in plain if plain[name] != given[name]} == {"analyst_profile_genres"}


def test_a_prompt_version_record_is_frozen():
    record = prompts.chat_prompt_versions()["explorer"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.version = 2  # type: ignore[misc]


def test_the_agents_prompts_module_imports_without_google_adk():
    """The eval runner and the Claude backend import prompts without the ADK stack."""
    code = "import sys, agentic_librarian.agents.prompts as p; p.chat_prompt_versions(); print('google.adk' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=REPO)
    assert result.stdout.strip().splitlines()[-1] == "False"


# --- a second folder in the same store -----------------------------------------------------------------


@pytest.fixture
def tmp_store(tmp_path):
    """A store over a folder of its own: `greet` at version 2 with version 1 retired."""
    (tmp_path / "history").mkdir()
    (tmp_path / "greet.md").write_text("---\nversion: 2\n---\nHello, {name}!\n", encoding="utf-8")
    (tmp_path / "history" / "greet.v1.md").write_text("---\nversion: 1\n---\nHi {name}.\n", encoding="utf-8")

    class _TmpStore(PromptStore):
        def files(self):
            return tmp_path

    return _TmpStore("example.package")


def test_a_store_loads_current_and_retired_versions_of_its_own_folder(tmp_store):
    assert tmp_store.names() == ("greet",)
    assert tmp_store.load("greet").render(name="Ann") == "Hello, Ann!\n"
    assert tmp_store.load("greet", 1).render(name="Ann") == "Hi Ann.\n"
    assert [(p.name, p.version) for p in tmp_store.load_history()] == [("greet", 1)]
    assert tmp_store.versions(["greet"]) == {"greet": 2}


def test_a_store_does_not_see_another_folders_prompts(tmp_store):
    with pytest.raises(PromptFileError, match="no prompt file classify.md in example.package.prompt_files"):
        tmp_store.load("classify")
    assert "greet" not in prompt_store.names()


def test_a_store_ignores_the_style_store_pins(tmp_store):
    """`pinned` is the style scout's: a chat prompt sharing a name is not redirected by it."""
    with prompt_store.pinned({"greet": 1}):
        assert tmp_store.load("greet").version == 2


def test_a_stores_problems_name_its_own_update_command(tmp_store, tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"greet": {"1": "aa"}}), encoding="utf-8")
    (problem, history_problem) = tmp_store.problems()
    assert "greet.md version 2 is not in the manifest yet" in problem
    assert "--package example.package --update-manifest" in problem
    assert "history/greet.v1.md does not match" in history_problem


def test_the_style_store_keeps_its_update_command():
    assert PromptStore("agentic_librarian.style_vocab").update_command == prompt_store.UPDATE_COMMAND


def test_the_store_cli_checks_and_updates_another_package(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "prompt_files"
    folder.mkdir()
    (folder / "greet.md").write_text("---\nversion: 1\n---\nHi.\n", encoding="utf-8")
    (folder / "manifest.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(PromptStore, "files", lambda self: folder)
    monkeypatch.setattr(PromptStore, "manifest_path", lambda self: folder / "manifest.json")

    assert prompt_store.main(["--package", "example.package"]) == 1
    assert "greet.md version 1 is not in the manifest yet" in capsys.readouterr().out
    assert prompt_store.main(["--package", "example.package", "--update-manifest"]) == 0
    assert "Pinned: greet v1" in capsys.readouterr().out
    pins = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert pins == {"greet": {"1": prompt_store.sha256_of("---\nversion: 1\n---\nHi.\n")}}


# --- the files and how they ship ----------------------------------------------------------------------


def test_every_chat_prompt_file_loads_through_importlib_resources():
    folder = resources.files(CHAT_PACKAGE).joinpath("prompt_files")
    on_disk = sorted(entry.name[: -len(".md")] for entry in folder.iterdir() if entry.name.endswith(".md"))
    assert on_disk == [
        "analyst",
        "analyst_ideas",
        "analyst_ideas_words",
        "analyst_profile",
        "analyst_profile_genres",
        "critic",
        "critic_genres",
        "critic_ideas",
        "critic_verdict",
        "explorer",
        "explorer_ideas",
        "librarian",
        "librarian_genres",
        "librarian_ideas",
        "librarian_ideas_critic",
        "page_reader",
    ]
    store = PromptStore(CHAT_PACKAGE)
    assert list(store.names()) == on_disk
    for name in on_disk:
        prompt = store.load(name)
        assert prompt.sha256 == prompt_store.sha256_of(folder.joinpath(f"{name}.md").read_text(encoding="utf-8"))


def test_the_chat_prompt_files_ship_in_the_wheel_and_the_image_checks_them():
    """The wheel ships every git-tracked file under the package (see the style test of the same
    shape); the image workflow loads the chat files from the built image and its count must move
    with the folder."""
    assert CHAT_DIR.is_dir() and (CHAT_DIR / "manifest.json").is_file()
    workflow = (REPO / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")
    assert '"src/agentic_librarian/agents/prompt_files/**"' in workflow
    (count,) = re.findall(r"assert len\(chat_files\) == (\d+)", workflow)
    assert int(count) == len(PromptStore(CHAT_PACKAGE).names())
    # Both whitespace hooks must skip the folder: a stripped trailing space is a prompt change.
    hooks = (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    excludes = re.findall(r"^\s+exclude: (.+)$", hooks, re.MULTILINE)
    assert len(excludes) == 2
    for pattern in excludes:
        assert re.search(pattern, "src/agentic_librarian/agents/prompt_files/librarian.md")
        assert re.search(pattern, "src/agentic_librarian/style_vocab/prompt_files/classify.md")
