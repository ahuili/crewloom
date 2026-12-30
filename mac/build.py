"""Build a private, ad-hoc signed macOS app. No account or workspace state is included."""

import argparse
import hashlib
import importlib.metadata
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work"
MODELS = WORK / "models"
LICENSES = WORK / "licenses"
APP = WORK / "native/Crewloom.app"
RES = APP / "Contents/Resources"
DIST = ROOT / "output"
ASR = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2"
SPEAKER = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"


def run(*args):
    subprocess.run([str(a) for a in args], check=True, cwd=ROOT)


def fetch(link, path, checksum=""):
    if not path.exists():
        run("curl", "-fLsS", "--retry", "4", "--retry-all-errors", "-C", "-", "-o", path, link)
    if checksum:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                raise RuntimeError("文件校验失败 " + str(path))


def models():
    MODELS.mkdir(exist_ok=True)
    fetch(ASR, WORK / "sense.tar.bz2", "7305f7905bfcf77fa0b39388a313f3da35c68d971661a65475b56fb2162c8e63")
    if not (MODELS / "model.int8.onnx").exists() or not (MODELS / "tokens.txt").exists():
        with tarfile.open(WORK / "sense.tar.bz2") as archive:
            for item in archive:
                base = Path(item.name).name
                if item.isfile() and base in ("model.int8.onnx", "tokens.txt"):
                    with archive.extractfile(item) as reader, (MODELS / base).open("wb") as writer:
                        shutil.copyfileobj(reader, writer)
    fetch(SPEAKER, MODELS / "speaker.onnx", "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25")


def licenses():
    LICENSES.mkdir(exist_ok=True)
    fetch(
        "https://raw.githubusercontent.com/QwenAudio/SenseVoice/995f3f014d60436dd3f0272b1cad4daa6a46d35c/MODEL_LICENSE.md",
        LICENSES / "SenseVoiceSmall.md",
    )
    fetch("https://raw.githubusercontent.com/modelscope/3D-Speaker/main/LICENSE", LICENSES / "3D-Speaker.txt")
    fetch("https://raw.githubusercontent.com/microsoft/onnxruntime/main/LICENSE", LICENSES / "ONNXRuntime.txt")
    for dist in importlib.metadata.distributions():
        pkg = dist.name
        for file in dist.files or ():
            if ".dist-info/" in str(file) and "license" in str(file).lower():
                target = LICENSES / pkg / str(file).split(".dist-info/", 1)[1].removeprefix("licenses/")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dist.locate_file(file), target)
    python_license = Path(os.__file__).parent / "LICENSE.txt"
    if python_license.exists():
        shutil.copyfile(python_license, LICENSES / "Python.txt")
    (LICENSES / "Models.txt").write_text(
        "SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group.\nhttps://huggingface.co/FunAudioLLM/SenseVoiceSmall\nhttps://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md\n3D-Speaker CAM++ by Alibaba Group.\nConverted models from k2-fsa / sherpa-onnx\n"
        + ASR
        + "\n"
        + SPEAKER
        + "\n"
    )


def assemble(args):
    WORK.mkdir(exist_ok=True)
    os.environ["TMPDIR"] = str(WORK)
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(WORK / "pyinstaller")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    DIST.mkdir(exist_ok=True)
    models()
    licenses()
    if APP.exists():
        shutil.rmtree(APP)
    (APP / "Contents/MacOS").mkdir(parents=True)
    RES.mkdir()
    shutil.copyfile(ROOT / "mac/Info.plist", APP / "Contents/Info.plist")
    run(
        "swift",
        "-module-cache-path",
        WORK / "SwiftCache",
        "mac/Icon.swift",
        WORK / "Crewloom.iconset",
        "web/icon.png",
    )
    run("iconutil", "-c", "icns", WORK / "Crewloom.iconset", "-o", RES / "Crewloom.icns")
    run(
        "swiftc",
        "-parse-as-library",
        "-module-cache-path",
        WORK / "SwiftCache",
        "-O",
        "-target",
        "arm64-apple-macos14.0",
        "mac/main.swift",
        "mac/Microphone.swift",
        "-o",
        APP / "Contents/MacOS/Crewloom",
    )
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--name",
        "crewloom-server",
        "--distpath",
        WORK / "dist",
        "--workpath",
        WORK / "build",
        "--specpath",
        WORK,
        "--add-data",
        str(ROOT / "web") + ":web",
        "--add-data",
        str(ROOT / "crewloom/schema.sql") + ":crewloom",
        "--add-data",
        str(MODELS) + ":models",
        "--collect-all",
        "sherpa_onnx",
        "--hidden-import",
        "psycopg_binary.pq",
        "--hidden-import",
        "psycopg_binary._psycopg",
        "--collect-binaries",
        "psycopg_binary",
        "--log-level",
        "WARN",
        ROOT / "run.py",
    )
    shutil.copytree(WORK / "dist/crewloom-server", RES / "server", symlinks=True)
    shutil.copytree(LICENSES, RES / "Licenses")
    run("codesign", "--force", "--deep", "--sign", "-", "--identifier", "app.crewloom.desktop", APP)
    run("codesign", "--verify", "--deep", "--strict", APP)
    target = DIST / "Crewloom.app"
    if target.exists():
        shutil.rmtree(target)
    APP.rename(target)
    if args.zip:
        run("ditto", "-c", "-k", "--keepParent", "--norsrc", target, DIST / "Crewloom-Mac-arm64.zip")
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", action="store_true")
    assemble(parser.parse_args())
