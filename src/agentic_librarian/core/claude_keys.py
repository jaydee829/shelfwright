"""The key store for a reader's own API key (GH #192 slice 1, ADR-149): Cloud KMS, bound to its reader and vendor.

Lifted from the parked key work (`feat/byok`, `core/byok.py`, PR #157), with what its review missed mended:

- **Bound to the row.** Every ciphertext is sealed with KMS's additional authenticated data naming the reader and the
  vendor (`binding`). KMS refuses to open it with any other, so a ciphertext copied onto another reader's row, or
  another vendor's, does not decrypt as theirs.
- **One KMS key for the life of the process.** The key's resource name is read from `KMS_KEY_NAME` once, when the store
  is first built, never per call; a row sealed with any other key name is refused before KMS is asked. (The parked code
  re-read the setting on every call so the service could be pointed at a new key, which the design forbids once rows
  exist. Rotating by key version is safe: the name stays.)
- **The plaintext never leaves as a `str`.** `decrypt` returns a `ReaderKey`, which prints as `ReaderKey(***)`, refuses
  pickling, copying and JSON, and gives its value only to `reveal()`, called where a client is built.
- **Errors carry nothing.** Every failure is a `KeyStoreError` with a fixed reason, raised outside any handler so it has
  no cause and no context, and from a frame whose locals hold the key only as a `ReaderKey`: the KMS request and
  response (which hold the plaintext) live in a helper that has returned by then. Logs name the reason and the
  exception's class, never its message.
- **Integrity.** CRC32C checksums go with each request and are checked on each response, as Google's samples do; a
  response that cannot be checked is `integrity`.
- **The KMS client's own logging.** Its gRPC interceptor would log whole requests and responses at DEBUG
  (`TRANSPORT_LOGGER`). The client's loggers are pinned to WARNING without propagation before it is built, and every
  call is refused (`logging_unsafe`) while `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` or `GRPC_TRACE` is set or any of them is
  enabled for DEBUG. Operator rule: never set either variable on the service.

Who may decrypt (spec "Security and privacy"): only the Claude web backend at the start of that reader's own turn, and
the key endpoints for that reader. `test_claude_keys.py` reads the source tree and fails if any other module names this
one. Jobs, enrichment, MCP tools and the eval never do. In this slice nothing imports it at all.

`google.cloud.kms` is imported only inside `_kms_client`, when the first real KMS call is made, so importing this module
loads no Google client; tests hand the store a fake client. Callers own their database sessions; this module has none.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, NoReturn
from uuid import UUID

logger = logging.getLogger(__name__)

KEY_NAME_SETTING = "KMS_KEY_NAME"
# Seconds for one KMS request. A turn waits on the decrypt, so a slow KMS must not hold it.
KMS_SECONDS = 5.0
# Longer than any Anthropic key; refuses a pasted page before it reaches KMS.
MAX_KEY_LENGTH = 512

# google-cloud-kms's generated gRPC transport attaches a `_LoggingClientInterceptor` to every channel. Per call, when
# its module logger is enabled for DEBUG, it serialises the whole request and response into a debug record: an
# encrypt's plaintext, a decrypt's plaintext. `google.api_core.client_logging.initialize_logging`, run when a client is
# built, gives the loggers named by `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` DEBUG and a stdout handler, but only loggers not
# configured already (a level, a handler, or propagate off). Read from the published source on 31 Dec 2026
# (transports/grpc.py, client.py, google/api_core/client_logging.py). These are the modules' `_LOGGER` names.
TRANSPORT_LOGGER = "google.cloud.kms_v1.services.key_management_service.transports.grpc"
KMS_LOGGERS = (
    TRANSPORT_LOGGER,
    "google.cloud.kms_v1.services.key_management_service.transports.grpc_asyncio",
    "google.cloud.kms_v1.services.key_management_service.transports.rest",
    "google.cloud.kms_v1.services.key_management_service.client",
)
LOGGING_SCOPE_SETTING = "GOOGLE_SDK_PYTHON_LOGGING_SCOPE"
# gRPC's own tracing: flags such as `secure_endpoint` ("Bytes flowing through encrypted channels"), `tcp` and
# `event_engine_endpoint_data` write a channel's bytes to stderr before TLS (grpc/grpc doc/trace_flags.md). gRPC reads
# it once per process, at the first `grpc_init` (Python: the first channel), and caches it (config_vars.cc, trace.cc).
GRPC_TRACE_SETTING = "GRPC_TRACE"

Reason = Literal["not_configured", "key_name_mismatch", "kms_failed", "integrity", "bad_input", "logging_unsafe"]

_VENDOR = re.compile(r"[a-z][a-z0-9_]{0,31}")
# projects/<p>/locations/<l>/keyRings/<r>/cryptoKeys/<k>: a crypto key, never one of its versions.
_KEY_NAME = re.compile(r"projects/[^/\s]+/locations/[^/\s]+/keyRings/[^/\s]+/cryptoKeys/[^/\s]+")


class ReaderKey:
    """A plaintext API key that does not print. The value is held in a slot (no `__dict__` to walk) and given only by
    `reveal()`."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value or len(value) > MAX_KEY_LENGTH:
            # The value itself is never in the message.
            raise ValueError("a reader key must be a non-empty string of at most 512 characters")
        object.__setattr__(self, "_value", value)

    def reveal(self) -> str:
        """The plaintext, for the one place a client is built with it. Never log, store or return it."""
        return object.__getattribute__(self, "_value")

    @property
    def hint(self) -> str:
        """The last four characters, the only part Settings shows back."""
        return self.reveal()[-4:]

    def __repr__(self) -> str:
        return "ReaderKey(***)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("a ReaderKey cannot be changed")

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        raise TypeError("a ReaderKey cannot be pickled")

    def __reduce__(self) -> NoReturn:
        raise TypeError("a ReaderKey cannot be pickled")

    def __copy__(self) -> NoReturn:
        raise TypeError("a ReaderKey cannot be copied")

    def __deepcopy__(self, memo: object) -> NoReturn:
        raise TypeError("a ReaderKey cannot be copied")

    def __getstate__(self) -> NoReturn:
        raise TypeError("a ReaderKey cannot be pickled")


