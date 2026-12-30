"""Invite-pinned team transport. The LAN listener only serves authenticated collaboration RPCs."""

import base64
import contextlib
import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .base import Problem, digest, dump, require, val

MAX_BODY = 4 * 1024 * 1024
LAN_PORT = 47862
PREFIX = "crewloom://join/"


def addresses():
    ips = []
    try:
        text = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=3)
        ips.extend(re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", text))
    except (OSError, subprocess.SubprocessError):
        try:
            ips.extend(socket.gethostbyname_ex(socket.gethostname())[2])
        except OSError:
            pass
    return list(dict.fromkeys(x for x in ips if private_address(x) and not x.startswith("127.")))


def private_address(addr):
    try:
        ip = ipaddress.IPv4Address(addr)
        return any(
            ip in ipaddress.IPv4Network(net)
            for net in ("10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12", "100.64.0.0/10", "127.0.0.0/8")
        )
    except ValueError:
        return False


def encode_invite(peer, code):
    raw = dump({"peer": peer, "code": code}).encode()
    return PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_invite(text):
    require(text.startswith(PREFIX) and len(text) <= 1024, "请粘贴完整的 Crewloom 邀请。", 400)
    try:
        value = json.loads(base64.urlsafe_b64decode(text[len(PREFIX) :] + "==="))
        peer = value["peer"]
        code = value["code"]
        require(isinstance(code, str) and re.fullmatch("[A-Za-z0-9_-]{32}", code), "邀请码不完整。", 400)
        require(isinstance(peer, dict), "邀请地址无效。", 400)
        if peer:
            validate_peer(peer)
        return peer, code
    except (ValueError, TypeError, KeyError):
        raise Problem("邀请内容损坏，请重新粘贴。")


def validate_peer(peer):
    require(
        isinstance(peer, dict)
        and private_address(peer.get("ip", ""))
        and type(peer.get("port")) is int
        and 1024 <= peer["port"] <= 65535
        and isinstance(peer.get("pin"), str)
        and re.fullmatch("[0-9a-f]{64}", peer["pin"]),
        "邀请中的团队地址无效。",
        400,
    )


def make_identity(folder):
    folder = Path(folder)
    key, cert = folder / "team.key", folder / "team.pem"
    if not cert.exists() or not key.exists():
        subprocess.run(
            [
                "/usr/bin/openssl",
                "req",
                "-newkey",
                "rsa:3072",
                "-nodes",
                "-x509",
                "-days",
                "3650",
                "-subj",
                "/CN=Crewloom",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        key.chmod(0o600)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    pin = digest(ssl.PEM_cert_to_DER_cert(cert.read_text()))
    return ctx, pin


class Peer:
    def __init__(self, peer):
        validate_peer(peer)
        self.peer = peer

    def call(self, action, data, token=""):
        peer = self.peer
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        # The invitation pins the exact self-signed certificate. Verify it before sending credentials.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = http.client.HTTPSConnection(peer["ip"], peer["port"], timeout=20, context=ctx)
        try:
            client.connect()
            require(
                hmac.compare_digest(digest(client.sock.getpeercert(binary_form=True)), peer["pin"]),
                "团队主机身份与邀请不一致，请核对邀请。",
                403,
            )
            client.auto_open = False
            client.request(
                "POST",
                "/team",
                dump({"op": action, "data": data}).encode(),
                {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            )
            response = client.getresponse()
            raw = response.read(64 * 1024 * 1024)
            value = json.loads(raw)
            require(isinstance(value, dict), "团队服务返回内容无效。", 502)
            if response.status != 200:
                raise Problem(str(value.get("error", "团队服务暂时不可用。"))[:500], response.status)
            return value
        except (ValueError, OSError, http.client.HTTPException):
            raise Problem("未连接到团队主机，请确认双方在同一网络且主机已开启协作。", 503)
        finally:
            client.close()


class HTTP(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(40)

    def log_message(self, *args):
        pass

    def send_bytes(self, content, mime, code=200, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' blob: data:; media-src blob:; frame-src blob:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'; worker-src 'self'",
        )
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        with contextlib.suppress(ConnectionError, socket.timeout):
            self.wfile.write(content)

    def reply(self, data, code=200, headers=None):
        self.send_bytes(dump(data).encode(), "application/json; charset=utf-8", code, headers)

    def read(self):
        require(self.headers.get_content_type() == "application/json", "需要 JSON 内容。", 415)
        size = int(self.headers.get("Content-Length", "0"))
        require(0 < size <= MAX_BODY, "请求过大，请分段上传。", 413)
        raw = json.loads(self.rfile.read(size))
        require(isinstance(raw, dict) and isinstance(raw.get("data"), dict), "内容格式有误。", 400)
        return val(raw, "op", 50, True), raw["data"]

    def do_POST(self):
        try:
            self.handle_request()
        except Problem as exc:
            self.reply({"error": str(exc)}, exc.code)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            self.reply({"error": "内容格式有误，请检查输入。"}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001 - Hide implementation details at the HTTP boundary.
            traceback.print_exc(limit=4)
            self.reply({"error": "本次操作没有完成，请稍后重试。"}, 500)


class HubHandler(HTTP):
    def handle_request(self):
        require(
            self.path == "/team" and not self.headers.get("Origin") and private_address(self.client_address[0])
        )
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        op, data = self.read()
        self.reply(self.server.hub.call(op, data, token, remote=True))


class TeamHTTP(ThreadingHTTPServer):
    request_queue_size = 64

    def process_request_thread(self, request, client_address):
        request.settimeout(15)
        try:
            tls = self.context.wrap_socket(request, server_side=True)
        except OSError:
            self.shutdown_request(request)
            return
        super().process_request_thread(tls, client_address)


class Sharing:
    def __init__(self, hub, port=LAN_PORT):
        self.hub = hub
        self.port = port
        self.lock = threading.Lock()
        self.httpd = None
        self.peer = {}

    def enable(self, ip):
        require(private_address(ip), "请选择内网地址。", 400)
        with self.lock:
            if self.peer.get("ip") == ip:
                return self.peer
            try:
                ctx, pin = make_identity(self.hub.path.parent)
                httpd = TeamHTTP((ip, self.port), HubHandler)
            except (OSError, subprocess.SubprocessError):
                raise Problem("开启协作失败，请检查网络地址和端口。")
            self.stop()
            httpd.context = ctx
            httpd.hub = self.hub
            self.httpd = httpd
            self.peer = {"ip": ip, "port": httpd.server_port, "pin": pin}
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            return self.peer

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        self.peer = {}
