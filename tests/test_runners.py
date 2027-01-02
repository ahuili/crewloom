"""Local Agent discovery and provider boundary regressions."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from crewloom.base import Problem
from crewloom.runners import Execution, agent_status, deepseek_invocation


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

    def test_native_deepseek_invocation_uses_ephemeral_model_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            command = Path(temp) / "DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
            command.parent.mkdir(parents=True)
            command.write_text("#!/bin/sh\n")
            with deepseek_invocation(
                [str(command)],
                model="llm/example-deepseek-v4",
                permission_mode="read-only",
                approval_policy="never",
            ) as args:
                self.assertEqual(args[0], str(command))
                self.assertEqual(args[1:3], ["--patch", args[2]])
                self.assertIn("--profile", args)
                patch_path = Path(args[2])
                self.assertTrue(patch_path.is_file())
                self.assertIn("llm/example-deepseek-v4", patch_path.read_text())
            self.assertFalse(patch_path.exists())

    def test_deepseek_readonly_model_retries_transient_cli_failure(self):
        class FlakyExecution(Execution):
            def __init__(self):
                super().__init__()
                self.calls = 0

            def process(self, args, prompt, cwd, timeout, stream=False):
                self.calls += 1
                if self.calls == 1:
                    raise Problem("transient", 502)
                return '{"answer":"ok","sources":[]}'

        run = FlakyExecution()
        with tempfile.TemporaryDirectory() as temp, patch("crewloom.runners.commands", return_value={"deepseek": ["dsh"]}):
            result = run.model(PrivateSettings("deepseek"), Path(temp), "read the project")
        self.assertIn('"answer":"ok"', result)
        self.assertEqual(run.calls, 2)

    def test_non_model_agent_is_rejected_for_chat_answers(self):
        run = Execution()
        with tempfile.TemporaryDirectory() as temp, patch("crewloom.runners.commands", return_value={"agy": ["agy"]}), self.assertRaises(Problem):
            run.model(PrivateSettings("agy"), Path(temp), "answer")


if __name__ == "__main__":
    unittest.main()
