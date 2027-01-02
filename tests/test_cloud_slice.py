"""Tests for Stage 1 single-server Cloud API placeholder, Worker, and Compose invariants."""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from crewloom.base import Problem, digest, dump, now
from crewloom.cloud.api import CloudAPIServer, CloudTeamService
from crewloom.cloud.config import CloudConfig
from crewloom.cloud.worker import CloudWorker
from crewloom.contracts import InMemoryJobQueue, JobSpec

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_DIR = ROOT / "deploy" / "compose"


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


class CloudSliceTest(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.secret_key = "TEST_ONLY_OSS_SECRET_NEVER_LEAK"
        self.config = CloudConfig(
            host="127.0.0.1",
            port=0,
            object_store_backend="minio",
            object_endpoint="http://minio:9000",
            object_bucket="crewloom-team-files",
            object_region="us-east-1",
            object_access_key_id="TEST_MINIO_USER",
            object_access_key_secret=self.secret_key,
            signing_secret="TEST_SIGNING_SECRET_0123456789ABCDEF",
            storage_dir=str(self.root / "storage"),
            worker_heartbeat=str(self.root / "worker.alive"),
        )
        self.service = CloudTeamService(self.config)
        self.service.seed_member("team-alpha", "alice", role="owner", rooms=["room-public", "room-private"])
        self.service.seed_member("team-alpha", "bob", role="member", rooms=["room-public"])
        self.server = CloudAPIServer(self.config, self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_health_ready_and_status_do_not_expose_secrets(self):
        code, health = _http_json(self.base + "/healthz")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])

        code, ready = _http_json(self.base + "/readyz")
        self.assertEqual(code, 200)
        self.assertTrue(ready["ready"])

        code, status = _http_json(self.base + "/v1/status")
        self.assertEqual(code, 200)
        self.assertFalse(status["desktop_ui_integrated"])
        self.assertEqual(status["object_store"]["backend"], "minio")
        self.assertNotIn(self.secret_key, dump(status))
        self.assertNotIn("TEST_MINIO_USER", dump(status))

    def test_tenant_isolation_idempotent_events_signed_files_and_runtime_api(self):
        # Alice posts to public and private rooms.
        code, pub = _http_json(
            self.base + "/v1/teams/team-alpha/events",
            method="POST",
            headers={"X-Crewloom-Actor": "alice", "X-Idempotency-Key": "evt_pub_0001"},
            body={"room_id": "room-public", "body": "公开结论：单服务器采用 Docker Compose。"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(pub["replayed"])

        # Replay with same idempotency key does not duplicate.
        code, pub_replay = _http_json(
            self.base + "/v1/teams/team-alpha/events",
            method="POST",
            headers={"X-Crewloom-Actor": "alice", "X-Idempotency-Key": "evt_pub_0001"},
            body={"room_id": "room-public", "body": "公开结论：单服务器采用 Docker Compose。"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(pub_replay["replayed"])
        self.assertEqual(pub_replay["event_id"], pub["event_id"])

        code, _priv = _http_json(
            self.base + "/v1/teams/team-alpha/events",
            method="POST",
            headers={"X-Crewloom-Actor": "alice", "X-Idempotency-Key": "evt_priv_0001"},
            body={"room_id": "room-private", "body": "机密报价：客户底价 88 万。"},
        )
        self.assertEqual(code, 200)

        # Bob only receives room-public events on sync, never room-private.
        code, sync_bob = _http_json(
            self.base + "/v1/teams/team-alpha/sync?cursor=rev:0",
            headers={"X-Crewloom-Actor": "bob"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(sync_bob["events"]), 1)
        self.assertNotIn("88 万", dump(sync_bob))

        # Bob cannot query room-private via Runtime.
        code, denied = _http_json(
            self.base + "/v1/teams/team-alpha/runtime/query",
            method="POST",
            headers={"X-Crewloom-Actor": "bob", "X-Idempotency-Key": "rt_deny_0001"},
            body={"room_id": "room-private", "question": "客户底价是多少？"},
        )
        self.assertEqual(code, 403)
        self.assertIn("error", denied)

        # Bob can query room-public with citation; write intent is gated to pending_approval.
        code, qa = _http_json(
            self.base + "/v1/teams/team-alpha/runtime/query",
            method="POST",
            headers={"X-Crewloom-Actor": "bob", "X-Idempotency-Key": "rt_pub_0001"},
            body={"room_id": "room-public", "question": "单服务器采用什么方案？"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(qa["citations"], [pub["event_id"]])
        self.assertFalse(qa["pending_approval"])

        code, gated = _http_json(
            self.base + "/v1/teams/team-alpha/runtime/query",
            method="POST",
            headers={"X-Crewloom-Actor": "bob", "X-Idempotency-Key": "rt_act_0001"},
            body={"room_id": "room-public", "question": "帮我删除所有历史消息"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(gated["pending_approval"])

        # Signed upload session -> checksum mismatch rejected -> valid complete -> short-lived download URL.
        payload = b"stage1-multipart-file-content"
        sha = digest(payload)
        code, upload = _http_json(
            self.base + "/v1/teams/team-alpha/files/upload-session",
            method="POST",
            headers={"X-Crewloom-Actor": "bob"},
            body={"room_id": "room-public", "filename": "spec.md", "size": len(payload), "mime": "text/markdown", "sha256": sha},
        )
        self.assertEqual(code, 200)
        self.assertNotIn(self.secret_key, dump(upload))

        # Mismatched sha256 fails and does not complete.
        code, _bad = _http_json(
            self.base + f"/v1/teams/team-alpha/files/{upload['upload_id']}/complete",
            method="POST",
            headers={"X-Crewloom-Actor": "bob"},
            body={
                "total_size": len(payload),
                "sha256": digest(b"tampered"),
                "mime": "text/markdown",
                "parts": [{"part_number": 1, "size": len(payload), "sha256": sha}],
            },
        )
        self.assertEqual(code, 409)

        code, completed = _http_json(
            self.base + f"/v1/teams/team-alpha/files/{upload['upload_id']}/complete",
            method="POST",
            headers={"X-Crewloom-Actor": "bob"},
            body={
                "total_size": len(payload),
                "sha256": sha,
                "mime": "text/markdown",
                "parts": [{"part_number": 1, "size": len(payload), "sha256": sha}],
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(completed["status"], "completed")

        code, grant = _http_json(
            self.base + f"/v1/teams/team-alpha/files/{completed['file_id']}/download",
            method="POST",
            headers={"X-Crewloom-Actor": "bob"},
            body={},
        )
        self.assertEqual(code, 200)
        self.assertNotIn(self.secret_key, grant["url"])

        # Revoking Bob immediately denies further downloads and cancels queued jobs for Bob.
        self.service.revoke_member("team-alpha", "bob")
        code, _revoked = _http_json(
            self.base + f"/v1/teams/team-alpha/files/{completed['file_id']}/download",
            method="POST",
            headers={"X-Crewloom-Actor": "bob"},
            body={},
        )
        self.assertEqual(code, 403)
        self.assertEqual(self.service.queue.stats("team-alpha")["cancelled"], 1)

    def test_worker_retry_dead_letter_heartbeat_and_oss_preflight(self):
        queue = InMemoryJobQueue()
        attempts = {"count": 0}

        def flaky_handler(job):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise Problem("transient provider timeout", 503)
            return {"ok": True, "attempt": attempts["count"]}

        worker = CloudWorker(self.config, queue=queue, handlers={"flaky": flaky_handler})
        queue.enqueue(
            JobSpec(team_id="team-alpha", kind="flaky", payload={}, idempotency_key="w_job_1", max_attempts=2)
        )
        first = worker.run_once(now_ms=now())
        self.assertEqual(first.state, "queued")
        second = worker.run_once(now_ms=now())
        self.assertEqual(second.state, "done")
        self.assertEqual(second.result["attempt"], 2)
        self.assertTrue(CloudWorker.is_healthy(self.config.worker_heartbeat))

        # OSS preflight validation passes for HTTPS and rejects HTTP.
        oss_cfg = CloudConfig.from_env(
            {
                "OBJECT_STORE_BACKEND": "oss",
                "OSS_ENDPOINT": "https://oss-cn-hangzhou.aliyuncs.com",
                "OSS_BUCKET": "crewloom-test-bucket",
                "OSS_REGION": "cn-hangzhou",
                "OSS_ACCESS_KEY_ID": "fake-id",
                "OSS_ACCESS_KEY_SECRET": "fake-secret",
            }
        )
        summary = oss_cfg.validate_oss_profile()
        self.assertTrue(summary["ok"])
        self.assertNotIn("fake-secret", dump(summary))

        bad_oss = CloudConfig.from_env(
            {
                "OBJECT_STORE_BACKEND": "oss",
                "OSS_ENDPOINT": "http://oss-cn-hangzhou.aliyuncs.com",
                "OSS_BUCKET": "crewloom-test-bucket",
                "OSS_REGION": "cn-hangzhou",
                "OSS_ACCESS_KEY_ID": "fake-id",
                "OSS_ACCESS_KEY_SECRET": "fake-secret",
            }
        )
        with self.assertRaises(Problem):
            bad_oss.validate_oss_profile()

        # Worker CLI --healthcheck exits 0 for fresh heartbeat.
        proc = subprocess.run(
            [sys.executable, "-m", "crewloom.cloud.worker", "--healthcheck"],
            env={"CREWLOOM_WORKER_HEARTBEAT": self.config.worker_heartbeat},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)

    def test_local_fallback_download_url_uses_keyed_hmac_not_plain_sha256(self):
        import hashlib
        import urllib.parse

        cfg_a = CloudConfig(
            storage_dir=str(self.root / "local-a"),
            object_store_backend="local",
            signing_secret="SECRET-A-0123456789",
        )
        cfg_b = CloudConfig(
            storage_dir=str(self.root / "local-b"),
            object_store_backend="local",
            signing_secret="SECRET-B-9876543210",
        )
        svc = CloudTeamService(cfg_a)
        svc.seed_member("team-loc", "alice", role="owner", rooms=["room-1"])
        payload = b"local-signed-download-test"
        sha = digest(payload)
        up = svc.create_upload_session(
            "team-loc",
            "alice",
            {"room_id": "room-1", "filename": "a.txt", "size": len(payload), "mime": "text/plain", "sha256": sha},
        )
        rec = svc.complete_upload(
            "team-loc",
            "alice",
            up["upload_id"],
            {
                "total_size": len(payload),
                "sha256": sha,
                "mime": "text/plain",
                "parts": [{"part_number": 1, "size": len(payload), "sha256": sha}],
            },
        )
        grant = svc.issue_download("team-loc", "alice", rec["file_id"])
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(grant["url"]).query)
        sig = qs["sig"][0]
        unkeyed = hashlib.sha256(
            f"team-loc:{rec['file_id']}:alice:{grant['permission_version']}:{grant['expires_at']}".encode()
        ).hexdigest()
        self.assertNotEqual(sig, unkeyed)
        other_svc = CloudTeamService(cfg_b)
        other_sig = other_svc.local_store.sign_download_token(
            "team-loc", rec["file_id"], "alice", grant["permission_version"], grant["expires_at"]
        )
        self.assertNotEqual(sig, other_sig)

    def test_compose_files_enforce_single_proxy_exposure_profiles_and_no_orca_runtime_dep(self):
        compose_text = (COMPOSE_DIR / "docker-compose.yml").read_text(encoding="utf-8")
        env_example = (COMPOSE_DIR / ".env.example").read_text(encoding="utf-8")

        # Only reverse-proxy may declare a host ports: block.
        self.assertEqual(compose_text.count("\n    ports:\n"), 1)
        self.assertIn('profiles: ["minio"]', compose_text)
        self.assertIn('profiles: ["oss"]', compose_text)
        self.assertIn("internal: true", compose_text)
        for volume in ("postgres_data:", "redis_data:", "minio_data:", "api_data:", "worker_data:"):
            self.assertIn(volume, compose_text)
        self.assertIn("CHANGE_ME_", env_example)

        # Ensure new runtime/contract/cloud modules have zero dependency on Orca CLI/session.
        for rel in (
            "crewloom/contracts.py",
            "crewloom/local_backend.py",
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
