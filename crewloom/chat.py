import base64
import binascii
import json
import re
from pathlib import Path

from .base import (
    Problem,
    check_id,
    choices,
    dump,
    now,
    number,
    one,
    pick,
    require,
    rows,
    uid,
    unpack,
    val,
)

CHUNK = 1024 * 1024
MAX_SIZE = 512 * CHUNK
CATEGORIES = (
    "客户原话",
    "背景资料",
    "研究报告",
    "会议记录",
    "需求方案",
    "数据表",
    "原型",
    "代码",
    "验收证据",
    "图片",
    "音视频",
    "其他",
)
PUBLISHED = ("doc", "delivery", "file", "report")


def category(name):
    ext = Path(name.lower()).suffix
    for label, types in [
        ("数据表", ".xls .xlsx .csv .tsv .ods .numbers"),
        ("图片", ".png .jpg .jpeg .webp .gif .heic"),
        ("音视频", ".mov .mp4 .wav .mp3 .m4a .ogg .webm .aac .flac .aiff .aif .caf .opus"),
        ("原型", ".htm .html .fig .sketch"),
        ("代码", ".js .ts .py .diff .patch .swift .sql .go .tsx .rs .java .sh"),
        ("研究报告", ".ppt .pptx .key .pdf"),
    ]:
        if ext and ext in types.split():
            return label
    if re.search("会议|纪要|访谈|录音", name):
        return "会议记录"
    if re.search("需求|方案|PRD", name, re.IGNORECASE):
        return "需求方案"
    return "背景资料"


def is_question(text):
    """Only explicit read requests enter the automatic, tool-limited answer path."""
    text = re.sub(r"[@＠][^\s，。？！、：,:;；!?@＠]+", "", text).strip()
    lookup = r"(?:帮我|请你?|麻烦你?)?(?:查一?下|看一?下|查查|查询|统计一下|告诉我|核对一下)"
    cleaned = re.sub(lookup, "", text)
    cleaned = re.sub(
        r"(开发|修复|发布|部署|上线|更新|提交|修改)(进度|进展|情况|时间|状态|好了吗|了吗|了没|完成了吗)",
        "进展",
        cleaned,
    )
    work = (
        r"帮我|请你|麻烦|需要你|请帮|写一|改一|做一|改成|改为|补一|出一|整理|开发|修复|解决|修改|新增|实现|执行|生成|"
        r"更新|删除|部署|发送|发给|推送|上线到|提交|新建|运行|导出|落地|制定|撰写|编辑|重写|优化一|合并|上传|重构|创建|发布|"
        r"构建|调用|付款|退钱|转账|发放给|开通|\b(build|edit|change|implement|fix|write|create|run|send|deploy|update)\b"
    )
    if re.search(work, cleaned, re.IGNORECASE):
        return False
    queries = (
        r"[?？]|多少|怎么|如何|为什么|什么|哪[些里个一]|是否|吗|呢|谁|何时|多久|差异|统计|进展|对比|实扣|查询|原因|"
        r"^(what|how|who|when|why|where|which)\b"
    )
    return bool(re.search(lookup, text) or re.search(queries, cleaned, re.IGNORECASE))


def bytes_from(data, limit):
    try:
        raw = base64.b64decode(val(data, "bytes", limit * 2, True), validate=True)
    except (ValueError, binascii.Error):
        raise Problem("文件数据有误，请重试。")
    require(0 < len(raw) <= limit, "文件块长度有误。", 400)
    return raw


