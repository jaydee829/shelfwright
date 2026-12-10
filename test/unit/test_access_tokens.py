"""Signed decision tokens (GH #165): the ONLY authority behind the operator's emailed
Approve/Decline links. Forgery, tamper, expiry and action-swap must all fail closed."""

import base64
import hashlib
import hmac
from uuid import UUID, uuid4

import pytest

from agentic_librarian.access import tokens

SECRET = "s" * 48
NOW = 1_800_000_000


def _mint(request_id: UUID | None = None, action: str = "approve", *, secret: str = SECRET, now: int = NOW) -> str:
    return tokens.sign(request_id or uuid4(), action, secret=secret, now=now)


@pytest.mark.parametrize("action", ["approve", "decline"])
def test_round_trip_returns_the_signed_request_and_action(action):
    rid = uuid4()
    token = _mint(rid, action)
    decision = tokens.verify(token, secret=SECRET, now=NOW + 60)
    assert decision.request_id == rid
    assert decision.action == action
    assert decision.expires_at == NOW + tokens.TOKEN_TTL_SECONDS


def test_sign_rejects_unknown_action():
    with pytest.raises(ValueError):
        tokens.sign(uuid4(), "delete", secret=SECRET, now=NOW)


@pytest.mark.parametrize("secret", ["", "   ", "short", "x" * 31])
def test_weak_or_missing_secret_is_unconfigured_for_sign_and_verify(secret):
    good = _mint()
    with pytest.raises(tokens.SigningNotConfiguredError):
        tokens.sign(uuid4(), "approve", secret=secret, now=NOW)
    with pytest.raises(tokens.SigningNotConfiguredError):
        tokens.verify(good, secret=secret, now=NOW)


def test_token_signed_with_another_secret_is_invalid():
    token = _mint(secret="a" * 48)
    with pytest.raises(tokens.InvalidTokenError):
        tokens.verify(token, secret="b" * 48, now=NOW)


def test_action_swap_invalidates_the_signature():
    """An approve link must not be editable into a decline link (or vice versa)."""
    token = _mint(action="decline")
    version, rid, action, exp, sig = token.split(".")
    assert action == "decline"
    swapped = ".".join([version, rid, "approve", exp, sig])
    with pytest.raises(tokens.InvalidTokenError):
        tokens.verify(swapped, secret=SECRET, now=NOW)


def test_request_id_swap_invalidates_the_signature():
    token = _mint()
    version, _rid, action, exp, sig = token.split(".")
    other = ".".join([version, uuid4().hex, action, exp, sig])
    with pytest.raises(tokens.InvalidTokenError):
        tokens.verify(other, secret=SECRET, now=NOW)


def test_extending_the_expiry_invalidates_the_signature():
    token = _mint()
    version, rid, action, exp, sig = token.split(".")
    extended = ".".join([version, rid, action, str(int(exp) + 10_000_000), sig])
    with pytest.raises(tokens.InvalidTokenError):
        tokens.verify(extended, secret=SECRET, now=NOW)


def test_expired_token_is_rejected_distinctly():
    token = _mint()
    with pytest.raises(tokens.ExpiredTokenError):
        tokens.verify(token, secret=SECRET, now=NOW + tokens.TOKEN_TTL_SECONDS + 1)
    # ExpiredTokenError is only ever raised for a GENUINE token: a forged "expired" token is
    # plain invalid, so the expiry message can't be used as a signature oracle.
    version, rid, action, exp, _sig = token.split(".")
    forged = ".".join([version, rid, action, exp, "A" * 43])
    with pytest.raises(tokens.InvalidTokenError) as exc:
        tokens.verify(forged, secret=SECRET, now=NOW + tokens.TOKEN_TTL_SECONDS + 1)
    assert not isinstance(exc.value, tokens.ExpiredTokenError)


def test_token_valid_through_its_last_second():
    token = _mint()
    assert tokens.verify(token, secret=SECRET, now=NOW + tokens.TOKEN_TTL_SECONDS).action == "approve"


@pytest.mark.parametrize(
    "garbage",
    [
        "",
        "v1",
        "....",
        "v1.x.approve.1.sig",
        "not-a-token",
        "v1." + "0" * 32 + ".approve.notanumber.sig",
        "a" * 5000,
        "v1.é.approve.1.sig",
    ],
)
def test_malformed_tokens_are_invalid_not_crashes(garbage):
    with pytest.raises(tokens.InvalidTokenError):
        tokens.verify(garbage, secret=SECRET, now=NOW)


def test_validly_signed_but_noncanonical_fields_are_rejected():
    """Defence in depth: even with the secret, only the exact canonical shape verifies —
    so there is exactly one token string per (request, action, expiry)."""

    def forge(payload: str) -> str:
        mac = hmac.new(SECRET.encode(), (tokens._DOMAIN + payload).encode(), hashlib.sha256).digest()
        return payload + "." + base64.urlsafe_b64encode(mac).rstrip(b"=").decode()

    rid = uuid4().hex
    assert tokens.verify(forge(f"v1.{rid}.approve.{NOW + 5}"), secret=SECRET, now=NOW).action == "approve"
    for payload in (
        f"v2.{rid}.approve.{NOW + 5}",
        f"v1.{rid.upper()}.approve.{NOW + 5}",
        f"v1.{rid}.APPROVE.{NOW + 5}",
        f"v1.{rid}.approve.+{NOW + 5}",
        f"v1.{rid}.approve.0{NOW + 5}",
    ):
        with pytest.raises(tokens.InvalidTokenError):
            tokens.verify(forge(payload), secret=SECRET, now=NOW)


def test_signature_comparison_is_constant_time(monkeypatch):
    """Pin the comparison primitive: a refactor to `==` would reintroduce a timing oracle."""
    calls = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(tokens.hmac, "compare_digest", spy)
    tokens.verify(_mint(), secret=SECRET, now=NOW)
    assert len(calls) == 1


def test_fingerprint_never_contains_the_signature():
    token = _mint()
    fp = tokens.fingerprint(token)
    assert token.rsplit(".", 1)[1] not in fp
    assert len(fp) <= 16
