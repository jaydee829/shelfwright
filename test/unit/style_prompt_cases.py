"""Representative inputs for every style-scout prompt builder (GH #14, ADR-079).

`test_style_prompt_files.py` renders each case and compares it with
`test/data/style_prompt_golden.json`, which holds what the builders produced when the
prompts still lived in Python strings (captured from the code at the commit before the move).
The `*_json` cases (the preserved, inactive JSON research prompts, ADR-080) were captured
when those files were added, from the files themselves, and so were the `*_v2` research
cases and the `research_retry_narration` cases (GH #214: narrator and edition research
aimed at the Kirkus / AudioFile reviews, and retries that name an exact search).
Each case names the prompt files it renders, so a case is compared only while those files
are still at the version the golden text was captured for.

The inputs are chosen to reach every branch of the Python side: a series line or none
(and an empty series), one author, several and none ("unknown"), narrators or none,
quotes, non-ASCII, braces that look like placeholders in a title or a note, and an
evidence note with surrounding whitespace.
"""

from __future__ import annotations

from collections.abc import Callable

from agentic_librarian.style_vocab import discriminator, memory, prompt_store, research
from agentic_librarian.style_vocab.discriminator import Neighbour, Proposal
from agentic_librarian.style_vocab.prompts import build_classify_prompt
from agentic_librarian.style_vocab.research import parse_research_note
from agentic_librarian.style_vocab.vocabulary import Entity

Case = tuple[Callable[[], str], tuple[str, ...]]

_WEIRD_TITLE = 'The "{title}" Affair — Ñ {authors}'
_NOTE = "  Reviews call the prose lean and the pace brisk.\n- Tone: dark {fields} {evidence}\n\n"


