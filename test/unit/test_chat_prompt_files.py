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
    assert prompts.render_chat_prompt("critic_genres_reader") == prompts.CRITIC_GENRES_READER_INSTRUCTION
    assert prompts.render_chat_prompt("critic_verdict_set_aside") == prompts.CRITIC_VERDICT_SET_ASIDE_INSTRUCTION
    assert (
        prompts.render_librarian("adk", genre_search=True, reader_record=True)
        == prompts.ADK_LIBRARIAN_GENRES_READER_INSTRUCTION
    )
    assert prompts.render_chat_prompt("explorer") == prompts.EXPLORER_INSTRUCTION
    assert prompts.render_chat_prompt("critic") == prompts.CRITIC_INSTRUCTION
    assert prompts.render_chat_prompt("critic_verdict") == prompts.CRITIC_VERDICT_INSTRUCTION
    assert prompts.render_librarian("claude") == prompts.LIBRARIAN_INSTRUCTION
    assert prompts.render_librarian("adk") == services.ADK_LIBRARIAN_INSTRUCTION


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
    assert prompts.chat_prompt_versions()["librarian"].version == 4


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
- An entry is something the reader read but did not enjoy only when rated_low is more
  than liked AND rated_low is about half of its books or more. Do not choose such an
  entry as a target. One or two low ratings on an entry with many books are not a
  dislike. Do NOT add a low-rated entry to session_constraints: only things the reader
  says they want to avoid in this conversation go there.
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
    assert store.load("analyst_profile").version == 1
    # Same layout as analyst.md: every line of the new text sits at the prompt's indent.
    added = set(prompts.ANALYST_PROFILE_INSTRUCTION.splitlines()) - set(prompts.ANALYST_INSTRUCTION.splitlines())
    assert len(added) == len(ANALYST_PROFILE_TOOL_TEXT.strip().splitlines())
    assert all(line.startswith(" " * 12) and not line.startswith(" " * 15) for line in added)


def test_the_profile_analyst_prompt_names_the_tool_and_every_field_it_explains():
    text = prompts.ANALYST_PROFILE_INSTRUCTION
    assert "'get_reader_profile'" in text and "get_user_trope_preferences" not in text
    for field in ("tropes", "books", "liked", "rated_low", "genres", "basis", '"reads_only"', '"thin"', "style"):
        assert field in text, field
    # Steer, never hide (the owner's decision 2): a low-rated entry is never an exclusion.
    assert "Do NOT add a low-rated entry to session_constraints" in _words(text)
    # The reader's request wins over the profile.
    assert "The reader's request comes first." in text


def test_the_profile_analyst_prompt_leaves_an_unrated_readers_tropes_usable():
    """Most readers rate little or nothing, and for them every entry has liked = rated_low = 0.
    The only entries the prompt rules out are those with MORE rated_low than liked; "more liked
    than rated_low" is a preference, never the condition for using an entry."""
    words = _words(prompts.ANALYST_PROFILE_INSTRUCTION)
    assert "An entry with liked and rated_low both 0 is unrated, not disliked" in words
    assert "preferring entries with more liked than rated_low" in words
    assert "entries near the top with more liked than rated_low" not in words


def test_the_profile_analyst_prompt_rules_an_entry_out_only_when_low_ratings_are_much_of_it():
    """One low rating must not sink a trope the reader has read many times (a design anti-goal).
    `books 30, liked 0, rated_low 1` has more rated_low than liked; so does Dana's
    `books 20, liked 0, rated_low 16`. Only the second is a dislike, so the rule needs both
    conditions, and the "reads_only" point must not contradict it."""
    words = _words(prompts.ANALYST_PROFILE_INSTRUCTION)
    assert (
        "An entry is something the reader read but did not enjoy only when rated_low is more than liked"
        " AND rated_low is about half of its books or more. Do not choose such an entry as a target."
    ) in words
    assert "One or two low ratings on an entry with many books are not a dislike." in words
    assert "An entry with more rated_low than liked is something the reader has read" not in words
    assert words.count("Do not choose") == 1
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
    ("copy", "original", "changes", "added"),
    [
        ("analyst_profile_genres", "analyst_profile", ANALYST_GENRES_CHANGES, ANALYST_GENRES_ADDED + "{genre_tags}"),
        ("librarian_genres", "librarian", LIBRARIAN_GENRES_CHANGES, ""),
        ("critic_genres", "critic", CRITIC_GENRES_CHANGES, ""),
    ],
)
def test_a_genre_search_prompt_is_its_original_with_only_the_approved_changes(copy, original, changes, added):
    store = PromptStore(CHAT_PACKAGE)
    before, after = store.load(original).body, store.load(copy).body
    expected = _words(before)
    for old, new in changes:
        assert expected.count(old) == 1, old
        expected = expected.replace(old, new)
    assert _words(after) == _words(f"{expected} {added}")
    assert store.load(copy).version == 1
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


