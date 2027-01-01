"""Redis-backed JobQueue adapter with atomic Lua EVAL lease ownership and stdlib RESP2 fallback.

Preserves Crewloom's JobQueue contract across multiple concurrent worker processes:
idempotent enqueue (SET NX), atomic single-owner claim & expired-lease takeover (EVAL),
atomic lease-checked complete/fail (EVAL), bounded retries, dead-letter routing,
atomic permission-version revocation (EVAL), and optional PostgreSQL durable mirroring.
"""

from __future__ import annotations

import json
import socket
import threading
import urllib.parse
from typing import Any

from ..base import Problem, digest, dump, now, require, uid
from ..contracts import SAFE_ID_RE, JobSpec, QueuedJob

CLAIM_LUA = """-- crewloom:claim_v1
local leases_key = KEYS[1]
local pending_key = KEYS[2]
local dead_key = KEYS[3]
local job_prefix = ARGV[1]
local now_ms = tonumber(ARGV[2])
local lease_token = ARGV[3]
local dead_ids = {}

local expired = redis.call('ZRANGEBYSCORE', leases_key, '-inf', now_ms)
for _, job_id in ipairs(expired) do
    redis.call('ZREM', leases_key, job_id)
    local raw = redis.call('GET', job_prefix .. job_id)
    if raw then
        local job = cjson.decode(raw)
        if job.state == 'running' and tonumber(job.lease_until) <= now_ms then
            if tonumber(job.attempts) >= tonumber(job.max_attempts) then
                job.state = 'dead_letter'
                job.lease_token = ''
                job.lease_until = 0
                if not job.error or job.error == '' then
                    job.error = 'lease expired after max attempts'
                end
                job.updated_at = now_ms
                redis.call('SET', job_prefix .. job_id, cjson.encode(job))
                redis.call('RPUSH', dead_key, job_id)
                table.insert(dead_ids, job_id)
            else
                job.state = 'running'
                job.attempts = tonumber(job.attempts) + 1
                job.lease_token = lease_token
                job.lease_until = now_ms + tonumber(job.lease_ms)
                job.updated_at = now_ms
                local encoded = cjson.encode(job)
                redis.call('SET', job_prefix .. job_id, encoded)
                redis.call('ZADD', leases_key, job.lease_until, job_id)
                return {'CLAIMED', encoded, cjson.encode(dead_ids)}
            end
        end
    end
end

while true do
    local job_id = redis.call('LPOP', pending_key)
    if not job_id then
        return {'EMPTY', '', cjson.encode(dead_ids)}
    end
    local raw = redis.call('GET', job_prefix .. job_id)
    if raw then
        local job = cjson.decode(raw)
        if job.state == 'queued' then
            if tonumber(job.attempts) >= tonumber(job.max_attempts) then
                job.state = 'dead_letter'
                job.lease_token = ''
                job.lease_until = 0
                if not job.error or job.error == '' then
                    job.error = 'max attempts exhausted'
                end
                job.updated_at = now_ms
                redis.call('SET', job_prefix .. job_id, cjson.encode(job))
                redis.call('RPUSH', dead_key, job_id)
                table.insert(dead_ids, job_id)
            else
                job.state = 'running'
                job.attempts = tonumber(job.attempts) + 1
                job.lease_token = lease_token
                job.lease_until = now_ms + tonumber(job.lease_ms)
                job.updated_at = now_ms
                local encoded = cjson.encode(job)
                redis.call('SET', job_prefix .. job_id, encoded)
                redis.call('ZADD', leases_key, job.lease_until, job_id)
                return {'CLAIMED', encoded, cjson.encode(dead_ids)}
            end
        end
    end
end
"""

