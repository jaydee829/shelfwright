"""An in-memory stand-in for Cloud Storage behind `etl/report_store.py`'s client seam."""

from __future__ import annotations

from agentic_librarian.etl import report_store


class FakeGcs:
    """Objects keyed (bucket, name). `create` is create-only, like an upload with
    ``if_generation_match=0``.

    Attributes:
        objects: What the "bucket" holds.
        land_then_fail_precondition: The next create stores the object and then answers
            "precondition failed", as a retried upload does when its first attempt landed.
        calls: Every operation, in order: ("create" | "download", bucket, name).
    """

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.land_then_fail_precondition = False
        self.calls: list[tuple[str, str, str]] = []

    def download(self, bucket: str, name: str) -> bytes:
        self.calls.append(("download", bucket, name))
        try:
            return self.objects[(bucket, name)]
        except KeyError:
            raise report_store.ReportNotFoundError(f"gs://{bucket}/{name} does not exist") from None

    def create(self, bucket: str, name: str, data: bytes) -> None:
        self.calls.append(("create", bucket, name))
        if self.land_then_fail_precondition:
            self.land_then_fail_precondition = False
            self.objects[(bucket, name)] = data
            raise report_store.ReportExistsError(f"gs://{bucket}/{name} already exists")
        if (bucket, name) in self.objects:
            raise report_store.ReportExistsError(f"gs://{bucket}/{name} already exists")
        self.objects[(bucket, name)] = data
