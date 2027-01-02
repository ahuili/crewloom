"""Offline unit tests for Crewloom's multi-dataset public benchmark runner & comparable adapters."""

from __future__ import annotations

import hashlib
import io
import json
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from crewloom.base import Problem, dump
from crewloom.public_benchmark import (
    ADAPTER_IDS,
    BOOLQ_SPEC,
    CMRC2018_SPEC,
    DATASET_SPECS,
    DEFAULT_ADAPTER_ID,
    DRCD_SPEC,
    QASPER_V03_SPEC,
    SQUAD_V2_SPEC,
    AdapterRuntimeInfo,
    BenchmarkBlockedError,
    CodexRuntimeInfo,
    PublicDatasetSpec,
    PublicTask,
    TaskExecutionResult,
    _classify_yes_no,
    _is_abstention,
    _score_task,
    _token_f1,
    load_boolq_slice,
    load_cmrc2018_slice,
    load_drcd_slice,
    load_qasper_slice,
    load_squad_v2_slice,
    render_matrix_markdown,
    render_public_markdown,
    run_benchmark_matrix,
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
        dataset_key="qasper",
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
        full_split_count=100,
    )
    return archive_path, spec


def _make_mini_squad_json(directory: Path) -> tuple[Path, PublicDatasetSpec]:
    squad_obj = {
        "version": "v2.0",
        "data": [
            {
                "title": "Mini_Normans",
                "paragraphs": [
                    {
                        "context": "Normandy is a region in France.",
                        "qas": [
                            {
                                "id": "sq-ans-1",
                                "question": "In what country is Normandy located?",
                                "is_impossible": False,
                                "answers": [{"text": "France", "answer_start": 24}],
                            }
                        ],
                    },
                    {
                        "context": "The Normans descended from Norse raiders.",
                        "qas": [
                            {
                                "id": "sq-imp-1",
                                "question": "What mountain range covers Normandy?",
                                "is_impossible": True,
                                "answers": [],
                            }
                        ],
                    },
                ],
            }
        ],
    }
    path = directory / "mini-squad-v2.json"
    path.write_text(dump(squad_obj), encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    spec = PublicDatasetSpec(
        dataset_id="mini-squad-v2-test",
        dataset_key="squad_v2",
        name="MiniSQuAD",
        version="2.0-test",
        split="dev",
        language="en",
        license="CC-BY-SA-4.0",
        source_url="https://example.invalid/mini-squad.json",
        homepage_url="https://rajpurkar.github.io/SQuAD-explorer/",
        archive_filename="mini-squad-v2.json",
        archive_sha256=sha,
        member_filename="",
        member_sha256="",
        pinned_slice=(
            ("Mini_Normans", "sq-ans-1", "extractive"),
            ("Mini_Normans", "sq-imp-1", "unanswerable"),
        ),
        full_split_count=50,
    )
    return path, spec


def _make_mini_cmrc_json(directory: Path) -> tuple[Path, PublicDatasetSpec]:
    data = []
    for i in range(15):
        data.append(
            {
                "id": f"DEV_{i}",
                "title": f"条目{i}",
                "paragraphs": [
                    {
                        "id": f"DEV_{i}",
                        "context": f"条目{i}正文：广茂铁路全长364.6公里。" if i == 2 else f"条目{i}背景资料：这是第{i}条干扰文档。",
                        "qas": [
                            {
                                "id": f"DEV_{i}_QUERY_0",
                                "question": "广茂铁路全长多少公里？" if i == 2 else f"条目{i}是什么？",
                                "answers": [{"text": "364.6公里" if i == 2 else f"第{i}条干扰文档", "answer_start": 0}],
                            }
                        ],
                    }
                ],
            }
        )
    path = directory / "mini-cmrc2018.json"
    path.write_text(dump({"version": "v1.0", "data": data}), encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    spec = PublicDatasetSpec(
        dataset_id="mini-cmrc2018-test",
        dataset_key="cmrc2018",
        name="MiniCMRC2018",
        version="1.0-test",
        split="dev",
        language="zh-CN",
        license="CC-BY-SA-4.0",
        source_url="https://example.invalid/mini-cmrc2018.json",
        homepage_url="https://github.com/ymcui/cmrc2018",
        archive_filename="mini-cmrc2018.json",
        archive_sha256=sha,
        member_filename="",
        member_sha256="",
        pinned_slice=(("DEV_2", "DEV_2_QUERY_0", "extractive"),),
        full_split_count=15,
        abstention_supported=False,
    )
    return path, spec


def _make_mini_boolq_zip(directory: Path) -> tuple[Path, PublicDatasetSpec]:
    rows = []
    for i in range(15):
        if i == 1:
            rows.append({"idx": 1, "question": "is house tax and property tax the same", "passage": "Property tax -- Property tax or house tax is a local tax.", "label": True})
        elif i == 5:
            rows.append({"idx": 5, "question": "is barqs root beer a pepsi product", "passage": "Barq's -- Barq's is owned by The Coca-Cola Company.", "label": False})
        else:
            rows.append({"idx": i, "question": f"sample question {i}", "passage": f"Distractor {i} -- Background note {i}.", "label": bool(i % 2)})
    member_bytes = ("\n".join(dump(r) for r in rows) + "\n").encode("utf-8")
    member_sha = hashlib.sha256(member_bytes).hexdigest()
    zip_path = directory / "mini-boolq.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("BoolQ/val.jsonl", member_bytes)
    archive_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    spec = PublicDatasetSpec(
        dataset_id="mini-boolq-test",
        dataset_key="boolq",
        name="MiniBoolQ",
        version="superglue-v2-test",
        split="val",
        language="en",
        license="CC-BY-SA-3.0",
        source_url="https://example.invalid/mini-boolq.zip",
        homepage_url="https://super.gluebenchmark.com/tasks",
        archive_filename="mini-boolq.zip",
        archive_sha256=archive_sha,
        member_filename="BoolQ/val.jsonl",
        member_sha256=member_sha,
        pinned_slice=(("1", "boolq-val-1", "yes_no"), ("5", "boolq-val-5", "yes_no")),
        full_split_count=15,
        abstention_supported=False,
    )
    return zip_path, spec


def _make_mini_drcd_json(directory: Path) -> tuple[Path, PublicDatasetSpec]:
    drcd_obj = {
        "version": "1.3",
        "data": [
            {
                "id": "1149",
                "title": "馬祖列島",
                "paragraphs": [
                    {"id": "1149-1", "context": "馬祖列島位於台灣海峽西北方。", "qas": []},
                    {
                        "id": "1149-2",
                        "context": "擺暝是馬祖地區在元宵節前後舉行的重要傳統慶典活動。",
                        "qas": [
                            {
                                "id": "1149-19-1",
                                "question": "擺暝這一個活動會在什麼時間前後舉行？",
                                "answers": [{"text": "元宵節", "answer_start": 9}],
                            }
                        ],
                    },
                    {"id": "1149-3", "context": "島上交通以海運及空運為主。", "qas": []},
                ],
            }
        ],
    }
    path = directory / "mini-drcd.json"
    path.write_text(dump(drcd_obj), encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    spec = PublicDatasetSpec(
        dataset_id="mini-drcd-test",
        dataset_key="drcd",
        name="MiniDRCD",
        version="1.3-test",
        split="dev",
        language="zh-TW",
        license="CC-BY-SA-3.0",
        source_url="https://example.invalid/mini-drcd.json",
        homepage_url="https://github.com/DRCKnowledgeTeam/DRCD",
        archive_filename="mini-drcd.json",
        archive_sha256=sha,
        member_filename="",
        member_sha256="",
        pinned_slice=(("1149", "1149-19-1", "extractive"),),
        full_split_count=10,
        abstention_supported=False,
    )
    return path, spec


class PublicBenchmarkTest(unittest.TestCase):
    def test_qasper_v03_spec_records_provenance_license_checksums_and_balanced_slice(self):
        self.assertEqual(DEFAULT_ADAPTER_ID, "crewloom-codex-gpt")
        self.assertEqual(set(DATASET_SPECS.keys()), {"qasper", "squad_v2", "cmrc2018", "boolq", "drcd"})
        for spec in (QASPER_V03_SPEC, SQUAD_V2_SPEC, CMRC2018_SPEC, BOOLQ_SPEC, DRCD_SPEC):
            self.assertTrue(spec.source_url.startswith("https://"))
            self.assertEqual(len(spec.archive_sha256), 64)
            self.assertEqual(len(spec.pinned_slice), 50)
            self.assertEqual(len({(a, b) for a, b, _ in spec.pinned_slice}), 50)
            self.assertGreater(spec.full_split_count, len(spec.pinned_slice))
            self.assertIn("CC-BY", spec.license)

        self.assertEqual(QASPER_V03_SPEC.name, "QASPER")
        self.assertEqual(QASPER_V03_SPEC.version, "0.3")
        self.assertEqual(QASPER_V03_SPEC.license, "CC-BY-4.0")
        self.assertEqual(len(QASPER_V03_SPEC.member_sha256), 64)
        kinds = {item[2] for item in QASPER_V03_SPEC.pinned_slice}
        self.assertEqual(kinds, {"extractive", "free_form", "yes_no", "unanswerable"})

        squad_kinds = {item[2] for item in SQUAD_V2_SPEC.pinned_slice}
        self.assertEqual(squad_kinds, {"extractive", "unanswerable"})
        self.assertEqual(sum(1 for _, _, k in SQUAD_V2_SPEC.pinned_slice if k == "extractive"), 30)
        self.assertEqual(sum(1 for _, _, k in SQUAD_V2_SPEC.pinned_slice if k == "unanswerable"), 20)
        self.assertEqual(CMRC2018_SPEC.language, "zh-CN")
        self.assertFalse(CMRC2018_SPEC.abstention_supported)
        self.assertEqual(BOOLQ_SPEC.license, "CC-BY-SA-3.0")
        self.assertEqual(len(BOOLQ_SPEC.member_sha256), 64)
        self.assertFalse(BOOLQ_SPEC.abstention_supported)
        self.assertEqual(DRCD_SPEC.language, "zh-TW")
        self.assertEqual(DRCD_SPEC.license, "CC-BY-SA-3.0")
        self.assertFalse(DRCD_SPEC.abstention_supported)

    def test_load_qasper_squad_and_cmrc_slices_and_enforce_sha256(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            root = Path(tmp)
            archive, q_spec = _make_mini_qasper_archive(root)
            tasks, meta = load_qasper_slice(archive, spec=q_spec)
            self.assertEqual(len(tasks), 3)
            self.assertEqual(tasks[0].gold_answers, ("42",))
            self.assertEqual(tasks[0].gold_evidence_indices, (1,))
            self.assertEqual(tasks[1].kind, "yes_no")
            self.assertEqual(tasks[1].gold_answers, ("no",))
            self.assertEqual(tasks[1].gold_evidence_indices, (2,))
            self.assertEqual(tasks[2].kind, "unanswerable")
            self.assertEqual(tasks[2].gold_evidence_indices, ())
            self.assertFalse(meta["is_complete_dataset"])
            self.assertEqual(meta["license"], "CC-BY-4.0")
            self.assertEqual(meta["archive_sha256"], q_spec.archive_sha256)
            self.assertEqual(meta["member_sha256"], q_spec.member_sha256)

            bad_spec = PublicDatasetSpec(**{**q_spec.__dict__, "archive_sha256": "0" * 64})
            with self.assertRaises(BenchmarkBlockedError):
                load_qasper_slice(archive, spec=bad_spec)

            squad_path, s_spec = _make_mini_squad_json(root)
            s_tasks, s_meta = load_squad_v2_slice(squad_path, spec=s_spec)
            self.assertEqual(len(s_tasks), 2)
            self.assertEqual(s_tasks[0].gold_answers, ("France",))
            self.assertEqual(s_tasks[0].gold_evidence_indices, (0,))
            self.assertEqual(s_tasks[1].kind, "unanswerable")
            self.assertEqual(s_tasks[1].gold_evidence_indices, ())
            self.assertEqual(s_meta["license"], "CC-BY-SA-4.0")
            with self.assertRaises(BenchmarkBlockedError):
                load_squad_v2_slice(squad_path, spec=PublicDatasetSpec(**{**s_spec.__dict__, "archive_sha256": "f" * 64}))

            cmrc_path, c_spec = _make_mini_cmrc_json(root)
            c_tasks, c_meta = load_cmrc2018_slice(cmrc_path, spec=c_spec)
            self.assertEqual(len(c_tasks), 1)
            self.assertEqual(len(c_tasks[0].paragraphs), 12)
            gold_idx = c_tasks[0].gold_evidence_indices[0]
            self.assertNotEqual(gold_idx, 0)
            self.assertIn("364.6公里", c_tasks[0].paragraphs[gold_idx])
            self.assertFalse(c_meta["abstention_supported"])
            self.assertGreater(_token_f1("广茂铁路全长364.6公里。", "364.6公里"), 0.5)
            with self.assertRaises(BenchmarkBlockedError):
                load_cmrc2018_slice(cmrc_path, spec=PublicDatasetSpec(**{**c_spec.__dict__, "archive_sha256": "e" * 64}))

            boolq_path, b_spec = _make_mini_boolq_zip(root)
            b_tasks, b_meta = load_boolq_slice(boolq_path, spec=b_spec)
            self.assertEqual(len(b_tasks), 2)
            self.assertEqual(len(b_tasks[0].paragraphs), 12)
            self.assertEqual(b_tasks[0].kind, "yes_no")
            self.assertEqual(b_tasks[0].gold_answers, ("yes",))
            self.assertEqual(b_tasks[1].gold_answers, ("no",))
            self.assertIn("Property tax", b_tasks[0].paragraphs[b_tasks[0].gold_evidence_indices[0]])
            self.assertEqual(b_meta["license"], "CC-BY-SA-3.0")
            self.assertEqual(b_meta["member_sha256"], b_spec.member_sha256)
            self.assertFalse(b_meta["is_complete_dataset"])
            with self.assertRaises(BenchmarkBlockedError):
                load_boolq_slice(boolq_path, spec=PublicDatasetSpec(**{**b_spec.__dict__, "archive_sha256": "a" * 64}))
            with self.assertRaises(BenchmarkBlockedError):
                load_boolq_slice(boolq_path, spec=PublicDatasetSpec(**{**b_spec.__dict__, "member_sha256": "b" * 64}))

            drcd_path, d_spec = _make_mini_drcd_json(root)
            d_tasks, d_meta = load_drcd_slice(drcd_path, spec=d_spec)
            self.assertEqual(len(d_tasks), 1)
            self.assertEqual(len(d_tasks[0].paragraphs), 3)
            self.assertEqual(d_tasks[0].gold_evidence_indices, (1,))
            self.assertEqual(d_tasks[0].gold_answers, ("元宵節",))
            self.assertEqual(d_meta["language"], "zh-TW")
            self.assertEqual(d_meta["license"], "CC-BY-SA-3.0")
            with self.assertRaises(BenchmarkBlockedError):
                load_drcd_slice(drcd_path, spec=PublicDatasetSpec(**{**d_spec.__dict__, "archive_sha256": "c" * 64}))

    def test_offline_ci_smoke_mode_runs_end_to_end_and_outputs_reports(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            out_dir = Path(tmp) / "smoke-out"
            report = run_public_benchmark(mode="smoke", out_dir=out_dir)
            self.assertEqual(report["status"], "completed")
            self.assertTrue(report["simulated"])
            self.assertEqual(report["mode"], "smoke")
            self.assertEqual(report["adapter"]["adapter_id"], DEFAULT_ADAPTER_ID)
            m = report["metrics"]
            self.assertEqual(m["task_count"], 4)
            self.assertEqual(m["error_count"], 0)
            self.assertEqual(m["task_success_rate"], 1.0)
            self.assertEqual(m["answer_correctness"], 1.0)
            self.assertEqual(m["citation_precision"], 1.0)
            self.assertEqual(m["citation_recall"], 1.0)
            self.assertEqual(m["abstention_quality"], 1.0)
            self.assertEqual(report["metric_provenance"]["human_semantic_equivalence"], "manual_unavailable")
            self.assertTrue(report["usage"]["available"])
            self.assertGreater(report["usage"]["input_tokens"], 0)
            self.assertTrue(Path(report["raw_results_path"]).is_file())

            md = render_public_markdown(report)
            self.assertIn("# Crewloom 公开数据集基准测试报告", md)
            self.assertIn("`completed`", md)
            self.assertIn("Token Usage 可得性", md)
            self.assertIn("manual_unavailable", md)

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

            archive, spec = _make_mini_qasper_archive(Path(tmp))
            with (
                patch("crewloom.public_benchmark.probe_codex_cli", return_value=authed),
                patch("crewloom.public_benchmark.ensure_qasper_archive", return_value=archive),
                patch("crewloom.public_benchmark.QASPER_V03_SPEC", spec),
                patch(
                    "crewloom.public_benchmark.load_qasper_slice",
                    side_effect=lambda p, **kw: load_qasper_slice(p, spec=spec, **kw),
                ),
                patch("crewloom.runners.Execution.model", side_effect=Problem("网络不可用，连接超时。", 502)),
            ):
                rep3 = run_public_benchmark(mode="live", out_dir=Path(tmp) / "fail-out")
            self.assertEqual(rep3["status"], "blocked")
            self.assertIsNone(rep3["metrics"])
            self.assertIn("均失败", rep3["blocked_reason"])
            self.assertTrue(Path(rep3["raw_results_path"]).is_file())

    def test_matrix_runner_runs_available_adapters_and_reports_unavailable_as_blocked_null(self):
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            root = Path(tmp)
            cmrc_path, c_spec = _make_mini_cmrc_json(root)
            fake_agy = root / "fake_agy.py"
            fake_agy.write_text(
                "#!" + sys.executable + "\n"
                """
import json, sys
prompt = sys.argv[-1]
raw = prompt.split("以下是引用材料\\n", 1)[-1]
data = json.loads(raw)
src = [m["id"] for m in data["messages"] if "364.6" in m["text"]]
ans = {"answer": "广茂铁路全长364.6公里。", "sources": src}
print(json.dumps({"status": "SUCCESS", "response": json.dumps(ans, ensure_ascii=False), "usage": {"input_tokens": 120, "output_tokens": 18, "thinking_tokens": 5}}, ensure_ascii=False))
""",
                encoding="utf-8",
            )
            fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

            def fake_probe(adapter_id, *, model_override="", timeout_s=125):
                if adapter_id == "crewloom-offline":
                    return AdapterRuntimeInfo(
                        adapter_id="crewloom-offline",
                        track="crewloom_runtime",
                        provider="offline",
                        available=True,
                        logged_in=True,
                        cli_version="builtin",
                        model="crewloom-offline-retrieval",
                        cli_args=(),
                    )
                if adapter_id == "agy-cli":
                    return AdapterRuntimeInfo(
                        adapter_id="agy-cli",
                        track="comparable_local_agent",
                        provider="agy",
                        available=True,
                        logged_in=True,
                        cli_version="1.6.7-sim",
                        model="agy-sim",
                        cli_args=("--sandbox",),
                    )
                return AdapterRuntimeInfo(
                    adapter_id=adapter_id,
                    track="runtime_provider_swap",
                    provider=adapter_id,
                    available=True,
                    logged_in=False,
                    cli_version="1.0",
                    model="default",
                    cli_args=(),
                    blocked_reason=f"{adapter_id} 未登录。",
                )

            with (
                patch("crewloom.public_benchmark.probe_adapter", side_effect=fake_probe),
                patch(
                    "crewloom.public_benchmark.load_dataset_slice",
                    side_effect=lambda ds, **kw: load_cmrc2018_slice(cmrc_path, spec=c_spec),
                ),
                patch("crewloom.public_benchmark.commands", return_value={"agy": [sys.executable, str(fake_agy)]}),
            ):
                matrix = run_benchmark_matrix(
                    datasets=("cmrc2018",),
                    adapters=("crewloom-offline", "agy-cli", "crewloom-claude"),
                    workers=2,
                    out_dir=root / "matrix-out",
                )

            self.assertEqual(matrix["status"], "completed")
            self.assertEqual(matrix["default_runtime_adapter"], "crewloom-codex-gpt")
            by_ad = {r["adapter"]["adapter_id"]: r for r in matrix["runs"]}
            self.assertEqual(by_ad["crewloom-offline"]["status"], "completed")
            self.assertEqual(by_ad["crewloom-offline"]["metrics"]["citation_recall"], 1.0)
            self.assertIsNone(by_ad["crewloom-offline"]["metrics"]["abstention_quality"])

            self.assertEqual(by_ad["agy-cli"]["status"], "completed")
            self.assertEqual(by_ad["agy-cli"]["metrics"]["answer_correctness"], 1.0)
            self.assertEqual(by_ad["agy-cli"]["metrics"]["citation_precision"], 1.0)
            self.assertEqual(by_ad["agy-cli"]["usage"]["input_tokens"], 120)
            self.assertEqual(by_ad["agy-cli"]["usage"]["reasoning_output_tokens"], 5)

            self.assertEqual(by_ad["crewloom-claude"]["status"], "blocked")
            self.assertIsNone(by_ad["crewloom-claude"]["metrics"])
            self.assertIn("未登录", by_ad["crewloom-claude"]["blocked_reason"])

            md = render_matrix_markdown(matrix)
            self.assertIn("`blocked` | `null`", md)
            self.assertIn("`agy-cli`", md)
            self.assertIn("`crewloom-offline`", md)

    def test_evaluator_yes_no_leading_polarity_english_abstention_and_strict_extractive(self):
        # 1) Leading yes/no polarity must not be flipped by later negation in explanation.
        self.assertEqual(_classify_yes_no("Yes, although it does not require fine-tuning."), "yes")
        self.assertEqual(_classify_yes_no("Yes. There is no upper bound on participants."), "yes")
        self.assertEqual(
            _classify_yes_no("可以。根据纽约州法律，未满21岁者禁止购买酒精，但父母提供时没有法律禁止。"),
            "yes",
        )
        self.assertEqual(_classify_yes_no("是。论文支持该结论。不过未给出单独的统计量。"), "yes")
        self.assertEqual(_classify_yes_no("No, the experiments do not focus on a single domain."), "no")
        self.assertEqual(_classify_yes_no("一般不需要专门磨合。"), "no")
        self.assertIsNone(_classify_yes_no("No evidence is provided in the passages."))
        self.assertIsNone(_classify_yes_no("The provided materials do not mention whether it is based on a true story."))

        # 2) English & Chinese abstention detection covers genuine abstentions without false positives on broad phrases.
        for english_abstain in (
            "The provided materials do not mention the training GPU.",
            "The passage does not specify the learning rate.",
            "This paper doesn't state how many annotators were hired.",
            "The provided text does not contain information about the budget.",
            "The source materials do not provide the release date.",
            "Insufficient information in the room messages to determine the budget.",
            "It cannot be answered from the provided text.",
            "The exact count is not stated in the excerpts.",
        ):
            self.assertTrue(_is_abstention(english_abstain, (0,)), english_abstain)
        for zh_abstain in (
            "材料仅介绍背景，缺少相关依据。",
            "材料仅提到作者姓名，未提及训练数据量。",
            "没有相关依据可以确认该数值。",
            "无相关证据支持这一结论。",
            "材料未包含该项目的预算细节。",
            "文中未列出具体的超参数。",
        ):
            self.assertTrue(_is_abstention(zh_abstain, (0,)), zh_abstain)
        for factual_non_abstain in (
            "材料仅指出由两部分组成。",
            "材料仅列出了三家试点门店。",
            "这两个变量没有相关性。",
            "实验结果显示价格与销量无相关关系。",
            "文中未采用微调方案，而是使用零样本提示。",
            "材料未采用单机部署，而是使用多节点方案。",
            "灰度验收退回原因是导出的 CSV 缺少时区字段。",
            "是。论文用实验支持了该挑战。不过未给出单独的统计量。",
            "No, the model does not include a decoder.",
            "No, the dataset does not contain images.",
        ):
            self.assertFalse(_is_abstention(factual_non_abstain, (0,)), factual_non_abstain)

        # 3) Extractive correctness rejects verbatim paragraph dumps, numeric substring leaks, and partial-name matches.
        ext_task = PublicTask(
            task_id="ext-1",
            paper_id="p1",
            question_id="q1",
            title="Test",
            question="Who was CEO when the service started?",
            kind="extractive",
            paragraphs=("The service started in 1993 and Sam Chisholm was appointed CEO.",),
            gold_answers=("Sam Chisholm",),
            gold_evidence_indices=(0,),
            key_terms=("Sam", "Chisholm"),
        )
        paragraph_dump = (
            "相关原话 · [Sky §8] "
            + "The service started on 1 September 1993 based on historical satellite broadcasting operations "
            + "with Sam Chisholm serving as chief executive officer while expanding channel bundles across Europe "
            + "and Ireland during the early 1990s digital transition period across multiple broadcast regions."
        )
        dump_score = _score_task(
            TaskExecutionResult(
                task=ext_task,
                answer=paragraph_dump,
                cited_indices=(0,),
                cited_post_ids=("p0",),
                abstained=False,
                latency_ms=1.0,
                prompt_hash="h1",
            )
        )
        self.assertFalse(dump_score["correct"])

        wrong_person = _score_task(
            TaskExecutionResult(
                task=ext_task,
                answer="Sam Smith",
                cited_indices=(0,),
                cited_post_ids=("p0",),
                abstained=False,
                latency_ms=1.0,
                prompt_hash="h2",
            )
        )
        self.assertFalse(wrong_person["correct"])

        concise_ok = _score_task(
            TaskExecutionResult(
                task=ext_task,
                answer="The CEO when the service started was Sam Chisholm.",
                cited_indices=(0,),
                cited_post_ids=("p0",),
                abstained=False,
                latency_ms=1.0,
                prompt_hash="h3",
            )
        )
        self.assertTrue(concise_ok["correct"])

        # Word-boundary protection for short numeric gold answers (including single-char gold).
        num_task = PublicTask(
            task_id="ext-num",
            paper_id="p2",
            question_id="q2",
            title="Numbers",
            question="How many workshops?",
            kind="extractive",
            paragraphs=("Four workshops ran 3 tracks.",),
            gold_answers=("3",),
            gold_evidence_indices=(0,),
            key_terms=("3",),
        )
        wrong_num = _score_task(
            TaskExecutionResult(
                task=num_task,
                answer="There are 30 tracks.",
                cited_indices=(0,),
                cited_post_ids=("p0",),
                abstained=False,
                latency_ms=1.0,
                prompt_hash="h4",
            )
        )
        self.assertFalse(wrong_num["correct"])
        right_num = _score_task(
            TaskExecutionResult(
                task=num_task,
                answer="There are 3 tracks.",
                cited_indices=(0,),
                cited_post_ids=("p0",),
                abstained=False,
                latency_ms=1.0,
                prompt_hash="h5",
            )
        )
        self.assertTrue(right_num["correct"])

    def test_public_benchmark_has_no_orca_runtime_dependencies(self):
        self.assertIn("crewloom-codex-gpt", ADAPTER_IDS)
        src = (ROOT / "crewloom" / "public_benchmark.py").read_text(encoding="utf-8")
        self.assertNotIn("ORCA_CLI_COMMAND", src)
        self.assertNotIn("orca computer", src)
        self.assertNotIn("orca_session_id", src)


if __name__ == "__main__":
    unittest.main()
