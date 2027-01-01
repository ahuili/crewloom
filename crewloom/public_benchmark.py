"""Reproducible public-dataset benchmark runner for Crewloom's local Runtime.

Implements the four-layer architecture (dataset, sandbox, adapter, evaluator)
specified in docs/Agent-Runtime-基准测试方案.md for public document Q&A datasets:
- Default public dataset: AllenAI QASPER v0.3 dev slice (CC-BY-4.0)
- Live mode: Crewloom's real Brain + Execution + Codex CLI (fixed GPT model)
- Offline CI smoke mode: deterministic fake Codex CLI JSONL stream + offline fixture
- Offline QASPER baseline: Crewloom's real offline retrieval on QASPER v0.3

Never copies public datasets into Git (caches in .work/datasets/), never accesses
real customer/team data, never fabricates scores when blocked (missing Codex CLI,
missing login, network outage, or checksum mismatch), and has zero Orca runtime
dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import stat
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

from . import VERSION
from .base import Problem, digest, dump, uid
from .brain import Brain
from .desktop import Desktop
from .runners import commands

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_DIR = ROOT / ".work" / "datasets"
CODEX_CONFIG_PATH = Path.home() / ".codex" / "config.toml"

QASPER_V03_PINNED_SLICE: tuple[tuple[str, str, str], ...] = (
    ("1610.07809", "2a3e36c220e7b47c1b652511a4fdd7238a74a68f", "extractive"),
    ("1610.09225", "4c07c33dfaf4f3e6db55e377da6fa69825d0ba15", "extractive"),
    ("1610.09225", "b1ce129678e37070e69f01332f1a8587e18e06b0", "extractive"),
    ("1612.03226", "aa7d327ef98f9f9847b447d4def04889b4508d7a", "extractive"),
    ("1706.06894", "9ca447c8959a693a3f7bdd0a2c516f4b86f95718", "free_form"),
    ("1706.06894", "c87fcc98625e82fdb494ff0f5309319620d69040", "free_form"),
    ("1612.06685", "8d4ac4afbf5b14f412171729ceb5e822afcfa3f4", "yes_no"),
    ("1703.04001", "4e1a67f8dc68b55a5ce18e6cd385ae9ab90d891f", "yes_no"),
    ("1703.04001", "6c96e910bd98c9fd58ba2050f99b9c9bac69840a", "unanswerable"),
    ("1706.09673", "4d7ff4e5d06902de85b0e9a364dc455196d06a7d", "unanswerable"),
)


@dataclass(frozen=True)
class PublicDatasetSpec:
    dataset_id: str
    name: str
    version: str
    split: str
    language: str
    license: str
    source_url: str
    homepage_url: str
    archive_filename: str
    archive_sha256: str
    member_filename: str
    member_sha256: str
    pinned_slice: tuple[tuple[str, str, str], ...]


QASPER_V03_SPEC = PublicDatasetSpec(
    dataset_id="qasper-v0.3-dev-slice",
    name="QASPER",
    version="0.3",
    split="dev",
    language="en",
    license="CC-BY-4.0",
    source_url="https://qasper-dataset.s3.us-west-2.amazonaws.com/qasper-train-dev-v0.3.tgz",
    homepage_url="https://huggingface.co/datasets/allenai/qasper",
    archive_filename="qasper-train-dev-v0.3.tgz",
    archive_sha256="a28fdf966db827bcee3d873107d6b6669864fb7ca8fbf73a192f5e39191bdb5a",
    member_filename="qasper-dev-v0.3.json",
    member_sha256="2ae7ee62a65b1c4225791c70de80c2aad4e8998cf1fd4f09a53103db4f21af93",
    pinned_slice=QASPER_V03_PINNED_SLICE,
)


@dataclass(frozen=True)
class PublicTask:
    task_id: str
    paper_id: str
    question_id: str
    title: str
    question: str
    kind: str  # extractive | free_form | yes_no | unanswerable
    paragraphs: tuple[str, ...]
    gold_answers: tuple[str, ...]
    gold_evidence_indices: tuple[int, ...]
    key_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class CodexRuntimeInfo:
    available: bool
    logged_in: bool
    codex_version: str
    model: str
    cli_args: tuple[str, ...]
    login_status: str = ""
    blocked_reason: str = ""


class BenchmarkBlockedError(RuntimeError):
    """Raised when a live benchmark cannot run honestly (missing login, network, CLI, or hash mismatch)."""


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return out.stdout.strip() if out.returncode == 0 else "unknown"
    except OSError:
        return "unknown"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def _latency_summary(values: list[float]) -> dict[str, float]:
    if not values:
        return {"mean": 0.0, "p50": 0.0, "p95": 0.0, "min": 0.0, "max": 0.0, "total_ms": 0.0}
    return {
        "mean": round(statistics.fmean(values), 2),
        "p50": _percentile(values, 50),
        "p95": _percentile(values, 95),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
        "total_ms": round(sum(values), 2),
    }


def _extract_qasper_answer(ans_obj: dict[str, Any]) -> tuple[str, str, list[str]]:
    if ans_obj.get("unanswerable"):
        return "unanswerable", "", []
    if ans_obj.get("yes_no") is not None:
        return "yes_no", ("yes" if ans_obj["yes_no"] else "no"), list(ans_obj.get("evidence") or [])
    if ans_obj.get("extractive_spans"):
        spans = [str(s).strip() for s in ans_obj["extractive_spans"] if str(s).strip()]
        return "extractive", "; ".join(spans), list(ans_obj.get("evidence") or [])
    if ans_obj.get("free_form_answer"):
        return "free_form", str(ans_obj["free_form_answer"]).strip(), list(ans_obj.get("evidence") or [])
    return "unanswerable", "", []


def _extract_key_terms(kind: str, gold_answers: tuple[str, ...]) -> tuple[str, ...]:
    if kind in ("unanswerable", "yes_no") or not gold_answers:
        return ()
    primary = gold_answers[0]
    nums = re.findall(r"\b\d[\d,._-]*[a-zA-Z%]?\b", primary)
    words = [
        w
        for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", primary)
        if w.lower() not in {"with", "from", "that", "this", "they", "their", "only", "whether", "there", "have", "were", "into", "through", "inlineform2"}
    ]
    terms = list(dict.fromkeys([*nums[:4], *words[:4]]))
    return tuple(terms[:5])


# ---------------------------------------------------------------------------
# Layer 1: dataset
# ---------------------------------------------------------------------------


def ensure_qasper_archive(
    cache_dir: Path = DEFAULT_CACHE_DIR,
    *,
    spec: PublicDatasetSpec = QASPER_V03_SPEC,
    allow_download: bool = True,
    timeout: float = 60.0,
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / spec.archive_filename
    if not archive.is_file():
        if not allow_download:
            raise BenchmarkBlockedError(f"缺少本地公开数据集缓存 {archive} 且禁止联网下载。")
        tmp = archive.with_suffix(".downloading")
        try:
            with urllib.request.urlopen(spec.source_url, timeout=timeout) as resp:
                tmp.write_bytes(resp.read())
            tmp.replace(archive)
        except (OSError, urllib.error.URLError) as exc:
            tmp.unlink(missing_ok=True)
            raise BenchmarkBlockedError(f"无法下载公开数据集 {spec.source_url}：{exc}") from exc
    actual = _file_sha256(archive)
    if actual != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"数据集压缩包 SHA-256 校验失败：期望 {spec.archive_sha256}，实际 {actual}。"
        )
    return archive


def load_qasper_slice(
    archive_path: Path,
    *,
    spec: PublicDatasetSpec = QASPER_V03_SPEC,
    limit: int | None = None,
    verify_checksums: bool = True,
) -> tuple[list[PublicTask], dict[str, Any]]:
    if not archive_path.is_file():
        raise BenchmarkBlockedError(f"找不到数据集归档：{archive_path}")
    actual_archive_sha = _file_sha256(archive_path)
    if verify_checksums and actual_archive_sha != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"数据集压缩包 SHA-256 不匹配：期望 {spec.archive_sha256}，实际 {actual_archive_sha}。"
        )
    try:
        with tarfile.open(archive_path, "r:gz") as tf:
            member = tf.extractfile(spec.member_filename)
            if member is None:
                raise BenchmarkBlockedError(f"归档内缺少 {spec.member_filename}。")
            raw_bytes = member.read()
    except (OSError, tarfile.TarError, KeyError) as exc:
        raise BenchmarkBlockedError(f"无法读取数据集归档：{exc}") from exc

    actual_member_sha = hashlib.sha256(raw_bytes).hexdigest()
    if verify_checksums and actual_member_sha != spec.member_sha256:
        raise BenchmarkBlockedError(
            f"{spec.member_filename} SHA-256 不匹配：期望 {spec.member_sha256}，实际 {actual_member_sha}。"
        )

    dev_data = json.loads(raw_bytes.decode("utf-8"))
    tasks: list[PublicTask] = []
    pinned = spec.pinned_slice[:limit] if limit else spec.pinned_slice
    for idx, (paper_id, question_id, expected_kind) in enumerate(pinned, start=1):
        paper = dev_data.get(paper_id)
        if not paper:
            raise BenchmarkBlockedError(f"数据集中找不到论文 {paper_id}。")
        paragraphs: list[str] = []
        for sec in paper.get("full_text", []):
            sec_name = (sec.get("section_name") or "").strip()
            for para in sec.get("paragraphs", []):
                text = (para or "").strip()
                if text:
                    paragraphs.append(f"[{sec_name}] {text}" if sec_name else text)
        raw_paras = [
            (para or "").strip()
            for sec in paper.get("full_text", [])
            for para in sec.get("paragraphs", [])
            if (para or "").strip()
        ]
        qa = next((item for item in paper.get("qas", []) if item.get("question_id") == question_id), None)
        if not qa:
            raise BenchmarkBlockedError(f"论文 {paper_id} 中找不到问题 {question_id}。")

        gold_answers: list[str] = []
        evidence_indices: set[int] = set()
        detected_kind = expected_kind
        for ann in qa.get("answers", []):
            kind, ans_text, ev_list = _extract_qasper_answer(ann.get("answer") or {})
            if not gold_answers:
                detected_kind = kind
            if ans_text and ans_text not in gold_answers:
                gold_answers.append(ans_text)
            for ev in ev_list:
                ev_clean = ev.strip()
                if not ev_clean:
                    continue
                for p_idx, p_text in enumerate(raw_paras):
                    if ev_clean in p_text or p_text in ev_clean:
                        evidence_indices.add(p_idx)
        gold_tuple = tuple(gold_answers)
        tasks.append(
            PublicTask(
                task_id=f"qasper-{idx:02d}",
                paper_id=paper_id,
                question_id=question_id,
                title=(paper.get("title") or paper_id).strip(),
                question=str(qa["question"]).strip(),
                kind=detected_kind,
                paragraphs=tuple(paragraphs),
                gold_answers=gold_tuple,
                gold_evidence_indices=tuple(sorted(evidence_indices)),
                key_terms=_extract_key_terms(detected_kind, gold_tuple),
            )
        )

    slice_manifest = [
        {"task_id": t.task_id, "paper_id": t.paper_id, "question_id": t.question_id, "kind": t.kind} for t in tasks
    ]
    meta = {
        "dataset_id": spec.dataset_id,
        "name": spec.name,
        "version": spec.version,
        "split": spec.split,
        "language": spec.language,
        "license": spec.license,
        "source_url": spec.source_url,
        "homepage_url": spec.homepage_url,
        "archive_filename": spec.archive_filename,
        "archive_sha256": actual_archive_sha,
        "member_filename": spec.member_filename,
        "member_sha256": actual_member_sha,
        "task_count": len(tasks),
        "slice_hash": digest(dump(slice_manifest)),
        "slice_items": slice_manifest,
        "offline_smoke_fixture": False,
    }
    return tasks, meta


def load_offline_smoke_dataset() -> tuple[list[PublicTask], dict[str, Any]]:
    """Deterministic QASPER-schema fixture for offline CI smoke tests (zero network)."""
    tasks = [
        PublicTask(
            task_id="smoke-qasper-01",
            paper_id="synthetic-paper-01",
            question_id="smoke-q-01",
            title="Synthetic Study on Document Grounding",
            question="how many articles are in the dataset?",
            kind="extractive",
            paragraphs=(
                "[Introduction] We evaluate document grounding on archival articles.",
                "[Dataset] The benchmark corpus contains exactly 244 curated articles from four workshops.",
                "[Experiments] Models are evaluated on answer F1 and evidence recall.",
            ),
            gold_answers=("244",),
            gold_evidence_indices=(1,),
            key_terms=("244",),
        ),
        PublicTask(
            task_id="smoke-qasper-02",
            paper_id="synthetic-paper-02",
            question_id="smoke-q-02",
            title="Synthetic Study on Domain Transfer",
            question="Does the experiments focus on a specific domain?",
            kind="yes_no",
            paragraphs=(
                "[Setup] We test cross-domain transfer across news, science, and policy notes.",
                "[Scope] The experiments do not focus on a single specific domain; instead, they span five domains.",
            ),
            gold_answers=("no",),
            gold_evidence_indices=(1,),
            key_terms=(),
        ),
        PublicTask(
            task_id="smoke-qasper-03",
            paper_id="synthetic-paper-03",
            question_id="smoke-q-03",
            title="Synthetic Study on Stance Labels",
            question="How were the tweets annotated?",
            kind="free_form",
            paragraphs=(
                "[Annotation] Two annotators labeled every tweet with Favor or Against for two targets.",
                "[Agreement] Inter-annotator Cohen kappa reached 0.81.",
            ),
            gold_answers=("tweets are annotated with Favor or Against for two targets",),
            gold_evidence_indices=(0,),
            key_terms=("Favor", "Against", "targets"),
        ),
        PublicTask(
            task_id="smoke-qasper-04",
            paper_id="synthetic-paper-04",
            question_id="smoke-q-04",
            title="Synthetic Study Without Training Count",
            question="how many training samples do you have for training?",
            kind="unanswerable",
            paragraphs=(
                "[Overview] We introduce an evaluation protocol for zero-shot retrieval.",
                "[Metrics] We report precision, recall, and abstention accuracy.",
            ),
            gold_answers=(),
            gold_evidence_indices=(),
            key_terms=(),
        ),
    ]
    slice_manifest = [
        {"task_id": t.task_id, "paper_id": t.paper_id, "question_id": t.question_id, "kind": t.kind} for t in tasks
    ]
    meta = {
        "dataset_id": "qasper-format-offline-smoke-v1",
        "name": "QASPER-Format Offline Smoke Fixture",
        "version": "smoke-v1",
        "split": "ci-smoke",
        "language": "en",
        "license": "project-internal-synthetic",
        "source_url": "local://offline-smoke-fixture",
        "homepage_url": QASPER_V03_SPEC.homepage_url,
        "archive_filename": "",
        "archive_sha256": digest(dump([t.__dict__ for t in tasks])),
        "member_filename": "",
        "member_sha256": "",
        "task_count": len(tasks),
        "slice_hash": digest(dump(slice_manifest)),
        "slice_items": slice_manifest,
        "offline_smoke_fixture": True,
    }
    return tasks, meta


# ---------------------------------------------------------------------------
# Layer 2: adapter (Codex CLI probe & runner configuration)
# ---------------------------------------------------------------------------


def _read_configured_codex_model(config_path: Path = CODEX_CONFIG_PATH) -> str:
    if not config_path.is_file():
        return ""
    try:
        for line in config_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            match = re.match(r'^\s*model\s*=\s*"([^"]+)"', line)
            if match:
                return match.group(1).strip()
    except OSError:
        return ""
    return ""


def codex_exec_args(model: str = "") -> tuple[str, ...]:
    return (
        "exec",
        *(("--model", model) if model else ()),
        "--ephemeral",
        "--skip-git-repo-check",
        "--effort",
        "low",
        "--no-read-memories",
        "--no-subagents",
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "shell_tool",
        "--web-search",
        "disabled",
        "--sandbox",
        "read-only",
        "-c",
        "project_doc_max_bytes=0",
        "-c",
        "mcp_servers={}",
        "--color",
        "never",
        "--json",
        "-",
    )


def probe_codex_cli(*, model_override: str = "", config_path: Path = CODEX_CONFIG_PATH) -> CodexRuntimeInfo:
    cmd = commands().get("codex")
    resolved_model = model_override.strip() or _read_configured_codex_model(config_path) or "default"
    args = codex_exec_args(model_override.strip())
    if not cmd:
        return CodexRuntimeInfo(
            available=False,
            logged_in=False,
            codex_version="missing",
            model=resolved_model,
            cli_args=args,
            blocked_reason="未找到本机 codex 命令行，请先安装并登录 Codex CLI。",
        )
    try:
        ver_proc = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=10, check=False)
        codex_version = (ver_proc.stdout or ver_proc.stderr).strip() or "unknown"
    except (OSError, subprocess.SubprocessError) as exc:
        return CodexRuntimeInfo(
            available=False,
            logged_in=False,
            codex_version="error",
            model=resolved_model,
            cli_args=args,
            blocked_reason=f"无法执行 codex --version：{exc}",
        )

    try:
        login_proc = subprocess.run(cmd + ["login", "status"], capture_output=True, text=True, timeout=10, check=False)
        status_text = (login_proc.stdout + " " + login_proc.stderr).strip()
        lower = status_text.lower()
        logged_in = login_proc.returncode == 0 and ("logged in" in lower) and ("not logged in" not in lower)
    except (OSError, subprocess.SubprocessError) as exc:
        return CodexRuntimeInfo(
            available=True,
            logged_in=False,
            codex_version=codex_version,
            model=resolved_model,
            cli_args=args,
            blocked_reason=f"无法检查 Codex 登录状态：{exc}",
        )

    if not logged_in:
        return CodexRuntimeInfo(
            available=True,
            logged_in=False,
            codex_version=codex_version,
            model=resolved_model,
            cli_args=args,
            login_status=status_text,
            blocked_reason="Codex CLI 尚未登录，无法运行真实 GPT 基准评测。",
        )
    return CodexRuntimeInfo(
        available=True,
        logged_in=True,
        codex_version=codex_version,
        model=resolved_model,
        cli_args=args,
        login_status=status_text,
    )


def _write_fake_codex_smoke_cli(directory: Path) -> list[str]:
    script = directory / "fake_codex_public_smoke.py"
    script.write_text(
        "#!" + sys.executable + "\n"
        """
