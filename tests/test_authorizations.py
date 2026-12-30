"""Queries remain read only and follow membership and source grants."""

import base64
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from crewloom.automation import execute_rule, run_answer, save_rule
from crewloom.base import Problem, uid
from crewloom.channels import send_hook
from crewloom.chat import is_question
from crewloom.desktop import Desktop
from crewloom.incoming import Listener, wecom_text
from crewloom.jobs import job_context
from crewloom.sources import permission, query_data, resolve_source, setup

ROOT = Path(__file__).resolve().parents[1]


class DeviceTest(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.app = Desktop(self.path, start=False)
        self.addCleanup(self.app.close)
        self.owner, loc = self.account("开发", "小码", team="数据")
        self.room = loc["room"]
        self.where = loc
        inv = self.owner.dispatch("invite", {"team": loc["team"], "rooms": [self.room]})
        self.other, _ = self.account("业务", "小业", invite=inv["code"])
        self.db = self.path / "wallet.sqlite"
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE wallet_daily(day TEXT, spent INT, issued INT, charge_count INT)")
            db.execute("CREATE TABLE support(day TEXT, failures INT, tickets INT)")
            for i in range(1, 4):
                day = (date.today() - timedelta(days=i)).isoformat()
                db.execute("INSERT INTO wallet_daily VALUES (?,?,?,?)", (day, 120 * i, 1500 * i, 3 * i))
                db.execute("INSERT INTO support VALUES (?,?,?)", (day, i, i * 3))
        self.members = [self.owner.me, self.other.me]
        self.source = {
            "room": self.room,
            "type": "sqlite",
            "path": str(self.db),
            "name": "每日钱包",
            "metrics": ["spent", "issued", "count", "compare"],
            "askers": self.members,
            "audience": self.members,
        }

    def account(self, name, bot, **data):
        cookie, result = self.app.auth(
            "register", dict(name=name, login=name, bot=bot, password=uid(), offline=True, **data)
        )
        return self.app.session(cookie), result["location"]

    def ask(self, text):
        pid = self.other.hub("post", dict(**self.where, body="@小码 " + text))["post"]
        return next(a for a in self.owner.state()["asks"] if a["post"] == pid)

    def test_development_review_stays_private_and_inside_selected_directory(self):
        folder = self.path / "repo"
        selected = folder / "service"
        selected.mkdir(parents=True)

        def git(*args):
            subprocess.run(
                ["git", "-C", str(folder), "-c", "user.name=Tester", "-c", "user.email=qa@example.invalid", *args],
                check=True,
                capture_output=True,
            )

        git("init", "-b", "main")
        (folder / "outside.py").write_text("untouched")
        (selected / "订单.py").write_text("return total\n")
        (selected / "legacy.py").write_text("old\n")
        git("add", ".")
        git("commit", "-m", "baseline")
        (folder / "outside.py").write_text("private")
        (selected / "订单.py").write_text("return total - refund\n")
        (selected / "legacy.py").unlink()
        (selected / "new.ts").write_text("const refund = 5;\n")
        (selected / ".env").write_text("sensitive settings")
        (selected / "link.py").symlink_to(folder / "outside.py")
        git("add", "service/订单.py")
        src = setup(self.owner, {"type": "code", "path": str(selected), "room": self.room})
        args = {"action": "diff", "id": src["id"]}
        listing = self.owner.dispatch("local.repository", args)
        self.assertEqual({v["name"] for v in listing["files"]}, {"订单.py", "legacy.py", "new.ts"})
        for name, expected in [
            ("订单.py", "+return total - refund"),
            ("legacy.py", "-old"),
            ("new.ts", "+const refund"),
        ]:
            preview = self.owner.dispatch("local.repository", dict(args, file=name))
            self.assertIn(expected, preview["patch"])
        for name in (".env", "link.py", "../outside.py"):
            with self.assertRaises(Problem):
                self.owner.dispatch("local.repository", dict(args, file=name))
        with self.assertRaises(Problem):
            self.other.dispatch("local.repository", args)
        self.assertNotIn("refund", str(self.other.state()))

    def test_followup_stays_grounded_in_the_original_message(self):
        post = self.owner.hub("post", dict(**self.where, body="门店编码卡在字段映射"))["post"]
        for _ in range(2):
            run_answer(self.owner, self.ask("门店编码卡在什么地方？"))
            latest = self.other.state()["posts"][-1]
            self.assertEqual(latest["meta"]["refs"], [post])
            self.assertEqual(latest["body"].count("相关原话"), 1)
        self.owner.hub("retract", {"post": post})
        self.assertNotIn("卡在字段映射", str(self.other.state()["posts"]))

    def test_archive_conflict_keeps_both_versions_without_touching_unrelated_work(self):
        def git(cwd, *args):
            return subprocess.check_output(
                ["git", "-C", str(cwd), "-c", "user.name=Tester", "-c", "user.email=qa@example.invalid", *args],
                text=True,
                stderr=subprocess.PIPE,
            ).strip()

        src = self.owner.dispatch("local.checkout", {"type": "git", "room": self.room, "request": uid()})
        path = Path(src["path"])
        remote = self.path / "mirror.git"
        other = self.path / "other"
        git(self.path, "init", "--bare", "-b", "main", str(remote))
        git(path, "config", "url." + remote.as_uri() + ".insteadOf", "https://git.example.invalid/team/work.git")

        def op(action, **values):
            return self.owner.dispatch("local.repository", dict(id=src["id"], action=action, **values))

        with self.assertRaises(Problem):
            op("remote", remote="https://account:pass@git.example.invalid/org/work.git")
        op("remote", remote="https://git.example.invalid/team/work.git")
        with self.assertRaises(Problem):
            op("remote", remote="https://git.example.invalid/team/other.git")
        doc = self.owner.hub("publish", dict(**self.where, kind="doc", title="规则", body="第一版"))["post"]
        name = op("save", post=doc, directory="决定")["file"]
        op("push")
        git(self.path, "clone", str(remote), str(other))
        for folder, tag in [(path, "本机"), (other, "同事")]:
            (folder / name).write_text(tag + "的修改")
            (folder / "决定" / (tag + ".md")).write_text("另一份资料")
            git(folder, "add", "--", "决定")
            git(folder, "commit", "-m", tag + "更新")
        git(other, "push", "origin", "main")
        before = git(path, "rev-parse", "HEAD")
        plan = op("pull")
        self.assertEqual(plan["overlap"][0]["name"], name)
        self.assertEqual(git(path, "rev-parse", "HEAD"), before)
        confirm = {"local": before, "remote": plan["remote"], "resolution": {name: "both"}}
        (path / "待提交.md").write_text("用户新改动")
        with self.assertRaises(Problem):
            op("merge", **confirm)
        (path / "待提交.md").unlink()
        op("merge", **confirm)
        self.assertEqual(git(path, "status", "--porcelain"), "")
        self.assertEqual((path / name).read_text(), "本机的修改")
        self.assertEqual(len(list((path / "决定").glob("*.md"))), 4)
        self.assertIn("同事的修改", [p.read_text() for p in (path / "决定").glob("*.md")])
        self.assertEqual(git(path, "rev-parse", "HEAD^2"), plan["remote"])
        self.assertEqual(git(remote, "rev-parse", "HEAD"), plan["remote"])

    def test_bot_development_carries_the_exact_file_and_respects_withdrawal(self):
        raw = "当 refund 为空时以 0 计算".encode()
        file = self.other.hub("upload", dict(**self.where, name="验收说明.md", size=len(raw)))["file"]
        self.other.hub("chunk", {"file": file, "idx": 0, "bytes": base64.b64encode(raw).decode()})
        asset = self.other.hub("attach", dict(**self.where, file=file))["post"]
        task = self.other.hub("post", dict(**self.where, reply=asset, body="@小码 按这个版本修改"))["post"]
        ask = self.owner.state()["asks"][0]
        self.owner.hub("handle", {"ask": ask["id"], "version": ask["version"], "action": "accepted"})
        where = dict(**self.where, reply=task, ask=ask["id"])
        value, _ = job_context(self.owner, self.owner.state(), where)
        self.assertEqual(value["references"][0]["fileExcerpt"], raw.decode())
        self.assertEqual(value["references"][0]["version"], 1)
        job = self.owner.local.put(
            "job",
            dict(
                **where, state="done", seat=self.owner.room(self.room)["joined"], published="", references=[asset]
            ),
        )
        self.other.hub("retract", {"post": asset})
        with self.assertRaises(Problem):
            self.owner.local_sendJob(
                {"id": job["id"], "kind": "delivery", "title": "旧结果", "body": "草稿", "version": 2}
            )
        self.assertNotIn("草稿", str(self.other.state()["posts"]))

    def test_offline_bot_answers_from_the_quoted_version_of_a_file(self):
        text = ("说明文档。" * 90 + "\n退款核对使用实付金额减去已成功的退款金额。").encode()
        upload = self.other.hub("upload", {**self.where, "name": "业务口径.md", "size": len(text)})
        self.other.hub("chunk", {"file": upload["file"], "idx": 0, "bytes": base64.b64encode(text).decode()})
        original = self.other.hub("attach", {**self.where, **upload})["post"]
        self.other.hub("post", {**self.where, "reply": original, "body": "@小码 退款核对用什么金额？"})
        run_answer(self.owner, self.owner.state()["asks"][0])
        answer = self.other.state()["posts"][-1]
        self.assertIn("已成功的退款金额", answer["body"])
        self.assertEqual(answer["meta"]["refs"], [original])
        self.other.hub("retract", {"post": original})
        self.assertTrue(self.other.state()["posts"][-1]["removed"])

    def test_table_preview_keeps_quoted_csv_and_missing_workbook_cells(self):
        def preview(name, raw):
            file = self.other.hub("upload", dict(**self.where, name=name, size=len(raw)))["file"]
            self.other.hub("chunk", {"file": file, "idx": 0, "bytes": base64.b64encode(raw).decode()})
            post = self.other.hub("attach", dict(**self.where, file=file))["post"]
            return self.owner.dispatch("local.extract", {"post": post, "table": True})

        data = preview("订单.csv", '门店,说明,净额\r\n"上海,静安","第一行\n""退款""",185\r\n'.encode())
        self.assertEqual(data["sheets"][0]["rows"][1], ["上海,静安", '第一行\n"退款"', "185"])
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as book:
            book.writestr(
                "xl/workbook.xml",
                '<workbook xmlns:r="r"><sheets><sheet name="退款" r:id="r1"/></sheets></workbook>',
            )
            book.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships><Relationship Id="r1" Target="worksheets/sheet2.xml"/></Relationships>',
            )
            book.writestr("xl/sharedStrings.xml", "<sst><si><t>静安</t></si></sst>")
            book.writestr(
                "xl/worksheets/sheet2.xml",
                '<worksheet><row><c t="s" r="A1"><v>0</v></c><c r="C1"><v>185</v></c></row></worksheet>',
            )
        data = preview("订单.xlsx", stream.getvalue())
        self.assertEqual(data["sheets"][0]["name"], "退款")
        self.assertEqual(data["sheets"][0]["rows"][0], ["静安", "", "185"])
        self.assertIn("静安\t\t185", data["text"])

    def test_query_is_scoped_and_daily_rule_is_idempotent(self):
        src = setup(self.owner, self.source)
        state_before = self.db.read_bytes()
        run_answer(self.owner, self.ask("帮我查一下昨天实际消耗多少？跟前天相比变化如何？"))
        answer = self.other.state()["posts"][-1]
        self.assertTrue(answer["meta"]["restricted"])
        for item in ("实扣 120 积分", "发放 1,500 积分", "扣费次数 3 次", "实扣 -50.0%"):
            self.assertIn(item, answer["body"])
        self.assertEqual(self.db.read_bytes(), state_before)
        self.assertNotIn(str(self.path), json.dumps(self.other.state()))
        self.assertEqual(self.other.local.items("source"), [])
        with self.assertRaises(Problem):
            self.other.source(src["id"])
        with self.assertRaises(Problem):
            query_data(self.owner, src, "请查订单号和个人消费明细")
        rule = save_rule(
            self.owner,
            {
                **self.where,
                "at": "10:00",
                "until": date.today().isoformat(),
                "source": src["id"],
                "question": "昨天的汇总",
            },
        )
        execute_rule(self.owner, rule["id"])
        with self.assertRaises(Problem):
            execute_rule(self.owner, rule["id"])
        self.assertEqual(len([p for p in self.other.state()["posts"] if "日报" in p["meta"].get("basis", "")]), 1)
        self.owner.local_sourceAction({"id": src["id"], "action": "disable"})
        self.assertFalse(self.owner.local.get("rule", rule["id"])["enabled"])

    def test_custom_columns_and_changed_access(self):
        src = setup(
            self.owner,
            {
                **self.source,
                "table": "support",
                "fields": [
                    {"column": "failures", "label": "错误数", "unit": "次"},
                    {"column": "tickets", "label": "工单量", "unit": "张"},
                ],
                "keyword": "接口日报",
            },
        )
        self.assertIsNone(resolve_source([src], "发票"))
        response = query_data(self.owner, src, "近三天接口日报的工单量是多少？")
        self.assertIn("工单量 18 张", response)
        self.assertNotIn("错误数", response)
        with self.assertRaises(Problem):
            setup(self.owner, {**self.source, "table": "mixed name"})
        self.other.hub("leaveRoom", {"room": self.room})
        self.owner.hub(
            "roomSettings",
            {"room": self.room, "name": "新群", "previous": [self.owner.me], "people": self.members},
        )
        with self.assertRaises(Problem):
            permission(src, self.owner.room(self.room), self.other.me)

    def test_scoped_daily_breakdown_and_missing_activity(self):
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE totals(day TEXT,biz TEXT,spent INT,issued INT,charge_count INT)")
            for n, rb, mcp in ((1, 46800, 500), (2, 40000, 400)):
                day = (date.today() - timedelta(days=n)).isoformat()
                for name, cost in [("ReachBuddy", rb), ("数据服务", mcp), ("内部测试", 88000000)]:
                    db.execute(
                        "INSERT INTO totals VALUES(?,?,?,?,?)", (day, name, cost, 150000, 232 if n == 1 else 201)
                    )
        config = {**self.source, "table": "totals", "dimension": "biz", "groups": ["ReachBuddy", "数据服务"]}
        source = setup(self.owner, config)
        change = query_data(self.owner, source, "昨天实际消耗为什么涨了？按业务拆分。")
        self.assertIn("ReachBuddy", change)
        self.assertIn("数据服务", change)
        self.assertIn("实扣 +17.0%", change)
        self.assertIn("单次平均", change)
        self.assertNotIn("内部测试", change)
        self.assertIn("47,300", query_data(self.owner, source, "昨天全部开放业务共花了多少积分？"))
        self.assertNotIn("47,300", query_data(self.owner, source, "昨天 ReachBuddy 消耗多少？"))
        self.assertIn("缺少 1 天", query_data(self.owner, source, "过去三天实际消耗是多少？"))
        with self.assertRaises(Problem):
            setup(self.owner, {**config, "dimension": "biz; select 1"})
        with self.assertRaises(Problem):
            setup(self.owner, {**config, "groups": []})

    def test_chinese_periods_do_not_silently_become_yesterday(self):
        source = setup(self.owner, self.source)
        for words, days in [("五", 5), ("十", 10), ("十四", 14), ("二十一", 21), ("三十一", 31)]:
            self.assertIn(
                "缺少 " + str(days - 3) + " 天", query_data(self.owner, source, "近" + words + "天消耗是多少？")
            )
        with self.assertRaises(Problem):
            query_data(self.owner, source, "过去四十天消耗多少？")

    def test_revoke_before_publish(self):
        src = setup(self.owner, self.source)

        def slow(*_):
            self.owner.local_sourceAction({"id": src["id"], "action": "disable"})
            return "尚未发布的汇总"

        with patch("crewloom.automation.query_data", slow):
            run_answer(self.owner, self.ask("昨天实扣多少？"))
        self.assertNotIn("尚未发布的汇总", str(self.other.state()))

    def test_code_read_grant_is_separate_from_development(self):
        path = self.path / "repo"
        path.mkdir()
        (path / "public.md").write_text("门店字段为 store_id")
        (path / "private.md").write_text("不对外的笔记")
        src = setup(self.owner, {"room": self.room, "type": "code", "path": str(path)})
        self.assertFalse(src["askers"])
        setup(
            self.owner,
            {
                **src,
                "keyword": "字段口径",
                "askers": [self.other.me],
                "audience": self.members,
                "allowedFiles": ["public.md"],
            },
        )
        run_answer(self.owner, self.ask("字段口径里的门店编号是什么？"))
        text = self.other.state()["posts"][-1]["body"]
        self.assertIn("store_id", text)
        self.assertNotIn("不对外", text)
        self.assertNotIn(str(path), text)
        self.assertTrue(is_question("@开发搭档 这个功能修复了吗？"))
        for prompt in ("帮我改成门店 ID 可以吗？", "请执行一下", "把表删除试试看？"):
            self.assertFalse(is_question(prompt))

    def test_local_webhook_contracts(self):
        sent = []

        def receive(endpoint, body):
            sent.append(body)
            return {"errcode": 0} if "weixin" in endpoint else {"code": 0}

        send_hook(
            "wecom", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + uid(), "仅本地校验", "", receive
        )
        send_hook("feishu", "https://open.feishu.cn/open-apis/bot/v2/hook/" + uid(), "仅本地校验", uid(), receive)
        self.assertEqual(sent[0]["text"]["content"], "仅本地校验")
        self.assertEqual(sent[1]["content"]["text"], "仅本地校验")
        self.assertTrue(base64.b64decode(sent[1]["sign"]))

    def test_reusing_a_working_copy_does_not_copy_bot_permissions(self):
        workspace = self.path / "rb-web"
        workspace.mkdir()
        (workspace / "README.md").write_text("门店接入")
        origin = setup(
            self.owner,
            {
                **self.where,
                "type": "code",
                "path": str(workspace),
                "keyword": "查询门店",
                "allowedFiles": ["README.md"],
                "askers": [self.other.me],
                "audience": self.members,
            },
        )
        second = self.owner.hub("room", {**self.where, "name": "第二轮", "people": [self.other.me]})
        duplicate = {"id": origin["id"], "room": second["room"]}
        linked = self.owner.dispatch("local.linkDirectory", duplicate)
        self.assertEqual(linked["path"], origin["path"])
        self.assertNotEqual(linked["id"], origin["id"])
        self.assertEqual(self.owner.dispatch("local.linkDirectory", duplicate)["id"], linked["id"])
        for item in ("askers", "audience", "allowedFiles", "keyword"):
            self.assertFalse(linked[item])
        self.assertNotIn(str(workspace), str(self.other.state()))
        with self.assertRaises(Problem):
            self.other.dispatch("local.linkDirectory", duplicate)
        self.owner.local_sourceAction({"action": "remove", "id": linked["id"]})
        self.assertEqual(self.owner.source(origin["id"])["askers"], [self.other.me])
        self.assertTrue((workspace / "README.md").exists())

    def run_development(self, data, execute):
        key = uid()
        with (
            patch("crewloom.jobs.threading.Thread"),
            patch("crewloom.jobs.commands", return_value={"codex": True}),
        ):
            self.owner.local_start({**data, "request": key})
            job = self.app.jobs.running[(self.owner.scope, key)]
        with patch.object(job.execution, "develop", side_effect=execute):
            job.run()
        return self.owner.job(key)

    def test_development_plan_is_saved_and_sent_to_agent(self):
        folder = self.path / "planned-repo"
        folder.mkdir()
        source = setup(self.owner, {**self.where, "path": str(folder), "type": "code"})
        seen = []

        def execute(engine, path, prompt, thread, model):
            seen.append(prompt)
            return "已按计划完成"

        with patch("crewloom.jobs.status", return_value={"git": False}):
            job = self.run_development(
                {
                    **self.where,
                    "folders": [source["id"]],
                    "engine": "codex",
                    "title": "计划卡测试",
                    "task": "完成一项小改动",
                    "plan": {
                        "goal": "让验收入口可见",
                        "evidence": "当前项目群的交付消息",
                        "acceptance": "运行回归并保留结果",
                        "limits": "只改选定目录",
                    },
                },
                execute,
            )
        self.assertEqual(job["plan"]["goal"], "让验收入口可见")
        self.assertIn("开工前计划", seen[0])
        self.assertIn("只改选定目录", seen[0])

    def test_retry_incomplete_repository_keeps_successful_work_and_source_grants(self):
        folders = []
        for name in ("wallet", "insights"):
            path = self.path / name
            path.mkdir()
            source = setup(self.owner, {**self.where, "path": str(path), "type": "code"})
            folders.append(source["id"])
        note = setup(self.owner, {**self.where, "type": "note", "text": "在两个仓库比较退款分值"})
        calls = []

        def execute(engine, path, prompt, thread, model):
            self.assertIn("在两个仓库比较退款分值", prompt)
            calls.append(path.name)
            if len(calls) == 2:
                raise Problem("临时失败", 502)
            return path.name + " 已校验"

        def run(data):
            with patch("crewloom.jobs.status", return_value={"git": False}):
                return self.run_development(data, execute)

        original = run(
            {
                **self.where,
                "folders": folders,
                "engine": "codex",
                "title": "退款检查",
                "task": "核对",
                "notes": [note["id"]],
            }
        )
        self.assertEqual(original["state"], "error")
        self.assertEqual([p["state"] for p in original["parts"]], ["done", "error"])
        fixed = run({"retry": original["id"]})
        self.assertEqual(fixed["state"], "done")
        self.assertEqual(calls, ["wallet", "insights", "insights"])
        self.assertIn("wallet 已校验", fixed["result"])
        self.assertIn("insights 已校验", fixed["result"])
        self.assertEqual(self.owner.job(original["id"])["state"], "error")
        with self.assertRaises(Problem):
            run({"retry": fixed["id"]})
        legacy = self.owner.job(original["id"])
        legacy["id"] = uid()
        legacy["parts"][0]["after"].pop("stamp")
        self.owner.local.put("job", legacy)
        self.assertEqual(run({"retry": legacy["id"]})["state"], "done")
        (self.path / "wallet" / "changed.py").write_text("updated after failure")
        with self.assertRaises(Problem):
            run({"retry": original["id"]})
        self.owner.local_sourceAction({"action": "disable", "id": folders[0]})
        with self.assertRaises(Problem):
            run({"retry": original["id"]})

    def test_retry_checks_branches_and_completed_files_before_any_agent_runs(self):
        def git(folder, *args):
            subprocess.run(
                ["git", "-C", str(folder), "-c", "user.name=Tester", "-c", "user.email=qa@example.invalid", *args],
                check=True,
                capture_output=True,
            )

        first, second = self.path / "wallet", self.path / "insights"
        folders = []
        for folder in [first, second]:
            folder.mkdir()
            git(folder, "init", "-b", "main")
            (folder / "amount.py").write_text("total = 305")
            git(folder, "add", "amount.py")
            git(folder, "commit", "-m", "baseline")
            folders.append(setup(self.owner, {**self.where, "path": str(folder), "type": "code"})["id"])

        calls = []

        def execute(engine, path, prompt, thread, model):
            calls.append(path)
            if path == second:
                raise Problem("临时失败")
            (path / "amount.py").write_text("total = 185")
            return "核对完成"

        data = {**self.where, "folders": folders, "engine": "codex", "title": "退款", "task": "核对"}
        original = self.run_development(data, execute)
        self.assertEqual([part["state"] for part in original["parts"]], ["done", "error"])
        self.assertNotIn("total = 185", str(original))
        retry = {"retry": original["id"]}
        git(second, "switch", "-c", "release")
        with self.assertRaises(Problem):
            self.run_development(retry, execute)
        original["parts"][1]["thread"] = "old-session"
        self.owner.local.put("job", original)
        with self.assertRaises(Problem):
            self.run_development({**data, "previous": original["id"], "folders": [folders[1]]}, execute)
        git(second, "switch", "main")
        git(second, "commit", "--allow-empty", "-m", "different baseline")
        with self.assertRaises(Problem):
            self.run_development(retry, execute)
        git(second, "branch", "-m", "moved")
        git(second, "switch", "-c", "main", "HEAD~1")
        (first / "amount.py").write_text("total = 184")
        with self.assertRaises(Problem):
            self.run_development(retry, execute)
        self.assertEqual(calls, [first, second])

    def test_returned_document_can_be_the_source_of_a_new_code_delivery(self):
        doc = self.owner.hub("publish", {**self.where, "kind": "doc", "title": "需求", "body": "方案"})["post"]
        verdict = self.other.hub("review", {"post": doc, "status": "returned", "body": "需要代码验证"})["post"]
        job = self.owner.local.put(
            "job",
            {
                **self.where,
                "seat": self.owner.room(self.room)["joined"],
                "published": "",
                "state": "done",
                "reply": verdict,
                "ask": "",
            },
        )
        result = self.owner.local_sendJob({"id": job["id"], "kind": "delivery", "title": "修复", "body": "已验证"})
        post = self.other.hub("get", result)
        self.assertEqual(post["reply"], verdict)
        self.assertEqual(post["meta"]["version"], 1)
        self.assertEqual(post["meta"]["previous"], "")

    def test_returned_delivery_continues_its_exact_version(self):
        p = self.owner.hub("publish", {**self.where, "kind": "delivery", "title": "退款修正", "body": "第一版"})[
            "post"
        ]
        verdict = self.other.hub("review", {"post": p, "status": "returned", "body": "需要核对全额退款"})["post"]
        first = self.owner.local.put(
            "job", {**self.where, "seat": self.owner.room(self.room)["joined"], "published": p, "state": "done"}
        )
        update = self.owner.local.put(
            "job", {**first, "id": uid(), "published": "", "previous": first["id"], "reply": verdict, "ask": ""}
        )
        submission = {"id": update["id"], "kind": "delivery", "title": "退款修正和回归", "body": "全额退款已验证"}
        post = self.owner.local_sendJob(submission)["post"]
        self.assertEqual(self.owner.local_sendJob(submission)["post"], post)
        second = self.other.hub("get", {"post": post})
        self.assertEqual(second["meta"]["version"], 2)
        self.assertEqual(second["meta"]["previous"], p)
        self.assertEqual(second["reply"], verdict)
        self.assertEqual(self.other.hub("get", {"post": p})["meta"]["status"], "returned")

    def test_received_text_is_passive_and_deduplicated(self):
        channel = self.owner.local.put(
            "channel",
            dict(
                **self.where,
                seat=self.owner.room(self.room)["joined"],
                direction="receive",
                enabled=True,
                kind="wecom",
                name="服务群",
            ),
        )
        msg = {
            "chattype": "group",
            "chatid": "support",
            "msgtype": "text",
            "msgid": "ext-1",
            "text": {"content": "@小码 请修改数据"},
        }
        self.assertIsNone(wecom_text({"body": msg}, "other"))
        external, text = wecom_text({"body": msg}, "support")
        bridge = Listener(self.owner, channel)
        for _ in range(2):
            bridge.enqueue({"external": external, "text": text})
            bridge.flush()
        state = self.other.state()
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["kind"], "import")
        self.assertEqual(state["asks"], [])
        self.assertNotIn("ext-1", str(state))


if __name__ == "__main__":
    unittest.main()
