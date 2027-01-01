"""The key store for a reader's own key (GH #192 slice 1, ADR-149), on a strict fake KMS.

What it must do: seal a key bound to its reader and vendor, open it only for that row, refuse a row sealed with another
KMS key without asking KMS, and let nothing of the key reach a log, an error, a frame an error reporter could render,
or a printed object. The fake (`fake_kms.py`) refuses a decrypt whose key or binding differs, as KMS does, so the
binding tests fail if the binding is missing. The real `google-cloud-kms` is not installed on the build host; the one
test that needs it (`test_the_requests_and_responses_have_the_fields_the_store_uses_and_the_pinned_loggers_exist`)
runs in CI.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import copy
import json
import logging
import os
import pickle
import subprocess
import sys
import traceback
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentic_librarian.core import claude_keys
from agentic_librarian.core.claude_keys import KeyStore, KeyStoreError, ReaderKey, Sealed
from test.unit.fake_kms import FakeKms, FakeKmsError

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"

KEY_NAME = "projects/test-project/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys"
OTHER_KEY_NAME = "projects/test-project/locations/us-central1/keyRings/librarian/cryptoKeys/another-key"
# A made-up key: never a real one. The tests search for it, and for its body without the prefix, everywhere.
CANARY = "sk-ant-api03-CANARY-made-up-not-a-key-7Hq2xZ"
CANARY_MARK = "CANARY-made-up-not-a-key"
READER = UUID("11111111-2222-4333-8444-555555555555")
OTHER_READER = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")


@pytest.fixture
def kms() -> FakeKms:
    return FakeKms()


@pytest.fixture
def store(kms: FakeKms) -> KeyStore:
    return KeyStore(KEY_NAME, client_factory=lambda: kms)


@pytest.fixture(autouse=True)
def _debug_everywhere(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch):
    """The root logger at DEBUG for every test, so the round trips also show the pin beating a DEBUG root. The KMS
    loggers' own settings are restored afterwards, and the logging-scope setting is cleared."""
    monkeypatch.delenv(claude_keys.LOGGING_SCOPE_SETTING, raising=False)
    monkeypatch.delenv("GRPC_TRACE", raising=False)
    names = (*claude_keys.KMS_LOGGERS, "google", "google.cloud")
    saved = {name: (logging.getLogger(name).level, logging.getLogger(name).propagate) for name in names}
    caplog.set_level(logging.DEBUG)
    yield
    for name, (level, propagate) in saved.items():
        logging.getLogger(name).setLevel(level)
        logging.getLogger(name).propagate = propagate


def _seal(store: KeyStore, user_id: UUID = READER, vendor: str = "anthropic") -> Sealed:
    return store.seal(ReaderKey(CANARY), user_id=user_id, vendor=vendor)


# --- What an error reporter could reach (the walk of test_claude_client.py, without the SDK's types) ---------------


def _walk(error: BaseException, *, depth: int = 6, skip_frames_in: str | None = None) -> list[object]:
    """Every object reachable from an error through its attributes, args, cause and context, and the locals of its
    traceback frames, to `depth` hops. A `ReaderKey` is entered like anything else: its slot is not in `vars`. The fake
    KMS is not entered: it stands for Google's side."""
    seen: dict[int, object] = {}
    todo: list[tuple[object, int]] = [(error, 0)]
    while todo:
        found, hops = todo.pop()
        if id(found) in seen or hops > depth:
            continue
        seen[id(found)] = found
        if isinstance(found, FakeKms):
            continue  # KMS itself holds the plaintext it sealed, by design; the walk is about what our side keeps
        nxt: list[object] = []
        if isinstance(found, BaseException):
            nxt += [found.__cause__, found.__context__, *found.args]
            tb = found.__traceback__
            while tb is not None:
                if skip_frames_in is None or not tb.tb_frame.f_code.co_filename.endswith(skip_frames_in):
                    nxt += list(tb.tb_frame.f_locals.values())
                tb = tb.tb_next
        if isinstance(found, dict):
            nxt += list(found.values())
        elif isinstance(found, list | tuple | set | frozenset):
            nxt += list(found)
        elif hasattr(found, "__dict__") and not isinstance(found, type):
            with contextlib.suppress(TypeError):
                nxt += list(vars(found).values())
        todo += [(item, hops + 1) for item in nxt if item is not None]
    return list(seen.values())


