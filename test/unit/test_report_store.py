"""Report locations: a local path or a Cloud Storage object, with the same create-only and
read semantics (GH #72 Cloud Run jobs). The Cloud Storage client is faked; the real one is
a thin adapter exercised only against the service."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_librarian.etl import report_store as rs
from test.gcs_fakes import FakeGcs


@pytest.fixture
def gcs(monkeypatch) -> FakeGcs:
    fake = FakeGcs()
    monkeypatch.setattr(rs, "gcs_client", lambda: fake)
    return fake


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("gs://bucket/report.json", rs.GcsLocation("bucket", "report.json")),
        (
            "gs://my-bucket.reports/style-rescout/a/b.json",
            rs.GcsLocation("my-bucket.reports", "style-rescout/a/b.json"),
        ),
        ("gs://b_1/x", rs.GcsLocation("b_1", "x")),
    ],
)
def test_a_gs_uri_names_a_bucket_and_an_object(value, expected):
    assert rs.parse_location(value) == expected
    assert str(expected) == value


@pytest.mark.parametrize(
    "value",
    [
        "data/reports/x.json",
        "C:\\reports\\x.json",
        "C:/reports/x.json",
        "/abs/x.json",
        "x.json",
    ],
)
def test_anything_else_without_a_scheme_is_a_local_path(value):
    assert rs.parse_location(value) == Path(value)


@pytest.mark.parametrize(
    "value",
    [
        "gs://",  # no bucket
        "gs:///x.json",  # empty bucket
        "gs://bucket",  # no object
        "gs://bucket/",  # no object
        "gs://bucket/dir/",  # a prefix, not an object
        "gs://Bucket/x.json",  # bucket names are lower case
        "gs://-bucket/x.json",
        "gs://b/x.json\n",
        "GS://bucket/x.json",  # a typo must not become a local file called "GS:"
        "gs:/bucket/x.json",
        "s3://bucket/x.json",
        "https://storage.googleapis.com/bucket/x.json",
    ],
)
def test_a_malformed_or_foreign_uri_is_refused_not_treated_as_a_local_path(value):
    with pytest.raises(ValueError):
        rs.parse_location(value)


# --- local -------------------------------------------------------------------------------------------


def test_a_local_report_is_created_with_its_parents_and_read_back_byte_for_byte(tmp_path):
    target = tmp_path / "deep" / "dir" / "r.json"
    data = '{"a": "é"}\n'.encode()
    rs.create(str(target), data)
    assert target.read_bytes() == data
    assert rs.read(str(target)) == data


def test_a_local_report_is_never_overwritten(tmp_path):
    target = tmp_path / "r.json"
    target.write_bytes(b"reviewed")
    with pytest.raises(rs.ReportExistsError, match="already exists"):
        rs.create(str(target), b"other")
    assert target.read_bytes() == b"reviewed"


def test_a_missing_local_report_is_a_not_found_error(tmp_path):
    with pytest.raises(rs.ReportNotFoundError):
        rs.read(str(tmp_path / "absent.json"))


def test_local_paths_never_touch_cloud_storage(tmp_path, monkeypatch):
    def boom():
        raise AssertionError("a local path must not build a Cloud Storage client")

    monkeypatch.setattr(rs, "gcs_client", boom)
    rs.create(str(tmp_path / "r.json"), b"x")
    assert rs.read(str(tmp_path / "r.json")) == b"x"


# --- Cloud Storage -----------------------------------------------------------------------------------


def test_a_gcs_report_is_created_and_read_back_byte_for_byte(gcs):
    data = '{"a": "é"}\n'.encode()
    rs.create("gs://reports/style/r.json", data)
    assert gcs.objects == {("reports", "style/r.json"): data}
    assert rs.read("gs://reports/style/r.json") == data


def test_a_gcs_report_is_never_overwritten(gcs):
    gcs.objects[("reports", "r.json")] = b"reviewed"
    with pytest.raises(rs.ReportExistsError, match="already exists"):
        rs.create("gs://reports/r.json", b"other")
    assert gcs.objects[("reports", "r.json")] == b"reviewed"


def test_a_create_whose_first_attempt_landed_before_a_retry_is_not_a_false_refusal(gcs):
    """The client retries a conditional upload; when the first attempt reached the service
    but its answer was lost, the retry finds the object (precondition failed). The object is
    ours, byte for byte, so the create succeeded."""
    gcs.land_then_fail_precondition = True
    rs.create("gs://reports/r.json", b"ours")
    assert gcs.objects[("reports", "r.json")] == b"ours"


def test_a_missing_gcs_report_is_a_not_found_error(gcs):
    with pytest.raises(rs.ReportNotFoundError, match="gs://reports/absent.json"):
        rs.read("gs://reports/absent.json")


@pytest.mark.parametrize(
    "data",
    [b"", b"x" * 10],
)
def test_sha256_is_of_the_exact_bytes(data):
    import hashlib

    assert rs.sha256(data) == hashlib.sha256(data).hexdigest()


# --- the adapter on google-cloud-storage, with the library's client replaced ------------------------


@pytest.fixture
def storage_blob(monkeypatch):
    from unittest.mock import MagicMock

    from google.cloud import storage

    client = MagicMock()
    monkeypatch.setattr(storage, "Client", lambda project=None: client)
    return client.bucket.return_value.blob.return_value


def test_the_adapter_uploads_create_only(storage_blob):
    rs._CloudStorage().create("reports", "r.json", b"data")
    storage_blob.upload_from_string.assert_called_once_with(
        b"data", content_type="application/json", if_generation_match=0
    )


def test_the_adapter_maps_a_failed_precondition_to_exists(storage_blob):
    from google.api_core.exceptions import PreconditionFailed

    storage_blob.upload_from_string.side_effect = PreconditionFailed("generation mismatch")
    with pytest.raises(rs.ReportExistsError):
        rs._CloudStorage().create("reports", "r.json", b"data")


def test_the_adapter_maps_a_missing_object_to_not_found(storage_blob):
    from google.api_core.exceptions import NotFound

    storage_blob.download_as_bytes.side_effect = NotFound("no such object")
    with pytest.raises(rs.ReportNotFoundError):
        rs._CloudStorage().download("reports", "r.json")


def test_any_other_cloud_storage_failure_names_the_location(gcs, monkeypatch):
    def forbidden(bucket, name):
        raise PermissionError("403 caller lacks storage.objects.get")

    monkeypatch.setattr(gcs, "download", forbidden)
    with pytest.raises(rs.ReportStoreError, match="cannot read gs://reports/r.json: PermissionError"):
        rs.read("gs://reports/r.json")
