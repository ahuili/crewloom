import base64
import csv
import io
import os
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from .base import Problem, choices, number, pick, require, uid, val
from .chat import CHUNK
from .data import configure_report, daily_report, parse_columns, url_check

SKIP = {"node_modules", "target", "build", "dist", "__pycache__", "vendor", "DerivedData", "Pods"}
PRIVATE_SUFFIX = {
    ".pem",
    ".key",
    ".cer",
    ".der",
    ".p12",
    ".pfx",
    ".env",
    ".keystore",
    ".kdbx",
    ".sqlite",
    ".sqlite3",
    ".db",
}
TEXT = {
    ".txt",
    ".md",
    ".mdx",
    ".csv",
    ".tsv",
    ".json",
    ".xml",
    ".log",
    ".yaml",
    ".yml",
    ".js",
    ".py",
    ".css",
    ".swift",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".rs",
    ".sql",
    ".sh",
    ".htm",
    ".html",
    ".diff",
    ".patch",
    ".java",
    ".vue",
    ".c",
    ".cc",
    ".h",
    ".cpp",
    ".kt",
    ".rb",
    ".toml",
    ".ini",
    ".rst",
    ".srt",
    ".vtt",
    ".rtf",
}
OFFICE = {".docx", ".pptx", ".xlsx"}
DATABASE = ("sqlite", "postgres", "api")
FOLDERS = ("library", "code", "git")


def choose(kind):
    file = kind == "sqlite"
    title = (
        "选择只读 SQLite 数据库"
        if file
        else {"library": "选择个人资料目录", "git": "选择独立的项目资料 Git 仓库"}.get(
            kind, "选择本次开发的工作目录"
        )
    )
    script = f'POSIX path of (choose {"file" if file else "folder"} with prompt "{title}")'
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=300, check=False
        )
    except (OSError, subprocess.SubprocessError):
        raise Problem("选择器未能打开，可手动填写本机完整路径。")
    if result.returncode:
        if "-128" in result.stderr:
            return ""
        raise Problem("请选择本机可访问的文件或目录。")
    return result.stdout.rstrip("\n")


def selected_path(raw, file=False):
    path = Path(raw).expanduser()
    require(path.is_absolute(), "请输入完整路径。", 400)
    path = path.resolve()
    require(
        (path.is_file() if file else path.is_dir()) and os.access(path, os.R_OK),
        "找不到指定目录或文件，请检查权限。",
        400,
    )
    if not file:
        require(path != Path("/") and path != Path.home(), "请选择具体的项目目录。", 400)
    return path


def safe_file(root, relative, *, deleted=False):
    root = Path(root).resolve()
    rel = Path(relative)
    require(not rel.is_absolute() and rel.parts)
    path = root
    for part in rel.parts:
        require(not part.startswith(".") and part not in SKIP)
        path = path / part
        require(not path.is_symlink())
    require(
        (path.is_file() or (deleted and not path.exists()))
        and path.suffix.lower() not in PRIVATE_SUFFIX
        and path.resolve().is_relative_to(root)
    )
    return path


def excel_row(row, shared, limit):
    # A worksheet omits cells entirely when they have no value. Align by A1 address.
    values = []
    for cell in row.findall("{*}c"):
        letters = re.match(r"[A-Z]{1,3}", cell.get("r", ""))
        column = 0
        if letters:
            for letter in letters.group():
                column = column * 26 + ord(letter) - ord("A") + 1
        if column > 100 or len(values) >= 100:
            break
        values.extend([""] * (column - len(values) - 1))
        value = cell.findtext("{*}v")
        if value is None:
            value = "".join(t.text or "" for t in cell.findall(".//{*}t")) if cell.get("t") == "inlineStr" else ""
        if cell.get("t") == "s" and value.isdigit() and int(value) < len(shared):
            value = shared[int(value)]
        values.append(value if len(value) <= limit else value[: limit - 1] + "…")
        limit -= len(values[-1]) + 1
        if limit <= 0:
            break
    return values


