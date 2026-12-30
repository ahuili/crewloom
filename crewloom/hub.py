"""The shared service never imports a shell runner, the model client or personal sources."""

import hashlib
import hmac
import json
import re
import secrets
import threading
from pathlib import Path

from .base import (
    Problem,
    Store,
    check_id,
    digest,
    dump,
    now,
    number,
    one,
    require,
    rows,
    uid,
    unpack,
    val,
)
from .chat import Chat
from .feedback import (
    Feedback,
    migrate_bug_scopes,
    release_lost_owners,
    retire_subscriptions,
)
from .groups import DAY, Groups, profile
from .meetings import Meetings

READ_ONLY = {"sync", "get", "search", "history", "readChunk", "audio", "transcript", "who", "movePlan"}
NO_REFRESH = {"upload", "chunk", "seen"}


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600000).hex()


class Account(Groups, Chat, Feedback, Meetings):
    def __init__(self, db, user):
        self.db = db
        self.user = user
        self.me = user["id"]

    def op_who(self, data):
        return {"user": self.user}

    def visible(self, p):
        meta = p["meta"]
        if meta.get("restricted") and self.me not in meta["audience"]:
            p.update(body="", meta={}, removed=1)
        else:
            meta.pop("audience", None)
        return p

    def posts(self, sql, *args):
        return [self.visible(unpack(p, "meta")) for p in rows(self.db, sql, *args)]

    def op_get(self, data):
        return self.visible(self.post(val(data, "post")))

    def op_search(self, data):
        text = val(data, "query", 200, True)
        team_id = val(data, "team", 80)
        if team_id:
            require(
                one(self.db, "SELECT 1 FROM members WHERE team=? AND user=?", team_id, self.me),
                "当前账号不在该团队。",
            )
            room_sql = "room IN (SELECT id FROM rooms WHERE team=? AND id IN (SELECT room FROM seats WHERE user=?))"
            meeting_sql = "m.room IN (SELECT id FROM rooms WHERE team=? AND id IN (SELECT room FROM seats WHERE user=?))"
            room_args = (team_id, self.me)
        else:
            rid = self.room(val(data, "room"))["id"]
            room_sql = "room=?"
            meeting_sql = "m.room=?"
            room_args = (rid,)
        values = self.posts(
            """SELECT * FROM posts WHERE """
            + room_sql
            + """ AND removed=0 AND
            (instr(lower(body), lower(?)) OR instr(lower(json_extract(meta,'$.title')), lower(?)) OR
             instr(lower(json_extract(meta,'$.label')), lower(?)) OR instr(lower(json_extract(meta,'$.category')), lower(?)) OR
             instr(lower(json_extract(meta,'$.summary')), lower(?)) OR instr(lower(json_extract(meta,'$.quote')), lower(?)))
            ORDER BY seq DESC LIMIT 100""",
            *room_args,
            text,
            text,
            text,
            text,
            text,
            text,
        )
        moments = rows(
            self.db,
            """SELECT s.id, s.meeting, m.room, s.speaker, s.offset, s.duration, s.body, m.started, m.topic
                        FROM meetings m JOIN segments s ON m.id=s.meeting
                        WHERE """
            + meeting_sql
            + """ AND m.ended>0 AND (m.expires=0 OR m.expires>?)
                        AND (instr(lower(s.body),lower(?)) OR instr(lower(s.speaker),lower(?)))
                        ORDER BY m.started DESC,s.offset LIMIT 50""",
            *room_args,
            now(),
            text,
            text,
        )
        return {"posts": [p for p in values if not p["removed"]], "moments": moments}

    def op_history(self, data):
        rid = self.room(val(data, "room"))["id"]
        before = number(data, "before", 2**53, 1, 2**53)
        posts = self.posts("SELECT * FROM posts WHERE room=? AND seq<? ORDER BY seq DESC LIMIT 150", rid, before)
        return {"posts": list(reversed(posts))}

    def op_sync(self, data):
        revision = one(self.db, "SELECT revision FROM clock")["revision"]
        if data.get("revision") == revision:
            return {"revision": revision}
        teams = rows(
            self.db,
            """SELECT t.* FROM teams t JOIN members m ON t.id=m.team WHERE m.user=? ORDER BY m.joined,t.rowid""",
            self.me,
        )
        people = rows(
            self.db,
            """SELECT DISTINCT u.id,u.name,u.bot,u.role,u.mode FROM users u
                   LEFT JOIN members m ON m.user=u.id WHERE u.id=? OR m.team IN (SELECT team FROM members WHERE user=?)
                   OR u.id IN (SELECT DISTINCT p.author FROM posts p JOIN seats s ON s.room=p.room WHERE s.user=?)""",
            self.me,
            self.me,
            self.me,
        )
        for t in teams:
            t["members"] = [
                r[0] for r in self.db.execute("SELECT user FROM members WHERE team=? ORDER BY joined", (t["id"],))
            ]
        rooms = rows(
            self.db,
            """SELECT r.*,s.joined,coalesce(v.seq,0) AS seen FROM rooms r JOIN seats s ON r.id=s.room
                       LEFT JOIN seen v ON v.room=r.id AND v.user=s.user WHERE s.user=? ORDER BY r.created,r.rowid""",
            self.me,
        )
        visible_names = set()
        topics = rows(
            self.db,
            """SELECT DISTINCT t.* FROM topics t JOIN links l ON t.id=l.topic JOIN seats s ON s.room=l.room
                                 WHERE s.user=? ORDER BY t.created,t.rowid""",
            self.me,
        )
        for t in topics:
            unpack(t, "products", "repos")
            for kind in ("products", "repos"):
                visible_names.update((t["team"], kind, n) for n in t[kind])
        resources = [
            r
            for r in rows(
                self.db,
                """SELECT * FROM resources WHERE team IN
                     (SELECT team FROM members WHERE user=?)""",
                self.me,
            )
            if (r["team"], r["kind"], r["name"]) in visible_names
        ]
        posts = []
        history_room = val(data, "historyRoom")
        history_from = number(data, "historyFrom", 2**53)
        for r in rooms:
            rid = r["id"]
            lower = history_from if history_room == rid and history_from else 2**53
            r["members"] = self.seats(rid)
            r["since"] = self.seat_dates(rid)
            r["policies"] = {
                p["user"]: p["policy"] for p in rows(self.db, "SELECT * FROM permissions WHERE room=?", rid)
            }
            r["topics"] = [
                x[0] for x in self.db.execute("SELECT topic FROM links WHERE room=? ORDER BY rowid", (rid,))
            ]
            r["subscriptions"] = [
                x[0] for x in self.db.execute("SELECT product FROM subscriptions WHERE room=?", (rid,))
            ]
            recent = self.posts(
                """SELECT * FROM posts WHERE room=? AND (seq>=? OR seq IN
                (SELECT seq FROM posts WHERE room=? ORDER BY seq DESC LIMIT 150) OR
                (seq>? AND removed=0 AND EXISTS(SELECT 1 FROM json_each(meta,'$.mentions') WHERE value=?)) OR
                id IN (SELECT post FROM evidence WHERE room=?) OR
                (removed=0 AND (kind NOT IN ('text','answer','import','observation') OR id IN
                (SELECT post FROM asks WHERE room=? AND state NOT IN ('published','cancelled','declined')))))
                ORDER BY seq""",
                rid,
                lower,
                rid,
                r["seen"],
                self.me,
                rid,
                rid,
            )
            r["count"] = one(self.db, "SELECT count(*) AS n FROM posts WHERE room=?", rid)["n"]
            posts.extend(recent)
        asks = rows(
            self.db,
            """SELECT a.id,a.room,a.post,a.sender,a.owner,a.state,a.kind,a.version,a.until,a.updated,a.result,
                  w.parts,w.updated AS progressAt FROM asks a JOIN seats s ON a.room=s.room
                  LEFT JOIN work_progress w ON a.id=w.ask AND a.state='accepted'
                  WHERE s.user=? ORDER BY a.updated DESC""",
            self.me,
        )
        for ask in asks:
            ask["parts"] = json.loads(ask["parts"]) if ask.get("parts") else []
        bugs = rows(
            self.db,
            """SELECT DISTINCT b.* FROM bugs b JOIN evidence e ON b.id=e.bug JOIN seats s ON s.room=e.room
                            WHERE s.user=? ORDER BY b.updated DESC""",
            self.me,
        )
        visible_rooms = {r["id"] for r in rooms}
        for b in bugs:
            unpack(b, "detail")
            b["detail"] = self.visible_bug_detail(b, visible_rooms)
            b["sources"] = rows(
                self.db,
                """SELECT e.* FROM evidence e JOIN seats s ON s.room=e.room
                                           WHERE e.bug=? AND s.user=?""",
                b["id"],
                self.me,
            )
        meetings = rows(
            self.db,
            """SELECT m.* FROM meetings m JOIN seats s ON m.room=s.room
                  WHERE s.user=? AND (m.expires=0 OR m.expires>?) ORDER BY m.started DESC""",
            self.me,
            now(),
        )
        for m in meetings:
            if not m["ended"]:
                m["parts"] = self.parts(m["id"])
                m["live"] = self.rolling(m["id"])
        invites = rows(
            self.db,
            "SELECT hash,team,rooms,expires FROM invites WHERE owner=? AND used IS NULL AND expires>?",
            self.me,
            now(),
        )
        return {
            "revision": revision,
            "user": self.user,
            "teams": teams,
            "people": people,
            "rooms": rooms,
            "topics": topics,
            "resources": resources,
            "posts": posts,
            "asks": asks,
            "bugs": bugs,
            "meetings": meetings,
            "invites": [unpack(i, "rooms") for i in invites],
            "time": now(),
        }