def _rendered(error: BaseException) -> str:
    return "\n".join(
        [
            str(error),
            repr(error),
            "".join(traceback.format_exception(error)),
            "".join(traceback.TracebackException.from_exception(error, capture_locals=True).format()),
        ]
    )


def _holds_canary(found: object) -> bool:
    if isinstance(found, str):
        return CANARY_MARK in found
    if isinstance(found, bytes | bytearray):
        return CANARY_MARK.encode() in bytes(found)
    return False


def _assert_leaks_nothing(error: BaseException, caplog: pytest.LogCaptureFixture, capsys) -> None:
    assert isinstance(error, KeyStoreError)
    assert error.__cause__ is None and error.__context__ is None
    assert CANARY_MARK not in _rendered(error)
    assert not [found for found in _walk(error) if _holds_canary(found) or isinstance(found, FakeKmsError)]
    assert CANARY_MARK not in caplog.text
    out, err = capsys.readouterr()
    assert CANARY_MARK not in out and CANARY_MARK not in err


# --- 1. Sealing and opening ----------------------------------------------------------------------------------------


def test_a_sealed_key_opens_for_its_own_row(store: KeyStore, kms: FakeKms) -> None:
    sealed = _seal(store)

    opened = store.open(
        ciphertext=sealed.ciphertext, kms_key_name=sealed.kms_key_name, user_id=READER, vendor="anthropic"
    )

    assert opened.reveal() == CANARY
    assert sealed.kms_key_name == KEY_NAME
    assert CANARY_MARK.encode() not in sealed.ciphertext
    assert [name for name, _ in kms.calls] == ["encrypt", "decrypt"]
    # The binding names the reader and the vendor, and goes with both calls.
    expected = f"shelfwright/user_credentials/v1/{READER}/anthropic".encode()
    assert all(request["additional_authenticated_data"] == expected for _, request in kms.calls)
    assert all(request["name"] == KEY_NAME for _, request in kms.calls)


def test_a_row_copied_to_another_reader_does_not_decrypt(store: KeyStore, kms: FakeKms, caplog, capsys) -> None:
    sealed = _seal(store)

    with pytest.raises(KeyStoreError) as caught:
        store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=OTHER_READER, vendor="anthropic")

    assert caught.value.reason == "kms_failed"
    assert kms.calls[-1][0] == "decrypt"  # KMS itself refused: the binding is what failed
    _assert_leaks_nothing(caught.value, caplog, capsys)


def test_a_row_copied_to_another_vendor_does_not_decrypt(store: KeyStore, kms: FakeKms, caplog, capsys) -> None:
    sealed = _seal(store)

    with pytest.raises(KeyStoreError) as caught:
        store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="gemini")

    assert caught.value.reason == "kms_failed"
    assert kms.calls[-1][0] == "decrypt"
    _assert_leaks_nothing(caught.value, caplog, capsys)


