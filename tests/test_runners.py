"""Local Agent discovery and provider boundary regressions."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from crewloom.base import Problem
from crewloom.runners import Execution, agent_status


class PrivateSettings:
    def __init__(self, provider):
        self.provider = provider

    def get(self, kind, key, default=None):
        return {"provider": self.provider, "model": "", "url": "", "auth": False}

    def secret(self, name):
        return ""


class RunnerTest(unittest.TestCase):
    def test_agent_status_marks_installed_desktop_apps_without_a_command(self):
        agents = {"deepseek": ("DeepSeek Harness", "DeepSeek Harness.app", "dsh")}
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "DeepSeek Harness.app").mkdir()
            with patch("crewloom.runners.AGENTS", agents), patch("crewloom.runners.APP_DIRS", (Path(temp),)):
                statuses = agent_status({})
                self.assertEqual(statuses[0]["runnable"], False)
                self.assertEqual(statuses[0]["canAnswer"], False)
                statuses = agent_status({"deepseek": ["dsh"]})
                self.assertEqual(statuses[0]["runnable"], True)
                self.assertEqual(statuses[0]["canAnswer"], True)

    def test_deepseek_model_uses_its_own_headless_cli(self):
        run = Execution()
        with tempfile.TemporaryDirectory() as temp, patch("crewloom.runners.commands", return_value={"deepseek": ["dsh"]}), patch.object(run, "process", return_value="answer") as process:
            result = run.model(PrivateSettings("deepseek"), Path(temp), "read the project")
        self.assertEqual(result, "answer")
        args = process.call_args.args[0]
        self.assertEqual(args[:3], ["dsh", "headless", "--permission-mode"])
        self.assertIn("read-only", args)

    def test_non_model_agent_is_rejected_for_chat_answers(self):
        run = Execution()
        with tempfile.TemporaryDirectory() as temp, patch("crewloom.runners.commands", return_value={"agy": ["agy"]}), self.assertRaises(Problem):
            run.model(PrivateSettings("agy"), Path(temp), "answer")


if __name__ == "__main__":
    unittest.main()
