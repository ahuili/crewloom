import contextlib
import datetime
import hashlib
import json
import re
import secrets
import sqlite3
import time
from pathlib import Path


class Problem(Exception):
    def __init__(self, text, code=400):
        super().__init__(text)
        self.code = code


def require(ok, text="没有这项权限，或内容已失效。", code=403):
    if not ok:
        raise Problem(text, code)


def now():
    return int(time.time() * 1000)


def today():
    return datetime.date.today().isoformat()


def uid():
    return secrets.token_hex(12)


def digest(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def val(data, key, length=120, required=False, trim=True):
    v = data.get(key, "")
    require(isinstance(v, str) and chr(0) not in v, "内容格式有误。", 400)
    if trim:
        v = v.strip()
    require(len(v) <= length, f"内容过长，最多 {length} 个字符。", 400)
    require(not required or v, "请填写必填内容。", 400)
    return v


def choices(data, key, maxitems=100, length=90):
    entries = data.get(key, [])
    require(isinstance(entries, list) and len(entries) <= maxitems, "选择的项目数量有误。", 400)
    values = [val({"name": v}, "name", length, True) for v in entries]
    return list(dict.fromkeys(values))


def number(data, key, maximum, minimum=0, default=0):
    v = data.get(key, default)
    require(type(v) is int and minimum <= v <= maximum, "数字超出范围。", 400)
    return v


def pick(data, key, options, default=""):
    value = val(data, key) or default
    require(value in options, "不支持的选项。", 400)
    return value


def check_id(value):
    require(isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_-]{12,80}", value), "编号无效。", 400)
    return value


def one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    return dict(row) if row else None


def rows(db, sql, *args):
    return [dict(r) for r in db.execute(sql, args)]


def unpack(item, *keys):
    for k in keys:
        item[k] = json.loads(item[k])
    return item


class Store:
    def __init__(self, path, schema):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with contextlib.closing(sqlite3.connect(str(self.path))) as db:
            db.execute("pragma journal_mode=wal")
            db.executescript(schema)
        self.path.chmod(0o600)

    @contextlib.contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(str(self.path), timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("pragma foreign_keys=on")
        try:
            with db:
                db.execute("begin immediate" if write else "begin")
                yield db
        finally:
            db.close()
