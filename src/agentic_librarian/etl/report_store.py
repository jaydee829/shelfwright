"""Where an operator tool's report lives: a local path or a Cloud Storage object.

A report is the artifact the owner reviews before a paid or destructive apply (CLAUDE.md
rules 6 and 7). Run as a Cloud Run job, the tool's disk is gone after each run, so the
report has to live in Cloud Storage; run from an operator's shell it is a local file. Both
behave the same way:

* ``create`` never overwrites. Locally the file is opened in exclusive-create mode; in
  Cloud Storage the upload carries ``if_generation_match=0``, so of two writers to one name
  exactly one succeeds, whatever the timing. That is the same-second protection a
  timestamped report name relies on.
* ``read`` returns the exact bytes, so a SHA-256 the owner recorded at review time can be
  checked against what an apply is about to consume.

A Cloud Storage upload is atomic: the object appears whole or not at all, so a run killed
mid-write leaves no partial report. A local write killed mid-way can leave a truncated
file, which the tool's parser refuses (it is not valid JSON, or its hash does not match).

The Cloud Storage client is the one seam (`gcs_client`), so tests can replace it.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

GCS_SCHEME = "gs://"

# Bucket names: 3-222 characters of lower-case letters, digits, '-', '_' and '.', starting
# and ending with a letter or digit (Cloud Storage naming rules, without the per-dot-
# component limits, which the service enforces itself).
_BUCKET = re.compile(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]")
# Any `scheme://`: a URI that is not gs:// must not silently become a local file name.
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:/")


class ReportStoreError(Exception):
    """A report could not be read or written."""


class ReportNotFoundError(ReportStoreError):
    """No report exists at the location."""


class ReportExistsError(ReportStoreError):
    """A report already exists at the location; reports are never overwritten."""


@dataclass(frozen=True)
class GcsLocation:
    """One Cloud Storage object."""

    bucket: str
    name: str

    def __str__(self) -> str:
        return f"{GCS_SCHEME}{self.bucket}/{self.name}"


def parse_location(value: str) -> Path | GcsLocation:
    """A report location: ``gs://bucket/object`` or a local path.

    Args:
        value: What the operator passed.

    Returns:
        A `GcsLocation` for a ``gs://`` URI, otherwise a `Path`.

    Raises:
        ValueError: A ``gs://`` URI with no valid bucket or object name, or a URI with any
            other scheme (including a mistyped ``gs:/`` or ``GS://``).
    """
    if value.startswith(GCS_SCHEME):
        bucket, _, name = value[len(GCS_SCHEME) :].partition("/")
        if not _BUCKET.fullmatch(bucket):
            raise ValueError(f"{value!r} does not name a valid Cloud Storage bucket")
        if not name or name.endswith("/") or any(ch in name for ch in "\r\n"):
            raise ValueError(f"{value!r} does not name an object (gs://bucket/path/to/report.json)")
        return GcsLocation(bucket, name)
    # A Windows drive (C:\ or C:/) has a one-letter "scheme" followed by no second slash.
    if _SCHEME.match(value) and not re.match(r"[A-Za-z]:[\\/](?![\\/])", value):
        raise ValueError(f"{value!r} is a URI this tool cannot use; reports are local paths or gs://bucket/object")
    return Path(value)


class GcsClient(Protocol):
    """The two Cloud Storage operations a report needs."""

    def download(self, bucket: str, name: str) -> bytes:
        """The object's bytes. Raises `ReportNotFoundError` when it does not exist."""
        ...

    def create(self, bucket: str, name: str, data: bytes) -> None:
        """Store a new object. Raises `ReportExistsError` when one is already there."""
        ...


class _CloudStorage:
    """`GcsClient` on google-cloud-storage, with application default credentials (the job's
    service account on Cloud Run; `gcloud auth application-default login` in a shell)."""

    def __init__(self) -> None:
        from google.cloud import storage

        self._client = storage.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT") or None)

    def download(self, bucket: str, name: str) -> bytes:
        from google.api_core.exceptions import NotFound

        try:
            return self._client.bucket(bucket).blob(name).download_as_bytes()
        except NotFound as error:
            raise ReportNotFoundError(f"gs://{bucket}/{name} does not exist") from error

    def create(self, bucket: str, name: str, data: bytes) -> None:
        from google.api_core.exceptions import PreconditionFailed

        try:
            self._client.bucket(bucket).blob(name).upload_from_string(
                data, content_type="application/json", if_generation_match=0
            )
        except PreconditionFailed as error:
            raise ReportExistsError(f"gs://{bucket}/{name} already exists") from error


def gcs_client() -> GcsClient:
    """The Cloud Storage client. Tests replace this function."""
    return _CloudStorage()


def read(location: str) -> bytes:
    """The exact bytes of the report at ``location``.

    Raises:
        ValueError: ``location`` is not a usable location.
        ReportNotFoundError: Nothing is there.
        ReportStoreError: Any other read failure (permissions, network).
    """
    parsed = parse_location(location)
    if isinstance(parsed, GcsLocation):
        try:
            return gcs_client().download(parsed.bucket, parsed.name)
        except ReportStoreError:
            raise
        except Exception as error:  # noqa: BLE001 - the operator needs the reason, not a traceback
            raise ReportStoreError(f"cannot read {parsed}: {type(error).__name__}: {error}") from error
    try:
        return parsed.read_bytes()
    except FileNotFoundError as error:
        raise ReportNotFoundError(f"{parsed} does not exist") from error
    except OSError as error:
        raise ReportStoreError(f"cannot read {parsed}: {error}") from error


def create(location: str, data: bytes) -> None:
    """Write a new report; never overwrite one.

    Raises:
        ValueError: ``location`` is not a usable location.
        ReportExistsError: A report is already there.
        ReportStoreError: Any other write failure.
    """
    parsed = parse_location(location)
    if isinstance(parsed, GcsLocation):
        try:
            client = gcs_client()
            client.create(parsed.bucket, parsed.name, data)
        except ReportExistsError:
            # The client retries a conditional upload. If the first attempt landed and its
            # answer was lost, the retry fails its precondition on our own object: the
            # create succeeded. Any other content there is someone else's report.
            try:
                if client.download(parsed.bucket, parsed.name) == data:
                    return
            except Exception:  # noqa: BLE001, S110 - unreadable is treated as someone else's
                pass
            raise ReportExistsError(
                f"{parsed} already exists; choose a new report name (reports are never overwritten)"
            ) from None
        except ReportStoreError:
            raise
        except Exception as error:  # noqa: BLE001
            raise ReportStoreError(f"cannot write {parsed}: {type(error).__name__}: {error}") from error
        return
    if parsed.exists():
        raise ReportExistsError(f"{parsed} already exists; choose a new report name (reports are never overwritten)")
    try:
        parsed.parent.mkdir(parents=True, exist_ok=True)
        with parsed.open("xb") as handle:
            handle.write(data)
    except FileExistsError as error:
        raise ReportExistsError(f"{parsed} already exists; choose a new report name") from error
    except OSError as error:
        raise ReportStoreError(f"cannot write {parsed}: {error}") from error


def sha256(data: bytes) -> str:
    """Hex SHA-256 of a report's bytes: what the owner pins when approving it."""
    return hashlib.sha256(data).hexdigest()
