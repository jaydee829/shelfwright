"""Guard: the project owner's personal email address must not appear in any tracked file.

The repository is public. The owner's address lives only in a local ``.env`` as
``OWNER_EMAIL``; it is matched here by SHA-256 so this file does not itself publish it.
Git history still contains the address (a history rewrite was decided against); this
guard only keeps it from coming back.
"""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

# sha256 of the owner's address, lowercased.
_OWNER_EMAIL_SHA256 = "683fe1b39d8e0ace144872c0352159b15b3679a9ae72b13481ad342d1fd03d22"

# Matching is anchored on each "@" (found at C speed) rather than one email regex scanned
# across every byte, which was most of this test's runtime over ~4.5 MB of tracked files.
_LOCAL_TAIL = re.compile(rb"[A-Za-z0-9._%+-]+\Z")
_DOMAIN = re.compile(rb"[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LOCAL_WINDOW = 256  # well past the 64-byte local-part limit
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _candidates(local: bytes, domain: bytes) -> list[bytes]:
    # The local part is taken greedily, so text glued to the front of an address
    # ("user:" is cut, but "x." or "fb-uid-" is not) can become part of it; every suffix
    # is checked so a prefix cannot hide the address.
    local, domain = local.lower(), domain.lower()
    return [local[i:] + b"@" + domain for i in range(len(local))]


def find_hashed_emails(content: bytes, target_sha256: str) -> list[int]:
    """Line numbers (1-based) of ``content`` holding an email whose sha256 is ``target_sha256``.

    Args:
        content: Raw file bytes.
        target_sha256: Hex SHA-256 of the lowercased address to look for.

    Returns:
        The sorted, de-duplicated line numbers where the address appears, in any case.
    """
    hits: set[int] = set()
    at = content.find(b"@")
    while at != -1:
        local = _LOCAL_TAIL.search(content, max(0, at - _LOCAL_WINDOW), at)
        domain = _DOMAIN.match(content, at + 1)
        if local and domain:
            candidates = _candidates(local.group(), domain.group())
            if any(hashlib.sha256(c).hexdigest() == target_sha256 for c in candidates):
                hits.add(content.count(b"\n", 0, at) + 1)
        at = content.find(b"@", at + 1)
    return sorted(hits)


_PROBE = "someone@example.invalid"
_PROBE_SHA256 = hashlib.sha256(_PROBE.encode()).hexdigest()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("contact someone@example.invalid today", [1]),
        ("line one\nSomeOne@Example.INVALID", [2]),
        ('--member="user:someone@example.invalid" \\', [1]),
        ("`x.someone@example.invalid`.", [1]),
        ("no address here\nanother@example.invalid", []),
        ("someone@example.invalid.au is a different domain", []),
    ],
)
def test_detector_finds_the_address_in_any_case_and_behind_glued_prefixes(text: str, expected: list[int]) -> None:
    assert find_hashed_emails(text.encode(), _PROBE_SHA256) == expected


def _tracked_files() -> list[Path]:
    if shutil.which("git") is None:
        pytest.skip("git is not installed, so the tracked-file list cannot be read")
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=_REPO_ROOT, capture_output=True, check=True, timeout=30
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        pytest.skip(f"git ls-files failed (not a git checkout?): {error}")
    return [_REPO_ROOT / name.decode() for name in out.split(b"\0") if name]


def test_no_tracked_file_contains_the_owner_email() -> None:
    offenders: list[str] = []
    for path in _tracked_files():
        try:
            content = path.read_bytes()
        except (FileNotFoundError, IsADirectoryError, PermissionError):
            # Deleted in the working tree but not yet staged, or a submodule entry.
            continue
        lines = find_hashed_emails(content, _OWNER_EMAIL_SHA256)
        if lines:
            offenders.append(f"{path.relative_to(_REPO_ROOT).as_posix()}: lines {lines}")
    assert not offenders, (
        "The owner's personal email address is in tracked files (the repo is public; use a "
        "placeholder such as you@example.com, or OWNER_EMAIL in .env):\n" + "\n".join(offenders)
    )