class KeyStoreError(Exception):
    """The store could not seal or open a key. `reason` is one of `Reason`; the message is fixed and holds no key, no
    reader, no ciphertext and nothing KMS said."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(f"the key store could not complete the request ({reason})")
        self.reason: Reason = reason


@dataclass(frozen=True)
class Sealed:
    """A key as it is stored: the ciphertext and the name of the KMS key that sealed it.

    Attributes:
        ciphertext: KMS ciphertext, bound to the reader and vendor it was sealed for.
        kms_key_name: The crypto key's resource name, stored in `user_credentials.kms_key_name`.
    """

    ciphertext: bytes
    kms_key_name: str

    def __repr__(self) -> str:
        return f"Sealed(<{len(self.ciphertext)} bytes>, kms_key_name={self.kms_key_name!r})"


def binding(user_id: UUID, vendor: str) -> bytes:
    """The additional authenticated data a key is sealed with: its reader and vendor. Versioned, so a later change of
    shape cannot be read as this one.

    Raises:
        KeyStoreError: `bad_input` for a reader that is not a UUID or a vendor that is not a short lower-case word.
    """
    if not isinstance(user_id, UUID) or not isinstance(vendor, str) or not _VENDOR.fullmatch(vendor):
        _refuse("bad_input")
    return f"shelfwright/user_credentials/v1/{user_id}/{vendor}".encode()


def crc32c(data: bytes) -> int:
    """The CRC32C checksum KMS compares; `google_crc32c` is in the lock and imported only here."""
    import google_crc32c  # noqa: PLC0415 - only where a key is sealed or opened

    return int(google_crc32c.value(data))


class KeyStore:
    """Seals and opens reader keys with one KMS crypto key, fixed when the store is built.

    Args:
        kms_key_name: The crypto key's resource name (`projects/.../cryptoKeys/...`).
        client_factory: Builds the KMS client on first use; the default imports `google.cloud.kms`. Tests pass a fake.

    Raises:
        KeyStoreError: `not_configured` when the name is empty or not a crypto key's resource name.
    """

    def __init__(self, kms_key_name: str, *, client_factory: Callable[[], Any] | None = None) -> None:
        name = kms_key_name.strip() if isinstance(kms_key_name, str) else ""
        if not _KEY_NAME.fullmatch(name):
            _refuse("not_configured")
        self._key_name = name
        self._client_factory = client_factory or _kms_client
        self._client: Any = None
        self._lock = threading.Lock()

    @property
    def kms_key_name(self) -> str:
        return self._key_name

    def __repr__(self) -> str:
        return f"KeyStore(kms_key_name={self._key_name!r})"

    def _kms(self) -> Any:
        with self._lock:
            if self._client is None:
                # Before the client exists: the library's logging set-up skips a logger that already has a level or
                # does not propagate, so the pin holds whatever `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` asks for.
                pin_kms_loggers()
                self._client = self._client_factory()
            return self._client

    def seal(self, key: ReaderKey, *, user_id: UUID, vendor: str) -> Sealed:
        """Encrypts a reader's key for their row.

        Raises:
            KeyStoreError: `bad_input`, `logging_unsafe` (the KMS client could log the request; no call is made),
                `kms_failed` or `integrity`.
        """
        if not isinstance(key, ReaderKey):
            _refuse("bad_input")
        aad = binding(user_id, vendor)
        outcome = _encrypt(self, key, aad)
        if isinstance(outcome, str):
            _refuse(outcome)
        return Sealed(ciphertext=outcome, kms_key_name=self._key_name)

    def open(self, *, ciphertext: bytes, kms_key_name: str, user_id: UUID, vendor: str) -> ReaderKey:
        """Decrypts a row's key, for that row's reader and vendor only.

        Args:
            ciphertext: The row's `encrypted_key`.
            kms_key_name: The row's `kms_key_name`; a row sealed with another key is refused without asking KMS.
            user_id: The row's reader.
            vendor: The row's vendor.

        Raises:
            KeyStoreError: `key_name_mismatch`, `bad_input`, `logging_unsafe` (the KMS client could log the
                response; no call is made), `kms_failed` (KMS refused, which is what a binding that does not match
                looks like) or `integrity`.
        """
        if kms_key_name != self._key_name:
            logger.warning("key store: a row was sealed with another KMS key; refused")
            _refuse("key_name_mismatch")
        if not isinstance(ciphertext, bytes | bytearray | memoryview) or not ciphertext:
            _refuse("bad_input")
        aad = binding(user_id, vendor)
        outcome = _decrypt(self, bytes(ciphertext), aad)
        if isinstance(outcome, str):
            _refuse(outcome)
        return outcome


def _refuse(reason: Reason) -> NoReturn:
    raise KeyStoreError(reason)


def pin_kms_loggers() -> None:
    """Sets the KMS client's module loggers to WARNING with propagation off, so its interceptor never logs a request
    or response through them or their parents."""
    for name in KMS_LOGGERS:
        pinned = logging.getLogger(name)
        pinned.setLevel(logging.WARNING)
        pinned.propagate = False


_pinned = False
_pin_lock = threading.Lock()


def logging_unsafe_after_pin() -> bool:
    """`logging_unsafe()`, after pinning the KMS client's loggers once for the process: the one call for any caller that
    asks before a client has been built (the key endpoints' pre-check; a turn in slice 3). Asking alone would refuse
    every call in a fresh process whose root logger is at DEBUG: the unpinned loggers inherit it. Pinned only the
    first time, so a logger an operator sets to DEBUG later still refuses."""
    global _pinned
    with _pin_lock:
        if not _pinned:
            pin_kms_loggers()
            _pinned = True
    return logging_unsafe()


def logging_unsafe() -> bool:
    """Whether a KMS call now could put the key in a log: the logging-scope setting or gRPC's tracing is set, or any of
    the client's loggers is enabled for DEBUG (the interceptor's own test, `isEnabledFor(DEBUG)` on its module logger,
    which reads the parents' levels when its own is unset). Checked before every call; the store fails closed.

    It reads the process environment now. gRPC read `GRPC_TRACE` once, at the process's first channel (possibly another
    client's, before any key call), so a value present then and removed from the environment since is not seen."""
    if os.environ.get(LOGGING_SCOPE_SETTING, "").strip() or os.environ.get(GRPC_TRACE_SETTING, "").strip():
        return True
    return any(logging.getLogger(name).isEnabledFor(logging.DEBUG) for name in KMS_LOGGERS)


def _encrypt(store: KeyStore, key: ReaderKey, aad: bytes) -> bytes | Reason:
    """The KMS encrypt call. The plaintext and the response are locals of this frame alone, cleared in `finally` (so a
    cancellation that leaves through here holds neither); an error is turned into a reason here and dropped, so
    nothing raised past it can reach them."""
    plaintext: bytes | None = None
    response: Any = None
    try:
        try:
            client = store._kms()
            if logging_unsafe():
                logger.warning("key store: the KMS client's logging could record keys; refused without a call")
                return "logging_unsafe"
            plaintext = key.reveal().encode("utf-8")
            response = client.encrypt(
                request={
                    "name": store.kms_key_name,
                    "plaintext": plaintext,
                    "plaintext_crc32c": crc32c(plaintext),
                    "additional_authenticated_data": aad,
                    "additional_authenticated_data_crc32c": crc32c(aad),
                },
                retry=None,
                timeout=KMS_SECONDS,
            )
        except Exception as error:  # noqa: BLE001 - one fixed reason; the error, which may quote the request, is dropped
            logger.warning("key store: KMS encrypt failed (%s)", type(error).__name__)
            return "kms_failed"
        try:
            ciphertext = bytes(response.ciphertext)
            ok = (
                response.verified_plaintext_crc32c is True
                and response.verified_additional_authenticated_data_crc32c is True
                and response.ciphertext_crc32c is not None
                and int(response.ciphertext_crc32c) == crc32c(ciphertext)
                and str(response.name).startswith(store.kms_key_name + "/cryptoKeyVersions/")
            )
        except Exception as error:  # noqa: BLE001 - a response we cannot check is refused, closed
            logger.warning("key store: KMS encrypt response could not be checked (%s)", type(error).__name__)
            ok = False
        if not ok:
            logger.warning("key store: KMS encrypt response failed its integrity checks")
            return "integrity"
        return ciphertext
    finally:
        plaintext = None
        response = None


def _decrypt(store: KeyStore, ciphertext: bytes, aad: bytes) -> ReaderKey | Reason:
    """The KMS decrypt call; as `_encrypt`, nothing of the response leaves this frame but a `ReaderKey`."""
    plaintext: bytes | None = None
    response: Any = None
    try:
        try:
            client = store._kms()
            if logging_unsafe():
                logger.warning("key store: the KMS client's logging could record keys; refused without a call")
                return "logging_unsafe"
            response = client.decrypt(
                request={
                    "name": store.kms_key_name,
                    "ciphertext": ciphertext,
                    "ciphertext_crc32c": crc32c(ciphertext),
                    "additional_authenticated_data": aad,
                    "additional_authenticated_data_crc32c": crc32c(aad),
                },
                retry=None,
                timeout=KMS_SECONDS,
            )
        except Exception as error:  # noqa: BLE001 - as in _encrypt
            logger.warning("key store: KMS decrypt failed (%s)", type(error).__name__)
            return "kms_failed"
        key: ReaderKey | None = None
        try:
            plaintext = bytes(response.plaintext)
            if response.plaintext_crc32c is not None and int(response.plaintext_crc32c) == crc32c(plaintext):
                key = ReaderKey(plaintext.decode("utf-8"))
        except Exception as error:  # noqa: BLE001 - not UTF-8, not a key, or no checksum: refused, closed
            logger.warning("key store: KMS decrypt response could not be checked (%s)", type(error).__name__)
        if key is None:
            logger.warning("key store: KMS decrypt response failed its integrity check")
            return "integrity"
        return key
    finally:
        plaintext = None
        response = None


def _kms_client() -> Any:
    """The real KMS client, imported here only (the package is not loaded by importing this module)."""
    from google.cloud import kms  # noqa: PLC0415 - only where KMS is used

    return kms.KeyManagementServiceClient()


_store: KeyStore | None = None
_store_lock = threading.Lock()


def default_store() -> KeyStore:
    """The process's store, built on first use from `KMS_KEY_NAME` and kept for the life of the process.

    Raises:
        KeyStoreError: `not_configured` when `KMS_KEY_NAME` is unset or not a crypto key's resource name.
    """
    global _store
    with _store_lock:
        if _store is None:
            _store = KeyStore(os.environ.get(KEY_NAME_SETTING, ""))
        return _store


def set_default_store(store: KeyStore | None) -> None:
    """Test seam: replace the process's store, or None to build it again from the environment on next use."""
    global _store
    with _store_lock:
        _store = store