def test_a_row_sealed_with_another_kms_key_is_refused_without_asking_kms(store: KeyStore, kms: FakeKms, caplog) -> None:
    sealed = _seal(store)
    calls = len(kms.calls)

    with pytest.raises(KeyStoreError) as caught:
        store.open(ciphertext=sealed.ciphertext, kms_key_name=OTHER_KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "key_name_mismatch"
    assert len(kms.calls) == calls
    assert "another KMS key" in caplog.text and OTHER_KEY_NAME not in caplog.text


def test_a_store_on_another_kms_key_cannot_open_a_row_even_when_the_row_claims_its_key(
    kms: FakeKms, caplog, capsys
) -> None:
    """The row's `kms_key_name` rewritten to match the store: KMS still refuses, because the ciphertext was sealed by
    another key."""
    sealed = _seal(KeyStore(KEY_NAME, client_factory=lambda: kms))
    other = KeyStore(OTHER_KEY_NAME, client_factory=lambda: kms)

    with pytest.raises(KeyStoreError) as caught:
        other.open(ciphertext=sealed.ciphertext, kms_key_name=OTHER_KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "kms_failed"
    _assert_leaks_nothing(caught.value, caplog, capsys)


def test_the_binding_is_versioned_and_refuses_an_ambiguous_vendor_or_reader() -> None:
    assert claude_keys.binding(READER, "anthropic") == f"shelfwright/user_credentials/v1/{READER}/anthropic".encode()
    for vendor in ("", "Anthropic", "anthropic/x", "a b", "x" * 40, None):
        with pytest.raises(KeyStoreError) as caught:
            claude_keys.binding(READER, vendor)  # type: ignore[arg-type]
        assert caught.value.reason == "bad_input"
    with pytest.raises(KeyStoreError):
        claude_keys.binding(str(READER), "anthropic")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "tamper, call",
    [
        ("ciphertext_crc32c", "seal"),
        ("verified_plaintext", "seal"),
        ("verified_aad", "seal"),
        ("name", "seal"),
        ("unset_ciphertext_crc32c", "seal"),
        ("plaintext_crc32c", "open"),
        ("unset_plaintext_crc32c", "open"),
        ("non_utf8", "open"),
    ],
)
def test_a_response_that_fails_its_integrity_check_is_refused(
    kms: FakeKms, store: KeyStore, tamper, call, caplog, capsys
) -> None:
    sealed = _seal(store) if call == "open" else None
    kms.tamper = tamper

    with pytest.raises(KeyStoreError) as caught:
        if call == "seal":
            _seal(store)
        else:
            store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "integrity"
    _assert_leaks_nothing(caught.value, caplog, capsys)


@pytest.mark.parametrize("call", ["seal", "open"])
def test_a_kms_error_that_quotes_the_request_leaves_nothing_behind(
    kms: FakeKms, store: KeyStore, call, caplog, capsys
) -> None:
    sealed = _seal(store)
    kms.fail_with = FakeKmsError(f"PERMISSION_DENIED on request plaintext={CANARY!r}")

    with pytest.raises(KeyStoreError) as caught:
        if call == "seal":
            _seal(store)
        else:
            store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "kms_failed"
    assert "FakeKmsError" in caplog.text  # the class is logged, its message never
    _assert_leaks_nothing(caught.value, caplog, capsys)


def test_a_client_that_cannot_be_built_is_a_kms_failure(caplog, capsys) -> None:
    def broken():
        raise ImportError(f"no module named google.cloud.kms ({CANARY})")

    store = KeyStore(KEY_NAME, client_factory=broken)

    with pytest.raises(KeyStoreError) as caught:
        _seal(store)

    assert caught.value.reason == "kms_failed"
    _assert_leaks_nothing(caught.value, caplog, capsys)


def test_seal_takes_only_a_reader_key(store: KeyStore, kms: FakeKms) -> None:
    with pytest.raises(KeyStoreError) as caught:
        store.seal(CANARY, user_id=READER, vendor="anthropic")  # type: ignore[arg-type]
    assert caught.value.reason == "bad_input" and kms.calls == []
    # The caller's own frame holds the plain string it passed; the error itself carries nothing of it.
    assert CANARY_MARK not in str(caught.value) + repr(caught.value) + repr(caught.value.args)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


@pytest.mark.parametrize("ciphertext", [b"", "text", None])
def test_open_refuses_what_is_not_ciphertext_without_asking_kms(store: KeyStore, kms: FakeKms, ciphertext) -> None:
    with pytest.raises(KeyStoreError) as caught:
        store.open(ciphertext=ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")  # type: ignore[arg-type]
    assert caught.value.reason == "bad_input" and kms.calls == []


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, asyncio.CancelledError], ids=["keyboard", "cancelled"])
@pytest.mark.parametrize("call", ["seal", "open"])
def test_an_interrupt_during_the_kms_call_leaves_no_plaintext_in_our_frames(
    store: KeyStore, kms: FakeKms, interrupt, call
) -> None:
    """A `BaseException` is not caught by the store, so it leaves through the helper's frame. Our frames (the helper,
    `seal`/`open`, the test) must hold no plaintext once it has; the fake's own frame is skipped, as Google's library
    frames would be: they hold the request by nature (a residual of ADR-149)."""
    sealed = _seal(store)
    kms.fail_with = interrupt()

    with pytest.raises(interrupt) as caught:
        if call == "seal":
            _seal(store)
        else:
            store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    frames = []
    tb = caught.value.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame.f_code.co_name)
        tb = tb.tb_next
    assert ("_encrypt" if call == "seal" else "_decrypt") in frames  # the helper's frame is there to look at
    held = [found for found in _walk(caught.value, skip_frames_in="fake_kms.py") if _holds_canary(found)]
    assert held == []


def test_an_interrupt_after_the_decrypt_response_arrived_leaves_no_plaintext_in_our_frames(
    store: KeyStore, kms: FakeKms
) -> None:
    """The response is in hand and its plaintext read into `_decrypt`'s locals when the interrupt comes (raised while
    its checksum is read): only the helper's `finally` clears them."""
    sealed = _seal(store)
    kms.tamper = "interrupt_after_response"

    with pytest.raises(KeyboardInterrupt) as caught:
        store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    frames = []
    tb = caught.value.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame.f_code.co_name)
        tb = tb.tb_next
    assert "_decrypt" in frames
    held = [found for found in _walk(caught.value, skip_frames_in="fake_kms.py") if _holds_canary(found)]
    assert held == []


