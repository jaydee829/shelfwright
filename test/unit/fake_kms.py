"""A strict stand-in for Cloud KMS's `KeyManagementServiceClient`, for the key store's tests (GH #192, ADR-149).

Strict where the parked fake was not (it reversed the bytes and ignored the binding, so its tests passed without one):
a ciphertext is an opaque random token that remembers the plaintext, the crypto key and the additional authenticated
data it was sealed with, and decrypt refuses unless the request names the same key AND the same data, as KMS does. It
checks the request's CRC32C fields and fills the response's. `retry` and `timeout` are keyword-only with no default, and
asserted, so a call that drops `retry=None` (the client's own retries) or the deadline fails every test. Its errors quote the request, as a careless real error
might, so a test can show that nothing of them leaves the store.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from types import SimpleNamespace

import google_crc32c

from agentic_librarian.core.claude_keys import KMS_SECONDS


def _crc(data: bytes) -> int:
    return int(google_crc32c.value(data))


class _InterruptingResponse:
    """A decrypt response whose checksum, once its plaintext has been read, raises an interrupt (a cancellation that
    lands after the response has arrived)."""

    def __init__(self, plaintext: bytes) -> None:
        self.plaintext = plaintext

    @property
    def plaintext_crc32c(self) -> int:
        raise KeyboardInterrupt


class FakeKmsError(Exception):
    """What the fake raises for a refused request; its message quotes the request on purpose."""


@dataclass
class FakeKms:
    """Records every call; `sealed` maps a ciphertext token to what it was sealed with."""

    # Out of repr: the fake stands for Google's side, which holds what it sealed; a test's frame locals hold the fake.
    sealed: dict[bytes, tuple[bytes, str, bytes]] = field(default_factory=dict, repr=False)
    calls: list[tuple[str, dict]] = field(default_factory=list, repr=False)
    fail_with: BaseException | None = field(default=None, repr=False)
    # Damage a response field, to test the store's integrity checks.
    tamper: str | None = None

    def encrypt(self, *, request: dict, retry: object, timeout: float) -> SimpleNamespace:
        self.calls.append(("encrypt", dict(request)))
        assert retry is None and timeout == KMS_SECONDS
        if self.fail_with is not None:
            raise self.fail_with
        name, plaintext, aad = request["name"], request["plaintext"], request["additional_authenticated_data"]
        if request["plaintext_crc32c"] != _crc(plaintext) or request["additional_authenticated_data_crc32c"] != _crc(
            aad
        ):
            raise FakeKmsError(f"checksum mismatch for request {request!r}")
        token = os.urandom(48)
        self.sealed[token] = (plaintext, name, aad)
        response = SimpleNamespace(
            name=f"{name}/cryptoKeyVersions/1",
            ciphertext=token,
            ciphertext_crc32c=_crc(token),
            verified_plaintext_crc32c=True,
            verified_additional_authenticated_data_crc32c=True,
        )
        if self.tamper == "ciphertext_crc32c":
            response.ciphertext_crc32c += 1
        elif self.tamper == "verified_plaintext":
            response.verified_plaintext_crc32c = False
        elif self.tamper == "verified_aad":
            response.verified_additional_authenticated_data_crc32c = False
        elif self.tamper == "unset_ciphertext_crc32c":
            response.ciphertext_crc32c = None  # an unset wrapper field reads as None
        elif self.tamper == "name":
            response.name = "projects/p/locations/l/keyRings/r/cryptoKeys/other/cryptoKeyVersions/1"
        return response

    def decrypt(self, *, request: dict, retry: object, timeout: float) -> SimpleNamespace:
        self.calls.append(("decrypt", dict(request)))
        assert retry is None and timeout == KMS_SECONDS
        if self.fail_with is not None:
            raise self.fail_with
        ciphertext, aad = request["ciphertext"], request["additional_authenticated_data"]
        if request["ciphertext_crc32c"] != _crc(ciphertext) or request["additional_authenticated_data_crc32c"] != _crc(
            aad
        ):
            raise FakeKmsError(f"checksum mismatch for request {request!r}")
        found = self.sealed.get(ciphertext)
        if found is None:
            raise FakeKmsError(f"Decryption failed: the ciphertext is invalid. Request: {request!r}")
        plaintext, name, sealed_aad = found
        if request["name"] != name:
            raise FakeKmsError(f"Decryption failed: sealed by {name}, not {request['name']}; plaintext {plaintext!r}")
        if aad != sealed_aad:
            raise FakeKmsError(f"Decryption failed: additional authenticated data differs; plaintext {plaintext!r}")
        if self.tamper == "interrupt_after_response":
            return _InterruptingResponse(plaintext)
        response = SimpleNamespace(plaintext=plaintext, plaintext_crc32c=_crc(plaintext))
        if self.tamper == "plaintext_crc32c":
            response.plaintext_crc32c += 1
        elif self.tamper == "unset_plaintext_crc32c":
            response.plaintext_crc32c = None
        elif self.tamper == "non_utf8":
            response.plaintext = bytes([0xFF, 0xFE]) + plaintext
            response.plaintext_crc32c = _crc(response.plaintext)
        return response