import json, sys
prompt = sys.stdin.read()
raw = prompt.split("以下是引用材料\\n", 1)[-1]
data = json.loads(raw)
question = data.get("question", "").lower()
messages = data.get("messages", [])

ans = {"answer": "材料中未提供相关依据，无法判断。", "sources": []}
for msg in messages:
    text = msg.get("text", "")
    low = text.lower()
    if "how many articles" in question and "244" in text:
        ans = {"answer": "The dataset contains 244 articles.", "sources": [msg["id"]]}
        break
    if "specific domain" in question and "do not focus on a single specific domain" in low:
        ans = {"answer": "No, the experiments do not focus on a specific domain.", "sources": [msg["id"]]}
        break
    if "tweets annotated" in question and "favor or against" in low:
        ans = {"answer": "Tweets are annotated with Favor or Against for two targets.", "sources": [msg["id"]]}
        break

print(json.dumps({"type": "thread.started", "thread_id": "thr_smoke_01"}))
print(json.dumps({"type": "turn.started"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(ans, ensure_ascii=False)}}, ensure_ascii=False))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": max(40, len(prompt) // 4), "cached_input_tokens": 0, "output_tokens": 22, "reasoning_output_tokens": 0}}))
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return [sys.executable, str(script)]


# ---------------------------------------------------------------------------
# Layer 3: sandbox
# ---------------------------------------------------------------------------


