"""Lớp lưu trữ tệp (Object Storage) cho hoá đơn PDF/ảnh, trace và backup audit.

- Mặc định lưu cục bộ (`LocalObjectStorage`) để unit test và CI không cần mạng.
- Khi bật cloud (`OPSAGENT_USE_CLOUD_DB=1` + cấu hình `S3_*` hoặc `R2_*`), dùng Object Storage chuẩn S3
  qua `boto3` (hỗ trợ **Neon Object Storage**, **Cloudflare R2**, **Tigris**, **Backblaze B2**, ...).
"""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Any, Protocol


class ObjectStorage(Protocol):
    """Giao diện lưu trữ tệp dùng chung giữa Local và Cloudflare R2."""

    def put_bytes(self, key: str, data: bytes, *, content_type: str | None = None) -> str: ...

    def put_file(self, key: str, path: Path | str, *, content_type: str | None = None) -> str: ...

    def get_bytes(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def list_keys(self, prefix: str = "") -> list[str]: ...

    def delete(self, key: str) -> None: ...


def _normalize_key(key: str) -> str:
    cleaned = key.replace("\\", "/").lstrip("/")
    if not cleaned or ".." in cleaned.split("/"):
        raise ValueError(f"Khoá lưu trữ không hợp lệ: {key!r}")
    return cleaned


class LocalObjectStorage:
    """Lưu tệp cục bộ trên ổ đĩa, cùng interface với `R2ObjectStorage`."""

    def __init__(self, root: Path | str = "var/objects") -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: str) -> Path:
        rel = _normalize_key(key)
        target = (self.root / rel).resolve()
        if self.root not in target.parents and target != self.root:
            raise ValueError(f"Đường dẫn vượt ngoài thư mục lưu trữ: {key!r}")
        return target

    def put_bytes(self, key: str, data: bytes, *, content_type: str | None = None) -> str:
        _ = content_type
        target = self._path_for(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return f"local://{_normalize_key(key)}"

    def put_file(self, key: str, path: Path | str, *, content_type: str | None = None) -> str:
        src = Path(path)
        return self.put_bytes(key, src.read_bytes(), content_type=content_type)

    def get_bytes(self, key: str) -> bytes:
        target = self._path_for(key)
        if not target.is_file():
            raise FileNotFoundError(key)
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        return self._path_for(key).is_file()

    def list_keys(self, prefix: str = "") -> list[str]:
        norm = prefix.replace("\\", "/").lstrip("/")
        keys: list[str] = []
        for path in sorted(self.root.rglob("*")):
            if path.is_file():
                rel = path.relative_to(self.root).as_posix()
                if not norm or rel.startswith(norm):
                    keys.append(rel)
        return keys

    def delete(self, key: str) -> None:
        target = self._path_for(key)
        if target.is_file():
            target.unlink()


class R2ObjectStorage:
    """Lưu tệp trên Object Storage chuẩn S3 (Neon Object Storage, Cloudflare R2, Tigris, B2) qua `boto3`."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        region_name: str = "auto",
        addressing_style: str | None = None,
        scheme: str = "r2",
        client: Any = None,
    ) -> None:
        self.endpoint_url = endpoint_url.rstrip("/")
        self.bucket = bucket
        self.region_name = region_name
        self.scheme = scheme
        if client is not None:
            self._client = client
        else:
            import boto3
            from botocore.config import Config

            cfg_kwargs: dict[str, Any] = {"signature_version": "s3v4"}
            if addressing_style:
                cfg_kwargs["s3"] = {"addressing_style": addressing_style}
            self._client = boto3.client(
                "s3",
                endpoint_url=self.endpoint_url,
                aws_access_key_id=access_key_id,
                aws_secret_access_key=secret_access_key,
                region_name=region_name or "auto",
                config=Config(**cfg_kwargs),
            )

    def put_bytes(self, key: str, data: bytes, *, content_type: str | None = None) -> str:
        norm = _normalize_key(key)
        kwargs: dict[str, Any] = {"Bucket": self.bucket, "Key": norm, "Body": data}
        if content_type:
            kwargs["ContentType"] = content_type
        self._client.put_object(**kwargs)
        return f"{self.scheme}://{self.bucket}/{norm}"

    def put_file(self, key: str, path: Path | str, *, content_type: str | None = None) -> str:
        src = Path(path)
        guessed = content_type or mimetypes.guess_type(src.name)[0] or "application/octet-stream"
        return self.put_bytes(key, src.read_bytes(), content_type=guessed)

    def get_bytes(self, key: str) -> bytes:
        norm = _normalize_key(key)
        resp = self._client.get_object(Bucket=self.bucket, Key=norm)
        return bytes(resp["Body"].read())

    def exists(self, key: str) -> bool:
        norm = _normalize_key(key)
        try:
            self._client.head_object(Bucket=self.bucket, Key=norm)
            return True
        except Exception:  # noqa: BLE001 — ClientError 404/NoSuchKey
            return False

    def list_keys(self, prefix: str = "") -> list[str]:
        norm = prefix.replace("\\", "/").lstrip("/")
        keys: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": norm}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._client.list_objects_v2(**kwargs)
            for item in resp.get("Contents") or []:
                keys.append(str(item["Key"]))
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        return sorted(keys)

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket, Key=_normalize_key(key))

    def ping(self) -> bool:
        self._client.head_bucket(Bucket=self.bucket)
        return True


S3ObjectStorage = R2ObjectStorage


def _resolve_s3_config(mode: str) -> tuple[str, str, str, str, str, str | None, str]:
    """Đọc cấu hình S3 chung (`S3_*`) hoặc Cloudflare R2 (`R2_*`)."""
    s3_endpoint = os.getenv("S3_ENDPOINT_URL", "").strip()
    s3_bucket = os.getenv("S3_BUCKET", "").strip()
    use_s3_vars = mode == "s3" or bool(s3_endpoint or s3_bucket)
    prefix = "S3" if use_s3_vars else "R2"
    endpoint = s3_endpoint if use_s3_vars else os.getenv("R2_ENDPOINT_URL", "").strip()
    bucket = s3_bucket if use_s3_vars else os.getenv("R2_BUCKET", "").strip()
    access_key = os.getenv(f"{prefix}_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv(f"{prefix}_SECRET_ACCESS_KEY", "").strip()
    region = (os.getenv(f"{prefix}_REGION") or os.getenv("AWS_REGION") or "auto").strip() or "auto"
    addr_style = (os.getenv(f"{prefix}_ADDRESSING_STYLE") or "").strip() or (
        "path" if "neon.tech" in endpoint.lower() else None
    )
    scheme = "s3" if use_s3_vars else "r2"
    return endpoint, bucket, access_key, secret_key, region, addr_style, scheme


def get_object_storage(
    *,
    local_root: Path | str = "var/objects",
    backend: str | None = None,
) -> LocalObjectStorage | R2ObjectStorage:
    """Chọn backend lưu trữ tệp: mặc định cục bộ, chuyển sang S3/R2 khi bật cloud."""
    mode = (backend or os.getenv("OPSAGENT_OBJECT_BACKEND") or "auto").strip().lower()
    use_cloud = os.getenv("OPSAGENT_USE_CLOUD_DB") == "1"
    endpoint, bucket, access_key, secret_key, region, addr_style, scheme = _resolve_s3_config(mode)

    if mode in {"r2", "s3"} or (mode == "auto" and use_cloud and endpoint and bucket):
        prefix = "S3" if scheme == "s3" else "R2"
        missing = [
            name
            for name, val in (
                (f"{prefix}_ENDPOINT_URL", endpoint),
                (f"{prefix}_BUCKET", bucket),
                (f"{prefix}_ACCESS_KEY_ID", access_key),
                (f"{prefix}_SECRET_ACCESS_KEY", secret_key),
            )
            if not val
        ]
        if missing:
            raise ValueError(f"Thiếu cấu hình Object Storage ({prefix}): {', '.join(missing)}")
        return R2ObjectStorage(
            endpoint_url=endpoint,
            bucket=bucket,
            access_key_id=access_key,
            secret_access_key=secret_key,
            region_name=region,
            addressing_style=addr_style,
            scheme=scheme,
        )
    return LocalObjectStorage(local_root)


def sync_directory_to_storage(storage: ObjectStorage, directory: Path | str, prefix: str) -> int:
    """Đồng bộ toàn bộ tệp trong thư mục lên ObjectStorage dưới tiền tố `prefix`."""
    base = Path(directory)
    if not base.is_dir():
        return 0
    count = 0
    clean_prefix = prefix.strip("/")
    for path in sorted(base.rglob("*")):
        if path.is_file():
            rel = path.relative_to(base).as_posix()
            key = f"{clean_prefix}/{rel}" if clean_prefix else rel
            storage.put_file(key, path)
            count += 1
    return count
