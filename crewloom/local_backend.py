"""Local host adapters implementing TeamBackend and RuntimeProvider over Hub & Brain.

Existing desktop host behavior and UI entrypoints stay untouched; these adapters wrap
the current Session, Hub, Brain, and Execution components behind the shared contracts.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

from .base import Problem, digest, dump, require, uid
from .brain import Brain, context
from .chat import is_question
from .contracts import (
    DEFAULT_SIGNED_TTL_MS,
    DownloadGrant,
    EventReceipt,
    FileRecord,
    InMemoryJobQueue,
    LocalObjectStore,
    PartItem,
    PartManifest,
    RuntimeAnswer,
    RuntimeContext,
    RuntimeProvider,
    RuntimeReceipt,
    RuntimeRequest,
    SearchPage,
    SearchQuery,
    SyncPage,
    TeamEvent,
    UploadRequest,
    UploadSession,
)
from .runners import Execution

CURSOR_RE = re.compile(r"^rev:(\d+)$")


def parse_cursor(cursor: str | None) -> int | None:
    if cursor is None or cursor == "":
        return None
    match = CURSOR_RE.fullmatch(cursor)
    require(match is not None, "同步游标格式无效。", 400)
    return int(match.group(1))


def format_cursor(revision: int) -> str:
    return f"rev:{revision}"


class LocalBrainRuntimeProvider:
    """RuntimeProvider wrapping Crewloom's local Brain + Execution stack."""

    def __init__(self, session: Any, execution: Execution | None = None, *, label: str = "") -> None:
        self.session = session
        self.execution = execution
        self.label = label

    def info(self) -> dict[str, Any]:
        settings = self.session.settings()
        provider = settings.get("provider", "offline")
        return {
            "layer": "local_runtime" if provider == "offline" else "model_provider",
            "provider": provider,
            "model": settings.get("model", ""),
            "label": self.label or f"crewloom-local:{provider}",
        }

    def answer(
        self,
        ctx: RuntimeContext,
        *,
        state: dict[str, Any] | None = None,
        prepared: tuple[dict[str, Any], list[str]] | None = None,
    ) -> RuntimeAnswer:
        started = time.perf_counter()
        settings = self.session.settings()
        provider = settings.get("provider", "offline")
        prompt_hash = digest(
            dump(
                {
                    "team_id": ctx.team_id,
                    "room_id": ctx.room_id,
                    "topic_id": ctx.topic_id,
                    "question": ctx.question,
                    "messages": ctx.messages,
                    "permission_version": ctx.permission_version,
                    "read_only": ctx.read_only,
                }
            )
        )
        if ctx.read_only and not is_question(ctx.question):
            return RuntimeAnswer(
                provider_layer="local_runtime",
                provider_name=self.label or f"crewloom-local:{provider}",
                answer="该请求涉及修改或外部动作，需由责任人确认后执行。",
                citations=[],
                basis="主人确认门槛",
                pending_approval=True,
                abstained=False,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                prompt_hash=prompt_hash,
            )

        snapshot = state if state is not None else self.session.state()
        synthetic_post = {
            "id": "runtime_probe_" + uid(),
            "room": ctx.room_id,
            "topic": ctx.topic_id,
            "body": ctx.question,
            "reply": ctx.metadata.get("reply_post_id", ""),
        }
        brain = Brain(self.session, self.execution)
        raw = brain.answer(snapshot, synthetic_post, authorized=ctx.authorized_text, prepared=prepared)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if raw.get("pending"):
            return RuntimeAnswer(
                provider_layer="local_runtime" if provider == "offline" else "model_provider",
                provider_name=self.label or f"crewloom-local:{provider}",
                answer="需要主人确认后处理。",
                citations=[],
                basis="主人确认门槛",
                pending_approval=True,
                abstained=False,
                usage=dict(brain.run.usage),
                latency_ms=elapsed_ms,
                prompt_hash=prompt_hash,
            )
        citations = list(raw.get("refs", []))
        body = str(raw.get("body", ""))
        abstained = (not citations and not ctx.authorized_text) or (
            "没有找到" in body and "依据" in body
        )
        return RuntimeAnswer(
            provider_layer="local_runtime" if provider == "offline" else "model_provider",
            provider_name=self.label or f"crewloom-local:{provider}",
            answer=body,
            citations=citations,
            basis=str(raw.get("basis", "")),
            pending_approval=False,
            abstained=abstained,
            usage=dict(brain.run.usage),
            latency_ms=elapsed_ms,
            prompt_hash=prompt_hash,
        )


