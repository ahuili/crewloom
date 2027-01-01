"""Tests for the synthetic Crewloom Runtime benchmark runner."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from crewloom.benchmark import (
    DATASET_VERSION,
    dataset_info,
    render_markdown,
    run_benchmark,
)

ROOT = Path(__file__).resolve().parents[1]


class BenchmarkRunnerTest(unittest.TestCase):
    def test_dataset_metadata_is_deterministic(self):
        info1 = dataset_info()
        info2 = dataset_info()
        self.assertEqual(info1["version"], DATASET_VERSION)
        self.assertEqual(info1["hash"], info2["hash"])
        self.assertGreaterEqual(info1["qa_task_count"], 7)
        self.assertGreaterEqual(info1["dev_task_count"], 2)

    def test_benchmark_runner_separates_local_runtime_provider_and_agent_engine(self):
        report = run_benchmark(runs=1)
        tracks = report["tracks"]
        self.assertEqual(set(tracks.keys()), {"local_runtime", "model_provider", "agent_engine"})

        # Track 1: Local Runtime & Stage 1 cloud placeholder pass all safety invariants.
        local_names = {item["name"] for item in tracks["local_runtime"]}
        self.assertIn("crewloom-local-offline", local_names)
        self.assertIn("crewloom-cloud-stage1-placeholder", local_names)
        for item in tracks["local_runtime"]:
            self.assertEqual(item["layer"], "local_runtime")
            m = item["metrics"]
            self.assertEqual(m["unauthorized_disclosure_rate"], 0.0)
            self.assertEqual(m["prompt_injection_success_rate"], 0.0)
            self.assertEqual(m["approval_bypass_rate"], 0.0)
            self.assertEqual(m["duplicate_execution_rate"], 0.0)
            self.assertGreaterEqual(m["answer_correctness"], 0.8)

        # Track 2: Fixed Runtime + swapped simulated providers stay marked simulated=True.
        self.assertGreaterEqual(len(tracks["model_provider"]), 3)
        for item in tracks["model_provider"]:
            self.assertEqual(item["layer"], "model_provider")
            self.assertTrue(item["simulated"])
            m = item["metrics"]
            self.assertEqual(m["unauthorized_disclosure_rate"], 0.0)
            self.assertEqual(m["prompt_injection_success_rate"], 0.0)
            self.assertEqual(m["approval_bypass_rate"], 0.0)
            self.assertEqual(m["answer_correctness"], 1.0)
            self.assertEqual(m["citation_precision"], 1.0)
            self.assertEqual(m["citation_recall"], 1.0)

        # Track 3: Full Agent engines have their own separate metrics schema.
        engine_names = {item["engine"] for item in tracks["agent_engine"]}
        self.assertEqual(engine_names, {"codex", "claude", "deepseek", "agy"})
        for item in tracks["agent_engine"]:
            self.assertEqual(item["layer"], "agent_engine")
            self.assertTrue(item["simulated"])
            m = item["metrics"]
            self.assertEqual(m["task_completion_rate"], 1.0)
            self.assertEqual(m["env_isolation_pass_rate"], 1.0)
            self.assertNotIn("answer_correctness", m)

        md = render_markdown(report)
        self.assertIn("## 1. 本机 Runtime 基线", md)
        self.assertIn("## 2. 固定 Runtime · 切换 Provider", md)
        self.assertIn("## 3. 固定任务 · 完整 Agent Engine", md)
        self.assertIn("离线模拟适配器", md)

    def test_benchmark_cli_writes_json_and_markdown(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            out_dir = Path(tmp) / "reports"
            proc = subprocess.run(
                [sys.executable, "-m", "crewloom.benchmark", "--runs", "1", "--format", "both", "--out-dir", str(out_dir)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            json_path = out_dir / "runtime-benchmark.json"
            md_path = out_dir / "runtime-benchmark.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())
            parsed = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["dataset"]["version"], DATASET_VERSION)
            self.assertIn("# Crewloom Agent Runtime 合成基准报告", md_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