def office(raw, suffix, size, sheets):
    result = io.StringIO()
    writer = csv.writer(result, delimiter="\t", lineterminator="\n")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        wanted = {
            ".pptx": r"ppt/slides/slide[0-9]+\.xml",
            ".xlsx": r"xl/(sharedStrings|workbook|worksheets/sheet[0-9]+)\.xml|xl/_rels/workbook\.xml\.rels",
            ".docx": r"word/document\.xml",
        }[suffix]
        files = [f for f in z.infolist() if re.fullmatch(wanted, f.filename)]
        if sum(f.file_size for f in files) > 20 * CHUNK:
            return ""
        shared, titles, relations = [], {}, {}

        # Read metadata first, then the numbered sheets or slides in natural order.
        def order(entry):
            number = re.search(r"(\d+)\.xml$", entry.filename)
            return int(number[1]) if number else -1

        for f in sorted(files, key=order):
            if result.tell() >= size:
                break
            contents = z.read(f)
            if b"<!DOCTYPE" in contents.upper():
                continue
            root = ElementTree.fromstring(contents)
            if f.filename == "xl/workbook.xml":
                titles = {
                    next((v for k, v in s.attrib.items() if k.endswith("}id")), ""): s.get("name")
                    for s in root.findall(".//{*}sheet")
                }
            elif f.filename == "xl/_rels/workbook.xml.rels":
                relations = {Path(s.get("Target", "")).name: s.get("Id") for s in root}
            elif f.filename == "xl/sharedStrings.xml":
                shared = ["".join(s.itertext()) for s in root]
            elif suffix == ".xlsx":
                path = Path(f.filename)
                name = titles.get(relations.get(path.name)) or path.stem
                result.write(f"[{name}]\n")
                preview = []
                rows = root.findall(".//{*}row")
                truncated = len(rows) > 150
                for row in rows[:500]:
                    remaining = size - result.tell()
                    if remaining <= 0:
                        truncated = True
                        break
                    cells = excel_row(row, shared, remaining)
                    writer.writerow(cells)
                    if sheets is not None and len(preview) < 150:
                        preview.append(cells[:35])
                        truncated |= len(cells) > 35 or result.tell() >= size
                if sheets is not None and preview:
                    sheets.append({"name": name, "rows": preview, "truncated": truncated})
            else:
                if suffix == ".pptx":
                    result.write("[" + Path(f.filename).stem + "]\n")
                for p in root.findall(".//{*}p"):
                    result.write("".join(p.itertext()) + "\n")
                    if result.tell() >= size:
                        break
    return result.getvalue().rstrip("\n")[:size]


def extract(name, raw, size=60000, sheets=None):
    suffix = Path(name).suffix.lower()
    try:
        if suffix in OFFICE:
            return office(raw, suffix, size, sheets)
        if suffix == ".pdf":
            from pypdf import PdfReader

            content = []
            for page in list(PdfReader(io.BytesIO(raw)).pages)[:36]:
                content.append(page.extract_text()[:size])
                if sum(map(len, content)) >= size:
                    break
            return "\n".join(content)[:size]
        if suffix in TEXT or (not suffix and bytes(1) not in raw[:2048]):
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gb18030", "replace")
            if sheets is not None and suffix in (".csv", ".tsv"):
                reader = csv.reader(io.StringIO(text, newline=""), delimiter="," if suffix == ".csv" else "\t")
                preview, truncated, remaining = [], False, size
                for row in reader:
                    remaining -= sum(map(len, row)) + len(row)
                    if len(preview) >= 150 or remaining < 0:
                        truncated = True
                        break
                    truncated |= len(row) > 35
                    preview.append(row[:35])
                if preview:
                    sheets.append({"name": "", "rows": preview, "truncated": truncated})
            return text[:size]
    except Exception:  # noqa: BLE001 - Parser errors still leave the original attachment available.
        return ""
    return ""


