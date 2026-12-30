"""Qwen3 ASR Realtime, using a user-selected Bailian workspace and 16 kHz mono PCM."""

import base64
import io
import json
import queue
import re
import ssl
import threading
import time
import wave
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlparse

from .base import Problem, dump, require, uid

MODEL = "qwen3-asr-flash-realtime"


def endpoint(host):
    host = host.strip().lower()
    require(
        re.fullmatch(r"[a-z0-9-]+\.(cn-beijing|ap-southeast-1)\.maas\.aliyuncs\.com", host)
        or host in ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"),
        "请填写对应的百炼工作空间域名。",
        400,
    )
    return f"wss://{host}/api-ws/v1/realtime?model={MODEL}"


def from_file(path):
    # Parse two named values without evaluating other entries or sourcing shell code.
    try:
        lines = Path(path).expanduser().read_text().splitlines()
    except OSError:
        raise Problem("无法读取本机百炼配置。", 409)
    values = {}
    for line in lines:
        key, _, value = line.removeprefix("export ").partition("=")
        if key.strip() in ("BAILIAN_BASE_URL", "BAILIAN_API_KEY", "DASHSCOPE_API_KEY"):
            values[key.strip()] = value.strip().strip(chr(34) + chr(39))
    host = urlparse(values.get("BAILIAN_BASE_URL", "")).hostname or "dashscope.aliyuncs.com"
    endpoint(host)
    secret = values.get("BAILIAN_API_KEY") or values.get("DASHSCOPE_API_KEY", "")
    require(re.fullmatch("sk-[A-Za-z0-9_-]{20,}", secret), "百炼配置中找不到有效的 Key。", 409)
    return host, secret


class LiveASR:
    def __init__(self, host, secret):
        try:
            import certifi
            import websocket
        except ImportError:
            raise Problem("请在桌面应用里使用千问实时转写。", 409)
        self.lock = threading.Lock()
        self.transport_errors = (OSError, websocket.WebSocketException)
        self.done = threading.Event()
        self.errors = False
        self.partial = ""
        self.last = time.monotonic()
        self.started = self.last
        self.first_text = None
        self.finals = queue.Queue()
        self.index = 0
        self.socket = None
        try:
            self.socket = websocket.create_connection(
                endpoint(host),
                timeout=12,
                redirect_limit=0,
                header={"Authorization": "Bearer " + secret},
                sslopt={"ca_certs": certifi.where(), "cert_reqs": ssl.CERT_REQUIRED},
            )
            self.send(
                "session.update",
                session={
                    "input_audio_format": "pcm",
                    "sample_rate": 16000,
                    "input_audio_transcription": {"language": "zh"},
                    "turn_detection": None,
                },
            )
            for _ in range(8):
                event = json.loads(self.socket.recv())
                if event.get("type") == "session.updated":
                    break
                if event.get("type") == "error":
                    raise Problem("千问实时听写初始化失败，请检查接入地域和模型权限。", 502)
            else:
                raise Problem("没有收到千问会话确认。", 502)
            self.socket.settimeout(45)
            threading.Thread(target=self.listen, daemon=True).start()
        except Exception as exc:
            self.close()
            status = getattr(exc, "status_code", None)
            if isinstance(exc, Problem):
                raise
            hint = "，请检查百炼 Key 或模型权限" if status in (403, 401) else "，请检查连接和工作空间"
            raise Problem(
                "连接千问实时听写失败" + (f"（HTTP {status}）" if status else "") + hint + "。", 502
            ) from None

    def send(self, kind, **data):
        try:
            self.socket.send(dump({"event_id": "event_" + uid(), "type": kind, **data}))
        except self.transport_errors:
            raise Problem("千问听写连接中断，正在切回本机。", 502) from None

    def listen(self):
        try:
            while not self.done.is_set():
                event = json.loads(self.socket.recv())
                kind = event.get("type", "")
                if kind.endswith("transcription.text"):
                    self.partial = (event.get("text") or "") + (event.get("stash") or "")
                    if self.partial and not self.first_text:
                        self.first_text = time.monotonic()
                elif kind.endswith("transcription.completed"):
                    self.finals.put(event.get("transcript", ""))
                elif kind == "session.finished":
                    return
                elif kind == "error" or kind.endswith("transcription.failed"):
                    break
        except (*self.transport_errors, ValueError, TypeError, AttributeError):
            self.partial = ""
        if not self.done.is_set():
            self.errors = True
            self.finals.put(None)

    def push(self, pcm, index, commit=False):
        with self.lock:
            require(index == self.index and not self.errors, "音频顺序已改变，正在切回本机。", 409)
            self.last = time.monotonic()
            self.index += 1
            if pcm:
                self.send("input_audio_buffer.append", audio=base64.b64encode(pcm).decode())
            if not commit:
                return self.partial
            self.send("input_audio_buffer.commit")
            try:
                result = self.finals.get(timeout=10)
            except queue.Empty:
                result = None
            require(result is not None, "千问未返回本段，请使用本机转写。", 502)
            self.partial = ""
            return result.strip()

    def close(self):
        self.done.set()
        if self.socket:
            with suppress(Problem):
                self.send("session.finish")
            with suppress(*self.transport_errors):
                self.socket.close(timeout=1)


class LiveStreams:
    def __init__(self):
        self.items = {}
        self.lock = threading.Lock()

    def start(self, key, identity):
        self.stop(key)
        stream = LiveASR(*identity)
        with self.lock:
            previous = self.items.get(key)
            self.items[key] = stream
        if previous:
            previous.close()

    def stop(self, key):
        with self.lock:
            item = self.items.pop(key, None)
        if item:
            item.close()

    def sweep(self, all_items=False):
        with self.lock:
            stale = [
                key
                for key, item in self.items.items()
                if all_items or item.errors or time.monotonic() - item.last > 60
            ]
        for key in stale:
            self.stop(key)


def replay(identity, wav):
    """Re-recognize a single saved segment, independent of an active recorder."""
    stream = LiveASR(*identity)
    try:
        with wave.open(io.BytesIO(wav), "rb") as track:
            index = 0
            while pcm := track.readframes(8000):
                stream.push(pcm, index)
                index += 1
        return stream.push(b"", index, commit=True)
    finally:
        stream.close()