class Hub(Store):
    def __init__(self, path):
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf8")
        super().__init__(path, schema)
        with self.connect(True) as db:
            # Earlier builds allowed only one recipient per message. Preserve open requests and leases.
            previous = one(db, "SELECT sql FROM sqlite_master WHERE type='table' AND name='asks'")
            if "post TEXT UNIQUE" in previous["sql"]:
                db.execute("DROP TABLE work_progress")
                db.execute("ALTER TABLE asks RENAME TO legacy_asks")
                for name in ("asks", "work_progress"):
                    offset = schema.index("CREATE TABLE IF NOT EXISTS " + name + "(")
                    db.execute(schema[offset : schema.index(";", offset)])
                db.execute("INSERT INTO asks SELECT * FROM legacy_asks")
                db.execute("DROP TABLE legacy_asks")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(segments)")}
            for name in ("raw", "engine"):
                if name not in columns:
                    db.execute(f"ALTER TABLE segments ADD COLUMN {name} TEXT DEFAULT ''")
            if "source" not in {row["name"] for row in db.execute("PRAGMA table_info(meetings)")}:
                db.execute("ALTER TABLE meetings ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_transcript ON meetings(source) WHERE source!=''")
            migrated = migrate_bug_scopes(db)
            retired = retire_subscriptions(db)
            released = release_lost_owners(db)
            if migrated or retired or released:
                db.execute("UPDATE clock SET revision=revision+1")
        self.failed = {}
        self.lock = threading.Lock()
        self.cleanup()

    def cleanup(self):
        with self.connect(True) as db:
            db.execute("DELETE FROM sessions WHERE expires<?", (now(),))
            db.execute("DELETE FROM invites WHERE expires<?", (now(),))
            db.execute("DELETE FROM receipts WHERE created<?", (now() - 90 * DAY,))
            db.execute("DELETE FROM uploads WHERE post IS NULL AND created<?", (now() - DAY,))
            expired = rows(db, "SELECT * FROM meetings WHERE expires>0 AND expires<=?", now())
            for item in expired:
                if item["report"]:
                    Account(db, {"id": item["host"]}).retract(item["report"])
                db.execute("DELETE FROM meetings WHERE id=?", (item["id"],))
            if expired:
                db.execute("UPDATE clock SET revision=revision+1")

    def auth(self, action, data, remote=False):
        login = val(data, "login", 80, True).casefold()
        require(re.fullmatch(r"[\w.@+-]{2,80}", login), "账号至少两个字符，可用中英文、数字和 . @ + - _。", 400)
        password = val(data, "password", 256, True, False)
        require(len(password) >= 8, "密码至少 8 位。", 400)
        code = val(data, "code")
        with self.lock:
            self.failed = {k: v for k, v in self.failed.items() if v[0] > now()}
            until, attempts = self.failed.get(login, (now() + 60000, 0))
            require(attempts < 12, "尝试次数较多，请稍后再登录。", 429)
        with self.connect() as db:
            user = one(db, "SELECT * FROM users WHERE login=?", login)
            if action == "register" and remote:
                require(
                    code
                    and one(
                        db,
                        "SELECT 1 FROM invites WHERE hash=? AND used IS NULL AND expires>?",
                        digest(code),
                        now(),
                    ),
                    "在同事的团队服务上注册时需要有效邀请。",
                    403,
                )
        salt = user["salt"] if user else secrets.token_hex(20)
        verified = password_hash(password, salt)
        with self.connect(True) as db:
            if action == "register":
                require(
                    not user and not one(db, "SELECT id FROM users WHERE login=?", login),
                    "账号已注册，请登录。",
                    409,
                )
                values = profile(data)
                require(
                    not one(db, "SELECT id FROM users WHERE bot=?", values[1]), "搭档名字已被使用，请换一个。", 409
                )
                user_id = uid()
                db.execute(
                    "INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?)", (user_id, login, salt, verified, *values, now())
                )
            else:
                if not user or not hmac.compare_digest(verified, user["password"]):
                    with self.lock:
                        self.failed[login] = (until, attempts + 1)
                    raise Problem("账号或密码有误。", 401)
                user_id = user["id"]
            with self.lock:
                self.failed.pop(login, None)
            token = secrets.token_urlsafe(36)
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), user_id, now() + 30 * DAY))
            account = self.authenticate(db, token)
            location = {}
            if code:
                location = account.op_join({"code": code})
            elif action == "register" and val(data, "team"):
                location = account.op_team(
                    {"name": data["team"], "first": val(data, "first"), "goal": val(data, "goal", 1000)}
                )
            if code or action == "register":
                db.execute("UPDATE clock SET revision=revision+1")
            return {"token": token, "user": account.user, "location": location}

    @staticmethod
    def authenticate(db, token):
        user = one(
            db,
            """SELECT u.id,u.name,u.login,u.bot,u.role,u.mode,u.created FROM sessions s JOIN users u ON s.user=u.id
                          WHERE s.id=? AND s.expires>?""",
            digest(token),
            now(),
        )
        require(user, "登录已过期，请重新登录。", 401)
        return Account(db, user)

    def call(self, action, data, token="", remote=False):
        require(isinstance(action, str) and isinstance(data, dict), "请求格式有误。", 400)
        if action in ("register", "login"):
            return self.auth(action, data, remote)
        writing = action not in READ_ONLY
        with self.connect(writing) as db:
            account = self.authenticate(db, token)
            if action == "logout":
                db.execute("DELETE FROM sessions WHERE id=?", (digest(token),))
                return {}
            handler = getattr(account, "op_" + action, None)
            require(callable(handler), "不支持的操作。", 404)
            if not writing:
                return handler(data)
            heartbeat = action == "meetingControl" and data.get("action") == "heartbeat"
            tracked = action not in ("chunk", "seen", "claim", "invite") and not heartbeat
            if tracked:
                request = check_id(data.get("request"))
                fingerprint = digest(json.dumps(data, sort_keys=True, ensure_ascii=False))
                receipt = one(db, "SELECT * FROM receipts WHERE user=? AND request=?", account.me, request)
                if receipt:
                    require(
                        receipt["action"] == action and receipt["hash"] == fingerprint,
                        "请勿复用同一请求编号。",
                        409,
                    )
                    return json.loads(receipt["response"])
            result = handler(data) or {}
            if tracked:
                db.execute(
                    "INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                    (account.me, request, action, fingerprint, dump(result), now()),
                )
            if action not in NO_REFRESH and not heartbeat:
                db.execute("UPDATE clock SET revision=revision+1")
            return result