COMPLETE_LUA = """-- crewloom:complete_v1
local job_key = KEYS[1]
local leases_key = KEYS[2]
local lease_token = ARGV[1]
local result_json = ARGV[2]
local now_ms = tonumber(ARGV[3])

local raw = redis.call('GET', job_key)
if not raw then
    return {'NOT_FOUND', ''}
end
local job = cjson.decode(raw)
if job.state ~= 'running' or job.lease_token ~= lease_token then
    return {'CONFLICT', ''}
end
job.state = 'done'
job.lease_token = ''
job.lease_until = 0
job.result = cjson.decode(result_json)
job.error = ''
job.updated_at = now_ms
local encoded = cjson.encode(job)
redis.call('SET', job_key, encoded)
redis.call('ZREM', leases_key, job.job_id)
return {'OK', encoded}
"""

FAIL_LUA = """-- crewloom:fail_v1
local job_key = KEYS[1]
local leases_key = KEYS[2]
local pending_key = KEYS[3]
local dead_key = KEYS[4]
local lease_token = ARGV[1]
local err_text = ARGV[2]
local retryable = ARGV[3] == '1'
local now_ms = tonumber(ARGV[4])

local raw = redis.call('GET', job_key)
if not raw then
    return {'NOT_FOUND', ''}
end
local job = cjson.decode(raw)
if job.state ~= 'running' or job.lease_token ~= lease_token then
    return {'CONFLICT', ''}
end
redis.call('ZREM', leases_key, job.job_id)
job.lease_token = ''
job.lease_until = 0
job.error = err_text
job.updated_at = now_ms
if retryable and tonumber(job.attempts) < tonumber(job.max_attempts) then
    job.state = 'queued'
    local encoded = cjson.encode(job)
    redis.call('SET', job_key, encoded)
    redis.call('RPUSH', pending_key, job.job_id)
    return {'OK', encoded}
else
    job.state = 'dead_letter'
    local encoded = cjson.encode(job)
    redis.call('SET', job_key, encoded)
    redis.call('RPUSH', dead_key, job.job_id)
    return {'OK', encoded}
end
"""

INVALIDATE_LUA = """-- crewloom:invalidate_v1
local actor_key = KEYS[1]
local pending_key = KEYS[2]
local leases_key = KEYS[3]
local job_prefix = ARGV[1]
local team_id = ARGV[2]
local actor_id = ARGV[3]
local min_pv = tonumber(ARGV[4])
local now_ms = tonumber(ARGV[5])
local cancelled = {}

local members = redis.call('SMEMBERS', actor_key)
for _, job_id in ipairs(members) do
    local raw = redis.call('GET', job_prefix .. job_id)
    if raw then
        local job = cjson.decode(raw)
        if job.team_id == team_id and job.actor_id == actor_id
           and tonumber(job.permission_version) < min_pv
           and (job.state == 'queued' or job.state == 'running') then
            job.state = 'cancelled'
            job.lease_token = ''
            job.lease_until = 0
            job.error = 'permission version revoked'
            job.updated_at = now_ms
            local encoded = cjson.encode(job)
            redis.call('SET', job_prefix .. job_id, encoded)
            redis.call('LREM', pending_key, 0, job_id)
            redis.call('ZREM', leases_key, job_id)
            table.insert(cancelled, encoded)
        end
    end
end
return cancelled
"""


