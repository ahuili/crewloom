from .base import choices, dump, now, number, one, pick, require, rows, unpack, val


def migrate_bug_scopes(db):
    # Older records did not identify the room that supplied a repository or commit.
    # Freeze the possible origins before a split can remove a room from the evidence.
    legacy = rows(db, "SELECT id,detail FROM bugs WHERE json_type(detail,'$.sourceRooms') IS NULL")
    for bug in legacy:
        unpack(bug, "detail")
        origins = db.execute(
            """SELECT room FROM evidence WHERE bug=? UNION
               SELECT room FROM posts WHERE kind='bug' AND json_extract(meta,'$.bug')=?""",
            (bug["id"], bug["id"]),
        )
        rooms = [row[0] for row in origins]
        bug["detail"].update(sourceRooms=rooms, commitRooms=rooms)
        db.execute("UPDATE bugs SET detail=? WHERE id=?", (dump(bug["detail"]), bug["id"]))
    return len(legacy)


def retire_subscriptions(db, topic=""):
    return db.execute(
        """DELETE FROM subscriptions AS s WHERE (?='' OR s.topic=?) AND NOT EXISTS (
               SELECT 1 FROM links l JOIN topics t ON t.id=l.topic JOIN json_each(t.products) p
               WHERE l.room=s.room AND l.topic=s.topic AND p.value=s.product)""",
        (topic, topic),
    ).rowcount


def release_lost_owners(db, user=""):
    # Leaving one room only matters if the owner can no longer see the issue anywhere.
    return db.execute(
        """UPDATE bugs AS b SET owner='', updated=max(updated+1,?),
                  state=CASE WHEN state='working' THEN 'open' ELSE state END
           WHERE b.owner!='' AND (?='' OR b.owner=?) AND NOT EXISTS (
               SELECT 1 FROM evidence e JOIN seats s ON s.room=e.room
               WHERE e.bug=b.id AND s.user=b.owner)""",
        (now(), user, user),
    ).rowcount


