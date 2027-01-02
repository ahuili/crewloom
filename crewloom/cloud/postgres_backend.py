"""PostgreSQL persistence adapters for TeamBackend and JobQueue.

Uses deploy/compose/postgres/init.sql as the canonical schema and psycopg (DB-API 2.0)
for transactional writes covering teams, memberships, room memberships, events with
monotonic per-team revisions, idempotency receipts, file/part metadata, durable job
state, and sanitized runtime audit records.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ..base import Problem, digest, dump, now, require, uid
from ..brain import relevant
from ..chat import is_question
from ..contracts import (
    DEFAULT_SIGNED_TTL_MS,
    SAFE_ID_RE,
    DownloadGrant,
    EventReceipt,
    FileRecord,
    InMemoryJobQueue,
    JobQueue,
    JobSpec,
    LocalObjectStore,
    PartItem,
    PartManifest,
    QueuedJob,
    RuntimeReceipt,
    RuntimeRequest,
    SearchPage,
    SearchQuery,
    SyncPage,
    TeamEvent,
    UploadRequest,
    UploadSession,
)
from .config import CloudConfig
from .object_store import OSSV4ObjectStore, S3V4ObjectStore

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "compose" / "postgres" / "init.sql"


def load_schema_sql() -> str:
    require(SCHEMA_PATH.is_file(), "找不到 PostgreSQL schema 文件 deploy/compose/postgres/init.sql。", 500)
    return SCHEMA_PATH.read_text(encoding="utf-8")


def _default_connect(database_url: str) -> Any:
    require(bool(database_url), "缺少 DATABASE_URL 配置。", 500)
    try:
        import psycopg
    except ImportError as exc:
        raise Problem("缺少可选依赖 psycopg，请安装 requirements-cloud.txt。", 500) from exc
    return psycopg.connect(database_url, autocommit=False)


def _decode_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str) and value:
        return json.loads(value)
    return {}


def _split_sql_statements(schema_sql: str) -> list[str]:
    cleaned_lines = [line for line in schema_sql.splitlines() if not line.lstrip().startswith("--")]
    joined = "\n".join(cleaned_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


class PostgresJobQueue:
    """PostgreSQL-backed JobQueue using FOR UPDATE SKIP LOCKED and durable state mirror."""

    def __init__(
        self,
        database_url: str = "",
        *,
        connect_fn: Callable[[], Any] | None = None,
    ) -> None:
        self.database_url = database_url
        self._connect_fn = connect_fn or (lambda: _default_connect(database_url))

    @contextlib.contextmanager
    def _tx(self) -> Iterator[Any]:
        conn = self._connect_fn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_job(row: tuple[Any, ...], *, replayed: bool = False) -> QueuedJob:
        return QueuedJob(
            job_id=str(row[0]),
            team_id=str(row[1]),
            kind=str(row[2]),
            idempotency_key=str(row[3]),
            actor_id=str(row[4]),
            permission_version=int(row[5]),
            state=str(row[6]),
            attempts=int(row[7]),
            max_attempts=int(row[8]),
            lease_ms=60_000,
            lease_token=str(row[9]),
            lease_until=int(row[10]),
            payload=_decode_json(row[11]),
            result=_decode_json(row[12]),
            error=str(row[13]),
            created_at=int(row[14]),
            updated_at=int(row[15]),
            replayed=replayed,
        )

    def _select_cols(self) -> str:
        return (
            "job_id, team_id, kind, idempotency_key, actor_id, permission_version, state, "
            "attempts, max_attempts, lease_token, lease_until, payload_json, result_json, "
            "error_text, created_at, updated_at"
        )

    def mirror_job(self, job: QueuedJob) -> None:
        """Persist current/final state of a Redis-dispatched job into PostgreSQL job_queue."""
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO job_queue (
                    job_id, team_id, kind, idempotency_key, actor_id, permission_version,
                    state, attempts, max_attempts, lease_token, lease_until,
                    payload_json, result_json, error_text, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, idempotency_key) DO UPDATE SET
                    state = EXCLUDED.state,
                    attempts = EXCLUDED.attempts,
                    lease_token = EXCLUDED.lease_token,
                    lease_until = EXCLUDED.lease_until,
                    result_json = EXCLUDED.result_json,
                    error_text = EXCLUDED.error_text,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    job.job_id,
                    job.team_id,
                    job.kind,
                    job.idempotency_key,
                    job.actor_id,
                    job.permission_version,
                    job.state,
                    job.attempts,
                    job.max_attempts,
                    job.lease_token,
                    job.lease_until,
                    dump(job.payload),
                    dump(job.result),
                    job.error[:500],
                    job.created_at or now(),
                    job.updated_at or now(),
                ),
            )

    def enqueue(self, spec: JobSpec) -> QueuedJob:
        require(bool(spec.team_id) and bool(SAFE_ID_RE.fullmatch(spec.team_id)), "无效的团队标识。", 400)
        require(bool(spec.kind.strip()), "任务类型不能为空。", 400)
        require(bool(spec.idempotency_key.strip()), "缺少幂等键。", 400)
        require(spec.max_attempts >= 1 and spec.lease_ms >= 100, "任务重试或租约配置无效。", 400)
        payload_str = dump(spec.payload)
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT {self._select_cols()} FROM job_queue WHERE team_id = %s AND idempotency_key = %s",
                (spec.team_id, spec.idempotency_key),
            )
            existing = cur.fetchone()
            if existing:
                job = self._row_to_job(existing, replayed=True)
                require(
                    job.kind == spec.kind and dump(job.payload) == payload_str and job.actor_id == spec.actor_id,
                    "请勿将同一幂等键复用于不同任务。",
                    409,
                )
                return job
            ts = now()
            job_id = "job_" + uid()
            cur.execute(
                """
                INSERT INTO job_queue (
                    job_id, team_id, kind, idempotency_key, actor_id, permission_version,
                    state, attempts, max_attempts, lease_token, lease_until,
                    payload_json, result_json, error_text, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, 'queued', 0, %s, '', 0, %s, '{}', '', %s, %s)
                """,
                (
                    job_id,
                    spec.team_id,
                    spec.kind,
                    spec.idempotency_key,
                    spec.actor_id,
                    spec.permission_version,
                    spec.max_attempts,
                    payload_str,
                    ts,
                    ts,
                ),
            )
            return QueuedJob(
                job_id=job_id,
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

    def claim(self, worker_id: str, *, now_ms: int | None = None, lease_ms: int = 60_000) -> QueuedJob | None:
        require(bool(worker_id.strip()), "worker_id 不能为空。", 400)
        current = now() if now_ms is None else now_ms
        with self._tx() as conn:
            cur = conn.cursor()
            # Move expired jobs that exhausted max_attempts to dead_letter first.
            cur.execute(
                """
                UPDATE job_queue
                SET state = 'dead_letter', lease_token = '', lease_until = 0,
                    error_text = CASE WHEN error_text = '' THEN 'lease expired after max attempts' ELSE error_text END,
                    updated_at = %s
                WHERE state = 'running' AND lease_until <= %s AND attempts >= max_attempts
                """,
                (current, current),
            )
            cur.execute(
                f"""
                SELECT {self._select_cols()}
                FROM job_queue
                WHERE (state = 'queued' OR (state = 'running' AND lease_until <= %s))
                  AND attempts < max_attempts
                ORDER BY created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (current,),
            )
            row = cur.fetchone()
            if not row:
                return None
            job = self._row_to_job(row)
            lease_token = f"{worker_id}:{uid()}"
            lease_until = current + lease_ms
            new_attempts = job.attempts + 1
            cur.execute(
                """
                UPDATE job_queue
                SET state = 'running', attempts = %s, lease_token = %s, lease_until = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (new_attempts, lease_token, lease_until, current, job.job_id),
            )
            job.state = "running"
            job.attempts = new_attempts
            job.lease_token = lease_token
            job.lease_until = lease_until
            job.updated_at = current
            return job

    def complete(self, job_id: str, lease_token: str, result: dict[str, Any]) -> QueuedJob:
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT {self._select_cols()} FROM job_queue WHERE job_id = %s", (job_id,))
            row = cur.fetchone()
            require(row is not None, "任务不存在。", 404)
            job = self._row_to_job(row)
            require(job.state == "running" and job.lease_token == lease_token, "任务租约已失效或已被接管。", 409)
            cur.execute(
                """
                UPDATE job_queue
                SET state = 'done', lease_token = '', lease_until = 0,
                    result_json = %s, error_text = '', updated_at = %s
                WHERE job_id = %s
                """,
                (dump(result), ts, job_id),
            )
            job.state = "done"
            job.lease_token = ""
            job.lease_until = 0
            job.result = dict(result)
            job.error = ""
            job.updated_at = ts
            return job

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
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT {self._select_cols()} FROM job_queue WHERE job_id = %s", (job_id,))
            row = cur.fetchone()
            require(row is not None, "任务不存在。", 404)
            job = self._row_to_job(row)
            require(job.state == "running" and job.lease_token == lease_token, "任务租约已失效或已被接管。", 409)
            new_state = "queued" if (retryable and job.attempts < job.max_attempts) else "dead_letter"
            cur.execute(
                """
                UPDATE job_queue
                SET state = %s, lease_token = '', lease_until = 0, error_text = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (new_state, error[:500], current, job_id),
            )
            job.state = new_state
            job.lease_token = ""
            job.lease_until = 0
            job.error = error[:500]
            job.updated_at = current
            return job

    def invalidate_permission(self, team_id: str, actor_id: str, min_permission_version: int) -> int:
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE job_queue
                SET state = 'cancelled', lease_token = '', lease_until = 0,
                    error_text = 'permission version revoked', updated_at = %s
                WHERE team_id = %s AND actor_id = %s
                  AND permission_version < %s AND state IN ('queued', 'running')
                """,
                (ts, team_id, actor_id, min_permission_version),
            )
            return int(cur.rowcount or 0)

    def get(self, job_id: str) -> QueuedJob | None:
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT {self._select_cols()} FROM job_queue WHERE job_id = %s", (job_id,))
            row = cur.fetchone()
            return self._row_to_job(row) if row else None

    def stats(self, team_id: str | None = None) -> dict[str, int]:
        counts = {"queued": 0, "running": 0, "done": 0, "dead_letter": 0, "cancelled": 0}
        with self._tx() as conn:
            cur = conn.cursor()
            if team_id:
                cur.execute("SELECT state, COUNT(*) FROM job_queue WHERE team_id = %s GROUP BY state", (team_id,))
            else:
                cur.execute("SELECT state, COUNT(*) FROM job_queue GROUP BY state")
            for state, total in cur.fetchall():
                counts[str(state)] = int(total)
        return counts


class PostgresTeamBackend:
    """PostgreSQL-backed TeamBackend and Cloud API persistence service."""

    storage_mode = "postgresql"

    def __init__(
        self,
        config: CloudConfig,
        *,
        connect_fn: Callable[[], Any] | None = None,
        queue: JobQueue | None = None,
        object_store: S3V4ObjectStore | OSSV4ObjectStore | None = None,
        default_team_id: str = "",
        default_actor_id: str = "",
    ) -> None:
        self.config = config
        self._connect_fn = connect_fn or (lambda: _default_connect(config.database_url))
        self.pg_job_store = PostgresJobQueue(config.database_url, connect_fn=self._connect_fn)
        self.queue: JobQueue = queue or self.pg_job_store
        self.signed_store = object_store
        if self.signed_store is None and (
            config.object_store_backend in ("minio", "oss")
            and config.object_access_key_id
            and config.object_access_key_secret
            and config.object_endpoint
        ):
            self.signed_store = config.build_remote_object_store()
        self.local_store = LocalObjectStore(
            Path(config.storage_dir),
            signing_secret=config.signing_secret or None,
            base_url="https://cloud.local/objects",
        )
        self.default_team_id = default_team_id
        self.default_actor_id = default_actor_id

    @contextlib.contextmanager
    def _tx(self) -> Iterator[Any]:
        conn = self._connect_fn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        statements = _split_sql_statements(load_schema_sql())
        with self._tx() as conn:
            cur = conn.cursor()
            for stmt in statements:
                cur.execute(stmt)

    def seed_member(
        self,
        team_id: str,
        actor_id: str,
        *,
        role: str = "member",
        rooms: list[str] | None = None,
        team_name: str = "",
    ) -> int:
        require(bool(SAFE_ID_RE.fullmatch(team_id)) and bool(SAFE_ID_RE.fullmatch(actor_id)), "无效的成员参数。", 400)
        require(role in ("owner", "admin", "member", "room-owner", "team-runtime"), "无效的团队角色。", 400)
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO teams (team_id, name, revision, created_at)
                VALUES (%s, %s, 0, %s)
                ON CONFLICT (team_id) DO NOTHING
                """,
                (team_id, team_name or team_id, ts),
            )
            cur.execute(
                "SELECT permission_version FROM team_memberships WHERE team_id = %s AND actor_id = %s",
                (team_id, actor_id),
            )
            row = cur.fetchone()
            pv = (int(row[0]) + 1) if row else 1
            if row:
                cur.execute(
                    """
                    UPDATE team_memberships
                    SET role = %s, active = TRUE, permission_version = %s, updated_at = %s
                    WHERE team_id = %s AND actor_id = %s
                    """,
                    (role, pv, ts, team_id, actor_id),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO team_memberships (team_id, actor_id, role, active, permission_version, updated_at)
                    VALUES (%s, %s, %s, TRUE, %s, %s)
                    """,
                    (team_id, actor_id, role, pv, ts),
                )
            for room_id in rooms or []:
                cur.execute(
                    """
                    INSERT INTO room_memberships (team_id, room_id, actor_id, joined_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (team_id, room_id, actor_id) DO NOTHING
                    """,
                    (team_id, room_id, actor_id, ts),
                )
            return pv

    def revoke_member(self, team_id: str, actor_id: str) -> int:
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT permission_version FROM team_memberships WHERE team_id = %s AND actor_id = %s",
                (team_id, actor_id),
            )
            row = cur.fetchone()
            require(row is not None, "成员不存在。", 404)
            new_pv = int(row[0]) + 1
            cur.execute(
                """
                UPDATE team_memberships
                SET active = FALSE, permission_version = %s, updated_at = %s
                WHERE team_id = %s AND actor_id = %s
                """,
                (new_pv, ts, team_id, actor_id),
            )
            cur.execute(
                "DELETE FROM room_memberships WHERE team_id = %s AND actor_id = %s",
                (team_id, actor_id),
            )
        self.queue.invalidate_permission(team_id, actor_id, new_pv)
        if self.queue is not self.pg_job_store:
            self.pg_job_store.invalidate_permission(team_id, actor_id, new_pv)
        return new_pv

    def _require_member_tx(self, cur: Any, team_id: str, actor_id: str, room_id: str = "") -> dict[str, Any]:
        require(bool(SAFE_ID_RE.fullmatch(team_id)), "无效的 team_id。", 400)
        require(bool(actor_id and SAFE_ID_RE.fullmatch(actor_id)), "缺少有效的成员身份。", 401)
        cur.execute(
            "SELECT role, active, permission_version FROM team_memberships WHERE team_id = %s AND actor_id = %s",
            (team_id, actor_id),
        )
        row = cur.fetchone()
        require(row is not None and bool(row[1]), "无权访问该团队或成员已被移除。", 403)
        if room_id:
            cur.execute(
                "SELECT 1 FROM room_memberships WHERE team_id = %s AND room_id = %s AND actor_id = %s",
                (team_id, room_id, actor_id),
            )
            require(cur.fetchone() is not None, "当前成员不在该项目群。", 403)
        return {"role": str(row[0]), "active": bool(row[1]), "permission_version": int(row[2])}

    def sync_for_actor(self, team_id: str, actor_id: str, cursor: str | None = None) -> dict[str, Any]:
        since = 0
        if cursor:
            require(cursor.startswith("rev:") and cursor[4:].isdigit(), "游标格式无效。", 400)
            since = int(cursor[4:])
        with self._tx() as conn:
            cur = conn.cursor()
            member = self._require_member_tx(cur, team_id, actor_id)
            cur.execute("SELECT revision FROM teams WHERE team_id = %s", (team_id,))
            team_row = cur.fetchone()
            revision = int(team_row[0]) if team_row else 0
            cur.execute(
                """
                SELECT e.event_id, e.team_id, e.room_id, e.actor_id, e.kind, e.body,
                       e.revision, e.permission_version, e.created_at
                FROM team_events e
                WHERE e.team_id = %s
                  AND e.revision > %s
                  AND e.tombstoned = FALSE
                  AND (
                      e.room_id = ''
                      OR EXISTS (
                          SELECT 1 FROM room_memberships rm
                          WHERE rm.team_id = e.team_id AND rm.room_id = e.room_id AND rm.actor_id = %s
                      )
                  )
                ORDER BY e.revision ASC
                """,
                (team_id, since, actor_id),
            )
            events = [
                {
                    "event_id": str(r[0]),
                    "team_id": str(r[1]),
                    "room_id": str(r[2]),
                    "actor_id": str(r[3]),
                    "kind": str(r[4]),
                    "body": str(r[5]),
                    "revision": int(r[6]),
                    "permission_version": int(r[7]),
                    "created_at": int(r[8]),
                }
                for r in cur.fetchall()
            ]
        return {
            "team_id": team_id,
            "revision": revision,
            "cursor": cursor or f"rev:{since}",
            "next_cursor": f"rev:{revision}",
            "permission_version": member["permission_version"],
            "events": events,
        }

    def append_event_for_actor(
        self,
        team_id: str,
        actor_id: str,
        idempotency_key: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        require(bool(idempotency_key and len(idempotency_key) >= 8), "缺少有效的幂等键。", 400)
        room_id = str(data.get("room_id", "")).strip()
        kind = str(data.get("kind", "text")).strip()
        body = str(data.get("body", "")).strip()
        require(bool(body) and len(body) <= 16000, "消息内容不能为空且不超过 16000 字符。", 400)
        fp = digest(dump({"room_id": room_id, "kind": kind, "body": body}))
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            member = self._require_member_tx(cur, team_id, actor_id, room_id=room_id)
            cur.execute(
                """
                SELECT action, request_hash, response_json
                FROM idempotency_receipts
                WHERE team_id = %s AND actor_id = %s AND idempotency_key = %s
                """,
                (team_id, actor_id, idempotency_key),
            )
            existing = cur.fetchone()
            if existing:
                require(str(existing[0]) == "append_event" and str(existing[1]) == fp, "请勿将同一幂等键用于不同事件。", 409)
                prior = _decode_json(existing[2])
                return {**prior, "replayed": True}

            cur.execute("UPDATE teams SET revision = revision + 1 WHERE team_id = %s", (team_id,))
            cur.execute("SELECT revision FROM teams WHERE team_id = %s", (team_id,))
            rev = int(cur.fetchone()[0])
            event_id = "evt_" + uid()
            cur.execute(
                """
                INSERT INTO team_events (
                    team_id, revision, event_id, room_id, actor_id, kind, body,
                    permission_version, tombstoned, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, FALSE, %s)
                """,
                (team_id, rev, event_id, room_id, actor_id, kind, body, member["permission_version"], ts),
            )
            receipt = {"event_id": event_id, "revision": rev, "replayed": False}
            cur.execute(
                """
                INSERT INTO idempotency_receipts (
                    team_id, actor_id, idempotency_key, action, request_hash, response_json, created_at
                ) VALUES (%s, %s, %s, 'append_event', %s, %s, %s)
                """,
                (team_id, actor_id, idempotency_key, fp, dump(receipt), ts),
            )
            return receipt

    def create_upload_session(self, team_id: str, actor_id: str, data: dict[str, Any]) -> dict[str, Any]:
        room_id = str(data.get("room_id", "")).strip()
        require(bool(room_id), "缺少 room_id。", 400)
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
        with self._tx() as conn:
            cur = conn.cursor()
            self._require_member_tx(cur, team_id, actor_id, room_id=room_id)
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
            file_id = "file_" + uid()
            cur.execute(
                """
                INSERT INTO file_objects (
                    file_id, upload_id, team_id, room_id, object_key, filename,
                    size_bytes, part_size, mime, sha256, backend, version, status,
                    created_by, created_at, completed_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 'uploading', %s, %s, NULL)
                """,
                (
                    file_id,
                    session.upload_id,
                    team_id,
                    room_id,
                    session.object_key,
                    req.filename,
                    session.expected_size,
                    session.part_size,
                    session.mime,
                    session.expected_sha256,
                    session.backend,
                    actor_id,
                    now(),
                ),
            )
        return {
            "file_id": file_id,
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
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT file_id, room_id, object_key, filename, size_bytes, mime, sha256, backend, status, created_by
                FROM file_objects
                WHERE upload_id = %s AND team_id = %s
                """,
                (upload_id, team_id),
            )
            row = cur.fetchone()
            require(row is not None, "上传会话不存在。", 404)
            file_id, room_id, object_key, filename, size_bytes, mime, sha256, backend, status, created_by = row
            require(str(created_by) == actor_id, "仅上传发起人可完成该会话。", 403)
            require(str(status) == "uploading", "上传会话已完成。", 409)
            member = self._require_member_tx(cur, team_id, actor_id, room_id=str(room_id))
            require(manifest.mime == str(mime), "MIME 类型不一致。", 409)
            require(manifest.total_size == int(size_bytes), "文件总大小不一致。", 409)
            require(manifest.sha256 == str(sha256), "SHA-256 校验失败。", 409)
            require(sum(p.size for p in parts) == manifest.total_size, "分片总大小与清单不一致。", 409)
            ordered = [p.part_number for p in sorted(parts, key=lambda item: item.part_number)]
            require(ordered == list(range(1, len(parts) + 1)), "分片编号不连续。", 409)
            if self.signed_store and len(parts) > 1:
                self.signed_store.complete_remote_multipart_upload(str(object_key), upload_id, manifest)

            for part in parts:
                cur.execute(
                    """
                    INSERT INTO file_upload_parts (file_id, part_number, size_bytes, sha256, etag, uploaded_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (file_id, part_number) DO UPDATE SET
                        size_bytes = EXCLUDED.size_bytes,
                        sha256 = EXCLUDED.sha256,
                        etag = EXCLUDED.etag,
                        uploaded_at = EXCLUDED.uploaded_at
                    """,
                    (str(file_id), part.part_number, part.size, part.sha256, part.etag, ts),
                )
            cur.execute(
                "UPDATE file_objects SET status = 'completed', completed_at = %s WHERE file_id = %s",
                (ts, str(file_id)),
            )
            record = {
                "file_id": str(file_id),
                "team_id": team_id,
                "room_id": str(room_id),
                "object_key": str(object_key),
                "filename": str(filename),
                "size": int(size_bytes),
                "mime": str(mime),
                "sha256": str(sha256),
                "status": "completed",
                "backend": str(backend),
            }
            pv = member["permission_version"]

        self.queue.enqueue(
            JobSpec(
                team_id=team_id,
                kind="index_file",
                payload={"file_id": record["file_id"], "room_id": record["room_id"]},
                idempotency_key="idx_" + record["file_id"],
                actor_id=actor_id,
                permission_version=pv,
            )
        )
        return record

    def issue_download_for_actor(
        self,
        team_id: str,
        actor_id: str,
        file_id: str,
        *,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
    ) -> dict[str, Any]:
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT room_id, object_key, sha256, status
                FROM file_objects
                WHERE file_id = %s AND team_id = %s
                """,
                (file_id, team_id),
            )
            row = cur.fetchone()
            require(row is not None and str(row[3]) == "completed", "文件不存在或尚未完成上传。", 404)
            room_id, object_key, sha256, _status = row
            member = self._require_member_tx(cur, team_id, actor_id, room_id=str(room_id))

        if self.signed_store:
            grant = self.signed_store.issue_download_url(
                team_id,
                str(object_key),
                file_id=file_id,
                permission_version=member["permission_version"],
                actor_id=actor_id,
                sha256=str(sha256),
                expires_in_ms=expires_in_ms,
            )
            return {
                "file_id": grant.file_id,
                "team_id": grant.team_id,
                "object_key": grant.object_key,
                "url": grant.url,
                "expires_at": grant.expires_at,
                "sha256": grant.sha256,
                "permission_version": grant.permission_version,
            }

        expires_at = now() + max(1_000, expires_in_ms)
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
            "object_key": str(object_key),
            "url": f"https://cloud.local/download/{file_id}?pv={member['permission_version']}&expires={expires_at}&sig={sig}",
            "expires_at": expires_at,
            "sha256": str(sha256),
            "permission_version": member["permission_version"],
        }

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
        fp = digest(dump({"room_id": room_id, "question": question}))
        receipt_key = "rt:" + idempotency_key
        ts = now()
        with self._tx() as conn:
            cur = conn.cursor()
            member = self._require_member_tx(cur, team_id, actor_id, room_id=room_id)
            cur.execute(
                """
                SELECT action, request_hash, response_json
                FROM idempotency_receipts
                WHERE team_id = %s AND actor_id = %s AND idempotency_key = %s
                """,
                (team_id, actor_id, receipt_key),
            )
            existing = cur.fetchone()
            if existing:
                require(str(existing[0]) == "runtime_query" and str(existing[1]) == fp, "请勿复用同一幂等键查询不同问题。", 409)
                prior = _decode_json(existing[2])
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
                cur.execute(
                    """
                    SELECT event_id, body
                    FROM team_events
                    WHERE team_id = %s AND room_id = %s AND tombstoned = FALSE AND kind != 'answer'
                    ORDER BY revision ASC
                    """,
                    (team_id, room_id),
                )
                candidates = [
                    {"id": idx + 1, "event_id": str(row[0]), "text": str(row[1])}
                    for idx, row in enumerate(cur.fetchall())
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

            cur.execute(
                """
                INSERT INTO idempotency_receipts (
                    team_id, actor_id, idempotency_key, action, request_hash, response_json, created_at
                ) VALUES (%s, %s, %s, 'runtime_query', %s, %s, %s)
                """,
                (team_id, actor_id, receipt_key, fp, dump(response), ts),
            )
            cur.execute(
                """
                INSERT INTO runtime_audit (
                    request_id, team_hash, permission_version, status, prompt_hash,
                    provider_layer, provider_name, created_at
                ) VALUES (%s, %s, %s, %s, %s, 'cloud_runtime', 'postgres-retrieval', %s)
                """,
                (
                    response["request_id"],
                    digest(team_id)[:16],
                    member["permission_version"],
                    response["status"],
                    prompt_hash,
                    ts,
                ),
            )
            return response

    def list_runtime_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._tx() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT request_id, team_hash, permission_version, status, prompt_hash,
                       provider_layer, provider_name, created_at
                FROM runtime_audit
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            return [
                {
                    "request_id": str(r[0]),
                    "team_hash": str(r[1]),
                    "permission_version": int(r[2]),
                    "status": str(r[3]),
                    "prompt_hash": str(r[4]),
                    "provider_layer": str(r[5]),
                    "provider_name": str(r[6]),
                    "created_at": int(r[7]),
                }
                for r in cur.fetchall()
            ]

    # --- TeamBackend Protocol methods (bound to default_team_id / default_actor_id) ---

    def sync(self, cursor: str | None, *, idempotency_key: str) -> SyncPage:
        require(bool(idempotency_key and idempotency_key.strip()), "缺少同步幂等键。", 400)
        res = self.sync_for_actor(self.default_team_id, self.default_actor_id, cursor=cursor)
        return SyncPage(
            revision=int(res["revision"]),
            cursor=str(res["cursor"]),
            next_cursor=str(res["next_cursor"]),
            state=res,
            has_more=False,
            permission_version=int(res["permission_version"]),
        )

    def append_event(self, event: TeamEvent, *, idempotency_key: str) -> EventReceipt:
        actor_id = event.actor_id or self.default_actor_id
        payload = {"room_id": event.room_id, "kind": event.payload.get("kind", "text"), **event.payload}
        res = self.append_event_for_actor(event.team_id, actor_id, idempotency_key, payload)
        return EventReceipt(
            idempotency_key=idempotency_key,
            revision=int(res["revision"]),
            event_id=str(res["event_id"]),
            payload=res,
            replayed=bool(res["replayed"]),
        )

    def get_file_upload(self, request: UploadRequest) -> UploadSession:
        res = self.create_upload_session(
            request.team_id,
            request.actor_id or self.default_actor_id,
            {
                "room_id": request.room_id,
                "filename": request.filename,
                "size": request.size,
                "mime": request.mime,
                "sha256": request.expected_sha256,
                "part_size": request.part_size,
            },
        )
        return UploadSession(
            upload_id=str(res["upload_id"]),
            team_id=str(res["team_id"]),
            object_key=str(res["object_key"]),
            part_size=int(res["part_size"]),
            upload_urls={int(k): v for k, v in res["upload_urls"].items()},
            expires_at=int(res["expires_at"]),
            backend=str(res["backend"]),
            expected_sha256=request.expected_sha256,
            expected_size=request.size,
            mime=request.mime,
        )

    def complete_file_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord:
        res = self.complete_upload_for_actor(
            self.default_team_id,
            self.default_actor_id,
            upload_id,
            {
                "total_size": manifest.total_size,
                "sha256": manifest.sha256,
                "mime": manifest.mime,
                "parts": [
                    {"part_number": p.part_number, "size": p.size, "sha256": p.sha256, "etag": p.etag}
                    for p in manifest.parts
                ],
            },
        )
        return FileRecord(
            file_id=str(res["file_id"]),
            team_id=str(res["team_id"]),
            room_id=str(res["room_id"]),
            object_key=str(res["object_key"]),
            filename=str(res["filename"]),
            size=int(res["size"]),
            mime=str(res["mime"]),
            sha256=str(res["sha256"]),
            status=str(res["status"]),
        )

    def issue_file_download(self, file_id: str) -> DownloadGrant:
        res = self.issue_download_for_actor(self.default_team_id, self.default_actor_id, file_id)
        return DownloadGrant(
            file_id=str(res["file_id"]),
            team_id=str(res["team_id"]),
            object_key=str(res["object_key"]),
            url=str(res["url"]),
            expires_at=int(res["expires_at"]),
            sha256=str(res["sha256"]),
            permission_version=int(res["permission_version"]),
            actor_id=self.default_actor_id,
        )

    def search(self, query: SearchQuery) -> SearchPage:
        actor_id = query.actor_id or self.default_actor_id
        with self._tx() as conn:
            cur = conn.cursor()
            member = self._require_member_tx(cur, query.team_id, actor_id, room_id=query.room_id)
            pattern = f"%{query.text.strip()}%"
            if query.room_id:
                cur.execute(
                    """
                    SELECT event_id, team_id, room_id, actor_id, kind, body, revision, created_at
                    FROM team_events
                    WHERE team_id = %s AND room_id = %s AND tombstoned = FALSE
                      AND LOWER(body) LIKE LOWER(%s)
                    ORDER BY revision DESC
                    LIMIT %s
                    """,
                    (query.team_id, query.room_id, pattern, query.limit),
                )
            else:
                cur.execute(
                    """
                    SELECT e.event_id, e.team_id, e.room_id, e.actor_id, e.kind, e.body, e.revision, e.created_at
                    FROM team_events e
                    JOIN room_memberships rm
                      ON rm.team_id = e.team_id AND rm.room_id = e.room_id AND rm.actor_id = %s
                    WHERE e.team_id = %s AND e.tombstoned = FALSE
                      AND LOWER(e.body) LIKE LOWER(%s)
                    ORDER BY e.revision DESC
                    LIMIT %s
                    """,
                    (actor_id, query.team_id, pattern, query.limit),
                )
            posts = [
                {
                    "id": str(r[0]),
                    "team_id": str(r[1]),
                    "room_id": str(r[2]),
                    "actor_id": str(r[3]),
                    "kind": str(r[4]),
                    "body": str(r[5]),
                    "revision": int(r[6]),
                    "created_at": int(r[7]),
                }
                for r in cur.fetchall()
            ]
        return SearchPage(
            posts=posts,
            moments=[],
            total=len(posts),
            permission_version=member["permission_version"],
        )

    def request_runtime(self, request: RuntimeRequest) -> RuntimeReceipt:
        res = self.runtime_query_for_actor(
            request.team_id,
            request.actor_id or self.default_actor_id,
            request.idempotency_key,
            {"room_id": request.room_id, "question": request.question},
        )
        return RuntimeReceipt(
            request_id=str(res["request_id"]),
            idempotency_key=request.idempotency_key,
            status=str(res["status"]),
            answer=str(res["answer"]),
            citations=list(res["citations"]),
            basis="PostgreSQL 团队资料",
            pending_approval=bool(res["pending_approval"]),
            permission_version=int(res["permission_version"]),
            provider_layer="cloud_runtime",
            provider_name="postgres-retrieval",
            prompt_hash=str(res["prompt_hash"]),
            replayed=bool(res["replayed"]),
        )


def build_default_queue() -> InMemoryJobQueue:
    return InMemoryJobQueue()
