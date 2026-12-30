"""Private per-user storage. No record from this database is replicated implicitly."""

import ctypes
import json
import secrets
import sys
import threading

from .base import Store, digest, dump, now, one, require, rows, uid
from .groups import DAY

SCHEMA = """
CREATE TABLE IF NOT EXISTS local_sessions(
    id TEXT PRIMARY KEY, token TEXT, owner TEXT, peer TEXT, expires INTEGER, created INTEGER
);
CREATE TABLE IF NOT EXISTS local_settings(id TEXT PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS items(
    scope TEXT, kind TEXT, id TEXT, room TEXT, data TEXT, updated INTEGER,
    PRIMARY KEY(scope,kind,id)
);
CREATE INDEX IF NOT EXISTS items_by_scope ON items(scope,kind,updated);
"""


class Keychain:
    """The key and password only cross the in-process macOS Security.framework API."""

    service = b"app.crewloom.desktop"

    def __init__(self):
        self.volatile = {}
        self.macos = sys.platform == "darwin"
        if self.macos:
            self.lib = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
            self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    def lookup(self, account):
        raw = account.encode()
        length, pointer, item = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_void_p()
        status = self.lib.SecKeychainFindGenericPassword(
            None,
            len(self.service),
            self.service,
            len(raw),
            raw,
            ctypes.byref(length),
            ctypes.byref(pointer),
            ctypes.byref(item),
        )
        if status == -25300:
            return None, None
        require(status == 0, "无法访问系统钥匙串，请在本机授权。", 409)
        try:
            text = ctypes.string_at(pointer, length.value).decode()
        finally:
            self.lib.SecKeychainItemFreeContent(None, pointer)
        return item, text

    def get(self, account):
        if not self.macos:
            return self.volatile.get(account, "")
        item, text = self.lookup(account)
        if item:
            self.cf.CFRelease(item)
        return text or ""

    def set(self, account, value):
        if not self.macos:
            self.volatile[account] = value
            return
        item, _ = self.lookup(account)
        raw, key = value.encode(), account.encode()
        if item:
            try:
                if value:
                    status = self.lib.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)
                else:
                    status = self.lib.SecKeychainItemDelete(item)
            finally:
                self.cf.CFRelease(item)
        elif value:
            status = self.lib.SecKeychainAddGenericPassword(
                None, len(self.service), self.service, len(key), key, len(raw), raw, None
            )
        else:
            return
        require(status == 0, "系统钥匙串保存失败。", 409)


class DeviceStore(Store):
    def __init__(self, path):
        super().__init__(path, SCHEMA)
        self.secrets = Keychain()
        self.lock = threading.RLock()
        with self.connect(True) as db:
            db.execute("DELETE FROM local_sessions WHERE expires<=?", (now(),))
            pending = rows(
                db, "SELECT * FROM items WHERE kind='job' AND json_extract(data,'$.state') IN ('running','queued')"
            )
            for row in pending:
                value = json.loads(row["data"])
                value.update(state="interrupted", detail="本机服务中断。已保留工作区，继续前请核对现有改动。")
                db.execute(
                    "UPDATE items SET data=? WHERE scope=? AND kind='job' AND id=?",
                    (dump(value), row["scope"], row["id"]),
                )

    def pref(self, key, fallback=None):
        with self.connect() as db:
            row = one(db, "SELECT body FROM local_settings WHERE id=?", key)
            return json.loads(row["body"]) if row else fallback

    def set_pref(self, key, value):
        with self.connect(True) as db:
            db.execute("INSERT OR REPLACE INTO local_settings VALUES(?,?)", (key, dump(value)))

    def login(self, token, owner, peer):
        cookie = secrets.token_urlsafe(32)
        with self.connect(True) as db:
            db.execute(
                "INSERT INTO local_sessions VALUES(?,?,?,?,?,?)",
                (digest(cookie), token, owner, dump(peer), now() + 30 * DAY, now()),
            )
            if not peer:
                db.execute("INSERT OR IGNORE INTO local_settings VALUES('admin',?)", (dump(owner),))
        return cookie

    def logout(self, key):
        with self.connect(True) as db:
            db.execute("DELETE FROM local_sessions WHERE id=?", (key,))

    def sessions(self):
        with self.connect() as db:
            return rows(db, "SELECT * FROM local_sessions WHERE expires>? ORDER BY created DESC", now())

    def session(self, key):
        with self.connect() as db:
            item = one(db, "SELECT * FROM local_sessions WHERE id=? AND expires>?", key, now())
            require(item, "请登录 Crewloom。", 401)
            return item


class Private:
    def __init__(self, store, scope):
        self.store = store
        self.scope = scope

    def get(self, kind, key, default=None):
        with self.store.connect() as db:
            row = one(db, "SELECT data FROM items WHERE scope=? AND kind=? AND id=?", self.scope, kind, key)
            return json.loads(row["data"]) if row else default

    def items(self, kind, room=None, limit=500):
        sql = "SELECT data FROM items WHERE scope=? AND kind=?"
        values = [self.scope, kind]
        if room is not None:
            sql += " AND room=?"
            values.append(room)
        with self.store.connect() as db:
            records = db.execute(sql + " ORDER BY updated DESC LIMIT ?", (*values, limit))
            return [json.loads(v[0]) for v in records]

    def put(self, kind, item):
        item = {**item, "id": item.get("id") or uid(), "updated": now()}
        with self.store.connect(True) as db:
            db.execute(
                "INSERT OR REPLACE INTO items VALUES(?,?,?,?,?,?)",
                (self.scope, kind, item["id"], item.get("room", ""), dump(item), item["updated"]),
            )
        return item

    def remove(self, kind, key):
        with self.store.connect(True) as db:
            db.execute("DELETE FROM items WHERE scope=? AND kind=? AND id=?", (self.scope, kind, key))

    def secret(self, name):
        return self.store.secrets.get(self.scope + "." + name)

    def save_secret(self, name, value):
        self.store.secrets.set(self.scope + "." + name, value)