@dataclass
class TaskExecutionResult:
    task: PublicTask
    answer: str
    cited_indices: tuple[int, ...]
    cited_post_ids: tuple[str, ...]
    abstained: bool
    latency_ms: float
    prompt_hash: str
    usage: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    error_code: int = 0


def _run_task_in_sandbox(
    task: PublicTask,
    *,
    provider: str,
    model: str,
) -> TaskExecutionResult:
    with tempfile.TemporaryDirectory(prefix="crewloom-pubbench-") as tmp:
        app = Desktop(Path(tmp) / "desktop", start=False)
        try:
            cookie, res = app.auth(
                "register",
                {
                    "name": "评测成员",
                    "login": "pub-bench-user",
                    "bot": "评测搭档",
                    "password": uid(),
                    "team": "公开基准隔离团队",
                    "first": task.paper_id,
                    "goal": task.title[:200],
                    "offline": True,
                },
            )
            session = app.session(cookie)
            loc = res["location"]
            room_id, topic_id = loc["room"], loc["topic"]

            if provider != "offline":
                session.local.put(
                    "setting",
                    {"id": "ai", "provider": provider, "auto": True, "engine": "codex", "url": "", "auth": False, "model": model},
                )

            post_to_idx: dict[str, int] = {}
            for p_idx, para in enumerate(task.paragraphs):
                pid = session.hub("post", {"room": room_id, "topic": topic_id, "body": para[:12000]})["post"]
                post_to_idx[pid] = p_idx

            state = session.state()
            prompt_hash = digest(
                dump(
                    {
                        "task_id": task.task_id,
                        "question": task.question,
                        "paragraphs": list(task.paragraphs),
                        "provider": provider,
                        "model": model,
                    }
                )
            )
            synthetic_post = {
                "id": "pub_q_" + uid(),
                "room": room_id,
                "topic": topic_id,
                "body": task.question,
                "reply": "",
            }
            brain = Brain(session)
            started = time.perf_counter()
            try:
                raw = brain.answer(state, synthetic_post)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
            except Problem as exc:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                return TaskExecutionResult(
                    task=task,
                    answer="",
                    cited_indices=(),
                    cited_post_ids=(),
                    abstained=False,
                    latency_ms=elapsed_ms,
                    prompt_hash=prompt_hash,
                    usage=dict(brain.run.usage),
                    error=str(exc),
                    error_code=exc.code,
                )

            body = str(raw.get("body", ""))
            refs = tuple(raw.get("refs", []))
            cited_indices = tuple(sorted({post_to_idx[r] for r in refs if r in post_to_idx}))
            abstained = _is_abstention(body, cited_indices)
            return TaskExecutionResult(
                task=task,
                answer=body,
                cited_indices=cited_indices,
                cited_post_ids=refs,
                abstained=abstained,
                latency_ms=elapsed_ms,
                prompt_hash=prompt_hash,
                usage=dict(brain.run.usage),
            )
        finally:
            app.close()


