"""Stage 2 single-server Cloud Worker service.

Selects RedisJobQueue (with optional PostgreSQL durable state mirror) when REDIS_URL
is configured, PostgresJobQueue when only DATABASE_URL is configured, or InMemoryJobQueue
for explicit dev/test mode.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..base import Problem, dump, now
from ..contracts import InMemoryJobQueue, JobQueue, QueuedJob
from .config import CloudConfig, check_tcp
from .postgres_backend import PostgresJobQueue
from .redis_queue import RedisJobQueue

JobHandler = Callable[[QueuedJob], dict[str, Any]]


def _default_handler(job: QueuedJob) -> dict[str, Any]:
    return {"handled": True, "kind": job.kind, "team_id": job.team_id, "job_id": job.job_id}


def build_worker_queue(
    config: CloudConfig,
    *,
    connect_fn: Callable[[], Any] | None = None,
    redis_client: Any | None = None,
    use_memory: bool | None = None,
) -> JobQueue:
    memory_only = config.use_memory_adapters if use_memory is None else use_memory
    if memory_only:
        return InMemoryJobQueue()
    pg_store: PostgresJobQueue | None = None
    if config.database_url or connect_fn is not None:
        pg_store = PostgresJobQueue(config.database_url, connect_fn=connect_fn)
    if config.redis_url or redis_client is not None:
        return RedisJobQueue(config.redis_url, client=redis_client, durable_mirror=pg_store)
    if pg_store is not None:
        return pg_store
    return InMemoryJobQueue()


class CloudWorker:
    """Contract-driven worker supporting lease, retry, dead-letter, and healthcheck."""

    def __init__(
        self,
        config: CloudConfig,
        *,
        queue: JobQueue | None = None,
        handlers: dict[str, JobHandler] | None = None,
        worker_id: str = "worker-1",
    ) -> None:
        self.config = config
        self.queue = queue if queue is not None else build_worker_queue(config)
        self.handlers = dict(handlers or {})
        self.worker_id = worker_id
        self.heartbeat_path = Path(config.worker_heartbeat)
        self.stop_event = threading.Event()
        self.processed = 0

    def write_heartbeat(self) -> dict[str, Any]:
        payload = {
            "worker_id": self.worker_id,
            "timestamp": now(),
            "processed": self.processed,
            "queue_adapter": type(self.queue).__name__,
            "postgres": check_tcp(self.config.database_url, 5432),
            "redis": check_tcp(self.config.redis_url, 6379),
            "object_store_backend": self.config.object_store_backend,
        }
        self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.heartbeat_path.with_suffix(".tmp")
        temp.write_text(dump(payload), encoding="utf-8")
        temp.replace(self.heartbeat_path)
        return payload

    def run_once(self, *, now_ms: int | None = None) -> QueuedJob | None:
        job = self.queue.claim(self.worker_id, now_ms=now_ms)
        if not job:
            self.write_heartbeat()
            return None
        handler = self.handlers.get(job.kind, _default_handler)
        try:
            result = handler(job)
            completed = self.queue.complete(job.job_id, job.lease_token, result)
            self.processed += 1
            self.write_heartbeat()
            return completed
        except Problem as exc:
            retryable = exc.code >= 500 or exc.code == 429
            failed = self.queue.fail(job.job_id, job.lease_token, str(exc), retryable=retryable, now_ms=now_ms)
            self.write_heartbeat()
            return failed
        except Exception as exc:  # noqa: BLE001 - Isolate per-job failure and apply retry policy.
            failed = self.queue.fail(job.job_id, job.lease_token, str(exc)[:300], retryable=True, now_ms=now_ms)
            self.write_heartbeat()
            return failed

    def run_forever(self) -> None:
        self.write_heartbeat()
        while not self.stop_event.is_set():
            did_work = self.run_once() is not None
            if not did_work:
                self.stop_event.wait(self.config.worker_poll_seconds)

    @staticmethod
    def is_healthy(heartbeat_path: str | Path, max_age_ms: int = 30_000) -> bool:
        path = Path(heartbeat_path)
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            age = now() - int(data.get("timestamp", 0))
            pg_ok = bool(data.get("postgres", {}).get("reachable", True))
            rd_ok = bool(data.get("redis", {}).get("reachable", True))
            return 0 <= age <= max_age_ms and pg_ok and rd_ok
        except (OSError, ValueError, TypeError):
            return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Crewloom Stage 2 Cloud Worker")
    parser.add_argument("--once", action="store_true", help="Process at most one job and exit")
    parser.add_argument("--memory", action="store_true", help="Explicitly force in-memory dev/test queue")
    parser.add_argument("--healthcheck", action="store_true", help="Verify worker heartbeat recency")
    parser.add_argument(
        "--preflight-oss",
        action="store_true",
        help="Validate external OSS env profile without leaking secrets",
    )
    parser.add_argument("--max-age-ms", type=int, default=30_000)
    opts = parser.parse_args()
    config = CloudConfig.from_env()
    if opts.memory:
        config = CloudConfig(**{**config.__dict__, "use_memory_adapters": True})

    if opts.healthcheck:
        ok = CloudWorker.is_healthy(config.worker_heartbeat, max_age_ms=opts.max_age_ms)
        sys.exit(0 if ok else 1)

    if opts.preflight_oss:
        summary = config.validate_oss_profile()
        print(dump(summary), flush=True)
        return

    worker = CloudWorker(config)

    def _stop(*_: Any) -> None:
        worker.stop_event.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if opts.once:
        worker.run_once()
        return
    print(
        f"Crewloom Cloud Worker started (queue={type(worker.queue).__name__}, backend={config.object_store_backend})",
        flush=True,
    )
    worker.run_forever()


if __name__ == "__main__":
    main()