def _research_cases() -> dict[str, Case]:
    work = ("research_work",)
    return {
        "research_work/series": (
            lambda: research.build_work_research_prompt(
                "The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive"
            ),
            work,
        ),
        "research_work/standalone": (
            lambda: research.build_work_research_prompt("Piranesi", ["Susanna Clarke"]),
            work,
        ),
        "research_work/empty_series_two_authors": (
            lambda: research.build_work_research_prompt("Good Omens", ["Terry Pratchett", "Neil Gaiman"], ""),
            work,
        ),
        "research_work/no_authors_braces": (
            lambda: research.build_work_research_prompt(_WEIRD_TITLE, [], "{series}"),
            work,
        ),
        "research_author/plain": (
            lambda: research.build_author_research_prompt("Ursula K. Le Guin"),
            ("research_author",),
        ),
        "research_author/braces": (lambda: research.build_author_research_prompt("{name} Émile"), ("research_author",)),
        "research_narrator/plain": (
            lambda: research.build_narrator_research_prompt("Kate Reading"),
            ("research_narrator",),
        ),
        "research_narrator/empty": (lambda: research.build_narrator_research_prompt(""), ("research_narrator",)),
        "research_edition/two_narrators": (
            lambda: research.build_edition_research_prompt(
                "The Way of Kings", ["Brandon Sanderson"], ["Michael Kramer", "Kate Reading"]
            ),
            ("research_edition",),
        ),
        "research_edition/no_names": (
            lambda: research.build_edition_research_prompt(_WEIRD_TITLE, [], []),
            ("research_edition",),
        ),
        "research_work_json/series": (
            lambda: research.build_work_research_prompt(
                "The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive", as_json=True
            ),
            ("research_work_json",),
        ),
        "research_work_json/no_authors_braces": (
            lambda: research.build_work_research_prompt(_WEIRD_TITLE, [], "{series}", as_json=True),
            ("research_work_json",),
        ),
        "research_author_json": (
            lambda: research.build_author_research_prompt("Ursula K. Le Guin", as_json=True),
            ("research_author_json",),
        ),
        "research_narrator_json": (
            lambda: research.build_narrator_research_prompt("Kate Reading", as_json=True),
            ("research_narrator_json",),
        ),
        "research_edition_json/two_narrators": (
            lambda: research.build_edition_research_prompt(
                "The Way of Kings", ["Brandon Sanderson"], ["Michael Kramer", "Kate Reading"], as_json=True
            ),
            ("research_edition_json",),
        ),
        "research_retry_search": (lambda: research.FIRMER_INSTRUCTION, ("research_retry_search",)),
        "research_retry_reviews": (lambda: research.REVIEWS_INSTRUCTION, ("research_retry_reviews",)),
        "research_narrator_v2/plain": (
            lambda: research.build_narrator_research_prompt("Kate Reading"),
            ("research_narrator",),
        ),
        "research_narrator_v2/braces": (
            lambda: research.build_narrator_research_prompt("{name} Émile"),
            ("research_narrator",),
        ),
        "research_edition_v2/two_narrators": (
            lambda: research.build_edition_research_prompt(
                "The Way of Kings", ["Brandon Sanderson"], ["Michael Kramer", "Kate Reading"]
            ),
            ("research_edition",),
        ),
        "research_edition_v2/no_names": (
            lambda: research.build_edition_research_prompt(_WEIRD_TITLE, [], []),
            ("research_edition",),
        ),
        "research_edition_json_v2/two_narrators": (
            lambda: research.build_edition_research_prompt(
                "The Way of Kings", ["Brandon Sanderson"], ["Michael Kramer", "Kate Reading"], as_json=True
            ),
            ("research_edition_json",),
        ),
        "research_retry_narration/narrator_missed_2": (
            lambda: research.build_narration_retry(
                Entity.NARRATOR, research.narrator_retry_values("Kate Reading"), missed=True, reviews=False, call=2
            ),
            ("research_retry_narration",),
        ),
        "research_retry_narration/narrator_missed_after_reviews_3": (
            lambda: research.build_narration_retry(
                Entity.NARRATOR, research.narrator_retry_values("{search}"), missed=True, reviews=True, call=3
            ),
            ("research_retry_narration",),
        ),
        "research_retry_narration/edition_reviews_2": (
            lambda: research.build_narration_retry(
                Entity.EDITION,
                research.edition_retry_values(
                    "The Way of Kings", ["Brandon Sanderson"], ["Michael Kramer", "Kate Reading"]
                ),
                missed=False,
                reviews=True,
                call=2,
            ),
            ("research_retry_narration",),
        ),
        "research_retry_narration/edition_missed_3_no_names": (
            lambda: research.build_narration_retry(
                Entity.EDITION, research.edition_retry_values(_WEIRD_TITLE, [], []), missed=True, reviews=False, call=3
            ),
            ("research_retry_narration",),
        ),
    }


def _classify_cases() -> dict[str, Case]:
    return {
        f"classify/{entity.value}": (
            lambda entity=entity: build_classify_prompt(entity, _NOTE),
            ("classify",),
        )
        for entity in Entity
    }


def _probe_cases() -> dict[str, Case]:
    return {
        "probe_work/plain": (
            lambda: memory.build_work_probe_prompt("Harrow the Ninth", ["Tamsyn Muir"]),
            ("probe_work",),
        ),
        "probe_work/no_authors_braces": (lambda: memory.build_work_probe_prompt(_WEIRD_TITLE, []), ("probe_work",)),
        "probe_author": (lambda: memory.build_author_probe_prompt("Tamsyn Muir"), ("probe_author",)),
        "probe_narrator": (lambda: memory.build_narrator_probe_prompt("Moira Quirk"), ("probe_narrator",)),
        "probe_edition/two_authors": (
            lambda: memory.build_edition_probe_prompt("Good Omens", ["Terry Pratchett", "Neil Gaiman"]),
            ("probe_edition",),
        ),
        "probe_edition/no_authors": (lambda: memory.build_edition_probe_prompt("Solo", []), ("probe_edition",)),
    }


def _subjects() -> dict[Entity, str]:
    return {
        Entity.WORK: memory.subject_line(Entity.WORK, "Harrow the Ninth", ["Tamsyn Muir"]),
        Entity.AUTHOR: memory.subject_line(Entity.AUTHOR, name="Tamsyn Muir"),
        Entity.NARRATOR: memory.subject_line(Entity.NARRATOR, name="Moira Quirk"),
        Entity.EDITION: memory.subject_line(
            Entity.EDITION, "Good Omens", ["Terry Pratchett", "Neil Gaiman"], narrators=["Stephen Fry"]
        ),
    }


