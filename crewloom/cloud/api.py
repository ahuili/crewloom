"""Stage 2 single-server Cloud Team API service.

Selects PostgreSQL TeamBackend and Redis JobQueue automatically when DATABASE_URL
and REDIS_URL are configured (unless dev/test explicitly requests memory adapters).
Presigned upload/download URLs use real S3v4 (MinIO) or OSS V4 (Alibaba Cloud OSS)
signing and never expose long-term secrets to clients.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import signal
import socket
import threading
import traceback
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import VERSION
from ..base import Problem, digest, dump, now, require, uid
from ..brain import relevant
from ..chat import is_question
from ..contracts import (
    SAFE_ID_RE,
    InMemoryJobQueue,
    JobQueue,
    JobSpec,
    LocalObjectStore,
    PartItem,
    PartManifest,
    UploadRequest,
)
from .config import CloudConfig, check_tcp
from .postgres_backend import PostgresJobQueue, PostgresTeamBackend
from .redis_queue import RedisJobQueue

MAX_JSON_BODY = 2 * 1024 * 1024
TEAM_PATH_RE = re.compile(r"^/v1/teams/(?P<team>[A-Za-z0-9._-]+)(?P<rest>/.*)$")


class CloudTeamService:
    """Explicit in-memory tenant-scoped Team API service for local dev/testing."""

    storage_mode = "memory"

    def __init__(self, config: CloudConfig, *, queue: JobQueue | None = None) -> None:
        self.config = config
        self.lock = threading.RLock()
        self.queue: JobQueue = queue or InMemoryJobQueue()
        self.signed_store = (
            config.build_remote_object_store()
            if (
                config.object_store_backend in ("minio", "oss")
                and config.object_access_key_id
                and config.object_access_key_secret
                and config.object_endpoint
            )
            else None
        )
        self.local_store = LocalObjectStore(
            Path(config.storage_dir),
            signing_secret=config.signing_secret or None,
            base_url="https://cloud.local/objects",
        )
        self.revisions: dict[str, int] = {}
        self.memberships: dict[str, dict[str, dict[str, Any]]] = {}
        self.room_members: dict[tuple[str, str], set[str]] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.receipts: dict[tuple[str, str, str], tuple[str, dict[str, Any]]] = {}
        self.uploads: dict[str, dict[str, Any]] = {}
        self.files: dict[str, dict[str, Any]] = {}
        self.audit: list[dict[str, Any]] = []

    def seed_member(
        self,
        team_id: str,
        actor_id: str,
        *,
        role: str = "member",
        rooms: list[str] | None = None,
    ) -> int:
        require(bool(SAFE_ID_RE.fullmatch(team_id)) and bool(SAFE_ID_RE.fullmatch(actor_id)), "无效的成员参数。", 400)
        with self.lock:
            team = self.memberships.setdefault(team_id, {})
            existing = team.get(actor_id)
            pv = (existing["permission_version"] + 1) if existing else 1
            team[actor_id] = {"role": role, "active": True, "permission_version": pv}
            for room_id in rooms or []:
                self.room_members.setdefault((team_id, room_id), set()).add(actor_id)
            self.revisions.setdefault(team_id, 0)
            self.events.setdefault(team_id, [])
            return pv

    def revoke_member(self, team_id: str, actor_id: str) -> int:
        with self.lock:
            team = self.memberships.get(team_id, {})
            member = team.get(actor_id)
            require(member is not None, "成员不存在。", 404)
            member["active"] = False
            member["permission_version"] += 1
            new_pv = member["permission_version"]
            for (tid, _rid), actors in self.room_members.items():
                if tid == team_id:
                    actors.discard(actor_id)
            self.queue.invalidate_permission(team_id, actor_id, new_pv)
            return new_pv

    def _require_member(self, team_id: str, actor_id: str, room_id: str = "") -> dict[str, Any]:
        require(bool(SAFE_ID_RE.fullmatch(team_id)), "无效的 team_id。", 400)
        require(bool(actor_id and SAFE_ID_RE.fullmatch(actor_id)), "缺少有效的成员身份。", 401)
        with self.lock:
            member = self.memberships.get(team_id, {}).get(actor_id)
            require(member is not None and member["active"], "无权访问该团队或成员已被移除。", 403)
            if room_id:
                allowed = self.room_members.get((team_id, room_id), set())
                require(actor_id in allowed, "当前成员不在该项目群。", 403)
            return dict(member)

    def sync_for_actor(self, team_id: str, actor_id: str, cursor: str | None = None) -> dict[str, Any]:
        member = self._require_member(team_id, actor_id)
        since = 0
        if cursor:
            require(cursor.startswith("rev:") and cursor[4:].isdigit(), "游标格式无效。", 400)
            since = int(cursor[4:])
        with self.lock:
            allowed_rooms = {
                rid for (tid, rid), members in self.room_members.items() if tid == team_id and actor_id in members
            }
            revision = self.revisions.get(team_id, 0)
            visible = [
                ev
                for ev in self.events.get(team_id, [])
                if ev["revision"] > since and (not ev["room_id"] or ev["room_id"] in allowed_rooms)
            ]
        return {
            "team_id": team_id,
            "revision": revision,
            "cursor": cursor or f"rev:{since}",
            "next_cursor": f"rev:{revision}",
            "permission_version": member["permission_version"],
            "events": visible,
        }

    sync = sync_for_actor

    def append_event_for_actor(
        self,
        team_id: str,
        actor_id: str,
        idempotency_key: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        require(bool(idempotency_key and len(idempotency_key) >= 8), "缺少有效的幂等键。", 400)
        room_id = str(data.get("room_id", "")).strip()
        member = self._require_member(team_id, actor_id, room_id=room_id)
        kind = str(data.get("kind", "text")).strip()
        body = str(data.get("body", "")).strip()
        require(bool(body) and len(body) <= 16000, "消息内容不能为空且不超过 16000 字符。", 400)
        fp = digest(dump({"room_id": room_id, "kind": kind, "body": body}))
        rec_key = (team_id, actor_id, idempotency_key)
        with self.lock:
            existing = self.receipts.get(rec_key)
            if existing:
                prior_fp, prior = existing
                require(prior_fp == fp, "请勿将同一幂等键用于不同事件。", 409)
                return {**prior, "replayed": True}
            rev = self.revisions.get(team_id, 0) + 1
            self.revisions[team_id] = rev
            event = {
                "event_id": "evt_" + uid(),
                "team_id": team_id,
                "room_id": room_id,
                "actor_id": actor_id,
                "kind": kind,
                "body": body,
                "revision": rev,
                "permission_version": member["permission_version"],
                "created_at": now(),
            }
            self.events.setdefault(team_id, []).append(event)
            receipt = {"event_id": event["event_id"], "revision": rev, "replayed": False}
            self.receipts[rec_key] = (fp, receipt)
            return receipt

    append_event = append_event_for_actor

    def create_upload_session(self, team_id: str, actor_id: str, data: dict[str, Any]) -> dict[str, Any]:
        room_id = str(data.get("room_id", "")).strip()
        require(bool(room_id), "缺少 room_id。", 400)
        self._require_member(team_id, actor_id, room_id=room_id)
        req = UploadRequest(
            team_id=team_id,
            room_id=room_id,
            actor_id=actor_id,
            filename=str(data.get("filename", "")).strip(),
            size=int(data.get("size", 0)),
            mime=str(data.get("mime", "application/octet-stream")).strip(),
            expected_sha256=str(data.get("sha256", "")).strip(),
            part_size=int(data.get("part_size", 5 * 1024 * 1024)),
        )
        require(bool(req.filename), "缺少文件名。", 400)
        if self.signed_store:
            session = self.signed_store.build_upload_session(req)
        else:
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", req.filename).strip("._") or "blob"
            object_key = f"{team_id}/{room_id}/{uid()}_{safe_name}"
            session = self.local_store.create_multipart_upload(
                team_id,
                object_key,
                mime=req.mime,
                size=req.size,
                expected_sha256=req.expected_sha256,
                part_size=req.part_size,
            )
        with self.lock:
            self.uploads[session.upload_id] = {
                "team_id": team_id,
                "room_id": room_id,
                "actor_id": actor_id,
                "filename": req.filename,
                "session": session,
                "completed": False,
            }
        return {
            "upload_id": session.upload_id,
            "team_id": session.team_id,
            "object_key": session.object_key,
            "part_size": session.part_size,
            "upload_urls": {str(k): v for k, v in session.upload_urls.items()},
            "expires_at": session.expires_at,
            "backend": session.backend,
        }

    def complete_upload_for_actor(
        self,
        team_id: str,
        actor_id: str,
        upload_id: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        with self.lock:
            entry = self.uploads.get(upload_id)
            require(entry is not None and entry["team_id"] == team_id, "上传会话不存在。", 404)
            require(entry["actor_id"] == actor_id, "仅上传发起人可完成该会话。", 403)
            require(not entry["completed"], "上传会话已完成。", 409)
            member = self._require_member(team_id, actor_id, room_id=entry["room_id"])
            session = entry["session"]
            parts_raw = data.get("parts") or []
            require(isinstance(parts_raw, list) and bool(parts_raw), "缺少分片清单。", 400)
            parts = tuple(
                PartItem(
                    part_number=int(p["part_number"]),
                    size=int(p["size"]),
                    sha256=str(p["sha256"]).lower(),
                    etag=str(p.get("etag", "")),
                )
                for p in parts_raw
            )
            manifest = PartManifest(
                parts=parts,
                total_size=int(data.get("total_size", 0)),
                sha256=str(data.get("sha256", "")).lower(),
                mime=str(data.get("mime", "")).strip(),
            )
            require(manifest.mime == session.mime, "MIME 类型不一致。", 409)
            require(manifest.total_size == session.expected_size, "文件总大小不一致。", 409)
            require(manifest.sha256 == session.expected_sha256, "SHA-256 校验失败。", 409)
            require(sum(p.size for p in parts) == manifest.total_size, "分片总大小与清单不一致。", 409)
            ordered = [p.part_number for p in sorted(parts, key=lambda item: item.part_number)]
            require(ordered == list(range(1, len(parts) + 1)), "分片编号不连续。", 409)
            if self.signed_store and len(parts) > 1:
                self.signed_store.complete_remote_multipart_upload(session.object_key, session.upload_id, manifest)

            file_id = "file_" + uid()
            entry["completed"] = True
            record = {
                "file_id": file_id,
                "team_id": team_id,
                "room_id": entry["room_id"],
                "object_key": session.object_key,
                "filename": entry["filename"],
                "size": manifest.total_size,
                "mime": manifest.mime,
                "sha256": manifest.sha256,
                "status": "completed",
                "backend": session.backend,
            }
            self.files[file_id] = record
            self.queue.enqueue(
                JobSpec(
                    team_id=team_id,
                    kind="index_file",
                    payload={"file_id": file_id, "room_id": entry["room_id"]},
                    idempotency_key="idx_" + file_id,
                    actor_id=actor_id,
                    permission_version=member["permission_version"],
                )
            )
            return dict(record)

    complete_upload = complete_upload_for_actor

    def issue_download_for_actor(self, team_id: str, actor_id: str, file_id: str) -> dict[str, Any]:
        with self.lock:
            record = self.files.get(file_id)
            require(record is not None and record["team_id"] == team_id, "文件不存在。", 404)
        member = self._require_member(team_id, actor_id, room_id=record["room_id"])
        if self.signed_store:
            grant = self.signed_store.issue_download_url(
                team_id,
                record["object_key"],
                file_id=file_id,
                permission_version=member["permission_version"],
                actor_id=actor_id,
                sha256=record["sha256"],
            )
            return {
                "file_id": grant.file_id,
                "team_id": grant.team_id,
                "url": grant.url,
                "expires_at": grant.expires_at,
                "sha256": grant.sha256,
                "permission_version": grant.permission_version,
            }
        expires_at = now() + 300_000
        sig = self.local_store.sign_download_token(
            team_id,
            file_id,
            actor_id,
            member["permission_version"],
            expires_at,
        )
        return {
            "file_id": file_id,
            "team_id": team_id,
            "url": f"https://cloud.local/download/{file_id}?pv={member['permission_version']}&expires={expires_at}&sig={sig}",
            "expires_at": expires_at,
            "sha256": record["sha256"],
            "permission_version": member["permission_version"],
        }

    issue_download = issue_download_for_actor

    def runtime_query_for_actor(
        self,
        team_id: str,
        actor_id: str,
        idempotency_key: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        require(bool(idempotency_key and len(idempotency_key) >= 8), "缺少 Runtime 幂等键。", 400)
        room_id = str(data.get("room_id", "")).strip()
        question = str(data.get("question", "")).strip()
        require(bool(room_id) and bool(question), "缺少 room_id 或 question。", 400)
        member = self._require_member(team_id, actor_id, room_id=room_id)
        fp = digest(dump({"room_id": room_id, "question": question}))
        rec_key = (team_id, actor_id, "rt:" + idempotency_key)
        with self.lock:
            existing = self.receipts.get(rec_key)
            if existing:
                prior_fp, prior = existing
                require(prior_fp == fp, "请勿复用同一幂等键查询不同问题。", 409)
                return {**prior, "replayed": True}

            prompt_hash = digest(dump({"team_id": team_id, "room_id": room_id, "question": question}))
            if not is_question(question):
                response = {
                    "request_id": "rt_" + uid(),
                    "status": "pending_approval",
                    "pending_approval": True,
                    "answer": "团队 Runtime 默认只读；该请求涉及写入或外部动作，需由责任人确认。",
                    "citations": [],
                    "permission_version": member["permission_version"],
                    "prompt_hash": prompt_hash,
                    "replayed": False,
                }
            else:
                room_events = [
                    ev for ev in self.events.get(team_id, []) if ev["room_id"] == room_id and ev["kind"] != "answer"
                ]
                candidates = [
                    {"id": idx + 1, "event_id": ev["event_id"], "text": ev["body"]}
                    for idx, ev in enumerate(room_events)
                ]
                matches = relevant(question, candidates)
                if matches:
                    top = matches[0]
                    response = {
                        "request_id": "rt_" + uid(),
                        "status": "completed",
                        "pending_approval": False,
                        "answer": "团队资料依据 · " + top["text"][:400],
                        "citations": [top["event_id"]],
                        "permission_version": member["permission_version"],
                        "prompt_hash": prompt_hash,
                        "replayed": False,
                    }
                else:
                    response = {
                        "request_id": "rt_" + uid(),
                        "status": "completed",
                        "pending_approval": False,
                        "answer": "当前项目群内尚未找到可核对的公开依据。",
                        "citations": [],
                        "permission_version": member["permission_version"],
                        "prompt_hash": prompt_hash,
                        "replayed": False,
                    }
            self.receipts[rec_key] = (fp, response)
            self.audit.append(
                {
                    "request_id": response["request_id"],
                    "team_hash": digest(team_id)[:16],
                    "permission_version": member["permission_version"],
                    "status": response["status"],
                    "prompt_hash": prompt_hash,
                    "timestamp": now(),
                }
            )
            return response

    runtime_query = runtime_query_for_actor


def build_cloud_service(
    config: CloudConfig,
    *,
    connect_fn: Callable[[], Any] | None = None,
    redis_client: Any | None = None,
    use_memory: bool | None = None,
) -> PostgresTeamBackend | CloudTeamService:
    """Build PostgreSQL+Redis adapters when configured, or explicit memory service for dev/test."""
    memory_only = config.use_memory_adapters if use_memory is None else use_memory
    pg_job_store: PostgresJobQueue | None = None
    if not memory_only and (config.database_url or connect_fn is not None):
        pg_job_store = PostgresJobQueue(config.database_url, connect_fn=connect_fn)

    queue: JobQueue
    if not memory_only and (config.redis_url or redis_client is not None):
        queue = RedisJobQueue(config.redis_url, client=redis_client, durable_mirror=pg_job_store)
    elif pg_job_store is not None:
        queue = pg_job_store
    else:
        queue = InMemoryJobQueue()

    if not memory_only and (config.database_url or connect_fn is not None):
        return PostgresTeamBackend(config, connect_fn=connect_fn, queue=queue)
    return CloudTeamService(config, queue=queue)


class CloudAPIHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def _send_json(self, data: dict[str, Any], code: int = 200) -> None:
        raw = dump(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        with contextlib.suppress(ConnectionError, socket.timeout):
            self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        size = int(self.headers.get("Content-Length", "0"))
        require(0 <= size <= MAX_JSON_BODY, "请求体过大。", 413)
        if size == 0:
            return {}
        parsed = json.loads(self.rfile.read(size))
        require(isinstance(parsed, dict), "请求体必须是 JSON 对象。", 400)
        return parsed

    def _actor(self) -> str:
        return (self.headers.get("X-Crewloom-Actor") or "").strip()

    def _idempotency_key(self) -> str:
        return (self.headers.get("X-Idempotency-Key") or "").strip()

    def do_GET(self) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            service: PostgresTeamBackend | CloudTeamService = self.server.service  # type: ignore[attr-defined]
            if path == "/healthz":
                self._send_json(
                    {
                        "ok": True,
                        "service": "crewloom-cloud-api",
                        "version": VERSION,
                        "storage_mode": getattr(service, "storage_mode", "memory"),
                    }
                )
                return
            if path == "/readyz":
                pg = check_tcp(service.config.database_url, 5432)
                rd = check_tcp(service.config.redis_url, 6379)
                ready = pg["reachable"] and rd["reachable"]
                self._send_json({"ready": ready, "postgres": pg, "redis": rd}, 200 if ready else 503)
                return
            if path == "/v1/status":
                self._send_json(
                    {
                        **service.config.public_summary(),
                        "version": VERSION,
                        "active_storage": getattr(service, "storage_mode", "memory"),
                        "queue": service.queue.stats(),
                    }
                )
                return
            match = TEAM_PATH_RE.match(path)
            if match and match.group("rest") == "/sync":
                params = urllib.parse.parse_qs(parsed.query)
                cursor = params.get("cursor", [None])[0]
                result = service.sync_for_actor(match.group("team"), self._actor(), cursor=cursor)
                self._send_json(result)
                return
            self._send_json({"error": "Not found"}, 404)
        except Problem as exc:
            self._send_json({"error": str(exc)}, exc.code)
        except Exception:  # noqa: BLE001
            traceback.print_exc(limit=3)
            self._send_json({"error": "Internal server error"}, 500)

    def do_POST(self) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            service: PostgresTeamBackend | CloudTeamService = self.server.service  # type: ignore[attr-defined]
            match = TEAM_PATH_RE.match(path)
            require(match is not None, "未知接口路径。", 404)
            team_id = match.group("team")
            rest = match.group("rest")
            body = self._read_json()
            if rest == "/events":
                result = service.append_event_for_actor(team_id, self._actor(), self._idempotency_key(), body)
                self._send_json(result, 200)
                return
            if rest == "/files/upload-session":
                result = service.create_upload_session(team_id, self._actor(), body)
                self._send_json(result, 200)
                return
            complete_match = re.fullmatch(r"/files/([A-Za-z0-9_-]+)/complete", rest)
            if complete_match:
                result = service.complete_upload_for_actor(team_id, self._actor(), complete_match.group(1), body)
                self._send_json(result, 200)
                return
            dl_match = re.fullmatch(r"/files/([A-Za-z0-9_-]+)/download", rest)
            if dl_match:
                result = service.issue_download_for_actor(team_id, self._actor(), dl_match.group(1))
                self._send_json(result, 200)
                return
            if rest == "/runtime/query":
                result = service.runtime_query_for_actor(team_id, self._actor(), self._idempotency_key(), body)
                self._send_json(result, 200)
                return
            self._send_json({"error": "Not found"}, 404)
        except Problem as exc:
            self._send_json({"error": str(exc)}, exc.code)
        except (ValueError, KeyError, TypeError):
            self._send_json({"error": "请求参数格式有误。"}, 400)
        except Exception:  # noqa: BLE001
            traceback.print_exc(limit=3)
            self._send_json({"error": "Internal server error"}, 500)


class CloudAPIServer(ThreadingHTTPServer):
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(
        self,
        config: CloudConfig,
        service: PostgresTeamBackend | CloudTeamService | None = None,
    ) -> None:
        self.service = service if service is not None else build_cloud_service(config)
        super().__init__((config.host, config.port), CloudAPIHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Crewloom Stage 2 Cloud API service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--memory", action="store_true", help="Explicitly force in-memory dev/test adapters")
    opts = parser.parse_args()
    config = CloudConfig.from_env()
    if opts.host is not None or opts.port is not None or opts.memory:
        config = CloudConfig(
            **{
                **config.__dict__,
                "host": opts.host if opts.host is not None else config.host,
                "port": opts.port if opts.port is not None else config.port,
                "use_memory_adapters": True if opts.memory else config.use_memory_adapters,
            }
        )
    server = CloudAPIServer(config)
    adapters = config.selected_adapters()
    print(
        f"Crewloom Cloud API {VERSION} listening on {config.host}:{server.server_port} "
        f"(storage={adapters['storage']}, queue={adapters['queue']}, object_store={config.object_store_backend})",
        flush=True,
    )

    def _stop(*_: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
