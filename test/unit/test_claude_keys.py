"""The key store for a reader's own key (GH #192 slice 1, ADR-149), on a strict fake KMS.

What it must do: seal a key bound to its reader and vendor, open it only for that row, refuse a row sealed with another
KMS key without asking KMS, and let nothing of the key reach a log, an error, a frame an error reporter could render,
or a printed object. The fake (`fake_kms.py`) refuses a decrypt whose key or binding differs, as KMS does, so the
binding tests fail if the binding is missing. The real `google-cloud-kms` is not installed on the build host; the one
test that needs it (`test_the_requests_and_responses_have_the_fields_the_store_uses`) runs in CI.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import pickle
import re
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
def _debug_everywhere(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    yield


def _seal(store: KeyStore, user_id: UUID = READER, vendor: str = "anthropic") -> Sealed:
    return store.seal(ReaderKey(CANARY), user_id=user_id, vendor=vendor)


# --- What an error reporter could reach (the walk of test_claude_client.py, without the SDK's types) ---------------


def _walk(error: BaseException, *, depth: int = 6) -> list[object]:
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
        ("plaintext_crc32c", "open"),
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


def test_sealed_and_the_store_print_no_ciphertext(store: KeyStore) -> None:
    sealed = _seal(store)
    assert repr(sealed) == f"Sealed(<{len(sealed.ciphertext)} bytes>, kms_key_name={KEY_NAME!r})"
    assert repr(store) == f"KeyStore(kms_key_name={KEY_NAME!r})"


# --- 4. Where it may be used, and that nothing loads it yet ------------------------------------------------------

# The modules that may name the key store: the Claude web backend (a reader's turn, S3) and the key endpoints (S2).
# Neither exists yet or names it; a module outside this set that does fails here.
MAY_IMPORT = frozenset({"src/agentic_librarian/agents/claude_chat.py", "src/agentic_librarian/api/claude_key.py"})


_NAMES_THE_STORE = re.compile(
    r"^\s*(?:from\s+agentic_librarian\.core\s+import\s+[^\n]*\bclaude_keys\b"
    r"|from\s+agentic_librarian\.core\.claude_keys\s+import"
    r"|import\s+agentic_librarian\.core\.claude_keys"
    r"|from\s+\.+(?:core)?\s*import\s+[^\n]*\bclaude_keys\b"
    r"|from\s+\.+(?:core\.)?claude_keys\s+import)"
    r"|[\"']agentic_librarian\.core\.claude_keys[\"']",
    re.MULTILINE,
)


def test_only_the_chat_backend_and_the_key_endpoints_may_name_the_key_store() -> None:
    """Read from the source tree, as the pins in test_claude_chat.py: any import of the module, from-import of it, or
    its dotted name quoted in a string (an `importlib` call) counts; a mention in prose does not (the positive
    controls below show the pattern sees each form). IAM cannot draw this line: the enrichment handlers run
    in the same service, as the same account (ADR-149)."""
    naming = sorted(
        path.relative_to(REPO).as_posix()
        for path in (SRC / "agentic_librarian").rglob("*.py")
        if path.name != "claude_keys.py" and _NAMES_THE_STORE.search(path.read_text(encoding="utf-8"))
    )
    assert set(naming) <= MAY_IMPORT, naming
    assert naming == []  # slice 1: nothing uses the store yet


@pytest.mark.parametrize(
    "source, names",
    [
        ("from agentic_librarian.core import claude_keys", True),
        ("from agentic_librarian.core import budgets, claude_keys", True),
        ("    from agentic_librarian.core.claude_keys import default_store", True),
        ("import agentic_librarian.core.claude_keys as keys", True),
        ("from ..core import claude_keys", True),
        ("from .claude_keys import KeyStore", True),
        ('importlib.import_module("agentic_librarian.core.claude_keys")', True),
        ("# the key store (`core.claude_keys`) is read only by ...", False),
        ('"""Only `core.claude_keys` decrypts."""', False),
    ],
)
def test_the_source_pin_sees_every_way_of_naming_the_module(source: str, names: bool) -> None:
    assert bool(_NAMES_THE_STORE.search(source)) is names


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


def test_the_requests_and_responses_have_the_fields_the_store_uses() -> None:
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


def test_new_reader_ids_bind_differently(store: KeyStore) -> None:
    """Two readers' bindings never collide, whatever their ids."""
    ids = [uuid4() for _ in range(50)]
    assert len({claude_keys.binding(i, "anthropic") for i in ids}) == 50