# --- the three files of the reader-aware Critic (GH #334, ADR-115) ----------------------------------------
#
# The same: each is the genre search file (or the verdict's) with exactly these changes. The rules
# are one text in both prompts, so the Critic and a Librarian that ranks alone judge alike.

READER_FIT_RECORD = """
READER FIT: 'reader_record' on a book says how this reader rated the books they have read that share its
genres, tropes and styles. Under 'rated_low' are the names they mostly rated low, under 'liked' the ones they
mostly liked, each with its counts.
"""
READER_FIT_RULES = """
- SET ASIDE a book, which means do not recommend it, only when: (a) one of its genres under 'rated_low' has
  "liked": 0. They have read that kind and never liked one, so set the book aside even when it also has liked
  genres. Or (b) it has more genres under 'rated_low' than under 'liked'.
- In every other case the record is no reason to leave a book out. A Western that is also Humor stays when
  Western is under 'liked' and they liked some Humor books.
- Count genres only. Tropes and styles never set a book aside. Use them for the order: 'liked' moves a book up,
  'rated_low' moves it down.
- Never set aside a book the reader asked for, by title or by kind ("a horror novel this time"), or one they have
  read before and rated 4 or 5.
- A 'reader_record' without genres says too little: never set a book aside because of it. The rating of one single
  book is never a reason either.
"""
CRITIC_READER_ADDED = f"""
{READER_FIT_RECORD} A book from 'search_internal_database' has none: read its details with 'get_work_details'.
{READER_FIT_RULES}
- Never bring back a book you set aside, not to reach a number and not to include a new one. If every candidate is
  set aside, say so and recommend none.
- After the final recommendation, add one line for each book you set aside, in this form:
  Set aside: <title> - <reason>
  The reason names the genre and its counts, as in "Western: 9 of 11 rated low, none liked".
"""
LIBRARIAN_READER_ADDED = f"""
{READER_FIT_RECORD} The {{critic}} applies the rules below. When you rank without the {{critic}}, apply them yourself.
{READER_FIT_RULES}
- The {{critic}}'s answer names the books it set aside, on "Set aside:" lines or in a set_aside list. Do not present
  those. Do not tell the reader about them, unless they ask why a book was left out.
- Go on as if a set-aside book had not been found. When that leaves no candidate, or no new one,
  {{delegate_lowercase}} '{{explorer}}'{{agent_suffix}}. When nothing is left after that either, say so and ask the
  reader what they would like instead.
"""
CRITIC_READER_CHANGES = [
    (
        "4. Rank candidates by similarity to Target Vibes.",
        "4. Rank candidates by similarity to Target Vibes, without the ones you set aside under READER FIT (below).",
    ),
    ("Always end with a clear final", _words(CRITIC_READER_ADDED) + " Always end with a clear final"),
    ("from the candidates available", "from the candidates you have not set aside"),
]
LIBRARIAN_READER_CHANGES = [
    (
        "it does not merely lower its rank.",
        "it does not merely lower its rank. When the reader asked for a certain book or kind of book, tell the"
        " {critic} which: READER FIT (below) keeps those.",
    ),
    (
        "internal candidates are too few or poorly matched;",
        "internal candidates are too few, poorly matched or all set aside under READER FIT;",
    ),
    ("SERIES: prefer the FIRST book", _words(LIBRARIAN_READER_ADDED) + " SERIES: prefer the FIRST book"),
]
VERDICT_SET_ASIDE_CHANGES = [
    (
        '"justification": "..."}]}',
        '"justification": "..."}], "set_aside": [{"work_id": "...", "reason": "..."}]}',
    ),
    (
        "never mention the other recommended titles in it.",
        "never mention the other recommended titles in it."
        ' - "set_aside": one entry per book you set aside under READER FIT, or an empty list. "work_id" is that'
        ' book\'s catalog id, "reason" what its "Set aside:" line would say. Write those lines nowhere else:'
        ' "recommendation" is what the reader sees.',
    ),
]


