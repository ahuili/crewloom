import base64
import io
import re
import wave
from pathlib import Path

from .base import Problem, dump, now, number, one, pick, require, rows, uid, val
from .chat import bytes_from, category
from .groups import DAY


def duration(wav):
    try:
        with wave.open(io.BytesIO(wav), "rb") as fp:
            require(
                (fp.getnchannels(), fp.getsampwidth(), fp.getframerate()) == (1, 2, 16000),
                "请使用 16 kHz 单声道录音。",
                400,
            )
            frames = fp.getnframes()
            require(0 < frames <= 16000 * 40 and len(fp.readframes(frames)) == frames * 2, "音频片段不完整。", 400)
            return max(1, round(frames / 16))
    except (wave.Error, EOFError, ValueError):
        raise Problem("音频格式无效。")


def timecode(part):
    minutes, seconds = divmod(part["offset"] // 1000, 60)
    return f"[{minutes:02}:{seconds:02}]"


def minutes(parts):
    text = [p for p in parts if p["body"]]
    if not text:
        return "录音已保存。可在回听时补充发言或重新转写。"
    picks = [
        p
        for p in text
        if re.search(
            r"决定|同意|确认|建议|下[一周]|需要|负责|但是|暂缓|不要|未通过|有误|风险|验收|计划|问题", p["body"]
        )
    ]
    distinct = {}
    for part in picks or text:
        distinct.setdefault(part["body"].strip(), part)
    sample = list(distinct.values())[-8:]
    return "讨论摘录 · 待确认\n" + "\n".join(f"· {p['speaker']}　{p['body'][:240]} {timecode(p)}" for p in sample)


class Meetings:
    def meeting(self, data, active=False):
        item = one(self.db, "SELECT * FROM meetings WHERE id=?", val(data, "meeting"))
        require(item and (not item["expires"] or item["expires"] > now()), "会议已删除或到期。", 404)
        self.room(item["room"])
        if active:
            require(
                not item["ended"] and item["epoch"] == data.get("epoch"), "录音端或会议状态已变，请刷新。", 409
            )
        return item

    def rolling(self, mid):
        return one(self.db, "SELECT body,updated FROM live_minutes WHERE meeting=?", mid)

    def op_liveMinutes(self, data):
        item = self.meeting(data, True)
        require(item["state"] == "recording" and self.me == item["recorder"])
        # A model may still be finishing a summary when a newer audio fragment arrives.
        # Keep it only if its entire source prefix was left intact.
        length = number(data, "count", 100000, 1)
        parts = self.parts(item["id"])[:length]
        require(
            len(parts) == length and max(p["changed"] for p in parts) == data.get("stamp"),
            "发言有更正，稍后会按新内容重新生成。",
            409,
        )
        self.db.execute(
            "INSERT OR REPLACE INTO live_minutes VALUES(?,?,?)", (item["id"], val(data, "body", 1800, True), now())
        )

    def op_meet(self, data):
        rid, tid, _ = self.context(data)
        room = self.room(rid)
        require(
            not one(self.db, "SELECT 1 FROM meetings WHERE room=? AND ended=0", rid),
            "群里已有一场会议，请加入。",
            409,
        )
        mid = uid()
        source = val(data, "source")
        if source:
            post = self.post(source)
            require(post["room"] == rid and post["topic"] == tid and post["meta"].get("file"))
            require(category(post["meta"]["name"]) == "音视频", "请选择录音或视频文件。", 400)
            require(
                not one(self.db, "SELECT 1 FROM meetings WHERE source=?", source),
                "这份文件已有纪要，请直接查看。",
                409,
            )
        recording = bool(source or data.get("record") or room["recording"] == "auto")
        if recording:
            require(data.get("consent") is True, "请确认已告知参会人并取得同意。", 409)
        self.db.execute(
            "INSERT INTO meetings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mid,
                rid,
                tid,
                self.me,
                self.me if recording else "",
                1,
                "recording" if recording else "waiting",
                now(),
                0,
                0,
                "",
                now(),
                source,
            ),
        )
        return {"meeting": mid, "epoch": 1, "recording": recording}

    def op_meetingControl(self, data):
        item = self.meeting(data, True)
        room = self.room(item["room"])
        mid = item["id"]
        action = pick(data, "action", ("record", "pause", "end", "heartbeat"))
        recorder = item["recorder"] == self.me
        manager = self.me in (item["host"], room["owner"], item["recorder"])
        if action == "heartbeat":
            require(recorder and item["state"] == "recording")
            self.db.execute("UPDATE meetings SET heartbeat=? WHERE id=?", (now(), mid))
            return
        if action == "record":
            require(item["source"] == val(data, "source"), "录音来源已变化，请从原件继续。", 409)
            if item["source"]:
                self.post(item["source"])
                require(self.elapsed(mid) == data.get("offset"), "已有新的转写片段，请从最新进度继续。", 409)
            require(data.get("consent") is True, "请先取得参会人同意。", 409)
            require(
                manager or item["state"] != "recording" or now() - item["heartbeat"] > 45000,
                "正在另一台电脑录制，请让录制人暂停后再接管。",
                409,
            )
            self.db.execute(
                "UPDATE meetings SET state='recording',epoch=epoch+1,recorder=?,heartbeat=? WHERE id=?",
                (self.me, now(), mid),
            )
        elif action == "pause":
            self.db.execute("UPDATE meetings SET state='paused',epoch=epoch+1 WHERE id=?", (mid,))
        else:
            require(manager or now() - item["heartbeat"] > 120000)
            parts = self.parts(mid)
            source = item["source"]
            subject = Path(self.post(source)["meta"]["name"]).stem[:110] if source else room["name"]
            title = "会议纪要 · " + subject
            # The next meeting is a separate record, not a replacement for this one's transcript.
            meta = {"title": title, "family": mid, "version": 1, "previous": ""}
            meta.update(
                meeting=mid,
                category="会议记录",
                duration=sum(p["duration"] for p in parts),
                stamp=max((p["changed"] for p in parts), default=0),
            )
            generating = data.get("generate") is True and any(p["body"] for p in parts)
            meta["summaryState"] = "generating" if generating else "excerpts"
            pid = self.emit(item["room"], item["topic"], "report", minutes(parts), meta, source)
            self.db.execute(
                "UPDATE meetings SET state='ended',ended=?,epoch=epoch+1,expires=?,report=? WHERE id=?",
                (now(), now() + room["keep"] * DAY, pid, mid),
            )
            self.db.execute("DELETE FROM live_minutes WHERE meeting=?", (mid,))
            return {"post": pid, "meeting": mid}
        return {"meeting": mid, "epoch": item["epoch"] + 1}

    def elapsed(self, mid):
        return one(
            self.db, "SELECT coalesce(max(offset+duration),0) AS elapsed FROM segments WHERE meeting=?", mid
        )["elapsed"]

    def op_segment(self, data):
        item = self.meeting(data, True)
        mid = item["id"]
        audio = b""
        length = 0
        if data.get("bytes"):
            require(item["state"] == "recording" and item["recorder"] == self.me)
            audio = bytes_from(data, 1400000)
            length = duration(audio)
        body = val(data, "body", 4000, not audio)
        offset = self.elapsed(mid)
        sid = uid()
        speaker = val(data, "speaker", 50) or ("现场" if audio else self.user["name"])
        stamp = self.next_stamp(mid)
        engine = pick(data, "engine", ("qwen", "local", "manual", ""), "") if audio else "manual"
        self.db.execute(
            """INSERT INTO segments(id,meeting,speaker,body,raw,offset,duration,wave,author,changed,engine)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                sid,
                mid,
                speaker,
                body,
                val(data, "raw", 4000) or body,
                offset,
                length,
                audio,
                self.me,
                stamp,
                engine,
            ),
        )
        if audio:
            self.db.execute("UPDATE meetings SET heartbeat=? WHERE id=?", (now(), mid))
        return {"segment": sid, "offset": offset}

    def next_stamp(self, mid):
        last = one(self.db, "SELECT coalesce(max(changed),0) AS last FROM segments WHERE meeting=?", mid)
        return max(now(), last["last"] + 1)

    def op_editSegment(self, data):
        item = self.meeting(data)
        seg = one(
            self.db,
            "SELECT author,changed,speaker,duration FROM segments WHERE meeting=? AND id=?",
            item["id"],
            val(data, "segment"),
        )
        require(
            seg and self.me in (seg["author"], item["host"], item["recorder"], self.room(item["room"])["owner"])
        )
        require(seg["changed"] == data.get("changed"), "发言已被更新。", 409)
        speaker = val(data, "speaker", 50, True)
        stamp = self.next_stamp(item["id"])
        self.db.execute(
            "UPDATE segments SET speaker=?,body=?,changed=? WHERE id=?",
            (speaker, val(data, "body", 4000), stamp, data["segment"]),
        )
        # A numbered voice is only meaningful for the same recorder in this meeting.
        # Update the exact selection, and roll back all of it if any line has been edited.
        also = data.get("also", [])
        require(isinstance(also, list) and len(also) <= 10000, "请选择要一起更名的发言。", 400)
        for part in also:
            require(isinstance(part, dict) and seg["duration"] and speaker != seg["speaker"])
            stamp += 1
            changed = self.db.execute(
                """UPDATE segments SET speaker=?,changed=? WHERE meeting=? AND id=?
                      AND changed=? AND speaker=? AND author=? AND duration>0""",
                (speaker, stamp, item["id"], val(part, "id"), part.get("changed"), seg["speaker"], seg["author"]),
            )
            require(changed.rowcount == 1, "其他发言已有更正，请重新打开记录。", 409)
        self.db.execute("DELETE FROM live_minutes WHERE meeting=?", (item["id"],))
        if item["report"]:
            self.update_minutes(item, {}, reset=True)

    def parts(self, mid):
        return rows(
            self.db,
            """SELECT id,meeting,speaker,body,raw,offset,duration,author,changed,engine FROM segments
                                WHERE meeting=? ORDER BY offset,rowid""",
            mid,
        )

    def op_transcript(self, data):
        m = self.meeting(data)
        m["live"] = self.rolling(m["id"])
        return {"meeting": m, "parts": self.parts(m["id"])}

    def op_audio(self, data):
        m = self.meeting(data)
        seg = one(self.db, "SELECT wave FROM segments WHERE meeting=? AND id=?", m["id"], val(data, "segment"))
        require(seg and seg["wave"], "这一段只有文字。", 404)
        return {"bytes": base64.b64encode(seg["wave"]).decode()}

    def update_minutes(self, item, data, reset=False):
        p = self.post(item["report"])
        parts = self.parts(item["id"])
        stamp = max((part["changed"] for part in parts), default=0)
        if not reset:
            require(data.get("stamp") == stamp, "发言已更正，请根据新记录重新生成。", 409)
        body = minutes(parts) if reset else val(data, "body", 24000, True)
        p["meta"].update(
            stamp=stamp, generated=not reset, revised=now(), summaryState="revised" if reset else "ready"
        )
        self.db.execute("UPDATE posts SET body=?,meta=? WHERE id=?", (body, dump(p["meta"]), p["id"]))

    def op_minutes(self, data):
        item = self.meeting(data)
        require(
            item["report"]
            and self.me
            in (
                item["host"],
                item["recorder"],
                self.room(item["room"])["owner"],
                self.post(item["report"])["author"],
            )
        )
        self.update_minutes(item, data)

    def op_minutesFailed(self, data):
        item = self.meeting(data)
        report = self.post(item["report"])
        require(self.me == report["author"])
        if report["meta"].get("summaryState") == "generating":
            report["meta"].update(summaryState="failed", revised=now())
            self.db.execute("UPDATE posts SET meta=? WHERE id=?", (dump(report["meta"]), report["id"]))

    def op_deleteMeeting(self, data):
        item = self.meeting(data)
        require(item["host"] == self.me or self.room(item["room"])["owner"] == self.me)
        if item["report"]:
            self.retract(item["report"])
        self.db.execute("DELETE FROM meetings WHERE id=?", (item["id"],))
