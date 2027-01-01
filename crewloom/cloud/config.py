"""Environment configuration for the Stage 2 cloud API and Worker adapters."""

from __future__ import annotations

import os
import socket
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..base import require
from ..contracts import SAFE_ID_RE
from .object_store import OSSV4ObjectStore, S3V4ObjectStore, build_remote_object_store


def _parse_host_port(url: str, default_port: int) -> tuple[str, int] | None:
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if not parsed.hostname:
        return None
    return parsed.hostname, parsed.port or default_port


def check_tcp(url: str, default_port: int, timeout: float = 1.5) -> dict[str, Any]:
    target = _parse_host_port(url, default_port)
    if not target:
        return {"configured": False, "reachable": True}
    host, port = target
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"configured": True, "reachable": True}
    except OSError:
        return {"configured": True, "reachable": False}


@dataclass(frozen=True)
class CloudConfig:
    host: str = "0.0.0.0"
    port: int = 8000
    database_url: str = ""
    redis_url: str = ""
    object_store_backend: str = "local"
    object_endpoint: str = ""
    object_public_endpoint: str = ""
    object_bucket: str = "crewloom-team-files"
    object_region: str = "cn-hangzhou"
    object_access_key_id: str = ""
    object_access_key_secret: str = ""
    object_security_token: str = ""
    signing_secret: str = ""
    storage_dir: str = "/tmp/crewloom-cloud-data"
    worker_heartbeat: str = "/tmp/crewloom-worker.alive"
    worker_poll_seconds: float = 2.0
    use_memory_adapters: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> CloudConfig:
        source = os.environ if env is None else env
        backend = (source.get("OBJECT_STORE_BACKEND") or "local").strip().lower()
        require(backend in ("local", "minio", "oss"), "OBJECT_STORE_BACKEND 必须是 local、minio 或 oss。", 400)
        if backend == "oss":
            endpoint = (source.get("OSS_ENDPOINT") or "").strip()
            public_endpoint = ""
            bucket = (source.get("OSS_BUCKET") or "crewloom-team-files").strip()
            region = (source.get("OSS_REGION") or "cn-hangzhou").strip()
            key_id = (source.get("OSS_ACCESS_KEY_ID") or "").strip()
            key_secret = (source.get("OSS_ACCESS_KEY_SECRET") or "").strip()
            security_token = (source.get("OSS_SECURITY_TOKEN") or "").strip()
        elif backend == "minio":
            endpoint = (source.get("MINIO_ENDPOINT") or "http://minio:9000").strip()
            public_endpoint = (source.get("MINIO_PUBLIC_ENDPOINT") or "").strip()
            bucket = (source.get("MINIO_BUCKET") or "crewloom-team-files").strip()
            region = (source.get("MINIO_REGION") or "us-east-1").strip()
            key_id = (source.get("MINIO_ACCESS_KEY_ID") or source.get("MINIO_ROOT_USER") or "").strip()
            key_secret = (source.get("MINIO_ACCESS_KEY_SECRET") or source.get("MINIO_ROOT_PASSWORD") or "").strip()
            security_token = ""
        else:
            endpoint = ""
            public_endpoint = ""
            bucket = (source.get("LOCAL_OBJECT_BUCKET") or "crewloom-local").strip()
            region = "local"
            key_id = ""
            key_secret = ""
            security_token = ""
        port_raw = (source.get("CREWLOOM_CLOUD_PORT") or "8000").strip()
        poll_raw = (source.get("CREWLOOM_WORKER_POLL_SECONDS") or "2.0").strip()
        inmemory_raw = (source.get("CREWLOOM_CLOUD_INMEMORY") or "").strip().lower()
        return cls(
            host=(source.get("CREWLOOM_CLOUD_HOST") or "0.0.0.0").strip(),
            port=int(port_raw),
            database_url=(source.get("DATABASE_URL") or "").strip(),
            redis_url=(source.get("REDIS_URL") or "").strip(),
            object_store_backend=backend,
            object_endpoint=endpoint,
            object_public_endpoint=public_endpoint,
            object_bucket=bucket,
            object_region=region,
            object_access_key_id=key_id,
            object_access_key_secret=key_secret,
            object_security_token=security_token,
            signing_secret=(source.get("CREWLOOM_SIGNING_SECRET") or "").strip(),
            storage_dir=(source.get("CREWLOOM_CLOUD_STORAGE_DIR") or "/tmp/crewloom-cloud-data").strip(),
            worker_heartbeat=(source.get("CREWLOOM_WORKER_HEARTBEAT") or "/tmp/crewloom-worker.alive").strip(),
            worker_poll_seconds=max(0.2, float(poll_raw)),
            use_memory_adapters=inmemory_raw in ("1", "true", "yes"),
        )

    def build_remote_object_store(self) -> S3V4ObjectStore | OSSV4ObjectStore | None:
        if self.object_store_backend not in ("minio", "oss"):
            return None
        return build_remote_object_store(
            backend=self.object_store_backend,
            endpoint=self.object_endpoint,
            bucket=self.object_bucket,
            access_key_id=self.object_access_key_id,
            access_key_secret=self.object_access_key_secret,
            region=self.object_region,
            public_endpoint=self.object_public_endpoint,
            security_token=self.object_security_token,
        )

    def build_signed_store(self) -> S3V4ObjectStore | OSSV4ObjectStore | None:
        return self.build_remote_object_store()

    def validate_oss_profile(self) -> dict[str, Any]:
        require(self.object_store_backend == "oss", "当前配置不是外部 OSS profile。", 400)
        parsed = urllib.parse.urlparse(self.object_endpoint)
        require(parsed.scheme == "https" and bool(parsed.hostname), "OSS_ENDPOINT 必须为有效的 HTTPS 地址。", 400)
        require(bool(SAFE_ID_RE.fullmatch(self.object_bucket)), "OSS_BUCKET 名称格式无效。", 400)
        require(bool(self.object_region), "OSS_REGION 不能为空。", 400)
        require(bool(self.object_access_key_id) and bool(self.object_access_key_secret), "缺少 OSS 服务端凭据。", 400)
        return {
            "ok": True,
            "backend": "oss",
            "signature_scheme": "OSS4-HMAC-SHA256",
            "endpoint_host": parsed.hostname,
            "bucket": self.object_bucket,
            "region": self.object_region,
            "credentials_present": True,
        }

    def selected_adapters(self) -> dict[str, str]:
        if self.use_memory_adapters:
            storage = "memory"
            queue = "memory"
        else:
            storage = "postgresql" if self.database_url else "memory"
            if self.redis_url:
                queue = "redis"
            elif self.database_url:
                queue = "postgresql"
            else:
                queue = "memory"
        scheme = {
            "oss": "OSS4-HMAC-SHA256",
            "minio": "AWS4-HMAC-SHA256",
            "local": "local-hmac",
        }.get(self.object_store_backend, "local-hmac")
        return {"storage": storage, "queue": queue, "object_signature_scheme": scheme}

    def public_summary(self) -> dict[str, Any]:
        parsed = urllib.parse.urlparse(self.object_endpoint) if self.object_endpoint else None
        adapters = self.selected_adapters()
        return {
            "mode": "cloud-stage2-adapters",
            "desktop_ui_integrated": False,
            "adapters": adapters,
            "object_store": {
                "backend": self.object_store_backend,
                "signature_scheme": adapters["object_signature_scheme"],
                "bucket": self.object_bucket,
                "region": self.object_region,
                "endpoint_host": parsed.hostname if parsed else "",
                "credentials_configured": bool(self.object_access_key_id and self.object_access_key_secret),
            },
            "postgres_configured": bool(self.database_url),
            "redis_configured": bool(self.redis_url),
            "unfinished": [
                "oidc_session_auth",
                "host_to_cloud_migration",
                "public_tls_termination",
                "live_container_integration",
                "soak_24h",
            ],
        }
