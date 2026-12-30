import datetime
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from .base import Problem, check_id, digest, pick, require, uid, val
from .sources import SKIP, file_excerpt, safe_file, selected_path

GIT_LOCK = threading.Lock()
DIRS = ("来源", "方案", "决定", "验证")


def git(path, *args, optional=False, timeout=20, index=None):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "DYLD_"))
    }
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-c", "core.fsmonitor=false", "-C", str(path), *args],
            env=env,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        if optional:
            return ""
        raise Problem("Git 没有响应，请检查仓库和登录。", 409)
    if proc.returncode and not optional:
        raise Problem("Git 操作未完成，请检查分支、未提交内容、作者和远端权限。", 409)
    return proc.stdout.rstrip() if not proc.returncode else ""


def status(path, full=False):
    root = git(path, "rev-parse", "--show-toplevel", optional=True)
    if not root:
        return {"git": False, "path": str(path)}
    info = {
        "git": True,
        "path": str(path),
        "root": root,
        "branch": git(path, "branch", "--show-current", optional=True) or "HEAD",
        "head": git(path, "rev-parse", "--verify", "HEAD", optional=True),
        "changes": git(path, "status", "--short", "--", ".", optional=True)[:6000],
    }
    if full:
        branches = git(path, "branch", "--format=%(refname:short)").splitlines()
        worktrees = git(path, "worktree", "list", "--porcelain").split("\n\n")
        info.update(
            branches=branches,
            worktrees=[t.splitlines()[0][9:] for t in worktrees if t.startswith("worktree ")],
            history=git(path, "log", "-10", "--format=%h %s", optional=True),
            upstream=git(path, "rev-parse", "--abbrev-ref", "@{u}", optional=True),
            remote=bool(git(path, "remote", "get-url", "origin", optional=True)),
        )
    return info


