"""Requester-supplied names and addresses (GH #165) end up in an email to the operator and
in an HTML page. Everything that could forge a header, a link, or markup is refused at
the door, so no later layer has to be the only defence."""

import pytest

from agentic_librarian.access.names import (
    MAX_NAME_LENGTH,
    InvalidEmailError,
    InvalidNameError,
    clean_email,
    clean_name,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ada", "Ada"),
        ("  Ada  ", "Ada"),
        ("Mary   Jane", "Mary Jane"),
        ("Mary\tJane", "Mary Jane"),
        ("O'Brien", "O'Brien"),
        ("O’Brien", "O’Brien"),
        ("Jean-Luc", "Jean-Luc"),
        ("Zoë", "Zoë"),
        ("Zoë", "Zoë"),  # NFC: one stored spelling per name
        ("李小龙", "李小龙"),
        ("Ada\x00\x08", "Ada"),  # control characters are stripped, not stored
        ("A​da", "Ada"),  # zero-width / format characters too
    ],
)
def test_real_names_are_accepted_and_normalised(raw, expected):
    assert clean_name(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "\r\n",
        "-",
        "'",
        "Ada\r\nBcc: attacker@evil.example",  # header injection attempt
        "Ada\nSubject: hi",
        "<script>alert(1)</script>",
        "Ada <b>",
        "Ada & Bob",
        'Ada"',
        "http://evil.example/approve",
        "evil.example",  # dots are refused so a name can never auto-link in a mail client
        "Ada@evil",
        "Ada/Bob",
        "Robert); DROP TABLE users;--",
        "Ada1",
        "A" * (MAX_NAME_LENGTH + 1),
        None,
        42,
    ],
)
def test_dangerous_or_empty_names_are_rejected(raw):
    with pytest.raises(InvalidNameError):
        clean_name(raw)


def test_bidi_override_cannot_survive():
    """U+202E would visually reverse the rest of the operator's notice line."""
    assert "‮" not in clean_name("Ada‮")


def test_name_at_the_length_cap_is_accepted():
    assert clean_name("A" * MAX_NAME_LENGTH) == "A" * MAX_NAME_LENGTH


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Friend@Example.COM", "friend@example.com"),
        ("  a.b+tag@gmail.com ", "a.b+tag@gmail.com"),
        ("first_last-x@sub.example.co.uk", "first_last-x@sub.example.co.uk"),
    ],
)
def test_plain_addresses_are_lowercased(raw, expected):
    assert clean_email(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        None,
        "no-at-sign",
        "@example.com",
        "a@",
        "a@b@c.com",
        "a@example.com\r\nBcc: attacker@evil.example",
        "a@example.com, attacker@evil.example",
        "a b@example.com",
        "Name <a@example.com>",
        '"quoted"@example.com',
        "a@example.com;x",
        "a@exa mple.com",
        "a@-",
        "a@example",  # no dot: not a deliverable public domain
        "a@.example.com",
        "x" * 250 + "@example.com",
    ],
)
def test_addresses_that_could_smuggle_recipients_or_headers_are_rejected(raw):
    with pytest.raises(InvalidEmailError):
        clean_email(raw)
