"""Stage 2 cloud adapter tests (PostgreSQL TeamBackend, Redis JobQueue, S3v4 & OSS V4).

All tests run completely offline without a Docker daemon, live PostgreSQL/Redis server,
or real cloud credentials by using in-process fake PostgreSQL, fake HTTP object-store,
and loopback TCP fake RESP2 servers with atomic EVAL execution.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import re
import socket
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from crewloom.base import Problem, digest, dump, now
from crewloom.cloud.api import CloudAPIServer, CloudTeamService, build_cloud_service
from crewloom.cloud.config import CloudConfig
from crewloom.cloud.object_store import OSSV4ObjectStore, S3V4ObjectStore
from crewloom.cloud.postgres_backend import PostgresJobQueue, PostgresTeamBackend
from crewloom.cloud.redis_queue import RedisJobQueue, RespRedisClient
from crewloom.cloud.worker import CloudWorker, build_worker_queue
from crewloom.contracts import (
    InMemoryJobQueue,
    JobQueue,
    JobSpec,
    PartItem,
    PartManifest,
    RuntimeRequest,
    SearchQuery,
    TeamBackend,
    TeamEvent,
    UploadRequest,
)

ROOT = Path(__file__).resolve().parents[1]


class FakePostgresCursor:
    def __init__(self, inner: sqlite3.Cursor) -> None:
        self._inner = inner

    @staticmethod
    def _translate(sql: str) -> str:
        translated = sql.replace("%s", "?")
        translated = re.sub(r"'\{\}'::jsonb", "'{}'", translated, flags=re.IGNORECASE)
        translated = re.sub(r"\bJSONB\b", "TEXT", translated, flags=re.IGNORECASE)
        translated = re.sub(r"\bFOR\s+UPDATE\s+SKIP\s+LOCKED\b", "", translated, flags=re.IGNORECASE)
        return translated

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> FakePostgresCursor:
        self._inner.execute(self._translate(sql), params)
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._inner.fetchone()

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._inner.fetchall()

    @property
    def rowcount(self) -> int:
        return self._inner.rowcount


class FakePostgresConnection:
    """SQLite-backed DB-API 2.0 adapter mimicking psycopg transactions for offline tests."""

    def __init__(self, db_path: Path) -> None:
        self._conn = sqlite3.connect(str(db_path), timeout=10)
        self._conn.execute("PRAGMA foreign_keys = ON")

    def cursor(self) -> FakePostgresCursor:
        return FakePostgresCursor(self._conn.cursor())

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


class FakeObjectStoreHTTPServer:
    """Loopback fake HTTP server for MinIO (S3 CreateMultipartUpload) and OSS (InitiateMultipartUpload)."""

    def __init__(self, *, upload_id: str = "server-upload-001", status_code: int = 200, xml_body: bytes | None = None):
        self.upload_id = upload_id
        self.status_code = status_code
        self.xml_body = xml_body
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                parent.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                payload = (
                    parent.xml_body
                    if parent.xml_body is not None
                    else (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        '<InitiateMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                        f"<Bucket>crewloom-team-files</Bucket><Key>obj</Key><UploadId>{parent.upload_id}</UploadId>"
                        "</InitiateMultipartUploadResult>"
                    ).encode()
                )
                self.send_response(parent.status_code)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.httpd.server_port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeRespRedisServer:
    """Loopback TCP RESP2 server supporting atomic EVAL scripts used by RedisJobQueue."""

    def __init__(self, *, password: str = "test-redis-pass") -> None:
        self.password = password
        self._lock = threading.RLock()
        self._kv: dict[str, str] = {}
        self._lists: dict[str, list[str]] = {}
        self._zsets: dict[str, dict[str, float]] = {}
        self._sets: dict[str, set[str]] = {}
        self.eval_scripts: list[str] = []
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(32)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"redis://:{self.password}@127.0.0.1:{self.port}/0"

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()

    @staticmethod
    def _read_command(reader: Any) -> list[str] | None:
        header = reader.readline()
        if not header or not header.startswith(b"*"):
            return None
        count = int(header[1:-2])
        parts: list[str] = []
        for _ in range(count):
            bulk = reader.readline()
            if not bulk.startswith(b"$"):
                return None
            length = int(bulk[1:-2])
            data = reader.read(length + 2)
            parts.append(data[:-2].decode("utf-8"))
        return parts

    @staticmethod
    def _bulk(value: str | None) -> bytes:
        if value is None:
            return b"$-1\r\n"
        raw = value.encode()
        return f"${len(raw)}\r\n".encode() + raw + b"\r\n"

    @classmethod
    def _array(cls, values: list[str]) -> bytes:
        return f"*{len(values)}\r\n".encode() + b"".join(cls._bulk(v) for v in values)

    def _handle_client(self, sock: socket.socket) -> None:
        authed = not bool(self.password)
        reader = sock.makefile("rb")
        try:
            while not self._stop.is_set():
                cmd = self._read_command(reader)
                if not cmd:
                    break
                op = cmd[0].upper()
                if op == "AUTH":
                    if len(cmd) >= 2 and cmd[1] == self.password:
                        authed = True
                        sock.sendall(b"+OK\r\n")
                    else:
                        sock.sendall(b"-ERR invalid password\r\n")
                    continue
                if not authed:
                    sock.sendall(b"-NOAUTH Authentication required.\r\n")
                    continue
                sock.sendall(self._dispatch(op, cmd[1:]))
        except OSError:
            pass
        finally:
            reader.close()
            sock.close()

    def _eval_atomic(self, script: str, keys: list[str], argv: list[str]) -> bytes:
        first_line = script.splitlines()[0].strip() if script else ""
        self.eval_scripts.append(first_line)

        if first_line == "-- crewloom:claim_v1":
            leases_key, pending_key, dead_key = keys[0], keys[1], keys[2]
            job_prefix, now_ms, lease_token = argv[0], int(argv[1]), argv[2]
            dead_ids: list[str] = []
            zset = self._zsets.setdefault(leases_key, {})
            expired = [m for m, s in sorted(zset.items(), key=lambda kv: (kv[1], kv[0])) if s <= now_ms]
            for job_id in expired:
                zset.pop(job_id, None)
                raw = self._kv.get(job_prefix + job_id)
                if not raw:
                    continue
                job = json.loads(raw)
                if job["state"] == "running" and int(job["lease_until"]) <= now_ms:
                    if int(job["attempts"]) >= int(job["max_attempts"]):
                        job["state"] = "dead_letter"
                        job["lease_token"] = ""
                        job["lease_until"] = 0
                        job["error"] = job.get("error") or "lease expired after max attempts"
                        job["updated_at"] = now_ms
                        self._kv[job_prefix + job_id] = dump(job)
                        self._lists.setdefault(dead_key, []).append(job_id)
                        dead_ids.append(job_id)
                    else:
                        job["state"] = "running"
                        job["attempts"] = int(job["attempts"]) + 1
                        job["lease_token"] = lease_token
                        job["lease_until"] = now_ms + int(job["lease_ms"])
                        job["updated_at"] = now_ms
                        encoded = dump(job)
                        self._kv[job_prefix + job_id] = encoded
                        zset[job_id] = float(job["lease_until"])
                        return self._array(["CLAIMED", encoded, dump(dead_ids)])

            pending = self._lists.setdefault(pending_key, [])
            while pending:
                job_id = pending.pop(0)
                raw = self._kv.get(job_prefix + job_id)
                if not raw:
                    continue
                job = json.loads(raw)
                if job["state"] != "queued":
                    continue
                if int(job["attempts"]) >= int(job["max_attempts"]):
                    job["state"] = "dead_letter"
                    job["lease_token"] = ""
                    job["lease_until"] = 0
                    job["error"] = job.get("error") or "max attempts exhausted"
                    job["updated_at"] = now_ms
                    self._kv[job_prefix + job_id] = dump(job)
                    self._lists.setdefault(dead_key, []).append(job_id)
                    dead_ids.append(job_id)
                    continue
                job["state"] = "running"
                job["attempts"] = int(job["attempts"]) + 1
                job["lease_token"] = lease_token
                job["lease_until"] = now_ms + int(job["lease_ms"])
                job["updated_at"] = now_ms
                encoded = dump(job)
                self._kv[job_prefix + job_id] = encoded
                zset[job_id] = float(job["lease_until"])
                return self._array(["CLAIMED", encoded, dump(dead_ids)])
            return self._array(["EMPTY", "", dump(dead_ids)])

        if first_line == "-- crewloom:complete_v1":
            job_key, leases_key = keys[0], keys[1]
            lease_token, result_json, now_ms = argv[0], argv[1], int(argv[2])
            raw = self._kv.get(job_key)
            if not raw:
                return self._array(["NOT_FOUND", ""])
            job = json.loads(raw)
            if job["state"] != "running" or job["lease_token"] != lease_token:
                return self._array(["CONFLICT", ""])
            job["state"] = "done"
            job["lease_token"] = ""
            job["lease_until"] = 0
            job["result"] = json.loads(result_json)
            job["error"] = ""
            job["updated_at"] = now_ms
            encoded = dump(job)
            self._kv[job_key] = encoded
            self._zsets.get(leases_key, {}).pop(job["job_id"], None)
            return self._array(["OK", encoded])

        if first_line == "-- crewloom:fail_v1":
            job_key, leases_key, pending_key, dead_key = keys[0], keys[1], keys[2], keys[3]
            lease_token, err_text, retryable, now_ms = argv[0], argv[1], argv[2] == "1", int(argv[3])
            raw = self._kv.get(job_key)
            if not raw:
                return self._array(["NOT_FOUND", ""])
            job = json.loads(raw)
            if job["state"] != "running" or job["lease_token"] != lease_token:
                return self._array(["CONFLICT", ""])
            self._zsets.get(leases_key, {}).pop(job["job_id"], None)
            job["lease_token"] = ""
            job["lease_until"] = 0
            job["error"] = err_text
            job["updated_at"] = now_ms
            if retryable and int(job["attempts"]) < int(job["max_attempts"]):
                job["state"] = "queued"
                encoded = dump(job)
                self._kv[job_key] = encoded
                self._lists.setdefault(pending_key, []).append(job["job_id"])
            else:
                job["state"] = "dead_letter"
                encoded = dump(job)
                self._kv[job_key] = encoded
                self._lists.setdefault(dead_key, []).append(job["job_id"])
            return self._array(["OK", encoded])

        if first_line == "-- crewloom:invalidate_v1":
            actor_key, pending_key, leases_key = keys[0], keys[1], keys[2]
            job_prefix, team_id, actor_id, min_pv, now_ms = argv[0], argv[1], argv[2], int(argv[3]), int(argv[4])
            cancelled: list[str] = []
            for job_id in sorted(self._sets.get(actor_key, set())):
                raw = self._kv.get(job_prefix + job_id)
                if not raw:
                    continue
                job = json.loads(raw)
                if (
                    job["team_id"] == team_id
                    and job["actor_id"] == actor_id
                    and int(job["permission_version"]) < min_pv
                    and job["state"] in ("queued", "running")
                ):
                    job["state"] = "cancelled"
                    job["lease_token"] = ""
                    job["lease_until"] = 0
                    job["error"] = "permission version revoked"
                    job["updated_at"] = now_ms
                    encoded = dump(job)
                    self._kv[job_prefix + job_id] = encoded
                    if pending_key in self._lists:
                        self._lists[pending_key] = [x for x in self._lists[pending_key] if x != job_id]
                    self._zsets.get(leases_key, {}).pop(job_id, None)
                    cancelled.append(encoded)
            return self._array(cancelled)

        return f"-ERR unsupported lua script {first_line}\r\n".encode()

    def _dispatch(self, op: str, args: list[str]) -> bytes:
        with self._lock:
            if op == "PING":
                return b"+PONG\r\n"
            if op == "SELECT":
                return b"+OK\r\n"
            if op == "EVAL":
                script = args[0]
                numkeys = int(args[1])
                keys = args[2 : 2 + numkeys]
                argv = args[2 + numkeys :]
                return self._eval_atomic(script, keys, argv)
            if op == "GET":
                return self._bulk(self._kv.get(args[0]))
            if op == "SET":
                key, val = args[0], args[1]
                nx = len(args) > 2 and args[2].upper() == "NX"
                if nx and key in self._kv:
                    return b"$-1\r\n"
                self._kv[key] = val
                return b"+OK\r\n"
            if op == "DEL":
                removed = sum(1 for k in args if self._kv.pop(k, None) is not None)
                return f":{removed}\r\n".encode()
            if op == "RPUSH":
                lst = self._lists.setdefault(args[0], [])
                lst.extend(args[1:])
                return f":{len(lst)}\r\n".encode()
            if op == "LPOP":
                lst = self._lists.get(args[0], [])
                return self._bulk(lst.pop(0) if lst else None)
            if op == "LREM":
                key, _count, target = args[0], int(args[1]), args[2]
                lst = self._lists.get(key, [])
                before = len(lst)
                self._lists[key] = [item for item in lst if item != target]
                return f":{before - len(self._lists[key])}\r\n".encode()
            if op == "ZADD":
                zset = self._zsets.setdefault(args[0], {})
                added = 0
                for idx in range(1, len(args), 2):
                    score, member = float(args[idx]), args[idx + 1]
                    if member not in zset:
                        added += 1
                    zset[member] = score
                return f":{added}\r\n".encode()
            if op == "ZREM":
                zset = self._zsets.get(args[0], {})
                removed = sum(1 for m in args[1:] if zset.pop(m, None) is not None)
                return f":{removed}\r\n".encode()
            if op == "ZRANGEBYSCORE":
                zset = self._zsets.get(args[0], {})
                lo = float("-inf") if args[1] == "-inf" else float(args[1])
                hi = float("inf") if args[2] == "+inf" else float(args[2])
                matched = [m for m, s in sorted(zset.items(), key=lambda kv: (kv[1], kv[0])) if lo <= s <= hi]
                return self._array(matched)
            if op == "SADD":
                s = self._sets.setdefault(args[0], set())
                before = len(s)
                s.update(args[1:])
                return f":{len(s) - before}\r\n".encode()
            if op == "SMEMBERS":
                return self._array(sorted(self._sets.get(args[0], set())))
            if op == "SREM":
                s = self._sets.get(args[0], set())
                removed = sum(1 for m in args[1:] if m in s and (s.discard(m) or True))
                return f":{removed}\r\n".encode()
            return f"-ERR unknown command {op}\r\n".encode()


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None):
    raw = dump(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", **(headers or {})}
    if raw is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=raw, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8"))
        finally:
            err.close()


class CloudAdaptersTest(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pg_path = self.root / "fake_postgres.sqlite"
        self.connect_fn = lambda: FakePostgresConnection(self.pg_path)
        self.redis_server = FakeRespRedisServer()
        self.addCleanup(self.redis_server.close)

    def test_s3v4_minio_presign_matches_aws4_reference_and_keeps_secret_private(self):
        secret = "MINIO_SUPER_SECRET_KEY_NEVER_IN_URL"
        store = S3V4ObjectStore(
            endpoint="http://minio:9000",
            bucket="crewloom-team-files",
            access_key_id="AKIAIOSFODNN7EXAMPLE",
            access_key_secret=secret,
            region="us-east-1",
            path_style=True,
        )
        fixed_dt = datetime.datetime(2027, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        url, expires_at = store.presign_url(
            "PUT",
            "team-alpha/room-1/spec.pdf",
            expires_in_ms=300_000,
            query_params={"partNumber": "2", "uploadId": "upl_123"},
            now_dt=fixed_dt,
        )
        self.assertNotIn(secret, url)
        self.assertNotIn(secret, repr(store))
        self.assertNotIn("key_id_hash=", url)
        self.assertEqual(expires_at, int((fixed_dt + datetime.timedelta(seconds=300)).timestamp() * 1000))

        parsed = urllib.parse.urlsplit(url)
        self.assertEqual(parsed.scheme, "http")
        self.assertEqual(parsed.netloc, "minio:9000")
        self.assertEqual(parsed.path, "/crewloom-team-files/team-alpha/room-1/spec.pdf")
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["X-Amz-Algorithm"], ["AWS4-HMAC-SHA256"])
        self.assertEqual(qs["X-Amz-Credential"], ["AKIAIOSFODNN7EXAMPLE/20270101/us-east-1/s3/aws4_request"])
        self.assertEqual(qs["X-Amz-Date"], ["20270101T120000Z"])
        self.assertEqual(qs["X-Amz-Expires"], ["300"])
        self.assertEqual(qs["X-Amz-SignedHeaders"], ["host"])
        self.assertEqual(qs["partNumber"], ["2"])
        self.assertEqual(qs["uploadId"], ["upl_123"])

        # Independent AWS SigV4 reference signature verification.
        canonical_qs = "&".join(
            f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v[0], safe='-_.~')}"
            for k, v in sorted(qs.items())
            if k != "X-Amz-Signature"
        )
        canonical_request = (
            f"PUT\n/crewloom-team-files/team-alpha/room-1/spec.pdf\n{canonical_qs}\n"
            "host:minio:9000\n\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                "20270101T120000Z",
                "20270101/us-east-1/s3/aws4_request",
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        k_date = hmac.new(("AWS4" + secret).encode(), b"20270101", hashlib.sha256).digest()
        k_region = hmac.new(k_date, b"us-east-1", hashlib.sha256).digest()
        k_service = hmac.new(k_region, b"s3", hashlib.sha256).digest()
        k_signing = hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()
        expected_sig = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(qs["X-Amz-Signature"], [expected_sig])

        with self.assertRaises(Problem):
            store.presign_url("GET", "team-alpha/room-1/spec.pdf", expires_in_ms=7200_000, now_dt=fixed_dt)

    def test_s3v4_and_ossv4_multipart_initiate_via_fake_http_object_stores(self):
        # 1) MinIO S3v4 against a real loopback HTTP server using default_http_request.
        minio_secret = "MINIO_INIT_SECRET_DO_NOT_LEAK"
        fake_minio = FakeObjectStoreHTTPServer(upload_id="minio-real-upload-42")
        self.addCleanup(fake_minio.close)
        s3 = S3V4ObjectStore(
            endpoint=fake_minio.endpoint,
            bucket="crewloom-team-files",
            access_key_id="MINIO_TEST_AK",
            access_key_secret=minio_secret,
            region="us-east-1",
            path_style=True,
        )
        # Single-part upload stays direct PUT with zero initiate requests.
        single = s3.create_multipart_upload(
            "team-alpha",
            "team-alpha/room-1/small.txt",
            mime="text/plain",
            size=256,
            expected_sha256=digest(b"small"),
            part_size=512,
        )
        self.assertEqual(len(fake_minio.requests), 0)
        self.assertEqual(list(single.upload_urls.keys()), [1])
        self.assertNotIn("uploadId=", single.upload_urls[1])
        self.assertNotIn("partNumber=", single.upload_urls[1])
        self.assertIn("X-Amz-Signature=", single.upload_urls[1])

        # Multi-part upload initiates via POST ?uploads and signs parts with server UploadId.
        multi = s3.create_multipart_upload(
            "team-alpha",
            "team-alpha/room-1/big.bin",
            mime="application/octet-stream",
            size=1500,
            expected_sha256=digest(b"big"),
            part_size=512,
        )
        self.assertEqual(len(fake_minio.requests), 1)
        req_minio = fake_minio.requests[0]
        self.assertEqual(req_minio["path"], "/crewloom-team-files/team-alpha/room-1/big.bin?uploads")
        self.assertTrue(req_minio["headers"]["authorization"].startswith("AWS4-HMAC-SHA256 Credential=MINIO_TEST_AK/"))
        self.assertIn("x-amz-date", req_minio["headers"])
        self.assertIn("x-amz-content-sha256", req_minio["headers"])
        self.assertNotIn(minio_secret, dump(req_minio["headers"]))
        self.assertEqual(multi.upload_id, "minio-real-upload-42")
        self.assertEqual(sorted(multi.upload_urls), [1, 2, 3])
        for part_no, part_url in multi.upload_urls.items():
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(part_url).query)
            self.assertEqual(qs["uploadId"], ["minio-real-upload-42"])
            self.assertEqual(qs["partNumber"], [str(part_no)])
            self.assertEqual(qs["X-Amz-Algorithm"], ["AWS4-HMAC-SHA256"])
            self.assertNotIn(minio_secret, part_url)

        # Error from object store during initiate fails cleanly with 502.
        failing_minio = FakeObjectStoreHTTPServer(status_code=403, xml_body=b"<Error><Code>AccessDenied</Code></Error>")
        self.addCleanup(failing_minio.close)
        s3_fail = S3V4ObjectStore(
            endpoint=failing_minio.endpoint,
            bucket="crewloom-team-files",
            access_key_id="AK",
            access_key_secret="SK",
        )
        with self.assertRaises(Problem) as ctx:
            s3_fail.create_multipart_upload(
                "team-alpha",
                "team-alpha/room-1/big.bin",
                mime="application/octet-stream",
                size=1024,
                expected_sha256=digest(b"big"),
                part_size=512,
            )
        self.assertEqual(ctx.exception.code, 502)

        # 2) Alibaba Cloud OSS V4 bridged to a loopback fake HTTP server while keeping HTTPS enforcement.
        oss_secret = "OSS_INIT_SECRET_DO_NOT_LEAK"
        fake_oss = FakeObjectStoreHTTPServer(upload_id="OSS-REAL-UPL-7788")
        self.addCleanup(fake_oss.close)

        def bridge_https_to_fake_oss(method: str, url: str, headers: dict[str, str], body: bytes, timeout: float):
            parsed = urllib.parse.urlsplit(url)
            self.assertEqual(parsed.scheme, "https")
            self.assertEqual(parsed.netloc, "crewloom-team-files.oss-cn-hangzhou.aliyuncs.com")
            target = f"{fake_oss.endpoint}{parsed.path}?{parsed.query}"
            req = urllib.request.Request(target, data=body, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.read()

        oss = OSSV4ObjectStore(
            endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            bucket="crewloom-team-files",
            access_key_id="LTAI5tTestAK",
            access_key_secret=oss_secret,
            region="cn-hangzhou",
            security_token="STS.init-token",
            request_fn=bridge_https_to_fake_oss,
        )
        # Single-part OSS upload: no initiate call, direct PUT.
        oss_single = oss.create_multipart_upload(
            "team-alpha",
            "team-alpha/room-1/single.md",
            mime="text/markdown",
            size=100,
            expected_sha256=digest(b"single"),
            part_size=512,
        )
        self.assertEqual(len(fake_oss.requests), 0)
        self.assertNotIn("uploadId=", oss_single.upload_urls[1])
        self.assertIn("x-oss-signature-version=OSS4-HMAC-SHA256", oss_single.upload_urls[1])

        # Multi-part OSS upload: calls POST ?uploads with OSS4-HMAC-SHA256 header and signs parts with server UploadId.
        oss_multi = oss.create_multipart_upload(
            "team-alpha",
            "team-alpha/room-1/video.mp4",
            mime="video/mp4",
            size=1200,
            expected_sha256=digest(b"video"),
            part_size=512,
        )
        self.assertEqual(len(fake_oss.requests), 1)
        req_oss = fake_oss.requests[0]
        self.assertEqual(req_oss["path"], "/team-alpha/room-1/video.mp4?uploads")
        self.assertTrue(req_oss["headers"]["authorization"].startswith("OSS4-HMAC-SHA256 Credential=LTAI5tTestAK/"))
        self.assertEqual(req_oss["headers"]["x-oss-security-token"], "STS.init-token")
        self.assertEqual(req_oss["headers"]["x-oss-content-sha256"], "UNSIGNED-PAYLOAD")
        self.assertNotIn(oss_secret, dump(req_oss["headers"]))
        self.assertEqual(oss_multi.upload_id, "OSS-REAL-UPL-7788")
        self.assertEqual(sorted(oss_multi.upload_urls), [1, 2, 3])
        for part_no, part_url in oss_multi.upload_urls.items():
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(part_url).query)
            self.assertEqual(qs["uploadId"], ["OSS-REAL-UPL-7788"])
            self.assertEqual(qs["partNumber"], [str(part_no)])
            self.assertEqual(qs["x-oss-signature-version"], ["OSS4-HMAC-SHA256"])
            self.assertNotIn(oss_secret, part_url)

    def test_remote_multipart_completion_is_server_side_and_uses_etags(self):
        fake_minio = FakeObjectStoreHTTPServer(upload_id="complete-s3-upload")
        self.addCleanup(fake_minio.close)
        s3 = S3V4ObjectStore(
            endpoint=fake_minio.endpoint,
            bucket="crewloom-team-files",
            access_key_id="MINIO_TEST_AK",
            access_key_secret="MINIO_COMPLETE_SECRET",
            region="us-east-1",
        )
        session = s3.create_multipart_upload(
            "team-alpha",
            "team-alpha/room-1/big.bin",
            mime="application/octet-stream",
            size=1024,
            expected_sha256=digest(b"big"),
            part_size=512,
        )
        manifest = PartManifest(
            parts=(
                PartItem(part_number=1, size=512, sha256=digest(b"part-1"), etag='"etag-1"'),
                PartItem(part_number=2, size=512, sha256=digest(b"part-2"), etag='"etag-2"'),
            ),
            total_size=1024,
            sha256=digest(b"big"),
            mime="application/octet-stream",
        )
        s3.complete_remote_multipart_upload(session.object_key, session.upload_id, manifest)
        self.assertEqual(len(fake_minio.requests), 2)
        completion = fake_minio.requests[1]
        self.assertIn(f"uploadId={urllib.parse.quote(session.upload_id)}", completion["path"])
        self.assertIn(b"<PartNumber>1</PartNumber>", completion["body"])
        self.assertIn(b'<ETag>"etag-1"</ETag>', completion["body"])
        self.assertIn(b"<PartNumber>2</PartNumber>", completion["body"])

    def test_ossv4_presign_matches_aliyun_v4_reference_and_enforces_https(self):
        secret = "ALIYUN_OSS_SECRET_KEY_NEVER_IN_URL"
        store = OSSV4ObjectStore(
            endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            bucket="crewloom-team-files",
            access_key_id="LTAI5tTestAccessKeyId",
            access_key_secret=secret,
            region="cn-hangzhou",
            security_token="STS.test-token",
        )
        fixed_dt = datetime.datetime(2027, 1, 1, 12, 30, 0, tzinfo=datetime.UTC)
        url, _expires_at = store.presign_url(
            "GET",
            "team-alpha/room-1/report.md",
            expires_in_ms=180_000,
            now_dt=fixed_dt,
        )
        self.assertNotIn(secret, url)
        self.assertNotIn(secret, repr(store))
        parsed = urllib.parse.urlsplit(url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "crewloom-team-files.oss-cn-hangzhou.aliyuncs.com")
        self.assertEqual(parsed.path, "/team-alpha/room-1/report.md")
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["x-oss-signature-version"], ["OSS4-HMAC-SHA256"])
        self.assertEqual(qs["x-oss-credential"], ["LTAI5tTestAccessKeyId/20270101/cn-hangzhou/oss/aliyun_v4_request"])
        self.assertEqual(qs["x-oss-date"], ["20270101T123000Z"])
        self.assertEqual(qs["x-oss-expires"], ["180"])
        self.assertEqual(qs["x-oss-additional-headers"], ["host"])
        self.assertEqual(qs["x-oss-security-token"], ["STS.test-token"])

        canonical_qs = "&".join(
            f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v[0], safe='-_.~')}"
            for k, v in sorted(qs.items())
            if k != "x-oss-signature"
        )
        canonical_request = (
            f"GET\n/crewloom-team-files/team-alpha/room-1/report.md\n{canonical_qs}\n"
            "host:crewloom-team-files.oss-cn-hangzhou.aliyuncs.com\n\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = "\n".join(
            [
                "OSS4-HMAC-SHA256",
                "20270101T123000Z",
                "20270101/cn-hangzhou/oss/aliyun_v4_request",
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        k_date = hmac.new(("aliyun_v4" + secret).encode(), b"20270101", hashlib.sha256).digest()
        k_region = hmac.new(k_date, b"cn-hangzhou", hashlib.sha256).digest()
        k_product = hmac.new(k_region, b"oss", hashlib.sha256).digest()
        k_signing = hmac.new(k_product, b"aliyun_v4_request", hashlib.sha256).digest()
        expected_sig = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(qs["x-oss-signature"], [expected_sig])

        with self.assertRaises(Problem):
            OSSV4ObjectStore(
                endpoint="http://oss-cn-hangzhou.aliyuncs.com",
                bucket="crewloom-team-files",
                access_key_id="id",
                access_key_secret="secret",
                region="cn-hangzhou",
            )

    def test_redis_job_queue_over_resp_tcp_with_postgres_mirror(self):
        pg_queue = PostgresJobQueue(connect_fn=self.connect_fn)
        PostgresTeamBackend(CloudConfig(), connect_fn=self.connect_fn).ensure_schema()
        PostgresTeamBackend(CloudConfig(), connect_fn=self.connect_fn).seed_member("team-alpha", "member-1", rooms=["r1"])

        resp_client = RespRedisClient.from_url(self.redis_server.url)
        self.addCleanup(resp_client.close)
        self.assertTrue(resp_client.ping())

        redis_queue = RedisJobQueue(client=resp_client, durable_mirror=pg_queue)
        self.assertIsInstance(redis_queue, JobQueue)
        self.assertIsInstance(pg_queue, JobQueue)

        spec = JobSpec(
            team_id="team-alpha",
            kind="runtime_qa",
            payload={"question": "当前结论是什么？"},
            idempotency_key="redis_idem_001",
            actor_id="member-1",
            permission_version=1,
            max_attempts=2,
            lease_ms=500,
        )
        first = redis_queue.enqueue(spec)
        replay = redis_queue.enqueue(spec)
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.job_id, replay.job_id)

        with self.assertRaises(Problem) as ctx:
            redis_queue.enqueue(
                JobSpec(
                    team_id="team-alpha",
                    kind="runtime_qa",
                    payload={"question": "篡改后的问题"},
                    idempotency_key="redis_idem_001",
                    actor_id="member-1",
                )
            )
        self.assertEqual(ctx.exception.code, 409)

        t0 = now()
        c1 = redis_queue.claim("worker-a", now_ms=t0)
        self.assertIsNotNone(c1)
        self.assertEqual(c1.attempts, 1)
        self.assertIsNone(redis_queue.claim("worker-b", now_ms=t0 + 100))

        # Expire lease -> worker-b takes over atomically via EVAL.
        c2 = redis_queue.claim("worker-b", now_ms=t0 + 600)
        self.assertIsNotNone(c2)
        self.assertEqual(c2.attempts, 2)
        # Stale worker-a complete and fail are BOTH rejected with 409.
        with self.assertRaises(Problem) as ctx:
            redis_queue.complete(c1.job_id, c1.lease_token, {"stale": True})
        self.assertEqual(ctx.exception.code, 409)
        with self.assertRaises(Problem) as ctx:
            redis_queue.fail(c1.job_id, c1.lease_token, "stale fail", retryable=True, now_ms=t0 + 650)
        self.assertEqual(ctx.exception.code, 409)

        dead = redis_queue.fail(c2.job_id, c2.lease_token, "provider timeout", retryable=True, now_ms=t0 + 700)
        self.assertEqual(dead.state, "dead_letter")
        mirrored = pg_queue.get(dead.job_id)
        self.assertIsNotNone(mirrored)
        self.assertEqual(mirrored.state, "dead_letter")

        queued = redis_queue.enqueue(
            JobSpec(
                team_id="team-alpha",
                kind="index_file",
                payload={"file_id": "file_9"},
                idempotency_key="redis_idem_002",
                actor_id="member-1",
                permission_version=1,
            )
        )
        cancelled = redis_queue.invalidate_permission("team-alpha", "member-1", min_permission_version=2)
        self.assertEqual(cancelled, 1)
        self.assertEqual(redis_queue.get(queued.job_id).state, "cancelled")
        self.assertEqual(pg_queue.get(queued.job_id).state, "cancelled")
        self.assertIn("-- crewloom:claim_v1", self.redis_server.eval_scripts)
        self.assertIn("-- crewloom:complete_v1", self.redis_server.eval_scripts)
        self.assertIn("-- crewloom:fail_v1", self.redis_server.eval_scripts)
        self.assertIn("-- crewloom:invalidate_v1", self.redis_server.eval_scripts)

    def test_redis_job_queue_concurrent_workers_single_lease_owner_and_stale_409(self):
        # Independent TCP clients simulate separate OS worker processes racing on the same Redis server.
        worker_count = 6
        clients = [RespRedisClient.from_url(self.redis_server.url) for _ in range(worker_count)]
        for cli in clients:
            self.addCleanup(cli.close)
        queues = [RedisJobQueue(client=cli, prefix="crewloom:race") for cli in clients]

        job = queues[0].enqueue(
            JobSpec(
                team_id="team-alpha",
                kind="runtime_qa",
                payload={"question": "并发争抢测试"},
                idempotency_key="race_job_001",
                max_attempts=3,
                lease_ms=500,
            )
        )

        # Phase 1: 6 workers simultaneously claim the queued job -> exactly 1 owner.
        t0 = now()
        barrier1 = threading.Barrier(worker_count)
        phase1_results: list[Any] = [None] * worker_count

        def race_claim(idx: int, barrier: threading.Barrier, ts: int, out: list[Any]) -> None:
            barrier.wait()
            out[idx] = queues[idx].claim(f"proc-worker-{idx}", now_ms=ts)

        threads = [
            threading.Thread(target=race_claim, args=(i, barrier1, t0, phase1_results)) for i in range(worker_count)
        ]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        winners1 = [item for item in phase1_results if item is not None]
        self.assertEqual(len(winners1), 1)
        first_owner = winners1[0]
        self.assertEqual(first_owner.job_id, job.job_id)
        self.assertEqual(first_owner.attempts, 1)

        # Phase 2: Lease expires -> 6 workers simultaneously try to take over -> still exactly 1 owner!
        barrier2 = threading.Barrier(worker_count)
        phase2_results: list[Any] = [None] * worker_count
        threads2 = [
            threading.Thread(target=race_claim, args=(i, barrier2, t0 + 1000, phase2_results))
            for i in range(worker_count)
        ]
        for th in threads2:
            th.start()
        for th in threads2:
            th.join()

        winners2 = [item for item in phase2_results if item is not None]
        self.assertEqual(len(winners2), 1)
        second_owner = winners2[0]
        self.assertEqual(second_owner.job_id, job.job_id)
        self.assertEqual(second_owner.attempts, 2)
        self.assertNotEqual(first_owner.lease_token, second_owner.lease_token)

        # Stale lease owner cannot complete or fail the job.
        with self.assertRaises(Problem) as ctx:
            queues[0].complete(job.job_id, first_owner.lease_token, {"from": "stale"})
        self.assertEqual(ctx.exception.code, 409)
        with self.assertRaises(Problem) as ctx:
            queues[0].fail(job.job_id, first_owner.lease_token, "stale err", retryable=True, now_ms=t0 + 1100)
        self.assertEqual(ctx.exception.code, 409)

        # Current lease owner completes cleanly; subsequent duplicate complete returns 409.
        done = queues[1].complete(job.job_id, second_owner.lease_token, {"from": "winner2"})
        self.assertEqual(done.state, "done")
        self.assertEqual(done.result, {"from": "winner2"})
        with self.assertRaises(Problem) as ctx:
            queues[1].complete(job.job_id, second_owner.lease_token, {"from": "duplicate"})
        self.assertEqual(ctx.exception.code, 409)

    def test_postgres_team_backend_persistence_contracts_and_cloud_api_integration(self):
        cfg = CloudConfig(
            host="127.0.0.1",
            port=0,
            database_url="postgresql://crewloom:pass@postgres:5432/crewloom",
            redis_url=self.redis_server.url,
            object_store_backend="minio",
            object_endpoint="http://minio:9000",
            object_bucket="crewloom-team-files",
            object_region="us-east-1",
            object_access_key_id="TEST_MINIO_KEY",
            object_access_key_secret="TEST_MINIO_SECRET_DO_NOT_LEAK",
            storage_dir=str(self.root / "storage"),
            worker_heartbeat=str(self.root / "worker.alive"),
        )
        resp_client = RespRedisClient.from_url(self.redis_server.url)
        self.addCleanup(resp_client.close)

        service = build_cloud_service(cfg, connect_fn=self.connect_fn, redis_client=resp_client)
        self.assertIsInstance(service, PostgresTeamBackend)
        self.assertIsInstance(service, TeamBackend)
        self.assertIsInstance(service.queue, RedisJobQueue)
        service.ensure_schema()

        service.seed_member("team-alpha", "alice", role="owner", rooms=["room-public", "room-private"])
        service.seed_member("team-alpha", "bob", role="member", rooms=["room-public"])

        bob_backend = PostgresTeamBackend(
            cfg,
            connect_fn=self.connect_fn,
            queue=service.queue,
            default_team_id="team-alpha",
            default_actor_id="bob",
        )
        receipt = bob_backend.append_event(
            TeamEvent(
                team_id="team-alpha",
                room_id="room-public",
                action="post",
                payload={"body": "第二阶段已接入 PostgreSQL 持久化与 Redis 队列。"},
                actor_id="bob",
            ),
            idempotency_key="pg_evt_0001",
        )
        replay = bob_backend.append_event(
            TeamEvent(
                team_id="team-alpha",
                room_id="room-public",
                action="post",
                payload={"body": "第二阶段已接入 PostgreSQL 持久化与 Redis 队列。"},
                actor_id="bob",
            ),
            idempotency_key="pg_evt_0001",
        )
        self.assertFalse(receipt.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(receipt.event_id, replay.event_id)

        service.append_event_for_actor(
            "team-alpha",
            "alice",
            "pg_priv_0001",
            {"room_id": "room-private", "body": "内部商务底价 95 万元"},
        )
        page = bob_backend.sync("rev:0", idempotency_key="sync_001")
        self.assertEqual(len(page.state["events"]), 1)
        self.assertNotIn("95 万元", dump(page.state))

        found = bob_backend.search(SearchQuery(team_id="team-alpha", actor_id="bob", text="PostgreSQL"))
        self.assertEqual(found.total, 1)
        self.assertEqual(found.posts[0]["id"], receipt.event_id)
        secret_search = bob_backend.search(SearchQuery(team_id="team-alpha", actor_id="bob", text="95"))
        self.assertEqual(secret_search.total, 0)

        blob = b"postgres-persisted-file-bytes"
        sha = digest(blob)
        upload = bob_backend.get_file_upload(
            UploadRequest(
                team_id="team-alpha",
                room_id="room-public",
                actor_id="bob",
                filename="architecture.md",
                size=len(blob),
                mime="text/markdown",
                expected_sha256=sha,
                part_size=len(blob),
            )
        )
        self.assertIn("X-Amz-Algorithm=AWS4-HMAC-SHA256", upload.upload_urls[1])
        self.assertNotIn("uploadId=", upload.upload_urls[1])
        self.assertNotIn("TEST_MINIO_SECRET_DO_NOT_LEAK", upload.upload_urls[1])

        completed = bob_backend.complete_file_upload(
            upload.upload_id,
            PartManifest(
                parts=(PartItem(part_number=1, size=len(blob), sha256=sha, etag="etag-1"),),
                total_size=len(blob),
                sha256=sha,
                mime="text/markdown",
            ),
        )
        self.assertEqual(completed.status, "completed")

        grant = bob_backend.issue_file_download(completed.file_id)
        self.assertIn("X-Amz-Signature=", grant.url)
        self.assertNotIn("TEST_MINIO_SECRET_DO_NOT_LEAK", grant.url)

        worker = CloudWorker(cfg, queue=service.queue)
        done_job = worker.run_once()
        self.assertIsNotNone(done_job)
        self.assertEqual(done_job.state, "done")
        self.assertEqual(service.pg_job_store.get(done_job.job_id).state, "done")

        rt = bob_backend.request_runtime(
            RuntimeRequest(
                team_id="team-alpha",
                room_id="room-public",
                topic_id="t1",
                actor_id="bob",
                question="第二阶段接入了什么队列？",
                idempotency_key="pg_rt_0001",
            )
        )
        self.assertFalse(rt.pending_approval)
        self.assertEqual(rt.citations, [receipt.event_id])
        audits = service.list_runtime_audit()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["request_id"], rt.request_id)
        self.assertNotIn("第二阶段接入了什么队列", dump(audits))

        server = CloudAPIServer(cfg, service)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        code, status = _http_json(base + "/v1/status")
        self.assertEqual(code, 200)
        self.assertEqual(status["active_storage"], "postgresql")
        self.assertEqual(status["adapters"]["queue"], "redis")
        self.assertEqual(status["adapters"]["object_signature_scheme"], "AWS4-HMAC-SHA256")
        self.assertFalse(status["desktop_ui_integrated"])
        self.assertNotIn("TEST_MINIO_SECRET_DO_NOT_LEAK", dump(status))

        service.revoke_member("team-alpha", "bob")
        code, _denied = _http_json(
            base + f"/v1/teams/team-alpha/files/{completed.file_id}/download",
            method="POST",
            headers={"X-Crewloom-Actor": "bob"},
            body={},
        )
        self.assertEqual(code, 403)

    def test_adapter_factory_selection_and_no_orca_runtime_dependencies(self):
        mem_cfg = CloudConfig(storage_dir=str(self.root / "mem"))
        self.assertIsInstance(build_cloud_service(mem_cfg), CloudTeamService)
        self.assertIsInstance(build_worker_queue(mem_cfg), InMemoryJobQueue)

        full_cfg = CloudConfig(
            database_url="postgresql://u:p@postgres:5432/db",
            redis_url=self.redis_server.url,
            use_memory_adapters=True,
            storage_dir=str(self.root / "mem2"),
        )
        self.assertIsInstance(build_cloud_service(full_cfg), CloudTeamService)
        self.assertIsInstance(build_worker_queue(full_cfg), InMemoryJobQueue)

        prod_cfg = CloudConfig(
            database_url="postgresql://u:p@postgres:5432/db",
            redis_url=self.redis_server.url,
            storage_dir=str(self.root / "prod"),
        )
        svc = build_cloud_service(prod_cfg, connect_fn=self.connect_fn)
        self.assertIsInstance(svc, PostgresTeamBackend)
        self.assertIsInstance(svc.queue, RedisJobQueue)
        wq = build_worker_queue(prod_cfg, connect_fn=self.connect_fn)
        self.assertIsInstance(wq, RedisJobQueue)

        pg_only_cfg = CloudConfig(database_url="postgresql://u:p@postgres:5432/db")
        self.assertIsInstance(build_worker_queue(pg_only_cfg, connect_fn=self.connect_fn), PostgresJobQueue)

        for rel in (
            "crewloom/cloud/object_store.py",
            "crewloom/cloud/postgres_backend.py",
            "crewloom/cloud/redis_queue.py",
            "crewloom/cloud/config.py",
            "crewloom/cloud/api.py",
            "crewloom/cloud/worker.py",
        ):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("ORCA_CLI_COMMAND", src)
            self.assertNotIn("orca computer", src)
            self.assertNotIn("orca_session_id", src)


if __name__ == "__main__":
    unittest.main()
