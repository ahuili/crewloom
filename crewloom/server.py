import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from . import VERSION
from .base import Problem, require
from .desktop import Desktop
from .transport import HTTP

WEB = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "web"
TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".png": "image/png",
    ".woff2": "font/woff2",
}


class LocalHandler(HTTP):
    def do_GET(self):
        if self.headers.get("Host") != self.server.authority:
            return self.reply({}, 403)
        if self.path == "/health":
            return self.reply(
                {
                    "app": "Crewloom",
                    "version": VERSION,
                    "codex": "codex" in self.server.app.tools,
                    "instance": os.environ.get("CREWLOOM_INSTANCE", ""),
                }
            )
        name = "index.html" if self.path == "/" else self.path.removeprefix("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]+[.](html|js|css|png|woff2)", name) or not (WEB / name).is_file():
            return self.reply({}, 404)
        path = WEB / name
        data = path.read_bytes()
        if name == "index.html":
            data = data.replace(b"__CREWLOOM_TOKEN__", self.server.app.csrf.encode())
        self.send_bytes(data, TYPES[path.suffix])

    def handle_request(self):
        app = self.server.app
        require(
            self.path == "/api"
            and self.headers.get("Host") == self.server.authority
            and self.headers.get("Origin") == "http://" + self.server.authority
            and secrets.compare_digest(self.headers.get("X-Crewloom", ""), app.csrf),
            "本机服务已重新启动，请刷新窗口。",
        )
        op, data = self.read()
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        key = "crewloom_" + str(self.server.server_port)
        cookie = jar[key].value if key in jar else ""
        headers = {}
        if op in ("login", "register"):
            new, result = app.auth(op, data)
            if cookie:
                try:
                    app.request("logout", {}, cookie)
                except Problem:
                    pass
            headers["Set-Cookie"] = f"{key}={new}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
        else:
            if op == "logout":
                headers["Set-Cookie"] = f"{key}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
            if op not in ("boot", "logout"):
                expected = self.headers.get("X-Crewloom-Scope")
                if expected:
                    require(expected == app.session(cookie).scope, "账号已经切换，请刷新。", 401)
            result = app.request(op, data, cookie)
        self.reply(result, headers=headers)


class Server(ThreadingHTTPServer):
    request_queue_size = 64

    def __init__(self, port):
        super().__init__(("127.0.0.1", port), LocalHandler)
        self.authority = "127.0.0.1:" + str(self.server_port)


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["--receive"]:
        from .incoming import vendor_worker

        vendor_worker()
        return
    args = argparse.ArgumentParser(description="Crewloom desktop service")
    args.add_argument("--port", type=int, default=47861)
    args.add_argument("--team-port", type=int, default=47862)
    args.add_argument("--data", type=Path, default=Path.home() / "Library/Application Support/Crewloom")
    args.add_argument("--serve", action="store_true")
    args.add_argument("--parent", type=int)
    args.add_argument("--bind-bailian", type=Path)
    opts = args.parse_args()
    address = "http://127.0.0.1:" + str(opts.port) + "/"
    try:
        server = Server(opts.port)
    except OSError:
        if opts.parent:
            sys.exit("本机端口已被占用。")
        try:
            with urlopen(address + "health", timeout=2) as res:
                info = json.load(res)
                if info.get("app") != "Crewloom" or info.get("version") != VERSION:
                    raise ValueError()
        except (OSError, ValueError):
            sys.exit("该端口已被其他服务占用，请检查是否开着旧版 Crewloom。")
        if not opts.serve:
            subprocess.run(["/usr/bin/open", address], check=False)
        return
    app = Desktop(opts.data, opts.team_port)
    if opts.bind_bailian:
        from .qwen import from_file

        from_file(opts.bind_bailian)
        app.store.set_pref("speech_config", str(opts.bind_bailian.resolve()))
    server.app = app
    print("Crewloom " + VERSION + " · http://" + server.authority + "/", flush=True)
    if not opts.serve:
        subprocess.run(["/usr/bin/open", "http://" + server.authority + "/"], check=False)

    def shutdown(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    if opts.parent:

        def monitor():
            while not app.automation.closed.wait(2):
                if os.getppid() != opts.parent:
                    shutdown()
                    break

        threading.Thread(target=monitor, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()
