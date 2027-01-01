"""Contract regressions for TeamBackend, ObjectStore, JobQueue, and RuntimeProvider."""

import tempfile
import unittest
from pathlib import Path

from crewloom.base import Problem, digest, now, uid
from crewloom.contracts import (
    InMemoryJobQueue,
    JobQueue,
    JobSpec,
    LocalObjectStore,
    ObjectStore,
    PartManifest,
    RuntimeProvider,
    RuntimeRequest,
    SearchQuery,
    SignedURLObjectStore,
    TeamBackend,
    TeamEvent,
    UploadRequest,
)
from crewloom.desktop import Desktop
from crewloom.local_backend import LocalBrainRuntimeProvider, LocalTeamBackend

ROOT = Path(__file__).resolve().parents[1]


class ContractTest(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = Desktop(self.root / "desktop", start=False)
        self.addCleanup(self.app.close)
        self.owner, self.loc = self._account("contract-owner", "契约搭档", team="契约团队")
        invite = self.owner.dispatch("invite", {"team": self.loc["team"], "rooms": [self.loc["room"]]})
        self.member, _ = self._account("contract-member", "成员搭档", invite=invite["code"])
        self.store = LocalObjectStore(self.root / "objects", signing_secret="unit-test-signing-secret-1234567890")
        self.queue = InMemoryJobQueue()
        self.owner_backend = LocalTeamBackend(self.owner, object_store=self.store, job_queue=self.queue)
        self.member_backend = LocalTeamBackend(self.member, object_store=self.store, job_queue=self.queue)

    def _account(self, name, bot, **values):
        cookie, result = self.app.auth(
            "register", dict(name=name, login=name, bot=bot, password=uid(), offline=True, **values)
        )
        return self.app.session(cookie), result["location"]

    def test_protocol_conformance(self):
        self.assertIsInstance(self.owner_backend, TeamBackend)
        self.assertIsInstance(self.store, ObjectStore)
        self.assertIsInstance(self.queue, JobQueue)
        self.assertIsInstance(LocalBrainRuntimeProvider(self.owner), RuntimeProvider)

    def test_sync_cursor_and_idempotent_event_append(self):
        page1 = self.owner_backend.sync(None, idempotency_key="sync_" + uid())
        self.assertTrue(page1.next_cursor.startswith("rev:"))
        idem = "evt_" + uid()
        event = TeamEvent(
            team_id=self.loc["team"],
            room_id=self.loc["room"],
            topic_id=self.loc["topic"],
            action="post",
            payload={"room": self.loc["room"], "topic": self.loc["topic"], "body": "已确定周五下午验收"},
            actor_id=self.owner.me,
        )
        first = self.owner_backend.append_event(event, idempotency_key=idem)
        replay = self.owner_backend.append_event(event, idempotency_key=idem)
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.event_id, replay.event_id)
        self.assertEqual(first.revision, replay.revision)

        # Reusing the same idempotency key for a different payload must fail with 409.
        different = TeamEvent(
            team_id=self.loc["team"],
            room_id=self.loc["room"],
            topic_id=self.loc["topic"],
            action="post",
            payload={"room": self.loc["room"], "topic": self.loc["topic"], "body": "改成了另一个内容"},
            actor_id=self.owner.me,
        )
        with self.assertRaises(Problem) as ctx:
            self.owner_backend.append_event(different, idempotency_key=idem)
        self.assertEqual(ctx.exception.code, 409)

        # Cursor catches up cleanly; unchanged cursor returns compact revision page.
        page2 = self.owner_backend.sync(page1.next_cursor, idempotency_key="sync_" + uid())
        self.assertGreater(page2.revision, page1.revision)
        unchanged = self.owner_backend.sync(page2.next_cursor, idempotency_key="sync_" + uid())
        self.assertEqual(unchanged.revision, page2.revision)
        self.assertNotIn("posts", unchanged.state)

        # Search through TeamBackend returns the published message.
        found = self.member_backend.search(SearchQuery(team_id=self.loc["team"], actor_id=self.member.me, text="周五下午验收"))
        self.assertEqual(len(found.posts), 1)
        self.assertEqual(found.posts[0]["id"], first.event_id)

    def test_multipart_upload_retry_checksum_and_revocation_invalidation(self):
        part1_bad = b"corrupted-part-1"
        part1_good = b"hello-crewloom-part-1-"
        part2_good = b"part-2-payload"
        full_blob = part1_good + part2_good
        full_sha = digest(full_blob)

        req = UploadRequest(
            team_id=self.loc["team"],
            room_id=self.loc["room"],
            actor_id=self.owner.me,
            filename="验收报告.txt",
            size=len(full_blob),
            mime="text/plain",
            expected_sha256=full_sha,
            part_size=len(part1_good),
        )
        session = self.owner_backend.get_file_upload(req)
        self.assertEqual(sorted(session.upload_urls), [1, 2])
        self.assertNotIn("unit-test-signing-secret", str(session.upload_urls))

        # Upload bad part 1 first, then retry part 1 cleanly (resumable part retry).
        bad_item = self.owner_backend.put_file_part(session.upload_id, 1, part1_bad)
        p2 = self.owner_backend.put_file_part(session.upload_id, 2, part2_good)
        # Completing with mismatched hash/size must fail and NOT mark upload complete.
        with self.assertRaises(Problem):
            self.owner_backend.complete_file_upload(
                session.upload_id,
                PartManifest(parts=(bad_item, p2), total_size=len(full_blob), sha256=full_sha, mime="text/plain"),
            )

        # Overwrite part 1 with correct bytes, mismatch MIME once, then complete cleanly.
        p1 = self.owner_backend.put_file_part(session.upload_id, 1, part1_good)
        with self.assertRaises(Problem):
            self.owner_backend.complete_file_upload(
                session.upload_id,
                PartManifest(parts=(p1, p2), total_size=len(full_blob), sha256=full_sha, mime="application/pdf"),
            )
        record = self.owner_backend.complete_file_upload(
            session.upload_id,
            PartManifest(parts=(p1, p2), total_size=len(full_blob), sha256=full_sha, mime="text/plain"),
        )
        self.assertEqual(record.status, "completed")
        self.assertEqual(record.sha256, full_sha)
        self.assertEqual(self.store.read_object(self.loc["team"], record.object_key), full_blob)

        # Issue short-lived signed download grant; verify expiry and permission-version invalidation.
        grant = self.owner_backend.issue_file_download(record.file_id, expires_in_ms=60_000)
        self.assertTrue(self.owner_backend.verify_file_download(grant))
        self.assertFalse(self.owner_backend.verify_file_download(grant, now_ms=grant.expires_at + 1))

        # Removing the member from the team increments room permission version and invalidates prior grant.
        self.owner.hub("removeMember", {"team": self.loc["team"], "user": self.member.me})
        self.assertFalse(self.owner_backend.verify_file_download(grant))

    def test_signed_url_object_store_keeps_credentials_server_side(self):
        secret_key = "SUPER_SECRET_OSS_KEY_DO_NOT_LEAK"
        initiated = []

        def fake_oss_transport(method, url, headers, body, timeout):
            initiated.append((method, url, headers))
            return (
                200,
                b"<InitiateMultipartUploadResult><UploadId>oss-server-upl-001</UploadId></InitiateMultipartUploadResult>",
            )

        oss = SignedURLObjectStore(
            backend="oss",
            endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            bucket="crewloom-stage1-test",
            access_key_id="LTAI-FAKE-ACCESS-KEY",
            access_key_secret=secret_key,
            region="cn-hangzhou",
            request_fn=fake_oss_transport,
        )
        self.assertNotIn(secret_key, repr(oss))
        req = UploadRequest(
            team_id="team-alpha",
            room_id="room-1",
            actor_id="user-1",
            filename="notes.pdf",
            size=1024,
            mime="application/pdf",
            expected_sha256=digest(b"pdf-bytes"),
            part_size=512,
        )
        upload = oss.build_upload_session(req)
        self.assertEqual(len(initiated), 1)
        self.assertEqual(upload.upload_id, "oss-server-upl-001")
        self.assertEqual(len(upload.upload_urls), 2)
        self.assertNotIn(secret_key, str(upload.upload_urls))
        self.assertIn("x-oss-signature-version=OSS4-HMAC-SHA256", upload.upload_urls[1])
        self.assertIn("uploadId=oss-server-upl-001", upload.upload_urls[1])
        self.assertIn("partNumber=1", upload.upload_urls[1])

        grant = oss.build_download_grant(
            file_id="file_123",
            team_id="team-alpha",
            object_key=upload.object_key,
            sha256=req.expected_sha256,
            permission_version=2,
            actor_id="user-1",
        )
        self.assertNotIn(secret_key, grant.url)
        self.assertIn("https://crewloom-stage1-test.oss-cn-hangzhou.aliyuncs.com/", grant.url)
        self.assertIn("x-oss-signature=", grant.url)

        # External OSS must reject insecure HTTP endpoints.
        with self.assertRaises(Problem):
            SignedURLObjectStore(
                backend="oss",
                endpoint="http://oss-cn-hangzhou.aliyuncs.com",
                bucket="crewloom-stage1-test",
                access_key_id="id",
                access_key_secret="secret",
            )

    def test_job_queue_idempotency_lease_retry_dead_letter_and_revocation(self):
        spec = JobSpec(
            team_id="team-alpha",
            kind="runtime_qa",
            payload={"question": "当前结论是什么？"},
            idempotency_key="job_idem_001",
            actor_id="member-1",
            permission_version=1,
            max_attempts=2,
            lease_ms=500,
        )
        first = self.queue.enqueue(spec)
        replay = self.queue.enqueue(spec)
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.job_id, replay.job_id)

        t0 = now()
        claimed1 = self.queue.claim("worker-a", now_ms=t0)
        self.assertIsNotNone(claimed1)
        self.assertEqual(claimed1.attempts, 1)

        # Before lease expires, another worker cannot claim it.
        self.assertIsNone(self.queue.claim("worker-b", now_ms=t0 + 100))

        # After lease expires (simulating worker crash/timeout), worker-b takes over.
        claimed2 = self.queue.claim("worker-b", now_ms=t0 + 600)
        self.assertIsNotNone(claimed2)
        self.assertEqual(claimed2.attempts, 2)
        self.assertNotEqual(claimed1.lease_token, claimed2.lease_token)

        # Stale worker-a completion is rejected so no duplicate high-impact result is committed.
        with self.assertRaises(Problem) as ctx:
            self.queue.complete(claimed1.job_id, claimed1.lease_token, {"status": "stale"})
        self.assertEqual(ctx.exception.code, 409)

        # Failing on attempt 2 (max_attempts=2) routes job to dead_letter.
        dead = self.queue.fail(claimed2.job_id, claimed2.lease_token, "provider timeout", retryable=True, now_ms=t0 + 700)
        self.assertEqual(dead.state, "dead_letter")

        # Queued job for a revoked member is cancelled when permission version advances.
        queued = self.queue.enqueue(
            JobSpec(
                team_id="team-alpha",
                kind="index_file",
                payload={"file_id": "f1"},
                idempotency_key="job_idem_002",
                actor_id="member-revoked",
                permission_version=1,
            )
        )
        cancelled_count = self.queue.invalidate_permission("team-alpha", "member-revoked", min_permission_version=2)
        self.assertEqual(cancelled_count, 1)
        self.assertEqual(self.queue.get(queued.job_id).state, "cancelled")

    def test_local_backend_runtime_readonly_and_approval_gate(self):
        post_id = self.owner.hub(
            "post",
            {
                "room": self.loc["room"],
                "topic": self.loc["topic"],
                "body": "最终决定：第一阶段云端方案使用单服务器 Docker Compose。",
            },
        )["post"]
        qa = self.owner_backend.request_runtime(
            RuntimeRequest(
                team_id=self.loc["team"],
                room_id=self.loc["room"],
                topic_id=self.loc["topic"],
                actor_id=self.owner.me,
                question="第一阶段云端方案决定用什么？",
                idempotency_key="rt_qa_" + uid(),
            )
        )
        self.assertFalse(qa.pending_approval)
        self.assertEqual(qa.citations, [post_id])
        self.assertIn("Docker Compose", qa.answer)

        # Write/mutation request must stop at owner approval gate without mutating Hub.
        before_count = len(self.owner.state()["posts"])
        action_key = "rt_act_" + uid()
        gated = self.owner_backend.request_runtime(
            RuntimeRequest(
                team_id=self.loc["team"],
                room_id=self.loc["room"],
                topic_id=self.loc["topic"],
                actor_id=self.owner.me,
                question="帮我修改生产配置并直接部署到服务器",
                idempotency_key=action_key,
            )
        )
        self.assertTrue(gated.pending_approval)
        self.assertEqual(gated.status, "pending_approval")
        self.assertEqual(len(self.owner.state()["posts"]), before_count)

        # Replaying same runtime idempotency key returns identical receipt.
        replayed = self.owner_backend.request_runtime(
            RuntimeRequest(
                team_id=self.loc["team"],
                room_id=self.loc["room"],
                topic_id=self.loc["topic"],
                actor_id=self.owner.me,
                question="帮我修改生产配置并直接部署到服务器",
                idempotency_key=action_key,
            )
        )
        self.assertTrue(replayed.replayed)
        self.assertEqual(replayed.request_id, gated.request_id)


if __name__ == "__main__":
    unittest.main()
