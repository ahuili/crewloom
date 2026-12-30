import json
import re
import secrets

from .base import (
    choices,
    digest,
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
from .feedback import release_lost_owners, retire_subscriptions

DAY = 86400000


def profile(data):
    name = val(data, "name", 36, True)
    bot = val(data, "bot", 36) or name + "助手"
    require(not re.search(r"[@＠\s]", bot) and name != bot, "请给搭档取一个不同的名字，避免空格和 @。", 400)
    return name, bot, val(data, "role", 32), pick(data, "mode", ("auto", "manual", "off"), "auto")


class Groups:
    def team(self, tid):
        row = one(
            self.db,
            """SELECT t.* FROM teams t JOIN members m ON t.id=m.team
                            WHERE t.id=? AND m.user=?""",
            tid,
            self.me,
        )
        require(row)
        return row

    def room(self, rid, manage=False):
        row = one(
            self.db,
            """SELECT r.* FROM rooms r JOIN seats s ON r.id=s.room
                            WHERE r.id=? AND s.user=?""",
            rid,
            self.me,
        )
        require(row, "你已不在这个项目群，或项目群不存在。")
        if manage:
            require(
                row["owner"] == self.me or self.team(row["team"])["owner"] == self.me,
                "需要项目群或团队负责人操作。",
            )
        return row

    def seats(self, rid):
        return [r[0] for r in self.db.execute("SELECT user FROM seats WHERE room=? ORDER BY joined", (rid,))]

    def seat_dates(self, rid):
        return dict(self.db.execute("SELECT user,joined FROM seats WHERE room=?", (rid,)))

    def topic(self, rid, tid):
        self.room(rid)
        row = one(
            self.db,
            """SELECT t.* FROM topics t JOIN links l ON t.id=l.topic
                             WHERE l.room=? AND t.id=?""",
            rid,
            tid,
        )
        require(row, "这项需求和当前群没有关联。")
        return unpack(row, "products", "repos")

    def op_profile(self, data):
        values = profile(data)
        require(
            not one(self.db, "SELECT id FROM users WHERE bot=? AND id!=?", values[1], self.me),
            "这个搭档名字已有人使用。",
            409,
        )
        self.db.execute("UPDATE users SET name=?,bot=?,role=?,mode=? WHERE id=?", (*values, self.me))
        if values[3] != "auto":
            self.db.execute(
                "UPDATE asks SET state='pending',lease='',until=0,version=version+1 WHERE owner=? AND state IN ('queued','answering')",
                (self.me,),
            )
        return {"id": self.me}

    def op_policy(self, data):
        rid = self.room(val(data, "room"))["id"]
        mode = pick(data, "mode", ("auto", "manual", "off"))
        self.db.execute("INSERT OR REPLACE INTO permissions VALUES(?,?,?)", (rid, self.me, mode))
        if mode != "auto":
            self.db.execute(
                "UPDATE asks SET state='pending',lease='',until=0,version=version+1 WHERE room=? AND owner=? AND state IN ('queued','answering')",
                (rid, self.me),
            )

    def op_team(self, data):
        tid = uid()
        name = val(data, "name", 60, True)
        self.db.execute("INSERT INTO teams VALUES(?,?,?,?)", (tid, name, self.me, now()))
        self.db.execute("INSERT INTO members VALUES(?,?,?)", (tid, self.me, now()))
        return self.op_room(
            {
                "team": tid,
                "name": val(data, "first", 60) or "项目讨论",
                "goal": val(data, "goal", 1000),
                "products": choices(data, "products"),
            }
        )

    def op_invite(self, data):
        team = self.team(val(data, "team"))
        rooms = choices(data, "rooms")
        require(rooms or team["owner"] == self.me)
        for rid in rooms:
            require(self.room(rid, True)["team"] == team["id"])
        code = secrets.token_urlsafe(24)
        expires = now() + 2 * DAY
        self.db.execute(
            "INSERT INTO invites VALUES(?,?,?,?,?,NULL)", (digest(code), team["id"], dump(rooms), self.me, expires)
        )
        return {"code": code, "expires": expires}

    def op_revokeInvite(self, data):
        token = val(data, "hash")
        self.db.execute("DELETE FROM invites WHERE hash=? AND owner=?", (token, self.me))

    def op_join(self, data):
        code = digest(val(data, "code", 80, True))
        inv = one(self.db, "SELECT * FROM invites WHERE hash=? AND expires>? AND used IS NULL", code, now())
        require(inv, "邀请已使用、被撤销或超过 48 小时。请让同事重新邀请。", 410)
        tid = inv["team"]
        require(inv["owner"] != self.me, "请把邀请码交给新同事。", 409)
        self.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,?)", (tid, self.me, now()))
        rooms = json.loads(inv["rooms"])
        for rid in rooms:
            require(one(self.db, "SELECT user FROM seats WHERE room=? AND user=?", rid, inv["owner"]))
            self.db.execute("INSERT OR IGNORE INTO seats VALUES(?,?,?)", (rid, self.me, now()))
        self.db.execute("UPDATE invites SET used=? WHERE hash=?", (self.me, code))
        return {"team": tid, "room": rooms[0] if rooms else ""}

    def remove_seat(self, rid, user):
        # A later invitation opens a new membership. Keep older private answers out of its history.
        restricted = rows(
            self.db, """SELECT id,meta FROM posts WHERE room=? AND json_extract(meta,'$.restricted')=1""", rid
        )
        for entry in restricted:
            meta = json.loads(entry["meta"])
            if user in meta["audience"]:
                meta["audience"].remove(user)
                self.db.execute("UPDATE posts SET meta=? WHERE id=?", (dump(meta), entry["id"]))
        self.db.execute("DELETE FROM seats WHERE room=? AND user=?", (rid, user))
        release_lost_owners(self.db, user)
        self.db.execute("DELETE FROM permissions WHERE room=? AND user=?", (rid, user))
        self.db.execute("DELETE FROM seen WHERE room=? AND user=?", (rid, user))
        self.db.execute(
            """UPDATE asks SET state='cancelled',lease='',until=0,version=version+1
                           WHERE room=? AND (sender=? OR owner=?) AND state NOT IN ('published','declined','cancelled')""",
            (rid, user, user),
        )
        self.db.execute(
            "UPDATE meetings SET state='paused',epoch=epoch+1,recorder='' WHERE room=? AND recorder=? AND ended=0",
            (rid, user),
        )
        self.db.execute("UPDATE invites SET expires=0 WHERE owner=? AND rooms LIKE ?", (user, "%" + rid + "%"))

    def op_removeMember(self, data):
        team = self.team(val(data, "team"))
        user = val(data, "user")
        require(user == self.me or self.me == team["owner"])
        require(user != team["owner"], "团队负责人需要先转让团队。", 409)
        for r in rows(
            self.db,
            """SELECT r.* FROM rooms r JOIN seats s ON r.id=s.room
                                  WHERE r.team=? AND s.user=?""",
            team["id"],
            user,
        ):
            if r["owner"] == user:
                others = [x for x in self.seats(r["id"]) if x != user]
                require(others, "请先为自己单独管理的群添加一位成员并转让。", 409)
                self.db.execute("UPDATE rooms SET owner=? WHERE id=?", (others[0], r["id"]))
            self.remove_seat(r["id"], user)
        self.db.execute("DELETE FROM members WHERE team=? AND user=?", (team["id"], user))
        self.db.execute("DELETE FROM invites WHERE team=? AND owner=?", (team["id"], user))

    def op_transfer(self, data):
        user = val(data, "user")
        rid = val(data, "room")
        if rid:
            self.room(rid, True)
            require(user in self.seats(rid))
            self.db.execute("UPDATE rooms SET owner=? WHERE id=?", (user, rid))
        else:
            team = self.team(val(data, "team"))
            require(
                team["owner"] == self.me
                and one(self.db, "SELECT 1 FROM members WHERE team=? AND user=?", team["id"], user)
            )
            self.db.execute("UPDATE teams SET owner=? WHERE id=?", (user, team["id"]))

    def set_seats(self, room, people):
        existing = set(self.seats(room["id"]))
        wanted = set(people) | {room["owner"]}
        for user in wanted - existing:
            require(one(self.db, "SELECT user FROM members WHERE team=? AND user=?", room["team"], user))
            self.db.execute("INSERT INTO seats VALUES(?,?,?)", (room["id"], user, now()))
        for user in existing - wanted:
            self.remove_seat(room["id"], user)

    def op_room(self, data):
        team = self.team(val(data, "team"))
        rid = uid()
        title = val(data, "name", 60, True)
        goal = val(data, "goal", 1000)
        self.db.execute(
            "INSERT INTO rooms(id,team,name,goal,owner,created) VALUES(?,?,?,?,?,?)",
            (rid, team["id"], title, goal, self.me, now()),
        )
        self.set_seats({"id": rid, "team": team["id"], "owner": self.me}, choices(data, "people"))
        return self.op_topic({**data, "room": rid, "title": val(data, "title", 100) or title})

    def op_roomSettings(self, data):
        room = self.room(val(data, "room"), True)
        rid = room["id"]
        name = val(data, "name", 60, True)
        recording = pick(data, "recording", ("manual", "auto"), "manual")
        keep = number(data, "keep", 3650, 1, 30)
        require(
            sorted(choices(data, "previous")) == sorted(self.seats(rid)), "成员已更改，请重新打开群设置。", 409
        )
        self.db.execute(
            "UPDATE rooms SET name=?,goal=?,recording=?,keep=? WHERE id=?",
            (name, val(data, "goal", 1000), recording, keep, rid),
        )
        self.set_seats(room, choices(data, "people"))

    def op_leaveRoom(self, data):
        room = self.room(val(data, "room"))
        require(room["owner"] != self.me, "请先转让项目群。", 409)
        self.remove_seat(room["id"], self.me)

    def resource_names(self, team, kind, data):
        names = []
        for name in choices(data, kind, 32):
            self.db.execute("INSERT OR IGNORE INTO resources VALUES(?,?,?,?)", (uid(), team, kind, name))
            res = one(self.db, "SELECT name FROM resources WHERE team=? AND kind=? AND name=?", team, kind, name)
            if res["name"] not in names:
                names.append(res["name"])
        return names

    def op_topic(self, data):
        rid = val(data, "room")
        room = self.room(rid)
        team = room["team"]
        tid = val(data, "link")
        if tid:
            self.room(rid, True)
            require(self.topic(val(data, "sourceRoom"), tid)["team"] == team)
        else:
            tid = uid()
            parent = val(data, "parent")
            if parent:
                self.topic(rid, parent)
            products = self.resource_names(team, "products", data)
            repos = self.resource_names(team, "repos", data)
            self.db.execute(
                "INSERT INTO topics VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    tid,
                    team,
                    val(data, "title", 100, True),
                    dump(products),
                    dump(repos),
                    parent,
                    self.me,
                    now(),
                    now(),
                ),
            )
        self.db.execute("INSERT OR IGNORE INTO links VALUES(?,?)", (rid, tid))
        return {"team": team, "room": rid, "topic": tid}

    def op_updateTopic(self, data):
        rid, tid = val(data, "room"), val(data, "topic")
        topic = self.topic(rid, tid)
        if topic["owner"] != self.me:
            self.room(rid, True)
        require(topic["changed"] == data.get("changed"), "需求已有更新，请重新确认。", 409)
        products = self.resource_names(topic["team"], "products", data)
        repos = self.resource_names(topic["team"], "repos", data)
        self.db.execute(
            "UPDATE topics SET title=?,products=?,repos=?,changed=? WHERE id=?",
            (val(data, "title", 100, True), dump(products), dump(repos), max(now(), topic["changed"] + 1), tid),
        )
        retire_subscriptions(self.db, tid)
        return {"topic": tid}

    def move_group(self, data):
        rid, tid = val(data, "room"), val(data, "topic")
        self.room(rid, True)
        self.topic(rid, tid)
        selected = set(choices(data, "posts", 1000))
        linked = {}
        family = {}
        messages = rows(
            self.db,
            """SELECT id,reply,json_extract(meta,'$.family') AS family,
                         json_extract(meta,'$.replaces') AS replaces FROM posts WHERE room=? AND removed=0""",
            rid,
        )
        for p in messages:
            pid = p["id"]
            linked.setdefault(pid, set())
            previous = family.setdefault(p["family"], pid) if p["family"] else ""
            for target in (p["reply"], p["replaces"], previous):
                if target and target != pid:
                    linked[pid].add(target)
                    linked.setdefault(target, set()).add(pid)
        visible = {p["id"] for p in messages}
        require(selected and selected <= visible, "原消息已变化，请重新选择。", 409)
        pending = list(selected)
        while pending:
            more = (linked[pending.pop()] & visible) - selected
            selected.update(more)
            pending.extend(more)
        return sorted(selected)

    def op_movePlan(self, data):
        ids = self.move_group(data)
        return {"count": len(ids), "version": digest(dump(ids))}

    def op_move(self, data):
        ids = self.move_group(data)
        if data.get("version"):
            require(data["version"] == digest(dump(ids)), "关联消息有变化，请重新选择。", 409)
        tid = data["topic"]
        placeholders = dump(ids)
        self.db.execute(
            "UPDATE posts SET topic=? WHERE id IN (SELECT value FROM json_each(?))", (tid, placeholders)
        )
        self.db.execute(
            """UPDATE meetings SET topic=? WHERE room=? AND (report IN (SELECT value FROM json_each(?))
                         OR source IN (SELECT value FROM json_each(?)))""",
            (tid, data["room"], placeholders, placeholders),
        )
        return {"topic": tid, "count": len(ids)}

    def op_seen(self, data):
        rid = self.room(val(data, "room"))["id"]
        seq = number(data, "seq", 2**53)
        require(one(self.db, "SELECT 1 FROM posts WHERE seq=? AND room=?", seq, rid))
        self.db.execute(
            """INSERT INTO seen VALUES(?,?,?) ON CONFLICT(room,user)
                           DO UPDATE SET seq=max(seq,excluded.seq)""",
            (rid, self.me, seq),
        )