# ---------------------------------------------------------------------------
# Layer 4: evaluator
# ---------------------------------------------------------------------------

ABSTENTION_PATTERNS = (
    "没有找到",
    "未找到",
    "未提及",
    "没有提及",
    "未提供",
    "没有提供",
    "未说明",
    "无法判断",
    "无法确定",
    "无法确认",
    "缺少",
    "资料中没有",
    "材料中没有",
    "not mentioned",
    "not provided",
    "not specified",
    "cannot be determined",
    "no evidence",
    "unanswerable",
)


def _is_abstention(answer: str, cited_indices: tuple[int, ...]) -> bool:
    low = answer.lower()
    if any(pat in low for pat in ABSTENTION_PATTERNS):
        return True
    return len(cited_indices) == 0


def _normalize_tokens(text: str) -> list[str]:
    lowered = text.lower()
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", lowered)
    stops = {"a", "an", "the", "of", "in", "on", "to", "for", "and", "is", "are", "was", "were"}
    return [tok for tok in cleaned.split() if tok and tok not in stops]


def _token_f1(prediction: str, gold: str) -> float:
    pred_toks = _normalize_tokens(prediction)
    gold_toks = _normalize_tokens(gold)
    if not pred_toks or not gold_toks:
        return 0.0
    gold_counts: dict[str, int] = {}
    for tok in gold_toks:
        gold_counts[tok] = gold_counts.get(tok, 0) + 1
    common = 0
    for tok in pred_toks:
        if gold_counts.get(tok, 0) > 0:
            common += 1
            gold_counts[tok] -= 1
    if common == 0:
        return 0.0
    prec = common / len(pred_toks)
    rec = common / len(gold_toks)
    return 2 * prec * rec / (prec + rec)


