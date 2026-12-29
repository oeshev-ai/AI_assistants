"""S3-слой ловит ошибки хранилища и не маскирует сбои кода."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.storage.s3_storage import (
    TRANSCRIPT_PREFIX,
    TRANSCRIPT_RETENTION_DAYS,
    TRANSCRIPT_URL_SECONDS,
    S3Config,
    S3NotFoundError,
    S3Storage,
    S3StorageError,
    _cors_origin,
    upload_cors_rule,
)


def _storage(client: Any) -> S3Storage:
    storage = S3Storage.__new__(S3Storage)
    storage.config = S3Config(
        endpoint="https://storage.yandexcloud.net",
        region="ru-central1",
        bucket="bucket",
        access_key_id="key",
        secret_access_key="secret",
    )
    storage._client = client
    storage._upload_cors_id = "assist-tg-upload"
    return storage


def _client_error(code: str, *, status: int, operation: str) -> Exception:
    from botocore.exceptions import ClientError

    return ClientError(
        {
            "Error": {"Code": code, "Message": "https://secret.example/internal"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation,
    )


class _Boom:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def generate_presigned_url(self, *_args: Any, **_kwargs: Any) -> str:
        raise self._error

    def upload_file(self, *_args: Any, **_kwargs: Any) -> None:
        raise self._error

    def head_object(self, **_kwargs: Any) -> dict[str, Any]:
        raise self._error

    def delete_object(self, **_kwargs: Any) -> None:
        raise self._error


@pytest.mark.asyncio
async def test_presign_wraps_s3_error_without_its_text() -> None:
    storage = _storage(
        _Boom(_client_error("AccessDenied", status=403, operation="PutObject"))
    )
    with pytest.raises(S3StorageError) as caught:
        await storage.create_presigned_put(
            object_key="uploads/a", content_type="audio/wav"
        )
    assert "secret.example" not in str(caught.value)
    assert not isinstance(caught.value, S3NotFoundError)


@pytest.mark.asyncio
async def test_presign_lets_programming_errors_through() -> None:
    storage = _storage(_Boom(AttributeError("bug")))
    with pytest.raises(AttributeError):
        await storage.create_presigned_put(
            object_key="uploads/a", content_type="audio/wav"
        )


@pytest.mark.asyncio
async def test_head_missing_is_not_found() -> None:
    storage = _storage(_Boom(_client_error("404", status=404, operation="HeadObject")))
    with pytest.raises(S3NotFoundError):
        await storage.head_object("uploads/missing")


@pytest.mark.asyncio
async def test_head_access_denied_is_not_missing() -> None:
    storage = _storage(
        _Boom(_client_error("AccessDenied", status=403, operation="HeadObject"))
    )
    with pytest.raises(S3StorageError) as caught:
        await storage.head_object("uploads/secret")
    assert not isinstance(caught.value, S3NotFoundError)
    assert "secret.example" not in str(caught.value)


@pytest.mark.asyncio
async def test_delete_swallows_s3_error_only() -> None:
    storage = _storage(
        _Boom(_client_error("InternalError", status=500, operation="DeleteObject"))
    )
    await storage.delete_object("uploads/a")

    broken = _storage(_Boom(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        await broken.delete_object("uploads/a")


class _Body:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0
        self.closed = False

    def read(self, size: int) -> bytes:
        if self._offset >= len(self._payload):
            return b""
        part = self._payload[self._offset : self._offset + size]
        self._offset += len(part)
        return part

    def close(self) -> None:
        self.closed = True


class _Get:
    def __init__(self, payload: bytes, *, content_length: int | None = None) -> None:
        self.body = _Body(payload)
        self._length = len(payload) if content_length is None else content_length

    def get_object(self, **_kwargs: Any) -> dict[str, Any]:
        return {"ContentLength": self._length, "Body": self.body}


@pytest.mark.asyncio
async def test_download_file_streams_without_joining(tmp_path: Path) -> None:
    payload = b"abcdefghij"
    client = _Get(payload)
    storage = _storage(client)
    destination = tmp_path / "object.bin"
    await storage.download_file("uploads/a", destination, max_bytes=100)
    assert destination.read_bytes() == payload
    assert client.body.closed


class _Signer:
    def __init__(self) -> None:
        self.operation = ""
        self.kwargs: dict[str, Any] = {}

    def generate_presigned_url(self, operation: str, **kwargs: Any) -> str:
        self.operation = operation
        self.kwargs = kwargs
        return (
            "https://storage.yandexcloud.net/bucket/transcripts/a.txt"
            "?X-Amz-Signature=abc"
        )


@pytest.mark.asyncio
async def test_presign_get_signs_download_without_leaking_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.storage.s3_endpoint.guard_s3_request", lambda *_a, **_k: None
    )
    client = _Signer()
    storage = _storage(client)
    url = await storage.create_presigned_get(
        "transcripts/a.txt", expires_in=TRANSCRIPT_URL_SECONDS
    )
    assert client.operation == "get_object"
    assert client.kwargs["ExpiresIn"] == TRANSCRIPT_URL_SECONDS
    assert client.kwargs["HttpMethod"] == "GET"
    assert client.kwargs["Params"]["Key"] == "transcripts/a.txt"
    assert "X-Amz-Signature=abc" in url


@pytest.mark.asyncio
async def test_presign_get_wraps_s3_error_without_its_text() -> None:
    storage = _storage(
        _Boom(_client_error("AccessDenied", status=403, operation="GetObject"))
    )
    with pytest.raises(S3StorageError) as caught:
        await storage.create_presigned_get("transcripts/a.txt", expires_in=60)
    assert "secret.example" not in str(caught.value)


class _Lifecycle:
    def __init__(
        self,
        rules: list[dict[str, Any]] | None = None,
        get_error: BaseException | None = None,
    ) -> None:
        self._rules = list(rules or [])
        self._get_error = get_error
        self.gets = 0
        self.put: dict[str, Any] | None = None

    def get_bucket_lifecycle_configuration(self, **_kwargs: Any) -> dict[str, Any]:
        self.gets += 1
        if self._get_error is not None:
            raise self._get_error
        return {"Rules": self._rules}

    def put_bucket_lifecycle_configuration(self, **kwargs: Any) -> None:
        self.put = kwargs


def _put_rules(client: _Lifecycle) -> list[dict[str, Any]]:
    assert client.put is not None
    rules = client.put["LifecycleConfiguration"]["Rules"]
    assert isinstance(rules, list)
    return rules


@pytest.mark.asyncio
async def test_transcript_lifecycle_is_created_when_the_bucket_has_none() -> None:
    client = _Lifecycle(
        get_error=_client_error(
            "NoSuchLifecycleConfiguration", status=404, operation="GetBucketLifecycle"
        )
    )
    storage = _storage(client)
    await storage.ensure_transcript_lifecycle()
    rules = _put_rules(client)
    assert rules == [
        {
            "ID": "expire-transcripts",
            "Status": "Enabled",
            "Filter": {"Prefix": TRANSCRIPT_PREFIX},
            "Expiration": {"Days": TRANSCRIPT_RETENTION_DAYS},
        }
    ]
    await storage.ensure_transcript_lifecycle()
    assert client.gets == 1


@pytest.mark.asyncio
async def test_transcript_lifecycle_keeps_other_rules() -> None:
    foreign = {
        "ID": "expire-uploads",
        "Status": "Enabled",
        "Filter": {"Prefix": "uploads/"},
        "Expiration": {"Days": 1},
        "ResponseMetadata": {"secret": "https://secret.example/internal"},
    }
    client = _Lifecycle(rules=[foreign])
    storage = _storage(client)
    await storage.ensure_transcript_lifecycle()
    rules = _put_rules(client)
    assert rules[0] == {
        "ID": "expire-uploads",
        "Status": "Enabled",
        "Filter": {"Prefix": "uploads/"},
        "Expiration": {"Days": 1},
    }
    assert rules[1]["Filter"] == {"Prefix": "transcripts/"}
    assert rules[1]["Expiration"] == {"Days": 7}
    assert "secret.example" not in str(client.put)


@pytest.mark.asyncio
async def test_transcript_lifecycle_is_not_rewritten_when_it_matches() -> None:
    current = {
        "ID": "expire-transcripts",
        "Status": "Enabled",
        "Filter": {"Prefix": "transcripts/"},
        "Expiration": {"Days": 7},
    }
    client = _Lifecycle(rules=[current])
    storage = _storage(client)
    await storage.ensure_transcript_lifecycle()
    await storage.ensure_transcript_lifecycle()
    assert client.put is None
    assert client.gets == 1


@pytest.mark.asyncio
async def test_transcript_lifecycle_replaces_a_different_transcript_rule() -> None:
    stale = {
        "ID": "expire-transcripts",
        "Status": "Enabled",
        "Filter": {"Prefix": "transcripts/"},
        "Expiration": {"Days": 365},
    }
    client = _Lifecycle(rules=[stale])
    await _storage(client).ensure_transcript_lifecycle()
    rules = _put_rules(client)
    assert len(rules) == 1
    assert rules[0]["Expiration"] == {"Days": TRANSCRIPT_RETENTION_DAYS}


@pytest.mark.asyncio
async def test_transcript_lifecycle_does_not_put_when_the_read_fails() -> None:
    client = _Lifecycle(
        get_error=_client_error(
            "AccessDenied", status=403, operation="GetBucketLifecycle"
        )
    )
    with pytest.raises(S3StorageError) as caught:
        await _storage(client).ensure_transcript_lifecycle()
    assert client.put is None
    assert "secret.example" not in str(caught.value)


@pytest.mark.asyncio
async def test_transcript_lifecycle_lets_programming_errors_through() -> None:
    client = _Lifecycle(get_error=RuntimeError("bug"))
    with pytest.raises(RuntimeError):
        await _storage(client).ensure_transcript_lifecycle()
    assert client.put is None


@pytest.mark.asyncio
async def test_download_file_over_limit_removes_partial(tmp_path: Path) -> None:
    client = _Get(b"abcdefghij", content_length=0)
    storage = _storage(client)
    destination = tmp_path / "object.bin"
    destination.write_bytes(b"partial")
    with pytest.raises(S3StorageError):
        await storage.download_file("uploads/a", destination, max_bytes=4)
    assert not destination.exists()
    assert client.body.closed


class _Paginator:
    def __init__(self, pages: list[dict[str, Any]], error: BaseException | None = None):
        self._pages = pages
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def paginate(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._pages


class _ListClient:
    def __init__(self, paginator: _Paginator) -> None:
        self._paginator = paginator

    def get_paginator(self, name: str) -> _Paginator:
        assert name == "list_objects_v2"
        return self._paginator


@pytest.mark.asyncio
async def test_list_prefix_returns_keys_and_modified() -> None:
    modified = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
    paginator = _Paginator(
        [
            {
                "Contents": [
                    {"Key": "memory/tg/1/a.md", "LastModified": modified},
                    {"Key": "memory/tg/1/b.md", "LastModified": modified},
                ]
            },
            {"Contents": [{"Key": "memory/tg/2/c.md", "LastModified": modified}]},
        ]
    )
    storage = _storage(_ListClient(paginator))
    listed = await storage.list_prefix("memory/tg/")
    assert listed == [
        ("memory/tg/1/a.md", modified),
        ("memory/tg/1/b.md", modified),
        ("memory/tg/2/c.md", modified),
    ]
    assert paginator.calls == [{"Bucket": "bucket", "Prefix": "memory/tg/"}]


@pytest.mark.asyncio
async def test_list_prefix_returns_none_on_s3_error() -> None:
    paginator = _Paginator(
        [],
        error=_client_error("AccessDenied", status=403, operation="ListObjectsV2"),
    )
    storage = _storage(_ListClient(paginator))
    assert await storage.list_prefix("memory/tg/") is None


@pytest.mark.asyncio
async def test_list_prefix_lets_programming_errors_through() -> None:
    paginator = _Paginator([], error=RuntimeError("bug"))
    storage = _storage(_ListClient(paginator))
    with pytest.raises(RuntimeError):
        await storage.list_prefix("memory/tg/")


_ORIGIN_URLS = (
    "https://bot.example",
    "http://bot.example",
    "https://bot.example:8443",
    "http://bot.example:8080",
    "https://bot.example/",
    "http://bot.example/",
    "https://bot.example/upload/x?t=1",
    "http://bot.example/upload/",
    "https://bot.example:8443/upload/path/",
    "http://localhost",
    "https://localhost",
    "http://localhost:8080",
    "https://localhost:8443/",
    "http://localhost:8080/upload/x",
    "http://127.0.0.1:8080/",
)


def _tg_origin_before(public_base_url: str) -> str:
    """Вывод origin в ``main.py`` до выравнивания: ``scheme://netloc``."""
    from urllib.parse import urlsplit

    parts = urlsplit(public_base_url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return ""


@pytest.mark.parametrize("public_base_url", _ORIGIN_URLS)
def test_upload_cors_origin_matches_previous_tg_derivation(
    public_base_url: str,
) -> None:
    before = _tg_origin_before(public_base_url)
    after = _cors_origin(public_base_url)
    assert after == before


class _CopyClient:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {}


@pytest.mark.asyncio
async def test_copy_object_copies_inside_bucket() -> None:
    client = _CopyClient()
    storage = _storage(client)
    await storage.copy_object("uploads/tmp", "memory/tg/1/a.md")
    assert client.calls == [
        {
            "Bucket": "bucket",
            "Key": "memory/tg/1/a.md",
            "CopySource": {"Bucket": "bucket", "Key": "uploads/tmp"},
        }
    ]


@pytest.mark.asyncio
async def test_copy_object_wraps_s3_error() -> None:
    storage = _storage(
        _CopyClient(_client_error("NoSuchKey", status=404, operation="CopyObject"))
    )
    with pytest.raises(S3StorageError):
        await storage.copy_object("uploads/missing", "memory/tg/1/a.md")

    broken = _storage(_CopyClient(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        await broken.copy_object("uploads/tmp", "memory/tg/1/a.md")


class _CorsClient:
    def __init__(self, rules: list[dict[str, Any]] | None = None) -> None:
        self._rules = list(rules or [])
        self.put: dict[str, Any] | None = None
        self._missing = rules is None

    def get_bucket_cors(self, **_kwargs: Any) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        if self._missing and not self._rules:
            raise ClientError(
                {
                    "Error": {"Code": "NoSuchCORSConfiguration", "Message": "none"},
                    "ResponseMetadata": {"HTTPStatusCode": 404},
                },
                "GetBucketCors",
            )
        return {"CORSRules": self._rules}

    def put_bucket_cors(self, **kwargs: Any) -> None:
        self.put = kwargs
        self._missing = False
        self._rules = list(kwargs["CORSConfiguration"]["CORSRules"])


@pytest.mark.asyncio
async def test_ensure_upload_cors_derives_origin_from_public_base_url() -> None:
    client = _CorsClient()
    storage = _storage(client)
    await storage.ensure_upload_cors("https://bot.example/upload/x?t=1")
    assert client.put is not None
    rules = client.put["CORSConfiguration"]["CORSRules"]
    assert rules == [upload_cors_rule("https://bot.example")]
    client.put = None
    storage._upload_cors_origin = None
    await storage.ensure_upload_cors("https://bot.example")
    assert client.put is None


@pytest.mark.asyncio
async def test_two_cors_ids_do_not_overwrite_each_other() -> None:
    foreign = {
        "AllowedOrigins": ["https://other.example"],
        "AllowedMethods": ["GET"],
        "AllowedHeaders": ["*"],
    }
    client = _CorsClient(rules=[foreign])
    first = _storage(client)
    second = _storage(client)
    second._upload_cors_id = "assist-max-upload"
    await first.ensure_upload_cors("https://tg.example/upload")
    await second.ensure_upload_cors("https://max.example/upload")
    by_id = {str(rule.get("ID") or ""): rule for rule in client._rules}
    assert foreign in client._rules
    assert by_id["assist-tg-upload"]["AllowedOrigins"] == ["https://tg.example"]
    assert by_id["assist-max-upload"]["AllowedOrigins"] == ["https://max.example"]
    client.put = None
    first._upload_cors_origin = None
    second._upload_cors_origin = None
    await first.ensure_upload_cors("https://tg.example")
    await second.ensure_upload_cors("https://max.example")
    assert client.put is None
    assert len(client._rules) == 3
