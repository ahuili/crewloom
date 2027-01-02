import json
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path

from . import VERSION
from .automation import Automation, execute_rule, save_rule
from .base import Problem, check_id, digest, number, pick, require, uid, val
from .brain import Brain, get_room, get_topic
from .chat import bytes_from
from .computer import READ_OPERATIONS, ComputerUse
from .data import url_check
from .hub import Hub
from .incoming import Incoming
from .jobs import Jobs
from .personal import DeviceStore, Private
from .qwen import LiveStreams, endpoint, from_file, replay
from .repositories import (
    create_worktree,
    export_record,
    local_checkout,
    read_records,
    status,
    sync_records,
    working_changes,
    worktree_source,
)
from .runners import MODEL_AGENTS, agent_status, commands, setup_path
from .sources import (
    DATABASE,
    FOLDERS,
    choose,
    extract,
    file_excerpt,
    find_files,
    query_data,
    safe_file,
    selected_path,
    setup,
)
from .speech import Recognizer
from .transport import LAN_PORT, Peer, Sharing, addresses, decode_invite, encode_invite


def brief_status(job):
    fields = (
        "id",
        "room",
        "topic",
        "title",
        "state",
        "engine",
        "updated",
        "created",
        "detail",
        "ask",
        "published",
        "reply",
    )
    return {k: job.get(k) for k in fields}


