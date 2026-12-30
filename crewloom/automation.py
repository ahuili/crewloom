import datetime
import re
import threading
import time
import traceback

from .base import Problem, digest, now, require, today, val
from .brain import Brain, get_room
from .repositories import status
from .sources import DATABASE, permission, query_data, resolve_source, source_text


def run_answer(session, ask):
    claim = session.hub("claim", {"ask": ask["id"], "version": ask["version"]})
    ticket = {"ask": ask["id"], **claim}
    src = None
    info = "项目群"
    try:
        state = session.state()
        room = get_room(state, ask["room"])
        post = session.hub("get", {"post": ask["post"]})
        question = post["body"].replace("@" + session.user["bot"], "").strip()
        src = resolve_source(
            [s for s in session.local.items("source", room["id"]) if s["seat"] == room["joined"]], question
        )
        if src:
            permission(src, room, ask["sender"])
            if src["type"] in DATABASE:
                reply = {"body": query_data(session, src, question)}
            else:
                text = source_text(src)
                require(text, "授权材料没有可引用的文字。", 409)
                reply = Brain(session).answer(state, post, text)
            info = src["name"] + " · " + datetime.datetime.now().strftime("%m-%d %H:%M")
            if src["type"] == "code":
                revision = status(src["path"])
                if revision.get("head"):
                    info += " · " + revision["head"][:8] + (" 工作区有改动" if revision.get("changes") else "")
            reply.update(basis=info, restricted=True, audience=room["members"], since=room["since"])
        else:
            reply = Brain(session).answer(state, post)
            info = reply.get("basis", "项目群")
        with session.app.store.lock:
            session.app.store.session(session.key)
            if src:
                fresh = session.source(src["id"], room["id"])
                require(fresh["generation"] == src["generation"], "数据源授权已变更，本次结果未发布。", 409)
                permission(fresh, session.room(room["id"]), ask["sender"])
            result = session.hub("answer", {**ticket, **reply})
        session.audit("群答疑", room["id"], info, result.get("post", ""), ask["sender"])
    except Problem as exc:
        session.audit("答疑暂停", ask["room"], str(exc), sender=ask["sender"])
        if exc.code == 401:
            return
        if exc.code in (400, 403) or (src and exc.code in (409, 502)):
            failed = {
                "body": str(exc) if exc.code != 502 else "报表连接暂时不可用，请搭档主人检查。",
                "basis": "查询范围",
            }
        else:
            failed = {"pending": True}
        session.hub("answer", {**ticket, **failed})


def save_rule(session, data):
    rid = val(data, "room")
    source = session.source(val(data, "source"), rid)
    room = session.room(rid)
    require(source["type"] in DATABASE)
    permission(source, room, session.me)
    require(val(data, "topic") in room["topics"])
    due = val(data, "at", 5, True)
    require(re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", due), "请输入有效时间。", 400)
    expire = val(data, "until", 10, True)
    require(datetime.date.fromisoformat(expire).isoformat() >= today(), "截止日期已经过去。", 400)
    return session.local.put(
        "rule",
        {
            "room": rid,
            "topic": data["topic"],
            "source": source["id"],
            "name": source["name"],
            "generation": source["generation"],
            "at": due,
            "until": expire,
            "enabled": True,
            "last": "",
            "detail": "",
            "question": val(data, "question", 120, True),
        },
    )


def execute_rule(session, key, explicit=False):
    rule = session.local.get("rule", key)
    day = today()
    require(rule and rule["enabled"] and rule["until"] >= day, "日报已停用或已过期。", 409)
    require(rule["last"] != day or (explicit and rule.get("failed")), "今日已经执行。", 409)
    try:
        src = session.source(rule["source"], rule["room"])
        require(src["generation"] == rule["generation"], "连接已更改，请重设日报。")
        room = session.room(rule["room"])
        permission(src, room, session.me)
        result = query_data(session, src, rule["question"])
        with session.app.store.lock:
            current = session.local.get("rule", key)
            require(current == rule and session.source(src["id"], room["id"])["generation"] == src["generation"])
            response = session.hub(
                "digest",
                {
                    "request": digest(key + day),
                    "room": room["id"],
                    "topic": rule["topic"],
                    "audience": room["members"],
                    "since": room["since"],
                    "body": result,
                    "basis": src["name"] + " · " + day + " 日报",
                },
            )
            rule.update(last=day, detail="已发布", failed=False)
            session.local.put("rule", rule)
            session.audit("定时汇总", room["id"], rule["question"], response["post"])
            return response
    except Problem as exc:
        with session.app.store.lock:
            if session.local.get("rule", key) == rule:
                rule.update(last=day, detail=str(exc), failed=True)
                session.local.put("rule", rule)
        raise


class Automation:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.pending = set()
        self.running = threading.BoundedSemaphore(3)
        self.revisions = {}
        self.closed = threading.Event()

    def schedule(self, session, key, fn, *args):
        marker = session.scope, key
        with self.lock:
            if marker in self.pending or self.closed.is_set():
                return
            self.pending.add(marker)

        def task():
            try:
                with self.running:
                    if not self.closed.is_set():
                        self.app.store.session(session.key)
                        fn(session, *args)
            except Problem as exc:
                if exc.code not in (401, 403, 409):
                    session.audit("自动处理", "", str(exc))
            except Exception:  # noqa: BLE001 - Isolate each scheduled job.
                traceback.print_exc(limit=4)
            finally:
                with self.lock:
                    self.pending.discard(marker)

        threading.Thread(target=task, daemon=True).start()

    def inspect(self, session, state):
        self.app.jobs.validate(session, state)
        self.app.incoming.inspect(session, state)
        for ask in state["asks"]:
            if ask["owner"] != session.me:
                continue
            if ask["state"] == "queued" or (ask["state"] == "answering" and ask["until"] < now()):
                self.schedule(session, ask["id"], run_answer, ask)
        for rule in session.local.items("rule"):
            if (
                rule["enabled"]
                and rule["last"] != today()
                and rule["until"] >= today()
                and rule["at"] <= time.strftime("%H:%M")
            ):
                self.schedule(session, rule["id"], execute_rule, rule["id"])

    def poll(self, session):
        try:
            old, stamp = self.revisions.get(session.scope, (-1, 0))
            if now() - stamp > 30000:
                old = -1
            state = session.hub("sync", {"revision": old})
            if "user" in state:
                session.user = state["user"]
                self.revisions[session.scope] = (state["revision"], now())
                self.inspect(session, state)
        except Problem as exc:
            if exc.code == 401:
                self.app.store.logout(session.key)
                self.app.incoming.stop(session.scope)

    def loop(self):
        count = 0
        while not self.closed.wait(3):
            try:
                seen = set()
                for row in self.app.store.sessions():
                    session = self.app.from_row(row)
                    if session.scope not in seen:
                        seen.add(session.scope)
                        self.schedule(session, "poll", self.poll)
                count += 1
                if count % 20 == 0:
                    self.app.hub.cleanup()
                    self.app.speech.unload_if_idle()
                    self.app.streams.sweep()
            except Exception:  # noqa: BLE001 - Keep independent accounts running.
                traceback.print_exc(limit=3)