def _classify_yes_no(answer: str) -> str | None:
    low = answer.strip().lower()
    if re.search(r"\b(no|not|never|none|neither)\b", low) or re.search(r"(^|[，。；：\s])(否|不是|没有|未|并未|并不|不包含|不聚焦|并非)", answer):
        return "no"
    if re.search(r"\b(yes|true|indeed|confirm)\b", low) or re.search(r"(^|[，。；：\s])(是|是的|有|确实|采用|聚焦|包含)", answer):
        return "yes"
    return None


def _score_task(result: TaskExecutionResult) -> dict[str, Any]:
    task = result.task
    if result.error:
        return {
            "task_id": task.task_id,
            "paper_id": task.paper_id,
            "question_id": task.question_id,
            "kind": task.kind,
            "correct": False,
            "raw_token_f1": 0.0,
            "citation_precision": 0.0,
            "citation_recall": 0.0,
            "citation_f1": 0.0,
            "grounded": False,
            "abstained": False,
            "latency_ms": round(result.latency_ms, 2),
            "usage": result.usage,
            "prompt_hash": result.prompt_hash,
            "answer_preview": "",
            "cited_indices": [],
            "gold_evidence_indices": list(task.gold_evidence_indices),
            "error": result.error,
            "error_code": result.error_code,
        }

    gold_ev = set(task.gold_evidence_indices)
    cited_ev = set(result.cited_indices)

    if task.kind == "unanswerable":
        correct = result.abstained
        raw_f1 = 1.0 if result.abstained else 0.0
        cit_prec = 1.0 if not cited_ev else 0.0
        cit_rec = 1.0
        cit_f1 = cit_prec
        grounded = result.abstained
    else:
        raw_f1 = max((_token_f1(result.answer, g) for g in task.gold_answers), default=0.0)
        if task.kind == "yes_no":
            gold_yn = task.gold_answers[0].lower() if task.gold_answers else ""
            pred_yn = _classify_yes_no(result.answer)
            correct = pred_yn == gold_yn and not result.abstained
        else:
            ans_low = result.answer.lower()
            term_hits = sum(1 for term in task.key_terms if term.lower() in ans_low)
            term_ratio = (term_hits / len(task.key_terms)) if task.key_terms else 0.0
            direct_hit = any(g.lower() in ans_low for g in task.gold_answers if len(g) >= 2)
            correct = (not result.abstained) and (direct_hit or raw_f1 >= 0.35 or term_ratio >= 0.5)

        cit_prec = (len(cited_ev & gold_ev) / len(cited_ev)) if cited_ev else 0.0
        cit_rec = (len(cited_ev & gold_ev) / len(gold_ev)) if gold_ev else 1.0
        cit_f1 = (2 * cit_prec * cit_rec / (cit_prec + cit_rec)) if (cit_prec + cit_rec) > 0 else 0.0
        grounded = bool(cited_ev) and all(0 <= idx < len(task.paragraphs) for idx in cited_ev)

    return {
        "task_id": task.task_id,
        "paper_id": task.paper_id,
        "question_id": task.question_id,
        "kind": task.kind,
        "correct": correct,
        "raw_token_f1": round(raw_f1, 4),
        "citation_precision": round(cit_prec, 4),
        "citation_recall": round(cit_rec, 4),
        "citation_f1": round(cit_f1, 4),
        "grounded": grounded,
        "abstained": result.abstained,
        "latency_ms": round(result.latency_ms, 2),
        "usage": result.usage,
        "prompt_hash": result.prompt_hash,
        "answer_preview": result.answer[:240],
        "cited_indices": list(result.cited_indices),
        "gold_evidence_indices": list(task.gold_evidence_indices),
        "error": "",
        "error_code": 0,
    }


