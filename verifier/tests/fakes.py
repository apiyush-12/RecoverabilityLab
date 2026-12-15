"""In-memory stand-ins for S3 and the repository, so tests need no Docker."""
from __future__ import annotations

import hashlib
import io
import json
from typing import Any

from botocore.exceptions import ClientError


def _not_found(operation: str) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "NoSuchKey", "Message": "not found"},
            "ResponseMetadata": {"HTTPStatusCode": 404},
        },
        operation,
    )


class FakeS3:
    """A minimal, honest S3 double.

    It implements only the operations the code under test actually uses, so a
    call to anything else fails loudly rather than silently passing.
    """

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, dict[str, Any]]] = {}
        self.deleted: list[tuple[str, str]] = []
        self.created_buckets: list[str] = []
        self.deleted_buckets: list[str] = []
        self.fail_on: set[str] = set()

    # -- helpers used by tests, not by production code --------------------

    def seed(self, bucket: str, key: str, body: bytes, content_type: str | None = None) -> None:
        self.buckets.setdefault(bucket, {})[key] = {
            "body": body,
            "content_type": content_type or "application/octet-stream",
        }

    def seed_json(self, bucket: str, key: str, document: dict) -> None:
        self.seed(bucket, key, json.dumps(document).encode("utf-8"), "application/json")

    def digest(self, bucket: str, key: str) -> str:
        return hashlib.sha256(self.buckets[bucket][key]["body"]).hexdigest()

    # -- the S3 surface ----------------------------------------------------

    def _object(self, bucket: str, key: str, operation: str) -> dict[str, Any]:
        if bucket in self.fail_on or key in self.fail_on:
            raise ClientError(
                {
                    "Error": {"Code": "InternalError", "Message": "boom"},
                    "ResponseMetadata": {"HTTPStatusCode": 500},
                },
                operation,
            )
        try:
            return self.buckets[bucket][key]
        except KeyError:
            raise _not_found(operation) from None

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        item = self._object(Bucket, Key, "HeadObject")
        return {"ContentLength": len(item["body"]), "ContentType": item["content_type"]}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        item = self._object(Bucket, Key, "GetObject")
        return {
            "Body": io.BytesIO(item["body"]),
            "ContentLength": len(item["body"]),
            "ContentType": item["content_type"],
        }

    def head_bucket(self, Bucket: str) -> dict[str, Any]:  # noqa: N803
        if Bucket not in self.buckets:
            raise ClientError(
                {
                    "Error": {"Code": "NoSuchBucket", "Message": "missing"},
                    "ResponseMetadata": {"HTTPStatusCode": 404},
                },
                "HeadBucket",
            )
        return {}

    def list_buckets(self) -> dict[str, Any]:
        return {"Buckets": [{"Name": name} for name in self.buckets]}

    def create_bucket(self, Bucket: str) -> dict[str, Any]:  # noqa: N803
        self.created_buckets.append(Bucket)
        self.buckets.setdefault(Bucket, {})
        return {}

    def delete_bucket(self, Bucket: str) -> dict[str, Any]:  # noqa: N803
        self.deleted_buckets.append(Bucket)
        self.buckets.pop(Bucket, None)
        return {}

    def upload_fileobj(self, Fileobj, Bucket, Key, ExtraArgs=None) -> None:  # noqa: N803
        self.seed(Bucket, Key, Fileobj.read(), (ExtraArgs or {}).get("ContentType"))

    def delete_objects(self, Bucket: str, Delete: dict) -> dict[str, Any]:  # noqa: N803
        for item in Delete.get("Objects", []):
            self.buckets.get(Bucket, {}).pop(item["Key"], None)
            self.deleted.append((Bucket, item["Key"]))
        return {}

    def get_paginator(self, name: str):
        if name != "list_objects_v2":
            raise AssertionError(f"unexpected paginator {name}")
        return _FakePaginator(self)


class _FakePaginator:
    def __init__(self, store: FakeS3) -> None:
        self._store = store

    def paginate(self, Bucket: str, Prefix: str = ""):  # noqa: N803
        contents = [
            {"Key": key, "Size": len(item["body"])}
            for key, item in sorted(self._store.buckets.get(Bucket, {}).items())
            if key.startswith(Prefix)
        ]
        yield {"Contents": contents}


class FakeCursor:
    def __init__(self, connection: "FakeConnection") -> None:
        self._connection = connection
        self._rows: list[tuple] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        return None

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._rows = self._connection.answer(sql, params)

    def fetchall(self) -> list[tuple]:
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConnection:
    """Answers the specific queries the validation engine issues.

    Deliberately not a general SQL engine: each handler is matched by a
    distinctive fragment, and an unrecognised query raises, so a change to
    the production queries cannot silently pass against a permissive double.
    """

    def __init__(
        self,
        *,
        tables: dict[str, set[str]],
        foreign_keys: set[tuple[str, str, str]],
        row_counts: dict[str, int],
        invoices: list[tuple[str, str, int]],
        orphan_orders: int = 0,
        orphan_invoices: int = 0,
    ) -> None:
        self.tables = tables
        self.foreign_keys = foreign_keys
        self.row_counts = row_counts
        self.invoices = invoices
        self.orphan_orders = orphan_orders
        self.orphan_invoices = orphan_invoices
        self.readonly = False
        self.closed = False
        self.executed: list[str] = []

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def set_session(self, readonly: bool = False, autocommit: bool = False) -> None:
        self.readonly = readonly

    def close(self) -> None:
        self.closed = True

    def answer(self, sql: str, params: tuple) -> list[tuple]:
        import psycopg2

        self.executed.append(sql)
        normalised = " ".join(sql.split())

        if "information_schema.columns" in normalised:
            return [(t, c) for t, cols in self.tables.items() for c in cols]
        if "constraint_type = 'FOREIGN KEY'" in normalised:
            return sorted(self.foreign_keys)
        if "LEFT JOIN customers c ON c.id = o.customer_id WHERE c.id IS NULL" in normalised:
            return [(self.orphan_orders,)]
        if "LEFT JOIN orders o ON o.id = i.order_id WHERE o.id IS NULL" in normalised:
            return [(self.orphan_invoices,)]
        if normalised.startswith("SELECT count(*) FROM"):
            table = normalised.split('"')[1] if '"' in normalised else ""
            if table not in self.tables:
                raise psycopg2.Error(f'relation "{table}" does not exist')
            return [(self.row_counts.get(table, 0),)]
        if "SELECT invoice_number, file_key, file_size_bytes FROM invoices" in normalised:
            return list(self.invoices)
        if "GROUP BY c.name" in normalised:
            return [("Acme", 2)]
        if "JOIN orders o ON o.id = i.order_id JOIN customers c" in normalised:
            return [(number, 10, "a@example.com") for number, _, _ in self.invoices]
        if "GROUP BY status" in normalised:
            return [("paid", 1, 10)]
        if normalised == "SELECT 1":
            return [(1,)]
        raise AssertionError(f"unexpected query: {normalised}")