class Chat:
    def post(self, pid, exists=True):
        row = one(self.db, "SELECT * FROM posts WHERE id=?", pid)
        require(row and (not exists or not row["removed"]), "消息已撤回或不可见。", 404)
        self.room(row["room"])
        return unpack(row, "meta")

    def emit(self, room, topic, kind, body, meta=None, reply="", bot=""):
        # Only trusted workflows can fan an acknowledgement out to a different room.
        pid = uid()
        self.db.execute(
            """INSERT INTO posts(id,room,topic,author,bot,kind,body,meta,reply,created)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (pid, room, topic, self.me, bot, kind, body, dump(meta or {}), reply, now()),
        )
        return pid

    def context(self, data):
        rid, tid = val(data, "room"), val(data, "topic")
        self.topic(rid, tid)
        reply = val(data, "reply")
        if reply:
            require(self.post(reply)["room"] == rid, "请用转发来分享其他群的消息。")
        return rid, tid, reply

    def op_post(self, data):
        rid, tid, reply = self.context(data)
        body = val(data, "body", 32000, True)
        kind = pick(data, "kind", ("text", "comment", "correction", "observation", "import", "receipt"), "text")
        meta = {}
        if kind == "comment":
            require(reply and self.post(reply)["kind"] in (*PUBLISHED, "forward"), "请选择要评论的版本。", 400)
            meta["anchor"] = val(data, "anchor", 160)
        if kind == "correction":
            require(reply, "请先选择原话。", 400)
        if kind == "receipt":
            meta = self.git_info(data)
        if kind == "import":
            if "importSeat" in data:
                require(self.seat_dates(rid).get(self.me) == data["importSeat"], "外部群的接收范围已变化。")
            meta["from"] = val(data, "from", 90)
        pid = self.emit(rid, tid, kind, body, meta, reply)
        if kind in ("text", "comment", "observation") and ("@" in body or "＠" in body):
            people = self.mention(rid, pid, body, set(choices(data, "selectedMentions", 200)))
            if people:
                meta["mentions"] = people
                self.db.execute("UPDATE posts SET meta=? WHERE id=?", (dump(meta), pid))
        return {"post": pid}

    def op_decide(self, data):
        rid, tid, reply = self.context(data)
        self.room(rid, True)
        kind = pick(data, "kind", ("decision", "baseline", "hypothesis"))
        replaces = val(data, "replaces")
        if replaces:
            old = self.post(replaces)
            require(old["room"] == rid and old["topic"] == tid and old["kind"] == kind)
        return {"post": self.emit(rid, tid, kind, val(data, "body", 8000, True), {"replaces": replaces}, reply)}

    def op_retract(self, data):
        p = self.post(val(data, "post"))
        if p["author"] != self.me:
            self.room(p["room"], True)
        require(p["kind"] not in ("bug", "verdict", "report"), "请从原流程更新复测、验收或会议记录。", 409)
        self.retract(p["id"])

    def retract(self, pid):
        # Forwarded copies retain the exact source version, and follow its withdrawal.
        ids = [pid]
        for item in ids:
            meeting = one(self.db, "SELECT id,report FROM meetings WHERE source=?", item)
            if meeting:
                if meeting["report"]:
                    ids.append(meeting["report"])
                self.db.execute("DELETE FROM meetings WHERE id=?", (meeting["id"],))
            self.db.execute("UPDATE posts SET removed=?,body='',meta='{}',reply='' WHERE id=?", (now(), item))
            self.db.execute(
                "UPDATE asks SET state='cancelled',lease='',version=version+1 WHERE post=? AND state!='published'",
                (item,),
            )
            self.db.execute("DELETE FROM uploads WHERE post=?", (item,))
            ids.extend(
                r[0]
                for r in self.db.execute(
                    """SELECT id FROM posts WHERE removed=0 AND
                ((kind='forward' AND json_extract(meta,'$.origin')=?) OR (kind='answer' AND
                (reply=? OR EXISTS(SELECT 1 FROM json_each(meta,'$.refs') WHERE value=?))))""",
                    (item, item, item),
                )
            )

    def op_forward(self, data):
        p = self.post(val(data, "post"))
        source = self.room(p["room"])
        require(p["kind"] != "forward", "请从原消息转发。", 400)
        require(not p["meta"].get("restricted"), "这条回答限原授权范围。")
        targets = data.get("targets")
        require(isinstance(targets, list) and 0 < len(targets) <= 32, "请选择接收群。", 400)
        sent = {}
        author = one(self.db, "SELECT name FROM users WHERE id=?", p["author"])["name"]
        quote = {
            k: p["meta"][k]
            for k in ("title", "file", "name", "size", "category", "version", "summary")
            if k in p["meta"]
        }
        quote.update(
            origin=p["id"],
            originRoom=source["name"],
            kind=p["kind"],
            by=p["bot"] or author,
            when=p["created"],
            quote=p["body"],
        )
        for target in targets:
            require(isinstance(target, dict))
            rid, tid = val(target, "room"), val(target, "topic")
            require(rid != source["id"] and self.topic(rid, tid)["team"] == source["team"])
            if rid not in sent:
                sent[rid] = self.emit(rid, tid, "forward", val(data, "body", 2000), quote)
        return {"sent": sent}

    def op_upload(self, data):
        rid = self.room(val(data, "room"))["id"]
        size = number(data, "size", MAX_SIZE)
        name = val(data, "name", 255, True)
        require("/" not in name and chr(92) not in name and name not in (".", ".."), "文件名无效。", 400)
        fid = uid()
        self.db.execute("INSERT INTO uploads VALUES(?,?,?,?,?,?,NULL)", (fid, self.me, rid, name, size, now()))
        return {"file": fid, "chunk": CHUNK}

    def staged(self, data):
        item = one(
            self.db, "SELECT * FROM uploads WHERE id=? AND post IS NULL AND owner=?", val(data, "file"), self.me
        )
        require(item, "上传记录不存在，请重新上传。", 404)
        self.room(item["room"])
        return item

    def op_chunk(self, data):
        item = self.staged(data)
        idx = number(data, "idx", MAX_SIZE // CHUNK)
        raw = bytes_from(data, CHUNK)
        require(len(raw) == min(CHUNK, item["size"] - CHUNK * idx), "上传片段不完整。", 400)
        self.db.execute("INSERT OR REPLACE INTO chunks VALUES(?,?,?)", (item["id"], idx, raw))

    def op_readChunk(self, data):
        p = self.post(val(data, "post"))
        fid = p["meta"].get("file")
        require(fid and p["kind"] in ("file", "forward"))
        row = one(
            self.db, "SELECT bytes FROM chunks WHERE file=? AND idx=?", fid, number(data, "idx", MAX_SIZE // CHUNK)
        )
        require(row, "文件片段不可用。", 404)
        return {"bytes": base64.b64encode(row["bytes"]).decode()}

    def latest_version(self, room, family):
        return one(
            self.db,
            """SELECT id,meta FROM posts WHERE room=? AND removed=0 AND
                   json_extract(meta,'$.family')=? ORDER BY seq DESC LIMIT 1""",
            room,
            family,
        )

    def version(self, rid, tid, title, kind, previous=""):
        if previous:
            old = self.post(previous)
            require(old["kind"] == kind and old["room"] == rid and old["topic"] == tid)
            row = self.latest_version(rid, old["meta"]["family"])
            require(row and row["id"] == previous, "已有更新版本，请先核对差异。", 409)
        elif kind == "file":
            row = one(
                self.db,
                """SELECT id,meta FROM posts WHERE room=? AND topic=? AND kind=? AND
                       json_extract(meta,'$.title')=? ORDER BY seq DESC LIMIT 1""",
                rid,
                tid,
                kind,
                title,
            )
        else:
            # Independently assigned work often has the same default title. Only an explicit
            # edit, continued job or returned review should extend a document or delivery.
            row = None
        prior = json.loads(row["meta"]) if row else {}
        return {
            "family": prior.get("family") or uid(),
            "version": prior.get("version", 0) + 1,
            "previous": row["id"] if row else "",
            "title": title,
        }

    def op_attach(self, data):
        rid, tid, reply = self.context(data)
        item = self.staged(data)
        require(item["room"] == rid)
        total = one(
            self.db, "SELECT coalesce(sum(length(bytes)),0) AS total FROM chunks WHERE file=?", item["id"]
        )["total"]
        require(item["size"] == total, "还有片段没有传完。", 409)
        meta = self.version(rid, tid, item["name"], "file")
        meta.update(file=item["id"], name=item["name"], size=total, category=category(item["name"]), summary="")
        pid = self.emit(rid, tid, "file", val(data, "body", 3000), meta, reply)
        self.db.execute("UPDATE uploads SET post=? WHERE id=?", (pid, item["id"]))
        return {"post": pid}

    def op_classify(self, data):
        p = self.post(val(data, "post"))
        require(p["kind"] == "file")
        if p["author"] != self.me:
            self.room(p["room"], True)
        meta = p["meta"]
        auto = data.get("auto") is True
        if auto and meta.get("edited"):
            return
        meta.update(
            category=pick(data, "category", CATEGORIES),
            summary=val(data, "summary", 1200),
            label=val(data, "label", 120),
            edited=not auto,
        )
        self.db.execute("UPDATE posts SET meta=? WHERE id=?", (dump(meta), p["id"]))

    def git_info(self, data):
        info = {k: val(data, k, 300) for k in ("repo", "branch", "commit", "release", "environment")}
        info["url"] = val(data, "url", 2000)
        require(
            not info["url"] or info["url"].startswith(("https://", "http://")), "请填写 http 或 https 地址。", 400
        )
        info["tests"] = val(data, "tests", 2400)
        info["phase"] = pick(
            data, "phase", ("开发中", "已提交", "构建通过", "构建失败", "待验证", "已部署", "已回滚"), "待验证"
        )
        return info

    def op_publish(self, data):
        rid, tid, reply = self.context(data)
        for reference in choices(data, "references", 3):
            source = self.post(reference)
            require(
                source["room"] == rid and source["topic"] == tid and not source["meta"].get("restricted"),
                "本轮引用的资料已变化，请核对后再提交。",
                409,
            )
        kind = pick(data, "kind", ("doc", "delivery"))
        title = val(data, "title", 150, True)
        meta = self.version(rid, tid, title, kind, val(data, "previous"))
        if kind == "delivery":
            meta.update(self.git_info(data), status="review")
        bug_id = number(data, "bug", 2**40)
        retest = data.get("retest") is True
        if bug_id or retest:
            require(
                kind == "delivery"
                and bug_id
                and one(
                    self.db,
                    """SELECT 1 FROM evidence e JOIN posts p ON p.id=e.post
                    WHERE e.room=? AND e.bug=? AND p.topic=?""",
                    rid,
                    bug_id,
                    tid,
                ),
                "请关联当前需求中的反馈。",
                409,
            )
            meta["bug"] = bug_id
        meta["category"] = pick(data, "category", CATEGORIES, "代码" if kind == "delivery" else "需求方案")
        ask = val(data, "ask")
        if ask:
            task = self.request_for(data)
            require(task["owner"] == self.me and task["state"] == "accepted" and task["room"] == rid)
            source = self.post(task["post"])
            require(source["topic"] == tid and task["sender"] in self.seats(rid))
            reply = source["id"]
            meta["ask"] = ask
        bot = self.user["bot"] if data.get("asBot") is True else ""
        pid = self.emit(rid, tid, kind, val(data, "body", 64000, True), meta, reply, bot)
        if retest:
            # Publish the delivery and ask every source to retest in one transaction. Only these fields leave this room.
            self.op_bugAction(
                {
                    "bug": bug_id,
                    "room": rid,
                    "updated": data.get("bugUpdated"),
                    "action": "fix",
                    "version": meta["release"],
                    "commit": meta["commit"],
                    "fix": data.get("fix"),
                }
            )
        if ask:
            self.end_ask(task, "published", pid)
        return {"post": pid}

    def op_review(self, data):
        p = self.post(val(data, "post"))
        require(p["kind"] in ("doc", "delivery") and not p["meta"].get("verdict"), "该版本已有验收结果。", 409)
        latest = self.latest_version(p["room"], p["meta"]["family"])
        require(latest and latest["id"] == p["id"], "已有更新版本，请验收最新版。", 409)
        status = pick(data, "status", ("passed", "returned"))
        result = self.emit(
            p["room"],
            p["topic"],
            "verdict",
            val(data, "body", 4000, True),
            {"status": status, "title": p["meta"]["title"], "version": p["meta"]["version"]},
            p["id"],
        )
        p["meta"].update(status=status, verdict=result)
        self.db.execute("UPDATE posts SET meta=? WHERE id=?", (dump(p["meta"]), p["id"]))
        return {"post": result}

    def policy(self, room, user):
        pref = one(self.db, "SELECT policy FROM permissions WHERE room=? AND user=?", room, user["id"])
        if user["mode"] == "off" or (pref and pref["policy"] == "off"):
            return "off"
        if user["mode"] == "manual" or (pref and pref["policy"] == "manual"):
            return "manual"
        return "auto"

    def mention(self, room, pid, body, selected):
        # A picker selection disambiguates teammates with the same display name, including bots.
        people = rows(
            self.db,
            """SELECT u.id,u.name,u.bot,u.mode FROM users u JOIN seats s ON u.id=s.user
                                 WHERE s.room=?""",
            room,
        )
        aliases = {}
        for u in people:
            aliases.setdefault(u["name"], []).append(("person", u))
            aliases.setdefault(u["bot"], []).append(("bot", u))
            aliases.setdefault(f"{u['name']}（本人·{u['bot']}）", []).append(("person", u))
            aliases.setdefault(f"{u['bot']}（Bot）", []).append(("bot", u))
        mentions = []
        matched = set()
        for name, targets in aliases.items():
            if name not in body:
                continue
            match = re.search(r"(?<![\w@])[@＠]" + re.escape(name) + r"(?=$|[\s，。？！、：,:;；!?])", body)
            if not match:
                continue
            if len(targets) > 1:
                targets = [(kind, user) for kind, user in targets if kind + "." + user["id"] in selected]
                require(len(targets) == 1, "有同名的成员或搭档，请从 @ 菜单选择具体对象。", 409)
            kind, u = targets[0]
            identity = (kind, u["id"])
            if identity in matched:
                continue
            matched.add(identity)
            if kind == "person":
                mentions.append(u["id"])
                continue
            mode = self.policy(room, u)
            if mode == "off":
                continue
            question = is_question(body[: match.start()] + body[match.end() :])
            kind = "question" if question else "task"
            state = "queued" if question and mode == "auto" else "pending"
            self.db.execute(
                "INSERT INTO asks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid(), pid, room, u["id"], self.me, kind, state, 1, now(), "", 0, ""),
            )
        return mentions

    def op_progress(self, data):
        ask = self.request_for(data)
        require(ask["owner"] == self.me and ask["state"] == "accepted")
        post = self.post(ask["post"])
        topic = self.topic(ask["room"], post["topic"])
        job = check_id(data.get("job"))
        active = one(self.db, "SELECT job FROM work_progress WHERE ask=?", ask["id"])
        if not data.get("start"):
            require(active and active["job"] == job, "这次工作已由新一轮接手。", 409)
        received = data.get("parts")
        require(isinstance(received, list) and 1 <= len(received) <= 8)
        parts = []
        for n, item in enumerate(received, 1):
            require(isinstance(item, dict))
            repo = val(item, "repo", 100)
            name = repo if repo in topic["repos"] else f"目录 {n}"
            state = pick(item, "state", ("queued", "running", "done", "error", "stopped", "external"))
            parts.append({"name": name, "state": state})
        self.db.execute(
            "INSERT OR REPLACE INTO work_progress VALUES(?,?,?,?)", (ask["id"], job, dump(parts), now())
        )

    def request_for(self, data):
        ask = one(self.db, "SELECT * FROM asks WHERE id=?", val(data, "ask"))
        require(ask and self.me in (ask["owner"], ask["sender"]))
        self.room(ask["room"])
        require(ask["version"] == data.get("version"), "这条请求的状态已经变化，请刷新。", 409)
        return ask

    def end_ask(self, ask, state, result=""):
        self.db.execute("DELETE FROM work_progress WHERE ask=?", (ask["id"],))
        self.db.execute(
            """UPDATE asks SET version=version+1,state=?,lease='',until=0,result=?,updated=?
                           WHERE id=?""",
            (state, result, now(), ask["id"]),
        )

    def op_handle(self, data):
        ask = self.request_for(data)
        action = pick(data, "action", ("accepted", "declined", "cancelled", "reply", "pending"))
        require(ask["state"] in ("queued", "pending", "accepted", "answering"), "请求已经处理。", 409)
        if action == "cancelled":
            require(ask["sender"] == self.me or ask["owner"] == self.me)
        else:
            require(ask["owner"] == self.me)
        result = ""
        if action in ("reply", "declined"):
            p = self.post(ask["post"])
            body = val(data, "body", 8000, action == "reply") or "这次暂时无法接下。"
            result = self.emit(p["room"], p["topic"], "text", body, {}, p["id"])
            if action == "reply":
                action = "published"
        self.end_ask(ask, action, result)
        return {"post": result, "version": ask["version"] + 1}

    def op_claim(self, data):
        ask = self.request_for(data)
        require(self.me == ask["owner"] and self.policy(ask["room"], self.user) == "auto")
        require(
            ask["kind"] == "question"
            and (ask["state"] == "queued" or (ask["state"] == "answering" and ask["until"] < now())),
            "已由其他设备接手。",
            409,
        )
        lease = uid()
        self.db.execute(
            "UPDATE asks SET state='answering',lease=?,until=?,version=version+1 WHERE id=?",
            (lease, now() + 180000, ask["id"]),
        )
        return {"lease": lease, "version": ask["version"] + 1}

    def op_answer(self, data):
        ask = self.request_for(data)
        rid = ask["room"]
        require(self.me == ask["owner"] and self.policy(rid, self.user) == "auto")
        require(
            ask["state"] == "answering" and ask["lease"] == val(data, "lease") and ask["until"] >= now(),
            "回答已超时或被接管。",
            409,
        )
        p = self.post(ask["post"])
        require(ask["sender"] in self.seats(rid))
        if data.get("pending"):
            self.end_ask(ask, "pending")
            return
        refs = choices(data, "refs", 10)
        for ref in refs:
            source = self.post(ref)
            require(source["room"] == rid and not source["meta"].get("restricted"))
        meta = {"refs": refs, "basis": val(data, "basis", 256)}
        if data.get("restricted"):
            recipients = choices(data, "audience")
            require(set(recipients) == set(self.seats(rid)), "群成员已变更，已停止发布。", 409)
            if "since" in data:
                require(data["since"] == self.seat_dates(rid), "群成员已变更，已停止发布。", 409)
            meta.update(restricted=True, audience=recipients)
        result = self.emit(
            rid, p["topic"], "answer", val(data, "body", 12000, True), meta, p["id"], self.user["bot"]
        )
        self.end_ask(ask, "published", result)
        return {"post": result}

    def op_digest(self, data):
        rid, tid, _ = self.context(data)
        require(self.policy(rid, self.user) == "auto")
        recipients = choices(data, "audience")
        require(set(recipients) == set(self.seats(rid)), "群成员已变更，已停止发布。", 409)
        if "since" in data:
            require(data["since"] == self.seat_dates(rid), "群成员已变更，已停止发布。", 409)
        meta = {"restricted": True, "audience": recipients, "basis": val(data, "basis", 200, True)}
        return {"post": self.emit(rid, tid, "answer", val(data, "body", 4000, True), meta, "", self.user["bot"])}