def workspace_stamp(path, info):
    """Compare completed work on a partial retry without retaining file contents."""
    entries = []

    def record(file, label):
        try:
            stat = file.lstat()
            entries.append((label, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        except FileNotFoundError:
            entries.append((label, None))

    if info["git"]:
        changes = git(path, "status", "--porcelain=v1", "-z", "--no-renames", "-uall", "--", ".")
        for entry in changes.split("\0"):
            if entry:
                record(Path(info["root"]) / entry[3:], entry)
    else:
        for folder, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
            for name in sorted(files):
                file = Path(folder) / name
                record(file, str(file.relative_to(path)))
    return digest(repr(entries))


def working_changes(src, data):
    """Read the current local workspace. Diffs never enter the team database or a model prompt."""
    root = selected_path(src["path"])
    info = status(root)
    require(info["git"], "该目录不是 Git 仓库。", 409)
    head = info["head"]
    flags = ["diff", "--no-renames", "--relative", "--no-ext-diff", "--no-textconv", "--no-color"]
    changes = {}
    if head:
        fields = git(root, *flags, "--name-status", "-z", head, "--", ".").split("\0")
        changes.update(zip(fields[1::2], fields[::2]))
    added = git(
        root, "ls-files", "--others", "--exclude-standard", "-z", *([] if head else ["--cached"]), "--", "."
    )
    changes.update({name: "A" for name in added.split("\0") if name})
    name = val(data, "file", 2048, trim=False)
    if not name:
        files = []
        for filename, change in changes.items():
            try:
                safe_file(root, filename, deleted=change == "D")
            except Problem:
                continue
            files.append({"name": filename, "change": change})
        return {
            "files": files[:500],
            "skipped": len(changes) - min(500, len(files)),
            "head": head,
            "branch": info["branch"],
        }

    kind = changes.get(name)
    require(kind, "该文件的状态已变化，请重新查看工作区。", 409)
    path = safe_file(root, name, deleted=kind == "D")
    limit = 1024 * 1024
    too_large = "此文件超过 1 MB，请用本机编辑器查看。"
    require(not path.exists() or path.stat().st_size <= limit, too_large, 409)
    if kind == "A":
        raw = path.read_bytes()
        require(b"\0" not in raw, "请用本机应用查看二进制文件。", 409)
        patch = "\n".join("+" + line for line in raw.decode("utf8", "replace").splitlines())
    else:
        size = git(root, "cat-file", "-s", head + ":./" + name)
        require(int(size) <= limit, too_large, 409)
        patch = git(root, *flags, head, "--", ":(literal)" + name)
    return {"patch": patch[:120000], "truncated": len(patch) > 120000, "change": kind}


def remote_name(remote):
    match = re.fullmatch(
        r"(?:https://[a-zA-Z0-9.-]+(?::[0-9]+)?/|git@[a-zA-Z0-9.-]+:)(?:[A-Za-z0-9_.-]+/)+([A-Za-z0-9_.-]+)",
        remote,
    )
    require(match and ".." not in remote, "请填写不含账号口令的 Git HTTPS 地址或 git@主机:组织/仓库.git。", 400)
    return match[1].removesuffix(".git")


def local_checkout(session, data):
    """Create a dedicated local checkout. Only the signed-in Mac manages this directory."""
    key = check_id(data.get("request"))
    kind = pick(data, "type", ("git", "code"))
    rid = val(data, "room", 80, True)
    session.room(rid)
    remote = val(data, "remote", 1000)
    if remote:
        label = remote_name(remote)
    else:
        require(kind == "git", "请输入仓库地址。", 400)
        label = "项目资料"
    name = val(data, "name", 100) or label[:100]
    repo = val(data, "repo", 100) or label[:100]
    root = session.app.home / "projects" / digest(session.scope)[:24]
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / (clean_title(name) + "-" + key[:12])
    lock_id = digest("checkout:" + key)[:24]
    with GIT_LOCK:
        prior = session.local.get("source", lock_id)
        if prior:
            require(
                prior["room"] == rid
                and prior["type"] == kind
                and prior["path"] == str(target)
                and prior.get("origin", digest(remote)) == digest(remote),
                "仓库创建请求已变化。",
                409,
            )
            return prior
        require(not target.exists() and not target.is_symlink(), "已有同名本机目录，请重新创建连接。", 409)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            if remote:
                git(root, "clone", "--", remote, tmp, timeout=180)
            else:
                git(tmp, "init", "-b", "main")
            seat = session.room(rid)["joined"]
            Path(tmp).rename(target)
        source = {
            "id": lock_id,
            "name": name,
            "type": kind,
            "room": rid,
            "seat": seat,
            "path": str(target),
            "generation": uid(),
            "enabled": True,
            "origin": digest(remote),
        }
        if kind == "code":
            source.update(repo=repo, askers=[], audience=[], keyword="", allowedFiles=[], since={})
        return session.local.put("source", source)


def worktree_source(src, path, name):
    # A newly selected branch can contain different documents. Its read grants start empty.
    return {
        **src,
        "id": uid(),
        "name": src["repo"] + " · " + name,
        "path": str(path),
        "generation": uid(),
        "askers": [],
        "audience": [],
        "keyword": "",
        "allowedFiles": [],
        "since": {},
    }


def create_worktree(src, data):
    path = selected_path(src["path"])
    name = val(data, "branch", 90, True)
    base = val(data, "base", 200, True)
    info = status(path, True)
    require(info["git"] and base in info["branches"] and not base.startswith("-"), "请选择本机分支。", 409)
    require(
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./-]{0,89}", name) and ".." not in name, "请填写有效的新分支名。", 400
    )
    git(path, "check-ref-format", "--branch", name)
    target = Path(info["root"]).parent / (Path(info["root"]).name + "-" + name.replace("/", "-"))
    require(not target.exists(), "工作树目录已存在。", 409)
    git(path, "worktree", "add", "-b", name, str(target), base, timeout=120)
    return worktree_source(src, target, name)


def clean_title(text):
    return re.sub(r"[^\w. -]", "_", text).strip(". ")[:48] or "项目记录"


def identity(root, session):
    # Non-developers may not have a Git profile yet. Supply a per-command fallback only.
    options = []
    if not git(root, "config", "user.name", optional=True):
        options.extend(["-c", "user.name=" + clean_title(session.user["name"])])
    if not git(root, "config", "user.email", optional=True):
        options.extend(["-c", "user.email=" + session.me[:10] + "@crewloom.invalid"])
    return options


def export_record(session, src, data):
    p = session.hub("get", {"post": val(data, "post")})
    require(p["room"] == src["room"] and not p["removed"] and not p["meta"].get("restricted"))
    category = pick(data, "directory", DIRS)
    s = session.state()
    author = next((u["name"] for u in s["people"] if u["id"] == p["author"]), "原成员")
    topic = next(t for t in s["topics"] if t["id"] == p["topic"])
    title = p["meta"].get("title") or p["body"][:50] or topic["title"]
    text = [
        "# " + title,
        "",
        "需求　" + topic["title"],
        "作者　" + author,
        "来源　" + p["id"],
        "记录时间　" + datetime.datetime.fromtimestamp(p["created"] / 1000).isoformat(),
    ]
    if p["meta"].get("version"):
        text.append("版本　v" + str(p["meta"]["version"]))
    if p["reply"]:
        text.append("关联记录　" + p["reply"])
    text.extend(["", p["body"], p["meta"].get("summary", ""), p["meta"].get("quote", "")])
    if p["meta"].get("file"):
        text.append(file_excerpt(session, p))
    content = "\n".join(text).strip() + "\n"
    root = selected_path(src["path"])
    with GIT_LOCK:
        require(git(root, "rev-parse", "--show-toplevel") == str(root), "请挂载 Git 资料仓库的根目录。", 409)
        folder = root / category
        require(not folder.is_symlink())
        folder.mkdir(exist_ok=True)
        target = folder / (clean_title(title) + "-" + p["id"] + ".md")
        require(not target.is_symlink())
        if target.exists() and target.read_text() != content:
            target = target.with_name(target.stem + "-" + digest(content)[:8] + ".md")
        require(not target.is_symlink())
        rel = str(target.relative_to(root))
        if target.exists():
            require(target.read_text() == content, "原件已被编辑，两版均已保留。", 409)
        else:
            with target.open("x", encoding="utf8") as f:
                f.write(content)
        git(root, "add", "--", rel)
        if git(root, "status", "--porcelain", "--", rel):
            git(
                root,
                *identity(root, session),
                "commit",
                "--only",
                "-m",
                "记录" + category + " · " + clean_title(title),
                "--",
                rel,
            )
        return {"file": rel, "commit": git(root, "log", "-1", "--format=%H", "--", rel)}


def records_tree(root, commit):
    entries = git(root, "ls-tree", "-rz", commit).split("\0")
    result = {}
    for entry in entries:
        if not entry:
            continue
        header, name = entry.split("\t", 1)
        mode, _, oid = header.split()
        result[name] = (mode, oid)
    return result


def merge_plan(root, local, remote):
    base = git(root, "merge-base", local, remote, optional=True)
    before = records_tree(root, base) if base else {}
    ours, theirs = records_tree(root, local), records_tree(root, remote)
    changed = sorted(name for name in ours.keys() | theirs.keys() if ours.get(name) != theirs.get(name))
    plan = {
        "conflict": True,
        "local": local,
        "remote": remote,
        "files": "\n".join(changed)[:3000],
        "overlap": [],
        "related": bool(base),
        "mergeable": True,
    }
    updates = {}
    for name in changed:
        current, incoming, old = ours.get(name), theirs.get(name), before.get(name)
        parts = Path(name).parts
        document = (
            len(parts) >= 2
            and parts[0] in DIRS
            and name.endswith(".md")
            and not any(p.startswith(".") for p in parts)
        )
        readme = name.lower() == "readme.md" and not (current and incoming)
        if not (document or readme) or any(entry and entry[0] != "100644" for entry in (current, incoming, old)):
            plan["mergeable"] = False
            break
        if incoming == old:
            continue
        if current != old:
            plan["overlap"].append({"name": name, "local": bool(current), "remote": bool(incoming)})
        updates[name] = incoming
    return plan, updates


def merge_records(root, session, info, data):
    # Build a two-parent commit off the working index. The only working-tree mutation
    # is a fast forward after rechecking the exact revisions the user reviewed.
    local, remote = info["head"], git(root, "rev-parse", "FETCH_HEAD")
    require(
        local == data.get("local") and remote == data.get("remote"), "本机或远端版本已有更新，请重新拉取。", 409
    )
    plan, updates = merge_plan(root, local, remote)
    require(plan["mergeable"], "包含资料目录之外的变更，请在 Git 中完成合并。", 409)
    choices = data.get("resolution", {})
    require(isinstance(choices, dict))
    for item in plan["overlap"]:
        name = item["name"]
        choice = choices.get(name)
        require(choice in ("local", "remote", "both"), "请为每个同名文件选择要保留的版本。", 400)
        if choice == "local":
            del updates[name]
        if choice == "both":
            require(item["local"] and item["remote"])
            other = name[:-3] + "-远端-" + remote[:10] + ".md"
            require(
                other not in updates and not (root / other).exists() and not (root / other).is_symlink(),
                "并存的文件名已被使用，请选择保留一版。",
                409,
            )
            updates[other] = updates.pop(name)
    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir"))
    with tempfile.TemporaryDirectory(dir=git_dir) as tmp:
        index = Path(tmp) / "index"
        git(root, "read-tree", local, index=index)
        for name, blob in updates.items():
            if blob:
                git(root, "update-index", "--add", "--cacheinfo", *blob, name, index=index)
            else:
                git(root, "update-index", "--force-remove", "--", name, index=index)
        tree = git(root, "write-tree", index=index)
    result = git(
        root, *identity(root, session), "commit-tree", tree, "-p", local, "-p", remote, "-m", "合并项目资料"
    )
    latest = status(root)
    require(
        not latest.get("changes") and latest.get("branch") == info["branch"] and latest.get("head") == local,
        "工作区已变化，请重新拉取。",
        409,
    )
    git(root, "merge", "--ff-only", result)


def sync_records(session, src, mode, data):
    root = selected_path(src["path"])
    with GIT_LOCK:
        info = status(root, True)
        require(
            info.get("root") == str(root) and info["branch"] != "HEAD", "请挂载资料仓库根目录并切到本机分支。", 409
        )
        if mode == "remote":
            require(not info["remote"], "此仓库已关联远端。", 409)
            address = val(data, "remote", 1000, True)
            remote_name(address)
            git(root, "remote", "add", "origin", address)
            return status(root, True)
        require(info["remote"], "请先为资料仓库设置 origin。", 409)
        branch = info["branch"]
        if mode == "push":
            require(info["head"], "请先保存一份资料。", 409)
            git(root, "push", "-u", "origin", "HEAD:refs/heads/" + branch, timeout=120)
        else:
            require(not info["changes"], "资料仓库有改动，请先在本机保存。", 409)
            if mode == "merge":
                merge_records(root, session, info, data)
            else:
                git(root, "fetch", "origin", branch, timeout=120)
                remote = git(root, "rev-parse", "FETCH_HEAD")
                base = git(root, "merge-base", info["head"], remote, optional=True) if info["head"] else ""
                if base not in (info["head"], remote):
                    return merge_plan(root, info["head"], remote)[0]
                git(root, "merge", "--ff-only", remote)
        return status(root, True)


def read_records(src, data):
    path = selected_path(src["path"])
    ref = pick(data, "ref", ("HEAD", "FETCH_HEAD"), "HEAD")
    if ref == "HEAD" and not git(path, "rev-parse", "--verify", "HEAD", optional=True):
        return {"files": []}
    files = git(path, "ls-tree", "-r", "--name-only", ref, "--", *DIRS).splitlines()
    files = [f for f in files if f.endswith(".md")]
    name = val(data, "file", 512)
    if not name:
        return {"files": files[:1000]}
    require(name in files)
    require(int(git(path, "cat-file", "-s", ref + ":" + name)) < 512000, "文档过大，请用本机编辑器查看。", 409)
    return {"text": git(path, "show", ref + ":" + name)[:64000]}
