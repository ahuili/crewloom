"""Read-only reports. A question selects a known metric and period, never executable SQL."""

import contextlib
import json
import re
import sqlite3
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .base import Problem, choices, dump, require, val

METRICS = {"spent": "实扣", "issued": "发放", "count": "扣费次数"}
DEFAULT_COLUMNS = {
    "table": "wallet_daily",
    "day": "day",
    "spent": "spent",
    "issued": "issued",
    "count": "charge_count",
}


def identifier(name, table=False):
    parts = name.split(".")
    require(
        len(parts) <= (2 if table else 1) and all(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,62}", n) for n in parts),
        "请输入表或字段标识符，可使用 schema.table。",
        400,
    )
    return ".".join('"' + n + '"' for n in parts)


def url_check(url):
    parsed = urllib.parse.urlparse(url)
    require(
        parsed.scheme == "https"
        or (parsed.hostname in ("127.0.0.1", "localhost", "::1") and parsed.scheme == "http"),
        "远程接口请使用 HTTPS，本机可用 http://127.0.0.1。",
        400,
    )
    require(
        parsed.hostname and not parsed.username and not parsed.password and not parsed.fragment,
        "请检查服务地址，密钥请单独填写。",
        400,
    )
    return url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_json(url, body=None, bearer="", timeout=25, headers=None):
    url_check(url)
    headers = {"Accept": "application/json", **(headers or {})}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if body is not None:
        body = dump(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, body, headers)
    try:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    client = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ctx))
    try:
        with client.open(request, timeout=timeout) as response:
            return json.loads(response.read(4 * 1024 * 1024))
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise Problem(f"接口返回 HTTP {code}，请核对地址和权限。", 502)
    except (OSError, ValueError, urllib.error.URLError):
        raise Problem("接口未响应或返回格式错误，请检查连接。", 502)


def period_days(raw):
    if raw.isdigit():
        return int(raw)
    digits = {s: i for i, s in enumerate("零一二三四五六七八九")}
    digits["两"] = 2
    if raw in digits:
        return digits[raw]
    tens, mark, units = raw.partition("十")
    if mark and (not tens or tens in digits) and (not units or units in digits):
        return 10 * digits.get(tens, 1) + digits.get(units, 0)
    raise Problem("请给出明确的天数，例如近七天。")


def question_range(text):
    today = date.today()
    if re.search(
        r"明细|用户|账号|手机号|个人|客户名|名单|逐笔|流水|订单号|原始|邮箱|身份|uid|详单|user_id|全部记录|sql|密码|凭据",
        text,
        re.IGNORECASE,
    ):
        raise Problem("只能查询已授权的每日汇总，无法在群里提供个人明细。", 403)
    end = today - timedelta(
        days=0
        if "今天" in text or "今日" in text
        else 2
        if "前天" in text and "昨天" not in text and "昨日" not in text
        else 1
    )
    ds = re.findall(r"20\d\d-\d\d-\d\d", text)
    compare = bool(
        re.search(
            r"对比|比较|环比|变化|涨|跌|降|原因|为何|为什么|增长|相比|差异|比前天|比昨天|比昨日|(?:昨天|昨日|前天)比",
            text,
        )
    )
    try:
        if ds:
            end = date.fromisoformat(ds[-1])
            if compare and len(ds) == 2:
                ds.sort()
                end = date.fromisoformat(ds[-1])
        match = re.search(r"(?:近|过去|最近)\s*([0-9零一二两三四五六七八九十百]+)\s*[天日]", text)
        days = 1
        if match:
            days = period_days(match[1])
        elif "本周" in text:
            end = today
            days = today.weekday() + 1
        elif "一周" in text:
            days = 7
        elif "上周" in text:
            end = today - timedelta(days=today.weekday() + 1)
            days = 7
        elif "本月" in text:
            end = today
            days = today.day
        elif "上个月" in text or "上月" in text:
            end = today.replace(day=1) - timedelta(days=1)
            days = end.day
        start = date.fromisoformat(ds[0]) if len(ds) == 2 else end - timedelta(days=days - 1)
    except (ValueError, KeyError, OverflowError):
        raise Problem("请给出有效的统计日期，例如 2026-12-28。")
    require(
        len(ds) <= 2 and today - timedelta(days=365) <= start <= end <= today and (end - start).days < 31,
        "支持最近一年内、连续最多 31 天的汇总。",
        400,
    )
    if compare:
        require(start == end or (end - start).days == 1, "当前只支持相邻两天比较。", 400)
        start = end - timedelta(days=1)
        require(start >= today - timedelta(days=365), "相邻日对比仅支持最近一年内的数据。", 400)
    return start.isoformat(), end.isoformat(), compare