@pytest.mark.parametrize(
    ("copy", "original", "changes"),
    [
        ("librarian_genres_reader", "librarian_genres", LIBRARIAN_READER_CHANGES),
        ("critic_genres_reader", "critic_genres", CRITIC_READER_CHANGES),
        ("critic_verdict_set_aside", "critic_verdict", VERDICT_SET_ASIDE_CHANGES),
    ],
)
def test_a_reader_aware_prompt_is_its_original_with_only_the_stated_changes(copy, original, changes):
    store = PromptStore(CHAT_PACKAGE)
    before, after = store.load(original).body, store.load(copy).body
    expected = _words(before)
    for old, new in changes:
        assert expected.count(old) == 1, old
        expected = expected.replace(old, new)
    assert _words(after) == expected
    assert store.load(copy).version == 1
    # Same layout: every line the copy does not share sits at the prompt's indent, and the text
    # ends the way the original does.
    fresh = [line for line in after.splitlines() if line not in before.splitlines()]
    assert fresh and all(line.startswith(" " * 12) and line == line.rstrip() for line in fresh)
    assert max(len(line) for line in fresh) <= 110
    assert after.rsplit("\n", 1)[1] == before.rsplit("\n", 1)[1]


def test_the_two_rankers_are_given_one_set_of_rules():
    """Word for word and line for line: a rule changed for one is changed for the other."""
    critic, librarian = prompts.CRITIC_GENRES_READER_INSTRUCTION, prompts.ADK_LIBRARIAN_GENRES_READER_INSTRUCTION
    first, last = "            - SET ASIDE a book", "book is never a reason either.\n"
    rules = critic[critic.index(first) : critic.index("never a reason either.\n")]
    assert rules in librarian and _words(rules) in _words(READER_FIT_RULES)
    assert last.split(" ", 1)[1] in critic and last.split(" ", 1)[1] in librarian
    # The prompt states the design's line format, and the example is no made-up reader's kind.
    assert "Set aside: <title> - <reason>\n" in critic
    for text in (rules, critic[critic.index("Never bring back") : critic.index("Always end")]):
        assert not re.search(r"fantasy|science fiction|history|mystery|thriller|romance", text, re.IGNORECASE)


def test_the_reader_aware_librarian_needs_genre_search():
    with pytest.raises(ValueError, match="genre search"):
        prompts.render_librarian("adk", reader_record=True)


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


@pytest.mark.parametrize("name", ["explorer", "critic_verdict", "critic_verdict_set_aside"])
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
        prompts.CRITIC_GENRES_READER_INSTRUCTION + prompts.CRITIC_VERDICT_SET_ASIDE_INSTRUCTION,
        prompts.ADK_LIBRARIAN_GENRES_READER_INSTRUCTION,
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
        "critic_genres_reader",
        "critic_verdict_set_aside",
        "librarian_genres_reader",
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
        "critic_genres_reader": prompts.CRITIC_GENRES_READER_INSTRUCTION,
        "critic_verdict_set_aside": prompts.CRITIC_VERDICT_SET_ASIDE_INSTRUCTION,
        "librarian_genres_reader": prompts.ADK_LIBRARIAN_GENRES_READER_INSTRUCTION,
    }
    store = PromptStore(CHAT_PACKAGE)
    for key, record in versions.items():
        assert isinstance(record, prompts.PromptVersion)
        assert record.name == key
        assert record.version == store.load(key).version
        assert record.text == expected_text[key]
        assert record.sha256 == _sha(record.text)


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
        "analyst_profile",
        "analyst_profile_genres",
        "critic",
        "critic_genres",
        "critic_genres_reader",
        "critic_verdict",
        "critic_verdict_set_aside",
        "explorer",
        "librarian",
        "librarian_genres",
        "librarian_genres_reader",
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
