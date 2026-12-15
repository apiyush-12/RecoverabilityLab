"""Object storage backup engine: pagination, hashing and failure reporting.

A fake S3 client stands in for the real service so these run without Docker.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from app.config import StorageConnection
from app.services import object_backup, repository
from app.services.object_backup import ObjectBackupError, back_up_objects, iter_source_objects

CONNECTION = StorageConnection(
    ref="demo_s3",
    label="demo",
    endpoint_url="http://seaweedfs:8333",
    region="us-east-1",
    access_key="ak",
    secret_key="sk",
    default_bucket="company-invoices",
)


class FakePaginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **_kwargs):
        return self._pages


class FakeS3Client:
    """Minimal stand-in supporting the calls the engine actually makes."""

    def __init__(self, objects: dict[str, bytes], page_size: int = 2, fail_keys=()):
        self.objects = objects
        self.page_size = page_size
        self.fail_keys = set(fail_keys)
        self.mutating_calls: list[str] = []

    # -- listing ---------------------------------------------------------
    def get_paginator(self, name):
        assert name == "list_objects_v2"
        keys = sorted(self.objects)
        pages = []
        for start in range(0, len(keys), self.page_size) or [0]:
            chunk = keys[start : start + self.page_size]
            pages.append(
                {"Contents": [{"Key": k, "Size": len(self.objects[k])} for k in chunk]}
            )
        return FakePaginator(pages or [{"Contents": []}])

    # -- reads -----------------------------------------------------------
    def head_object(self, Bucket, Key, **_kw):  # noqa: N803 - boto3 naming
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentType": "application/pdf", "ContentLength": len(self.objects[Key])}

    def download_fileobj(self, Bucket, Key, Fileobj, **_kw):  # noqa: N803
        if Key in self.fail_keys:
            raise ClientError({"Error": {"Code": "InternalError"}}, "GetObject")
        Fileobj.write(self.objects[Key])

    # -- anything mutating would be a bug --------------------------------
    def put_object(self, **kwargs):  # pragma: no cover - must never be called
        self.mutating_calls.append("put_object")
        raise AssertionError("the backup engine must never write to the source bucket")

    def delete_object(self, **kwargs):  # pragma: no cover
        self.mutating_calls.append("delete_object")
        raise AssertionError("the backup engine must never delete from the source bucket")


@pytest.fixture()
def uploads(monkeypatch):
    """Capture repository uploads instead of performing them."""
    captured: dict[str, bytes] = {}

    def fake_upload_file(local_path, key, content_type=None):
        captured[key] = Path(local_path).read_bytes()

    monkeypatch.setattr(repository, "upload_file", fake_upload_file)
    monkeypatch.setattr(object_backup.repository, "upload_file", fake_upload_file)
    return captured


def make_objects(count: int) -> dict[str, bytes]:
    return {
        f"invoices/INV-{i:03d}.pdf": f"%PDF-1.4 invoice {i}".encode() * (i + 1)
        for i in range(1, count + 1)
    }


def test_pagination_covers_every_object(monkeypatch, uploads, tmp_path) -> None:
    payloads = make_objects(7)
    client = FakeS3Client(payloads, page_size=2)
    monkeypatch.setattr(object_backup, "build_source_client", lambda conn: client)

    result = back_up_objects(
        CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path
    )
    assert result.file_count == 7
    assert {o.source_key for o in result.objects} == set(payloads)


def test_checksums_come_from_the_actual_bytes(monkeypatch, uploads, tmp_path) -> None:
    payloads = make_objects(3)
    monkeypatch.setattr(
        object_backup, "build_source_client", lambda conn: FakeS3Client(payloads)
    )
    result = back_up_objects(
        CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path
    )
    for item in result.objects:
        expected = hashlib.sha256(payloads[item.source_key]).hexdigest()
        assert item.sha256 == expected
        assert item.size_bytes == len(payloads[item.source_key])


def test_original_keys_are_preserved_in_the_destination(monkeypatch, uploads, tmp_path) -> None:
    payloads = {"invoices/2026/q4/INV-900.pdf": b"binary\x00payload"}
    monkeypatch.setattr(
        object_backup, "build_source_client", lambda conn: FakeS3Client(payloads)
    )
    result = back_up_objects(
        CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path
    )
    assert result.objects[0].backup_key == (
        "applications/APP-001/BK-001/objects/invoices/2026/q4/INV-900.pdf"
    )
    assert uploads[result.objects[0].backup_key] == b"binary\x00payload"


def test_arbitrary_binary_content_is_supported(monkeypatch, uploads, tmp_path) -> None:
    payload = bytes(range(256)) * 40
    monkeypatch.setattr(
        object_backup,
        "build_source_client",
        lambda conn: FakeS3Client({"data/blob.bin": payload}),
    )
    result = back_up_objects(
        CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path
    )
    assert result.objects[0].sha256 == hashlib.sha256(payload).hexdigest()


def test_empty_bucket_is_handled_without_error(monkeypatch, uploads, tmp_path) -> None:
    monkeypatch.setattr(object_backup, "build_source_client", lambda conn: FakeS3Client({}))
    result = back_up_objects(
        CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path
    )
    assert result.file_count == 0
    assert result.total_size_bytes == 0
    assert result.warnings, "an empty source bucket should be surfaced as a warning"


def test_a_failed_object_fails_the_whole_backup(monkeypatch, uploads, tmp_path) -> None:
    """A backup must never report success while an object is missing."""
    payloads = make_objects(4)
    client = FakeS3Client(payloads, fail_keys={"invoices/INV-002.pdf"})
    monkeypatch.setattr(object_backup, "build_source_client", lambda conn: client)

    with pytest.raises(ObjectBackupError, match="could not be backed up"):
        back_up_objects(CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path)


def test_source_objects_are_never_modified(monkeypatch, uploads, tmp_path) -> None:
    payloads = make_objects(3)
    client = FakeS3Client(payloads)
    monkeypatch.setattr(object_backup, "build_source_client", lambda conn: client)
    back_up_objects(CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path)
    assert client.mutating_calls == []


def test_temporary_files_are_cleaned_up(monkeypatch, uploads, tmp_path) -> None:
    monkeypatch.setattr(
        object_backup, "build_source_client", lambda conn: FakeS3Client(make_objects(5))
    )
    back_up_objects(CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path)
    leftovers = list(tmp_path.glob("*.obj"))
    assert leftovers == [], f"temporary object files were left behind: {leftovers}"


def test_directory_placeholder_keys_are_skipped() -> None:
    class Client:
        def get_paginator(self, _name):
            return FakePaginator(
                [
                    {
                        "Contents": [
                            {"Key": "invoices/", "Size": 0},
                            {"Key": "invoices/INV-001.pdf", "Size": 10},
                        ]
                    }
                ]
            )

    keys = [item["Key"] for item in iter_source_objects(Client(), "bucket")]
    assert keys == ["invoices/INV-001.pdf"]


def test_content_type_is_preserved(monkeypatch, uploads, tmp_path) -> None:
    monkeypatch.setattr(
        object_backup,
        "build_source_client",
        lambda conn: FakeS3Client({"invoices/INV-001.pdf": b"%PDF-1.4"}),
    )
    result = back_up_objects(
        CONNECTION, "company-invoices", "APP-001", "BK-001", work_dir=tmp_path
    )
    assert result.objects[0].content_type == "application/pdf"
