"""Signed, expiring, action-bound decision tokens (GH #165, ADR-065).

A token is the ONLY authority behind an emailed Approve/Decline link — the operator has
no Firebase session when they tap it on a phone — so everything that decides what the
link may do (which request, which action, until when) is inside the signed payload and
nothing is taken from anywhere else in the request.

Format: ``v1.<request id, 32 lowercase hex>.<approve|decline>.<expiry unix seconds>.<sig>``
where ``sig`` is unpadded base64url HMAC-SHA256 over a domain-separation prefix plus the
exact preceding text. Stdlib only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
from typing import NamedTuple
from uuid import UUID

ACTIONS = ("approve", "decline")
TOKEN_TTL_SECONDS = 7 * 24 * 3600
# Below this the secret is treated as absent: an empty or accidentally-short env value must
# turn the feature OFF, never produce guessable links.
MIN_SECRET_LENGTH = 32
_MAX_TOKEN_LENGTH = 200
# Domain separation: this secret must never yield a signature that is meaningful anywhere
# else, even if it is one day reused for another purpose.
_DOMAIN = "shelfwright/access-request-decision/"
_PAYLOAD_RE = re.compile(r"v1\.([0-9a-f]{32})\.(approve|decline)\.([1-9][0-9]{0,11})")


class SigningNotConfiguredError(RuntimeError):
    """No usable signing secret — decision links are switched off (fail closed)."""


class InvalidTokenError(ValueError):
    """Malformed, forged, or tampered token."""


class ExpiredTokenError(InvalidTokenError):
    """Genuine token past its expiry. Only raised after the signature verified."""


class Decision(NamedTuple):
    """What a verified token authorises — and nothing else does."""

    request_id: UUID
    action: str
    expires_at: int


def _key(secret: str | None) -> bytes:
    cleaned = (secret or "").strip()
    if len(cleaned) < MIN_SECRET_LENGTH:
        raise SigningNotConfiguredError("access-request signing secret is missing or too short")
    return cleaned.encode("utf-8")


def is_configured(secret: str | None) -> bool:
    """Whether ``secret`` is usable for signing (present and long enough)."""
    try:
        _key(secret)
    except SigningNotConfiguredError:
        return False
    return True


def _signature(key: bytes, payload: str) -> str:
    mac = hmac.new(key, (_DOMAIN + payload).encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def sign(request_id: UUID, action: str, *, secret: str | None, now: int | None = None) -> str:
    """Mint a decision token.

    Args:
        request_id: The access request the link decides.
        action: ``"approve"`` or ``"decline"``.
        secret: The signing secret (``ACCESS_REQUEST_SIGNING_SECRET``).
        now: Unix time override for tests.

    Returns:
        The URL-safe token string.

    Raises:
        SigningNotConfiguredError: The secret is missing or shorter than the minimum.
        ValueError: ``action`` is not a known action.
    """
    key = _key(secret)
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    expires_at = int(time.time() if now is None else now) + TOKEN_TTL_SECONDS
    payload = f"v1.{request_id.hex}.{action}.{expires_at}"
    return f"{payload}.{_signature(key, payload)}"


def verify(token: str, *, secret: str | None, now: int | None = None) -> Decision:
    """Verify a decision token and return what it authorises.

    Args:
        token: The token from the link.
        secret: The signing secret.
        now: Unix time override for tests.

    Returns:
        The request id, action and expiry the token was signed for.

    Raises:
        SigningNotConfiguredError: The secret is missing or too short.
        ExpiredTokenError: The signature is genuine but the token has expired.
        InvalidTokenError: Anything else — malformed, forged, tampered.
    """
    key = _key(secret)
    if not isinstance(token, str) or len(token) > _MAX_TOKEN_LENGTH or not token.isascii():
        raise InvalidTokenError("malformed token")
    payload, sep, supplied = token.rpartition(".")
    if not sep:
        raise InvalidTokenError("malformed token")
    # Signature first, over the bytes as received: no field is interpreted until the whole
    # payload is known to be ours, and the comparison is constant-time.
    if not hmac.compare_digest(_signature(key, payload).encode("ascii"), supplied.encode("ascii")):
        raise InvalidTokenError("bad signature")
    match = _PAYLOAD_RE.fullmatch(payload)
    if match is None:
        raise InvalidTokenError("malformed token")
    expires_at = int(match.group(3))
    if int(time.time() if now is None else now) > expires_at:
        raise ExpiredTokenError("token expired")
    return Decision(request_id=UUID(hex=match.group(1)), action=match.group(2), expires_at=expires_at)


def fingerprint(token: str) -> str:
    """A short, non-reversible label for logs — full tokens are bearer credentials and
    must never be logged."""
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()[:12]
