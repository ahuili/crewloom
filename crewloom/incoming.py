"""One opt-in vendor listener per channel. Only quoted group text crosses the bridge."""

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .base import Problem, digest, dump, require

PROVIDERS = {"feishu": "飞书", "wecom": "企业微信"}


def feishu_text(event, chat):
    data = event.event
    msg = data.message
    if (
        data.sender.sender_type != "user"
        or msg.chat_type != "group"
        or msg.chat_id != chat
        or msg.message_type != "text"
    ):
        return
    text = json.loads(msg.content)["text"]
    for item in msg.mentions or []:
        if item.key and item.name:
            text = text.replace(item.key, "@" + item.name)
    return msg.message_id, text


def wecom_text(frame, chat):
    data = frame.get("body", {})
    if data.get("chattype") != "group" or data.get("chatid") != chat or data.get("msgtype") != "text":
        return
    return data.get("msgid"), data.get("text", {}).get("content")


def vendor_worker():
    """Isolate the SDK event loop and its diagnostics. Auth travels over an inherited pipe."""

    def emit(**fields):
        print(dump(fields), file=sys.__stdout__, flush=True)

    def watch_parent():
        sys.stdin.read()
        os._exit(0)

    def receive(event):
        try:
            parser = feishu_text if kind == "feishu" else wecom_text
            item = parser(event, config["chat"])
            if item and all(isinstance(v, str) and v.strip() for v in item):
                emit(external=digest(item[0]), text=item[1].strip()[:32000])
        except (ValueError, KeyError, TypeError, AttributeError):
            emit(status="收到无法识别的消息")

    import certifi

    os.environ["SSL_CERT_FILE"] = os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
    config = json.loads(sys.stdin.readline())
    kind = config["kind"]
    logging.disable(logging.CRITICAL)
    threading.Thread(target=watch_parent, daemon=True).start()
    with contextlib.redirect_stdout(sys.stderr):
        if kind == "feishu":
            import lark_oapi as lark

            handler = (
                lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(receive).build()
            )
            client = lark.ws.Client(
                config["appId"], config["secret"], event_handler=handler, log_level=lark.LogLevel.ERROR
            )
            client.on_reconnecting = lambda: emit(status="正在重连")
            client.on_reconnected = lambda: emit(status="已连接")
            emit(status="已启动 · 等待群事件")
            client.start()
        elif kind == "wecom":
            from aibot import WSClient, WSClientOptions

            client = WSClient(WSClientOptions(bot_id=config["appId"], secret=config["secret"]))
            client.on("authenticated", lambda: emit(status="已连接"))
            client.on("message.text", receive)
            client.on("reconnecting", lambda *_: emit(status="正在重连"))
            client.on("error", lambda *_: emit(status="连接失败，请核对网络与机器人权限"))
            client.on("disconnected", lambda *_: emit(status="连接已断开"))
            client.run()


def command():
    cmd = [sys.executable]
    if not getattr(sys, "frozen", False):
        cmd.append(str(Path(__file__).resolve().parents[1] / "run.py"))
    return cmd + ["--receive"]


class Listener:
    def __init__(self, session, channel):
        self.session = session
        self.channel = channel
        self.stopped = threading.Event()
        self.worker = None
        self.status = "正在连接"
        self.retry = 0

    def stop(self):
        self.stopped.set()
        if self.worker and self.worker.poll() is None:
            with contextlib.suppress(OSError):
                self.worker.terminate()

    def run(self):
        s, channel = self.session, self.channel
        try:
            config = {
                "chat": channel["chat"],
                "appId": channel["appId"],
                "kind": channel["kind"],
                "secret": s.local.secret(channel["id"]),
            }
            require(config["secret"], "请检查渠道凭据。")
            if self.stopped.is_set():
                return
            with subprocess.Popen(
                command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf8",
                start_new_session=True,
            ) as proc:
                self.worker = proc
                if self.stopped.is_set():
                    self.stop()
                    return
                proc.stdin.write(dump(config) + "\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    if self.stopped.is_set():
                        break
                    event = json.loads(line)
                    if event.get("status"):
                        self.status = event["status"]
                    elif event.get("external") and event.get("text"):
                        self.enqueue(event)
                        self.flush()
        except (Problem, OSError, ValueError):
            pass
        finally:
            self.status = "连接中断，请核对机器人配置 · 稍后重试"
            self.retry = time.monotonic() + 90
            self.worker = None

    def enqueue(self, event):
        key = self.channel["id"]
        # A reconnect can deliver the same platform event again, including after an HTTP timeout.
        rid = digest(key + event["external"])
        if not self.stopped.is_set():
            self.session.local.put("incoming", {"id": rid, "room": key, "body": event["text"]})

    def flush(self):
        s, channel = self.session, self.channel
        key = channel["id"]
        for item in reversed(s.local.items("incoming", key)):
            if self.stopped.is_set():
                return
            try:
                s.app.store.session(s.key)
                current = s.local.get("channel", key)
                require(current and current["enabled"])
                origin = PROVIDERS[current["kind"]] + " · " + current["name"]
                s.hub(
                    "post",
                    {
                        "room": current["room"],
                        "topic": current["topic"],
                        "kind": "import",
                        "importSeat": current["seat"],
                        "from": origin,
                        "body": item["body"],
                        "request": item["id"],
                    },
                )
                s.local.remove("incoming", item["id"])
                self.status = "已接收 · " + time.strftime("%H:%M")
            except Problem as exc:
                if exc.code in (401, 403, 404):
                    self.stop()
                self.status = "有消息等待重试"
                break


class Incoming:
    def __init__(self):
        self.items = {}
        self.lock = threading.Lock()
        self.closed = False

    def status(self, scope, key):
        with self.lock:
            item = self.items.get((scope, key))
            return item.status if item else "等待连接"

    def stop(self, scope=None, key=None):
        with self.lock:
            if scope is None:
                self.closed = True
            for k in list(self.items):
                if (scope is None or k[0] == scope) and (key is None or k[1] == key):
                    self.items.pop(k).stop()

    def inspect(self, session, state):
        rooms = {r["id"]: r for r in state["rooms"]}
        channels = {
            c["id"]: c
            for c in session.local.items("channel")
            if c.get("enabled")
            and c.get("direction") == "receive"
            and c["room"] in rooms
            and c["seat"] == rooms[c["room"]]["joined"]
            and c["topic"] in rooms[c["room"]]["topics"]
        }
        with self.lock:
            if self.closed:
                return
            for scope, key in list(self.items):
                if scope == session.scope and key not in channels:
                    self.items.pop((scope, key)).stop()
            for key, channel in channels.items():
                marker = (session.scope, key)
                item = self.items.get(marker)
                if not item or item.stopped.is_set() or (item.retry and time.monotonic() >= item.retry):
                    item = Listener(session, channel)
                    self.items[marker] = item
                    threading.Thread(target=item.run, daemon=True).start()
                if session.local.items("incoming", key, 1):
                    session.app.automation.schedule(
                        session, "incoming-" + key, lambda s, worker=item: worker.flush()
                    )