def _memory_cases() -> dict[str, Case]:
    cases: dict[str, Case] = {}
    for entity in Entity:
        cases[f"memory_classify/{entity.value}/all"] = (
            lambda entity=entity: memory.build_memory_classify_prompt(entity, _subjects()[entity]),
            ("memory_classify",),
        )
    cases["memory_classify/work/only_two"] = (
        lambda: memory.build_memory_classify_prompt(Entity.WORK, _subjects()[Entity.WORK], ["lexicon", "perspective"]),
        ("memory_classify",),
    )
    cases["memory_classify/edition/no_name_subject"] = (
        lambda: memory.build_memory_classify_prompt(
            Entity.EDITION, memory.subject_line(Entity.EDITION, _WEIRD_TITLE), ["performance_type"]
        ),
        ("memory_classify",),
    )
    return cases


def _discriminator_cases() -> dict[str, Case]:
    """The discriminator's prompts (ADR-085), captured from their files when they were added."""
    note = parse_research_note(
        "- Meaning: a {term} feeling of comfort\n- Usage: common in reviews\nVERIFIED: true\nSOURCES: 3\n",
        ("cozy book review writing style",),
        ("u1", "u2"),
    )
    open_field = Proposal(
        name="Cozy",
        scope="book",
        field="tone",
        description="The attitude of the writing. Not the reader's mood, and not the genre.",
        approved=(("Hopeful", "Expects good outcomes."), ("Playful", "Light and teasing.")),
        neighbours=(Neighbour("Playful", 0.1834), Neighbour("Hopeful", 0.2411)),
        other_fields=("humor_style",),
        aliases=(("Cosy", "Hopeful"),),
    )
    closed_field = Proposal(
        name="Multi-Cast",
        scope="edition",
        field="performance_type",
        description="How this recording is cast and produced.",
        approved=(("Multicast", "Three or more narrators share the book."),),
        closed=True,
    )
    current = {
        "discriminator_decide_v2/open_field": (
            lambda: discriminator.build_decide_prompt(open_field, note),
            ("discriminator_decide",),
        ),
        "discriminator_decide_v2/closed_field_no_neighbours": (
            lambda: discriminator.build_decide_prompt(closed_field, note),
            ("discriminator_decide",),
        ),
        "discriminator_research_v2/book": (
            lambda: discriminator.build_research_prompt("Stream of Consciousness", "book"),
            ("discriminator_research",),
        ),
        "discriminator_research_v2/narrator_braces": (
            lambda: discriminator.build_research_prompt("{term} Voice", "narrator"),
            ("discriminator_research",),
        ),
        "discriminator_research_v2/edition": (
            lambda: discriminator.build_research_prompt("Dramatized", "edition"),
            ("discriminator_research",),
        ),
        "discriminator_retry_search/book_1": (
            lambda: discriminator.build_retry_instruction("Cozy", "book", 1),
            ("discriminator_retry_search",),
        ),
        "discriminator_retry_search/narrator_2": (
            lambda: discriminator.build_retry_instruction("{search}", "narrator", 2),
            ("discriminator_retry_search",),
        ),
        "discriminator_retry_search/edition_2": (
            lambda: discriminator.build_retry_instruction("Multicast", "edition", 2),
            ("discriminator_retry_search",),
        ),
    }
    return current | {
        "discriminator_research/book": (
            lambda: discriminator.build_research_prompt("Stream of Consciousness", "book"),
            ("discriminator_research",),
        ),
        "discriminator_research/narrator_braces": (
            lambda: discriminator.build_research_prompt("{term} Voice", "narrator"),
            ("discriminator_research",),
        ),
        "discriminator_research/edition": (
            lambda: discriminator.build_research_prompt("Dramatized", "edition"),
            ("discriminator_research",),
        ),
        "discriminator_decide/open_field": (
            lambda: discriminator.build_decide_prompt(open_field, note),
            ("discriminator_decide",),
        ),
        "discriminator_decide/closed_field_no_neighbours": (
            lambda: discriminator.build_decide_prompt(closed_field, note),
            ("discriminator_decide",),
        ),
    }