# --- 1b. The KMS client's own logging --------------------------------------------------------------------------
# google-cloud-kms's gRPC transport logs the whole request and response (an encrypt's plaintext, a decrypt's plaintext)
# when its module logger is enabled for DEBUG; `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` makes the library switch that on
# (google/api_core/client_logging.py). These tests prove the store's own pin and guard on a fake client: the real
# interceptor is not exercised locally (the package is not installed here); the CI-only shape test checks that the
# logger names the store pins are the real transport's.


def test_building_the_client_pins_the_kms_loggers_to_warning_without_propagation(store: KeyStore) -> None:
    _seal(store)  # builds the client

    for name in claude_keys.KMS_LOGGERS:
        logger = logging.getLogger(name)
        assert logger.level == logging.WARNING and logger.propagate is False, name
        assert not logger.isEnabledFor(logging.DEBUG), name  # with the root logger at DEBUG (the autouse fixture)


@pytest.mark.parametrize("logger_name", [claude_keys.TRANSPORT_LOGGER, "google", "google.cloud"])
@pytest.mark.parametrize("call", ["seal", "open"])
def test_a_kms_logger_enabled_for_debug_after_the_store_is_built_refuses_without_a_kms_call(
    store: KeyStore, kms: FakeKms, logger_name: str, call: str, caplog, capsys
) -> None:
    """Our guard, measured on a fake client: the transport's logger set to DEBUG, or its pin undone and a parent at
    DEBUG, and neither call reaches KMS. Not proven here: that the real interceptor would have logged."""
    sealed = _seal(store)
    calls = len(kms.calls)
    if logger_name != claude_keys.TRANSPORT_LOGGER:
        logging.getLogger(claude_keys.TRANSPORT_LOGGER).setLevel(logging.NOTSET)
    logging.getLogger(logger_name).setLevel(logging.DEBUG)

    with pytest.raises(KeyStoreError) as caught:
        if call == "seal":
            _seal(store)
        else:
            store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "logging_unsafe"
    assert len(kms.calls) == calls
    _assert_leaks_nothing(caught.value, caplog, capsys)


