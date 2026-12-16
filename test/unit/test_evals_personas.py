"""Persona files: what loads, and what is refused with the offending field named."""

import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentic_librarian.evals.personas import HistoryEntry, Persona, load_personas, template_email

_PERSONA = """
key = "{key}"
description = "Reads cosy mysteries and the odd space opera."
likes = ["found family", "village settings"]
dislikes = ["gore"]

[[history]]
title = "The Thursday Murder Club"
author = "Richard Osman"
rating = 5
days_ago = 30
format = "audiobook"

[[history]]
title = "Leviathan Wakes"
author = "James S. A. Corey"
days_ago = 800

[[to_read]]
title = "Legends & Lattes"
author = "Travis Baldree"

[[dismissed]]
title = "American Psycho"
author = "Bret Easton Ellis"
"""


def _write(directory: Path, key: str, body: str | None = None) -> Path:
    path = directory / f"{key}.toml"
    path.write_text(body if body is not None else _PERSONA.format(key=key), encoding="utf-8")
    return path


def _history(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {"title": "Dune", "author": "Frank Herbert", "days_ago": 10}
    entry.update(overrides)
    return entry


def _persona(history: list[dict[str, object]]) -> dict[str, object]:
    return {"key": "p", "description": "d", "likes": [], "dislikes": [], "history": history}


def _error_locations(exc: ValidationError) -> list[tuple[object, ...]]:
    return [error["loc"] for error in exc.errors()]


def test_persona_file_round_trip(tmp_path: Path) -> None:
    _write(tmp_path, "cosy_reader")

    personas = load_personas(tmp_path)

    assert list(personas) == ["cosy_reader"]
    persona = personas["cosy_reader"]
    assert persona.description == "Reads cosy mysteries and the odd space opera."
    assert persona.likes == ["found family", "village settings"]
    assert persona.dislikes == ["gore"]
    assert persona.history == [
        HistoryEntry(
            title="The Thursday Murder Club", author="Richard Osman", rating=5, days_ago=30, format="audiobook"
        ),
        HistoryEntry(title="Leviathan Wakes", author="James S. A. Corey", rating=None, days_ago=800, format="ebook"),
    ]
    assert [(b.title, b.author) for b in persona.to_read] == [("Legends & Lattes", "Travis Baldree")]
    assert [(b.title, b.author) for b in persona.dismissed] == [("American Psycho", "Bret Easton Ellis")]


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"rating": 6}, "rating"),
        ({"rating": 0}, "rating"),
        ({"days_ago": -1}, "days_ago"),
        ({"format": "scroll"}, "format"),
    ],
)
def test_bad_history_entry_is_rejected_with_the_field_named(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona([_history(**overrides)]))

    assert ("history", 0, field) in _error_locations(caught.value)


def test_format_spelling_is_canonicalised() -> None:
    persona = Persona.model_validate(_persona([_history(format="Audible Audiobook")]))

    assert persona.history[0].format == "audiobook"


def test_duplicate_history_entry_is_rejected_with_the_field_named() -> None:
    # Same book on the same day, spelled with different case and spacing: the same read twice.
    entries = [_history(), _history(title="  dune ", author="FRANK  HERBERT", format="paperback")]

    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona(entries))

    assert ("history",) in _error_locations(caught.value)
    assert "Dune" in str(caught.value)


def test_a_reread_on_another_day_is_not_a_duplicate() -> None:
    persona = Persona.model_validate(_persona([_history(days_ago=10), _history(days_ago=400)]))

    assert len(persona.history) == 2


@pytest.mark.parametrize("field", ["to_read", "dismissed"])
def test_duplicate_book_reference_is_rejected(field: str) -> None:
    data = _persona([]) | {
        field: [{"title": "Dune", "author": "Frank Herbert"}, {"title": "DUNE", "author": "frank herbert"}]
    }

    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(data)

    assert (field,) in _error_locations(caught.value)


@pytest.mark.parametrize("key", ["Has-Caps", "with space", "", "dash-ed"])
def test_persona_key_must_be_a_plain_identifier(key: str) -> None:
    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona([]) | {"key": key})

    assert ("key",) in _error_locations(caught.value)


def test_unknown_field_is_rejected() -> None:
    # A typo such as "day_ago" must not silently fall back to a default.
    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona([_history(day_ago=3)]))

    assert ("history", 0, "day_ago") in _error_locations(caught.value)


def test_file_name_must_match_the_key(tmp_path: Path) -> None:
    _write(tmp_path, "file_name", _PERSONA.format(key="other_key"))

    with pytest.raises(ValueError, match="file_name.toml"):
        load_personas(tmp_path)


def test_load_personas_reads_every_toml_file_in_order(tmp_path: Path) -> None:
    _write(tmp_path, "zed")
    _write(tmp_path, "alpha")
    (tmp_path / "README.md").write_text("not a persona\n", encoding="utf-8")

    assert list(load_personas(tmp_path)) == ["alpha", "zed"]


def test_template_email() -> None:
    assert template_email("cosy_reader") == "eval-template+cosy_reader@example.invalid"


def test_template_email_refuses_a_malformed_key() -> None:
    with pytest.raises(ValueError):
        template_email("Bad Key")


def test_readme_example_is_a_valid_persona() -> None:
    readme = Path(__file__).resolve().parents[2] / "evals" / "personas" / "README.md"
    text = readme.read_text(encoding="utf-8")
    example = text.split("```toml\n", 1)[1].split("```", 1)[0]

    persona = Persona.model_validate(tomllib.loads(example))

    assert persona.key == "thriller_no_romance"
    assert [entry.days_ago for entry in persona.history] == [40, 800]


def test_a_persona_file_that_breaks_the_format_is_named_in_the_error(tmp_path: Path) -> None:
    from agentic_librarian.evals.cli_db import describe_error
    from agentic_librarian.evals.personas import PersonaFileError

    (tmp_path / "bad_one.toml").write_text(
        'key = "bad_one"\ndescription = "d"\nlikes = []\ndislikes = []\n[[history]]\ntitle = "T"\nauthor = "A"\n',
        encoding="utf-8",
    )
    with pytest.raises(PersonaFileError) as raised:
        load_personas(tmp_path)
    text = describe_error(raised.value)
    assert text.startswith("PersonaFileError: bad_one.toml: field 'history.0.days_ago'")


def test_a_persona_file_that_is_not_toml_is_named(tmp_path: Path) -> None:
    from agentic_librarian.evals.personas import PersonaFileError

    (tmp_path / "broken.toml").write_text("key = [", encoding="utf-8")
    with pytest.raises(PersonaFileError, match="broken.toml: not valid TOML"):
        load_personas(tmp_path)
