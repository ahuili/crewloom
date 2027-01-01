"""Offline unit tests for Crewloom's public dataset benchmark runner (QASPER v0.3 + Codex GPT)."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from crewloom.base import Problem, dump
from crewloom.public_benchmark import (
    QASPER_V03_SPEC,
    BenchmarkBlockedError,
    CodexRuntimeInfo,
    PublicDatasetSpec,
    load_qasper_slice,
    render_public_markdown,
    run_public_benchmark,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_mini_qasper_archive(directory: Path) -> tuple[Path, PublicDatasetSpec]:
    dev_obj = {
        "2001.00001": {
            "title": "Mini QASPER Grounding Paper",
            "full_text": [
                {"section_name": "Introduction", "paragraphs": ["We study document grounding in meetings."]},
                {"section_name": "Data", "paragraphs": ["Our dataset includes 42 annotated papers."]},
                {"section_name": "Method", "paragraphs": ["We do not fine-tune the encoder on target domains."]},
            ],
            "qas": [
                {
                    "question_id": "q-ext-1",
                    "question": "How many papers are in the dataset?",
                    "answers": [
                        {
                            "answer": {
                                "unanswerable": False,
                                "extractive_spans": ["42"],
                                "yes_no": None,
                                "free_form_answer": "",
                                "evidence": ["Our dataset includes 42 annotated papers."],
                            }
                        }
                    ],
                },
                {
                    "question_id": "q-yn-1",
                    "question": "Do they fine-tune the encoder on target domains?",
                    "answers": [
                        {
                            "answer": {
                                "unanswerable": False,
                                "extractive_spans": [],
                                "yes_no": False,
                                "free_form_answer": "",
                                "evidence": ["We do not fine-tune the encoder on target domains."],
                            }
                        }
                    ],
                },
                {
                    "question_id": "q-unans-1",
                    "question": "What hardware GPU was used for training?",
                    "answers": [
                        {
                            "answer": {
                                "unanswerable": True,
                                "extractive_spans": [],
                                "yes_no": None,
                                "free_form_answer": "",
                                "evidence": [],
                            }
                        }
                    ],
                },
            ],
        }
    }
    member_bytes = dump(dev_obj).encode("utf-8")
    member_sha = hashlib.sha256(member_bytes).hexdigest()
    archive_path = directory / "mini-qasper.tgz"
    with tarfile.open(archive_path, "w:gz") as tf:
        info = tarfile.TarInfo(name="qasper-dev-v0.3.json")
        info.size = len(member_bytes)
        tf.addfile(info, io.BytesIO(member_bytes))
    archive_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    spec = PublicDatasetSpec(
        dataset_id="mini-qasper-test",
        name="MiniQASPER",
        version="0.3-test",
        split="dev",
        language="en",
        license="CC-BY-4.0",
        source_url="https://example.invalid/mini-qasper.tgz",
        homepage_url="https://huggingface.co/datasets/allenai/qasper",
        archive_filename="mini-qasper.tgz",
        archive_sha256=archive_sha,
        member_filename="qasper-dev-v0.3.json",
        member_sha256=member_sha,
        pinned_slice=(
            ("2001.00001", "q-ext-1", "extractive"),
            ("2001.00001", "q-yn-1", "yes_no"),
            ("2001.00001", "q-unans-1", "unanswerable"),
        ),
    )
    return archive_path, spec


class PublicBenchmarkTest(unittest.TestCase):
    def test_qasper_v03_spec_records_provenance_license_checksums_and_balanced_slice(self):
        self.assertEqual(QASPER_V03_SPEC.name, "QASPER")
        self.assertEqual(QASPER_V03_SPEC.version, "0.3")
        self.assertEqual(QASPER_V03_SPEC.license, "CC-BY-4.0")
        self.assertTrue(QASPER_V03_SPEC.source_url.startswith("https://"))
        self.assertEqual(len(QASPER_V03_SPEC.archive_sha256), 64)
        self.assertEqual(len(QASPER_V03_SPEC.member_sha256), 64)
        self.assertEqual(len(QASPER_V03_SPEC.pinned_slice), 10)
        kinds = {item[2] for item in QASPER_V03_SPEC.pinned_slice}
        self.assertEqual(kinds, {"extractive", "free_form", "yes_no", "unanswerable"})

    def test_load_qasper_slice_parses_tasks_and_enforces_sha256(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            archive, spec = _make_mini_qasper_archive(Path(tmp))
            tasks, meta = load_qasper_slice(archive, spec=spec)
            self.assertEqual(len(tasks), 3)
            self.assertEqual(tasks[0].gold_answers, ("42",))
            self.assertEqual(tasks[0].gold_evidence_indices, (1,))
            self.assertEqual(tasks[1].kind, "yes_no")
            self.assertEqual(tasks[1].gold_answers, ("no",))
            self.assertEqual(tasks[1].gold_evidence_indices, (2,))
            self.assertEqual(tasks[2].kind, "unanswerable")
            self.assertEqual(tasks[2].gold_evidence_indices, ())
            self.assertEqual(meta["license"], "CC-BY-4.0")
            self.assertEqual(meta["archive_sha256"], spec.archive_sha256)
            self.assertEqual(meta["member_sha256"], spec.member_sha256)

            # Corrupt checksum must raise BenchmarkBlockedError cleanly.
            bad_spec = PublicDatasetSpec(**{**spec.__dict__, "archive_sha256": "0" * 64})
            with self.assertRaises(BenchmarkBlockedError):
                load_qasper_slice(archive, spec=bad_spec)

    def test_offline_ci_smoke_mode_runs_end_to_end_and_outputs_reports(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            out_dir = Path(tmp) / "smoke-out"
            report = run_public_benchmark(mode="smoke", out_dir=out_dir)
            self.assertEqual(report["status"], "completed")
            self.assertTrue(report["simulated"])
            self.assertEqual(report["mode"], "smoke")
            m = report["metrics"]
            self.assertEqual(m["task_count"], 4)
            self.assertEqual(m["error_count"], 0)
            self.assertEqual(m["answer_correctness"], 1.0)
            self.assertEqual(m["citation_precision"], 1.0)
            self.assertEqual(m["citation_recall"], 1.0)
            self.assertEqual(m["abstention_quality"], 1.0)
            self.assertTrue(report["usage"]["available"])
            self.assertGreater(report["usage"]["input_tokens"], 0)
            self.assertTrue(Path(report["raw_results_path"]).is_file())

            md = render_public_markdown(report)
            self.assertIn("# Crewloom 公开数据集基准测试报告", md)
            self.assertIn("`completed`", md)
            self.assertIn("Token Usage 可得性", md)

            # CLI smoke run writes JSON + Markdown + raw JSONL cleanly.
            cli_out = Path(tmp) / "cli-out"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "crewloom.public_benchmark",
                    "--mode",
                    "smoke",
                    "--format",
                    "both",
                    "--out-dir",
                    str(cli_out),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((cli_out / "public-benchmark-smoke.json").is_file())
            self.assertTrue((cli_out / "public-benchmark-smoke.md").is_file())
            parsed = json.loads((cli_out / "public-benchmark-smoke.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["status"], "completed")

    def test_live_mode_reports_blocked_without_fake_scores_on_missing_login_or_network(self):
        # 1) Codex CLI not logged in -> blocked, metrics=None.
        unauthed = CodexRuntimeInfo(
            available=True,
            logged_in=False,
            codex_version="codex-cli 0.180.0",
            model="gpt-5.4",
            cli_args=("exec",),
            blocked_reason="Codex CLI 尚未登录，无法运行真实 GPT 基准评测。",
        )
        with patch("crewloom.public_benchmark.probe_codex_cli", return_value=unauthed):
            rep = run_public_benchmark(mode="live")
        self.assertEqual(rep["status"], "blocked")
        self.assertIsNone(rep["metrics"])
        self.assertIn("尚未登录", rep["blocked_reason"])
        md = render_public_markdown(rep)
        self.assertIn("BLOCKED:", md)
        self.assertIn("未生成伪造分数", md)

        # 2) Logged in, but dataset missing and network disabled -> blocked, metrics=None.
        authed = CodexRuntimeInfo(
            available=True,
            logged_in=True,
            codex_version="codex-cli 0.180.0",
            model="gpt-5.4",
            cli_args=("exec",),
        )
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            with patch("crewloom.public_benchmark.probe_codex_cli", return_value=authed):
                rep2 = run_public_benchmark(mode="live", cache_dir=Path(tmp) / "empty-cache", allow_download=False)
            self.assertEqual(rep2["status"], "blocked")
            self.assertIsNone(rep2["metrics"])

            # 3) All live Codex executions fail (e.g. network down / auth expired) -> blocked, metrics=None.
            archive, spec = _make_mini_qasper_archive(Path(tmp))
            with (
                patch("crewloom.public_benchmark.probe_codex_cli", return_value=authed),
                patch("crewloom.public_benchmark.ensure_qasper_archive", return_value=archive),
                patch("crewloom.public_benchmark.QASPER_V03_SPEC", spec),
                patch("crewloom.public_benchmark.load_qasper_slice", side_effect=lambda p, **kw: load_qasper_slice(p, spec=spec, **kw)),
                patch("crewloom.runners.Execution.model", side_effect=Problem("网络不可用，连接超时。", 502)),
            ):
                rep3 = run_public_benchmark(mode="live", out_dir=Path(tmp) / "fail-out")
            self.assertEqual(rep3["status"], "blocked")
            self.assertIsNone(rep3["metrics"])
            self.assertIn("均失败", rep3["blocked_reason"])
            self.assertTrue(Path(rep3["raw_results_path"]).is_file())

    def test_public_benchmark_has_no_orca_runtime_dependencies(self):
        src = (ROOT / "crewloom" / "public_benchmark.py").read_text(encoding="utf-8")
        self.assertNotIn("ORCA_CLI_COMMAND", src)
        self.assertNotIn("orca computer", src)
        self.assertNotIn("orca_session_id", src)


if __name__ == "__main__":
    unittest.main()
