"""Regression cases for shared ACLs, concurrent work and meeting handoff."""

import base64
import io
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from crewloom.base import Problem, uid
from crewloom.brain import context
from crewloom.hub import Hub

ROOT = Path(__file__).resolve().parents[1]


def audio():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as track:
        track.setparams((1, 2, 16000, 0, "NONE", ""))
        track.writeframes(bytes(32000))
    return base64.b64encode(buf.getvalue()).decode()


class Collaboration(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "team.sqlite"
        self.hub = Hub(self.path)
        self.owner = self.register("产品", "产品助理", team="门店组")
        self.loc = self.owner["location"]
        self.dev = self.guest("开发", "代码搭档")
        self.qa = self.guest("测试", "测试搭档")

    def register(self, name, bot, **opts):
        return self.hub.call(
            "register", dict(login=name, name=name, bot=bot, password=uid(), **opts), remote=bool(opts.get("code"))
        )

    def guest(self, name, bot):
        code = self.call(self.owner, "invite", team=self.loc["team"], rooms=[self.loc["room"]])["code"]
        return self.register(name, bot, code=code)

    def call(self, actor, op, **payload):
        return self.hub.call(op, {"request": uid(), **payload}, actor["token"])

    def post(self, text):
        return self.call(self.owner, "post", **self.loc, body=text)["post"]

    def test_mentions_are_separate_for_people_and_their_bots(self):
        personal = self.dev["user"]["id"]
        direct = self.post("@开发 看一下这版变化。@测试搭档 验收情况如何？")
        value = self.call(self.dev, "get", post=direct)
        self.assertEqual(value["meta"]["mentions"], [personal])
        self.assertEqual([a["owner"] for a in self.call(self.dev, "sync")["asks"]], [self.qa["user"]["id"]])
        self.call(self.dev, "profile", name="测试搭档", bot="代码搭档")
        pid = self.call(
            self.owner, "post", **self.loc, body="@测试搭档 你同意吗？", selectedMentions=["person." + personal]
        )["post"]
        self.assertEqual(self.call(self.dev, "get", post=pid)["meta"]["mentions"], [personal])
        self.assertEqual(len(self.call(self.dev, "sync")["asks"]), 1)
        imported = self.call(self.owner, "post", **self.loc, kind="import", body="@测试搭档 做什么？")["post"]
        self.assertNotIn("mentions", self.call(self.dev, "get", post=imported)["meta"])
        self.assertEqual(len(self.call(self.dev, "sync")["asks"]), 1)

    def test_unread_mention_survives_busy_room_and_withdrawn_history_gets_cleared(self):
        mention = self.post("@开发 麻烦帮忙看看今天的录音。")
        old = self.post("一条较早的原话")
        for i in range(154):
            self.post("项目更新 " + str(i))
        sync = self.call(self.dev, "sync")
        self.assertIn(mention, [p["id"] for p in sync["posts"]])
        self.assertNotIn(old, [p["id"] for p in sync["posts"]])
        params = {"historyRoom": self.loc["room"], "historyFrom": 1}
        expanded = self.call(self.dev, "sync", **params)
        self.assertEqual(len(expanded["posts"]), 156)
        self.call(self.owner, "retract", post=old)
        redacted = self.call(self.dev, "sync", **params)
        self.assertNotIn("一条较早的原话", str(redacted))
        self.call(self.dev, "seen", room=self.loc["room"], seq=redacted["posts"][-1]["seq"])
        self.assertEqual(len(self.call(self.dev, "sync")["posts"]), 150)

    def test_each_mention_stays_distinct_in_a_comment_with_identical_names(self):
        self.call(self.dev, "profile", name="小林", bot="开发搭档")
        self.call(self.qa, "profile", name="小林", bot="复测搭档")
        self.call(self.owner, "profile", name="产品", bot="小林")
        with self.assertRaisesRegex(Problem, "同名"):
            self.post("@小林 样本通过了吗？")
        doc = self.call(self.owner, "publish", **self.loc, kind="doc", title="样本", body="复测")
        comment = self.call(
            self.owner,
            "post",
            **self.loc,
            kind="comment",
            reply=doc["post"],
            body="@小林（本人·开发搭档） @小林（本人·复测搭档） @小林（Bot） 样本通过了吗？",
        )
        item = self.call(self.dev, "get", post=comment["post"])
        self.assertCountEqual(item["meta"]["mentions"], [self.dev["user"]["id"], self.qa["user"]["id"]])
        tasks = self.call(self.qa, "sync")["asks"]
        self.assertEqual([(a["owner"], a["kind"]) for a in tasks], [(self.owner["user"]["id"], "question")])

    def test_delivery_retest_is_explicit_atomic_and_scoped_to_evidence(self):
        dev_id = self.dev["user"]["id"]
        private = self.call(self.owner, "room", team=self.loc["team"], name="客户现场")
        point = self.post("对账页金额不一致")
        bid = self.call(self.owner, "bug", **self.loc, reply=point, title="退款金额错误")["bug"]

        def bug():
            return self.call(self.dev, "sync")["bugs"][0]

        self.call(self.dev, "bugAction", bug=bid, updated=bug()["updated"], action="claim")
        self.assertEqual(bug()["owner"], dev_id)
        first = dict(**self.loc, kind="delivery", title="修复", body="代码说明只发给开发群", bug=bid, reply=point)
        delivery = self.call(self.dev, "publish", **first)["post"]
        self.assertEqual(self.call(self.owner, "get", post=delivery)["meta"]["bug"], bid)
        self.assertEqual(bug()["state"], "working")
        old = bug()["updated"]
        self.call(self.owner, "bug", **private, title="只有现场可见的订单号", bug=bid)
        self.assertNotEqual(old, bug()["updated"])
        edit = dict(
            **first,
            previous=delivery,
            retest=True,
            bugUpdated=old,
            release="1.0.2",
            commit="abc123",
            fix="请验证无退款和全额退款",
        )
        with self.assertRaises(Problem):
            self.call(self.dev, "publish", **edit)
        edit["bugUpdated"] = bug()["updated"]
        with self.assertRaises(Problem):
            self.call(self.qa, "publish", **edit)
        self.assertEqual(bug()["state"], "working")
        result = self.call(self.dev, "publish", **edit)["post"]
        self.assertEqual(self.call(self.dev, "get", post=result)["meta"]["version"], 2)
        self.assertEqual(bug()["state"], "retest")
        self.assertEqual(bug()["version"], "1.0.2")
        self.assertEqual(len(bug()["sources"]), 1)
        snapshots = self.call(self.owner, "sync")["posts"]
        self.assertNotIn("只有现场可见", str(self.call(self.dev, "sync")))
        site = [p for p in snapshots if p["room"] == private["room"]]
        self.assertNotIn("代码说明", str(site))
        self.assertEqual(sum("请验证无退款" in p["body"] for p in site), 1)
        self.call(
            self.qa,
            "bugAction",
            bug=bid,
            updated=bug()["updated"],
            action="pass",
            room=self.loc["room"],
            note="开发群已核对",
        )
        self.assertEqual(bug()["state"], "retest")
        self.call(
            self.owner,
            "bugAction",
            bug=bid,
            updated=bug()["updated"],
            action="fail",
            room=private["room"],
            note="现场仍有差异，内部明细",
        )
        self.assertEqual(bug()["state"], "working")
        self.assertNotIn("内部明细", str(self.call(self.dev, "sync")))
        self.call(
            self.dev, "bugAction", bug=bid, updated=bug()["updated"], action="fix", version="1.0.3", fix="复测远端"
        )
        for where in (private, self.loc):
            self.call(
                self.owner,
                "bugAction",
                bug=bid,
                updated=bug()["updated"],
                action="pass",
                room=where["room"],
                note="通过",
            )
        self.assertEqual(bug()["state"], "closed")
        self.call(self.dev, "bugAction", bug=bid, updated=bug()["updated"], action="reopen", note="版本回滚")
        self.assertEqual(bug()["state"], "open")

    def issue(self, bid, user=None):
        return next(b for b in self.call(user or self.owner, "sync")["bugs"] if b["id"] == bid)

    def act_on_issue(self, user, bid, action, **details):
        return self.call(
            user, "bugAction", bug=bid, updated=self.issue(bid, user)["updated"], action=action, **details
        )

    def test_subscribers_only_receive_shared_bug_fields_and_retest_notes(self):
        team = self.loc["team"]
        links = {"products": ["ReachBuddy", "内部项目"], "repos": ["客户独立仓"]}
        private = self.call(
            self.owner, "room", team=team, name="客户现场", people=[self.dev["user"]["id"]], **links
        )
        watch = self.call(
            self.owner, "room", team=team, name="产品订阅", products=["ReachBuddy"], people=[self.qa["user"]["id"]]
        )
        self.call(self.owner, "subscribe", **watch, product="ReachBuddy", enabled=True)
        bid = self.call(
            self.dev, "bug", **private, title="退款汇总不一致", notify=True, product="ReachBuddy", **links
        )["bug"]
        self.act_on_issue(self.dev, bid, "claim")
        self.call(
            self.dev,
            "publish",
            **private,
            kind="delivery",
            title="修复",
            body="客户内部修改",
            bug=bid,
            bugUpdated=self.issue(bid)["updated"],
            release="1.0.3",
            commit="内部提交链接",
            retest=True,
            fix="请验证全额退款",
        )
        subscriber = self.call(self.qa, "sync")
        for hidden in ("内部项目", "客户独立仓", "客户内部修改", "内部提交链接", private["room"]):
            self.assertNotIn(hidden, str(subscriber))
        self.assertIn("请验证全额退款", str(subscriber))
        self.assertEqual(subscriber["bugs"][0]["version"], "1.0.3")
        self.assertEqual(self.issue(bid, self.dev)["detail"]["commit"], "内部提交链接")
        self.act_on_issue(self.qa, bid, "investigate", people=[])
        self.assertNotIn("客户独立仓", str(self.call(self.qa, "sync")))
        self.act_on_issue(self.owner, bid, "claim")
        self.act_on_issue(
            self.owner, bid, "fix", room=watch["room"], version="1.0.4", commit="产品群提交", fix="请验证部分退款"
        )
        self.assertNotIn("产品群提交", str(self.call(self.dev, "sync")))
        self.assertIn("产品群提交", str(self.call(self.qa, "sync")))
        self.assertIn("请验证部分退款", str(self.call(self.dev, "sync")))

    def test_removing_a_product_retires_its_subscription(self):
        watch = self.call(
            self.owner,
            "room",
            team=self.loc["team"],
            name="产品订阅",
            products=["RB", "保留"],
            people=[self.qa["user"]["id"]],
        )
        for product in ("RB", "保留"):
            self.call(self.owner, "subscribe", **watch, product=product, enabled=True)
        topic = next(t for t in self.call(self.owner, "sync")["topics"] if t["id"] == watch["topic"])
        self.call(
            self.owner, "updateTopic", **watch, changed=topic["changed"], title="其他产品", products=["保留"]
        )
        room = next(r for r in self.call(self.qa, "sync")["rooms"] if r["id"] == watch["room"])
        self.assertEqual(room["subscriptions"], ["保留"])
        self.call(self.owner, "subscribe", **watch, product="RB", enabled=False)
        with self.assertRaises(Problem):
            self.call(self.owner, "subscribe", **watch, product="RB", enabled=True)
        private = self.call(self.dev, "room", team=self.loc["team"], name="客户现场")
        for product in ("RB", "保留"):
            self.call(self.dev, "bug", **private, title=product + " 问题", product=product, notify=True)
        self.assertEqual([b["product"] for b in self.call(self.qa, "sync")["bugs"]], ["保留"])

    def test_bug_is_released_only_after_owner_loses_all_related_rooms(self):
        dev = self.dev["user"]["id"]
        other = self.call(self.owner, "room", team=self.loc["team"], name="现场", people=[dev])
        bid = self.call(self.owner, "bug", **self.loc, title="退款异常")["bug"]
        self.call(self.owner, "bug", **other, title="第二处反馈", bug=bid)
        self.act_on_issue(self.dev, bid, "claim")
        self.call(self.dev, "leaveRoom", room=self.loc["room"])
        self.assertEqual(self.issue(bid)["owner"], dev)
        before = self.issue(bid)["updated"]
        self.call(self.owner, "removeMember", team=self.loc["team"], user=dev)
        issue = self.issue(bid)
        self.assertGreater(issue["updated"], before)
        self.assertEqual((issue["owner"], issue["state"]), ("", "open"))
        self.act_on_issue(self.qa, bid, "claim")
        self.assertEqual(self.issue(bid)["owner"], self.qa["user"]["id"])

    def test_splitting_away_the_assignees_only_evidence_releases_the_issue(self):
        private = self.call(self.owner, "room", team=self.loc["team"], name="现场")
        bid = self.call(self.owner, "bug", **private, title="退款异常")["bug"]
        point = self.call(self.owner, "bug", **self.loc, title="第二处反馈", bug=bid)["post"]
        self.act_on_issue(self.dev, bid, "claim")
        self.act_on_issue(self.owner, bid, "split", post=point, title="不同情况")
        issue = self.issue(bid)
        self.assertEqual((issue["owner"], issue["state"]), ("", "open"))
        self.assertNotIn(bid, [b["id"] for b in self.call(self.dev, "sync")["bugs"]])

    def test_legacy_feedback_cleanup_and_private_details_survive_a_restart(self):
        private = self.call(self.owner, "room", team=self.loc["team"], name="客户现场")
        original = self.call(self.owner, "bug", **private, title="订单有误", repos=["旧版私有仓"])
        bid = original["bug"]
        self.call(self.owner, "bug", **self.loc, title="第二处反馈", bug=bid)
        self.call(self.dev, "leaveRoom", room=self.loc["room"])
        with self.hub.connect(True) as db:
            db.execute(
                "UPDATE bugs SET owner=?,state='working',detail=json_remove(detail,'$.sourceRooms') WHERE id=?",
                (self.dev["user"]["id"], bid),
            )
            db.execute("INSERT INTO subscriptions VALUES(?,?,?)", (self.loc["room"], "旧产品", self.loc["topic"]))
        self.hub = Hub(self.path)
        issue = self.issue(bid)
        self.assertEqual((issue["owner"], issue["state"]), ("", "open"))
        self.assertEqual(issue["detail"]["repos"], ["旧版私有仓"])
        self.assertNotIn("旧版私有仓", str(self.call(self.qa, "sync")))
        self.assertEqual(self.call(self.qa, "sync")["rooms"][0]["subscriptions"], [])
        self.act_on_issue(self.qa, bid, "claim")
        self.act_on_issue(self.qa, bid, "route", product="RB", products=[], repos=[])
        self.assertEqual(self.issue(bid)["detail"]["repos"], ["旧版私有仓"])
        self.act_on_issue(self.owner, bid, "split", post=original["post"], title="另一个问题")
        self.hub = Hub(self.path)
        self.assertNotIn("旧版私有仓", str(self.issue(bid, self.qa)))

    def test_departing_assignee_keeps_retest_and_closed_results(self):
        dev_id = self.dev["user"]["id"]
        final = self.call(self.owner, "bug", **self.loc, title="已复测")["bug"]
        pending = self.call(self.owner, "bug", **self.loc, title="待复测")["bug"]
        for bid in (final, pending):
            self.act_on_issue(self.dev, bid, "claim")
            self.act_on_issue(self.dev, bid, "fix", version="1.2", fix="核对实收金额", room=self.loc["room"])
        self.act_on_issue(self.qa, final, "pass", room=self.loc["room"], note="金额通过")
        self.call(self.owner, "removeMember", team=self.loc["team"], user=dev_id)
        self.assertEqual(self.issue(final)["state"], "closed")
        self.assertEqual(self.issue(pending)["state"], "retest")
        self.act_on_issue(self.qa, pending, "fail", room=self.loc["room"], note="金额异常")
        self.assertEqual(self.issue(pending)["state"], "open")

    def test_cannot_review_an_obsolete_delivery(self):
        original = self.call(self.dev, "publish", **self.loc, kind="delivery", title="金额", body="v1")["post"]
        self.call(self.dev, "publish", **self.loc, kind="delivery", title="金额", body="v2", previous=original)
        with self.assertRaises(Problem):
            self.call(self.qa, "review", post=original, status="passed", body="旧版验收")

    def test_two_contributors_with_the_same_title_can_be_reviewed_independently(self):
        first = self.call(self.dev, "publish", **self.loc, kind="delivery", title="本轮交付", body="查询页")[
            "post"
        ]
        other = self.call(self.qa, "publish", **self.loc, kind="delivery", title="本轮交付", body="数据验收")[
            "post"
        ]
        a = self.call(self.owner, "get", post=first)["meta"]
        b = self.call(self.owner, "get", post=other)["meta"]
        self.assertNotEqual(a["family"], b["family"])
        self.call(self.owner, "review", post=first, status="passed", body="查询页通过")
        self.call(self.owner, "review", post=other, status="returned", body="补充数据对照")

    def test_multiple_bots_have_independent_owners_and_one_claim_each(self):
        p = self.post("@代码搭档 @测试搭档 请修改金额校验并补测试。")
        asks = {a["owner"]: a for a in self.call(self.owner, "sync")["asks"] if a["post"] == p}
        self.assertEqual(len(asks), 2)
        self.assertEqual({a["state"] for a in asks.values()}, {"pending"})
        a = asks[self.dev["user"]["id"]]
        action = {"ask": a["id"], "version": a["version"], "action": "accepted"}
        with self.assertRaises(Problem):
            self.call(self.qa, "handle", **action)
        self.call(self.dev, "handle", **action)
        with self.assertRaises(Problem):
            self.call(self.dev, "handle", **action)
        self.assertEqual({a["state"] for a in self.call(self.dev, "sync")["asks"]}, {"pending", "accepted"})
        self.hub = Hub(self.path)
        self.assertEqual(len(self.call(self.dev, "sync")["asks"]), 2)

    def test_quoted_mentions_and_bot_answers_do_not_trigger_more_bots(self):
        p = self.post("@代码搭档 目前订单字段是什么？")
        (a,) = self.call(self.dev, "sync")["asks"]
        ticket = self.call(self.dev, "claim", ask=a["id"], version=a["version"])
        self.call(self.dev, "answer", ask=a["id"], **ticket, body="@测试搭档 这里是门店订单号")
        other = self.call(self.owner, "room", team=self.loc["team"], name="验收", people=[self.qa["user"]["id"]])
        self.call(self.owner, "forward", post=p, targets=[other])
        self.assertEqual(len(self.call(self.owner, "sync")["asks"]), 1)

    def test_restricted_summary_not_visible_after_leaving_and_rejoining(self):
        peers = self.call(self.owner, "sync")["rooms"][0]["members"]
        msg = self.call(self.dev, "digest", **self.loc, audience=peers, body="已授权的金额", basis="内部汇总")[
            "post"
        ]
        self.assertEqual(self.call(self.qa, "get", post=msg)["body"], "已授权的金额")
        self.call(self.qa, "leaveRoom", room=self.loc["room"])
        self.call(
            self.owner,
            "roomSettings",
            room=self.loc["room"],
            name="门店",
            people=peers,
            previous=[p for p in peers if p != self.qa["user"]["id"]],
        )
        self.assertEqual(self.call(self.qa, "get", post=msg)["body"], "")
        self.assertFalse(self.call(self.qa, "search", room=self.loc["room"], query="金额")["posts"])
        with self.assertRaises(Problem):
            self.call(self.owner, "bug", **self.loc, reply=msg, title="受限记录")
        with self.assertRaises(Problem):
            self.call(self.owner, "forward", post=msg, targets=[self.loc])

    def test_shared_topic_visibility_and_prior_baseline(self):
        self.call(self.owner, "decide", **self.loc, kind="baseline", body="先核对三家门店")
        private = self.call(
            self.owner,
            "room",
            team=self.loc["team"],
            name="研发",
            link=self.loc["topic"],
            sourceRoom=self.loc["room"],
            people=[self.dev["user"]["id"]],
        )
        self.call(self.owner, "post", **private, body="研发专属")
        for user, visible in [(self.qa, False), (self.dev, True)]:
            data, _ = context(self.call(user, "sync"), self.loc["room"], self.loc["topic"])
            self.assertEqual("研发专属" in str(data), visible)
        latest = self.call(self.owner, "topic", room=self.loc["room"], title="二期", parent=self.loc["topic"])
        data, _ = context(self.call(self.qa, "sync"), latest["room"], latest["topic"])
        self.assertIn("先核对三家门店", str(data))
        self.assertNotIn("研发专属", str(data))

    def test_moving_discussion_keeps_versions_and_reviews_together(self):
        target = self.call(self.owner, "topic", room=self.loc["room"], title="退款")
        separate = self.post("仍属原需求")
        first = self.call(self.dev, "publish", **self.loc, kind="doc", title="验收口径", body="v1")["post"]
        reply = self.call(self.qa, "post", **self.loc, kind="comment", body="待补充", reply=first)["post"]
        later = self.call(
            self.dev, "publish", **self.loc, kind="doc", title="验收口径", body="v2", previous=first
        )["post"]
        verdict = self.call(self.qa, "review", post=later, status="passed", body="已验收")["post"]
        params = dict(**target, posts=[reply])
        with self.assertRaises(Problem):
            self.call(self.dev, "move", **params)
        result = self.call(self.owner, "move", **params)
        self.assertEqual(result["count"], 4)
        for post in (first, reply, later, verdict):
            self.assertEqual(self.call(self.dev, "get", post=post)["topic"], target["topic"])
        self.assertEqual(self.call(self.dev, "get", post=separate)["topic"], self.loc["topic"])

    def test_file_retry_forward_version_and_withdrawal(self):
        first = self.call(self.owner, "upload", **self.loc, name="订单.txt", size=3)
        part = {"file": first["file"], "idx": 0, "bytes": base64.b64encode(b"one").decode()}
        for _ in range(2):
            self.call(self.owner, "chunk", **part)
        p = self.call(self.owner, "attach", **self.loc, file=part["file"])["post"]
        b = self.call(self.owner, "room", team=self.loc["team"], name="验收", people=[self.qa["user"]["id"]])
        c = self.call(self.owner, "room", team=self.loc["team"], name="评审")
        args = {"post": p, "request": uid(), "targets": [b, c, b], "body": "核对订单"}
        with ThreadPoolExecutor(2) as pool:
            r1, r2 = pool.map(lambda _: self.call(self.owner, "forward", **args), range(2))
        self.assertEqual(r1, r2)
        self.assertEqual(len(r1["sent"]), 2)
        forwarded = r1["sent"][b["room"]]
        self.assertEqual(self.call(self.qa, "readChunk", post=forwarded, idx=0)["bytes"], part["bytes"])
        with self.assertRaises(Problem):
            self.call(self.dev, "get", post=forwarded)
        self.call(self.owner, "retract", post=p)
        with self.assertRaises(Problem):
            self.call(self.qa, "readChunk", post=forwarded, idx=0)

    def test_one_meeting_per_room_replay_and_stale_consent(self):
        def start(user):
            try:
                return self.call(user, "meet", **self.loc, record=True, consent=True)
            except Problem as e:
                self.assertEqual(e.code, 409)

        with ThreadPoolExecutor(2) as pool:
            starts = list(pool.map(start, [self.owner, self.dev]))
        self.assertEqual(len([m for m in starts if m]), 1)
        m = next(m for m in starts if m)
        user = [self.owner, self.dev][starts.index(m)]
        segment = dict(**m, bytes=audio(), body="原始发言", request=uid())
        sid = self.call(user, "segment", **segment)["segment"]
        self.assertEqual(self.call(user, "segment", **segment)["segment"], sid)
        (part,) = self.call(self.qa, "transcript", meeting=m["meeting"])["parts"]
        paused = self.call(self.qa, "meetingControl", **m, action="pause")
        with self.assertRaises(Problem):
            self.call(user, "segment", **m, bytes=audio())
        live = self.call(self.qa, "meetingControl", **paused, action="record", consent=True)
        newer = self.call(self.qa, "segment", **live, bytes=audio(), body="确认订单正确")
        self.assertEqual(newer["offset"], 1000)
        self.call(self.qa, "liveMinutes", **live, body="确认中", count=1, stamp=part["changed"])
        self.call(
            user, "editSegment", **live, segment=sid, changed=part["changed"], speaker="客户", body="修订发言"
        )
        with self.assertRaises(Problem):
            self.call(self.qa, "liveMinutes", **live, body="已失效", count=1, stamp=part["changed"])
        request = uid()
        output = self.call(self.qa, "meetingControl", **live, request=request, action="end")
        self.assertEqual(self.call(self.qa, "meetingControl", **live, request=request, action="end"), output)
        self.assertIn("确认订单正确", self.call(self.owner, "get", post=output["post"])["body"])
        self.call(user, "deleteMeeting", meeting=m["meeting"])
        with self.assertRaises(Problem):
            self.call(self.qa, "audio", meeting=m["meeting"], segment=sid)

    def test_recording_from_chat_has_one_report_and_follows_withdrawal(self):
        raw = audio()
        file = self.call(self.owner, "upload", **self.loc, name="客户访谈.wav", size=len(base64.b64decode(raw)))[
            "file"
        ]
        self.call(self.owner, "chunk", file=file, idx=0, bytes=raw)
        post = self.call(self.owner, "attach", **self.loc, file=file)["post"]
        other = self.call(self.owner, "room", team=self.loc["team"], name="研究", people=[self.dev["user"]["id"]])
        forwarded = self.call(self.owner, "forward", post=post, targets=[other])["sent"][other["room"]]
        with self.assertRaises(Problem):
            self.call(self.owner, "meet", **other, source=post, record=True, consent=True)
        with self.assertRaises(Problem):
            self.call(self.dev, "meet", **other, source=forwarded, record=True, consent=False)
        item = self.call(self.dev, "meet", **other, source=forwarded, record=True, consent=True)
        self.call(self.dev, "segment", **item, bytes=raw, body="本轮保留退款")
        paused = self.call(self.dev, "meetingControl", **item, action="pause")
        for extra in ({}, {"source": forwarded, "offset": 500}, {"source": post, "offset": 1000}):
            with self.assertRaises(Problem):
                self.call(self.dev, "meetingControl", **paused, action="record", consent=True, **extra)
        resumed = self.call(
            self.owner, "meetingControl", **paused, action="record", source=forwarded, consent=True, offset=1000
        )
        with self.assertRaises(Problem):
            self.call(self.dev, "segment", **item, bytes=raw, body="已失效的片段")
        item = resumed
        result = self.call(self.dev, "meetingControl", **item, action="end", generate=True)
        report = self.call(self.owner, "get", post=result["post"])
        self.assertEqual(report["reply"], forwarded)
        self.assertIn("客户访谈", report["meta"]["title"])
        self.assertEqual(report["meta"]["summaryState"], "generating")
        with self.assertRaises(Problem):
            self.call(self.dev, "meet", **other, source=forwarded, record=True, consent=True)
        self.call(self.dev, "minutes", **item, stamp=report["meta"]["stamp"], body="保留退款 [00:00]")
        self.assertEqual(self.call(self.owner, "get", post=report["id"])["meta"]["summaryState"], "ready")
        self.call(self.owner, "retract", post=post)
        with self.assertRaises(Problem):
            self.call(self.dev, "transcript", meeting=item["meeting"])
        with self.assertRaises(Problem):
            self.call(self.owner, "get", post=report["id"])

    def test_correction_invalidates_a_stale_model_response(self):
        item = self.call(self.owner, "meet", **self.loc, record=True, consent=True)
        self.call(self.owner, "segment", **item, bytes=audio(), engine="local", body="先上线")
        (first,) = self.call(self.owner, "transcript", meeting=item["meeting"])["parts"]
        report = self.call(self.owner, "meetingControl", **item, action="end", generate=True)["post"]
        self.call(
            self.owner,
            "editSegment",
            **item,
            segment=first["id"],
            changed=first["changed"],
            speaker="张三",
            body="暂缓上线",
        )
        with self.assertRaises(Problem):
            self.call(self.owner, "minutes", **item, stamp=first["changed"], body="已经上线")
        update = self.call(self.qa, "get", post=report)
        self.assertIn("暂缓上线", update["body"])
        self.assertEqual(update["meta"]["summaryState"], "revised")
        (original,) = self.call(self.dev, "transcript", meeting=item["meeting"])["parts"]
        self.assertEqual(original["raw"], "先上线")
        self.assertEqual(original["body"], "暂缓上线")
        self.assertEqual(len([p for p in self.call(self.qa, "sync")["posts"] if p["kind"] == "report"]), 1)

    def test_meeting_search_points_to_recorded_words_with_current_permissions(self):
        item = self.call(self.owner, "meet", **self.loc, record=True, consent=True)
        self.call(self.owner, "segment", **item, bytes=audio(), body="第一句")
        seg = self.call(self.owner, "segment", **item, bytes=audio(), body="我说的是 Rich Body", speaker="方琪")
        self.call(self.owner, "meetingControl", **item, action="end")
        where = {"room": self.loc["room"], "query": "reachbuddy"}
        part = self.call(self.dev, "transcript", meeting=item["meeting"])["parts"][1]
        self.call(
            self.owner,
            "editSegment",
            meeting=item["meeting"],
            segment=seg["segment"],
            changed=part["changed"],
            body="我说的是 ReachBuddy",
            speaker="方琪",
        )
        hits = self.call(self.dev, "search", **where)["moments"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], seg["segment"])
        self.assertEqual(hits[0]["offset"], 1000)
        self.assertNotIn("raw", hits[0])
        self.assertNotIn("wave", hits[0])
        self.call(self.dev, "leaveRoom", room=self.loc["room"])
        with self.assertRaises(Problem):
            self.call(self.dev, "search", **where)
        self.call(self.owner, "deleteMeeting", meeting=item["meeting"])
        self.assertEqual(self.call(self.qa, "search", **where)["moments"], [])

    def test_team_search_only_returns_rooms_the_member_can_enter(self):
        other = self.call(self.owner, "room", team=self.loc["team"], name="管理讨论", title="管理讨论", goal="内部决策")
        other_loc = {"team": self.loc["team"], "room": other["room"], "topic": other["topic"]}
        self.call(self.owner, "post", **other_loc, body="跨群私密文本")
        self.post("跨群公开文本")

        owner_hits = self.call(self.owner, "search", team=self.loc["team"], query="跨群")
        self.assertEqual({p["body"] for p in owner_hits["posts"]}, {"跨群私密文本", "跨群公开文本"})
        dev_hits = self.call(self.dev, "search", team=self.loc["team"], query="私密")
        self.assertEqual(dev_hits["posts"], [])
        with self.assertRaises(Problem):
            self.call(self.dev, "search", team=uid(), query="跨群")

    def test_bulk_speaker_correction_is_atomic(self):
        item = self.call(self.owner, "meet", **self.loc, record=True, consent=True)
        for text in ("本次金额不对", "需要复核", "等通知"):
            self.call(self.owner, "segment", **item, bytes=audio(), body=text, speaker="发言人 1")

        def pieces():
            return self.call(self.qa, "transcript", meeting=item["meeting"])["parts"]

        first, second, third = pieces()
        edits = dict(
            **item,
            segment=first["id"],
            changed=first["changed"],
            speaker="陈悦",
            body="金额不对",
            also=[{"id": s["id"], "changed": s["changed"]} for s in (second, third)],
        )
        self.call(
            self.owner,
            "editSegment",
            **item,
            segment=third["id"],
            changed=third["changed"],
            body="请等通知",
            speaker="发言人 1",
        )
        with self.assertRaises(Problem):
            self.call(self.owner, "editSegment", **edits)
        self.assertEqual(pieces()[0]["body"], first["body"])
        edits["also"][1]["changed"] = pieces()[-1]["changed"]
        self.call(self.owner, "editSegment", **edits)
        self.assertEqual([s["speaker"] for s in pieces()], ["陈悦"] * 3)
        self.assertEqual([s["body"] for s in pieces()], ["金额不对", "需要复核", "请等通知"])


if __name__ == "__main__":
    unittest.main()