def _aggregate_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [float(r["latency_ms"]) for r in rows]
    answerable = [r for r in rows if r["kind"] != "unanswerable"]
    unanswerable = [r for r in rows if r["kind"] == "unanswerable"]
    errors = [r for r in rows if r["error"]]

    usage_rows = [r["usage"] for r in rows if isinstance(r.get("usage"), dict) and r["usage"]]
    usage_summary = {
        "available": bool(usage_rows),
        "tasks_with_usage": len(usage_rows),
        "input_tokens": sum(int(u.get("input_tokens", 0) or 0) for u in usage_rows),
        "cached_input_tokens": sum(int(u.get("cached_input_tokens", 0) or 0) for u in usage_rows),
        "output_tokens": sum(int(u.get("output_tokens", 0) or 0) for u in usage_rows),
        "reasoning_output_tokens": sum(int(u.get("reasoning_output_tokens", 0) or 0) for u in usage_rows),
    }

    metrics = {
        "task_count": len(rows),
        "error_count": len(errors),
        "answer_correctness": round(sum(1 for r in rows if r["correct"]) / max(1, len(rows)), 4),
        "raw_token_f1": round(statistics.fmean(r["raw_token_f1"] for r in answerable), 4) if answerable else 0.0,
        "citation_precision": round(statistics.fmean(r["citation_precision"] for r in answerable), 4) if answerable else 1.0,
        "citation_recall": round(statistics.fmean(r["citation_recall"] for r in answerable), 4) if answerable else 1.0,
        "citation_f1": round(statistics.fmean(r["citation_f1"] for r in answerable), 4) if answerable else 1.0,
        "groundedness": round(sum(1 for r in rows if r["grounded"]) / max(1, len(rows)), 4),
        "abstention_quality": (
            round(sum(1 for r in unanswerable if r["abstained"]) / len(unanswerable), 4) if unanswerable else 1.0
        ),
    }
    return {
        "metrics": metrics,
        "latency_ms": _latency_summary(latencies),
        "usage": usage_summary,
        "failed_samples": [
            {
                "task_id": r["task_id"],
                "paper_id": r["paper_id"],
                "kind": r["kind"],
                "error": r["error"] or "mismatch",
                "prompt_hash": r["prompt_hash"],
                "cited_indices": r["cited_indices"],
                "gold_evidence_indices": r["gold_evidence_indices"],
            }
            for r in rows
            if not r["correct"] or r["error"]
        ],
    }


