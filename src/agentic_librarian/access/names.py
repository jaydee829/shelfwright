"""Validation for requester-supplied text (GH #165, ADR-065).

A requester's name is attacker-controlled and is shown to the operator in an email and on
the decision page — the two places where the operator decides whom to trust. The rule is
an allowlist, not an escape list: only what a personal name needs gets in, so a name can
never carry a header, a link, or markup. Escaping at each sink still happens; this makes
it the second line instead of the only one.
"""

from __future__ import annotations

import re
import unicodedata

MAX_NAME_LENGTH = 50
_MAX_EMAIL_LENGTH = 254
# Apostrophes (straight + typographic) and hyphen cover O'Brien / Jean-Luc. A period is
# deliberately NOT allowed: "evil.example" would be auto-linked by the operator's mail
# client right next to the real Approve link.
_NAME_PUNCTUATION = frozenset(" -'’")
# Hangul fillers are category "Lo" (letters) but render as nothing — a name made of them
# would show the operator a blank where the person's name should be.
_BLANK_LETTERS = frozenset("ᅟᅠㅤﾠ")
# Deliberately narrower than RFC 5322: no quoting, comments, display names, or anything a
# mail library could read as a second recipient. Google addresses always fit. The local
# part must start alphanumeric so the address can never look like a CLI option when the
# operator pastes `librarian access approve <email>` from a notice.
_EMAIL_RE = re.compile(
    r"[a-z0-9][a-z0-9._%+\-]*@[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+", re.ASCII
)


class InvalidNameError(ValueError):
    """The supplied name is empty, too long, or contains characters a name does not need."""


class InvalidEmailError(ValueError):
    """The address is not a plain single mailbox."""


def clean_name(raw: object) -> str:
    """Normalise one name field, or refuse it.

    Control and format characters (CR/LF, NUL, zero-width, bidi overrides) are stripped;
    whitespace runs collapse to one space; the result is NFC. What remains must be
    letters/marks plus space, hyphen, or apostrophe, contain at least one letter, and fit
    in ``MAX_NAME_LENGTH``.

    Args:
        raw: The submitted value.

    Returns:
        The cleaned name.

    Raises:
        InvalidNameError: The value cannot be a personal name under the rules above.
    """
    if not isinstance(raw, str):
        raise InvalidNameError("Name must be text.")
    # Bound the work before normalising: an oversized body must not buy CPU time.
    if len(raw) > MAX_NAME_LENGTH * 8:
        raise InvalidNameError(f"Names can be at most {MAX_NAME_LENGTH} characters.")
    spaced = "".join(" " if ch.isspace() else ch for ch in unicodedata.normalize("NFC", raw))
    kept = "".join(ch for ch in spaced if not unicodedata.category(ch).startswith("C"))
    # Re-normalise: removing a format character can leave a base letter next to a combining
    # mark that NFC would have composed, and one stored spelling per name is the point.
    name = unicodedata.normalize("NFC", " ".join(kept.split()))
    if not name:
        raise InvalidNameError("Please enter your name.")
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidNameError(f"Names can be at most {MAX_NAME_LENGTH} characters.")
    for ch in name:
        if ch in _NAME_PUNCTUATION:
            continue
        if ch in _BLANK_LETTERS:
            raise InvalidNameError("Names can only contain letters, spaces, hyphens, and apostrophes.")
        if unicodedata.category(ch)[0] not in ("L", "M"):
            raise InvalidNameError("Names can only contain letters, spaces, hyphens, and apostrophes.")
    if not any(unicodedata.category(ch).startswith("L") for ch in name):
        raise InvalidNameError("Please enter your name.")
    return name


def clean_email(raw: object) -> str:
    """Lowercase and strictly validate a single plain mailbox address.

    Args:
        raw: The address (from a verified identity token, or typed by the operator).

    Returns:
        The lowercased address.

    Raises:
        InvalidEmailError: Not exactly one plain ``local@domain.tld`` mailbox.
    """
    if not isinstance(raw, str):
        raise InvalidEmailError("not an email address")
    stripped = raw.strip()
    # ASCII check BEFORE lowercasing: str.lower() folds a few non-ASCII code points (e.g.
    # U+212A KELVIN SIGN → "k") into ASCII, which would let a look-alike address become a
    # different, valid one.
    if not stripped.isascii():
        raise InvalidEmailError("not a plain email address")
    email = stripped.lower()
    if len(email) > _MAX_EMAIL_LENGTH or _EMAIL_RE.fullmatch(email) is None:
        raise InvalidEmailError("not a plain email address")
    return email