class LocalTeamBackend:
    """TeamBackend adapter wrapping a local Crewloom Session, Hub, and LocalObjectStore."""

    def __init__(
        self,
        session: Any,
        *,
        object_store: LocalObjectStore | None = None,
        job_queue: InMemoryJobQueue | None = None,
        runtime_provider: RuntimeProvider | None = None,
    ) -> None:
        self.session = session
        default_dir = Path(session.app.home) / "team-files"
        self.object_store = object_store or LocalObjectStore(default_dir)
        self.job_queue = job_queue or InMemoryJobQueue()
        self.runtime_provider = runtime_provider or LocalBrainRuntimeProvider(session)
        self._lock = threading.RLock()
        self._event_receipts: dict[tuple[str, str], tuple[str, EventReceipt]] = {}
        self._runtime_receipts: dict[tuple[str, str], tuple[str, RuntimeReceipt]] = {}
        self._upload_rooms: dict[str, tuple[str, str, str]] = {}
        self._files: dict[str, FileRecord] = {}
        self._permission_versions: dict[tuple[str, str], int] = {}

    def permission_version(self, team_id: str, room_id: str, *, state: dict[str, Any] | None = None) -> int:
        snapshot = state if state is not None else self.session.state()
        room = next((r for r in snapshot["rooms"] if r["id"] == room_id and r["team"] == team_id), None)
        require(room is not None, "当前账号不在该项目群或团队。", 403)
        fingerprint = digest(dump({"members": sorted(room["members"]), "since": room.get("since", {})}))
        key = (team_id, room_id)
        with self._lock:
            prev_ver = self._permission_versions.get(key, 0)
            prev_fp = self._permission_versions.get((team_id, room_id + ":fp"))
            if prev_fp != fingerprint:
                prev_ver += 1
                self._permission_versions[key] = prev_ver
                self._permission_versions[(team_id, room_id + ":fp")] = fingerprint
            return prev_ver

    def _assert_team_member(self, state: dict[str, Any], team_id: str) -> None:
        require(any(t["id"] == team_id for t in state.get("teams", [])), "当前账号不在该团队。", 403)

    def sync(self, cursor: str | None, *, idempotency_key: str) -> SyncPage:
        require(bool(idempotency_key and idempotency_key.strip()), "缺少同步幂等键。", 400)
        since_rev = parse_cursor(cursor)
        payload = {"revision": since_rev} if since_rev is not None else {}
        state = self.session.hub("sync", payload)
        revision = int(state["revision"])
        cur = format_cursor(revision)
        return SyncPage(
            revision=revision,
            cursor=cursor or cur,
            next_cursor=cur,
            state=state,
            has_more=False,
            permission_version=1,
        )

    def append_event(self, event: TeamEvent, *, idempotency_key: str) -> EventReceipt:
        require(bool(idempotency_key and len(idempotency_key) >= 12), "幂等键至少 12 位。", 400)
        state = self.session.state()
        self._assert_team_member(state, event.team_id)
        if event.room_id:
            require(
                any(r["id"] == event.room_id and r["team"] == event.team_id for r in state["rooms"]),
                "目标项目群不属于当前团队或无权访问。",
                403,
            )
        fp = digest(dump({"team": event.team_id, "action": event.action, "payload": event.payload}))
        cache_key = (self.session.me, idempotency_key)
        with self._lock:
            cached = self._event_receipts.get(cache_key)
            if cached:
                prior_fp, prior_receipt = cached
                require(prior_fp == fp, "请勿复用同一幂等键提交不同事件。", 409)
                return EventReceipt(
                    idempotency_key=prior_receipt.idempotency_key,
                    revision=prior_receipt.revision,
                    event_id=prior_receipt.event_id,
                    payload=dict(prior_receipt.payload),
                    replayed=True,
                )
        result = self.session.hub(event.action, {**event.payload, "request": idempotency_key})
        latest = self.session.hub("sync", {})
        event_id = str(result.get("post") or result.get("id") or result.get("meeting") or uid())
        receipt = EventReceipt(
            idempotency_key=idempotency_key,
            revision=int(latest["revision"]),
            event_id=event_id,
            payload=dict(result),
            replayed=False,
        )
        with self._lock:
            self._event_receipts[cache_key] = (fp, receipt)
        return receipt

    def get_file_upload(self, request: UploadRequest) -> UploadSession:
        self.permission_version(request.team_id, request.room_id)
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", request.filename).strip("._") or "attachment"
        object_key = f"{request.team_id}/{request.room_id}/{uid()}_{safe_name}"
        session = self.object_store.create_multipart_upload(
            request.team_id,
            object_key,
            mime=request.mime,
            size=request.size,
            expected_sha256=request.expected_sha256,
            part_size=request.part_size,
        )
        with self._lock:
            self._upload_rooms[session.upload_id] = (request.team_id, request.room_id, request.filename)
        return session

    def put_file_part(self, upload_id: str, part_number: int, data: bytes) -> PartItem:
        return self.object_store.put_part(upload_id, part_number, data)

    def complete_file_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord:
        with self._lock:
            meta = self._upload_rooms.get(upload_id)
        require(meta is not None, "上传会话不存在。", 404)
        team_id, room_id, filename = meta
        self.permission_version(team_id, room_id)
        record = self.object_store.complete_multipart_upload(upload_id, manifest)
        completed = FileRecord(
            file_id=record.file_id,
            team_id=team_id,
            room_id=room_id,
            object_key=record.object_key,
            filename=filename,
            size=record.size,
            mime=record.mime,
            sha256=record.sha256,
            version=1,
            status="completed",
        )
        with self._lock:
            self._files[completed.file_id] = completed
        return completed

    def issue_file_download(self, file_id: str, *, expires_in_ms: int = DEFAULT_SIGNED_TTL_MS) -> DownloadGrant:
        with self._lock:
            record = self._files.get(file_id)
        require(record is not None, "文件记录不存在。", 404)
        pv = self.permission_version(record.team_id, record.room_id)
        return self.object_store.issue_download_url(
            record.team_id,
            record.object_key,
            file_id=record.file_id,
            permission_version=pv,
            actor_id=self.session.me,
            expires_in_ms=expires_in_ms,
        )

    def verify_file_download(self, grant: DownloadGrant, *, now_ms: int | None = None) -> bool:
        with self._lock:
            record = self._files.get(grant.file_id)
        if not record or record.team_id != grant.team_id:
            return False
        try:
            current_pv = self.permission_version(record.team_id, record.room_id)
        except Problem:
            return False
        return self.object_store.verify_download_grant(
            grant,
            current_permission_version=current_pv,
            now_ms=now_ms,
        )

    def search(self, query: SearchQuery) -> SearchPage:
        state = self.session.state()
        self._assert_team_member(state, query.team_id)
        params: dict[str, Any] = {"query": query.text}
        if query.room_id:
            params["room"] = query.room_id
            pv = self.permission_version(query.team_id, query.room_id, state=state)
        else:
            params["team"] = query.team_id
            pv = 1
        found = self.session.hub("search", params)
        posts = found.get("posts", [])[: query.limit]
        moments = found.get("moments", [])[: query.limit]
        return SearchPage(
            posts=posts,
            moments=moments,
            total=len(posts) + len(moments),
            permission_version=pv,
        )

    def request_runtime(self, request: RuntimeRequest) -> RuntimeReceipt:
        require(bool(request.idempotency_key and len(request.idempotency_key) >= 12), "Runtime 幂等键无效。", 400)
        state = self.session.state()
        pv = self.permission_version(request.team_id, request.room_id, state=state)
        fp = digest(
            dump(
                {
                    "team": request.team_id,
                    "room": request.room_id,
                    "topic": request.topic_id,
                    "question": request.question,
                    "read_only": request.read_only,
                    "reply_post_id": request.reply_post_id,
                }
            )
        )
        cache_key = (self.session.me, request.idempotency_key)
        with self._lock:
            cached = self._runtime_receipts.get(cache_key)
            if cached:
                prior_fp, prior_receipt = cached
                require(prior_fp == fp, "请勿复用同一幂等键发送不同的 Runtime 请求。", 409)
                return RuntimeReceipt(**{**prior_receipt.__dict__, "replayed": True})

        value, index = context(
            state,
            request.room_id,
            request.topic_id,
            shared=False,
            source=request.reply_post_id,
            query=request.question,
        )
        ctx = RuntimeContext(
            team_id=request.team_id,
            room_id=request.room_id,
            topic_id=request.topic_id,
            actor_id=request.actor_id or self.session.me,
            question=request.question,
            messages=list(value["messages"]),
            permission_version=pv,
            read_only=request.read_only,
            metadata={"reply_post_id": request.reply_post_id},
        )
        if isinstance(self.runtime_provider, LocalBrainRuntimeProvider):
            result = self.runtime_provider.answer(ctx, state=state, prepared=(value, index))
        else:
            result = self.runtime_provider.answer(ctx)
        receipt = RuntimeReceipt(
            request_id="rt_" + uid(),
            idempotency_key=request.idempotency_key,
            status="pending_approval" if result.pending_approval else "completed",
            answer=result.answer,
            citations=list(result.citations),
            basis=result.basis,
            pending_approval=result.pending_approval,
            permission_version=pv,
            provider_layer=result.provider_layer,
            provider_name=result.provider_name,
            prompt_hash=result.prompt_hash,
            replayed=False,
            metadata={
                "abstained": result.abstained,
                "latency_ms": round(result.latency_ms, 2),
                "usage": result.usage,
            },
        )
        with self._lock:
            self._runtime_receipts[cache_key] = (fp, receipt)
        return receipt
