"""Send a reviewed quote via webhook or opt into incoming group text events."""

import base64
import hashlib
import hmac
import json
import re
import time

from .base import digest, dump, pick, require, uid, val
from .data import fetch_json

HOOKS = {
    "feishu": r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[a-zA-Z0-9_-]{10,120}",
    "wecom": r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[a-zA-Z0-9_-]{10,120}",
}


def send_hook(kind, endpoint, text, signing, fetch=fetch_json):
    require(re.fullmatch(HOOKS[kind], endpoint), "请核对渠道的官方机器人 Webhook 地址。", 400)
    require(
        len(text.encode()) <= (2000 if kind == "wecom" else 16000), "内容超过渠道长度限制，请精简后发送。", 400
    )
    if kind == "feishu":
        payload = {"msg_type": "text", "content": {"text": text}}
        if signing:
            stamp = str(int(time.time()))
            signature = hmac.new((stamp + "\n" + signing).encode(), b"", hashlib.sha256).digest()
            payload.update(timestamp=stamp, sign=base64.b64encode(signature).decode())
    else:
        payload = {"msgtype": "text", "text": {"content": text}}
    response = fetch(endpoint, payload)
    require(
        isinstance(response, dict)
        and response.get("code", response.get("StatusCode", response.get("errcode"))) == 0,
        "渠道未确认发送成功，请检查机器人设置。",
        502,
    )


def channel(session, data):
    action = pick(data, "action", ("add", "delete", "send", "receive", "pause", "resume"))
    if action == "receive":
        room = session.room(val(data, "room"))
        topic = val(data, "topic", 80, True)
        require(topic in room["topics"])
        kind = pick(data, "kind", tuple(HOOKS))
        name = val(data, "name", 60, True)
        app_id = val(data, "appId", 120, True)
        chat = val(data, "chat", 120, True)
        require(all(re.fullmatch("[A-Za-z0-9_:@.-]+", v) for v in (app_id, chat)), "请检查应用与群 ID。", 400)
        secret = val(data, "secret", 512, True)
        key = uid()
        with session.app.store.lock:
            require(
                not any(c.get("appId") == app_id and c["kind"] == kind for c in session.local.items("channel")),
                "这个机器人已接入。请先解除旧关联再切换群。",
                409,
            )
            session.local.save_secret(key, secret)
            result = session.local.put(
                "channel",
                {
                    "id": key,
                    "room": room["id"],
                    "topic": topic,
                    "seat": room["joined"],
                    "kind": kind,
                    "name": name,
                    "direction": "receive",
                    "enabled": True,
                    "appId": app_id,
                    "chat": chat,
                },
            )
        session.app.incoming.inspect(session, session.state())
        return result
    if action == "add":
        room = session.room(val(data, "room"))
        kind = pick(data, "kind", tuple(HOOKS))
        url = val(data, "url", 512, True)
        require(re.fullmatch(HOOKS[kind], url), "请填写对应渠道的官方机器人地址。", 400)
        name = val(data, "name", 60, True)
        key = uid()
        session.local.save_secret(key, dump({"url": url, "sign": val(data, "sign", 180)}))
        return session.local.put(
            "channel", {"id": key, "room": room["id"], "seat": room["joined"], "kind": kind, "name": name}
        )
    key = val(data, "id")
    target = session.local.get("channel", key)
    require(target)
    if action == "delete":
        session.app.incoming.stop(session.scope, key)
        session.local.save_secret(key, "")
        session.local.remove("channel", key)
        with session.app.store.connect(True) as db:
            db.execute("DELETE FROM items WHERE scope=? AND kind='incoming' AND room=?", (session.scope, key))
        return
    if action in ("pause", "resume"):
        require(target.get("direction") == "receive")
        require(session.room(target["room"])["joined"] == target["seat"])
        session.local.put("channel", {**target, "enabled": action == "resume"})
        session.app.incoming.inspect(session, session.state())
        return
    require(target.get("direction") != "receive")
    p = session.hub("get", {"post": val(data, "post")})
    require(not p["removed"] and target["room"] == p["room"] and not p["meta"].get("restricted"))
    require(session.room(target["room"])["joined"] == target["seat"])
    text = val(data, "text", 16000, True)
    delivery = digest(key + val(data, "request", 100, True))
    config = json.loads(session.local.secret(key))
    with session.app.store.lock:
        previous = session.local.get("outbound", delivery)
        if previous:
            require(previous.get("sent"), "上次发送结果未确认，请先检查外部群。", 409)
            return {"sent": True}
        item = session.local.put("outbound", {"id": delivery, "room": p["room"], "post": p["id"], "sent": False})
    send_hook(target["kind"], config["url"], text, config["sign"])
    session.local.put("outbound", {**item, "sent": True})
    session.audit("转发至外部群", p["room"], target["name"], p["id"])
    return {"sent": True}