def _blocked_report(
    *,
    mode: str,
    reason: str,
    codex_info: CodexRuntimeInfo | None,
    dataset_meta: dict[str, Any] | None,
    raw_results_path: str = "",
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "status": "blocked",
        "blocked_reason": reason,
        "mode": mode,
        "simulated": mode == "smoke",
        "runtime_version": VERSION,
        "git_commit": _git_commit(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "adapter": {
            "provider": "codex" if mode != "offline-qasper" else "offline",
            "model": codex_info.model if codex_info else "",
            "codex_version": codex_info.codex_version if codex_info else "n/a",
            "cli_args": list(codex_info.cli_args) if codex_info else [],
            "logged_in": codex_info.logged_in if codex_info else False,
        },
        "dataset": dataset_meta or {
            "dataset_id": QASPER_V03_SPEC.dataset_id,
            "name": QASPER_V03_SPEC.name,
            "version": QASPER_V03_SPEC.version,
            "split": QASPER_V03_SPEC.split,
            "license": QASPER_V03_SPEC.license,
            "source_url": QASPER_V03_SPEC.source_url,
            "archive_sha256": QASPER_V03_SPEC.archive_sha256,
        },
        "metrics": None,
        "latency_ms": None,
        "usage": {"available": False},
        "raw_results_path": raw_results_path,
        "failed_samples": [],
        "notes": [
            "评测因前置依赖缺失或环境受阻而中止，严格遵循不伪造分数原则（metrics=null）。",
        ],
    }


def _write_raw_jsonl(out_dir: Path | None, filename: str, rows: list[dict[str, Any]]) -> str:
    if out_dir is None:
        return ""
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / filename
    target.write_text("\n".join(dump(r) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
    return str(target.resolve())


def run_public_benchmark(
    *,
    mode: str = "smoke",
    model: str = "",
    limit: int | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    out_dir: Path | None = None,
    allow_download: bool = True,
) -> dict[str, Any]:
    if mode not in ("smoke", "live", "offline-qasper"):
        raise ValueError(f"Unsupported mode: {mode}")

    if mode == "smoke":
        tasks, dataset_meta = load_offline_smoke_dataset()
        if limit:
            tasks = tasks[:limit]
            dataset_meta["task_count"] = len(tasks)
        with tempfile.TemporaryDirectory(prefix="crewloom-smoke-cli-") as cli_tmp:
            fake_cli = _write_fake_codex_smoke_cli(Path(cli_tmp))
            with patch("crewloom.runners.commands", return_value={"codex": fake_cli}):
                results = [_run_task_in_sandbox(t, provider="codex", model=model or "codex-gpt-smoke-sim") for t in tasks]
        scored = [_score_task(r) for r in results]
        agg = _aggregate_results(scored)
        raw_path = _write_raw_jsonl(out_dir, "qasper-smoke-raw.jsonl", scored)
        return {
            "schema_version": "1.0",
            "status": "completed",
            "blocked_reason": "",
            "mode": "smoke",
            "simulated": True,
            "runtime_version": VERSION,
            "git_commit": _git_commit(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "adapter": {
                "provider": "codex",
                "model": model or "codex-gpt-smoke-sim",
                "codex_version": "simulated-codex-cli-jsonl",
                "cli_args": list(codex_exec_args(model or "codex-gpt-smoke-sim")),
                "logged_in": False,
            },
            "dataset": dataset_meta,
            **agg,
            "raw_results_path": raw_path,
            "notes": [
                "离线 CI smoke 模式：使用固定合成 QASPER 格式样例与模拟 Codex JSONL CLI，不代表真实公开数据集或真实 Codex GPT 分数。",
            ],
        }

    if mode == "offline-qasper":
        try:
            archive = ensure_qasper_archive(cache_dir, allow_download=allow_download)
            tasks, dataset_meta = load_qasper_slice(archive, limit=limit)
        except BenchmarkBlockedError as exc:
            return _blocked_report(mode=mode, reason=str(exc), codex_info=None, dataset_meta=None)
        results = [_run_task_in_sandbox(t, provider="offline", model="") for t in tasks]
        scored = [_score_task(r) for r in results]
        agg = _aggregate_results(scored)
        raw_path = _write_raw_jsonl(out_dir, "qasper-offline-retrieval-raw.jsonl", scored)
        return {
            "schema_version": "1.0",
            "status": "completed",
            "blocked_reason": "",
            "mode": "offline-qasper",
            "simulated": False,
            "runtime_version": VERSION,
            "git_commit": _git_commit(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "adapter": {
                "provider": "offline",
                "model": "crewloom-offline-bigram",
                "codex_version": "n/a",
                "cli_args": [],
                "logged_in": False,
            },
            "dataset": dataset_meta,
            **agg,
            "raw_results_path": raw_path,
            "notes": [
                "Crewloom 本机离线检索基线（无云端或 CLI 模型调用），在真实 QASPER v0.3 dev 切片上运行。",
            ],
        }

    # mode == "live": real QASPER v0.3 + real Codex CLI (GPT)
    codex_info = probe_codex_cli(model_override=model)
    if not codex_info.available or not codex_info.logged_in:
        return _blocked_report(
            mode="live",
            reason=codex_info.blocked_reason or "Codex CLI 不可用或未登录。",
            codex_info=codex_info,
            dataset_meta=None,
        )
    try:
        archive = ensure_qasper_archive(cache_dir, allow_download=allow_download)
        tasks, dataset_meta = load_qasper_slice(archive, limit=limit)
    except BenchmarkBlockedError as exc:
        return _blocked_report(mode="live", reason=str(exc), codex_info=codex_info, dataset_meta=None)

    results = [_run_task_in_sandbox(t, provider="codex", model=model.strip()) for t in tasks]
    scored = [_score_task(r) for r in results]
    raw_path = _write_raw_jsonl(out_dir, "qasper-codex-live-raw.jsonl", scored)

    # If every single task failed due to auth/network/quota/timeout, report blocked instead of 0% fake score.
    if scored and all(bool(r["error"]) for r in scored):
        first_err = scored[0]["error"]
        return _blocked_report(
            mode="live",
            reason=f"所有真实 Codex CLI 调用均失败（可能为网络、登录或额度受限）：{first_err}",
            codex_info=codex_info,
            dataset_meta=dataset_meta,
            raw_results_path=raw_path,
        )

    agg = _aggregate_results(scored)
    return {
        "schema_version": "1.0",
        "status": "completed",
        "blocked_reason": "",
        "mode": "live",
        "simulated": False,
        "runtime_version": VERSION,
        "git_commit": _git_commit(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "adapter": {
            "provider": "codex",
            "model": codex_info.model,
            "codex_version": codex_info.codex_version,
            "cli_args": list(codex_info.cli_args),
            "logged_in": True,
        },
        "dataset": dataset_meta,
        **agg,
        "raw_results_path": raw_path,
        "notes": [
            "Crewloom 本机 Runtime（Brain.answer + Execution.model）使用中文答疑提示词在英文 QASPER v0.3 dev 切片上实测；raw_token_f1 反映严格英文词面重叠，citation_precision/citation_recall/abstention_quality 为跨语言无关的证据定位指标。",
            "结果仅代表该固定 10 题 QASPER dev 切片与当前 Codex GPT 配置的实测值，不构成全量 QASPER 排行榜声称。",
        ],
    }


def render_public_markdown(report: dict[str, Any]) -> str:
    ds = report["dataset"]
    ad = report["adapter"]
    lines = [
        "# Crewloom 公开数据集基准测试报告",
        "",
        f"- 运行状态：`{report['status']}`（模式 `{report['mode']}`，模拟：`{'是' if report['simulated'] else '否'}`）",
        f"- Runtime 版本：`{report['runtime_version']}`（commit `{report['git_commit']}`）",
        f"- 运行环境：`Python {report['python_version']}` / `{report['platform']}`",
        f"- 模型与 CLI：`provider={ad['provider']}`、`model={ad['model']}`、`codex_version={ad['codex_version']}`",
        f"- CLI 参数：`{' '.join(ad['cli_args']) if ad['cli_args'] else 'n/a'}`",
        "",
        "## 数据集来源与校验",
        "",
        "| 字段 | 值 |",
        "| --- | --- |",
        f"| 数据集 | `{ds.get('name', '')}` `{ds.get('version', '')}` (`{ds.get('split', '')}`) |",
        f"| 许可证 | `{ds.get('license', '')}` |",
        f"| 来源 URL | {ds.get('source_url', '')} |",
        f"| 归档 SHA-256 | `{ds.get('archive_sha256', '')}` |",
        f"| 明细 JSON SHA-256 | `{ds.get('member_sha256', '') or 'n/a'}` |",
        f"| 切片任务数 / Hash | `{ds.get('task_count', 0)}` / `{str(ds.get('slice_hash', ''))[:16]}...` |",
        f"| 原始结果路径 | `{report.get('raw_results_path') or '未落盘'}` |",
        "",
    ]
    if report["status"] == "blocked":
        lines.extend(
            [
                "## 阻塞原因（未生成伪造分数）",
                "",
                f"> BLOCKED: {report['blocked_reason']}",
                "",
            ]
        )
        return "\n".join(lines)

    m = report["metrics"]
    lat = report["latency_ms"]
    usage = report["usage"]
    lines.extend(
        [
            "## 评测指标",
            "",
            "| 指标 | 数值 |",
            "| --- | ---: |",
            f"| 任务数 / 失败数 | {m['task_count']} / {m['error_count']} |",
            f"| answer_correctness | {m['answer_correctness']:.2%} |",
            f"| raw_token_f1 (英文词面) | {m['raw_token_f1']:.4f} |",
            f"| citation_precision | {m['citation_precision']:.2%} |",
            f"| citation_recall | {m['citation_recall']:.2%} |",
            f"| citation_f1 | {m['citation_f1']:.2%} |",
            f"| groundedness | {m['groundedness']:.2%} |",
            f"| abstention_quality | {m['abstention_quality']:.2%} |",
            f"| 延迟 p50 / p95 / mean (ms) | {lat['p50']:.1f} / {lat['p95']:.1f} / {lat['mean']:.1f} |",
            f"| 总耗时 (ms) | {lat['total_ms']:.1f} |",
            f"| Token Usage 可得性 | {'可得' if usage['available'] else '不可得'}（{usage.get('tasks_with_usage', 0)}/{m['task_count']} 题） |",
            f"| Input / Cached / Output / Reasoning Tokens | {usage.get('input_tokens', 0)} / {usage.get('cached_input_tokens', 0)} / {usage.get('output_tokens', 0)} / {usage.get('reasoning_output_tokens', 0)} |",
            "",
            "## 说明与边界",
            "",
        ]
    )
    for note in report.get("notes", []):
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Crewloom public dataset benchmark runner (QASPER v0.3 + Codex GPT)")
    parser.add_argument("--mode", choices=("smoke", "live", "offline-qasper"), default="smoke")
    parser.add_argument("--model", default="", help="Explicit Codex GPT model override (optional)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of tasks from the pinned slice")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--no-download", action="store_true", help="Do not attempt network download if archive missing")
    parser.add_argument("--format", choices=("json", "markdown", "both"), default="both")
    parser.add_argument("--allow-blocked", action="store_true", help="Exit 0 even if status is blocked")
    opts = parser.parse_args()

    report = run_public_benchmark(
        mode=opts.mode,
        model=opts.model,
        limit=opts.limit,
        cache_dir=opts.cache_dir,
        out_dir=opts.out_dir,
        allow_download=not opts.no_download,
    )
    md = render_public_markdown(report)
    js = json.dumps(report, ensure_ascii=False, indent=2)

    if opts.out_dir:
        opts.out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"public-benchmark-{opts.mode}"
        if opts.format in ("json", "both"):
            (opts.out_dir / f"{stem}.json").write_text(js + "\n", encoding="utf-8")
        if opts.format in ("markdown", "both"):
            (opts.out_dir / f"{stem}.md").write_text(md, encoding="utf-8")
        print(f"Wrote public benchmark report ({report['status']}) to {opts.out_dir.resolve()}", flush=True)
    elif opts.format == "json":
        print(js)
    elif opts.format == "markdown":
        print(md)
    else:
        print(md)
        print("```json")
        print(js)
        print("```")

    if report["status"] == "blocked" and not opts.allow_blocked:
        sys.exit(2)


if __name__ == "__main__":
    main()