class Session:
    def __init__(self, app, row):
        self.app = app
        self.me = row["owner"]
        self.user = None
        self.key = row["id"]
        self.peer = json.loads(row["peer"])
        self.server = Peer(self.peer) if self.peer else app.hub
        self.token = row["token"]
        self.scope = self.peer.get("pin", "local") + "-" + self.me
        self.local = Private(app.store, self.scope)

    @property
    def admin(self):
        return not self.peer and self.app.store.pref("admin") == self.me

    def audit(self, operation, room, detail, post="", sender=""):
        self.local.put(
            "log", {"operation": operation, "room": room, "detail": detail[:300], "post": post, "sender": sender}
        )

    def hub(self, action, data):
        values = dict(data)
        values.setdefault("request", uid())
        return self.server.call(action, values, self.token)

    def state(self):
        state = self.hub("sync", {})
        self.user = state["user"]
        return state

    def room(self, rid):
        return get_room(self.state(), rid)

    def settings(self):
        provider = next((key for key in MODEL_AGENTS if key in self.app.tools), "offline")
        engine = next(iter(self.app.tools), "codex")
        return self.local.get(
            "setting",
            "ai",
            {"provider": provider, "auto": True, "engine": engine, "model": "", "url": "", "auth": False},
        )

    def source(self, key, rid=None):
        item = self.local.get("source", key)
        require(item and item["enabled"] and (rid is None or item["room"] == rid), "请先启用这个连接。")
        require(self.room(item["room"])["joined"] == item["seat"], "请重新授权此连接。")
        return item

    def dispatch(self, op, data):
        if op == "sync":
            state = self.hub("sync", data)
            if "user" in state:
                self.user = state["user"]
                state.update(
                    scope=self.scope,
                    admin=self.admin,
                    peer=self.peer or self.app.sharing.peer,
                    tools=list(self.app.tools),
                    agents=agent_status(self.app.tools),
                    ai=self.settings(),
                    speech=self.app.speech.available(),
                    speechSettings=self.speech_config(),
                )
                self.app.automation.inspect(self, state)
            return state
        if op == "invite":
            result = self.hub(op, data)
            result["code"] = encode_invite(self.peer or self.app.sharing.peer, result["code"])
            return result
        if op == "join":
            peer, code = decode_invite(val(data, "invite", 1024, True))
            current = self.peer or self.app.sharing.peer
            require(
                (not self.peer and not peer) or current.get("pin") == peer.get("pin"),
                "邀请来自另一台主机。请在登录页用这个邀请加入。",
                409,
            )
            return self.hub(op, {"code": code, "request": data.get("request") or uid()})
        if op.startswith("local."):
            handler = getattr(self, "local_" + op[6:], None)
            require(callable(handler), "没有这个本机操作。", 404)
            own_audio = op == "local.transcribe" or (
                op == "local.stream" and data.get("action") in ("push", "stop")
            )
            if not own_audio:
                self.user = self.hub("who", {})["user"]
            return handler(data) or {}
        require(
            op
            not in (
                "register",
                "login",
                "logout",
                "claim",
                "answer",
                "digest",
                "minutesFailed",
                "liveMinutes",
                "progress",
            )
        )
        ending = op == "meetingControl" and data.get("action") == "end"
        if ending:
            data = {**data, "generate": self.settings()["provider"] != "offline"}
        result = self.hub(op, data)
        if op == "attach":
            self.app.automation.schedule(self, result["post"], Session.auto_classify, result["post"])
        if op == "segment" and data.get("bytes") and data.get("body") and self.settings()["provider"] != "offline":
            mid = data["meeting"]
            self.app.automation.schedule(self, "live-" + mid, Session.auto_minutes, mid, True)
        if ending:
            mid = result["meeting"]
            self.app.speech.forget((self.scope, mid))
            if data["generate"]:
                self.app.automation.schedule(self, mid, Session.auto_minutes, mid)
        if op == "deleteMeeting":
            self.app.speech.forget((self.scope, data["meeting"]))
        if op in ("profile", "policy", "handle", "removeMember", "leaveRoom", "roomSettings"):
            self.app.jobs.validate(self, self.state())
        return result

    def auto_classify(self, post):
        try:
            Brain(self).classify(self.hub("get", {"post": post}))
        except Problem as exc:
            self.audit("资料归类", "", str(exc), post)

    def auto_minutes(self, mid, live=False):
        try:
            with self.app.ai_slots:
                Brain(self).minutes(mid, live)
        except Problem as exc:
            if not live or exc.code not in (403, 404, 409):
                self.audit("实时简报" if live else "会议报告", "", str(exc))
            if not live:
                self.hub("minutesFailed", {"meeting": mid})

    def local_channel(self, data):
        from .channels import channel

        return channel(self, data)

    def local_network(self, data):
        action = val(data, "action")
        if action:
            require(self.admin, "只有本机团队服务的管理员可启停共享。")
            if action == "enable":
                ip = val(data, "ip")
                require(ip in addresses() or ip == "127.0.0.1")
                self.app.sharing.enable(ip)
                self.app.store.set_pref("address", ip)
            elif action == "disable":
                self.app.sharing.stop()
                self.app.store.set_pref("address", "")
        return {
            "addresses": addresses() if self.admin else [],
            "peer": self.peer or self.app.sharing.peer,
            "admin": self.admin,
        }

    def local_settings(self, data):
        old = self.settings()
        provider = pick(data, "provider", (*MODEL_AGENTS, "offline", "api"))
        available = tuple(dict.fromkeys(("codex", *self.app.tools)))
        current = old.get("engine") if old.get("engine") in available else next(
            (engine for engine in available if engine in self.app.tools), "codex"
        )
        new = {
            "id": "ai",
            "provider": provider,
            "auto": data.get("auto") is True,
            "engine": pick(data, "engine", available, current),
            "url": "",
            "auth": False,
            "model": "",
        }
        if provider == "api":
            url = url_check(val(data, "url", 800, True)).rstrip("/")
            require("?" not in url, "请在密钥栏配置 API 密钥。", 400)
            secret = val(data, "secret", 4096, False, False)
            keep = bool(old.get("auth") and old.get("url") == url and not data.get("removeKey"))
            new.update(url=url, model=val(data, "model", 150, True), auth=bool(secret or keep))
            if secret:
                self.local.save_secret("model", secret)
            elif old.get("auth") and not keep:
                self.local.save_secret("model", "")
        elif old.get("auth"):
            self.local.save_secret("model", "")
        return self.local.put("setting", new)

    def local_personal(self, data):
        state = self.state()
        rooms = {r["id"]: r["joined"] for r in state["rooms"]}

        def visible(item):
            return item["room"] in rooms and item.get("seat", rooms[item["room"]]) == rooms[item["room"]]

        sources = [s for s in self.local.items("source") if visible(s)]
        jobs = [brief_status(j) for j in self.local.items("job", limit=150) if visible(j)]
        rules = [r for r in self.local.items("rule") if visible(r)]
        log = self.local.items("log", limit=80)
        usage = self.local.items("usage", limit=60)
        computer = [
            {k: item[k] for k in ("id", "operation", "summary", "status", "expires", "updated") if k in item}
            for item in self.local.items("computer", limit=40)
        ]
        channels = []
        for channel in self.local.items("channel"):
            if not visible(channel):
                continue
            if channel.get("direction") == "receive":
                channel["status"] = (
                    self.app.incoming.status(self.scope, channel["id"]) if channel["enabled"] else "已暂停"
                )
            channels.append(channel)
        return {
            "sources": sources,
            "jobs": jobs,
            "rules": rules,
            "log": log,
            "usage": usage,
            "computer": computer,
            "channels": channels,
        }

    def local_choose(self, data):
        return {"path": choose(pick(data, "type", (*FOLDERS, "sqlite")))}

    def local_source(self, data):
        with self.app.store.lock:
            if data.get("type") == "git":
                path = selected_path(val(data, "path", 2000, True))
                require(
                    status(path).get("root") == str(path),
                    "请选择 Git 资料仓库的根目录，或新建一个本机资料库。",
                    409,
                )
            src = setup(self, data)
            if data.get("id"):
                self.app.jobs.cancel(self.scope, folder=src["id"])
                for rule in self.local.items("rule"):
                    if rule["source"] == src["id"]:
                        self.local.put("rule", {**rule, "enabled": False, "detail": "连接已变更，请重新设置日报"})
        self.audit("授权连接", src["room"], src["name"])
        return src

    def local_linkDirectory(self, data):
        """A folder can back several project rooms, each with independent grants."""
        with self.app.store.lock:
            source = self.source(val(data, "id"))
            target = self.room(val(data, "room"))
            require(source["type"] in FOLDERS and self.room(source["room"])["team"] == target["team"])
            for local in self.local.items("source", target["id"]):
                if (
                    local["seat"] == target["joined"]
                    and local["type"] == source["type"]
                    and local["path"] == source["path"]
                ):
                    require(local["enabled"], "此目录已在当前群停用，可到「我的连接」中启用。", 409)
                    return local
            fields = {k: source[k] for k in ("name", "type", "path", "repo") if k in source}
            return self.local_source({**fields, "room": target["id"]})

    def local_sourceAction(self, data):
        key, action = val(data, "id"), pick(data, "action", ("enable", "disable", "remove"))
        with self.app.store.lock:
            src = self.local.get("source", key)
            require(src)
            if action == "remove":
                if src.get("auth"):
                    self.local.save_secret(key, "")
                self.local.remove("source", key)
            else:
                src.update(enabled=action == "enable", generation=uid())
                self.local.put("source", src)
            if action != "enable":
                self.app.jobs.cancel(self.scope, folder=key)
                for rule in self.local.items("rule"):
                    if rule["source"] == key:
                        self.local.put("rule", {**rule, "enabled": False, "detail": "数据源已停用"})
        self.audit("变更连接", src["room"], src["name"] + " · " + action)

    def local_browse(self, data):
        src = self.source(val(data, "id"))
        require(src["type"] in FOLDERS)
        name = val(data, "file", 512)
        if name:
            path = safe_file(src["path"], name)
            require(path.stat().st_size <= 12 * 1024 * 1024, "文件较大，请在本机打开。", 400)
            return {"file": name, "text": extract(name, path.read_bytes())}
        results, limited = find_files(src, val(data, "query", 100), data.get("contents") is not False)
        return {"results": results, "limited": limited}

    def local_query(self, data):
        src = self.source(val(data, "id"))
        require(src["type"] in DATABASE)
        text = val(data, "query", 200, True)
        result = query_data(self, src, text)
        require(self.source(src["id"])["generation"] == src["generation"])
        self.audit("本人试查", src["room"], text)
        return {"text": result}

    def local_rule(self, data):
        if data.get("id") and data.get("action") == "run":
            return execute_rule(self, val(data, "id"), True)
        with self.app.store.lock:
            if not data.get("id"):
                return save_rule(self, data)
            key = val(data, "id")
            rule = self.local.get("rule", key)
            require(rule)
            act = pick(data, "action", ("pause", "resume", "remove"))
            if act == "remove":
                self.local.remove("rule", key)
            else:
                rule["enabled"] = act == "resume"
                return self.local.put("rule", rule)

    def local_checkout(self, data):
        source = local_checkout(self, data)
        self.audit("接入仓库", source["room"], source["name"])
        return source

    def local_repository(self, data):
        src = self.source(val(data, "id"))
        require(src["type"] in ("code", "git"))
        mode = pick(
            data,
            "action",
            ("inspect", "save", "pull", "push", "read", "worktree", "select", "diff", "remote", "merge"),
        )
        if mode == "inspect":
            return status(selected_path(src["path"]), True)
        if mode == "diff":
            require(src["type"] == "code")
            return working_changes(src, data)
        if mode in ("worktree", "select"):
            require(src["type"] == "code")
            if mode == "worktree":
                return self.local.put("source", create_worktree(src, data))
            path = val(data, "path", 2048)
            require(path in status(src["path"], True).get("worktrees", []))
            return self.local.put("source", worktree_source(src, selected_path(path), Path(path).name))
        require(src["type"] == "git")
        if mode == "save":
            return export_record(self, src, data)
        if mode == "read":
            return read_records(src, data)
        return sync_records(self, src, mode, data)

    def local_extract(self, data):
        p = self.hub("get", {"post": val(data, "post")})
        require(p["meta"].get("file"))
        if data.get("table"):
            sheets = []
            text = file_excerpt(self, p, sheets=sheets)
            return {"text": text, "sheets": sheets}
        return {"text": file_excerpt(self, p)}

    def local_brief(self, data):
        with self.app.ai_slots:
            return Brain(self).report(data)

    def local_history(self, data):
        rid, tid = val(data, "room"), val(data, "topic")
        state = self.state()
        topic = get_topic(state, get_room(state, rid), tid)
        visible = {p["id"] for p in state["posts"] if not p["removed"] and p["topic"] in (tid, topic["parent"])}
        history = [
            h for h in self.local.items("report", rid, 150) if h["topic"] == tid and set(h["index"]) <= visible
        ]
        return {"history": history[:30]}

    def local_similar(self, data):
        return Brain(self).suggest_bug(data)

    def local_transcribe(self, data):
        # Only caller-supplied audio is processed here. The team service authorizes every upload.
        scope = check_id(data.get("meeting") or data.get("room"))
        audio = bytes_from(data, 1400000)
        return self.app.speech.transcribe((self.scope, scope), audio)

    def local_minutes(self, data):
        return {"text": Brain(self).minutes(val(data, "meeting"), data.get("live") is True)}

    def local_start(self, data):
        return self.app.jobs.start(self, data)

    def job(self, key):
        job = self.local.get("job", key)
        require(job and self.room(job["room"])["joined"] == job["seat"], "已失去这项工作的访问权限。")
        return job

    def local_job(self, data):
        return self.job(val(data, "id"))

    def local_stop(self, data):
        job = self.job(val(data, "id"))
        self.app.jobs.cancel(self.scope, job["id"])

    def local_sendJob(self, data):
        job = self.job(val(data, "id"))
        require(job["state"] == "done", "任务尚未完成。", 409)
        if job["published"]:
            return {"post": job["published"]}
        payload = {
            **data,
            "request": "publish_" + job["id"],
            "room": job["room"],
            "topic": job["topic"],
            "reply": job["reply"],
            "ask": job["ask"],
            "references": job.get("references", []),
        }
        previous = ""
        if job["reply"]:
            source = self.hub("get", {"post": job["reply"]})
            require(
                not source["removed"] and source["topic"] == job["topic"], "所选依据已撤回或移到其他需求。", 409
            )
            if source["room"] != job["room"]:
                payload["reply"] = ""
            if source["kind"] == "verdict" and source["meta"].get("status") == "returned":
                previous = source["reply"]
        if job.get("previous"):
            prior = self.job(job["previous"])
            previous = prior.get("published") or previous
        if previous:
            original = self.hub("get", {"post": previous})
            # A review can lead to a different kind of work, e.g. a document followed by code.
            if original["kind"] == payload.get("kind"):
                payload["previous"] = previous
        result = self.hub("publish", payload)
        job.update(published=result["post"])
        self.local.put("job", job)
        return result

    def local_computer(self, data):
        action = pick(data, "action", ("probe", "state", "screenshot", "prepare", "confirm", "cancel"))
        if action in READ_OPERATIONS:
            return getattr(self.app.computer, action)()
        if action == "prepare":
            plan = self.app.computer.prepare(data)
            pending = self.local.put(
                "computer",
                {
                    "operation": plan["operation"],
                    "payload": plan["payload"],
                    "summary": plan["summary"],
                    "status": "pending",
                    "expires": time.time_ns() // 1_000_000 + 120_000,
                },
            )
            return {"id": pending["id"], "operation": pending["operation"], "summary": pending["summary"], "expires": pending["expires"]}
        key = val(data, "id", 80, True)
        with self.app.store.lock:
            pending = self.local.get("computer", key)
            require(pending, "这项 Computer Use 请求已失效。", 409)
            require(pending["status"] == "pending", "这项 Computer Use 请求已经处理过。", 409)
            if pending["expires"] <= time.time_ns() // 1_000_000:
                pending["status"] = "expired"
                pending["payload"].pop("text", None)
                self.local.put("computer", pending)
                raise Problem("确认窗口已过期，请重新准备。", 409)
            if action == "cancel":
                pending["status"] = "cancelled"
                pending["payload"].pop("text", None)
                self.local.put("computer", pending)
                self.audit("Computer Use", "", self.app.computer.audit_detail(pending["operation"], pending["payload"], "已取消"))
                return {"cancelled": True}
            require(action == "confirm", "不支持的 Computer Use 操作。", 400)
            pending["status"] = "running"
            self.local.put("computer", pending)
        try:
            result = self.app.computer.execute(pending)
        except Problem as exc:
            pending["payload"].pop("text", None)
            pending.update(status="failed", error=str(exc))
            self.local.put("computer", pending)
            self.audit("Computer Use", "", self.app.computer.audit_detail(pending["operation"], pending["payload"], "失败"))
            raise
        except Exception as exc:
            pending["payload"].pop("text", None)
            pending.update(status="failed", error="provider error")
            self.local.put("computer", pending)
            self.audit("Computer Use", "", self.app.computer.audit_detail(pending["operation"], pending["payload"], "失败"))
            raise Problem("Computer Use provider 执行失败，请重新读取桌面状态。", 409) from exc
        pending["payload"].pop("text", None)
        pending.update(status="done", result=result)
        self.local.put("computer", pending)
        self.audit("Computer Use", "", self.app.computer.audit_detail(pending["operation"], pending["payload"], "已执行"))
        return result

    def local_orca(self, data):
        job = self.job(val(data, "id"))
        require(job["engine"] == "orca" and job["state"] == "external")
        results = []
        for part in job["parts"]:
            sid = part.get("thread", "")
            require(sid.startswith("orca_session_id:"), "请在 Orca 检查这轮任务并使用「回传变更」。", 409)
            out = subprocess.run(
                self.app.tools["orca"] + ["agent", "read", sid, "--limit", "8", "--json"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            require(not out.returncode, "读取 Orca 会话失败。", 409)
            results.append(json.loads(out.stdout))
        return {"results": results}

    def speech_config(self):
        bound = self.admin and bool(self.app.store.pref("speech_config", ""))
        settings = self.local.get("setting", "speech", {})
        enabled = settings.get("mode", "qwen" if bound else "local")
        return {
            "mode": enabled,
            "configured": bound or bool(settings.get("auth")),
            "host": settings.get("host", ""),
            "bound": bound,
        }

    def local_speech(self, data):
        mode = pick(data, "mode", ("qwen", "local"))
        old = self.local.get("setting", "speech", {})
        key = val(data, "secret", 500)
        if key and not data.get("erase"):
            host = val(data, "host", 180, True)
            endpoint(host)
            require(re.fullmatch("sk-[A-Za-z0-9_-]{20,}", key), "请检查百炼 API Key。", 400)
            self.local.save_secret("qwen-asr", key)
            old.update(auth=True, host=host)
        elif data.get("erase"):
            if old.get("auth"):
                self.local.save_secret("qwen-asr", "")
            if self.admin:
                self.app.store.set_pref("speech_config", "")
            old = {}
        require(mode == "local" or old.get("auth") or self.speech_config()["bound"], "请先配置百炼 Key。", 409)
        self.local.put("setting", {**old, "id": "speech", "mode": mode})
        return self.speech_config()

    def asr_credentials(self):
        settings = self.speech_config()
        if settings["host"]:
            return settings["host"], self.local.secret("qwen-asr")
        require(settings["bound"], "请先关联百炼工作空间。", 409)
        return from_file(self.app.store.pref("speech_config"))

    def local_rehear(self, data):
        mid = val(data, "meeting", 80, True)
        segment = val(data, "segment", 80, True)
        transcript = self.hub("transcript", {"meeting": mid})
        meeting = transcript["meeting"]
        part = next((p for p in transcript["parts"] if p["id"] == segment), None)
        require(part and part["duration"], "这段发言没有可用录音。", 409)
        require(
            self.me in (part["author"], meeting["host"], meeting["recorder"], self.room(meeting["room"])["owner"])
        )
        require(part["changed"] == data.get("changed"), "发言已经更正，请刷新。", 409)
        engine = pick(data, "engine", ("local", "qwen"))
        audio = bytes_from(self.hub("audio", {"meeting": mid, "segment": segment}), 1400000)
        if engine == "qwen":
            require(data.get("consent") is True, "请确认可以将这段录音交给百炼转写。", 409)
            text = replay(self.asr_credentials(), audio)
        else:
            text = self.app.speech.transcribe((self.scope, mid), audio, identify=False)["body"]
        require(text.strip(), "没有识别出文字，可先回听再更正。", 409)
        self.audit("重新转写", meeting["room"], ("千问实时" if engine == "qwen" else "本机听写") + " · 仅本人预览")
        return {"body": text[:4000]}

    def local_stream(self, data):
        mid = val(data, "meeting", 80, True)
        action = pick(data, "action", ("start", "push", "stop"))
        epoch = number(data, "epoch", 2**31, 1)
        token = check_id(data.get("stream"))
        key = (self.key, mid, epoch, token)
        if action == "stop":
            self.app.streams.stop(key)
            return
        settings = self.speech_config()
        if settings["mode"] != "qwen" or not settings["configured"]:
            self.app.streams.stop(key)
            raise Problem("千问听写已关闭，正在切回本机。", 409)
        if action == "start":
            meeting = self.hub("transcript", {"meeting": mid})["meeting"]
            require(
                meeting["recorder"] == self.me and meeting["epoch"] == epoch and meeting["state"] == "recording"
            )
            self.app.streams.start(key, self.asr_credentials())
            return {"mode": "qwen"}
        item = self.app.streams.items.get(key)
        require(item, "实时转写已断开，正在切回本机。", 409)
        idx = number(data, "idx", 2**32)
        if idx % 10 == 0:
            self.hub("meetingControl", {"meeting": mid, "action": "heartbeat", "epoch": epoch})
        raw = bytes_from(data, 128000) if data.get("bytes") else b""
        return {"body": item.push(raw, idx, data.get("commit") is True)}


class Desktop:
    def __init__(self, home, port=LAN_PORT, start=True):
        setup_path()
        self.home = Path(home).resolve()
        self.home.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.studio = self.home / "agent"
        self.studio.mkdir(mode=0o700, exist_ok=True)
        self.tools = commands()
        self.hub = Hub(self.home / "team.sqlite")
        self.sharing = Sharing(self.hub, port)
        self.store = DeviceStore(self.home / "device.sqlite")
        self.csrf = secrets.token_urlsafe(28)
        self.jobs = Jobs()
        self.incoming = Incoming()
        self.speech = Recognizer()
        self.computer = ComputerUse()
        self.streams = LiveStreams()
        self.ai_slots = threading.BoundedSemaphore(2)
        self.automation = Automation(self)
        address = self.store.pref("address")
        if address:
            try:
                self.sharing.enable(address)
            except Problem:
                print("原协作地址暂不可用，请在邀请页重新选择。", flush=True)
        if start:
            threading.Thread(target=self.automation.loop, daemon=True).start()

    def close(self):
        self.automation.closed.set()
        self.jobs.cancel()
        self.incoming.stop()
        self.streams.sweep(True)
        self.sharing.stop()

    def from_row(self, row):
        return Session(self, row)

    def session(self, cookie):
        return Session(self, self.store.session(digest(cookie)))

    def auth(self, action, data):
        invite = val(data, "invite", 1024)
        peer, code = decode_invite(invite) if invite else ({}, "")
        peers = self.store.pref("peers", {})
        if not invite and val(data, "pin"):
            peer = peers.get(data["pin"])
            require(peer, "请再粘贴一次同事发来的邀请。", 409)
        if self.sharing.peer and peer.get("pin") == self.sharing.peer["pin"]:
            peer = {}
        server = Peer(peer) if peer else self.hub
        fields = ("login", "password", "name", "bot", "role", "team", "first", "goal", "mode")
        payload = {k: data[k] for k in fields if k in data}
        result = server.call(action, {**payload, "code": code})
        cookie = self.store.login(result.pop("token"), result["user"]["id"], peer)
        if peer:
            peers[peer["pin"]] = peer
            self.store.set_pref("peers", peers)
        if action == "register" and data.get("offline"):
            self.session(cookie).local.put(
                "setting", {"id": "ai", "provider": "offline", "auto": False, "engine": "codex"}
            )
        if action == "register" and data.get("engine") in self.tools:
            session = self.session(cookie)
            session.local.put("setting", {**session.settings(), "engine": data["engine"]})
        return cookie, result

    def request(self, op, data, cookie):
        if op == "boot":
            return {
                "version": VERSION,
                "tools": list(self.tools),
                "agents": agent_status(self.tools),
                "peers": list(self.store.pref("peers", {}).values()),
                "registered": bool(self.store.pref("admin")),
                "hasSession": bool(cookie),
            }
        session = self.session(cookie)
        if op == "logout":
            self.store.logout(session.key)
            self.jobs.cancel(session.scope)
            self.incoming.stop(session.scope)
            try:
                session.hub("logout", {})
            except Problem:
                pass
            return {}
        return session.dispatch(op, data)