def _trope_discriminator_cases() -> dict[str, Case]:
    """The trope discriminator's prompts (GH #204, ADR-088), captured from their files when
    they were added."""
    from agentic_librarian.trope_vocab import discriminator as trope_discriminator

    note = parse_research_note(
        "- Quotes: {term} again\n- Meaning: strangers who become kin\nVERIFIED: true\nSOURCES: 2\n",
        ('"Chosen Family" trope',),
        ("u1", "u2"),
    )
    with_lookups = trope_discriminator.trope_proposal(
        "Found-Family",
        "A group of {outsiders} who become a family. " * 8,
        (("Found Family", "Strangers become a chosen family.", 0.0412), ("Ragtag Crew", None, 0.2311)),
        approved_names=("Found Family", "Ragtag Crew", "Mentor Dies"),
        aliases=(("Found Familys", "Found Family"),),
    )
    bare = trope_discriminator.trope_proposal("Chosen Family", None, ())
    compound = trope_discriminator.trope_proposal(
        "The Innocent Facade/Benevolent Betrayer",
        "A kindly figure who turns out to be the villain.",
        (("Wolf in Sheep's Clothing", "A villain hides behind a kind face.", 0.1702),),
        approved_names=("Wolf in Sheep's Clothing", "Benevolent-Betrayer"),
    )
    research, retry = "trope_discriminator_research", "trope_discriminator_retry_search"

    # Version 1 took the whole name as the term; its cases render the retired files exactly as
    # the version 1 builders did (a single `term`, and `search` from the front matter).
    def retry_v1(term: str, number: int) -> str:
        prompt = prompt_store.load(retry)
        return prompt.render(search=f'"{term}" {prompt.value(f"retry.{number}")}')

    return {
        "trope_discriminator_research/plain": (
            lambda: prompt_store.load(research).render(term="Enemies to Lovers"),
            (research,),
        ),
        "trope_discriminator_research/braces": (
            lambda: prompt_store.load(research).render(term="{term}'s Journey"),
            (research,),
        ),
        "trope_discriminator_retry_search/1": (lambda: retry_v1("Found Family", 1), (retry,)),
        "trope_discriminator_retry_search/2": (lambda: retry_v1("{search}", 2), (retry,)),
        "trope_discriminator_research_v2/compound_slash": (
            lambda: trope_discriminator.build_research_prompt("Dying God / Gods Need Prayer Badly"),
            (research,),
        ),
        "trope_discriminator_research_v2/parenthetical_arrows": (
            lambda: trope_discriminator.build_research_prompt("The Debunker Pattern (Claim → Exposure → Resolution)"),
            (research,),
        ),
        "trope_discriminator_research_v2/plain_braces": (
            lambda: trope_discriminator.build_research_prompt("{query}'s Journey"),
            (research,),
        ),
        "trope_discriminator_retry_search_v2/keyword_fallback": (
            lambda: trope_discriminator.build_retry_instruction(
                trope_discriminator.search_plan("The Loyal Companion Pushed to the Margins")[1]
            ),
            (retry,),
        ),
        "trope_discriminator_decide/compound_parts": (
            lambda: trope_discriminator.build_decide_prompt(compound, note),
            ("trope_discriminator_decide",),
        ),
        "trope_discriminator_decide/lookups_and_neighbours": (
            lambda: trope_discriminator.build_decide_prompt(with_lookups, note),
            ("trope_discriminator_decide",),
        ),
        "trope_discriminator_decide/nothing_near": (
            lambda: trope_discriminator.build_decide_prompt(bare, note),
            ("trope_discriminator_decide",),
        ),
    }


CASES: dict[str, Case] = {
    **_research_cases(),
    **_classify_cases(),
    **_probe_cases(),
    **_memory_cases(),
    **_discriminator_cases(),
    **_trope_discriminator_cases(),
}
