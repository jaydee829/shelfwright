r"""A model that escapes a letter twice in its JSON: after one decode the text holds `è` as six
typed characters.

Seen in an evaluation run (2026-12-28): the look-up asked for "A Master of Djinn" by the typed text
`P. Djèlé Clark`, and Google Books' record of the book, by "P. Djèlí Clark", was refused
for its author. `decode_stray_escapes` turns well-formed `\uXXXX` sequences back into their
characters and leaves every other text as it is."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from agentic_librarian.core.llm_json import decode_stray_escapes, decode_stray_escapes_in

BACKSLASH = "\\"


def typed(text: str) -> str:
    """`text` with each "~" replaced by a typed backslash, so the cases read as the model wrote them."""
    return text.replace("~", BACKSLASH)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(typed("P. Dj~u00e8l~u00e9 Clark"), "P. Djèlé Clark", id="the_logged_author"),
        pytest.param(typed("Caf~u00C9"), "CafÉ", id="upper_case_hex"),
        pytest.param(typed("~ud83d~ude00 Joy"), "\U0001f600 Joy", id="a_surrogate_pair"),
    ],
)
def test_well_formed_escapes_are_decoded(text, expected):
    assert decode_stray_escapes(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("P. Djèlí Clark", id="real_non_ascii"),
        pytest.param("村上春樹", id="real_cjk"),
        pytest.param(typed("AC~DC"), id="a_lone_backslash"),
        pytest.param(typed("Back~slash"), id="a_backslash_before_a_letter"),
        pytest.param(typed("~u12 short"), id="too_few_hex_digits"),
        pytest.param(typed("~uZZZZ"), id="not_hex"),
        pytest.param(typed("~ud83d alone"), id="a_lone_high_surrogate"),
        pytest.param(typed("~ude00 alone"), id="a_lone_low_surrogate"),
        pytest.param(typed("~~u00e8"), id="an_escaped_backslash_before_u"),
        pytest.param(typed("nul ~u0000 here"), id="a_control_character"),
        pytest.param("", id="empty"),
    ],
)
def test_everything_else_is_left_as_it_is(text):
    assert decode_stray_escapes(text) == text


def test_the_cases_hold_typed_backslashes():
    assert len(typed("~u00e8")) == 6


class Inner(BaseModel):
    author: str
    year: int | None = None


class Outer(BaseModel):
    title: str
    people: list[Inner]
    notes: dict[str, str]
    tags: tuple[str, ...] = ()


def test_every_text_field_of_an_answer_is_decoded():
    answer = Outer(
        title="A Master of Djinn",
        people=[Inner(author=typed("P. Dj~u00e8l~u00e9 Clark"), year=2021)],
        notes={typed("k~u00e9y"): typed("v~u00e9")},
        tags=(typed("caf~u00e9"),),
    )

    decoded = decode_stray_escapes_in(answer)

    assert decoded == Outer(
        title="A Master of Djinn",
        people=[Inner(author="P. Djèlé Clark", year=2021)],
        notes={"kéy": "vé"},
        tags=("café",),
    )


def test_an_answer_with_nothing_to_decode_is_returned_as_it_is():
    answer = Outer(title="Dune", people=[Inner(author="Frank Herbert")], notes={"a": typed("AC~DC")})

    assert decode_stray_escapes_in(answer) is answer