def parse_columns(data):
    columns = {}
    for key, fallback in DEFAULT_COLUMNS.items():
        name = val(data, key, 128) or fallback
        identifier(name, key == "table")
        columns[key] = name
    return columns


def configure_report(src, data):
    """Only allow sums over owner-selected columns of an existing daily view."""
    column = val(data, "dimension", 63)
    groups = choices(data, "groups", 8, 64)
    if column or groups:
        require(
            column and groups and src["type"] in ("sqlite", "postgres"),
            "请同时设置业务分组列和允许的业务名称。",
            400,
        )
        identifier(column)
        src.update(dimension=column, groups=groups)
    chosen = data.get("metrics", [])
    require(isinstance(chosen, list) and all(isinstance(m, str) for m in chosen), "指标选择无效。", 400)
    fields = data.get("fields", [])
    require(isinstance(fields, list) and len(fields) <= 8, "一个连接最多定义八项指标。", 400)
    if not fields:
        require(
            set(chosen).issubset(set(METRICS) | {"compare"}) and set(chosen) & set(METRICS),
            "至少选择一个汇总指标。",
            400,
        )
        src["metrics"] = list(dict.fromkeys(chosen))
        return
    definitions = {}
    for field in fields:
        require(isinstance(field, dict))
        name = val(field, "column", 63, True)
        identifier(name)
        require(name not in definitions and name not in ("day", "table", "compare"), "请检查指标列是否重名。", 400)
        definitions[name] = {"label": val(field, "label", 32, True), "unit": val(field, "unit", 12)}
        if "columns" in src:
            src["columns"][name] = name
    src["fields"] = definitions
    src["metrics"] = list(definitions) + (["compare"] if "compare" in chosen else [])


def query(source, secret, start, end, metrics, groups=()):
    if source["type"] == "api":
        querystr = urllib.parse.urlencode({"start": start, "end": end, "metrics": ",".join(metrics)})
        url = source["url"] + ("&" if "?" in source["url"] else "?") + querystr
        payload = fetch_json(url, bearer=secret)
        records = payload.get("rows", []) if isinstance(payload, dict) else payload
        require(isinstance(records, list) and len(records) <= 31, "报表 API 应返回最多 31 个每日汇总。", 502)
        return [[r.get("day")] + [r.get(m) for m in metrics] for r in records if isinstance(r, dict)]
    columns = source["columns"]
    table = identifier(columns["table"], True)
    day = identifier(columns["day"])
    fields = ",".join(f"SUM({identifier(columns[m])})" for m in metrics)
    mark = "?" if source["type"] == "sqlite" else "%s"
    keys = day
    filters = f"{day} BETWEEN {mark} AND {mark}"
    params = [start, end]
    if source.get("dimension"):
        require(groups and set(groups) <= set(source["groups"]), "此分组不在允许范围。")
        dimension = identifier(source["dimension"])
        keys += "," + dimension
        filters += f" AND {dimension} IN ({','.join([mark] * len(groups))})"
        params.extend(groups)
    sql = f"SELECT {keys},{fields} FROM {table} WHERE {filters} GROUP BY {keys} ORDER BY {keys} LIMIT 249"
    if source["type"] == "sqlite":
        path = Path(source["path"])
        require(path.is_file(), "数据库文件不可用。", 409)
        try:
            with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
                db.execute("PRAGMA query_only=1")
                db.execute("PRAGMA trusted_schema=OFF")
                deadline = time.monotonic() + 5
                db.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
                return db.execute(sql, params).fetchall()
        except sqlite3.Error:
            raise Problem("只读查询失败，请核对数据表、日期字段、指标及文件权限。", 409)
    try:
        import psycopg
    except ImportError:
        raise Problem("请在 Crewloom 桌面应用里连接 PostgreSQL 或 Hologres。", 409)
    try:
        local = source["host"] in ("localhost", "127.0.0.1", "::1")
        tls_options = {} if local else {"sslrootcert": "system"}
        with psycopg.connect(
            host=source["host"],
            port=source["port"],
            dbname=source["database"],
            user=source["user"],
            password=secret,
            connect_timeout=6,
            sslmode="prefer" if local else "verify-full",
            **tls_options,
        ) as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout='8s'")
            return db.execute(sql, params).fetchall()
    except psycopg.Error:
        raise Problem("连接或查询失败，请检查只读账号、证书和汇总视图字段。", 409)