class Feedback:
    def bug(self, bid):
        bug = one(
            self.db,
            """SELECT b.* FROM bugs b JOIN evidence e ON e.bug=b.id
                             JOIN seats s ON e.room=s.room WHERE b.id=? AND s.user=?""",
            bid,
            self.me,
        )
        require(bug, "你看不到这条反馈。")
        return unpack(bug, "detail")

    def can_view_bug_field(self, bug, origin, rooms=None):
        if rooms is None:
            rooms = {r[0] for r in self.db.execute("SELECT room FROM seats WHERE user=?", (self.me,))}
        required = bug["detail"].get(origin)
        return bool(required) and rooms.issuperset(required)

    def visible_bug_detail(self, bug, rooms):
        data = bug["detail"]
        links = self.can_view_bug_field(bug, "sourceRooms", rooms)
        commit = data.get("commit", "")
        return {
            "products": data.get("products", []) if links else [],
            "repos": data.get("repos", []) if links else [],
            "commit": commit if commit and self.can_view_bug_field(bug, "commitRooms", rooms) else "",
            "canEditLinks": links,
        }

    def broadcast(self, bug, text):
        sources = rows(
            self.db,
            """SELECT p.id,p.room,p.topic FROM evidence e JOIN posts p ON p.id=e.post
                                   WHERE e.bug=? ORDER BY p.seq""",
            bug["id"],
        )
        sent = set()
        for p in sources:
            if p["room"] in sent:
                continue
            self.emit(p["room"], p["topic"], "bug", text, {"bug": bug["id"], "status": bug["state"]}, p["id"])
            sent.add(p["room"])

    def op_subscribe(self, data):
        rid, tid = val(data, "room"), val(data, "topic")
        self.room(rid, True)
        product = val(data, "product", 90, True)
        if data.get("enabled"):
            require(product in self.topic(rid, tid)["products"])
            self.db.execute("INSERT OR REPLACE INTO subscriptions VALUES(?,?,?)", (rid, product, tid))
        else:
            self.db.execute("DELETE FROM subscriptions WHERE room=? AND product=?", (rid, product))

    def op_bug(self, data):
        rid, tid, pid = self.context(data)
        if pid:
            require(not self.post(pid)["meta"].get("restricted"), "这条回答仅限授权成员查看。")
        topic = self.topic(rid, tid)
        team = topic["team"]
        if not pid:
            pid = self.emit(rid, tid, "text", val(data, "title", 250, True))
        require(not one(self.db, "SELECT post FROM evidence WHERE post=?", pid), "这条消息已关联反馈。", 409)
        bid = number(data, "bug", 2**40)
        split = val(data, "split")
        if bid:
            bug = self.bug(bid)
            require(bug["team"] == team)
            status = bug["state"]
            if status in ("closed", "retest"):
                status = "working" if bug["owner"] else "open"
                self.db.execute(
                    "UPDATE evidence SET result='open',note='' WHERE bug=? AND result!='watch'", (bid,)
                )
            self.db.execute(
                "UPDATE bugs SET state=?,updated=? WHERE id=?", (status, max(now(), bug["updated"] + 1), bid)
            )
        else:
            title = val(data, "title", 250, True)
            product = val(data, "product", 90)
            details = dump(
                {
                    "products": choices(data, "products"),
                    "repos": choices(data, "repos"),
                    "sourceRooms": [rid],
                    "commit": "",
                }
            )
            bid = self.db.execute(
                """INSERT INTO bugs(team,title,product,state,owner,version,fix,author,updated,detail)
                VALUES(?,?,?,'open','','','',?,?,?)""",
                (team, title, product, self.me, now(), details),
            ).lastrowid
        self.db.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?)", (pid, bid, rid, "open", "", self.me))
        bug = self.bug(bid)
        if data.get("notify") and bug["product"] and not split:
            targets = rows(
                self.db,
                """SELECT s.* FROM subscriptions s JOIN rooms r ON r.id=s.room
                   JOIN topics t ON t.id=s.topic WHERE r.team=? AND s.product=?
                   AND EXISTS(SELECT 1 FROM json_each(t.products) WHERE value=s.product)""",
                team,
                bug["product"],
            )
            for target in targets:
                dest = target["room"]
                if one(self.db, "SELECT 1 FROM evidence WHERE bug=? AND room=?", bid, dest):
                    continue
                summary = self.emit(
                    dest, target["topic"], "bug", bug["title"], {"bug": bid, "status": bug["state"]}
                )
                self.db.execute(
                    "INSERT INTO evidence VALUES(?,?,?,?,?,?)", (summary, bid, dest, "watch", "", self.me)
                )
        self.broadcast(bug, "新增反馈 · " + bug["title"])
        return {"bug": bid, "post": pid}

    def op_bugAction(self, data):
        bug = self.bug(number(data, "bug", 2**40, 1))
        bid, state = bug["id"], bug["state"]
        require(data.get("updated") == bug["updated"], "这条反馈有新进展，请重新打开。", 409)
        action = pick(data, "action", ("claim", "route", "fix", "pass", "fail", "reopen", "split", "investigate"))
        lead = self.team(bug["team"])["owner"]
        manager = self.me in (lead, bug["author"], bug["owner"])
        if action == "claim":
            require(state != "closed" and (not bug["owner"] or manager), "已有其他人跟进。", 409)
            bug.update(owner=self.me, state="retest" if state == "retest" else "working")
            note = "已认领，正在处理。"
        elif action == "route":
            require(manager)
            bug["product"] = val(data, "product", 90)
            if self.can_view_bug_field(bug, "sourceRooms"):
                for key in ("products", "repos"):
                    if key in data:
                        bug["detail"][key] = choices(data, key)
            note = "归属变更为 " + (bug["product"] or "待归类")
        elif action == "fix":
            require(bug["owner"] == self.me and state != "closed", "请先认领这条反馈。")
            bug.update(state="retest", version=val(data, "version", 120, True), fix=val(data, "fix", 4000, True))
            origin = val(data, "room")
            if origin:
                self.room(origin)
                require(one(self.db, "SELECT 1 FROM evidence WHERE room=? AND bug=?", origin, bid))
            origins = (
                [origin]
                if origin
                else [row[0] for row in self.db.execute("SELECT DISTINCT room FROM evidence WHERE bug=?", (bid,))]
            )
            bug["detail"].update(commit=val(data, "commit", 300), commitRooms=origins)
            self.db.execute("UPDATE evidence SET result='retest',note='' WHERE bug=? AND result!='watch'", (bid,))
            note = "请复测 " + bug["version"] + " · " + bug["fix"]
        elif action in ("pass", "fail"):
            require(state == "retest", "修复版本已变，请刷新后再复测。", 409)
            rid = val(data, "room")
            self.room(rid)
            result = val(data, "note", 2000, True)
            count = self.db.execute(
                "UPDATE evidence SET result=?,note=? WHERE bug=? AND room=? AND result='retest'",
                (action, result, bid, rid),
            ).rowcount
            require(count, "该来源已复测或尚无复测任务。", 409)
            left = one(self.db, "SELECT 1 FROM evidence WHERE bug=? AND result='retest'", bid)
            if action == "fail":
                bug["state"] = "working" if bug["owner"] else "open"
            elif not left:
                bug["state"] = "closed"
            note = (
                "复测未通过，已退回。"
                if action == "fail"
                else ("一处复测通过，等待其他来源。" if left else "全部来源验证通过。")
            )
        elif action == "split":
            pid = val(data, "post")
            p = self.post(pid)
            item = one(self.db, "SELECT * FROM evidence WHERE post=? AND bug=? AND result!='watch'", pid, bid)
            require(item and (manager or self.me == item["reported"]))
            require(
                one(self.db, "SELECT 1 FROM evidence WHERE bug=? AND post!=? AND result!='watch'", bid, pid),
                "仅剩一个来源。",
                409,
            )
            self.db.execute("DELETE FROM evidence WHERE post=?", (pid,))
            other = self.op_bug(
                {
                    "room": p["room"],
                    "topic": p["topic"],
                    "reply": pid,
                    "split": pid,
                    "title": val(data, "title", 250, True),
                    "product": bug["product"],
                }
            )
            if state == "retest" and not one(
                self.db, "SELECT 1 FROM evidence WHERE bug=? AND result='retest'", bid
            ):
                bug["state"] = "closed"
            note = "已将无关的反馈拆分处理。"
        elif action == "investigate":
            room = self.op_room(
                {
                    "team": bug["team"],
                    "name": "排查 #" + str(bid),
                    "goal": bug["title"],
                    "people": choices(data, "people"),
                    "products": [bug["product"]] if bug["product"] else [],
                }
            )
            summary = self.emit(room["room"], room["topic"], "bug", bug["title"], {"bug": bid, "status": state})
            self.db.execute(
                "INSERT INTO evidence VALUES(?,?,?,?,?,?)", (summary, bid, room["room"], "watch", "", self.me)
            )
            return room
        else:
            require(state == "closed", "这条反馈还在处理中。", 409)
            bug["state"] = "open"
            self.db.execute("UPDATE evidence SET result='open',note='' WHERE bug=? AND result!='watch'", (bid,))
            note = "重新打开 · " + val(data, "note", 500, True)
        self.db.execute(
            """UPDATE bugs SET product=?,state=?,owner=?,version=?,fix=?,updated=?,detail=? WHERE id=?""",
            (
                bug["product"],
                bug["state"],
                bug["owner"],
                bug["version"],
                bug["fix"],
                max(now(), bug["updated"] + 1),
                dump(bug["detail"]),
                bid,
            ),
        )
        if action == "split" and bug["owner"] and release_lost_owners(self.db, bug["owner"]):
            bug["state"] = one(self.db, "SELECT state FROM bugs WHERE id=?", bid)["state"]
        self.broadcast(bug, note)
        return other if action == "split" else {"bug": bid}