@pytest.mark.parametrize("call", ["seal", "open"])
def test_the_logging_scope_setting_at_build_time_refuses_every_call_without_a_kms_call(
    kms: FakeKms, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    """`GOOGLE_SDK_PYTHON_LOGGING_SCOPE` set when the store is built: every call refuses, fail closed, whatever the
    loggers say. Measured on a fake client; the library's own reaction to the setting is not exercised here."""
    monkeypatch.setenv(claude_keys.LOGGING_SCOPE_SETTING, "google")
    store = KeyStore(KEY_NAME, client_factory=lambda: kms)

    with pytest.raises(KeyStoreError) as caught:
        if call == "seal":
            _seal(store)
        else:
            store.open(ciphertext=b"\x00opaque", kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "logging_unsafe"
    assert kms.calls == []


def test_the_logging_scope_setting_after_the_store_is_built_refuses_too(
    store: KeyStore, kms: FakeKms, monkeypatch
) -> None:
    sealed = _seal(store)
    monkeypatch.setenv(claude_keys.LOGGING_SCOPE_SETTING, "google.cloud.kms_v1")

    with pytest.raises(KeyStoreError) as caught:
        store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "logging_unsafe" and len(kms.calls) == 1


@pytest.mark.parametrize("value", ["secure_endpoint", "tcp,event_engine_endpoint_data", "all", " api "])
@pytest.mark.parametrize("call", ["seal", "open"])
def test_grpc_tracing_in_the_environment_refuses_every_call_without_a_kms_call(
    store: KeyStore, kms: FakeKms, monkeypatch: pytest.MonkeyPatch, call: str, value: str
) -> None:
    """`GRPC_TRACE` flags such as `secure_endpoint` and `tcp` dump the bytes of a channel before TLS: an encrypt's
    request and a decrypt's response. Measured on a fake client: gRPC's own tracing is not exercised here."""
    sealed = _seal(store)
    calls = len(kms.calls)
    monkeypatch.setenv(claude_keys.GRPC_TRACE_SETTING, value)

    with pytest.raises(KeyStoreError) as caught:
        if call == "seal":
            _seal(store)
        else:
            store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")

    assert caught.value.reason == "logging_unsafe"
    assert len(kms.calls) == calls


def test_a_blank_grpc_trace_is_not_tracing(store: KeyStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(claude_keys.GRPC_TRACE_SETTING, "  ")
    sealed = _seal(store)
    assert store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")


# --- 2. The KMS key: fixed when the store is built ----------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["", "   ", None, "librarian/reader-keys", f"{KEY_NAME}/cryptoKeyVersions/1", f"{KEY_NAME} extra", "projects//x"],
)
def test_a_store_needs_a_crypto_keys_resource_name(name) -> None:
    with pytest.raises(KeyStoreError) as caught:
        KeyStore(name)  # type: ignore[arg-type]
    assert caught.value.reason == "not_configured"


def test_the_default_store_reads_the_setting_once_for_the_life_of_the_process(monkeypatch) -> None:
    claude_keys.set_default_store(None)
    try:
        monkeypatch.setenv(claude_keys.KEY_NAME_SETTING, f"  {KEY_NAME}\n")
        first = claude_keys.default_store()
        monkeypatch.setenv(claude_keys.KEY_NAME_SETTING, OTHER_KEY_NAME)

        assert claude_keys.default_store() is first
        assert first.kms_key_name == KEY_NAME
    finally:
        claude_keys.set_default_store(None)


def test_the_default_store_is_not_configured_without_the_setting(monkeypatch) -> None:
    claude_keys.set_default_store(None)
    try:
        monkeypatch.delenv(claude_keys.KEY_NAME_SETTING, raising=False)
        with pytest.raises(KeyStoreError) as caught:
            claude_keys.default_store()
        assert caught.value.reason == "not_configured"
    finally:
        claude_keys.set_default_store(None)


def test_the_client_is_built_once_and_only_when_first_used(kms: FakeKms) -> None:
    built: list[FakeKms] = []

    def factory() -> FakeKms:
        built.append(kms)
        return kms

    store = KeyStore(KEY_NAME, client_factory=factory)
    assert built == []
    sealed = _seal(store)
    store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic")
    assert len(built) == 1


# --- 3. The secret type ----------------------------------------------------------------------------------------------


def test_a_reader_key_prints_as_stars_however_it_is_printed(caplog) -> None:
    key = ReaderKey(CANARY)
    logging.getLogger("test.claude_keys").warning("key %s %r", key, key)
    logging.getLogger("test.claude_keys").warning(key)
    printed = [repr(key), str(key), f"{key}", f"{key!r}", f"{key:>40}", "%s" % (key,), "{}".format(key), str([key])]  # noqa: UP031, UP032 - each way of printing

    assert all(CANARY_MARK not in text for text in printed)
    assert all("***" in text for text in printed)
    assert CANARY_MARK not in caplog.text
    assert key.reveal() == CANARY and key.hint == CANARY[-4:]


def test_a_reader_key_refuses_pickling_copying_json_and_change() -> None:
    key = ReaderKey(CANARY)
    for attempt in (
        lambda: pickle.dumps(key),
        lambda: copy.copy(key),
        lambda: copy.deepcopy(key),
        lambda: json.dumps(key),
        lambda: json.dumps({"key": key}),
    ):
        with pytest.raises(TypeError) as caught:
            attempt()
        assert CANARY_MARK not in _rendered(caught.value)
    with pytest.raises(AttributeError):
        key._value = "x"  # type: ignore[misc]
    with pytest.raises(TypeError):
        vars(key)  # no __dict__ to walk
    assert key.reveal() == CANARY


@pytest.mark.parametrize("value", ["", None, b"bytes", "x" * (claude_keys.MAX_KEY_LENGTH + 1)])
def test_a_reader_key_refuses_what_is_not_a_key_without_quoting_it(value) -> None:
    with pytest.raises(ValueError) as caught:
        ReaderKey(value)  # type: ignore[arg-type]
    assert "xxxx" not in str(caught.value)


def test_a_reader_key_takes_exactly_up_to_512_characters() -> None:
    assert claude_keys.MAX_KEY_LENGTH == 512
    assert ReaderKey("k" * 512).reveal() == "k" * 512
    assert ReaderKey("k").reveal() == "k"
    with pytest.raises(ValueError):
        ReaderKey("k" * 513)


def test_sealed_and_the_store_print_no_ciphertext(store: KeyStore) -> None:
    sealed = _seal(store)
    assert repr(sealed) == f"Sealed(<{len(sealed.ciphertext)} bytes>, kms_key_name={KEY_NAME!r})"
    assert repr(store) == f"KeyStore(kms_key_name={KEY_NAME!r})"


# --- 4. Where it may be used, and that nothing loads it yet ------------------------------------------------------

# The modules that may name the key store: the Claude web backend (a reader's turn, S3), the key endpoints (S2) and the
# key check, which takes a `ReaderKey` (S2; it never opens one). A module outside this set that names it fails here.
MAY_IMPORT = frozenset(
    {
        "src/agentic_librarian/agents/claude_chat.py",
        "src/agentic_librarian/api/claude_key.py",
        "src/agentic_librarian/agents/claude_key_check.py",
    }
)
# Who names it today (slice 3): the endpoints, the check, and the chat backend (a reader's own turn opens the key).
NAMING_NOW = [
    "src/agentic_librarian/agents/claude_chat.py",
    "src/agentic_librarian/agents/claude_key_check.py",
    "src/agentic_librarian/api/claude_key.py",
]
TARGET = "agentic_librarian.core.claude_keys"
# What the pin reads: the package, the operator scripts and the migrations. Tests are not read (they must name it).
SCANNED = (SRC / "agentic_librarian", REPO / "scripts", REPO / "alembic")


def _docstrings(tree: ast.AST) -> set[int]:
    """The string constants that are docstrings (prose, never an import)."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def _resolve(node: ast.ImportFrom, package: str) -> str:
    """The absolute module an `ImportFrom` names, relative ones resolved against the file's package."""
    if not node.level:
        return node.module or ""
    parts = package.split(".") if package else []
    keep = len(parts) - (node.level - 1)
    base = parts[:keep] if keep > 0 else []
    return ".".join([*base, *([node.module] if node.module else [])])


def _names_the_store(source: str, package: str) -> bool:
    """Whether source code names the key store: an `import` or `from ... import` that resolves to it (relative imports
    resolved, any spacing, parentheses or semicolons, which the parser removes), `*` from its package, any attribute
    access `.claude_keys` (so `core.claude_keys` after `from agentic_librarian import core`), or any string constant
    other than a docstring that contains `claude_keys` (an `importlib` call, absolute or relative). What it cannot see:
    a name assembled from pieces at run time ("claude" + "_keys"), or a module reached through `getattr` with such a
    name. Review is the gate for those."""
    tree = ast.parse(source)
    docstrings = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == TARGET or alias.name.startswith(TARGET + ".") for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = _resolve(node, package)
            if module == TARGET or module.startswith(TARGET + "."):
                return True
            parent = TARGET.rsplit(".", 1)[0]
            if any(
                f"{module}.{alias.name}" == TARGET or (module == parent and alias.name == "*") for alias in node.names
            ):
                return True
        elif (
            isinstance(node, ast.Attribute)
            and node.attr == "claude_keys"
            or (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "claude_keys" in node.value
                and id(node) not in docstrings
            )
        ):
            return True
    return False


def _package_of(path: Path) -> str:
    """The package a file under `src/` belongs to (for relative imports); empty for scripts and migrations."""
    try:
        relative = path.relative_to(SRC)
    except ValueError:
        return ""
    # A module's package is its folder; a package's `__init__.py` is the package itself, also its folder.
    return ".".join(relative.parent.parts)


# The store's own file: the one file the scan leaves out, by its full path (a file of the same name elsewhere is read).
OWN_FILE = SRC / "agentic_librarian" / "core" / "claude_keys.py"


def _files_naming_the_store(roots: tuple[Path, ...], own_file: Path) -> list[Path]:
    """Every `.py` file under the roots, except the store's own file, that names the store."""
    return sorted(
        path
        for root in roots
        if root.exists()
        for path in root.rglob("*.py")
        if path.resolve() != own_file.resolve()
        and _names_the_store(path.read_text(encoding="utf-8"), _package_of(path))
    )


def test_only_the_chat_backend_and_the_key_endpoints_may_name_the_key_store() -> None:
    """Read from the source tree (the package, `scripts/`, `alembic/`) with Python's own parser: see
    `_names_the_store` for what counts and what it cannot see. IAM cannot draw this line: the enrichment handlers run
    in the same service, as the same account (ADR-149)."""
    files = [path for root in SCANNED if root.exists() for path in root.rglob("*.py")]
    assert len(files) > 300  # the scan reads the tree, not an empty glob
    assert OWN_FILE in files  # the exclusion below names a file that exists
    naming = [path.relative_to(REPO).as_posix() for path in _files_naming_the_store(SCANNED, OWN_FILE)]
    assert set(naming) <= MAY_IMPORT, naming
    assert sorted(naming) == NAMING_NOW


def test_a_second_file_named_claude_keys_that_imports_the_store_is_caught(tmp_path: Path) -> None:
    """The review's case: `api/claude_keys.py` importing `default_store` passed a scan that left out every file of
    that name. Built in a temporary tree, so nothing is left in `src/`."""
    own = tmp_path / "agentic_librarian" / "core" / "claude_keys.py"
    other = tmp_path / "agentic_librarian" / "api" / "claude_keys.py"
    for path, text in (
        (own, "from agentic_librarian.core.claude_keys import default_store  # the store may name itself"),
        (other, "from agentic_librarian.core.claude_keys import default_store"),
    ):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")

    assert _files_naming_the_store((tmp_path,), own) == [other]


@pytest.mark.parametrize(
    "source, package, names",
    [
        ("from agentic_librarian.core import claude_keys", "agentic_librarian.api", True),
        ("from agentic_librarian.core import budgets, claude_keys", "agentic_librarian.api", True),
        ("def f():\n    from agentic_librarian.core.claude_keys import default_store", "agentic_librarian.api", True),
        ("import agentic_librarian.core.claude_keys as keys", "agentic_librarian.api", True),
        ("from ..core import claude_keys", "agentic_librarian.api", True),
        ("from .claude_keys import KeyStore", "agentic_librarian.core", True),
        ("from . import claude_keys", "agentic_librarian.core", True),
        ('importlib.import_module("agentic_librarian.core.claude_keys")', "", True),
        # The five forms the review found the regular expression missed.
        ("from agentic_librarian.core import (\n    budgets,\n    claude_keys,\n)", "agentic_librarian.api", True),
        ("from agentic_librarian import core\nstore = core.claude_keys.default_store()", "agentic_librarian.api", True),
        ("importlib.import_module('.claude_keys', 'agentic_librarian.core')", "agentic_librarian.api", True),
        ("x = 1; from agentic_librarian.core.claude_keys import KeyStore", "agentic_librarian.api", True),
        ("from agentic_librarian . core import claude_keys", "agentic_librarian.api", True),
        ("from agentic_librarian.core import *", "agentic_librarian.api", True),
        # Prose and neighbours are not naming it.
        ("# the key store (`core.claude_keys`) is read only by ...", "agentic_librarian.api", False),
        ('"""Only `core.claude_keys` decrypts."""', "agentic_librarian.api", False),
        ('def f():\n    """Reads `core.claude_keys`."""\n    return 1', "agentic_librarian.api", False),
        ("from agentic_librarian.core import claude_models, budgets", "agentic_librarian.api", False),
        ("from .claude_models import PRESETS", "agentic_librarian.core", False),
    ],
)
def test_the_source_pin_sees_every_way_of_naming_the_module(source: str, package: str, names: bool) -> None:
    assert _names_the_store(source, package) is names


def test_a_files_package_is_read_from_its_path() -> None:
    assert _package_of(SRC / "agentic_librarian" / "api" / "main.py") == "agentic_librarian.api"
    assert _package_of(SRC / "agentic_librarian" / "core" / "__init__.py") == "agentic_librarian.core"
    assert _package_of(REPO / "scripts" / "clean_tags.py") == ""


def test_a_fresh_process_loads_no_kms_client_and_the_api_loads_no_key_store() -> None:
    """The measurement: the API imported with `KMS_KEY_NAME` set loads neither this module nor Google's KMS client;
    importing this module (the control) loads it, and still no KMS client."""
    code = """
import json, os, sys
os.environ["KMS_KEY_NAME"] = "projects/p/locations/l/keyRings/r/cryptoKeys/k"
import agentic_librarian.api.main
api = sorted(m for m in sys.modules if m.startswith(("agentic_librarian.core.claude_keys", "google.cloud.kms")))
import agentic_librarian.core.claude_keys
control = sorted(m for m in sys.modules if m.startswith(("agentic_librarian.core.claude_keys", "google.cloud.kms")))
print(json.dumps({"api": api, "control": control}))
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=600, check=False, env=env
    )
    assert done.returncode == 0, done.stderr[-2000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen == {"api": [], "control": ["agentic_librarian.core.claude_keys"]}


# --- 5. The real client's shapes (CI only: the package is installed from the lock there) --------------------------


def test_the_requests_and_responses_have_the_fields_the_store_uses_and_the_pinned_loggers_exist() -> None:
    """The fake mirrors these shapes; this pins them to the locked `google-cloud-kms`. Each request dict the store
    sends is built into the real request type (a misspelt field raises), and the real response types go through the
    store's checks."""
    kms = pytest.importorskip("google.cloud.kms")
    import inspect

    fake = FakeKms()

    class RealShapes:
        def encrypt(self, *, request, retry, timeout):
            kms.EncryptRequest(mapping=request)
            got = fake.encrypt(request=request, retry=retry, timeout=timeout)
            return kms.EncryptResponse(
                name=got.name,
                ciphertext=got.ciphertext,
                ciphertext_crc32c=got.ciphertext_crc32c,
                verified_plaintext_crc32c=got.verified_plaintext_crc32c,
                verified_additional_authenticated_data_crc32c=got.verified_additional_authenticated_data_crc32c,
            )

        def decrypt(self, *, request, retry, timeout):
            kms.DecryptRequest(mapping=request)
            got = fake.decrypt(request=request, retry=retry, timeout=timeout)
            return kms.DecryptResponse(plaintext=got.plaintext, plaintext_crc32c=got.plaintext_crc32c)

    store = KeyStore(KEY_NAME, client_factory=RealShapes)
    sealed = _seal(store)
    assert (
        store.open(ciphertext=sealed.ciphertext, kms_key_name=KEY_NAME, user_id=READER, vendor="anthropic").reveal()
        == CANARY
    )
    for method in ("encrypt", "decrypt"):
        parameters = inspect.signature(getattr(kms.KeyManagementServiceClient, method)).parameters
        assert {"request", "retry", "timeout"} <= set(parameters), method
    # The loggers the store pins are the ones the real transport and client log with (module `_LOGGER`s).
    import importlib

    transport = importlib.import_module(claude_keys.TRANSPORT_LOGGER)
    assert transport._LOGGER.name == claude_keys.TRANSPORT_LOGGER
    assert hasattr(transport, "_LoggingClientInterceptor")  # the interceptor the guard is about still exists
    for name in claude_keys.KMS_LOGGERS:
        module = importlib.import_module(name)
        assert module._LOGGER.name == name, name


def test_new_reader_ids_bind_differently(store: KeyStore) -> None:
    """Two readers' bindings never collide, whatever their ids."""
    ids = [uuid4() for _ in range(50)]
    assert len({claude_keys.binding(i, "anthropic") for i in ids}) == 50


# --- Pin once, then ask: one call for every caller that asks before it builds a client (slice 2's review) ----------


def _fresh_loggers(monkeypatch) -> None:
    """The KMS loggers as a fresh process has them (no level, propagating) and the store not yet pinned."""
    monkeypatch.setattr(claude_keys, "_pinned", False)
    for name in claude_keys.KMS_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
        logging.getLogger(name).propagate = True


def test_pin_then_ask_is_safe_in_a_fresh_process_with_the_root_logger_at_debug(monkeypatch) -> None:
    _fresh_loggers(monkeypatch)
    assert logging.getLogger(claude_keys.TRANSPORT_LOGGER).isEnabledFor(logging.DEBUG)  # the fault it prevents
    assert claude_keys.logging_unsafe() is True  # asking alone, before any pin, refuses everything

    assert claude_keys.logging_unsafe_after_pin() is False
    assert all(logging.getLogger(name).level == logging.WARNING for name in claude_keys.KMS_LOGGERS)


def test_pin_then_ask_pins_once_so_a_logger_set_to_debug_later_still_refuses(monkeypatch) -> None:
    _fresh_loggers(monkeypatch)
    assert claude_keys.logging_unsafe_after_pin() is False

    logging.getLogger(claude_keys.TRANSPORT_LOGGER).setLevel(logging.DEBUG)

    assert claude_keys.logging_unsafe_after_pin() is True


@pytest.mark.parametrize("setting", ["GOOGLE_SDK_PYTHON_LOGGING_SCOPE", "GRPC_TRACE"])
def test_pin_then_ask_still_refuses_while_a_logging_setting_is_present(monkeypatch, setting) -> None:
    _fresh_loggers(monkeypatch)
    monkeypatch.setenv(setting, "google" if setting != "GRPC_TRACE" else "secure_endpoint")
    assert claude_keys.logging_unsafe_after_pin() is True
