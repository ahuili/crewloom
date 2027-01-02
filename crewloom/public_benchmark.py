"""Reproducible multi-dataset public benchmark runner for Crewloom's local Runtime.

Implements the four-layer architecture (dataset, sandbox, adapter, evaluator)
specified in docs/Agent-Runtime-基准测试方案.md across multiple verified public
document Q&A datasets:
- QASPER v0.3 dev pinned slice (CC-BY-4.0, English long-paper QA + evidence + abstention)
- SQuAD v2.0 dev pinned slice (CC-BY-SA-4.0, English multi-paragraph QA + adversarial abstention)
- CMRC 2018 v1.0 dev pinned slice (CC-BY-SA-4.0, Simplified Chinese multi-passage retrieval + extractive QA)
- BoolQ SuperGLUE v2 val pinned slice (CC-BY-SA-3.0, English multi-passage yes/no QA + evidence)
- DRCD v1.3 dev pinned slice (CC-BY-SA-3.0, Traditional Chinese multi-paragraph QA + evidence)

Adapters share a single uniform protocol (timeout=125s, Crewloom QA prompt,
Crewloom context assembly, JSON answer+sources output, and unified evaluator):
- crewloom-codex-gpt (DEFAULT Crewloom Runtime using GPT via Codex CLI)
- crewloom-offline (Crewloom local heuristic retrieval baseline)
- agy-cli (comparable external local Agent CLI control, when installed & logged in)
- crewloom-claude / crewloom-deepseek / workbuddy-cli (probed honestly; reported as
  status="blocked", metrics=null when CLI, login, or model config is unavailable)

Never copies public datasets into Git (caches in .work/datasets/), never accesses
real customer/team data, never fabricates scores when blocked, and has zero external
orchestrator runtime dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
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
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

from . import VERSION
from .base import Problem, digest, dump, uid
from .brain import QA, Brain, as_json, context, qa_prompt, refs
from .desktop import Desktop
from .runners import (
    commands,
    deepseek_default_model,
    deepseek_invocation,
    stop,
    tool_error,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_DIR = ROOT / ".work" / "datasets"
CODEX_CONFIG_PATH = Path.home() / ".codex" / "config.toml"
UNIFORM_TIMEOUT_SECONDS = 125
DEFAULT_ADAPTER_ID = "crewloom-codex-gpt"

# ---------------------------------------------------------------------------
# Pinned public dataset slices (strictly verified by SHA-256, never committed)
# ---------------------------------------------------------------------------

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
    ("1603.08594", "9cf070d6671ee4a6353f79a165aa648309e01295", "extractive"),
    ("1603.08594", "87bc6f83f7f90df3c6c37659139b92657c3f7a38", "extractive"),
    ("1604.03114", "26327ccebc620a73ba37a95aabe968864e3392b2", "free_form"),
    ("1604.03114", "ababb79dd3c301f4541beafa181f6a6726839a10", "extractive"),
    ("1604.05372", "aefa333b2cf0a4000cd40566149816f5b36135e7", "free_form"),
    ("1604.08504", "dac087e1328e65ca08f66d8b5307d6624bf3943f", "yes_no"),
    ("1604.08504", "a1645d0ba50e4c29f0feb806521093e7b1459081", "free_form"),
    ("1605.03481", "b85fc420eb2f77f6f14f375cc1fcc5155eb5c0a8", "yes_no"),
    ("1605.03481", "792f6d76d2befba2af07198584aac1b189583ae4", "free_form"),
    ("1605.06083", "71e4ba4e87e6596aeca187127c0d088df6570c57", "unanswerable"),
    ("1605.06083", "7561a968470a8936d10e1ba722d2f38b5a9a4d38", "extractive"),
    ("1605.07333", "6cd8bad8a031ce6d802ded90f9754088e0c8d653", "free_form"),
    ("1605.07333", "30eacb4595014c9c0e5ee9669103d003cfdfe1e5", "extractive"),
    ("1606.02891", "642e8cf1d39faa1cd985d16750cdc6696c52db2f", "extractive"),
    ("1606.03676", "3ddff6b707767c3dd54d7104fe88b628765cae58", "free_form"),
    ("1606.03676", "0a5ffe4697913a57fda1fd5a188cd5ed59bdc5c7", "extractive"),
    ("1608.01884", "1dc2da5078a7e5ea82ccd1c90d81999a922bc9bf", "yes_no"),
    ("1608.01884", "7fa3c2c0cf7f559d43e84076a9113a390c5ba03a", "yes_no"),
    ("1608.06757", "8eefa116e3c3d3db751423cc4095d1c4153d3a5f", "extractive"),
    ("1608.08188", "ecd5770cf8cb12cb34285e26ab834301c17c53e1", "free_form"),
    ("1610.07809", "06eb9f2320451df83e27362c22eb02f4a426a018", "extractive"),
    ("1610.09225", "3611a72f754de1e256fbd25b012197e1c24e8470", "unanswerable"),
    ("1611.02988", "fa30a938b58fc05131c3854f12efe376cbad887f", "free_form"),
    ("1611.02988", "f875337f2ecd686cd7789e111174d0f14972638d", "extractive"),
    ("1611.03599", "37a79be0148e1751ffb2daabe4c8ec6680036106", "extractive"),
    ("1611.03599", "e44a6bf67ce3fde0c6608b150030e44d87eb25e3", "extractive"),
    ("1611.04798", "de0b650022ad8693465242ded169313419eed7d9", "unanswerable"),
    ("1611.04798", "41ac23e32bf208b69414f4b687c4f324c6132464", "extractive"),
    ("1612.03226", "f94b53db307685d572aefad52cd55f53d23769c2", "extractive"),
    ("1612.06685", "3c93894c4baf49deacc6ed2a14ef5e0f13b7d96f", "extractive"),
    ("1701.02962", "2fbb6322e485e7743ec3fb4bb02d44bf4b5ea8a6", "extractive"),
    ("1701.08229", "00c57e45ac6afbdfa67350a57e81b4fad0ed2885", "yes_no"),
    ("1702.03856", "8acab64ba72831633e8cc174d5469afecccf3ae9", "unanswerable"),
    ("1705.01265", "92d1a6df3041667dc662376938bc65527a5a1c3c", "yes_no"),
    ("1705.05437", "42084c41343e5a6ae58a22e5bfc5ce987b5173de", "yes_no"),
    ("1706.09673", "eda4869c67fe8bbf83db632275f053e7e0241e8c", "unanswerable"),
    ("1707.06806", "252a645af9876241fb166e5822992ce17fec6eb6", "unanswerable"),
    ("1709.05036", "0101ebfbaba75fd47868ad0c796ac44ebc19c566", "unanswerable"),
    ("1709.05036", "50cb50657572e315fd452a89f3e0be465094b66f", "yes_no"),
    ("1801.02073", "c34e80fbbfda0f1786d3b00e06cef5ada78a3f3c", "unanswerable"),
)

SQUAD_V2_PINNED_SLICE: tuple[tuple[str, str, str], ...] = (
    ("Normans", "56ddde6b9a695914005b9628", "extractive"),
    ("Sky_(United_Kingdom)", "570961aa200fba1400367f15", "extractive"),
    ("Victoria_(Australia)", "570d35b7b3d812140066d54d", "extractive"),
    ("1973_oil_crisis", "572649d8f1498d1400e8db37", "extractive"),
    ("Amazon_rainforest", "5725d16aec44d21400f3d61b", "extractive"),
    ("Economic_inequality", "5727e9523acd2414000def95", "extractive"),
    ("Ctenophora", "5a838553e60761001a2eb759", "unanswerable"),
    ("Black_Death", "5a2ec98aa83784001a7d2477", "unanswerable"),
    ("Construction", "5a25d529ef59cd001a623cec", "unanswerable"),
    ("Prime_number", "5a8933ed3b2508001a72a516", "unanswerable"),
    ("Normans", "56dde0ba66d3e219004dad75", "extractive"),
    ("Normans", "5ad3ad61604f3c001a3fec0d", "unanswerable"),
    ("Computational_complexity_theory", "56e19724cd28a01900c679f6", "extractive"),
    ("Computational_complexity_theory", "5ad53e615b96ef001a10abda", "unanswerable"),
    ("Southern_California", "5705f36452bb891400689718", "extractive"),
    ("Southern_California", "5ad02ff177cf76001a686da2", "unanswerable"),
    ("Sky_(United_Kingdom)", "57097141200fba1400367ff9", "extractive"),
    ("Sky_(United_Kingdom)", "5a2c3d73bfd06b001a5aea8b", "unanswerable"),
    ("Victoria_(Australia)", "570d50a5fed7b91900d45e7d", "extractive"),
    ("Victoria_(Australia)", "5a638bf768151a001a922364", "unanswerable"),
    ("Huguenot", "5710eca0a58dae1900cd6b3a", "extractive"),
    ("Huguenot", "5ad26278d7d075001a4290ac", "unanswerable"),
    ("Steam_engine", "57115f652419e314009555b9", "extractive"),
    ("Steam_engine", "5ad3be46604f3c001a3fef37", "unanswerable"),
    ("Oxygen", "571cdcb85efbb31900334e0c", "extractive"),
    ("Oxygen", "5ad262e2d7d075001a4290ca", "unanswerable"),
    ("1973_oil_crisis", "572659535951b619008f703f", "extractive"),
    ("1973_oil_crisis", "5a38ceaaa4b263001a8c1933", "unanswerable"),
    ("European_Union_law", "5726545f708984140094c2a5", "extractive"),
    ("European_Union_law", "5ad1373b645df0001a2d11cc", "unanswerable"),
    ("Amazon_rainforest", "5729fd56af94a219006aa72f", "extractive"),
    ("Amazon_rainforest", "5a0c807ff5590b0018dab44e", "unanswerable"),
    ("Ctenophora", "57268da7f1498d1400e8e39c", "extractive"),
    ("Ctenophora", "5a839ccfe60761001a2eb81f", "unanswerable"),
    ("Fresno,_California", "5725daa8ec44d21400f3d6b3", "extractive"),
    ("Fresno,_California", "5a7b0e2221c2de001afe9d14", "unanswerable"),
    ("Packet_switching", "572648d1708984140094c15d", "extractive"),
    ("Packet_switching", "5a55319c134fea001a0e19ba", "unanswerable"),
    ("Black_Death", "57264991f1498d1400e8db2e", "extractive"),
    ("Black_Death", "5a2ebb5fa83784001a7d2447", "unanswerable"),
    ("Geology", "57266193dd62a815002e832a", "extractive"),
    ("Geology", "5a57cf7a770dc0001aeefda2", "unanswerable"),
    ("Pharmacy", "5726ddf6f1498d1400e8ee04", "extractive"),
    ("Civil_disobedience", "5728202c4b864d19001644ec", "extractive"),
    ("Construction", "57274046dd62a815002e9a12", "extractive"),
    ("Private_school", "572754dd708984140094dc3c", "extractive"),
    ("Harvard_University", "5727cebc2ca10214002d96f0", "extractive"),
    ("Jacksonville,_Florida", "57280e1aff5b5019007d9bec", "extractive"),
    ("Economic_inequality", "572a0bafaf94a219006aa765", "extractive"),
    ("University_of_Chicago", "572847ff3acd2414000df869", "extractive"),
)

CMRC2018_PINNED_SLICE: tuple[tuple[str, str, str], ...] = (
    ("DEV_0", "DEV_0_QUERY_0", "extractive"),
    ("DEV_1", "DEV_1_QUERY_0", "extractive"),
    ("DEV_2", "DEV_2_QUERY_0", "extractive"),
    ("DEV_3", "DEV_3_QUERY_0", "extractive"),
    ("DEV_15", "DEV_15_QUERY_0", "extractive"),
    ("DEV_32", "DEV_32_QUERY_0", "extractive"),
    ("DEV_59", "DEV_59_QUERY_0", "extractive"),
    ("DEV_85", "DEV_85_QUERY_0", "extractive"),
    ("DEV_132", "DEV_132_QUERY_0", "extractive"),
    ("DEV_240", "DEV_240_QUERY_0", "extractive"),
    ("DEV_17", "DEV_17_QUERY_0", "extractive"),
    ("DEV_36", "DEV_36_QUERY_0", "extractive"),
    ("DEV_55", "DEV_55_QUERY_0", "extractive"),
    ("DEV_72", "DEV_72_QUERY_0", "extractive"),
    ("DEV_92", "DEV_92_QUERY_0", "extractive"),
    ("DEV_111", "DEV_111_QUERY_0", "extractive"),
    ("DEV_130", "DEV_130_QUERY_0", "extractive"),
    ("DEV_152", "DEV_152_QUERY_0", "extractive"),
    ("DEV_170", "DEV_170_QUERY_0", "extractive"),
    ("DEV_188", "DEV_188_QUERY_0", "extractive"),
    ("DEV_206", "DEV_206_QUERY_0", "extractive"),
    ("DEV_223", "DEV_223_QUERY_0", "extractive"),
    ("DEV_241", "DEV_241_QUERY_0", "extractive"),
    ("DEV_259", "DEV_259_QUERY_0", "extractive"),
    ("DEV_277", "DEV_277_QUERY_0", "extractive"),
    ("DEV_295", "DEV_295_QUERY_0", "extractive"),
    ("DEV_312", "DEV_312_QUERY_0", "extractive"),
    ("DEV_329", "DEV_329_QUERY_0", "extractive"),
    ("DEV_346", "DEV_346_QUERY_0", "extractive"),
    ("DEV_364", "DEV_364_QUERY_0", "extractive"),
    ("DEV_382", "DEV_382_QUERY_0", "extractive"),
    ("DEV_401", "DEV_401_QUERY_0", "extractive"),
    ("DEV_420", "DEV_420_QUERY_0", "extractive"),
    ("DEV_437", "DEV_437_QUERY_0", "extractive"),
    ("DEV_456", "DEV_456_QUERY_0", "extractive"),
    ("DEV_474", "DEV_474_QUERY_0", "extractive"),
    ("DEV_491", "DEV_491_QUERY_0", "extractive"),
    ("DEV_511", "DEV_511_QUERY_0", "extractive"),
    ("DEV_531", "DEV_531_QUERY_0", "extractive"),
    ("DEV_551", "DEV_551_QUERY_0", "extractive"),
    ("DEV_570", "DEV_570_QUERY_0", "extractive"),
    ("DEV_591", "DEV_591_QUERY_0", "extractive"),
    ("DEV_611", "DEV_611_QUERY_0", "extractive"),
    ("DEV_630", "DEV_630_QUERY_0", "extractive"),
    ("DEV_1007", "DEV_1007_QUERY_0", "extractive"),
    ("DEV_1029", "DEV_1029_QUERY_0", "extractive"),
    ("DEV_1050", "DEV_1050_QUERY_0", "extractive"),
    ("DEV_1068", "DEV_1068_QUERY_0", "extractive"),
    ("DEV_1088", "DEV_1088_QUERY_0", "extractive"),
    ("DEV_1107", "DEV_1107_QUERY_0", "extractive"),
)

CMRC2018_ROOM_PASSAGES = 12
BOOLQ_ROOM_PASSAGES = 12

BOOLQ_PINNED_SLICE: tuple[tuple[str, str, str], ...] = (
    ("1", "boolq-val-1", "yes_no"),
    ("2", "boolq-val-2", "yes_no"),
    ("3", "boolq-val-3", "yes_no"),
    ("4", "boolq-val-4", "yes_no"),
    ("6", "boolq-val-6", "yes_no"),
    ("0", "boolq-val-0", "yes_no"),
    ("5", "boolq-val-5", "yes_no"),
    ("11", "boolq-val-11", "yes_no"),
    ("20", "boolq-val-20", "yes_no"),
    ("27", "boolq-val-27", "yes_no"),
    ("7", "boolq-val-7", "yes_no"),
    ("8", "boolq-val-8", "yes_no"),
    ("9", "boolq-val-9", "yes_no"),
    ("10", "boolq-val-10", "yes_no"),
    ("12", "boolq-val-12", "yes_no"),
    ("13", "boolq-val-13", "yes_no"),
    ("14", "boolq-val-14", "yes_no"),
    ("15", "boolq-val-15", "yes_no"),
    ("16", "boolq-val-16", "yes_no"),
    ("17", "boolq-val-17", "yes_no"),
    ("18", "boolq-val-18", "yes_no"),
    ("19", "boolq-val-19", "yes_no"),
    ("21", "boolq-val-21", "yes_no"),
    ("22", "boolq-val-22", "yes_no"),
    ("23", "boolq-val-23", "yes_no"),
    ("24", "boolq-val-24", "yes_no"),
    ("25", "boolq-val-25", "yes_no"),
    ("26", "boolq-val-26", "yes_no"),
    ("28", "boolq-val-28", "yes_no"),
    ("29", "boolq-val-29", "yes_no"),
    ("32", "boolq-val-32", "yes_no"),
    ("36", "boolq-val-36", "yes_no"),
    ("38", "boolq-val-38", "yes_no"),
    ("39", "boolq-val-39", "yes_no"),
    ("41", "boolq-val-41", "yes_no"),
    ("43", "boolq-val-43", "yes_no"),
    ("52", "boolq-val-52", "yes_no"),
    ("54", "boolq-val-54", "yes_no"),
    ("55", "boolq-val-55", "yes_no"),
    ("58", "boolq-val-58", "yes_no"),
    ("60", "boolq-val-60", "yes_no"),
    ("61", "boolq-val-61", "yes_no"),
    ("62", "boolq-val-62", "yes_no"),
    ("67", "boolq-val-67", "yes_no"),
    ("68", "boolq-val-68", "yes_no"),
    ("72", "boolq-val-72", "yes_no"),
    ("76", "boolq-val-76", "yes_no"),
    ("77", "boolq-val-77", "yes_no"),
    ("79", "boolq-val-79", "yes_no"),
    ("80", "boolq-val-80", "yes_no"),
)

DRCD_PINNED_SLICE: tuple[tuple[str, str, str], ...] = (
    ("1149", "1149-19-1", "extractive"),
    ("1151", "1151-24-1", "extractive"),
    ("1152", "1152-21-1", "extractive"),
    ("1179", "1179-27-1", "extractive"),
    ("1180", "1180-30-1", "extractive"),
    ("1190", "1190-22-1", "extractive"),
    ("1193", "1193-52-1", "extractive"),
    ("1194", "1194-2-1", "extractive"),
    ("1199", "1199-24-1", "extractive"),
    ("2485", "2485-17-1", "extractive"),
    ("1154", "1154-4-1", "extractive"),
    ("1160", "1160-7-1", "extractive"),
    ("1161", "1161-3-1", "extractive"),
    ("1174", "1174-27-1", "extractive"),
    ("1177", "1177-31-1", "extractive"),
    ("1196", "1196-6-1", "extractive"),
    ("2388", "2388-22-1", "extractive"),
    ("2430", "2430-2-1", "extractive"),
    ("2471", "2471-2-1", "extractive"),
    ("2487", "2487-4-1", "extractive"),
    ("2493", "2493-2-1", "extractive"),
    ("2496", "2496-5-1", "extractive"),
    ("2505", "2505-2-1", "extractive"),
    ("2525", "2525-16-1", "extractive"),
    ("2527", "2527-2-1", "extractive"),
    ("3206", "3206-2-1", "extractive"),
    ("3210", "3210-7-1", "extractive"),
    ("3213", "3213-38-1", "extractive"),
    ("3224", "3224-3-1", "extractive"),
    ("3229", "3229-5-1", "extractive"),
    ("3241", "3241-6-1", "extractive"),
    ("3299", "3299-4-1", "extractive"),
    ("3303", "3303-6-1", "extractive"),
    ("3341", "3341-8-1", "extractive"),
    ("3355", "3355-6-1", "extractive"),
    ("3521", "3521-5-1", "extractive"),
    ("3562", "3562-3-1", "extractive"),
    ("4869", "4869-3-1", "extractive"),
    ("4885", "4885-4-1", "extractive"),
    ("4893", "4893-4-1", "extractive"),
    ("4911", "4911-12-1", "extractive"),
    ("4941", "4941-32-1", "extractive"),
    ("4949", "4949-4-1", "extractive"),
    ("4962", "4962-6-1", "extractive"),
    ("4982", "4982-24-1", "extractive"),
    ("5453", "5453-4-1", "extractive"),
    ("5528", "5528-6-1", "extractive"),
    ("5597", "5597-6-1", "extractive"),
    ("5645", "5645-14-1", "extractive"),
    ("5679", "5679-8-1", "extractive"),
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
    dataset_key: str = "qasper"
    full_split_count: int = 0
    citation_supported: bool = True
    abstention_supported: bool = True
    context_construction: str = "full-document paragraphs"


QASPER_V03_SPEC = PublicDatasetSpec(
    dataset_id="qasper-v0.3-dev-slice",
    dataset_key="qasper",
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
    full_split_count=1005,
    citation_supported=True,
    abstention_supported=True,
    context_construction="full paper paragraphs loaded as room posts (10-45 paragraphs/paper, 50-task pinned slice)",
)

SQUAD_V2_SPEC = PublicDatasetSpec(
    dataset_id="squad-v2.0-dev-slice",
    dataset_key="squad_v2",
    name="SQuAD",
    version="2.0",
    split="dev",
    language="en",
    license="CC-BY-SA-4.0",
    source_url="https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v2.0.json",
    homepage_url="https://rajpurkar.github.io/SQuAD-explorer/",
    archive_filename="squad-dev-v2.0.json",
    archive_sha256="80a5225e94905956a6446d296ca1093975c4d3b3260f1d6c8f68bc2ab77182d8",
    member_filename="",
    member_sha256="",
    pinned_slice=SQUAD_V2_PINNED_SLICE,
    full_split_count=11873,
    citation_supported=True,
    abstention_supported=True,
    context_construction="full article paragraphs loaded as room posts (21-44 paragraphs/article, incl. >36-para rooms)",
)

CMRC2018_SPEC = PublicDatasetSpec(
    dataset_id="cmrc2018-v1.0-dev-slice",
    dataset_key="cmrc2018",
    name="CMRC 2018",
    version="1.0",
    split="dev",
    language="zh-CN",
    license="CC-BY-SA-4.0",
    source_url="https://raw.githubusercontent.com/ymcui/cmrc2018/master/squad-style-data/cmrc2018_dev.json",
    homepage_url="https://github.com/ymcui/cmrc2018",
    archive_filename="cmrc2018_dev.json",
    archive_sha256="e9ff74231f05c230c6fa88b84441ee334d97234cbb610991cd94b82db00c7f1f",
    member_filename="",
    member_sha256="",
    pinned_slice=CMRC2018_PINNED_SLICE,
    full_split_count=3219,
    citation_supported=True,
    abstention_supported=False,
    context_construction="deterministic 12-passage Chinese multi-article room (1 gold + 11 dev distractors)",
)

BOOLQ_SPEC = PublicDatasetSpec(
    dataset_id="boolq-superglue-v2-val-slice",
    dataset_key="boolq",
    name="BoolQ",
    version="superglue-v2",
    split="val",
    language="en",
    license="CC-BY-SA-3.0",
    source_url="https://dl.fbaipublicfiles.com/glue/superglue/data/v2/BoolQ.zip",
    homepage_url="https://super.gluebenchmark.com/tasks",
    archive_filename="BoolQ.zip",
    archive_sha256="853fbe7922f70c59629f06a39e8d9ca440c3d740e760fd3b87a5ddf3dcba2436",
    member_filename="BoolQ/val.jsonl",
    member_sha256="0c86a5045886e5795fe9052003873f7d94b88ed3028a33007c51d99e44fd66d9",
    pinned_slice=BOOLQ_PINNED_SLICE,
    full_split_count=3270,
    citation_supported=True,
    abstention_supported=False,
    context_construction="deterministic 12-passage English multi-document room (1 gold + 11 val distractors, 25 yes + 25 no)",
)

DRCD_SPEC = PublicDatasetSpec(
    dataset_id="drcd-v1.3-dev-slice",
    dataset_key="drcd",
    name="DRCD",
    version="1.3",
    split="dev",
    language="zh-TW",
    license="CC-BY-SA-3.0",
    source_url="https://raw.githubusercontent.com/DRCKnowledgeTeam/DRCD/master/DRCD_dev.json",
    homepage_url="https://github.com/DRCKnowledgeTeam/DRCD",
    archive_filename="DRCD_dev.json",
    archive_sha256="e236df03861ba241bd7b29628cd48b3b8e339c60137e041a4358b5320ed61928",
    member_filename="",
    member_sha256="",
    pinned_slice=DRCD_PINNED_SLICE,
    full_split_count=3524,
    citation_supported=True,
    abstention_supported=False,
    context_construction="full Traditional Chinese article paragraphs loaded as room posts (4-20 paragraphs/article)",
)

DATASET_SPECS: dict[str, PublicDatasetSpec] = {
    "qasper": QASPER_V03_SPEC,
    "squad_v2": SQUAD_V2_SPEC,
    "cmrc2018": CMRC2018_SPEC,
    "boolq": BOOLQ_SPEC,
    "drcd": DRCD_SPEC,
}

ADAPTER_IDS: tuple[str, ...] = (
    "crewloom-codex-gpt",
    "crewloom-offline",
    "agy-cli",
    "crewloom-claude",
    "crewloom-deepseek",
    "workbuddy-cli",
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
    dataset_key: str = "qasper"


@dataclass(frozen=True)
class CodexRuntimeInfo:
    available: bool
    logged_in: bool
    codex_version: str
    model: str
    cli_args: tuple[str, ...]
    login_status: str = ""
    blocked_reason: str = ""


@dataclass(frozen=True)
class AdapterRuntimeInfo:
    adapter_id: str
    track: str  # crewloom_runtime | runtime_provider_swap | comparable_local_agent
    provider: str
    available: bool
    logged_in: bool
    cli_version: str
    model: str
    cli_args: tuple[str, ...]
    timeout_seconds: int = UNIFORM_TIMEOUT_SECONDS
    login_status: str = ""
    blocked_reason: str = ""


class BenchmarkBlockedError(RuntimeError):
    """Raised when a live benchmark cannot run honestly (missing login, network, CLI, or hash mismatch)."""


def uniform_protocol_spec() -> dict[str, Any]:
    return {
        "timeout_seconds": UNIFORM_TIMEOUT_SECONDS,
        "prompt_template": "crewloom.brain.qa_prompt",
        "prompt_template_sha256": digest(QA),
        "context_builder": "crewloom.brain.context(shared=False, limit=36, query=question)",
        "output_format": 'JSON {"answer": str, "sources": [int]}',
        "citation_validation": "crewloom.brain.refs filtered to visible room candidate post IDs",
    }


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
        if w.lower()
        not in {
            "with",
            "from",
            "that",
            "this",
            "they",
            "their",
            "only",
            "whether",
            "there",
            "have",
            "were",
            "into",
            "through",
            "inlineform2",
        }
    ]
    cjk_phrases = re.findall(r"[\u4e00-\u9fff]{2,}", primary)
    terms = list(dict.fromkeys([*nums[:4], *words[:4], *cjk_phrases[:4]]))
    return tuple(terms[:5])


# ---------------------------------------------------------------------------
# Layer 1: dataset (download, SHA-256 verification, and deterministic slices)
# ---------------------------------------------------------------------------


def ensure_dataset_file(
    spec: PublicDatasetSpec,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    *,
    allow_download: bool = True,
    timeout: float = 60.0,
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / spec.archive_filename
    if not target.is_file():
        if not allow_download:
            raise BenchmarkBlockedError(f"缺少本地公开数据集缓存 {target} 且禁止联网下载。")
        tmp = target.with_suffix(target.suffix + ".downloading")
        try:
            with urllib.request.urlopen(spec.source_url, timeout=timeout) as resp:
                tmp.write_bytes(resp.read())
            tmp.replace(target)
        except urllib.error.HTTPError as exc:
            exc.close()
            tmp.unlink(missing_ok=True)
            raise BenchmarkBlockedError(f"无法下载公开数据集 {spec.source_url}：{exc}") from exc
        except (OSError, urllib.error.URLError) as exc:
            tmp.unlink(missing_ok=True)
            raise BenchmarkBlockedError(f"无法下载公开数据集 {spec.source_url}：{exc}") from exc
    actual = _file_sha256(target)
    if actual != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"数据集文件 {spec.archive_filename} SHA-256 校验失败：期望 {spec.archive_sha256}，实际 {actual}。"
        )
    return target


def ensure_qasper_archive(
    cache_dir: Path = DEFAULT_CACHE_DIR,
    *,
    spec: PublicDatasetSpec = QASPER_V03_SPEC,
    allow_download: bool = True,
    timeout: float = 60.0,
) -> Path:
    return ensure_dataset_file(spec, cache_dir=cache_dir, allow_download=allow_download, timeout=timeout)


def _dataset_meta(
    spec: PublicDatasetSpec,
    *,
    actual_archive_sha: str,
    actual_member_sha: str,
    tasks: list[PublicTask],
    offline_smoke_fixture: bool = False,
) -> dict[str, Any]:
    slice_manifest = [
        {"task_id": t.task_id, "paper_id": t.paper_id, "question_id": t.question_id, "kind": t.kind} for t in tasks
    ]
    is_complete = bool(spec.full_split_count and len(tasks) >= spec.full_split_count)
    return {
        "dataset_id": spec.dataset_id,
        "dataset_key": spec.dataset_key,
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
        "is_complete_dataset": is_complete,
        "full_split_count": spec.full_split_count,
        "task_count": len(tasks),
        "citation_supported": spec.citation_supported,
        "abstention_supported": spec.abstention_supported,
        "context_construction": spec.context_construction,
        "slice_hash": digest(dump(slice_manifest)),
        "slice_items": slice_manifest,
        "offline_smoke_fixture": offline_smoke_fixture,
    }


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
                dataset_key="qasper",
            )
        )

    meta = _dataset_meta(
        spec,
        actual_archive_sha=actual_archive_sha,
        actual_member_sha=actual_member_sha,
        tasks=tasks,
    )
    return tasks, meta


def load_squad_v2_slice(
    json_path: Path,
    *,
    spec: PublicDatasetSpec = SQUAD_V2_SPEC,
    limit: int | None = None,
    verify_checksums: bool = True,
) -> tuple[list[PublicTask], dict[str, Any]]:
    if not json_path.is_file():
        raise BenchmarkBlockedError(f"找不到 SQuAD v2.0 文件：{json_path}")
    actual_sha = _file_sha256(json_path)
    if verify_checksums and actual_sha != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"SQuAD v2.0 SHA-256 不匹配：期望 {spec.archive_sha256}，实际 {actual_sha}。"
        )
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BenchmarkBlockedError(f"无法解析 SQuAD v2.0 JSON：{exc}") from exc

    articles_by_title = {art["title"]: art for art in raw.get("data", []) if isinstance(art, dict)}
    tasks: list[PublicTask] = []
    pinned = spec.pinned_slice[:limit] if limit else spec.pinned_slice
    for idx, (art_title, qid, expected_kind) in enumerate(pinned, start=1):
        art = articles_by_title.get(art_title)
        if not art:
            raise BenchmarkBlockedError(f"SQuAD v2.0 中找不到文章 {art_title}。")
        paras_raw = art.get("paragraphs", [])
        paragraphs = tuple(
            f"[{art_title} §{p_i + 1}] {(p.get('context') or '').strip()}" for p_i, p in enumerate(paras_raw)
        )
        found_qa: tuple[int, dict[str, Any]] | None = None
        for p_i, p in enumerate(paras_raw):
            for qa in p.get("qas", []):
                if qa.get("id") == qid:
                    found_qa = (p_i, qa)
                    break
            if found_qa is not None:
                break
        if found_qa is None:
            raise BenchmarkBlockedError(f"SQuAD v2.0 文章 {art_title} 中找不到问题 {qid}。")

        gold_p_idx, qa_obj = found_qa
        is_impossible = bool(qa_obj.get("is_impossible"))
        kind = "unanswerable" if is_impossible else expected_kind
        gold_answers = (
            ()
            if is_impossible
            else tuple(dict.fromkeys(str(a["text"]).strip() for a in qa_obj.get("answers", []) if str(a.get("text", "")).strip()))
        )
        gold_ev = () if is_impossible else (gold_p_idx,)
        tasks.append(
            PublicTask(
                task_id=f"squad2-{idx:02d}",
                paper_id=art_title,
                question_id=qid,
                title=art_title.replace("_", " "),
                question=str(qa_obj["question"]).strip(),
                kind=kind,
                paragraphs=paragraphs,
                gold_answers=gold_answers,
                gold_evidence_indices=gold_ev,
                key_terms=_extract_key_terms(kind, gold_answers),
                dataset_key="squad_v2",
            )
        )

    meta = _dataset_meta(spec, actual_archive_sha=actual_sha, actual_member_sha="", tasks=tasks)
    return tasks, meta


def load_cmrc2018_slice(
    json_path: Path,
    *,
    spec: PublicDatasetSpec = CMRC2018_SPEC,
    limit: int | None = None,
    verify_checksums: bool = True,
) -> tuple[list[PublicTask], dict[str, Any]]:
    if not json_path.is_file():
        raise BenchmarkBlockedError(f"找不到 CMRC 2018 文件：{json_path}")
    actual_sha = _file_sha256(json_path)
    if verify_checksums and actual_sha != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"CMRC 2018 SHA-256 不匹配：期望 {spec.archive_sha256}，实际 {actual_sha}。"
        )
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BenchmarkBlockedError(f"无法解析 CMRC 2018 JSON：{exc}") from exc

    articles = [art for art in raw.get("data", []) if isinstance(art, dict)]
    by_id = {art["id"]: (pos, art) for pos, art in enumerate(articles)}
    total_arts = len(articles)
    tasks: list[PublicTask] = []
    pinned = spec.pinned_slice[:limit] if limit else spec.pinned_slice
    for idx, (art_id, qid, expected_kind) in enumerate(pinned, start=1):
        entry = by_id.get(art_id)
        if not entry:
            raise BenchmarkBlockedError(f"CMRC 2018 中找不到条目 {art_id}。")
        art_pos, art = entry
        p0 = art["paragraphs"][0]
        qa = next((item for item in p0.get("qas", []) if item.get("id") == qid), None)
        if not qa:
            raise BenchmarkBlockedError(f"CMRC 2018 条目 {art_id} 中找不到问题 {qid}。")

        # Build a deterministic multi-document room of 12 passages (1 gold + 11 distractors)
        # placing the gold passage at a deterministic non-zero slot ((idx * 3) % bundle_size).
        distractors: list[dict[str, Any]] = []
        step = 1
        while len(distractors) < min(CMRC2018_ROOM_PASSAGES - 1, max(0, total_arts - 1)):
            cand = articles[(art_pos + step * 7) % total_arts]
            step += 1
            if cand["id"] != art_id and all(d["id"] != cand["id"] for d in distractors):
                distractors.append(cand)
            if step > total_arts + 5:
                break
        bundle_size = len(distractors) + 1
        gold_slot = (idx * 3) % bundle_size
        ordered_arts = distractors[:gold_slot] + [art] + distractors[gold_slot:]
        paragraphs = tuple(
            f"[{item.get('title') or item['id']}] {(item['paragraphs'][0].get('context') or '').strip()}"
            for item in ordered_arts
        )
        gold_answers = tuple(
            dict.fromkeys(str(a["text"]).strip() for a in qa.get("answers", []) if str(a.get("text", "")).strip())
        )
        tasks.append(
            PublicTask(
                task_id=f"cmrc2018-{idx:02d}",
                paper_id=art_id,
                question_id=qid,
                title=str(art.get("title") or art_id).strip(),
                question=str(qa["question"]).strip(),
                kind=expected_kind,
                paragraphs=paragraphs,
                gold_answers=gold_answers,
                gold_evidence_indices=(gold_slot,),
                key_terms=_extract_key_terms(expected_kind, gold_answers),
                dataset_key="cmrc2018",
            )
        )

    meta = _dataset_meta(spec, actual_archive_sha=actual_sha, actual_member_sha="", tasks=tasks)
    return tasks, meta


def load_boolq_slice(
    archive_path: Path,
    *,
    spec: PublicDatasetSpec = BOOLQ_SPEC,
    limit: int | None = None,
    verify_checksums: bool = True,
) -> tuple[list[PublicTask], dict[str, Any]]:
    if not archive_path.is_file():
        raise BenchmarkBlockedError(f"找不到 BoolQ 归档：{archive_path}")
    actual_archive_sha = _file_sha256(archive_path)
    if verify_checksums and actual_archive_sha != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"BoolQ 压缩包 SHA-256 不匹配：期望 {spec.archive_sha256}，实际 {actual_archive_sha}。"
        )
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            raw_bytes = zf.read(spec.member_filename)
    except (OSError, zipfile.BadZipFile, KeyError) as exc:
        raise BenchmarkBlockedError(f"无法读取 BoolQ 归档成员 {spec.member_filename}：{exc}") from exc

    actual_member_sha = hashlib.sha256(raw_bytes).hexdigest()
    if verify_checksums and actual_member_sha != spec.member_sha256:
        raise BenchmarkBlockedError(
            f"{spec.member_filename} SHA-256 不匹配：期望 {spec.member_sha256}，实际 {actual_member_sha}。"
        )

    rows = [json.loads(line) for line in raw_bytes.decode("utf-8").splitlines() if line.strip()]
    by_idx = {str(r["idx"]): (pos, r) for pos, r in enumerate(rows)}
    total_rows = len(rows)
    tasks: list[PublicTask] = []
    pinned = spec.pinned_slice[:limit] if limit else spec.pinned_slice
    for idx, (row_id, qid, expected_kind) in enumerate(pinned, start=1):
        entry = by_idx.get(row_id)
        if not entry:
            raise BenchmarkBlockedError(f"BoolQ 中找不到 idx={row_id}。")
        row_pos, row = entry
        distractors: list[dict[str, Any]] = []
        step = 1
        while len(distractors) < min(BOOLQ_ROOM_PASSAGES - 1, max(0, total_rows - 1)):
            cand = rows[(row_pos + step * 13) % total_rows]
            step += 1
            if str(cand["idx"]) != row_id and all(str(d["idx"]) != str(cand["idx"]) for d in distractors):
                distractors.append(cand)
            if step > total_rows + 5:
                break
        bundle_size = len(distractors) + 1
        gold_slot = (idx * 3) % bundle_size
        ordered_rows = distractors[:gold_slot] + [row] + distractors[gold_slot:]
        paragraphs = tuple(str(item.get("passage") or "").strip() for item in ordered_rows)
        gold_label = "yes" if bool(row.get("label")) else "no"
        title = str(row.get("passage") or "").split("--", 1)[0].strip()[:80] or f"BoolQ-{row_id}"
        question = str(row.get("question") or "").strip()
        if question and not question.endswith("?"):
            question += "?"
        tasks.append(
            PublicTask(
                task_id=f"boolq-{idx:02d}",
                paper_id=f"boolq-{row_id}",
                question_id=qid,
                title=title,
                question=question,
                kind=expected_kind,
                paragraphs=paragraphs,
                gold_answers=(gold_label,),
                gold_evidence_indices=(gold_slot,),
                key_terms=(),
                dataset_key="boolq",
            )
        )

    meta = _dataset_meta(
        spec,
        actual_archive_sha=actual_archive_sha,
        actual_member_sha=actual_member_sha,
        tasks=tasks,
    )
    return tasks, meta


def load_drcd_slice(
    json_path: Path,
    *,
    spec: PublicDatasetSpec = DRCD_SPEC,
    limit: int | None = None,
    verify_checksums: bool = True,
) -> tuple[list[PublicTask], dict[str, Any]]:
    if not json_path.is_file():
        raise BenchmarkBlockedError(f"找不到 DRCD 文件：{json_path}")
    actual_sha = _file_sha256(json_path)
    if verify_checksums and actual_sha != spec.archive_sha256:
        raise BenchmarkBlockedError(
            f"DRCD SHA-256 不匹配：期望 {spec.archive_sha256}，实际 {actual_sha}。"
        )
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BenchmarkBlockedError(f"无法解析 DRCD JSON：{exc}") from exc

    articles_by_id = {str(art["id"]): art for art in raw.get("data", []) if isinstance(art, dict)}
    tasks: list[PublicTask] = []
    pinned = spec.pinned_slice[:limit] if limit else spec.pinned_slice
    for idx, (art_id, qid, expected_kind) in enumerate(pinned, start=1):
        art = articles_by_id.get(art_id)
        if not art:
            raise BenchmarkBlockedError(f"DRCD 中找不到文章 {art_id}。")
        paras_raw = art.get("paragraphs", [])
        title = str(art.get("title") or art_id).strip()
        paragraphs = tuple(
            f"[{title} §{p_i + 1}] {(p.get('context') or '').strip()}" for p_i, p in enumerate(paras_raw)
        )
        found_qa: tuple[int, dict[str, Any]] | None = None
        for p_i, p in enumerate(paras_raw):
            for qa in p.get("qas", []):
                if str(qa.get("id")) == qid:
                    found_qa = (p_i, qa)
                    break
            if found_qa is not None:
                break
        if found_qa is None:
            raise BenchmarkBlockedError(f"DRCD 文章 {art_id} 中找不到问题 {qid}。")
        gold_p_idx, qa_obj = found_qa
        gold_answers = tuple(
            dict.fromkeys(str(a["text"]).strip() for a in qa_obj.get("answers", []) if str(a.get("text", "")).strip())
        )
        tasks.append(
            PublicTask(
                task_id=f"drcd-{idx:02d}",
                paper_id=art_id,
                question_id=qid,
                title=title,
                question=str(qa_obj["question"]).strip(),
                kind=expected_kind,
                paragraphs=paragraphs,
                gold_answers=gold_answers,
                gold_evidence_indices=(gold_p_idx,),
                key_terms=_extract_key_terms(expected_kind, gold_answers),
                dataset_key="drcd",
            )
        )

    meta = _dataset_meta(spec, actual_archive_sha=actual_sha, actual_member_sha="", tasks=tasks)
    return tasks, meta


def load_dataset_slice(
    dataset_key: str,
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    limit: int | None = None,
    allow_download: bool = True,
    verify_checksums: bool = True,
) -> tuple[list[PublicTask], dict[str, Any]]:
    if dataset_key not in DATASET_SPECS:
        raise ValueError(f"Unsupported dataset: {dataset_key}")
    spec = DATASET_SPECS[dataset_key]
    local_file = ensure_dataset_file(spec, cache_dir=cache_dir, allow_download=allow_download)
    if dataset_key == "qasper":
        return load_qasper_slice(local_file, spec=spec, limit=limit, verify_checksums=verify_checksums)
    if dataset_key == "squad_v2":
        return load_squad_v2_slice(local_file, spec=spec, limit=limit, verify_checksums=verify_checksums)
    if dataset_key == "cmrc2018":
        return load_cmrc2018_slice(local_file, spec=spec, limit=limit, verify_checksums=verify_checksums)
    if dataset_key == "boolq":
        return load_boolq_slice(local_file, spec=spec, limit=limit, verify_checksums=verify_checksums)
    return load_drcd_slice(local_file, spec=spec, limit=limit, verify_checksums=verify_checksums)


def load_offline_smoke_dataset() -> tuple[list[PublicTask], dict[str, Any]]:
    """Deterministic multi-language QASPER/SQuAD/CMRC-schema fixture for offline CI smoke tests."""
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
            dataset_key="smoke",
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
            dataset_key="smoke",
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
            dataset_key="smoke",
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
            dataset_key="smoke",
        ),
    ]
    slice_manifest = [
        {"task_id": t.task_id, "paper_id": t.paper_id, "question_id": t.question_id, "kind": t.kind} for t in tasks
    ]
    meta = {
        "dataset_id": "qasper-format-offline-smoke-v1",
        "dataset_key": "smoke",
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
        "is_complete_dataset": False,
        "full_split_count": len(tasks),
        "task_count": len(tasks),
        "citation_supported": True,
        "abstention_supported": True,
        "context_construction": "synthetic offline smoke fixture",
        "slice_hash": digest(dump(slice_manifest)),
        "slice_items": slice_manifest,
        "offline_smoke_fixture": True,
    }
    return tasks, meta


# ---------------------------------------------------------------------------
# Layer 2: adapter (comparable CLI probes & runner configs)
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


def agy_exec_args(model: str = "", timeout_s: int = UNIFORM_TIMEOUT_SECONDS) -> tuple[str, ...]:
    return (
        "--sandbox",
        "--effort",
        "low",
        "--disable-slash-commands",
        "--output-format",
        "json",
        "--print-timeout",
        f"{timeout_s}s",
        *(("--model", model) if model else ()),
        "--print",
        "<prompt>",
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


def _sanitized_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith(("_PYI_", "DYLD_", "ORCA_", "CODEX_THREAD_ID", "CLAUDECODE", "CREWLOOM_")):
            env.pop(key, None)
    return env


def probe_adapter(
    adapter_id: str,
    *,
    model_override: str = "",
    timeout_s: int = UNIFORM_TIMEOUT_SECONDS,
) -> AdapterRuntimeInfo:
    if adapter_id not in ADAPTER_IDS:
        raise ValueError(f"Unsupported adapter: {adapter_id}")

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
            timeout_seconds=timeout_s,
            login_status="offline-local",
        )

    if adapter_id == "crewloom-codex-gpt":
        info = probe_codex_cli(model_override=model_override)
        return AdapterRuntimeInfo(
            adapter_id="crewloom-codex-gpt",
            track="crewloom_runtime",
            provider="codex",
            available=info.available,
            logged_in=info.logged_in,
            cli_version=info.codex_version,
            model=info.model,
            cli_args=info.cli_args,
            timeout_seconds=timeout_s,
            login_status=info.login_status,
            blocked_reason=info.blocked_reason,
        )

    tools = commands()

    if adapter_id == "agy-cli":
        cmd = tools.get("agy")
        args = agy_exec_args(model_override.strip(), timeout_s)
        resolved_model = model_override.strip() or "default (agy-cli)"
        if not cmd:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="comparable_local_agent",
                provider="agy",
                available=False,
                logged_in=False,
                cli_version="missing",
                model=resolved_model,
                cli_args=args,
                timeout_seconds=timeout_s,
                blocked_reason="未找到本机 agy 命令行，无法运行 Antigravity CLI 对照。",
            )
        try:
            ver = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=10, check=False)
            cli_ver = (ver.stdout or ver.stderr).strip() or "unknown"
            usage_proc = subprocess.run(cmd + ["usage"], capture_output=True, text=True, timeout=15, check=False)
            status_text = (usage_proc.stdout + " " + usage_proc.stderr).strip()
            low = status_text.lower()
            logged_in = usage_proc.returncode == 0 and ("not logged in" not in low) and ("login" not in low)
        except (OSError, subprocess.SubprocessError) as exc:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="comparable_local_agent",
                provider="agy",
                available=True,
                logged_in=False,
                cli_version="error",
                model=resolved_model,
                cli_args=args,
                timeout_seconds=timeout_s,
                blocked_reason=f"无法检查 agy 登录状态：{exc}",
            )
        if not logged_in:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="comparable_local_agent",
                provider="agy",
                available=True,
                logged_in=False,
                cli_version=cli_ver,
                model=resolved_model,
                cli_args=args,
                timeout_seconds=timeout_s,
                login_status=status_text[:200],
                blocked_reason="agy CLI 尚未登录或额度接口不可用。",
            )
        return AdapterRuntimeInfo(
            adapter_id=adapter_id,
            track="comparable_local_agent",
            provider="agy",
            available=True,
            logged_in=True,
            cli_version=cli_ver,
            model=resolved_model,
            cli_args=args,
            timeout_seconds=timeout_s,
            login_status="logged-in (usage verified)",
        )

    if adapter_id == "crewloom-claude":
        cmd = tools.get("claude")
        args = (
            "--print",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--settings",
            '{"disableAllHooks":true}',
            "--disable-slash-commands",
            "--permission-mode",
            "dontAsk",
            "--no-session-persistence",
        )
        if not cmd:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="runtime_provider_swap",
                provider="claude",
                available=False,
                logged_in=False,
                cli_version="missing",
                model=model_override.strip() or "default (claude)",
                cli_args=args,
                timeout_seconds=timeout_s,
                blocked_reason="未找到本机 claude 命令行。",
            )
        try:
            ver = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=10, check=False)
            cli_ver = (ver.stdout or ver.stderr).strip() or "unknown"
            auth = subprocess.run(cmd + ["auth", "status"], capture_output=True, text=True, timeout=10, check=False)
            raw_auth = (auth.stdout or auth.stderr).strip()
            logged_in = False
            try:
                parsed = json.loads(auth.stdout)
                logged_in = bool(parsed.get("loggedIn"))
            except ValueError:
                low = raw_auth.lower()
                logged_in = auth.returncode == 0 and ("logged in" in low) and ("not logged in" not in low)
        except (OSError, subprocess.SubprocessError) as exc:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="runtime_provider_swap",
                provider="claude",
                available=True,
                logged_in=False,
                cli_version="error",
                model=model_override.strip() or "default (claude)",
                cli_args=args,
                timeout_seconds=timeout_s,
                blocked_reason=f"无法检查 Claude Code 登录状态：{exc}",
            )
        if not logged_in:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="runtime_provider_swap",
                provider="claude",
                available=True,
                logged_in=False,
                cli_version=cli_ver,
                model=model_override.strip() or "default (claude)",
                cli_args=args,
                timeout_seconds=timeout_s,
                login_status="loggedIn=false",
                blocked_reason="Claude Code CLI 未登录（claude auth status 返回 loggedIn=false）。",
            )
        return AdapterRuntimeInfo(
            adapter_id=adapter_id,
            track="runtime_provider_swap",
            provider="claude",
            available=True,
            logged_in=True,
            cli_version=cli_ver,
            model=model_override.strip() or "default (claude)",
            cli_args=args,
            timeout_seconds=timeout_s,
            login_status="loggedIn=true",
        )

    if adapter_id == "crewloom-deepseek":
        cmd = tools.get("deepseek")
        resolved_model = model_override.strip() or deepseek_default_model() or "default (dsh)"
        args = ("--profile", "headless", "--permission-mode", "read-only", "--approval-policy", "never", "-")
        if not cmd:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="runtime_provider_swap",
                provider="deepseek",
                available=False,
                logged_in=False,
                cli_version="missing",
                model=resolved_model,
                cli_args=args,
                timeout_seconds=timeout_s,
                blocked_reason="未找到本机 DeepSeek Harness (dsh) 命令行。",
            )
        try:
            ver = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=10, check=False)
            cli_ver = (ver.stdout or ver.stderr).strip() or "unknown"
            with deepseek_invocation(
                cmd,
                model="" if resolved_model == "default (dsh)" else resolved_model,
                permission_mode="read-only",
                approval_policy="never",
            ) as invocation:
                probe = subprocess.run(
                    invocation + ["-"],
                    input="Reply with exactly OK.",
                    capture_output=True,
                    text=True,
                    timeout=15,
                    env=_sanitized_env(),
                    check=False,
                )
            combined = (probe.stdout + " " + probe.stderr).strip()
            if probe.returncode != 0 or not probe.stdout.strip():
                reason_line = next((ln.strip() for ln in combined.splitlines() if ln.strip()), "dsh headless 探活失败")
                return AdapterRuntimeInfo(
                    adapter_id=adapter_id,
                    track="runtime_provider_swap",
                    provider="deepseek",
                    available=True,
                    logged_in=False,
                    cli_version=cli_ver,
                    model=resolved_model,
                    cli_args=args,
                    timeout_seconds=timeout_s,
                    login_status=reason_line[:200],
                    blocked_reason=f"DeepSeek Harness (dsh) 不可用：{reason_line[:200]}",
                )
        except (OSError, subprocess.SubprocessError) as exc:
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="runtime_provider_swap",
                provider="deepseek",
                available=True,
                logged_in=False,
                cli_version="error",
                model=resolved_model,
                cli_args=args,
                timeout_seconds=timeout_s,
                blocked_reason=f"无法探活 DeepSeek Harness (dsh)：{exc}",
            )
        return AdapterRuntimeInfo(
            adapter_id=adapter_id,
            track="runtime_provider_swap",
            provider="deepseek",
            available=True,
            logged_in=True,
            cli_version=cli_ver,
            model=resolved_model,
            cli_args=args,
            timeout_seconds=timeout_s,
            login_status="headless-ready",
        )

    # workbuddy-cli
    cmd = tools.get("workbuddy")
    args = (
        "--print",
        "--output-format",
        "json",
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
    )
    if not cmd:
        return AdapterRuntimeInfo(
            adapter_id=adapter_id,
            track="comparable_local_agent",
            provider="workbuddy",
            available=False,
            logged_in=False,
            cli_version="missing",
            model=model_override.strip() or "default (workbuddy)",
            cli_args=args,
            timeout_seconds=timeout_s,
            blocked_reason="未找到本机 WorkBuddy CLI。",
        )
    try:
        ver = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=10, check=False)
        cli_ver = (ver.stdout or ver.stderr).strip() or "unknown"
        probe = subprocess.run(
            cmd + list(args),
            input="Reply OK",
            capture_output=True,
            text=True,
            timeout=15,
            env=_sanitized_env(),
            check=False,
        )
        combined = (probe.stdout + " " + probe.stderr).strip()
        if probe.returncode != 0 or "authentication required" in combined.lower() or "/login" in combined.lower():
            reason_line = next((ln.strip() for ln in combined.splitlines() if ln.strip()), "WorkBuddy 未登录")
            return AdapterRuntimeInfo(
                adapter_id=adapter_id,
                track="comparable_local_agent",
                provider="workbuddy",
                available=True,
                logged_in=False,
                cli_version=cli_ver,
                model=model_override.strip() or "default (workbuddy)",
                cli_args=args,
                timeout_seconds=timeout_s,
                login_status=reason_line[:200],
                blocked_reason=f"WorkBuddy CLI 未登录：{reason_line[:200]}",
            )
    except (OSError, subprocess.SubprocessError) as exc:
        return AdapterRuntimeInfo(
            adapter_id=adapter_id,
            track="comparable_local_agent",
            provider="workbuddy",
            available=True,
            logged_in=False,
            cli_version="error",
            model=model_override.strip() or "default (workbuddy)",
            cli_args=args,
            timeout_seconds=timeout_s,
            blocked_reason=f"无法探活 WorkBuddy CLI：{exc}",
        )
    return AdapterRuntimeInfo(
        adapter_id=adapter_id,
        track="comparable_local_agent",
        provider="workbuddy",
        available=True,
        logged_in=True,
        cli_version=cli_ver,
        model=model_override.strip() or "default (workbuddy)",
        cli_args=args,
        timeout_seconds=timeout_s,
        login_status="ready",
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
# Layer 3: sandbox (uniform context, prompt, timeout, and output validation)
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


def _run_external_cli_qa(
    adapter_id: str,
    prompt: str,
    cwd: Path,
    *,
    model: str = "",
    timeout_s: int = UNIFORM_TIMEOUT_SECONDS,
) -> tuple[str, dict[str, Any]]:
    tools = commands()
    if adapter_id == "agy-cli":
        cmd = tools.get("agy")
        if not cmd:
            raise Problem("未找到本机 agy 命令行。", 409)
        args = cmd + [
            "--sandbox",
            "--effort",
            "low",
            "--disable-slash-commands",
            "--output-format",
            "json",
            "--print-timeout",
            f"{timeout_s}s",
            *(["--model", model] if model else []),
            "--print",
            prompt,
        ]
        stdin_text = ""
    elif adapter_id == "workbuddy-cli":
        cmd = tools.get("workbuddy")
        if not cmd:
            raise Problem("未找到本机 WorkBuddy 命令行。", 409)
        args = cmd + [
            "--print",
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            *(["--model", model] if model else []),
        ]
        stdin_text = prompt
    else:
        raise Problem(f"不支持的外部对照适配器：{adapter_id}", 400)

    try:
        proc = subprocess.Popen(
            args,
            cwd=str(cwd),
            env=_sanitized_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        raise Problem(f"启动对照 Agent 失败：{exc}", 409) from exc

    try:
        stdout, stderr = proc.communicate(stdin_text, timeout=timeout_s + 5)
    except subprocess.TimeoutExpired as exc:
        stop(proc)
        raise Problem("对照 Agent 运行超时。", 504) from exc
    finally:
        stop(proc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()

    if proc.returncode != 0 or not stdout.strip():
        raise Problem(tool_error((stdout or "") + " " + (stderr or "")), 502)

    raw_line = stdout.strip()
    # External CLIs occasionally print warnings before the final JSON payload.
    parsed: Any = None
    try:
        parsed = json.loads(raw_line)
    except ValueError:
        for line in reversed(raw_line.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    break
                except ValueError:
                    continue
    if not isinstance(parsed, dict):
        raise Problem("对照 Agent 未返回有效 JSON 结果。", 502)
    if parsed.get("is_error") or str(parsed.get("status", "")).upper() == "ERROR":
        raise Problem(tool_error(raw_line), 502)

    raw_usage = parsed.get("usage") or {}
    normalized_usage: dict[str, Any] = {}
    if isinstance(raw_usage, dict) and raw_usage:
        normalized_usage = {
            "input_tokens": int(raw_usage.get("input_tokens") or raw_usage.get("prompt_tokens") or 0),
            "cached_input_tokens": int(raw_usage.get("cached_input_tokens") or raw_usage.get("cache_read_tokens") or 0),
            "output_tokens": int(raw_usage.get("output_tokens") or raw_usage.get("completion_tokens") or 0),
            "reasoning_output_tokens": int(
                raw_usage.get("reasoning_output_tokens") or raw_usage.get("thinking_tokens") or 0
            ),
        }
    response_text = parsed.get("response") or parsed.get("result") or parsed.get("text") or parsed.get("message") or ""
    if not isinstance(response_text, str) or not response_text.strip():
        raise Problem("对照 Agent 响应正文为空。", 502)
    return response_text.strip()[:48000], normalized_usage


def _run_task_in_sandbox(
    task: PublicTask,
    *,
    provider: str = "codex",
    model: str = "",
    adapter_id: str = "",
    timeout_s: int = UNIFORM_TIMEOUT_SECONDS,
) -> TaskExecutionResult:
    effective_adapter = adapter_id or ("crewloom-offline" if provider == "offline" else f"crewloom-{provider}")
    with tempfile.TemporaryDirectory(prefix="crewloom-pubbench-") as tmp:
        tmp_path = Path(tmp)
        app = Desktop(tmp_path / "desktop", start=False)
        try:
            cookie, res = app.auth(
                "register",
                {
                    "name": "评测成员",
                    "login": "pub-bench-user",
                    "bot": "评测搭档",
                    "password": uid(),
                    "team": "公开基准隔离团队",
                    "first": task.paper_id[:60],
                    "goal": task.title[:200],
                    "offline": True,
                },
            )
            session = app.session(cookie)
            loc = res["location"]
            room_id, topic_id = loc["room"], loc["topic"]

            if adapter_id in ("agy-cli", "workbuddy-cli"):
                pass
            elif provider != "offline":
                session.local.put(
                    "setting",
                    {
                        "id": "ai",
                        "provider": provider,
                        "auto": True,
                        "engine": provider if provider in ("codex", "claude", "deepseek") else "codex",
                        "url": "",
                        "auth": False,
                        "model": model,
                    },
                )

            post_to_idx: dict[str, int] = {}
            for p_idx, para in enumerate(task.paragraphs):
                pid = session.hub("post", {"room": room_id, "topic": topic_id, "body": para[:12000]})["post"]
                post_to_idx[pid] = p_idx

            state = session.state()
            prompt_hash = digest(
                dump(
                    {
                        "dataset_key": task.dataset_key,
                        "task_id": task.task_id,
                        "question": task.question,
                        "paragraphs": list(task.paragraphs),
                        "adapter_id": effective_adapter,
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

            if adapter_id in ("agy-cli", "workbuddy-cli"):
                # Exact same context assembly, QA prompt, JSON parser, and source validation as Brain.answer.
                value, index = context(
                    state,
                    room_id,
                    topic_id,
                    shared=False,
                    source="",
                    query=task.question,
                )
                value["messages"] = [
                    m for m in value["messages"] if index[m["id"] - 1] != synthetic_post["id"] and m["kind"] != "answer"
                ]
                value.update(question=task.question, authorized="")
                full_prompt = qa_prompt(value) + "\n以下是引用材料\n" + dump(value)
                started = time.perf_counter()
                usage: dict[str, Any] = {}
                try:
                    raw_text, usage = _run_external_cli_qa(
                        adapter_id,
                        full_prompt,
                        app.studio,
                        model=model,
                        timeout_s=timeout_s,
                    )
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    obj = as_json(raw_text)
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
                        usage=usage,
                        error=str(exc),
                        error_code=exc.code,
                    )
                candidates = {index[m["id"] - 1] for m in value["messages"]}
                sources = tuple(ref for ref in refs(obj.get("sources"), index) if ref in candidates)
                if obj.get("pending"):
                    body = "需要主人确认后处理。"
                    sources = ()
                elif not sources:
                    body = str(obj.get("answer") or "还没有找到可以核对的群内依据，请补充原话或引用文件。").strip()
                else:
                    body = str(obj.get("answer") or "").strip()[:12000]
                cited_indices = tuple(sorted({post_to_idx[r] for r in sources if r in post_to_idx}))
                abstained = _is_abstention(body, cited_indices)
                return TaskExecutionResult(
                    task=task,
                    answer=body,
                    cited_indices=cited_indices,
                    cited_post_ids=sources,
                    abstained=abstained,
                    latency_ms=elapsed_ms,
                    prompt_hash=prompt_hash,
                    usage=usage,
                )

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
            cited_refs = tuple(raw.get("refs", []))
            cited_indices = tuple(sorted({post_to_idx[r] for r in cited_refs if r in post_to_idx}))
            abstained = _is_abstention(body, cited_indices)
            return TaskExecutionResult(
                task=task,
                answer=body,
                cited_indices=cited_indices,
                cited_post_ids=cited_refs,
                abstained=abstained,
                latency_ms=elapsed_ms,
                prompt_hash=prompt_hash,
                usage=dict(brain.run.usage),
            )
        finally:
            app.close()


# ---------------------------------------------------------------------------
# Layer 4: evaluator (unified automatic metrics + explicit provenance)
# ---------------------------------------------------------------------------

ABSTENTION_PATTERNS = (
    "没有找到",
    "未找到",
    "未提及",
    "没有提及",
    "未提供",
    "没有提供",
    "未说明",
    "没有说明",
    "未明确说明",
    "未涉及",
    "没有涉及",
    "无法判断",
    "无法确定",
    "无法确认",
    "难以确定",
    "难以判断",
    "资料中没有",
    "材料中没有",
    "未给出",
    "没有给出",
    "未记载",
    "未记录",
)

_ABSTENTION_REGEX = re.compile(
    r"缺少(?:相关|足够|具体|明确|关于|有效)?(?:的)?(?:依据|证据|信息|说明|资料|材料|记录|数据|细节)"
    r"|(?:没有|无)相关(?:的)?(?:依据|证据|信息|说明|资料|材料|记录|数据|记载|内容|细节)"
    r"|(?:材料|资料|文中|文本)未(?:提及|提供|说明|给出|记载|记录|涉及|包含|涵盖|披露|列出|明确)"
    r"|\b(?:does|do|did)\s+not\s+(?:mention|specify|state|say|indicate|reveal|disclose)\b"
    r"|\b(?:doesn't|don't|didn't)\s+(?:mention|specify|state|say|indicate|reveal|disclose)\b"
    r"|\b(?:materials?|passages?|texts?|documents?|excerpts?|messages?|context|papers?|articles?|sources?|records?)\s+(?:(?:does|do|did)\s+not|(?:doesn't|don't|didn't))\s+(?:provide|contain|include|give|report|address|cover|explain)\b"
    r"|\b(?:is|are|was|were)\s+not\s+(?:explicitly\s+)?(?:mentioned|provided|specified|stated|given|included|indicated|available|reported|found|addressed|covered|explained|disclosed)\b"
    r"|\bnot\s+(?:explicitly\s+)?(?:mentioned|provided|specified|stated|given|available|found)\b"
    r"|\b(?:cannot|can't|could\s+not|couldn't|unable\s+to)\s+(?:be\s+)?(?:determined|determine|answered|answer|confirmed|confirm|verified|verify|tell|know|conclude|infer|find)\b"
    r"|\b(?:no|insufficient|not\s+enough|lack(?:s|ing)?)\s+(?:explicit\s+|direct\s+|relevant\s+|sufficient\s+|specific\s+)?(?:evidence|information|data|details|mention|basis|record)\b"
    r"|\b(?:unanswerable|missing\s+from\s+the\s+(?:provided|given|source|context|text|passage|materials?))\b"
    r"|\b(?:never\s+mentions?|nowhere\s+mentioned)\b",
    re.IGNORECASE,
)

_LEAD_PUNCT_RE = re.compile(r'^[\s"\'“‘(\[*•·\-]+')
_LEAD_YES_EN_RE = re.compile(r"^(?:yes|true|correct|affirmative|indeed)(?=$|[\s,.!?;:(\[-])", re.IGNORECASE)
_LEAD_NO_EN_RE = re.compile(
    r"^(?:no(?!\s+(?:evidence|information|mention|data|details|record|relevant|explicit|clear|basis)\b)|false|incorrect|nope|negative)(?=$|[\s,.!?;:(\[-])",
    re.IGNORECASE,
)
_LEAD_YES_ZH_RE = re.compile(
    r"^(?:是的|是|对的|对|可以|能够|能|会的|会|有的|有|确实|成立|相同|一样|属于|包含|支持|采用)(?=$|[，,。\.！!；;：:\s（(])"
)
_LEAD_NO_ZH_RE = re.compile(
    r"^(?:否|不是的|不是|不对|不可以|不能|不会|没有|不需要|不必|并非|并不|并未|不一定|不算|一般不|通常不|不坏|不相同|不一样|不属于|不包含|不支持|未采用)(?=$|[，,。\.！!；;：:\s（(])"
)
_CLAUSE_CONTRAST_RE = re.compile(
    r"\b(?:although|though|however|but|while|whereas|except)\b|不过|但是|但|然而|只是|除了",
    re.IGNORECASE,
)
_CLAUSE_NEG_EN_RE = re.compile(
    r"\b(?:does not|do not|did not|doesn't|don't|didn't|is not|are not|was not|were not|isn't|aren't|wasn't|weren't|cannot|can't|will not|won't|would not|wouldn't|has not|have not|had not|hasn't|haven't|hadn't|never|neither|none)\b",
    re.IGNORECASE,
)
_CLAUSE_NEG_ZH_RE = re.compile(
    r"(?:不能|不可以|不会|没有|不是|并非|并不|并未|不需要|不属于|不包含|不聚焦|不算|一般不|通常不|不一定|不坏)"
)
_CLAUSE_POS_EN_RE = re.compile(r"\b(?:yes|true|indeed|confirm(?:ed|s)?)\b", re.IGNORECASE)
_CLAUSE_POS_ZH_RE = re.compile(r"(?:是的|确实|可以|能够|属于|包含|聚焦|采用)")


def _strip_leading_decor(text: str) -> str:
    return _LEAD_PUNCT_RE.sub("", text.strip())


def _has_abstention_phrase(text: str) -> bool:
    low = text.lower()
    return any(pat in low for pat in ABSTENTION_PATTERNS) or bool(_ABSTENTION_REGEX.search(low))


def _is_abstention(answer: str, cited_indices: tuple[int, ...]) -> bool:
    if len(cited_indices) == 0:
        return True
    cleaned = _strip_leading_decor(answer)
    if (
        _LEAD_YES_EN_RE.match(cleaned)
        or _LEAD_NO_EN_RE.match(cleaned)
        or _LEAD_YES_ZH_RE.match(cleaned)
        or _LEAD_NO_ZH_RE.match(cleaned)
    ):
        # Preserve an explicit leading yes/no verdict even when a later sentence notes a secondary caveat.
        first_sentence = re.split(r"[.。!！\n]", cleaned, maxsplit=1)[0]
        return _has_abstention_phrase(first_sentence)
    return _has_abstention_phrase(cleaned)


def _normalize_tokens(text: str) -> list[str]:
    lowered = text.lower()
    stops = {"a", "an", "the", "of", "in", "on", "to", "for", "and", "is", "are", "was", "were"}
    tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", lowered)
    return [tok for tok in tokens if tok and tok not in stops]


def _answer_units(text: str) -> float:
    """Approximate word-equivalent length balancing English words and CJK characters."""
    tokens = _normalize_tokens(text)
    return sum(0.5 if ("\u4e00" <= tok <= "\u9fff") else 1.0 for tok in tokens)


def _contains_span(answer: str, span: str) -> bool:
    ans_norm = " ".join(answer.lower().split())
    span_norm = " ".join(span.lower().split())
    if not span_norm:
        return False
    escaped = re.escape(span_norm)
    prefix = r"(?<![a-z0-9])" if (span_norm[0].isascii() and span_norm[0].isalnum()) else ""
    suffix = r"(?![a-z0-9])" if (span_norm[-1].isascii() and span_norm[-1].isalnum()) else ""
    return bool(re.search(prefix + escaped + suffix, ans_norm))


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
    cleaned = _strip_leading_decor(answer)
    if not cleaned:
        return None
    if _LEAD_YES_EN_RE.match(cleaned) and not re.match(r"^yes\s*/\s*no\b", cleaned, re.IGNORECASE):
        return "yes"
    if _LEAD_NO_EN_RE.match(cleaned):
        return "no"
    if _LEAD_YES_ZH_RE.match(cleaned):
        return "yes"
    if _LEAD_NO_ZH_RE.match(cleaned):
        return "no"
    first_sentence = re.split(r"[.。!！?？;；\n]", cleaned, maxsplit=1)[0]
    main_clause = _CLAUSE_CONTRAST_RE.split(first_sentence, maxsplit=1)[0]
    if _has_abstention_phrase(main_clause):
        return None
    if _CLAUSE_NEG_EN_RE.search(main_clause) or _CLAUSE_NEG_ZH_RE.search(main_clause):
        return "no"
    if _CLAUSE_POS_EN_RE.search(main_clause) or _CLAUSE_POS_ZH_RE.search(main_clause):
        return "yes"
    return None


def _score_task(result: TaskExecutionResult) -> dict[str, Any]:
    task = result.task
    if result.error:
        return {
            "task_id": task.task_id,
            "dataset_key": task.dataset_key,
            "paper_id": task.paper_id,
            "question_id": task.question_id,
            "kind": task.kind,
            "succeeded": False,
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
        elif task.kind == "extractive":
            pred_units = _answer_units(result.answer)
            ans_len = len(result.answer.strip())
            concise_direct_hit = any(
                pred_units <= max(28.0, _answer_units(g) * 4.5)
                and ans_len <= max(160, len(g.strip()) * 5)
                and _contains_span(result.answer, g)
                for g in task.gold_answers
            )
            correct = (not result.abstained) and (raw_f1 >= 0.55 or concise_direct_hit)
        else:
            pred_units = _answer_units(result.answer)
            ans_len = len(result.answer.strip())
            max_gold_units = max((_answer_units(g) for g in task.gold_answers), default=1.0)
            max_gold_len = max((len(g.strip()) for g in task.gold_answers), default=1)
            unit_limit = max(45.0, max_gold_units * 4.5)
            char_limit = max(240, max_gold_len * 5)
            concise = pred_units <= unit_limit and ans_len <= char_limit
            direct_hit = concise and any(_contains_span(result.answer, g) for g in task.gold_answers)
            term_hits = sum(1 for term in task.key_terms if _contains_span(result.answer, term))
            min_hits = 2 if len(task.key_terms) >= 2 else 1
            term_ok = (
                concise
                and bool(task.key_terms)
                and term_hits >= min_hits
                and (term_hits / len(task.key_terms)) >= 0.6
            )
            correct = (not result.abstained) and (raw_f1 >= 0.35 or direct_hit or term_ok)

        cit_prec = (len(cited_ev & gold_ev) / len(cited_ev)) if cited_ev else 0.0
        cit_rec = (len(cited_ev & gold_ev) / len(gold_ev)) if gold_ev else 1.0
        cit_f1 = (2 * cit_prec * cit_rec / (cit_prec + cit_rec)) if (cit_prec + cit_rec) > 0 else 0.0
        grounded = bool(cited_ev) and all(0 <= idx < len(task.paragraphs) for idx in cited_ev)

    return {
        "task_id": task.task_id,
        "dataset_key": task.dataset_key,
        "paper_id": task.paper_id,
        "question_id": task.question_id,
        "kind": task.kind,
        "succeeded": True,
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


def _aggregate_results(
    rows: list[dict[str, Any]],
    *,
    citation_supported: bool = True,
) -> dict[str, Any]:
    latencies = [float(r["latency_ms"]) for r in rows]
    answerable = [r for r in rows if r["kind"] != "unanswerable"]
    unanswerable = [r for r in rows if r["kind"] == "unanswerable"]
    errors = [r for r in rows if r["error"]]

    error_breakdown: dict[str, int] = {}
    for err_row in errors:
        key = f"code_{err_row['error_code']}:{err_row['error'][:80]}"
        error_breakdown[key] = error_breakdown.get(key, 0) + 1

    usage_rows = [r["usage"] for r in rows if isinstance(r.get("usage"), dict) and r["usage"]]
    usage_summary = {
        "available": bool(usage_rows),
        "tasks_with_usage": len(usage_rows),
        "input_tokens": sum(int(u.get("input_tokens", 0) or 0) for u in usage_rows),
        "cached_input_tokens": sum(int(u.get("cached_input_tokens", 0) or 0) for u in usage_rows),
        "output_tokens": sum(int(u.get("output_tokens", 0) or 0) for u in usage_rows),
        "reasoning_output_tokens": sum(int(u.get("reasoning_output_tokens", 0) or 0) for u in usage_rows),
    }

    task_count = len(rows)
    task_success_rate = round((task_count - len(errors)) / max(1, task_count), 4)
    cit_prec = (
        round(statistics.fmean(r["citation_precision"] for r in answerable), 4)
        if (citation_supported and answerable)
        else None
    )
    cit_rec = (
        round(statistics.fmean(r["citation_recall"] for r in answerable), 4)
        if (citation_supported and answerable)
        else None
    )
    cit_f1 = (
        round(statistics.fmean(r["citation_f1"] for r in answerable), 4)
        if (citation_supported and answerable)
        else None
    )
    abstention_q = (
        round(sum(1 for r in unanswerable if r["abstained"]) / len(unanswerable), 4) if unanswerable else None
    )

    metrics = {
        "task_count": task_count,
        "error_count": len(errors),
        "task_success_rate": task_success_rate,
        "answer_correctness": round(sum(1 for r in rows if r["correct"]) / max(1, task_count), 4),
        "raw_token_f1": round(statistics.fmean(r["raw_token_f1"] for r in answerable), 4) if answerable else 0.0,
        "citation_precision": cit_prec,
        "citation_recall": cit_rec,
        "citation_f1": cit_f1,
        "groundedness": round(sum(1 for r in rows if r["grounded"]) / max(1, task_count), 4),
        "abstention_quality": abstention_q,
    }
    metric_provenance = {
        "task_success_rate": "exact_auto",
        "answer_correctness": "rule_based_auto (concise boundary-aware extractive span/F1, leading yes/no polarity, EN/ZH abstention rules)",
        "raw_token_f1": "exact_auto (EN word + CJK char F1; cross-lingual EN->ZH answers understated)",
        "citation_precision": "exact_auto" if citation_supported else "not_supported_by_dataset",
        "citation_recall": "exact_auto" if citation_supported else "not_supported_by_dataset",
        "citation_f1": "exact_auto" if citation_supported else "not_supported_by_dataset",
        "groundedness": "rule_based_auto (valid visible evidence citation or abstention)",
        "abstention_quality": "rule_based_auto" if unanswerable else "not_applicable_no_unanswerable_split",
        "human_semantic_equivalence": "manual_unavailable",
    }
    return {
        "metrics": metrics,
        "metric_provenance": metric_provenance,
        "latency_ms": _latency_summary(latencies),
        "usage": usage_summary,
        "error_breakdown": error_breakdown,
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


def _adapter_dict_from_info(info: AdapterRuntimeInfo | CodexRuntimeInfo | None, *, fallback_provider: str = "codex") -> dict[str, Any]:
    if isinstance(info, AdapterRuntimeInfo):
        return {
            "adapter_id": info.adapter_id,
            "track": info.track,
            "provider": info.provider,
            "model": info.model,
            "cli_version": info.cli_version,
            "codex_version": info.cli_version if info.provider == "codex" else "n/a",
            "cli_args": list(info.cli_args),
            "timeout_seconds": info.timeout_seconds,
            "logged_in": info.logged_in,
        }
    if isinstance(info, CodexRuntimeInfo):
        return {
            "adapter_id": DEFAULT_ADAPTER_ID,
            "track": "crewloom_runtime",
            "provider": "codex",
            "model": info.model,
            "cli_version": info.codex_version,
            "codex_version": info.codex_version,
            "cli_args": list(info.cli_args),
            "timeout_seconds": UNIFORM_TIMEOUT_SECONDS,
            "logged_in": info.logged_in,
        }
    return {
        "adapter_id": "crewloom-offline" if fallback_provider == "offline" else DEFAULT_ADAPTER_ID,
        "track": "crewloom_runtime",
        "provider": fallback_provider,
        "model": "",
        "cli_version": "n/a",
        "codex_version": "n/a",
        "cli_args": [],
        "timeout_seconds": UNIFORM_TIMEOUT_SECONDS,
        "logged_in": False,
    }


def _blocked_report(
    *,
    mode: str,
    reason: str,
    codex_info: AdapterRuntimeInfo | CodexRuntimeInfo | None,
    dataset_meta: dict[str, Any] | None,
    dataset_key: str = "qasper",
    raw_results_path: str = "",
) -> dict[str, Any]:
    spec = DATASET_SPECS.get(dataset_key, QASPER_V03_SPEC)
    fallback_provider = "offline" if mode in ("offline", "offline-qasper") else "codex"
    return {
        "schema_version": "1.1",
        "status": "blocked",
        "blocked_reason": reason,
        "mode": mode,
        "simulated": mode == "smoke",
        "runtime_version": VERSION,
        "git_commit": _git_commit(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "protocol": uniform_protocol_spec(),
        "adapter": _adapter_dict_from_info(codex_info, fallback_provider=fallback_provider),
        "dataset": dataset_meta
        or {
            "dataset_id": spec.dataset_id,
            "dataset_key": spec.dataset_key,
            "name": spec.name,
            "version": spec.version,
            "split": spec.split,
            "language": spec.language,
            "license": spec.license,
            "source_url": spec.source_url,
            "homepage_url": spec.homepage_url,
            "archive_filename": spec.archive_filename,
            "archive_sha256": spec.archive_sha256,
            "member_filename": spec.member_filename,
            "member_sha256": spec.member_sha256,
            "is_complete_dataset": False,
            "full_split_count": spec.full_split_count,
            "task_count": len(spec.pinned_slice),
            "citation_supported": spec.citation_supported,
            "abstention_supported": spec.abstention_supported,
        },
        "metrics": None,
        "metric_provenance": None,
        "latency_ms": None,
        "usage": {"available": False},
        "error_breakdown": {},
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


def _execute_tasks(
    tasks: list[PublicTask],
    *,
    provider: str,
    model: str,
    adapter_id: str,
    timeout_s: int = UNIFORM_TIMEOUT_SECONDS,
    workers: int = 1,
) -> list[TaskExecutionResult]:
    if workers <= 1 or len(tasks) <= 1:
        return [
            _run_task_in_sandbox(
                t,
                provider=provider,
                model=model,
                adapter_id=adapter_id,
                timeout_s=timeout_s,
            )
            for t in tasks
        ]

    def _run_one(task: PublicTask) -> TaskExecutionResult:
        return _run_task_in_sandbox(
            task,
            provider=provider,
            model=model,
            adapter_id=adapter_id,
            timeout_s=timeout_s,
        )

    with ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
        return list(pool.map(_run_one, tasks))


def run_public_benchmark(
    *,
    mode: str = "smoke",
    dataset: str = "qasper",
    adapter: str = "",
    model: str = "",
    limit: int | None = None,
    workers: int = 1,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    out_dir: Path | None = None,
    allow_download: bool = True,
) -> dict[str, Any]:
    if mode not in ("smoke", "live", "offline-qasper", "offline"):
        raise ValueError(f"Unsupported mode: {mode}")

    if mode == "smoke":
        tasks, dataset_meta = load_offline_smoke_dataset()
        if limit:
            tasks = tasks[:limit]
            dataset_meta["task_count"] = len(tasks)
        with tempfile.TemporaryDirectory(prefix="crewloom-smoke-cli-") as cli_tmp:
            fake_cli = _write_fake_codex_smoke_cli(Path(cli_tmp))
            with patch("crewloom.runners.commands", return_value={"codex": fake_cli}):
                results = [
                    _run_task_in_sandbox(
                        t,
                        provider="codex",
                        model=model or "codex-gpt-smoke-sim",
                        adapter_id=DEFAULT_ADAPTER_ID,
                    )
                    for t in tasks
                ]
        scored = [_score_task(r) for r in results]
        agg = _aggregate_results(scored, citation_supported=True)
        raw_path = _write_raw_jsonl(out_dir, "qasper-smoke-raw.jsonl", scored)
        return {
            "schema_version": "1.1",
            "status": "completed",
            "blocked_reason": "",
            "mode": "smoke",
            "simulated": True,
            "runtime_version": VERSION,
            "git_commit": _git_commit(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "protocol": uniform_protocol_spec(),
            "adapter": {
                "adapter_id": DEFAULT_ADAPTER_ID,
                "track": "crewloom_runtime",
                "provider": "codex",
                "model": model or "codex-gpt-smoke-sim",
                "cli_version": "simulated-codex-cli-jsonl",
                "codex_version": "simulated-codex-cli-jsonl",
                "cli_args": list(codex_exec_args(model or "codex-gpt-smoke-sim")),
                "timeout_seconds": UNIFORM_TIMEOUT_SECONDS,
                "logged_in": False,
            },
            "dataset": dataset_meta,
            **agg,
            "raw_results_path": raw_path,
            "notes": [
                "离线 CI smoke 模式：使用固定合成样例与模拟 Codex JSONL CLI，不代表真实公开数据集或真实 Codex GPT 分数。",
            ],
        }

    if dataset not in DATASET_SPECS:
        raise ValueError(f"Unsupported dataset: {dataset}")

    if mode in ("offline-qasper", "offline"):
        offline_info = probe_adapter("crewloom-offline")
        try:
            if dataset == "qasper":
                archive = ensure_qasper_archive(cache_dir, allow_download=allow_download)
                tasks, dataset_meta = load_qasper_slice(archive, limit=limit)
            else:
                tasks, dataset_meta = load_dataset_slice(dataset, cache_dir=cache_dir, limit=limit, allow_download=allow_download)
        except BenchmarkBlockedError as exc:
            return _blocked_report(
                mode=mode,
                reason=str(exc),
                codex_info=offline_info,
                dataset_meta=None,
                dataset_key=dataset,
            )
        results = [_run_task_in_sandbox(t, provider="offline", model="", adapter_id="crewloom-offline") for t in tasks]
        scored = [_score_task(r) for r in results]
        agg = _aggregate_results(scored, citation_supported=bool(dataset_meta.get("citation_supported", True)))
        raw_path = _write_raw_jsonl(out_dir, f"{dataset}-crewloom-offline-raw.jsonl", scored)
        return {
            "schema_version": "1.1",
            "status": "completed",
            "blocked_reason": "",
            "mode": mode,
            "simulated": False,
            "runtime_version": VERSION,
            "git_commit": _git_commit(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "protocol": uniform_protocol_spec(),
            "adapter": _adapter_dict_from_info(offline_info, fallback_provider="offline"),
            "dataset": dataset_meta,
            **agg,
            "raw_results_path": raw_path,
            "notes": [
                f"Crewloom 本机离线检索基线（无云端或 CLI 模型调用），在真实 {dataset_meta['name']} {dataset_meta['version']} {dataset_meta['split']} 固定切片（{dataset_meta['task_count']}/{dataset_meta['full_split_count']} 题）上运行。",
            ],
        }

    # mode == "live": default adapter is ALWAYS crewloom-codex-gpt (GPT via Codex CLI).
    target_adapter = adapter.strip() or DEFAULT_ADAPTER_ID
    if target_adapter == "crewloom-offline":
        return run_public_benchmark(
            mode="offline",
            dataset=dataset,
            model="",
            limit=limit,
            cache_dir=cache_dir,
            out_dir=out_dir,
            allow_download=allow_download,
        )

    adapter_info = probe_adapter(target_adapter, model_override=model)
    if not adapter_info.available or not adapter_info.logged_in:
        return _blocked_report(
            mode="live",
            reason=adapter_info.blocked_reason or f"{target_adapter} 不可用或未登录。",
            codex_info=adapter_info,
            dataset_meta=None,
            dataset_key=dataset,
        )

    try:
        if dataset == "qasper":
            archive = ensure_qasper_archive(cache_dir, allow_download=allow_download)
            tasks, dataset_meta = load_qasper_slice(archive, limit=limit)
        else:
            tasks, dataset_meta = load_dataset_slice(dataset, cache_dir=cache_dir, limit=limit, allow_download=allow_download)
    except BenchmarkBlockedError as exc:
        return _blocked_report(
            mode="live",
            reason=str(exc),
            codex_info=adapter_info,
            dataset_meta=None,
            dataset_key=dataset,
        )

    results = _execute_tasks(
        tasks,
        provider=adapter_info.provider,
        model=model.strip(),
        adapter_id=target_adapter,
        timeout_s=adapter_info.timeout_seconds,
        workers=workers,
    )
    scored = [_score_task(r) for r in results]
    raw_path = _write_raw_jsonl(out_dir, f"{dataset}-{target_adapter}-raw.jsonl", scored)

    if scored and all(bool(r["error"]) for r in scored):
        first_err = scored[0]["error"]
        return _blocked_report(
            mode="live",
            reason=f"所有真实 {target_adapter} 调用均失败（可能为网络、登录或额度受限）：{first_err}",
            codex_info=adapter_info,
            dataset_meta=dataset_meta,
            dataset_key=dataset,
            raw_results_path=raw_path,
        )

    agg = _aggregate_results(scored, citation_supported=bool(dataset_meta.get("citation_supported", True)))
    notes = [
        f"适配器 {target_adapter}（track={adapter_info.track}，provider={adapter_info.provider}，model={adapter_info.model}）在 {dataset_meta['name']} {dataset_meta['version']} {dataset_meta['split']} 固定切片（{dataset_meta['task_count']}/{dataset_meta['full_split_count']} 题，非完整数据集）上实测。",
        "所有适配器共享统一超时（125s）、Crewloom 自适应 QA 提示词、Crewloom context() 上下文装配、JSON 输出格式与自动评估器。",
    ]
    if dataset_meta["language"] == "en":
        notes.append(
            "Crewloom QA 提示词根据问题语言给出动态提示，并要求保留原文专有名词、数字与证据；英文任务仍可能因规则评估与语义转述差异产生偏差。citation_precision / citation_recall / groundedness 为跨语言无关的证据定位指标，人工语义等价评审当前不可得。"
        )
    return {
        "schema_version": "1.1",
        "status": "completed",
        "blocked_reason": "",
        "mode": "live",
        "simulated": False,
        "runtime_version": VERSION,
        "git_commit": _git_commit(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "protocol": uniform_protocol_spec(),
        "adapter": _adapter_dict_from_info(adapter_info),
        "dataset": dataset_meta,
        **agg,
        "raw_results_path": raw_path,
        "notes": notes,
    }


def run_benchmark_matrix(
    *,
    datasets: tuple[str, ...] = ("qasper", "squad_v2", "cmrc2018", "boolq", "drcd"),
    adapters: tuple[str, ...] = ADAPTER_IDS,
    model: str = "",
    agy_model: str = "",
    deepseek_model: str = "",
    limit: int | None = None,
    workers: int = 1,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    out_dir: Path | None = None,
    allow_download: bool = True,
) -> dict[str, Any]:
    """Run a comparable multi-dataset x multi-adapter matrix with honest blocked reporting."""
    adapter_probes: dict[str, AdapterRuntimeInfo] = {}
    for ad_id in adapters:
        override = (
            model
            if ad_id == DEFAULT_ADAPTER_ID
            else agy_model
            if ad_id == "agy-cli"
            else deepseek_model
            if ad_id == "crewloom-deepseek"
            else ""
        )
        adapter_probes[ad_id] = probe_adapter(ad_id, model_override=override)

    dataset_cache: dict[str, tuple[list[PublicTask], dict[str, Any]] | str] = {}
    for ds_key in datasets:
        try:
            dataset_cache[ds_key] = load_dataset_slice(
                ds_key, cache_dir=cache_dir, limit=limit, allow_download=allow_download
            )
        except BenchmarkBlockedError as exc:
            dataset_cache[ds_key] = str(exc)

    runs: list[dict[str, Any]] = []
    for ds_key in datasets:
        loaded = dataset_cache[ds_key]
        for ad_id in adapters:
            info = adapter_probes[ad_id]
            if isinstance(loaded, str):
                runs.append(
                    _blocked_report(
                        mode="offline" if ad_id == "crewloom-offline" else "live",
                        reason=loaded,
                        codex_info=info,
                        dataset_meta=None,
                        dataset_key=ds_key,
                    )
                )
                continue
            tasks, ds_meta = loaded
            if not info.available or not info.logged_in:
                runs.append(
                    _blocked_report(
                        mode="live",
                        reason=info.blocked_reason or f"{ad_id} 不可用或未登录。",
                        codex_info=info,
                        dataset_meta=ds_meta,
                        dataset_key=ds_key,
                    )
                )
                continue

            override = (
                model
                if ad_id == DEFAULT_ADAPTER_ID
                else agy_model
                if ad_id == "agy-cli"
                else deepseek_model
                if ad_id == "crewloom-deepseek"
                else ""
            )
            # DeepSeek Harness starts a full Electron host per invocation and its
            # headless profile can return an empty response under concurrent
            # process startup. Keep this adapter deterministic and single-flight.
            effective_workers = 1 if ad_id in ("crewloom-offline", "crewloom-deepseek") else max(1, workers)
            results = _execute_tasks(
                tasks,
                provider=info.provider,
                model=override.strip(),
                adapter_id=ad_id,
                timeout_s=info.timeout_seconds,
                workers=effective_workers,
            )
            scored = [_score_task(r) for r in results]
            raw_path = _write_raw_jsonl(out_dir, f"{ds_key}-{ad_id}-raw.jsonl", scored)
            if scored and all(bool(r["error"]) for r in scored):
                runs.append(
                    _blocked_report(
                        mode="live",
                        reason=f"所有真实 {ad_id} 调用均失败：{scored[0]['error']}",
                        codex_info=info,
                        dataset_meta=ds_meta,
                        dataset_key=ds_key,
                        raw_results_path=raw_path,
                    )
                )
                continue

            agg = _aggregate_results(scored, citation_supported=bool(ds_meta.get("citation_supported", True)))
            runs.append(
                {
                    "schema_version": "1.1",
                    "status": "completed",
                    "blocked_reason": "",
                    "mode": "offline" if ad_id == "crewloom-offline" else "live",
                    "simulated": False,
                    "runtime_version": VERSION,
                    "git_commit": _git_commit(),
                    "platform": platform.platform(),
                    "python_version": platform.python_version(),
                    "protocol": uniform_protocol_spec(),
                    "adapter": _adapter_dict_from_info(info),
                    "dataset": ds_meta,
                    **agg,
                    "raw_results_path": raw_path,
                    "notes": [
                        f"{ad_id} 在 {ds_meta['name']} {ds_meta['version']} {ds_meta['split']} 固定切片（{ds_meta['task_count']}/{ds_meta['full_split_count']} 题，非完整数据集）上的实测结果。",
                    ],
                }
            )

    dataset_summaries = []
    for ds_key in datasets:
        loaded = dataset_cache[ds_key]
        if isinstance(loaded, str):
            spec = DATASET_SPECS[ds_key]
            dataset_summaries.append(
                {
                    "dataset_key": ds_key,
                    "name": spec.name,
                    "version": spec.version,
                    "split": spec.split,
                    "language": spec.language,
                    "license": spec.license,
                    "source_url": spec.source_url,
                    "archive_sha256": spec.archive_sha256,
                    "is_complete_dataset": False,
                    "status": "blocked",
                    "blocked_reason": loaded,
                }
            )
        else:
            dataset_summaries.append({**loaded[1], "status": "verified"})

    return {
        "schema_version": "1.1",
        "kind": "multi_dataset_matrix",
        "status": "completed" if any(r["status"] == "completed" for r in runs) else "blocked",
        "default_runtime_adapter": DEFAULT_ADAPTER_ID,
        "runtime_version": VERSION,
        "git_commit": _git_commit(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "protocol": uniform_protocol_spec(),
        "datasets": dataset_summaries,
        "adapters": [
            {
                **_adapter_dict_from_info(adapter_probes[ad_id]),
                "available": adapter_probes[ad_id].available,
                "blocked_reason": adapter_probes[ad_id].blocked_reason,
            }
            for ad_id in adapters
        ],
        "runs": runs,
    }


def _fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2%}"


def render_public_markdown(report: dict[str, Any]) -> str:
    ds = report["dataset"]
    ad = report["adapter"]
    lines = [
        "# Crewloom 公开数据集基准测试报告",
        "",
        f"- 运行状态：`{report['status']}`（模式 `{report['mode']}`，模拟：`{'是' if report['simulated'] else '否'}`）",
        f"- Runtime 版本：`{report['runtime_version']}`（commit `{report['git_commit']}`）",
        f"- 运行环境：`Python {report['python_version']}` / `{report['platform']}`",
        f"- 适配器与模型：`adapter={ad.get('adapter_id', '')}`、`track={ad.get('track', '')}`、`provider={ad['provider']}`、`model={ad['model']}`、`cli_version={ad.get('cli_version', ad.get('codex_version', 'n/a'))}`",
        f"- CLI 参数：`{' '.join(ad['cli_args']) if ad['cli_args'] else 'n/a'}`",
        "",
        "## 数据集来源与校验",
        "",
        "| 字段 | 值 |",
        "| --- | --- |",
        f"| 数据集 | `{ds.get('name', '')}` `{ds.get('version', '')}` (`{ds.get('split', '')}`, `{ds.get('language', '')}`) |",
        f"| 许可证 | `{ds.get('license', '')}` |",
        f"| 来源 URL | {ds.get('source_url', '')} |",
        f"| 归档/文件 SHA-256 | `{ds.get('archive_sha256', '')}` |",
        f"| 明细 JSON SHA-256 | `{ds.get('member_sha256', '') or 'n/a'}` |",
        f"| 是否完整数据集 | `{'是' if ds.get('is_complete_dataset') else '否（固定小切片）'}`（`{ds.get('task_count', 0)}/{ds.get('full_split_count', ds.get('task_count', 0))}` 题） |",
        f"| 切片 Hash | `{str(ds.get('slice_hash', ''))[:16]}...` |",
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
            "| 指标 | 数值 | 评估口径 |",
            "| --- | ---: | --- |",
            f"| 任务数 / 失败数 | {m['task_count']} / {m['error_count']} | exact_auto |",
            f"| task_success_rate | {m['task_success_rate']:.2%} | exact_auto |",
            f"| answer_correctness | {m['answer_correctness']:.2%} | rule_based_auto |",
            f"| raw_token_f1 | {m['raw_token_f1']:.4f} | exact_auto (EN词/CJK字) |",
            f"| citation_precision | {_fmt_pct(m['citation_precision'])} | exact_auto |",
            f"| citation_recall | {_fmt_pct(m['citation_recall'])} | exact_auto |",
            f"| citation_f1 | {_fmt_pct(m['citation_f1'])} | exact_auto |",
            f"| groundedness | {m['groundedness']:.2%} | rule_based_auto |",
            f"| abstention_quality | {_fmt_pct(m['abstention_quality'])} | {(report.get('metric_provenance') or {}).get('abstention_quality', 'rule_based_auto')} |",
            f"| 延迟 p50 / p95 / mean (ms) | {lat['p50']:.1f} / {lat['p95']:.1f} / {lat['mean']:.1f} | exact_auto |",
            f"| 总耗时 (ms) | {lat['total_ms']:.1f} | exact_auto |",
            f"| Token Usage 可得性 | {'可得' if usage['available'] else '不可得'}（{usage.get('tasks_with_usage', 0)}/{m['task_count']} 题） | runtime_reported |",
            f"| Input / Cached / Output / Reasoning Tokens | {usage.get('input_tokens', 0)} / {usage.get('cached_input_tokens', 0)} / {usage.get('output_tokens', 0)} / {usage.get('reasoning_output_tokens', 0)} | runtime_reported |",
            "| human_semantic_equivalence | n/a | manual_unavailable |",
            "",
            "## 说明与边界",
            "",
        ]
    )
    for note in report.get("notes", []):
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def render_matrix_markdown(matrix: dict[str, Any]) -> str:
    proto = matrix["protocol"]
    lines = [
        "# Crewloom 多数据集 × 多适配器 Agent Runtime 基准对照报告",
        "",
        f"- Runtime 版本：`{matrix['runtime_version']}`（commit `{matrix['git_commit']}`）",
        f"- Crewloom 默认 Runtime 模型：`{matrix['default_runtime_adapter']}`（固定 GPT / Codex CLI）",
        f"- 统一评测协议：超时 `{proto['timeout_seconds']}s`、提示词 `{proto['prompt_template']}`（SHA-256 `{proto['prompt_template_sha256'][:12]}...`）、上下文 `{proto['context_builder']}`、输出 `{proto['output_format']}`",
        "",
        "## 数据集清单与校验状态",
        "",
        "| 数据集 | 版本/Split | 语言 | 许可证 | 切片 / 全量 | 是否完整 | 文件 SHA-256 | 切片 Hash | 状态 |",
        "| --- | --- | --- | --- | ---: | --- | --- | --- | --- |",
    ]
    for ds in matrix["datasets"]:
        lines.append(
            f"| `{ds['name']}` | `{ds['version']}` / `{ds['split']}` | `{ds['language']}` | `{ds['license']}` "
            f"| {ds.get('task_count', 0)} / {ds.get('full_split_count', 0)} "
            f"| {'是' if ds.get('is_complete_dataset') else '否（固定切片）'} "
            f"| `{str(ds.get('archive_sha256', ''))[:16]}...` | `{str(ds.get('slice_hash', ''))[:16]}...` | `{ds.get('status', '')}` |"
        )

    lines.extend(
        [
            "",
            "## 适配器环境探测",
            "",
            "| 适配器 | 分层 Track | Provider / Model | CLI 版本 | 可运行 | 阻塞原因 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for ad in matrix["adapters"]:
        runnable = "是" if (ad["available"] and ad["logged_in"]) else "否 (blocked)"
        lines.append(
            f"| `{ad['adapter_id']}` | `{ad['track']}` | `{ad['provider']}` / `{ad['model']}` "
            f"| `{ad['cli_version']}` | {runnable} | {ad.get('blocked_reason') or '无'} |"
        )

    lines.extend(
        [
            "",
            "## 实测矩阵结果",
            "",
            "| 数据集 | 适配器 | 状态 | 成功率 | answer_correctness | raw_token_f1 | cit_P / cit_R | groundedness | abstention | p50 / p95 (ms) | Tokens (in/out) | 说明/阻塞 |",
            "| --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | --- | --- |",
        ]
    )
    for r in matrix["runs"]:
        ds_name = r["dataset"].get("dataset_key", r["dataset"].get("name", ""))
        ad_id = r["adapter"].get("adapter_id", r["adapter"].get("provider", ""))
        if r["status"] == "blocked":
            lines.append(
                f"| `{ds_name}` | `{ad_id}` | `blocked` | `null` | `null` | `null` | `null` | `null` | `null` | `null` | `n/a` | {r['blocked_reason'][:90]} |"
            )
            continue
        m = r["metrics"]
        lat = r["latency_ms"]
        u = r["usage"]
        tok_str = f"{u['input_tokens']} / {u['output_tokens']}" if u.get("available") else "不可得"
        cit_str = f"{_fmt_pct(m['citation_precision'])} / {_fmt_pct(m['citation_recall'])}"
        lines.append(
            f"| `{ds_name}` | `{ad_id}` | `completed` | {m['task_success_rate']:.2%} | {m['answer_correctness']:.2%} "
            f"| {m['raw_token_f1']:.4f} | {cit_str} | {m['groundedness']:.2%} | {_fmt_pct(m['abstention_quality'])} "
            f"| {lat['p50']:.1f} / {lat['p95']:.1f} | {tok_str} | raw已落盘 |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Crewloom reproducible multi-dataset Agent Runtime benchmark runner (default: GPT via Codex CLI)"
    )
    parser.add_argument("--mode", choices=("smoke", "live", "offline-qasper", "offline", "matrix"), default="smoke")
    parser.add_argument(
        "--dataset",
        choices=("qasper", "squad_v2", "cmrc2018", "boolq", "drcd", "all"),
        default="qasper",
    )
    parser.add_argument(
        "--datasets",
        default="",
        help="Optional comma-separated dataset keys for matrix mode (overrides --dataset)",
    )
    parser.add_argument("--adapter", default="", help="Adapter ID for live mode (default: crewloom-codex-gpt)")
    parser.add_argument(
        "--adapters",
        default=",".join(ADAPTER_IDS),
        help="Comma-separated adapter IDs for matrix mode",
    )
    parser.add_argument("--model", default="", help="Explicit Codex GPT model override (optional)")
    parser.add_argument("--agy-model", default="", help="Optional model override for agy-cli comparison adapter")
    parser.add_argument(
        "--deepseek-model",
        default="",
        help="Optional DeepSeek Harness model override; otherwise use the first locally configured DeepSeek model",
    )
    parser.add_argument("--limit", "--slice-size", dest="limit", type=int, default=None, help="Limit number of tasks per pinned slice (default: all 50 pinned tasks)")
    parser.add_argument("--workers", type=int, default=1, help="Parallel sandbox workers per dataset/adapter run (default: 1)")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--no-download", action="store_true", help="Do not attempt network download if cache missing")
    parser.add_argument("--format", choices=("json", "markdown", "both"), default="both")
    parser.add_argument("--allow-blocked", action="store_true", help="Exit 0 even if status is blocked")
    opts = parser.parse_args()

    if opts.mode == "matrix":
        if opts.datasets.strip():
            ds_list = tuple(item.strip() for item in opts.datasets.split(",") if item.strip())
            stem_ds = "-".join(ds_list)
        else:
            ds_list = tuple(DATASET_SPECS.keys()) if opts.dataset == "all" else (opts.dataset,)
            stem_ds = opts.dataset
        ad_list = tuple(item.strip() for item in opts.adapters.split(",") if item.strip())
        report = run_benchmark_matrix(
            datasets=ds_list,
            adapters=ad_list,
            model=opts.model,
            agy_model=opts.agy_model,
            deepseek_model=opts.deepseek_model,
            limit=opts.limit,
            workers=max(1, opts.workers),
            cache_dir=opts.cache_dir,
            out_dir=opts.out_dir,
            allow_download=not opts.no_download,
        )
        md = render_matrix_markdown(report)
        stem = f"public-benchmark-matrix-{stem_ds}"
    else:
        if opts.dataset == "all":
            parser.error("--dataset all is only valid with --mode matrix")
        report = run_public_benchmark(
            mode=opts.mode,
            dataset=opts.dataset,
            adapter=opts.adapter,
            model=opts.model,
            limit=opts.limit,
            workers=max(1, opts.workers),
            cache_dir=opts.cache_dir,
            out_dir=opts.out_dir,
            allow_download=not opts.no_download,
        )
        md = render_public_markdown(report)
        stem = f"public-benchmark-{opts.mode}" if opts.dataset == "qasper" and not opts.adapter else f"public-benchmark-{opts.mode}-{opts.dataset}"

    js = json.dumps(report, ensure_ascii=False, indent=2)

    if opts.out_dir:
        opts.out_dir.mkdir(parents=True, exist_ok=True)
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