def fmt(n):
    return f"{n:,.2f}".rstrip("0").rstrip(".")


def daily_report(source, secret, text):
    start, end, compare = question_range(text)
    allowed = source["metrics"]
    if compare:
        require("compare" in allowed, "未开放相邻日对比。")
    definitions = source.get("fields")
    if definitions:
        metrics = [m for m in definitions if m in allowed]
        matched = [m for m in metrics if definitions[m]["label"] in text]
        metrics = matched or metrics
    else:
        metrics = [m for m in METRICS if m in allowed]
        definitions = {m: {"label": METRICS[m], "unit": "次" if m == "count" else "积分"} for m in metrics}
        for m, pattern in [
            ("spent", "实扣|消耗|消费|花了|支出"),
            ("issued", "发放|发了|发积分"),
            ("count", "次数|几次|笔数|几笔"),
        ]:
            require(m in allowed or not re.search(pattern, text), f"本群未开放{METRICS[m]}。")
    require(metrics, "尚未授权汇总指标。")
    allowed_groups = source.get("groups", [])
    requested = [g for g in allowed_groups if g.casefold() in text.casefold()]
    groups = requested or allowed_groups
    values = query(source, secret, start, end, metrics, groups)
    series = {name: {} for name in groups or [""]}
    for row in values:
        group = str(row[1]) if groups else ""
        require(group in series, "汇总业务分组不在授权范围内。", 502)
        result = series[group]
        day = str(row[0])
        require(
            start <= day <= end and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and day not in result,
            "汇总日期有误。",
            502,
        )
        try:
            record = {m: Decimal(str(n)) for m, n in zip(metrics, row[2:] if groups else row[1:], strict=True)}
        except (InvalidOperation, ValueError):
            raise Problem("汇总指标缺失或非数字。", 502)
        require(all(n.is_finite() and n.copy_abs() < 10**20 for n in record.values()), "汇总指标超出范围。", 502)
        result[day] = record
    breakdown = re.search("按业务|分业务|拆分|分别|归因|为什么|为何|原因|分组", text)
    if not groups:
        answer = describe(series[""], start, end, compare, metrics, definitions, not source.get("fields"))
        if breakdown:
            answer += "当前只有每日汇总，定位原因还需要分业务数据。"
        return answer
    # Only total dates present for every approved business. Missing data does not imply zero activity.
    combined = {}
    for day in set.intersection(*(set(days) for days in series.values())):
        combined[day] = {m: sum(days[day][m] for days in series.values()) for m in metrics}
    total = describe(combined, start, end, compare, metrics, definitions, not source.get("fields"))
    result = ["业务范围 · " + "、".join(groups), total]
    if len(groups) > 1 and breakdown:
        for name, days in series.items():
            result.append(
                name + " · " + describe(days, start, end, compare, metrics, definitions, not source.get("fields"))
            )
    return "\n".join(result)


def describe(records, start, end, compare, metrics, definitions, wallet):
    expected = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if len(records) != expected:
        return f"{start} 至 {end} 只有 {len(records)} 天的可用汇总，缺少 {expected - len(records)} 天。请先核对数据是否入库。"

    def display(item):
        return "，".join(
            f"{definitions[m]['label']} {fmt(item[m])} {definitions[m]['unit']}".rstrip() for m in metrics
        )

    if compare:
        changes = []
        for m in metrics:
            old, new = records[start][m], records[end][m]
            delta = f"{(new - old) / abs(old) * 100:+.1f}%" if old else "前日为零"
            changes.append(definitions[m]["label"] + " " + delta)
        result = (
            f"{end} {display(records[end])}。\n{start} {display(records[start])}。\n相邻日变化 · "
            + "，".join(changes)
            + "。"
        )
        if wallet and {"spent", "count"} <= set(metrics) and all(records[d]["count"] > 0 for d in (start, end)):
            first = records[start]["spent"] / records[start]["count"]
            last = records[end]["spent"] / records[end]["count"]
            result += f"单次平均实扣由 {fmt(first)} 变为 {fmt(last)} 积分"
            if first:
                result += f"（{(last - first) / abs(first) * 100:+.1f}%）"
            result += "。"
        return result
    totals = {m: sum(r[m] for r in records.values()) for m in metrics}
    return (start if start == end else f"{start} 至 {end}") + " · " + display(totals) + "。"
