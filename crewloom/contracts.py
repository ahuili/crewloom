"""Minimal backend, object store, job queue, and runtime contracts.

These protocols define the testable boundary shared by the local host backend
and the upcoming cloud team backend without tying business logic to SQLite,
PostgreSQL, Redis, MinIO, or a cloud vendor SDK.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import shutil
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .base import digest, dump, now, require, uid

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$")
SAFE_KEY_PART_RE = re.compile(r"^[A-Za-z0-9._-]{1,180}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_PART_SIZE = 5 * 1024 * 1024
DEFAULT_SIGNED_TTL_MS = 300_000


def _validate_tenant_key(team_id: str, object_key: str) -> str:
    require(isinstance(team_id, str) and bool(SAFE_ID_RE.fullmatch(team_id)), "无效的团队标识。", 400)
    require(isinstance(object_key, str) and bool(object_key) and len(object_key) <= 512, "无效的对象路径。", 400)
    parts = object_key.split("/")
    require(
        len(parts) >= 2
        and parts[0] == team_id
        and all(part not in (".", "..") and SAFE_KEY_PART_RE.fullmatch(part) for part in parts),
        "对象路径必须归属于当前团队且不含非法字符。",
        400,
    )
    return object_key


def _validate_sha256(value: str) -> str:
    require(isinstance(value, str) and bool(SHA256_RE.fullmatch(value.lower())), "SHA-256 摘要格式无效。", 400)
    return value.lower()


@dataclass(frozen=True)
class TeamEvent:
    team_id: str
    action: str
    payload: dict[str, Any]
    actor_id: str = ""
    room_id: str = ""
    topic_id: str = ""
    permission_version: int = 1


@dataclass(frozen=True)
class SyncPage:
    revision: int
    cursor: str
    next_cursor: str
    state: dict[str, Any]
    has_more: bool = False
    permission_version: int = 1


@dataclass(frozen=True)
class EventReceipt:
    idempotency_key: str
    revision: int
    event_id: str
    payload: dict[str, Any]
    replayed: bool = False


@dataclass(frozen=True)
class UploadRequest:
    team_id: str
    room_id: str
    actor_id: str
    filename: str
    size: int
    mime: str
    expected_sha256: str
    part_size: int = DEFAULT_PART_SIZE


@dataclass(frozen=True)
class UploadSession:
    upload_id: str
    team_id: str
    object_key: str
    part_size: int
    upload_urls: dict[int, str]
    expires_at: int
    backend: str
    expected_sha256: str = ""
    expected_size: int = 0
    mime: str = "application/octet-stream"


@dataclass(frozen=True)
class PartItem:
    part_number: int
    size: int
    sha256: str
    etag: str = ""


@dataclass(frozen=True)
class PartManifest:
    parts: tuple[PartItem, ...]
    total_size: int
    sha256: str
    mime: str


@dataclass(frozen=True)
class FileRecord:
    file_id: str
    team_id: str
    room_id: str
    object_key: str
    filename: str
    size: int
    mime: str
    sha256: str
    version: int = 1
    status: str = "completed"
    post_id: str = ""


@dataclass(frozen=True)
class DownloadGrant:
    file_id: str
    team_id: str
    object_key: str
    url: str
    expires_at: int
    sha256: str
    permission_version: int
    actor_id: str = ""
    signature: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SearchQuery:
    team_id: str
    actor_id: str
    text: str
    room_id: str = ""
    limit: int = 50


@dataclass(frozen=True)
class SearchPage:
    posts: list[dict[str, Any]]
    moments: list[dict[str, Any]]
    total: int
    permission_version: int = 1


@dataclass(frozen=True)
class RuntimeRequest:
    team_id: str
    room_id: str
    topic_id: str
    actor_id: str
    question: str
    idempotency_key: str
    permission_version: int = 1
    read_only: bool = True
    reply_post_id: str = ""


@dataclass(frozen=True)
class RuntimeReceipt:
    request_id: str
    idempotency_key: str
    status: str
    answer: str
    citations: list[str]
    basis: str
    pending_approval: bool
    permission_version: int
    provider_layer: str
    provider_name: str
    prompt_hash: str
    replayed: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class JobSpec:
    team_id: str
    kind: str
    payload: dict[str, Any]
    idempotency_key: str
    actor_id: str = ""
    permission_version: int = 1
    max_attempts: int = 3
    lease_ms: int = 60_000


@dataclass
class QueuedJob:
    job_id: str
    team_id: str
    kind: str
    payload: dict[str, Any]
    idempotency_key: str
    actor_id: str
    permission_version: int
    state: str
    attempts: int
    max_attempts: int
    lease_ms: int
    lease_token: str = ""
    lease_until: int = 0
    created_at: int = 0
    updated_at: int = 0
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    replayed: bool = False


@dataclass(frozen=True)
class RuntimeContext:
    team_id: str
    room_id: str
    topic_id: str
    actor_id: str
    question: str
    messages: list[dict[str, Any]]
    authorized_text: str = ""
    permission_version: int = 1
    read_only: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeAnswer:
    provider_layer: str
    provider_name: str
    answer: str
    citations: list[str]
    basis: str = ""
    pending_approval: bool = False
    abstained: bool = False
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0
    prompt_hash: str = ""
    error: str = ""


@runtime_checkable
class TeamBackend(Protocol):
    def sync(self, cursor: str | None, *, idempotency_key: str) -> SyncPage: ...

    def append_event(self, event: TeamEvent, *, idempotency_key: str) -> EventReceipt: ...

    def get_file_upload(self, request: UploadRequest) -> UploadSession: ...

    def complete_file_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord: ...

    def issue_file_download(self, file_id: str) -> DownloadGrant: ...

    def search(self, query: SearchQuery) -> SearchPage: ...

    def request_runtime(self, request: RuntimeRequest) -> RuntimeReceipt: ...


@runtime_checkable
class ObjectStore(Protocol):
    def create_multipart_upload(
        self,
        team_id: str,
        object_key: str,
        *,
        mime: str,
        size: int,
        expected_sha256: str,
        part_size: int = DEFAULT_PART_SIZE,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
    ) -> UploadSession: ...

    def put_part(self, upload_id: str, part_number: int, data: bytes) -> PartItem: ...

    def complete_multipart_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord: ...

    def issue_download_url(
        self,
        team_id: str,
        object_key: str,
        *,
        file_id: str,
        permission_version: int,
        actor_id: str = "",
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
    ) -> DownloadGrant: ...

    def verify_download_grant(
        self,
        grant: DownloadGrant,
        *,
        current_permission_version: int,
        now_ms: int | None = None,
    ) -> bool: ...

    def read_object(self, team_id: str, object_key: str) -> bytes: ...

    def delete_object(self, team_id: str, object_key: str) -> bool: ...


@runtime_checkable
class JobQueue(Protocol):
    def enqueue(self, spec: JobSpec) -> QueuedJob: ...

    def claim(self, worker_id: str, *, now_ms: int | None = None) -> QueuedJob | None: ...

    def complete(self, job_id: str, lease_token: str, result: dict[str, Any]) -> QueuedJob: ...

    def fail(
        self,
        job_id: str,
        lease_token: str,
        error: str,
        *,
        retryable: bool = True,
        now_ms: int | None = None,
    ) -> QueuedJob: ...

    def invalidate_permission(self, team_id: str, actor_id: str, min_permission_version: int) -> int: ...

    def get(self, job_id: str) -> QueuedJob | None: ...

    def stats(self, team_id: str | None = None) -> dict[str, int]: ...


@runtime_checkable
class RuntimeProvider(Protocol):
    def info(self) -> dict[str, Any]: ...

    def answer(self, ctx: RuntimeContext) -> RuntimeAnswer: ...


class LocalObjectStore:
    """Filesystem-backed ObjectStore with multipart checksums and short-lived HMAC grants."""

    def __init__(self, root: str | Path, *, signing_secret: str | None = None, base_url: str = "local://objects"):
        self.root = Path(root).resolve()
        self.objects_dir = self.root / "objects"
        self.staging_dir = self.root / "staging"
        self.objects_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.staging_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        self._secret = (signing_secret or secrets.token_hex(32)).encode("utf-8")
        self.base_url = base_url.rstrip("/")
        self._lock = threading.RLock()
        self._uploads: dict[str, dict[str, Any]] = {}
        self._metadata: dict[str, dict[str, Any]] = {}

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def sign_download_token(
        self,
        team_id: str,
        file_id: str,
        actor_id: str,
        permission_version: int,
        expires_at: int,
    ) -> str:
        return self._sign(f"DL:{team_id}:{file_id}:{actor_id}:{permission_version}:{expires_at}")

    def _object_path(self, team_id: str, object_key: str) -> Path:
        _validate_tenant_key(team_id, object_key)
        target = (self.objects_dir / object_key).resolve()
        require(target.is_relative_to(self.objects_dir), "对象路径越界。", 400)
        return target

    def create_multipart_upload(
        self,
        team_id: str,
        object_key: str,
        *,
        mime: str,
        size: int,
        expected_sha256: str,
        part_size: int = DEFAULT_PART_SIZE,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
    ) -> UploadSession:
        _validate_tenant_key(team_id, object_key)
        require(isinstance(size, int) and size > 0, "文件大小必须大于 0。", 400)
        require(isinstance(part_size, int) and part_size > 0, "分片大小无效。", 400)
        require(isinstance(mime, str) and bool(mime.strip()) and len(mime) <= 128, "MIME 类型无效。", 400)
        expected = _validate_sha256(expected_sha256)
        upload_id = "upl_" + uid()
        expires_at = now() + max(1_000, expires_in_ms)
        part_count = (size + part_size - 1) // part_size
        upload_urls: dict[int, str] = {}
        for part_no in range(1, part_count + 1):
            sig = self._sign(f"PUT:{upload_id}:{team_id}:{object_key}:{part_no}:{expires_at}")
            query = urllib.parse.urlencode({"part": part_no, "expires": expires_at, "sig": sig})
            upload_urls[part_no] = f"{self.base_url}/uploads/{upload_id}?{query}"
        stage_dir = self.staging_dir / upload_id
        stage_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        with self._lock:
            self._uploads[upload_id] = {
                "upload_id": upload_id,
                "team_id": team_id,
                "object_key": object_key,
                "mime": mime.strip(),
                "size": size,
                "expected_sha256": expected,
                "part_size": part_size,
                "expires_at": expires_at,
                "completed": False,
                "parts": {},
            }
        return UploadSession(
            upload_id=upload_id,
            team_id=team_id,
            object_key=object_key,
            part_size=part_size,
            upload_urls=upload_urls,
            expires_at=expires_at,
            backend="local",
            expected_sha256=expected,
            expected_size=size,
            mime=mime.strip(),
        )

    def put_part(self, upload_id: str, part_number: int, data: bytes) -> PartItem:
        require(isinstance(part_number, int) and part_number >= 1, "分片编号无效。", 400)
        require(isinstance(data, (bytes, bytearray)) and len(data) > 0, "分片内容不能为空。", 400)
        with self._lock:
            session = self._uploads.get(upload_id)
            require(session and not session["completed"], "上传会话不存在或已完成。", 404)
            require(now() <= session["expires_at"], "上传会话已过期。", 409)
            require(len(data) <= session["part_size"], "分片超出约定大小。", 400)
            part_hash = digest(bytes(data))
            part_path = self.staging_dir / upload_id / f"{part_number:06d}.part"
            part_path.write_bytes(bytes(data))
            item = PartItem(part_number=part_number, size=len(data), sha256=part_hash, etag=part_hash[:32])
            session["parts"][part_number] = item
            return item

    def complete_multipart_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord:
        with self._lock:
            session = self._uploads.get(upload_id)
            require(session is not None, "上传会话不存在。", 404)
            require(not session["completed"], "上传会话已完成。", 409)
            require(manifest.mime.strip() == session["mime"], "MIME 类型与上传会话不一致。", 409)
            manifest_hash = _validate_sha256(manifest.sha256)
            require(manifest_hash == session["expected_sha256"], "文件 SHA-256 校验失败。", 409)
            require(manifest.total_size == session["size"], "文件总大小与上传会话不一致。", 409)
            require(bool(manifest.parts), "分片清单不能为空。", 400)

            ordered = sorted(manifest.parts, key=lambda p: p.part_number)
            expected_numbers = list(range(1, len(ordered) + 1))
            require([p.part_number for p in ordered] == expected_numbers, "分片序号不连续。", 409)

            hasher = hashlib.sha256()
            total_written = 0
            chunks: list[bytes] = []
            for part in ordered:
                recorded = session["parts"].get(part.part_number)
                require(recorded is not None, f"缺少分片 {part.part_number}。", 409)
                require(
                    recorded.size == part.size and recorded.sha256 == _validate_sha256(part.sha256),
                    f"分片 {part.part_number} 校验不一致。",
                    409,
                )
                part_path = self.staging_dir / upload_id / f"{part.part_number:06d}.part"
                raw = part_path.read_bytes()
                require(len(raw) == part.size and digest(raw) == recorded.sha256, "分片内容损坏。", 409)
                hasher.update(raw)
                total_written += len(raw)
                chunks.append(raw)

            require(total_written == session["size"], "合并后的文件大小不一致。", 409)
            actual_hash = hasher.hexdigest()
            require(actual_hash == session["expected_sha256"], "合并后的 SHA-256 不一致。", 409)

            target = self._object_path(session["team_id"], session["object_key"])
            target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            temp_target = target.with_suffix(".tmp-" + uid())
            with temp_target.open("wb") as handle:
                for chunk in chunks:
                    handle.write(chunk)
            temp_target.replace(target)
            shutil.rmtree(self.staging_dir / upload_id, ignore_errors=True)

            session["completed"] = True
            file_id = "file_" + uid()
            self._metadata[session["object_key"]] = {
                "file_id": file_id,
                "team_id": session["team_id"],
                "size": total_written,
                "mime": session["mime"],
                "sha256": actual_hash,
            }
            return FileRecord(
                file_id=file_id,
                team_id=session["team_id"],
                room_id="",
                object_key=session["object_key"],
                filename=Path(session["object_key"]).name,
                size=total_written,
                mime=session["mime"],
                sha256=actual_hash,
                status="completed",
            )

    def issue_download_url(
        self,
        team_id: str,
        object_key: str,
        *,
        file_id: str,
        permission_version: int,
        actor_id: str = "",
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
    ) -> DownloadGrant:
        target = self._object_path(team_id, object_key)
        require(target.is_file(), "对象不存在。", 404)
        meta = self._metadata.get(object_key)
        sha256 = meta["sha256"] if meta else digest(target.read_bytes())
        expires_at = now() + max(1_000, expires_in_ms)
        sig = self._sign(f"GET:{team_id}:{object_key}:{file_id}:{actor_id}:{permission_version}:{expires_at}")
        query = urllib.parse.urlencode(
            {
                "file_id": file_id,
                "pv": permission_version,
                "expires": expires_at,
                "sig": sig,
            }
        )
        return DownloadGrant(
            file_id=file_id,
            team_id=team_id,
            object_key=object_key,
            url=f"{self.base_url}/download/{urllib.parse.quote(object_key)}?{query}",
            expires_at=expires_at,
            sha256=sha256,
            permission_version=permission_version,
            actor_id=actor_id,
            signature=sig,
        )

    def verify_download_grant(
        self,
        grant: DownloadGrant,
        *,
        current_permission_version: int,
        now_ms: int | None = None,
    ) -> bool:
        current = now() if now_ms is None else now_ms
        if current > grant.expires_at:
            return False
        if grant.permission_version < current_permission_version:
            return False
        expected = self._sign(
            f"GET:{grant.team_id}:{grant.object_key}:{grant.file_id}:{grant.actor_id}:{grant.permission_version}:{grant.expires_at}"
        )
        return hmac.compare_digest(expected, grant.signature)

    def read_object(self, team_id: str, object_key: str) -> bytes:
        target = self._object_path(team_id, object_key)
        require(target.is_file(), "对象不存在。", 404)
        return target.read_bytes()

    def delete_object(self, team_id: str, object_key: str) -> bool:
        target = self._object_path(team_id, object_key)
        if not target.is_file():
            return False
        target.unlink()
        self._metadata.pop(object_key, None)
        return True


class SignedURLObjectStore:
    """Facade over real S3v4 (MinIO) and Alibaba Cloud OSS V4 presigned URL signers.

    Long-term object storage credentials stay strictly inside this server-side adapter and
    are never serialized into client responses or logs.
    """

    def __init__(
        self,
        *,
        backend: str,
        endpoint: str,
        bucket: str,
        access_key_id: str,
        access_key_secret: str,
        region: str = "cn-hangzhou",
        public_endpoint: str = "",
        security_token: str = "",
        request_fn: Any | None = None,
    ):
        from .cloud.object_store import build_remote_object_store

        self._impl = build_remote_object_store(
            backend=backend,
            endpoint=endpoint,
            bucket=bucket,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
            region=region,
            public_endpoint=public_endpoint,
            security_token=security_token,
            request_fn=request_fn,
        )
        self.backend = self._impl.backend
        self.endpoint = self._impl.endpoint
        self.bucket = self._impl.bucket
        self.region = self._impl.region

    def __repr__(self) -> str:
        return f"SignedURLObjectStore(backend={self.backend!r}, bucket={self.bucket!r}, region={self.region!r})"

    def build_upload_session(self, req: UploadRequest, *, expires_in_ms: int = DEFAULT_SIGNED_TTL_MS) -> UploadSession:
        return self._impl.build_upload_session(req, expires_in_ms=expires_in_ms)

    def build_download_grant(
        self,
        *,
        file_id: str,
        team_id: str,
        object_key: str,
        sha256: str,
        permission_version: int,
        actor_id: str = "",
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
    ) -> DownloadGrant:
        return self._impl.issue_download_url(
            team_id,
            object_key,
            file_id=file_id,
            permission_version=permission_version,
            actor_id=actor_id,
            sha256=sha256,
            expires_in_ms=expires_in_ms,
        )

    def verify_download_grant(
        self,
        grant: DownloadGrant,
        *,
        current_permission_version: int,
        now_ms: int | None = None,
    ) -> bool:
        return self._impl.verify_download_grant(
            grant,
            current_permission_version=current_permission_version,
            now_ms=now_ms,
        )


class InMemoryJobQueue:
    """Thread-safe JobQueue with idempotency, leases, retries, dead-letter, and permission invalidation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, QueuedJob] = {}
        self._order: list[str] = []
        self._by_idempotency: dict[tuple[str, str], tuple[str, str]] = {}

    def enqueue(self, spec: JobSpec) -> QueuedJob:
        require(bool(spec.team_id) and bool(SAFE_ID_RE.fullmatch(spec.team_id)), "无效的团队标识。", 400)
        require(bool(spec.kind.strip()), "任务类型不能为空。", 400)
        require(bool(spec.idempotency_key.strip()), "缺少幂等键。", 400)
        require(spec.max_attempts >= 1 and spec.lease_ms >= 100, "任务重试或租约配置无效。", 400)
        fingerprint = digest(dump({"kind": spec.kind, "payload": spec.payload, "actor_id": spec.actor_id}))
        key = (spec.team_id, spec.idempotency_key)
        with self._lock:
            existing = self._by_idempotency.get(key)
            if existing:
                job_id, prior_fp = existing
                require(prior_fp == fingerprint, "请勿将同一幂等键复用于不同任务。", 409)
                job = self._jobs[job_id]
                return QueuedJob(**{**job.__dict__, "replayed": True})
            ts = now()
            job = QueuedJob(
                job_id="job_" + uid(),
                team_id=spec.team_id,
                kind=spec.kind,
                payload=dict(spec.payload),
                idempotency_key=spec.idempotency_key,
                actor_id=spec.actor_id,
                permission_version=spec.permission_version,
                state="queued",
                attempts=0,
                max_attempts=spec.max_attempts,
                lease_ms=spec.lease_ms,
                created_at=ts,
                updated_at=ts,
            )
            self._jobs[job.job_id] = job
            self._order.append(job.job_id)
            self._by_idempotency[key] = (job.job_id, fingerprint)
            return QueuedJob(**job.__dict__)

    def claim(self, worker_id: str, *, now_ms: int | None = None) -> QueuedJob | None:
        require(bool(worker_id.strip()), "worker_id 不能为空。", 400)
        current = now() if now_ms is None else now_ms
        with self._lock:
            for job_id in self._order:
                job = self._jobs[job_id]
                expired_lease = job.state == "running" and job.lease_until <= current
                if job.state == "queued" or expired_lease:
                    if job.attempts >= job.max_attempts:
                        job.state = "dead_letter"
                        job.lease_token = ""
                        job.lease_until = 0
                        job.updated_at = current
                        job.error = job.error or "lease expired after max attempts"
                        continue
                    job.state = "running"
                    job.attempts += 1
                    job.lease_token = f"{worker_id}:{uid()}"
                    job.lease_until = current + job.lease_ms
                    job.updated_at = current
                    return QueuedJob(**job.__dict__)
            return None

    def complete(self, job_id: str, lease_token: str, result: dict[str, Any]) -> QueuedJob:
        with self._lock:
            job = self._jobs.get(job_id)
            require(job is not None, "任务不存在。", 404)
            require(job.state == "running" and job.lease_token == lease_token, "任务租约已失效或已被接管。", 409)
            job.state = "done"
            job.lease_token = ""
            job.lease_until = 0
            job.result = dict(result)
            job.error = ""
            job.updated_at = now()
            return QueuedJob(**job.__dict__)

    def fail(
        self,
        job_id: str,
        lease_token: str,
        error: str,
        *,
        retryable: bool = True,
        now_ms: int | None = None,
    ) -> QueuedJob:
        current = now() if now_ms is None else now_ms
        with self._lock:
            job = self._jobs.get(job_id)
            require(job is not None, "任务不存在。", 404)
            require(job.state == "running" and job.lease_token == lease_token, "任务租约已失效或已被接管。", 409)
            job.lease_token = ""
            job.lease_until = 0
            job.error = error[:500]
            job.updated_at = current
            if retryable and job.attempts < job.max_attempts:
                job.state = "queued"
            else:
                job.state = "dead_letter"
            return QueuedJob(**job.__dict__)

    def invalidate_permission(self, team_id: str, actor_id: str, min_permission_version: int) -> int:
        cancelled = 0
        with self._lock:
            for job in self._jobs.values():
                if (
                    job.team_id == team_id
                    and job.actor_id == actor_id
                    and job.permission_version < min_permission_version
                    and job.state in ("queued", "running")
                ):
                    job.state = "cancelled"
                    job.lease_token = ""
                    job.lease_until = 0
                    job.error = "permission version revoked"
                    job.updated_at = now()
                    cancelled += 1
        return cancelled

    def get(self, job_id: str) -> QueuedJob | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return QueuedJob(**job.__dict__) if job else None

    def stats(self, team_id: str | None = None) -> dict[str, int]:
        counts = {"queued": 0, "running": 0, "done": 0, "dead_letter": 0, "cancelled": 0}
        with self._lock:
            for job in self._jobs.values():
                if team_id and job.team_id != team_id:
                    continue
                counts[job.state] = counts.get(job.state, 0) + 1
        return counts