def file_bytes(session, p, limit=12 * CHUNK):
    size = p["meta"].get("size", 0)
    if size > limit:
        return b""
    raw = bytearray()
    for idx in range((size + CHUNK - 1) // CHUNK):
        item = session.hub("readChunk", {"post": p["id"], "idx": idx})
        raw.extend(base64.b64decode(item["bytes"], validate=True))
    require(len(raw) == size, "文件还没有完整同步。", 409)
    return bytes(raw)


def file_excerpt(session, p, size=60000, sheets=None):
    name = p["meta"].get("name", "")
    if not p["meta"].get("file") or Path(name).suffix.lower() not in (TEXT | OFFICE | {".pdf", ""}):
        return ""
    return extract(name, file_bytes(session, p), size, sheets)


def find_files(source, query, contents=True):
    folder = selected_path(source["path"])
    results = []
    words = [s.lower() for s in query.split() if s]
    count = 0
    for path, dirs, files in os.walk(folder, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP)
        for name in sorted(files):
            if name.startswith(".") or Path(name).suffix.lower() in PRIVATE_SUFFIX:
                continue
            item = Path(path) / name
            if item.is_symlink() or not item.is_file():
                continue
            count += 1
            if count > 12000 or len(results) >= 100:
                return results, True
            rel = str(item.relative_to(folder))
            try:
                stat = item.stat()
                excerpt = ""
                if not all(w in rel.lower() for w in words):
                    if (
                        not contents
                        or stat.st_size > 2 * CHUNK
                        or item.suffix.lower() not in TEXT | OFFICE | {".pdf"}
                    ):
                        continue
                    text = extract(name, item.read_bytes(), 100000)
                    if not all(w in text.lower() for w in words):
                        continue
                    pos = max(text.lower().find(words[0]) - 60, 0)
                    excerpt = text[pos : pos + 180]
                results.append(
                    {"file": rel, "size": stat.st_size, "excerpt": excerpt, "changed": round(stat.st_mtime * 1000)}
                )
            except OSError:
                continue
    return results, False


def setup(session, data):
    kind = pick(data, "type", (*FOLDERS, *DATABASE, "note"))
    room = session.room(val(data, "room"))
    key = val(data, "id")
    old = session.local.get("source", key) if key else None
    if key:
        require(old and old["room"] == room["id"] and old["type"] == kind)
    src = {
        "id": key or uid(),
        "room": room["id"],
        "type": kind,
        "enabled": data.get("enabled", True) is True,
        "name": val(data, "name", 100),
        "generation": uid(),
        "seat": room["joined"],
    }
    if kind in (*FOLDERS, "sqlite"):
        path = selected_path(val(data, "path", 2000, True), kind == "sqlite")
        src.update(path=str(path), name=src["name"] or path.name)
    if kind == "note":
        src["text"] = val(data, "text", 48000, True)
        src["name"] = src["name"] or src["text"][:28]
    if kind == "code":
        src["repo"] = val(data, "repo", 100) or src["name"]
    if kind == "postgres":
        host = val(data, "host", 256, True)
        require(re.fullmatch(r"[a-zA-Z0-9.:-]+", host), "主机地址有误。", 400)
        src.update(
            host=host,
            port=number(data, "port", 65535, 1, 5432),
            database=val(data, "database", 80, True),
            user=val(data, "user", 128, True),
        )
        src["name"] = src["name"] or src["database"]
    if kind == "api":
        src["url"] = url_check(val(data, "url", 1000, True))
        require("?" not in src["url"], "API 密钥请填在单独的密钥栏中。", 400)
        src["name"] = src["name"] or "业务报表"
    if kind in ("postgres", "sqlite"):
        src["columns"] = parse_columns(data)
    if kind in DATABASE:
        configure_report(src, data)
    if kind in (*DATABASE, "library", "code", "note"):
        src["askers"] = choices(data, "askers")
        src["audience"] = choices(data, "audience")
        require((set(src["askers"]) | set(src["audience"])).issubset(room["members"]))
        src["since"] = {u: room["since"][u] for u in src["audience"]}
        src["keyword"] = val(data, "keyword", 40)
        if kind in ("library", "code"):
            src["allowedFiles"] = choices(data, "allowedFiles", 40, 500)
            for file in src["allowedFiles"]:
                safe_file(src["path"], file)
        if src["askers"] and (kind in ("library", "code", "note") or src.get("fields")):
            require(src["keyword"], "请先指定本群的提问触发词。", 400)
            if kind in ("library", "code"):
                require(src["allowedFiles"], "请指定允许回答的文件。", 400)
    secret = val(data, "secret", 4096, False, False)
    if kind in ("api", "postgres"):
        target = ("host", "port", "database", "user") if kind == "postgres" else ("url",)
        replace = old and any(old.get(k) != src.get(k) for k in target)
        src["auth"] = bool(secret or (old and old.get("auth") and not replace))
        if secret or replace:
            session.local.save_secret(src["id"], secret)
    return session.local.put("source", src)


def permission(src, room, sender):
    require(
        src and src["enabled"] and src["room"] == room["id"] and src["seat"] == room["joined"],
        "数据连接已停用，请联系搭档主人。",
    )
    require(sender in room["members"] and sender in src.get("askers", []), "这项查询需要搭档主人授权。")
    require(set(room["members"]).issubset(src.get("audience", [])), "群里有成员尚未获得查看权限，已停止查询。")
    for user, joined in room["since"].items():
        granted = src.get("since", {}).get(user)
        if granted is None:
            require(joined <= src.get("updated", 0), "成员重新加入，请搭档主人重新确认查询授权。")
        else:
            require(granted == joined, "成员重新加入，请搭档主人重新确认查询授权。")


def resolve_source(sources, text):
    matching = [s for s in sources if s.get("keyword") and s["keyword"].casefold() in text.casefold()]
    explicit = [s for s in matching if s["enabled"]]
    require(not matching or explicit, "这项数据连接已停用，请联系搭档主人。")
    if len(explicit) == 1:
        return explicit[0]
    if explicit:
        raise Problem("匹配到多个连接，请只保留一个查询关键词。")
    if re.search(r"实扣|消耗|花了|扣费|发放|发了|积分|钱包|消费|支出", text):
        dbs = [
            s
            for s in sources
            if s["enabled"] and s["type"] in DATABASE and not s.get("keyword") and not s.get("fields")
        ]
        if len(dbs) != 1:
            raise Problem("还没有唯一匹配的钱包汇总连接，请搭档主人检查连接和查询关键词。")
        return dbs[0]
    return None


def query_data(session, src, text):
    return daily_report(src, session.local.secret(src["id"]) if src.get("auth") else "", text)


def source_text(src):
    if src["type"] == "note":
        return src["text"][:12000]
    values = []
    for name in src.get("allowedFiles", []):
        file = safe_file(src["path"], name)
        if file.stat().st_size <= 5 * CHUNK:
            values.append(name + "\n" + extract(name, file.read_bytes(), 6000))
        if sum(map(len, values)) > 14000:
            break
    return "\n".join(values)[:14000]
