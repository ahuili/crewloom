"""Computer Use safety and ownership regressions."""

import json
import tempfile
import unittest
from pathlib import Path

from crewloom.base import Problem, uid
from crewloom.computer import ComputerUse
from crewloom.desktop import Desktop

ROOT = Path(__file__).resolve().parents[1]


class FakeBackend:
    def __init__(self):
        self.executed = []

    def probe(self):
        return {"provider": "crewloom", "available": True, "capabilities": ["click", "input"]}

    def state(self):
        return {"provider": "crewloom", "frontmost": "Test App", "windows": []}

    def screenshot(self):
        return {"mime": "image/png", "data": "c2NyZWVuc2hvdA==", "width": 100, "height": 80}

    def execute(self, plan):
        self.executed.append(plan)
        return {"executed": True, "operation": plan["operation"]}


class ComputerUseTest(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        self.app = Desktop(tmp.name, start=False)
        self.addCleanup(self.app.close)
        self.owner, location = self.account("computer-owner", "桌面搭档", team="本机团队")
        self.room = location["room"]
        invite = self.owner.dispatch("invite", {"team": location["team"], "rooms": [self.room]})
        self.other, _ = self.account("computer-guest", "另一搭档", invite=invite["code"])
        self.backend = FakeBackend()
        self.app.computer = ComputerUse(self.backend)

    def account(self, name, bot, **values):
        cookie, result = self.app.auth(
            "register", dict(name=name, login=name, bot=bot, password=uid(), offline=True, **values)
        )
        return self.app.session(cookie), result["location"]

    def test_probe_and_state_are_read_only_and_have_no_permissions_operation(self):
        boot = self.app.request("boot", {}, "")
        probe = self.owner.dispatch("local.computer", {"action": "probe"})
        state = self.owner.dispatch("local.computer", {"action": "state"})
        screenshot = self.owner.dispatch("local.computer", {"action": "screenshot"})
        self.assertIn("agents", boot)
        self.assertTrue(all({"id", "label", "installed", "runnable", "source"} <= set(agent) for agent in boot["agents"]))
        self.assertEqual(probe["provider"], "crewloom")
        self.assertEqual(state["frontmost"], "Test App")
        self.assertEqual(screenshot["mime"], "image/png")
        self.assertEqual(self.backend.executed, [])
        with self.assertRaises(Problem):
            self.owner.dispatch("local.computer", {"action": "prepare", "operation": "permissions"})

    def test_mutation_requires_owner_confirmation(self):
        plan = self.owner.dispatch(
            "local.computer",
            {"action": "prepare", "operation": "click", "x": 20, "y": 30},
        )
        self.assertEqual(self.backend.executed, [])
        with self.assertRaises(Problem):
            self.owner.dispatch("local.computer", {"action": "confirm", "id": "missing-action"})
        self.assertEqual(self.backend.executed, [])
        result = self.owner.dispatch("local.computer", {"action": "confirm", "id": plan["id"]})
        self.assertTrue(result["executed"])

    def test_confirm_is_one_shot_and_sensitive_text_stays_out_of_audit(self):
        secret = "订单号 2026-PRIVATE-7788"
        plan = self.owner.dispatch(
            "local.computer",
            {"action": "prepare", "operation": "input", "text": secret},
        )
        self.owner.dispatch("local.computer", {"action": "confirm", "id": plan["id"]})
        with self.assertRaises(Problem):
            self.owner.dispatch("local.computer", {"action": "confirm", "id": plan["id"]})
        self.assertEqual(len(self.backend.executed), 1)
        logs = json.dumps(self.owner.local.items("log"), ensure_ascii=False)
        self.assertNotIn(secret, logs)
        self.assertIn(plan["summary"].split("指纹 ", 1)[1].rstrip(")"), logs)

    def test_pending_action_is_scoped_to_the_owner(self):
        plan = self.owner.dispatch(
            "local.computer",
            {"action": "prepare", "operation": "scroll", "delta": 4},
        )
        with self.assertRaises(Problem):
            self.other.dispatch("local.computer", {"action": "confirm", "id": plan["id"]})
        self.assertEqual(self.backend.executed, [])

    def test_prepare_supports_drag_keys_and_hotkeys_without_executing(self):
        actions = [
            ("drag", {"x1": 10, "y1": 20, "x2": 100, "y2": 120}),
            ("key", {"key": "return"}),
            ("hotkey", {"keys": ["COMMAND", "L"]}),
        ]
        for operation, payload in actions:
            plan = self.owner.dispatch("local.computer", {"action": "prepare", "operation": operation, **payload})
            self.assertEqual(plan["operation"], operation)
        self.assertEqual(self.backend.executed, [])

        # Invalid keys must be rejected at prepare() before owner confirmation.
        with self.assertRaises(Problem) as bad_key:
            self.owner.dispatch("local.computer", {"action": "prepare", "operation": "key", "key": "BOGUS_KEY"})
        self.assertEqual(bad_key.exception.code, 400)
        with self.assertRaises(Problem) as bad_hotkey:
            self.owner.dispatch(
                "local.computer",
                {"action": "prepare", "operation": "hotkey", "keys": ["COMMAND", "BOGUS_KEY"]},
            )
        self.assertEqual(bad_hotkey.exception.code, 400)

    def test_sensitive_input_text_is_scrubbed_from_device_store_after_confirm_or_cancel(self):
        secret_done = "SECRET-TOKEN-AFTER-CONFIRM-9911"
        p1 = self.owner.dispatch("local.computer", {"action": "prepare", "operation": "input", "text": secret_done})
        self.owner.dispatch("local.computer", {"action": "confirm", "id": p1["id"]})
        stored_done = self.owner.local.get("computer", p1["id"])
        self.assertNotIn("text", stored_done["payload"])
        self.assertNotIn(secret_done, json.dumps(stored_done, ensure_ascii=False))

        secret_cancel = "SECRET-TOKEN-AFTER-CANCEL-2233"
        p2 = self.owner.dispatch("local.computer", {"action": "prepare", "operation": "input", "text": secret_cancel})
        self.owner.dispatch("local.computer", {"action": "cancel", "id": p2["id"]})
        stored_cancel = self.owner.local.get("computer", p2["id"])
        self.assertEqual(stored_cancel["status"], "cancelled")
        self.assertNotIn("text", stored_cancel["payload"])
        self.assertNotIn(secret_cancel, json.dumps(stored_cancel, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()