class RespRedisClient:
    """Minimal thread-safe RESP2 TCP client for Redis (stdlib fallback when redis-py is absent)."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6379,
        *,
        password: str = "",
        db: int = 0,
        timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self._password = password
        self.db = db
        self.timeout = timeout
        self._lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._reader: Any = None

    @classmethod
    def from_url(cls, url: str, *, timeout: float = 5.0) -> RespRedisClient:
        parsed = urllib.parse.urlparse(url)
        require(parsed.scheme in ("redis", "rediss") and bool(parsed.hostname), "REDIS_URL 格式无效。", 400)
        db = 0
        if parsed.path and parsed.path != "/":
            raw_db = parsed.path.lstrip("/")
            require(raw_db.isdigit(), "Redis DB 编号无效。", 400)
            db = int(raw_db)
        return cls(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 6379,
            password=urllib.parse.unquote(parsed.password or ""),
            db=db,
            timeout=timeout,
        )

    def _ensure_connected(self) -> None:
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._sock = sock
        self._reader = sock.makefile("rb")
        if self._password:
            self._raw_command("AUTH", self._password)
        if self.db:
            self._raw_command("SELECT", str(self.db))

    def close(self) -> None:
        with self._lock:
            if self._reader is not None:
                try:
                    self._reader.close()
                except OSError:
                    pass
                self._reader = None
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None

    def _encode(self, *parts: Any) -> bytes:
        chunks = [f"*{len(parts)}\r\n".encode()]
        for part in parts:
            raw = part if isinstance(part, bytes) else str(part).encode()
            chunks.append(f"${len(raw)}\r\n".encode())
            chunks.append(raw + b"\r\n")
        return b"".join(chunks)

    def _read_resp(self) -> Any:
        line = self._reader.readline()
        if not line:
            raise Problem("Redis 连接已断开。", 503)
        prefix = line[:1]
        body = line[1:-2]
        if prefix == b"+":
            return body.decode("utf-8")
        if prefix == b"-":
            raise Problem("Redis 错误：" + body.decode("utf-8", errors="replace"), 502)
        if prefix == b":":
            return int(body)
        if prefix == b"$":
            length = int(body)
            if length == -1:
                return None
            data = self._reader.read(length + 2)
            return data[:-2].decode("utf-8")
        if prefix == b"*":
            count = int(body)
            if count == -1:
                return None
            return [self._read_resp() for _ in range(count)]
        raise Problem("无法解析 Redis 响应。", 502)

    def _raw_command(self, *parts: Any) -> Any:
        assert self._sock is not None
        self._sock.sendall(self._encode(*parts))
        return self._read_resp()

    def execute_command(self, *parts: Any) -> Any:
        with self._lock:
            try:
                self._ensure_connected()
                return self._raw_command(*parts)
            except OSError as exc:
                self.close()
                raise Problem("连接 Redis 失败。", 503) from exc

    def ping(self) -> bool:
        return self.execute_command("PING") == "PONG"

    def get(self, key: str) -> str | None:
        return self.execute_command("GET", key)

    def set(self, key: str, value: str, *, nx: bool = False) -> bool:
        args: list[Any] = ["SET", key, value]
        if nx:
            args.append("NX")
        return self.execute_command(*args) is not None

    def delete(self, *keys: str) -> int:
        return int(self.execute_command("DEL", *keys))

    def rpush(self, key: str, *values: str) -> int:
        return int(self.execute_command("RPUSH", key, *values))

    def lpop(self, key: str) -> str | None:
        return self.execute_command("LPOP", key)

    def lrem(self, key: str, count: int, value: str) -> int:
        return int(self.execute_command("LREM", key, count, value))

    def zadd(self, key: str, mapping: dict[str, float | int]) -> int:
        args: list[Any] = ["ZADD", key]
        for member, score in mapping.items():
            args.extend([score, member])
        return int(self.execute_command(*args))

    def zrem(self, key: str, *members: str) -> int:
        return int(self.execute_command("ZREM", key, *members))

    def zrangebyscore(self, key: str, min_score: Any, max_score: Any) -> list[str]:
        result = self.execute_command("ZRANGEBYSCORE", key, min_score, max_score)
        return list(result or [])

    def sadd(self, key: str, *members: str) -> int:
        return int(self.execute_command("SADD", key, *members))

    def smembers(self, key: str) -> set[str]:
        result = self.execute_command("SMEMBERS", key)
        return set(result or [])

    def srem(self, key: str, *members: str) -> int:
        return int(self.execute_command("SREM", key, *members))

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        return self.execute_command("EVAL", script, numkeys, *keys_and_args)


def connect_redis(redis_url: str) -> Any:
    require(bool(redis_url), "缺少 REDIS_URL 配置。", 500)
    try:
        import redis  # type: ignore[import-not-found]

        return redis.Redis.from_url(redis_url, decode_responses=True)
    except ImportError:
        return RespRedisClient.from_url(redis_url)


class RedisJobQueue:
    """JobQueue adapter backed by Redis Lua EVAL atomicity + optional PostgreSQL durable mirror."""

    def __init__(
        self,
        redis_url: str = "",
        *,
        client: Any | None = None,
        prefix: str = "crewloom:jobs",
        durable_mirror: Any | None = None,
    ) -> None:
        self.redis_url = redis_url
        self.client = client if client is not None else connect_redis(redis_url)
        self.prefix = prefix.rstrip(":")
        self.durable_mirror = durable_mirror

    def _job_prefix(self) -> str:
        return f"{self.prefix}:job:"

    def _job_key(self, job_id: str) -> str:
        return f"{self._job_prefix()}{job_id}"

    def _idem_key(self, team_id: str, idempotency_key: str) -> str:
        return f"{self.prefix}:idem:{team_id}:{idempotency_key}"

    def _pending_key(self) -> str:
        return f"{self.prefix}:pending"

    def _leases_key(self) -> str:
        return f"{self.prefix}:leases"

    def _dead_letter_key(self) -> str:
        return f"{self.prefix}:dead_letter"

    def _all_key(self) -> str:
        return f"{self.prefix}:all"

    def _team_key(self, team_id: str) -> str:
        return f"{self.prefix}:team:{team_id}"

    def _actor_key(self, team_id: str, actor_id: str) -> str:
        return f"{self.prefix}:actor:{team_id}:{actor_id}"

    @staticmethod
    def _serialize(job: QueuedJob) -> str:
        data = {**job.__dict__}
        data.pop("replayed", None)
        return dump(data)

    @staticmethod
    def _deserialize(raw: str | None, *, replayed: bool = False) -> QueuedJob | None:
        if not raw:
            return None
        data = json.loads(raw)
        data["replayed"] = replayed
        return QueuedJob(**data)

    def _mirror(self, job: QueuedJob) -> None:
        if self.durable_mirror is not None:
            self.durable_mirror.mirror_job(job)

    def enqueue(self, spec: JobSpec) -> QueuedJob:
        require(bool(spec.team_id) and bool(SAFE_ID_RE.fullmatch(spec.team_id)), "无效的团队标识。", 400)
        require(bool(spec.kind.strip()), "任务类型不能为空。", 400)
        require(bool(spec.idempotency_key.strip()), "缺少幂等键。", 400)
        require(spec.max_attempts >= 1 and spec.lease_ms >= 100, "任务重试或租约配置无效。", 400)

        fingerprint = digest(dump({"kind": spec.kind, "payload": spec.payload, "actor_id": spec.actor_id}))
        idem_key = self._idem_key(spec.team_id, spec.idempotency_key)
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
        # Pre-write the job body before atomic SET NX on idem_key so concurrent replays always find it.
        self.client.set(self._job_key(job.job_id), self._serialize(job))
        claimed_idem = self.client.set(idem_key, dump({"job_id": job.job_id, "fp": fingerprint}), nx=True)
        if not claimed_idem:
            self.client.delete(self._job_key(job.job_id))
            existing_raw = self.client.get(idem_key)
            existing = json.loads(existing_raw or "{}")
            require(existing.get("fp") == fingerprint, "请勿将同一幂等键复用于不同任务。", 409)
            found = self._deserialize(self.client.get(self._job_key(existing["job_id"])), replayed=True)
            require(found is not None, "幂等任务记录丢失。", 500)
            return found

        self._mirror(job)
        self.client.sadd(self._all_key(), job.job_id)
        self.client.sadd(self._team_key(job.team_id), job.job_id)
        if job.actor_id:
            self.client.sadd(self._actor_key(job.team_id, job.actor_id), job.job_id)
        self.client.rpush(self._pending_key(), job.job_id)
        return QueuedJob(**job.__dict__)

    def claim(self, worker_id: str, *, now_ms: int | None = None) -> QueuedJob | None:
        require(bool(worker_id.strip()), "worker_id 不能为空。", 400)
        current = now() if now_ms is None else now_ms
        lease_token = f"{worker_id}:{uid()}"
        reply = self.client.eval(
            CLAIM_LUA,
            3,
            self._leases_key(),
            self._pending_key(),
            self._dead_letter_key(),
            self._job_prefix(),
            str(current),
            lease_token,
        )
        require(isinstance(reply, list) and len(reply) >= 2, "Redis 原子领取响应无效。", 502)
        status, encoded = reply[0], reply[1]
        dead_ids = json.loads(reply[2]) if len(reply) >= 3 and reply[2] else []
        for dead_id in dead_ids:
            dead_job = self.get(str(dead_id))
            if dead_job is not None:
                self._mirror(dead_job)
        if status != "CLAIMED" or not encoded:
            return None
        claimed = self._deserialize(encoded)
        require(claimed is not None, "Redis 任务数据损坏。", 502)
        self._mirror(claimed)
        return claimed

    def complete(self, job_id: str, lease_token: str, result: dict[str, Any]) -> QueuedJob:
        reply = self.client.eval(
            COMPLETE_LUA,
            2,
            self._job_key(job_id),
            self._leases_key(),
            lease_token,
            dump(dict(result)),
            str(now()),
        )
        require(isinstance(reply, list) and len(reply) >= 2, "Redis 原子完成响应无效。", 502)
        status, encoded = reply[0], reply[1]
        if status == "NOT_FOUND":
            raise Problem("任务不存在。", 404)
        if status == "CONFLICT":
            raise Problem("任务租约已失效或已被接管。", 409)
        completed = self._deserialize(encoded)
        require(completed is not None, "Redis 任务数据损坏。", 502)
        self._mirror(completed)
        return completed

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
        reply = self.client.eval(
            FAIL_LUA,
            4,
            self._job_key(job_id),
            self._leases_key(),
            self._pending_key(),
            self._dead_letter_key(),
            lease_token,
            error[:500],
            "1" if retryable else "0",
            str(current),
        )
        require(isinstance(reply, list) and len(reply) >= 2, "Redis 原子失败回写响应无效。", 502)
        status, encoded = reply[0], reply[1]
        if status == "NOT_FOUND":
            raise Problem("任务不存在。", 404)
        if status == "CONFLICT":
            raise Problem("任务租约已失效或已被接管。", 409)
        updated = self._deserialize(encoded)
        require(updated is not None, "Redis 任务数据损坏。", 502)
        self._mirror(updated)
        return updated

    def invalidate_permission(self, team_id: str, actor_id: str, min_permission_version: int) -> int:
        cancelled_rows = self.client.eval(
            INVALIDATE_LUA,
            3,
            self._actor_key(team_id, actor_id),
            self._pending_key(),
            self._leases_key(),
            self._job_prefix(),
            team_id,
            actor_id,
            str(min_permission_version),
            str(now()),
        )
        cancelled_list = list(cancelled_rows or [])
        for raw in cancelled_list:
            job = self._deserialize(raw)
            if job is not None:
                self._mirror(job)
        return len(cancelled_list)

    def get(self, job_id: str) -> QueuedJob | None:
        return self._deserialize(self.client.get(self._job_key(job_id)))

    def stats(self, team_id: str | None = None) -> dict[str, int]:
        counts = {"queued": 0, "running": 0, "done": 0, "dead_letter": 0, "cancelled": 0}
        key = self._team_key(team_id) if team_id else self._all_key()
        for job_id in self.client.smembers(key):
            job = self._deserialize(self.client.get(self._job_key(job_id)))
            if job is not None:
                counts[job.state] = counts.get(job.state, 0) + 1
        return counts
