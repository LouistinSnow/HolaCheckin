"""Hola 桌面应用与命令行。时间统一使用北京时间，费用单位为果果。"""

import argparse
import base64
from calendar import Calendar
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
from functools import partial
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
from secrets import randbelow
import sqlite3
import subprocess
import sys
from time import monotonic, time as epoch_now
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
import webbrowser


SCRIPT = Path(__file__).resolve()
APP_NAME = "Hola"
APP_VERSION = "1.1.1"
GITHUB_REPO = "LouistinSnow/HolaCheckin"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
FROZEN = getattr(sys, "frozen", False)
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "HolaCheckin" if FROZEN else SCRIPT.parent
DB_PATH = DATA_DIR / "hola_checkin.sqlite3"
GUIDE_PATH = SCRIPT.with_name("HolaCheckin-使用说明.txt")
ICON_PATH = SCRIPT.with_name("Hola.ico")
BEIJING = timezone(timedelta(hours=8))
SECOND = timedelta(seconds=1)
MAKEUP_BATCHES = "/api/checkin/makeup-batches"
FRUIT_COMMANDS = {"wallet", "statement", "cultivate"}
FRUIT_DIRECTIONS = {"全部": "all", "收入": "income", "支出": "expense"}
SLOT_NAME = {"morning": "早签", "evening": "晚签"}
DEFAULT_WINDOWS = {"morning": ("08:30", "10:00"), "evening": ("19:00", "21:00")}
APP_PREFERENCES = r"Software\HolaCheckin"
WINDOW_PREFERENCES = APP_PREFERENCES + r"\TimeWindows"
FARM_ROOT = "/api/farm/"
FARM_MODES = {"off": "暂停种植", "orders": "订单交付", "crop": "指定作物"}
FARM_DEFAULTS = {"mode": "off", "crop": "", "feed": False, "steal": False}
FARM_COMMANDS = {"farm-status", "farm-settings", "farm-once", "farm-feed", "farm-land", "farm-reconcile"}
FARM_RECHECK_SECONDS = 300
FARM_TASK = "HolaCheckin-Farm-" + sha256(
    "\\".join(os.environ.get(name, "").casefold() for name in ("USERDOMAIN", "USERNAME")).encode("utf-8")
).hexdigest()[:12]
STATUS = {
    "draft": "草稿", "scheduled": "已排程", "quoted": "待确认",
    "approved": "已确认", "price_changed": "费用变化",
    "pending": "结果待核对", "succeeded": "已签到", "failed": "失败",
    "missed": "已错过", "cancelled": "已取消",
}

ACTIVE_MAKEUP_RETRY = """(state IN ('quoted','approved','pending','succeeded')
                          OR (state='price_changed' AND request_body IS NULL))"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    batch_id TEXT,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    slot TEXT NOT NULL DEFAULT 'morning',
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    chosen_at TEXT NOT NULL,
    state TEXT NOT NULL,
    max_cost INTEGER,
    quoted_cost INTEGER,
    paid_cost INTEGER,
    http_status INTEGER,
    retry_of TEXT,
    order_id TEXT,
    origin TEXT,
    account_key TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    request_body TEXT,
    attempt_id TEXT,
    last_attempt TEXT,
    detail TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS makeup_batch ON plans(batch_id);
CREATE TABLE IF NOT EXISTS makeup_orders (
    id TEXT PRIMARY KEY,
    request_body TEXT NOT NULL,
    last_post TEXT NOT NULL,
    packing_fee INTEGER,
    total INTEGER
);
"""


class CheckinError(Exception):
    """可向用户显示的应用错误。"""


class FarmRateLimited(CheckinError):
    """农场服务要求降低请求频率。"""


def release_version(tag):
    """解析正式发布标签。tag 为标量字符串，返回无量纲的三段版本号元组。"""
    match = re.fullmatch(r"[vV]?([0-9]+)\.([0-9]+)\.([0-9]+)(?:\+[A-Za-z0-9.-]+)?", tag)
    if match is None:
        raise CheckinError("GitHub 发布标签无法与本机版本比较。")
    return tuple(map(int, match.groups()))


def latest_github_release():
    """读取 GitHub 最新正式发布。无输入，返回（标签字符串、相对本机的版本顺序）或 None，均无单位。"""
    # 仓库的最新发布链接会转到正式版标签，也可在公开 REST API 额度耗尽时使用。
    request = Request(
        GITHUB_URL + "/releases/latest", method="HEAD",
        headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}", "Cache-Control": "no-cache"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            location = urlsplit(response.geturl())
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise CheckinError(f"GitHub 更新检查失败（HTTP {exc.code}）。") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise CheckinError("暂时无法检查 GitHub 更新。") from None
    release_path = f"/{GITHUB_REPO}/releases"
    if location.scheme != "https" or location.hostname != "github.com":
        raise CheckinError("无法识别 GitHub 发布地址。")
    if location.path.rstrip("/") in {release_path, release_path + "/latest"}:
        return None
    prefix = release_path + "/tag/"
    if not location.path.startswith(prefix):
        raise CheckinError("无法识别 GitHub 发布地址。")
    tag = unquote(location.path[len(prefix):])
    local, remote = release_version(APP_VERSION), release_version(tag)
    return tag, (remote > local) - (remote < local)


def beijing_now():
    """返回当前时间，输出为带 UTC+8 偏移的标量 datetime，分辨率为微秒。"""
    return datetime.now(BEIJING)


def windows_setting(name):
    """读取应用配置。name 为标量变量名，返回进程或 Windows 当前用户环境中的字符串，无单位。"""
    if name != "HOLA_API_TOKEN" and name in os.environ:
        return os.environ[name].strip()
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                return winreg.QueryValueEx(key, name)[0].strip()
        except FileNotFoundError:
            pass
    return os.environ.get(name, "").strip()


def save_token(token):
    """保存 token 到当前 Windows 用户环境。token 为无单位标量个人令牌，无返回值。"""
    import winreg

    # 任务进程可能继承旧环境，读取令牌时优先查询当前用户的最新值。
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "HOLA_API_TOKEN", 0, winreg.REG_SZ, token.strip())


def load_time_windows():
    """读取当前用户在两个标签页的最近时段。返回 (签到类型, 早晚) 到开始及结束时间字符串的映射。"""
    preferences = {}
    if DB_PATH.is_file():
        try:
            with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
                # 首次升级时，已有计划可提供比内置默认值更符合用户习惯的时段。
                rows = db.execute(
                    """SELECT kind, slot, substr(window_start, 12, 8), substr(window_end, 12, 8) FROM plans
                       WHERE rowid IN (SELECT MAX(rowid) FROM plans GROUP BY kind, slot)"""
                )
                preferences.update({(kind, slot): (start, end) for kind, slot, start, end in rows})
        except sqlite3.Error:
            pass
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOW_PREFERENCES) as key:
                for kind in ("normal", "makeup"):
                    for slot in SLOT_NAME:
                        try:
                            start, end = winreg.QueryValueEx(key, f"{kind}_{slot}")[0].split("|", 1)
                        except (AttributeError, OSError, ValueError):
                            continue
                        preferences[(kind, slot)] = (start, end)
        except OSError:
            pass
    return preferences


def save_time_window(kind, slot, bounds):
    """保存签到类型 kind、早晚标记 slot 和一对秒级时间 bounds 到当前 Windows 用户设置。无返回值。"""
    if os.name == "nt":
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WINDOW_PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, f"{kind}_{slot}", 0, winreg.REG_SZ, "|".join(bounds))


def load_cost_limit():
    """读取用户最后输入的每次扣费上限，返回整数果果。"""
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_PREFERENCES) as key:
                return int(winreg.QueryValueEx(key, "CheckinCostLimit")[0])
        except (OSError, ValueError):
            pass
    if DB_PATH.is_file():
        try:
            with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
                row = db.execute(
                    "SELECT max_cost FROM plans WHERE kind='normal' AND max_cost IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                ).fetchone()
                if row is not None:
                    return row[0]
        except sqlite3.Error:
            pass
    return 0


def save_cost_limit(cost):
    """保存每次扣费上限 cost 到当前 Windows 用户设置。cost 为整数果果，无返回值。"""
    if os.name == "nt":
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "CheckinCostLimit", 0, winreg.REG_SZ, str(cost))


def statement_start_date(today):
    """根据服务端近一年规则计算账单最早日期。today 为标量北京时间日期，返回日期。"""
    try:
        previous = today.replace(year=today.year - 1)
    except ValueError:
        previous = today.replace(year=today.year - 1, day=28)
    return previous + timedelta(days=1)


def origin_setting():
    """读取本机站点设置、环境配置或旧计划中的站点。返回标量地址字符串，未设置时为空。"""
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_PREFERENCES) as key:
                origin = winreg.QueryValueEx(key, "ApiOrigin")[0].strip().rstrip("/")
                if origin:
                    return origin
        except OSError:
            pass
    origin = windows_setting("HOLA_API_URL")
    if origin:
        return origin.rstrip("/")
    if DB_PATH.is_file():
        try:
            with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
                row = db.execute(
                    "SELECT origin FROM plans WHERE origin<>'' ORDER BY rowid DESC LIMIT 1",
                ).fetchone()
                if row is not None:
                    return row[0].rstrip("/")
        except sqlite3.Error:
            pass
    return ""


def parse_origin(origin):
    """解析标量 Hola 基址 origin。返回规范化地址和拆分结果，无物理单位。"""
    address = origin.strip().rstrip("/")
    if not address:
        raise CheckinError("请在「设置站点」中填写 Hola 服务地址。")
    try:
        url = urlsplit(address)
        port = url.port
    except ValueError:
        raise CheckinError("请填写有效的 HTTP 或 HTTPS 服务地址。") from None
    if url.scheme not in {"http", "https"} or not url.hostname or port == 0:
        raise CheckinError("请填写有效的 HTTP 或 HTTPS 服务地址。")
    if url.username is not None or url.query or url.fragment:
        raise CheckinError("请填写服务基址。令牌请单独在「设置令牌」中填写。")
    return address, url


def save_origin(address):
    """保存标量站点地址 address 至当前 Windows 用户设置，无返回值。"""
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "ApiOrigin", 0, winreg.REG_SZ, address)


def open_db(path):
    """打开计划库并建立表。path 为标量文件路径或 :memory:，返回 SQLite 连接，无物理单位。"""
    db = sqlite3.connect(path, timeout=25)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    if db.execute("PRAGMA user_version").fetchone()[0] < 4:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(plans)")}
            if "slot" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN slot TEXT NOT NULL DEFAULT 'morning'")
                # 旧版任务仍使用原编号和触发时间，只按已抽中的北京时间补充早晚标记。
                db.execute("UPDATE plans SET slot='evening' WHERE substr(chosen_at, 12, 8) >= '12:00:00'")
            if "http_status" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN http_status INTEGER")
            if "retry_of" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN retry_of TEXT")
            if "order_id" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN order_id TEXT")
            db.execute("DROP INDEX IF EXISTS one_normal_plan_per_day")
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS one_normal_plan_per_slot ON plans(day, slot)
                   WHERE kind='normal' AND state IN ('draft','scheduled','pending','succeeded')"""
            )
            db.execute(
                f"""CREATE UNIQUE INDEX IF NOT EXISTS one_active_makeup_retry ON plans(retry_of)
                    WHERE retry_of IS NOT NULL AND {ACTIVE_MAKEUP_RETRY}"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS plans_makeup_order ON plans(order_id)")
            db.execute("PRAGMA user_version = 4")
    if db.execute("PRAGMA user_version").fetchone()[0] < 5:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(plans)")}
            if "archived" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            db.execute("PRAGMA user_version = 5")
    return db


def time_window(day, start, end, now, makeup=False):
    """计算可选窗口。day、start、end 为标量日期和日内时间字符串，时间精度为秒。

    now 为带 UTC+8 偏移的标量当前时间，makeup 为无量纲补签标志。
    输出 (first, last) 为两个带 UTC+8 偏移的标量时间，终点包含该秒。
    """
    target = date.fromisoformat(day)
    first = datetime.combine(target, time.fromisoformat(start), BEIJING).replace(microsecond=0)
    last = datetime.combine(target, time.fromisoformat(end), BEIJING).replace(microsecond=0)
    if makeup:
        previous_month = (now.date().replace(day=1) - timedelta(days=1)).replace(day=1)
        if not previous_month <= target < now.date():
            raise CheckinError(f"{day} 的补签日期须在 {previous_month} 至昨天之间。")
        first = max(first, first.replace(hour=8, minute=0, second=0))
        last = min(last, last.replace(hour=22, minute=59, second=59))
    if first > last:
        raise CheckinError(f"{day} 的时间段为空，请填写当天可用的起止时间。")
    return first, last


def pick_time(first, last, now, makeup=False, exclude=None):
    """在包含两端的秒级窗口内均匀抽样。first、last、now 为标量 UTC+8 时间。

    makeup 为无量纲补签标志，exclude 为须跳过的原 UTC+8 时间或 None。
    返回标量 UTC+8 datetime，精度为秒。
    """
    if not makeup:
        # 当天添加计划时，从当前秒之后仍可触发的整数秒抽样。
        first = max(first, now.replace(microsecond=0) + SECOND)
    if first > last:
        raise CheckinError("该日期的时间段已经过去。")
    count = (last - first) // SECOND + 1
    if exclude is not None and first <= exclude <= last:
        if count == 1:
            raise CheckinError("当前时段只剩原时刻可选。")
        skipped = (exclude - first) // SECOND
        offset = randbelow(count - 1)
        return first + (offset + (offset >= skipped)) * SECOND
    return first + randbelow(count) * SECOND


def date_windows(day, start, end, now, slot=None, evening_start=None, evening_end=None, makeup=False):
    """计算一个或两个时段。day 为日期，start、end、evening_start、evening_end 为秒级时间串。

    now 为 UTC+8 时间，slot 为早晚标记或 None，makeup 为无量纲补签标志。
    输出一至两组 (slot, first, last)，时间带 UTC+8 偏移且单位为秒。
    """
    if (evening_start is None) != (evening_end is None):
        raise CheckinError("请同时填写晚签的开始和结束时间。")
    first, last = time_window(day, start, end, now, makeup)
    if evening_start is None:
        slot = slot or ("morning" if first.hour < 12 else "evening")
        return [(slot, first, last)]
    late_first, late_last = time_window(day, evening_start, evening_end, now, makeup)
    if last >= late_first:
        raise CheckinError("晚签的开始时间须晚于早签的结束时间。")
    return [("morning", first, last), ("evening", late_first, late_last)]


def job_time(row, field):
    """从一条计划读取时间。row 为标量记录，field 为字段名，返回 UTC+8 标量 datetime。"""
    return datetime.fromisoformat(row[field])


def makeup_sort_key(row):
    """从补签记录 row 取出日期、北京时间秒级时刻和记录编号，返回三个标量字符串。"""
    return row["day"], job_time(row, "chosen_at").strftime("%H:%M:%S"), row["id"]


def can_redraw(row):
    """判断记录 row 是否仍能换时间，返回无量纲布尔值。"""
    if row["kind"] == "normal":
        return row["request_body"] is None and row["state"] in {"draft", "scheduled", "failed"}
    return row["request_body"] is None and row["state"] in {"quoted", "approved", "price_changed"}


def can_retry_makeup(row):
    """判断记录 row 是否为已收到失败结果的补签，返回无量纲布尔值。"""
    return (
        row["kind"] == "makeup" and (row["request_body"] is not None or row["order_id"] is not None)
        and row["state"] in {"failed", "price_changed"}
    )


def can_cancel_plan(row):
    """判断计划 row 是否仍可取消，返回无量纲布尔值。"""
    return row["state"] in {"draft", "scheduled", "quoted", "approved"} or (
        row["state"] == "price_changed" and row["request_body"] is None
    )


def result_text(row):
    """返回记录 row 的状态详情，包含已知的 HTTP 状态码。输出为标量字符串。"""
    detail, status = row["detail"], row["http_status"]
    if status is not None and row["state"] in {"failed", "pending", "price_changed"}:
        prefix = f"HTTP {status}"
        if prefix not in detail:
            return f"{prefix} · {detail}"
    return detail


class HolaApi:
    """面向当前 Hola 账号的签到和果果接口客户端。"""

    def __init__(self, origin, module="checkin"):
        """初始化接口。origin 为标量基址，module 为令牌权限模块名。无返回值。"""
        self.origin, self.url = parse_origin(origin)
        self.module = module
        self.token = windows_setting("HOLA_API_TOKEN")
        if not self.token:
            raise CheckinError(f"请在「设置令牌」中填写具备 {module} 权限的 Hola 个人令牌。")

    def request(self, method, endpoint, query=None, body=None):
        """发送一次请求。method、endpoint 为标量字符串，query 为查询映射，body 为 JSON 字符串。

        输出 (status, data)，status 为无量纲 HTTP 状态码，data 为解析出的对象或 None。
        """
        connection = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        path = self.url.path.rstrip("/") + endpoint
        if query:
            path += "?" + urlencode(query)
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        # 直连当前基址，HTTP 重定向只作为响应返回。
        with closing(connection(self.url.hostname, self.url.port, timeout=10)) as client:
            try:
                client.request(method, path, body=body, headers=headers)
                response = client.getresponse()
                raw = response.read(2_000_000)
            except (OSError, ValueError, http.client.HTTPException) as exc:
                raise CheckinError(f"Hola 请求未获完整响应（{type(exc).__name__}）。") from None
        try:
            data = json.loads(raw) if raw else None
        except (ValueError, UnicodeError):
            data = None
        return response.status, data if isinstance(data, dict) else None

    def reason(self, status, data):
        """提取界面提示。status 为 HTTP 状态码，data 为响应对象，返回标量提示字符串。"""
        detail = (data or {}).get("error") or (data or {}).get("detail")
        if isinstance(detail, str):
            return detail.replace(self.token, "[令牌]")[:220]
        if status in (401, 403):
            return f"HTTP {status}。请核对令牌有效期和 {self.module} 权限。"
        return f"Hola 返回 HTTP {status}。"

    def fruit_data(self, method, path, query=None):
        """调用果果接口。method 和 path 为标量字符串，query 为可选查询映射，返回 JSON 对象。"""
        status, data = self.request(method, path, query=query)
        if status != 200:
            raise CheckinError(self.reason(status, data))
        if data is None:
            raise CheckinError("服务端响应缺少账户数据。")
        return data

    def wallet(self):
        """查询可用果果余额、今日耕种状态和连续天数。返回账户概览对象，金额单位为果果。"""
        data = self.fruit_data("GET", "/api/fruit/wallet", {"includeTransactions": "false"})
        if data.get("balance") is None:
            raise CheckinError("服务端响应缺少果果余额。")
        return data

    def statement(self, start, end, direction="all", after=None):
        """查询一页账单。start、end 为北京时间日期，direction 为收支方向，after 为游标或 None。

        返回流水、下一页游标和日期区间合计。金额单位为果果。
        """
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last:
            raise CheckinError("截止日期须等于或晚于起始日期。")
        query = {"start": first.isoformat(), "end": last.isoformat(), "direction": direction}
        if after:
            query["after"] = after
        data = self.fruit_data("GET", "/api/fruit/statement", query)
        if "items" not in data or "income" not in data or "expense" not in data:
            raise CheckinError("服务端响应缺少账单明细或区间合计。")
        return data

    def cultivate(self):
        """提交今日耕种。无输入，返回是否新领取、余额和连续天数，金额单位为果果。"""
        data = self.fruit_data("POST", "/api/fruit/cultivation")
        if data.get("alreadyCultivated") is not True and data.get("succeeded") is not True:
            raise CheckinError(self.reason(200, data) if data.get("error") else "Hola 尚未确认耕种成功。")
        if data.get("balance") is None:
            raise CheckinError("耕种已确认，请刷新钱包查看余额。")
        return data

    def account(self):
        """读取签到绑定。返回与当前绑定账号对应的标量摘要，无单位。"""
        status, data = self.request("GET", "/api/checkin/binding")
        if status == 204:
            raise CheckinError("当前 Hola 账号尚未绑定签到服务。")
        if status != 200 or not (data or {}).get("applicationUserId"):
            raise CheckinError(self.reason(status, data))
        return sha256(data["applicationUserId"].encode("utf-8")).hexdigest()

    def quote(self, day, chosen_at=None):
        """试算一笔签到。day 为标量北京时间日期，chosen_at 为标量历史时间或 None。

        返回标量整数果果费用，服务拒绝时报告原因。
        """
        query = {"targetDate": day, "isMakeUp": "true" if chosen_at is not None else "false"}
        if chosen_at is not None:
            query["targetTime"] = chosen_at.strftime("%H:%M:%S")
        status, data = self.request("GET", "/api/checkin/quote", query=query)
        if status != 200 or not data or data.get("allowed") is not True:
            raise CheckinError(self.reason(status, data))
        if data.get("isMakeUp") is not (chosen_at is not None) or data.get("targetDate") != day:
            raise CheckinError("服务端报价的日期或签到类型与计划不同。")
        try:
            return int(data["fruitCost"])
        except (KeyError, TypeError, ValueError):
            raise CheckinError("服务端报价缺少可用的果果金额。") from None

    def calendar(self):
        """读取补签日历的打包费和同日上限。返回单个服务端对象，费用以果果计。"""
        status, data = self.request("GET", "/api/checkin/calendar")
        if status != 200 or not data:
            raise CheckinError(self.reason(status, data))
        return data


def ps_literal(value):
    """引用一个标量 PowerShell 字符串 value，返回无单位的单引号字面量。"""
    return "'" + str(value).replace("'", "''") + "'"


class WindowsScheduler:
    """登记和清理当前用户的 Windows 任务。"""

    def run_ps(self, script):
        """运行标量 PowerShell 命令串 script。成功时无返回值。"""
        setup = "$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"
        command = setup + "try {\n" + script + "\n} catch {\n[Console]::Error.WriteLine($_.Exception.Message)\nexit 1\n}"
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            result = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CheckinError(f"无法操作 Windows 任务计划程序（{type(exc).__name__}）。") from None
        if result.returncode:
            detail = " ".join(result.stderr.split())[:300]
            raise CheckinError(f"Windows 任务计划程序操作失败。{detail}")

    def task_action(self, worker):
        """生成任务动作。worker 为 N 个无量纲命令参数，返回一段 PowerShell 动作定义。"""
        executable = Path(sys.executable)
        if FROZEN:
            working_directory = executable.parent
        else:
            pythonw = executable.with_name("pythonw.exe")
            if pythonw.is_file():
                executable = pythonw
            working_directory = SCRIPT.parent
            worker = ["-B", str(SCRIPT), *worker]
        arguments = subprocess.list2cmdline(worker)
        return f"$action = New-ScheduledTaskAction -Execute {ps_literal(executable)} -Argument {ps_literal(arguments)} -WorkingDirectory {ps_literal(working_directory)}"

    def register(self, row, revision, run_at):
        """登记一次触发。row 为一条计划，revision 为无量纲版本号，run_at 为 UTC+8 标量触发时间。

        成功时无返回值。
        """
        boundary = run_at.isoformat(timespec="seconds")
        expires = (job_time(row, "window_end") + SECOND).isoformat(timespec="seconds")
        name = f"HolaCheckin-{row['id']}-{revision}"
        action = self.task_action(["_run", row["id"], str(revision)])
        self.run_ps(f"""
$trigger = New-ScheduledTaskTrigger -Once -At ([DateTimeOffset]::Parse({ps_literal(boundary)}).LocalDateTime)
$trigger.StartBoundary = {ps_literal(boundary)}
$trigger.EndBoundary = {ps_literal(expires)}
{action}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -DeleteExpiredTaskAfter (New-TimeSpan -Days 1)
Register-ScheduledTask -TaskName {ps_literal(name)} -Trigger $trigger -Action $action -Principal $principal -Settings $settings -Force | Out-Null
""")

    def remove(self, row):
        """移除一条计划 row 所属版本的一次性任务。成功时无返回值。"""
        name = f"HolaCheckin-{row['id']}-{row['revision']}"
        self.remove_task(name)

    def remove_task(self, name):
        """移除任务 name。name 为无量纲标量任务名称，无返回值。"""
        self.run_ps(f"""
$task = Get-ScheduledTask -TaskName {ps_literal(name)} -ErrorAction SilentlyContinue
if ($task) {{ $task | Unregister-ScheduledTask -Confirm:$false }}
""")

    def remove_many(self, rows):
        """用一次系统调用移除 N 条计划 rows 各自版本的一次性任务。成功时无返回值。"""
        names = ", ".join(ps_literal(f"HolaCheckin-{row['id']}-{row['revision']}") for row in rows)
        if not names:
            return
        self.run_ps(f"""
$tasks = @(Get-ScheduledTask -TaskName @({names}) -ErrorAction SilentlyContinue)
if ($tasks.Count) {{ $tasks | Unregister-ScheduledTask -Confirm:$false }}
""")

    def register_farm(self):
        """登记本用户的农场后台任务。每分钟检查一次到期时间，无输入，无返回值。"""
        action = self.task_action(["_farm-run"])
        self.run_ps(f"""
{action}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$interval = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Minutes 1)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName {ps_literal(FARM_TASK)} -Trigger @($interval, $logon) -Action $action -Principal $principal -Settings $settings -Force | Out-Null
""")


def load_farm_settings():
    """读取当前 Windows 用户的农场设置。无输入，返回按站点和账号分组的无量纲状态字典。"""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_PREFERENCES) as key:
            return json.loads(winreg.QueryValueEx(key, "FarmState")[0])
    except FileNotFoundError:
        return {"active": None, "accounts": {}}


def save_farm_settings(settings):
    """保存农场设置。settings 为各账号的状态字典，含秒级调度时间和一笔待核对请求，无返回值。"""
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "FarmState", 0, winreg.REG_SZ, json.dumps(settings, ensure_ascii=False))


@contextmanager
def farm_lock():
    """串行处理当前 Windows 用户的农场操作。无输入，成功时进入临界区，无返回值。"""
    from ctypes import WinDLL, WinError, get_last_error
    from ctypes import wintypes

    system = WinDLL("kernel32", use_last_error=True)
    system.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    system.CreateMutexW.restype = wintypes.HANDLE
    system.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    system.WaitForSingleObject.restype = wintypes.DWORD
    system.ReleaseMutex.argtypes = system.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = system.CreateMutexW(None, False, "Global\\" + FARM_TASK)
    if not handle:
        raise WinError(get_last_error())
    try:
        result = system.WaitForSingleObject(handle, 0)
        if result == 258:
            raise CheckinError("农场正在处理上一轮操作，请稍后再试。")
        if result not in (0, 128):  # 上一进程异常退出时，接管互斥锁并核对其请求。
            raise WinError(get_last_error())
        try:
            yield
        finally:
            system.ReleaseMutex(handle)
    finally:
        system.CloseHandle(handle)


def farm_time(value):
    """将可空 UTC 时间字符串 value 转为 Unix 时间戳，返回标量秒数，空值为 0。"""
    return datetime.fromisoformat(value).timestamp() if value else 0


def farm_enabled(config):
    """判断是否需要农场后台任务。config 为单个账号的设置字典，返回无量纲布尔值。"""
    return config["mode"] != "off" or config["feed"] or config["steal"]


def farm_feed_offer(snapshot):
    """计算单次喂食的可用性。snapshot 为农场快照，返回含狗等级、守护时间和果果价格的字典。"""
    rules = snapshot["rules"]
    level = int(snapshot["dogLevel"])
    until = snapshot["dogFedUntilUtc"]
    price = int(rules["dogFoodPrice"])
    remaining = farm_time(until) - farm_time(snapshot["serverUtc"])
    if level == 0:
        reason = "请先在果果农场领养看门狗。"
    elif remaining >= int(rules["dogMaxHours"]) * 3600:
        reason = "看门狗守护时长已满。"
    elif int(snapshot["balance"] or 0) < price:
        reason = "果果余额不足以购买狗粮。"
    else:
        reason = ""
    return {"action": "FeedDog", "level": level, "until": until, "price": price, "reason": reason}


def farm_land_offer(snapshot, plot):
    """读取地块的开垦或升一级条件。snapshot 为农场快照，plot 为单地块，返回费用为果果的字典或 None。"""
    slot, soil = int(plot["slot"]), int(plot["soilLevel"])
    if plot["unlocked"]:
        action = "UpgradeSoil"
        target = soil + 1
        rule = next((item for item in snapshot["rules"]["soils"] if int(item["level"]) == target), None)
    else:
        action = "Expand"
        target = 1
        rule = next((item for item in snapshot["rules"]["expansions"] if int(item["slot"]) == slot and item["enabled"]), None)
    if rule is None:
        return None
    price, level = int(rule["price"]), int(rule["requiredLevel"])
    reason = ""
    if int(snapshot["level"]) < level:
        reason = f"需要农场 {level} 级。"
    elif int(snapshot["balance"] or 0) < price:
        reason = "果果余额不足。"
    return {"action": action, "slot": slot, "soil": soil, "target": target, "price": price, "level": level, "reason": reason}


def read_farm(api, resource="", query=None, *, neighbor=False):
    """读取农场资源。api 为账号客户端，resource 为资源名，query 为查询映射，neighbor 为串门标志。

    返回单个 JSON 数据字典，串门失效时返回 None。
    """
    status, data = api.request("GET", FARM_ROOT + resource, query=query)
    if neighbor and status in (400, 403, 404):
        return None
    if status == 429:
        raise FarmRateLimited(api.reason(status, data))
    if status != 200:
        raise CheckinError(api.reason(status, data))
    if data is None:
        raise CheckinError("服务端响应缺少农场数据。")
    return data


def query_neighbor_farm(origin, *, search="", page=1, owner_id=None):
    """查询邻居列表或地块。origin 为站点地址，search 为关键词，page 为无量纲页码，owner_id 为邻居编号。

    返回单页邻居列表或单个邻居农场快照，时间由服务端以 UTC 给出。
    """
    api = HolaApi(origin, module="farm")
    if owner_id is None:
        return read_farm(api, "neighbors", {"search": search, "page": page})
    snapshot = read_farm(api, query={"ownerId": owner_id}, neighbor=True)
    if not snapshot or not snapshot["opened"] or snapshot["isOwner"]:
        raise CheckinError("该邻居的农场目前无法查看。")
    return snapshot


class Farm:
    """在同一个账号的农场快照、设置及操作回执上运行业务逻辑。"""

    def __init__(self, api, settings):
        """api 为当前账号客户端，settings 为用户级农场状态字典。初始化无返回值。"""
        self.api = api
        self.settings = settings
        self.rate_limited = False
        self.refresh()
        self.account = sha256(f"{api.origin}\n{self.snapshot['ownerId']}".encode("utf-8")).hexdigest()
        self.state = settings["accounts"].setdefault(self.account, {})
        self.config = {**FARM_DEFAULTS, **self.state.get("config", {})}
        self.messages = []
        self.wake_times = []

    def read(self, resource="", query=None, *, neighbor=False):
        """读农场接口。resource 为资源名，query 为可选查询映射，neighbor 为串门标志。返回 JSON 字典或 None。"""
        try:
            return read_farm(self.api, resource, query, neighbor=neighbor)
        except FarmRateLimited:
            self.rate_limited = True
            raise

    def refresh(self):
        """刷新自家农场及服务器时钟偏移（秒）。无输入，无返回值。"""
        self.snapshot = self.read()
        self.clock_offset = farm_time(self.snapshot["serverUtc"]) - epoch_now()

    def view(self):
        """返回界面使用的单个状态字典，含快照、配置、是否待核对及下次检查的 Unix 秒数。"""
        return {
            "account": self.account, "snapshot": self.snapshot, "config": self.config,
            "status": self.state.get("status", ""), "nextRun": self.state.get("nextRun", 0),
            "pending": bool(self.state.get("pending")), "active": self.settings["active"] == self.account,
        }

    def require_open(self):
        """根据服务器状态确认当前农场可写。无输入，无返回值。"""
        if not self.snapshot["isOwner"] or not self.snapshot["opened"]:
            raise CheckinError("请先在 Hola 网页开通自家果果农场。")
        rules = self.snapshot["rules"]
        if not rules["enabled"] or rules["readOnly"]:
            raise CheckinError("果果农场当前暂停操作。")

    def save(self):
        """保存当前设置及事务进度。无输入，无返回值。"""
        save_farm_settings(self.settings)

    def inventory(self):
        """分页读取仓库。无输入，返回种子批次列表和自种收成分组映射，价格单位为果果。"""
        seeds, groups = [], {}
        page = 1
        while True:
            data = self.read("inventory", {"page": page})
            if int(data["page"]) != page:
                break
            seeds.extend(data["seeds"])
            for group in data.get("produceGroups", []):
                if not group["stolen"]:
                    crop = group["crop"]
                    groups[f"{int(crop['unitPrice'])}:{crop['code']}"] = group
            total = max(int(data["seedTotal"]), int(data.get("produceGroupTotal", 0)))
            if page * 30 >= total:
                break
            page += 1
        return seeds, groups

    def send(self, action, *, feature="", guard=None, credit=None, **fields):
        """提交农场动作。action、feature 为无量纲动作与功能名，guard 为当前条件，credit 为待售数量记录。

        fields 为 OpenAPI 字段映射。返回单个操作回执，价格单位为果果，数量以动作为准。
        """
        if self.state.get("pending"):
            raise CheckinError("上次农场操作待核对。")
        body = json.dumps({
            "operationId": uuid4().hex, "version": self.snapshot["version"],
            "action": action, "slots": [], "itemIds": [], **fields,
        }, separators=(",", ":"), ensure_ascii=False)
        self.state["pending"] = {
            "body": body, "feature": feature, "guard": guard, "credit": credit,
            "mode": self.config["mode"], "crop": self.config["crop"],
        }
        # 先保存带幂等编号的完整请求，进程退出后也可按原请求核对。
        self.save()
        return self.apply_pending()

    def apply_pending(self, retry=False):
        """提交已保存的请求。retry 为无量纲核对标志，返回单个服务端回执，价格单位为果果。"""
        pending = self.state["pending"]
        try:
            status, result = self.api.request("POST", FARM_ROOT + "commands", body=pending["body"])
        except CheckinError as exc:
            raise CheckinError(f"农场操作待核对。{exc}") from None
        if status == 429:
            self.rate_limited = True
        if (status in (408, 409, 429) or status >= 500 or (retry and status in (401, 403))
                or (status == 200 and (result or {}).get("succeeded") is None)):
            raise CheckinError(f"农场操作待核对。{self.api.reason(status, result)}")
        del self.state["pending"]
        if status != 200:
            self.save()
            raise CheckinError(self.api.reason(status, result))
        if result["succeeded"]:
            if "balance" in result:
                self.snapshot["balance"] = result["balance"]
            credit = pending["credit"]
            if credit:
                sales = self.state.setdefault("sales", {})
                key = credit["key"]
                if credit["change"] == "add":
                    credit["quantity"] += int(result.get("quantity", 0))
                    sales[key] = {k: credit[k] for k in ("crop", "price", "keep", "quantity")}
                else:
                    sales[key]["quantity"] -= credit["quantity"]
                    if sales[key]["quantity"] <= 0:
                        del sales[key]
        if result.get("caught"):
            cooldown = int(self.snapshot["rules"]["catchCooldownMinutes"]) * 60
            self.state["stealCooldown"] = epoch_now() + self.clock_offset + cooldown
        message = str(result.get("message", "")).replace(self.api.token, "[令牌]")[:180]
        if message:
            self.messages.append(message)
        self.save()
        return result

    def offer(self, action, slot=None):
        """读取一次手动操作报价。action 为农场动作名，slot 为单个地块编号，返回报价字典或 None。"""
        if action == "FeedDog":
            result = farm_feed_offer(self.snapshot)
        else:
            plot = next((plot for plot in self.snapshot["plots"] if int(plot["slot"]) == slot), None)
            result = farm_land_offer(self.snapshot, plot) if plot else None
        if result:
            result["version"] = str(self.snapshot["version"])
        return result

    def manual(self, expected):
        """执行一次已确认的手动喂食或土地操作。expected 含单笔报价和地块条件，费用单位为果果，无返回值。"""
        self.require_open()
        current = self.offer(expected["action"], expected.get("slot"))
        if current != expected or current.get("reason"):
            raise CheckinError("操作条件已变化，请刷新农场后重新确认。")
        self.send(current["action"], guard=current, slots=[current["slot"]] if "slot" in current else [])
        self.refresh()

    def sale_quantity(self, sale, groups):
        """计算可售量。sale 为一组收成额度，groups 为自种库存组，返回标量作物个数。"""
        group = groups.get(f"{sale['price']}:{sale['crop']}", {})
        current = int(group.get("quantity", 0))
        reserved = int(group.get("reservedQuantity", 0))
        return max(0, min(100, sale["quantity"], current - max(sale["keep"], reserved)))

    def reconcile(self, automatic=False):
        """读取当前条件后核对原请求。automatic 为无量纲后台标志，返回是否可继续的布尔值。"""
        pending = self.state.get("pending")
        if not pending:
            return True
        self.require_open()
        body, guard = json.loads(pending["body"]), pending["guard"]
        feature, action = pending["feature"], body["action"]
        if automatic and (
            (feature == "own" and (self.config["mode"], self.config["crop"]) != (pending["mode"], pending["crop"]))
            or (feature in {"feed", "steal"} and not self.config[feature])
        ):
            self.messages.append("有待核对的操作，请在果果农场页核对。")
            return False

        same = True
        if not feature or feature == "feed":
            same = self.offer(action, guard.get("slot")) == guard
        elif action == "Harvest":
            # 已清空的原地块可以核对回执，进入新一季的地块不能再次提交旧操作。
            same = all(plot["seasonId"] in (None, guard[str(plot["slot"])])
                       for plot in self.snapshot["plots"] if str(plot["slot"]) in guard)
        elif action == "Steal":
            neighbor = self.read(query={"ownerId": body["targetUserId"]}, neighbor=True)
            same = bool(neighbor and any(int(plot["slot"]) == body["slots"][0] and plot["seasonId"] == guard
                                         and plot["canSteal"] for plot in neighbor["plots"]))
        elif action == "Sell":
            _, groups = self.inventory()
            credit = pending["credit"]
            sale = self.state["sales"][credit["key"]]
            same = self.sale_quantity(sale, groups) >= body["quantity"]
            if not same:
                sale["quantity"] = max(0, sale["quantity"] - body["quantity"])
                if not sale["quantity"]:
                    del self.state["sales"][credit["key"]]
        if same and automatic and not feature:
            self.messages.append("有待核对的手动操作，请在果果农场页核对。")
            return False
        if same:
            self.apply_pending(retry=True)
            self.refresh()
        else:
            del self.state["pending"]
            self.messages.append("服务器状态已变化，请查看当前农场结果。")
            self.save()
        return True

    def harvest(self):
        """收获已成熟地块。无输入，指定作物只按本轮的自种收成登记待售量，无返回值。"""
        now = farm_time(self.snapshot["serverUtc"])
        ready = [plot for plot in self.snapshot["plots"]
                 if plot["crop"] and plot["matureUtc"] and farm_time(plot["matureUtc"]) <= now]
        if not ready:
            return
        groups = defaultdict(list)
        for plot in ready:
            crop = plot["crop"]
            sale = self.config["mode"] == "crop" and crop["code"] == self.config["crop"]
            key = (crop["code"], int(crop["unitPrice"])) if sale else None
            groups[key].append(plot)
        _, inventory = self.inventory() if any(key is not None for key in groups) else ([], {})
        for sale_key, plots in groups.items():
            credit = None
            if sale_key:
                crop, price = sale_key
                key = f"{price}:{crop}"
                before = int(inventory.get(key, {}).get("quantity", 0))
                old = self.state.get("sales", {}).get(key, {})
                quantity = min(old.get("quantity", 0), max(0, before - old.get("keep", 0)))
                # 只售本模式确认收到的作物，保留该分组原有库存。
                credit = {"change": "add", "key": key, "crop": crop, "price": price, "keep": before - quantity, "quantity": quantity}
            self.send("Harvest", feature="own", credit=credit,
                      guard={str(plot["slot"]): plot["seasonId"] for plot in plots},
                      slots=[int(plot["slot"]) for plot in plots])
        self.refresh()

    def sell(self):
        """售卖当前指定作物的待售收成。无输入，无返回值。"""
        sales = self.state.get("sales", {})
        if not any(sale["crop"] == self.config["crop"] for sale in sales.values()):
            return
        _, groups = self.inventory()
        for key, sale in list(sales.items()):
            if sale["crop"] != self.config["crop"]:
                continue
            group = groups.get(key, {})
            sale["quantity"] = min(sale["quantity"], max(0, int(group.get("quantity", 0)) - sale["keep"]))
            if not sale["quantity"]:
                del sales[key]
                continue
            while (quantity := self.sale_quantity(sale, groups)) > 0:
                result = self.send(
                    "Sell", feature="own", credit={"key": key, "quantity": quantity, "change": "subtract"},
                    saleGroup={"cropCode": sale["crop"], "unitPrice": sale["price"], "stolen": False, "all": False},
                    expectedSale={"quantity": quantity, "amount": quantity * sale["price"]},
                    preserveOrderProduce=True, quantity=quantity,
                )
                if not result["succeeded"]:
                    break
                group["quantity"] = int(group["quantity"]) - quantity

    def planted(self):
        """汇总各品种在种作物的预计净产量。无输入，返回品种到作物个数的映射。"""
        counts = Counter()
        for plot in self.snapshot["plots"]:
            if plot["crop"]:
                counts[plot["crop"]["code"]] += max(0, int(plot["yield"]) - int(plot["stolen"]))
        return counts

    def can_plant(self, crop):
        """判断作物解锁情况。crop 为单条作物规则，返回无量纲布尔值。"""
        return crop["enabled"] and int(crop["requiredLevel"]) <= int(self.snapshot["level"])

    def can_buy(self, crop):
        """判断作物是否可在商店购买。crop 为单条作物规则，返回无量纲布尔值。"""
        return self.snapshot["rules"]["purchasesEnabled"] and not (crop["orderOnly"] or crop.get("shopGift"))

    def order_needs(self):
        """刷新、接单和交付后计算播种需求。无输入，返回 N 对（作物规则，缺少的作物个数）。"""
        board = self.read("orders")
        if not board["enabled"]:
            self.messages.append("当前农场订单板未开放。")
            return []
        if board["needsRefresh"]:
            self.send("PrepareOrders", feature="own", version=board["version"])
            board = self.read("orders")
        rejected = set()
        growing = self.planted()
        for _ in range(max(1, int(board["slots"])) * 2):
            active = [order for order in board["items"] if order["acceptedUtc"] and not order["completedUtc"]]
            target = next((order for order in active if order["canDeliver"] and order["id"] not in rejected), None)
            action = "DeliverOrder"
            if target is None:
                if active:
                    break
                offers = [order for order in board["items"] if order["status"].lower() == "available" and order["id"] not in rejected]
                if not offers:
                    break
                seeds, _ = self.inventory()
                stocked = {batch["crop"]["code"] for batch in seeds if int(batch["quantity"]) > 0}
                available = []
                for order in offers:
                    missing = [item["crop"] for item in order["items"]
                               if int(item["owned"]) + growing[item["crop"]["code"]] < int(item["quantity"])]
                    if all(self.can_plant(crop) and (
                        crop["code"] in stocked or (self.can_buy(crop) and int(crop["seedPrice"]) <= int(self.snapshot["balance"]))
                    ) for crop in missing):
                        available.append((len(missing), int(order["slot"]), order))
                if not available:
                    self.messages.append("当前订单需要尚未解锁或暂时无法取得的种子。")
                    break
                target = min(available, key=lambda item: item[:2])[2]
                action = "AcceptOrder"
            result = self.send(action, feature="own", version=board["version"], itemId=target["id"])
            if not result["succeeded"]:
                rejected.add(target["id"])
            elif action == "DeliverOrder":
                self.refresh()  # 新获得的经验可能解锁下一单所需的种子。
            board = self.read("orders")  # 交付后重新核对库存和新订单。
        self.wake_times.append(farm_time(board["nextRefreshUtc"]))
        active = sorted(
            (order for order in board["items"] if order["acceptedUtc"] and not order["completedUtc"]),
            key=lambda order: (farm_time(order["acceptedUtc"]), int(order["slot"])),
        )
        stock = Counter()
        for order in active:
            for item in order["items"]:
                code = item["crop"]["code"]
                stock[code] = max(stock[code], int(item["owned"]))
        stock.update(growing)
        missing, crops = Counter(), {}
        for order in active:
            for item in order["items"]:
                crop = item["crop"]
                code, quantity = crop["code"], int(item["quantity"])
                from_stock = min(stock[code], quantity)
                stock[code] -= from_stock
                if from_stock < quantity:
                    missing[code] += quantity - from_stock
                    crops[code] = crop
        return [(crops[code], quantity) for code, quantity in missing.items()]

    def planting_slots(self, crop, plots, count, need, tutorial=False):
        """选择播种地块。crop 为作物规则，plots 为可用地块，count 为种子包数，need 为缺少的作物个数。

        tutorial 表示新手种子。返回（地块编号列表，预计作物个数）。
        """
        rules = self.snapshot["rules"]
        soils = {int(item["level"]): int(item["yieldPercent"]) for item in rules["soils"]}
        base = int(rules["tutorialYield"] if tutorial else crop["yield"])
        cap = int(crop["maxRewardYield"])
        slots, total = [], 0
        for plot in plots[:count]:
            estimate = base * (100 + soils.get(int(plot["soilLevel"]), 0)) // 100
            total += min(estimate, cap) if cap else estimate
            slots.append(int(plot["slot"]))
            if need is not None and total >= need:
                break
        return slots, total

    def plant(self, needs):
        """用空地满足播种需求。needs 为 N 对（作物规则，缺少的作物个数或 None 表示补满），无返回值。"""
        free = [plot for plot in self.snapshot["plots"] if plot["unlocked"] and not plot["crop"]]
        if not free or not needs:
            return
        seeds, _ = self.inventory()
        for crop, need in needs:
            if not free:
                break
            if not self.can_plant(crop):
                self.messages.append(f"{crop['name']}当前尚未解锁。")
                continue
            code = crop["code"]
            batches = [batch for batch in seeds if batch["crop"]["code"] == code and int(batch["quantity"]) > 0]
            blocked = False
            for batch in batches:
                if not free or (need is not None and need <= 0):
                    break
                slots, estimate = self.planting_slots(batch["crop"], free, int(batch["quantity"]), need, batch["tutorial"])
                planted = self.send("Plant", feature="own", itemId=batch["id"], slots=slots)
                if not planted["succeeded"]:
                    blocked = True
                    break
                free = free[len(slots):]
                if need is not None:
                    need -= estimate
            if not free or blocked or (need is not None and need <= 0):
                continue
            if not self.can_buy(crop):
                self.messages.append(f"{crop['name']}当前种子不足。")
                continue
            price = int(crop["seedPrice"])
            affordable = int(self.snapshot["balance"]) // price if price else len(free)
            slots, _ = self.planting_slots(crop, free, affordable, need)
            if not slots:
                self.messages.append(f"果果余额不足以购买{crop['name']}种子。")
                continue
            purchased = self.send("BuySeeds", feature="own", cropCode=code, quantity=len(slots))
            if not purchased["succeeded"]:
                continue
            batch_id = purchased.get("seedBatchId")
            if not batch_id:
                fresh, _ = self.inventory()
                batch_id = next((batch["id"] for batch in fresh if batch["crop"]["code"] == code
                                 and int(batch["quantity"]) >= len(slots)), None)
            if batch_id and self.send("Plant", feature="own", itemId=batch_id, slots=slots)["succeeded"]:
                free = free[len(slots):]

    def own_crops(self):
        """按当前模式收获并完成交付或出售，再播种。无输入，无返回值。"""
        self.harvest()
        if self.config["mode"] == "orders":
            needs = self.order_needs()
        else:
            self.sell()
            needs = [(crop, None) for crop in self.snapshot["rules"]["crops"] if crop["code"] == self.config["crop"]]
        self.plant(needs)
        self.refresh()

    def auto_feed(self):
        """看门狗的守护期结束后购粮喂食一次。无输入，无返回值。"""
        offer = self.offer("FeedDog")
        until = farm_time(offer["until"])
        if until > farm_time(self.snapshot["serverUtc"]):
            self.wake_times.append(until)
        elif offer["reason"]:
            self.messages.append(offer["reason"])
        else:
            self.send("FeedDog", feature="feed", guard=offer)
            self.refresh()
            self.wake_times.append(farm_time(self.snapshot["dogFedUntilUtc"]))

    def neighbor_due(self, neighbor, now, attempted):
        """计算邻居下次检查时间。neighbor 为农场快照，now 为服务器 Unix 秒数，attempted 为本轮地块编号集。

        返回 Unix 秒数，包含作物成熟和采摘保护结束时刻。
        """
        times = [now + FARM_RECHECK_SECONDS]
        for plot in neighbor["plots"]:
            if not plot["crop"] or plot["attempted"] or int(plot["slot"]) in attempted:
                continue
            available = max(farm_time(plot["matureUtc"]), farm_time(plot["protectedUntilUtc"]),
                            farm_time(neighbor["protectionUntilUtc"]))
            if available > now:
                times.append(available)
            elif plot["canSteal"]:
                times.append(now + 60)
        return min(times)

    def neighbor_harvest(self):
        """按页发现可访问的邻居，在成熟和保护结束时复查可采状态。无输入，无返回值。"""
        rules = self.snapshot["rules"]
        now = farm_time(self.snapshot["serverUtc"])
        if not rules["theftEnabled"] or int(self.snapshot["level"]) < int(rules["theftMinLevel"]):
            return
        if self.state.get("stealCooldown", 0) > now:
            self.wake_times.append(self.state["stealCooldown"])
            return
        remaining = int(rules["theftDailyAttempts"]) - int(self.snapshot["dailyTheftAttempts"])
        if remaining <= 0 or int(self.snapshot["dailyTheftValue"]) >= int(rules["theftDailyValue"]):
            return
        targets = self.state.setdefault("neighbors", {})
        scan_at = self.state.get("scanAt", 0)
        if scan_at <= now:
            page = self.read("neighbors", {"page": self.state.get("neighborPage", 1)})
            for item in page["items"]:
                if item["userId"] != self.snapshot["ownerId"]:
                    targets.setdefault(item["userId"], now)
            last = int(page["page"]) * 20 >= int(page["total"])
            self.state["neighborPage"] = 1 if last else int(page["page"]) + 1
            scan_at = self.state["scanAt"] = now + (FARM_RECHECK_SECONDS if last else 60)
        self.wake_times.append(scan_at)

        deadline = monotonic() + 35
        for owner in sorted(targets, key=targets.get)[:20]:
            if targets[owner] > now or monotonic() >= deadline or remaining <= 0:
                break
            attempted = set()
            while True:
                neighbor = self.read(query={"ownerId": owner}, neighbor=True)
                if not neighbor or not neighbor["opened"] or neighbor["isOwner"]:
                    del targets[owner]
                    break
                targets[owner] = self.neighbor_due(neighbor, now, attempted)
                candidates = [
                    plot for plot in neighbor["plots"] if plot["canSteal"] and int(plot["slot"]) not in attempted
                    and not plot["attempted"] and int(plot.get("stealableQuantity", 1)) > 0
                ]
                if not candidates or monotonic() >= deadline or remaining <= 0:
                    break
                target = candidates[0]
                slot = int(target["slot"])
                result = self.send("Steal", feature="steal", guard=target["seasonId"], version=neighbor["version"],
                                   targetUserId=owner, slots=[slot], expectedCatchPercent=int(neighbor["dogCatchPercent"]))
                attempted.add(slot)
                if result.get("caught"):
                    self.wake_times.append(self.state["stealCooldown"])
                    return
                if not result["succeeded"]:
                    break
                remaining -= 1
        self.wake_times.extend(targets.values())

    def record_status(self):
        """保存当前轮简要结果。无输入，无返回值。"""
        if self.messages:
            self.state["status"] = " · ".join(dict.fromkeys(self.messages))[:480]
        self.save()

    def run(self):
        """处理一轮已启用的自动任务并计算下次检查。无输入，无返回值。"""
        actions = []
        if self.config["mode"] != "off":
            actions.append(self.own_crops)
        if self.config["feed"]:
            actions.append(self.auto_feed)
        if self.config["steal"]:
            actions.append(self.neighbor_harvest)
        try:
            self.require_open()
            allowed = self.reconcile(automatic=True)
            for action in actions if allowed else ():
                try:
                    action()
                except CheckinError as exc:
                    self.messages.append(str(exc))
                    if self.state.get("pending") or self.rate_limited:
                        break
        except CheckinError as exc:
            self.messages.append(str(exc))
        now = epoch_now() + self.clock_offset
        if self.config["mode"] != "off":
            for plot in self.snapshot["plots"]:
                if plot["matureUtc"]:
                    due = farm_time(plot["matureUtc"])
                    self.wake_times.append(due if due > now else now + 60)
        delay = min([FARM_RECHECK_SECONDS, *(max(15, due - now) for due in self.wake_times if due)])
        if self.rate_limited:
            delay = FARM_RECHECK_SECONDS
        elif self.state.get("pending"):
            delay = 60
        self.state["nextRun"] = epoch_now() + delay
        if not self.messages:
            self.messages.append("本轮检查完成。")
        self.record_status()


def operate_farm(command, *, account=None, config=None, expected=None):
    """执行农场命令。command 为动作名，account 为账号摘要，config 为设置，expected 为含果果价格的手动报价。

    返回界面状态字典，后台任务无返回值。
    """
    with farm_lock():
        settings = load_farm_settings()
        active = settings["active"]
        accounts = settings["accounts"]
        scheduler = WindowsScheduler()
        worker = command == "_farm-run"
        if worker:
            if active is None or accounts[active].get("nextRun", 0) > epoch_now():
                return None
        if command == "farm-settings" and not farm_enabled(config):
            # 停用在本地生效，服务暂时不可用时也能停止自动操作。
            state = accounts.setdefault(account, {})
            state.update(config=config, nextRun=0, status="已暂停全部农场自动操作。")
            if active == account:
                settings["active"] = None
            save_farm_settings(settings)
            if active == account:
                scheduler.remove_task(FARM_TASK)
            return {"account": account, "config": config, "status": state["status"], "snapshot": None,
                    "active": False, "nextRun": 0, "pending": bool(state.get("pending"))}
        try:
            api = HolaApi(origin_setting(), module="farm")
            if worker and api.origin != accounts[active]["origin"]:
                raise CheckinError("站点已切换，请在当前农场重新保存自动设置。")
            farm = Farm(api, settings)
            if worker and farm.account != active:
                raise CheckinError("Hola 账号已切换，请在当前农场重新保存自动设置。")
            if account and farm.account != account:
                raise CheckinError("当前账号已变化，请重新读取果果农场。")
            if worker or command == "farm-once":
                if active != farm.account or not farm_enabled(farm.config):
                    raise CheckinError("请先保存要启用的农场自动设置。")
                farm.run()
            elif command == "farm-settings":
                farm.require_open()
                if config["mode"] == "crop" and not any(
                    crop["code"] == config["crop"] and crop["enabled"] for crop in farm.snapshot["rules"]["crops"]
                ):
                    raise CheckinError("请选择当前农场可用的指定作物。")
                scheduler.register_farm()
                farm.config = config
                farm.state.update(config=config, origin=api.origin, nextRun=epoch_now(),
                                  status="已保存，将在下一次后台触发时检查农场。")
                settings["active"] = farm.account
                farm.save()
            elif command in {"farm-feed", "farm-land", "farm-reconcile"}:
                try:
                    if command == "farm-reconcile":
                        farm.reconcile()
                    else:
                        farm.manual(expected)
                except CheckinError as exc:
                    farm.messages.append(str(exc))
                farm.record_status()
            return None if worker else farm.view()
        except (CheckinError, KeyError, TypeError, ValueError, OSError) as exc:
            if not worker:
                raise
            accounts[active].update(nextRun=epoch_now() + FARM_RECHECK_SECONDS, status=str(exc)[:480])
            save_farm_settings(settings)
            return None


class Checkin:
    """共用计划、费用确认、执行和异常恢复逻辑。"""

    def __init__(self, db, clock=beijing_now, api_factory=HolaApi, scheduler=None, on_update=None):
        """db 为单个库连接，clock 为 UTC+8 时间函数，api_factory 为接口工厂。

        scheduler 为调度器或 None，on_update 为可选的列表更新回调。初始化无返回值。
        """
        self.db = db
        self.clock = clock
        self.api_factory = api_factory
        self.scheduler = scheduler if scheduler is not None else WindowsScheduler()
        self.on_update = on_update

    def item(self, plan_id):
        """按无单位标量 plan_id 读取一条计划，返回记录映射。"""
        row = self.db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if row is None:
            raise CheckinError("找不到该计划。")
        return dict(row)

    def batch(self, batch_id):
        """按无单位标量 batch_id 读取补签明细，返回 N 条记录。"""
        rows = self.db.execute("SELECT * FROM plans WHERE batch_id = ? ORDER BY day, chosen_at", (batch_id,))
        return [dict(row) for row in rows]

    def listing(self):
        """返回 N 条可见计划。已过窗口的未执行正常签到在列表中显示为已错过。"""
        now = self.clock()
        rows = [dict(row) for row in self.db.execute(
            """SELECT rowid AS sequence, * FROM plans WHERE state<>'cancelled'
               ORDER BY day DESC, chosen_at, rowid"""
        )]
        for row in rows:
            if row["state"] in {"draft", "scheduled"} and now >= job_time(row, "window_end") + SECOND:
                row.update(state="missed", detail="签到窗口已结束。")
        return rows

    def publish(self):
        """推送当前计划列表给界面。无输入，无返回值。"""
        if self.on_update is not None:
            self.on_update(self.listing())

    def save_normal(self, days, start, end, max_cost, edit_id=None, slot=None, evening_start=None, evening_end=None):
        """为 N 个日期保存早晚计划，或编辑单条。days 为日期序列，四个起止参数为秒级时间串。

        max_cost 为每次整数果果上限，edit_id 为标量计划编号或 None，slot 为早晚标记或 None。
        返回保存的一至 2N 条记录。
        """
        now = self.clock()
        saved = []
        obsolete = []
        paired = evening_start is not None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                """UPDATE plans SET state='missed', detail='签到窗口已结束。'
                   WHERE state IN ('draft','scheduled') AND window_end < ?""",
                (now.isoformat(timespec="seconds"),),
            )
            previous = self.item(edit_id) if edit_id is not None else None
            if previous and previous["state"] not in {"draft", "scheduled"}:
                raise CheckinError("选择一条草稿或已排程的正常签到计划进行编辑。")
            if previous:
                slot = previous["slot"]
            for day in dict.fromkeys(date.fromisoformat(day).isoformat() for day in days):
                if date.fromisoformat(day) < now.date():
                    raise CheckinError(f"{day} 已经过去，请使用历史补签。")
                slots = date_windows(day, start, end, now, slot, evening_start, evening_end)
                for period, first, last in slots:
                    item = self.save_slot(day, period, first, last, max_cost, now, previous, paired)
                    saved.append(item)
                    if previous and previous["state"] == "scheduled" and item["revision"] != previous["revision"]:
                        obsolete.append(previous)
        for row in obsolete:
            self.remove_task(row)
        if obsolete:
            saved = [self.item(row["id"]) for row in saved]
        return saved

    def save_slot(self, day, slot, first, last, max_cost, now, previous, paired):
        """写入正常签到的单个时段。day 为日期，slot 为早晚标记，first、last、now 为 UTC+8 时间。

        max_cost 为单次果果上限，previous 为原记录或 None，paired 为无量纲早晚计划标志。
        返回一条计划记录，由调用方提交库事务。
        """
        start_text, end_text = first.isoformat(), last.isoformat()
        active = self.db.execute(
            """SELECT * FROM plans WHERE kind='normal' AND day=? AND slot=?
               AND state IN ('draft','scheduled','pending','succeeded')""", (day, slot),
        ).fetchone()
        same_window = previous and (start_text, end_text) == (
            previous["window_start"], previous["window_end"],
        )
        if same_window and max_cost == previous["max_cost"]:
            return previous
        if active and (not previous or active["id"] != previous["id"]):
            same = (start_text, end_text, max_cost) == (active["window_start"], active["window_end"], active["max_cost"])
            if previous is None and (same or (paired and active["state"] in {"pending", "succeeded"})):
                return dict(active)
            raise CheckinError(f"{day} 已有{SLOT_NAME[slot]}计划，请编辑原计划。")
        other = self.db.execute(
            """SELECT slot, window_start, window_end FROM plans WHERE kind='normal' AND day=? AND slot<>?
               AND state IN ('draft','scheduled','pending','succeeded')""", (day, slot),
        ).fetchone()
        if other and (end_text >= other["window_start"] if slot == "morning" else start_text <= other["window_end"]):
            raise CheckinError(f"{day} 的早晚时间段重叠或顺序颠倒。")
        expired = now.replace(microsecond=0) + SECOND > last
        state, detail = "draft", ""
        if expired and paired:
            state, detail = "missed", "保存计划时该时段已过。"
            existing = self.db.execute(
                """SELECT * FROM plans WHERE kind='normal' AND day=? AND slot=? AND state='missed'
                   AND window_start=? AND window_end=? ORDER BY rowid DESC LIMIT 1""",
                (day, slot, start_text, end_text),
            ).fetchone()
            if existing is not None:
                return dict(existing)
        chosen = previous["chosen_at"] if same_window else pick_time(first, last, now, makeup=expired and paired).isoformat()
        plan_id = previous["id"] if previous else str(uuid4())
        if previous:
            self.db.execute(
                """UPDATE plans SET day=?, window_start=?, window_end=?, chosen_at=?, max_cost=?,
                   state='draft', detail='', revision=revision+1 WHERE id=?""",
                (day, start_text, end_text, chosen, max_cost, plan_id),
            )
        else:
            self.db.execute(
                """INSERT INTO plans(id, kind, day, slot, window_start, window_end, chosen_at, state, max_cost, detail)
                   VALUES (?, 'normal', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (plan_id, day, slot, start_text, end_text, chosen, state, max_cost, detail),
            )
        return self.item(plan_id)

    def remove_task(self, row):
        """清理一条已作废版本的调度任务 row，并保留清理错误提示。无返回值。"""
        try:
            self.scheduler.remove(row)
        except CheckinError:
            with self.db:
                self.db.execute(
                    """UPDATE plans SET detail=? WHERE id=? AND revision=? AND state IN ('draft','scheduled','cancelled')""",
                    ("旧系统任务清理失败。旧版本触发时会跳过。", row["id"], row["revision"] + 1),
                )

    def redraw(self, plan_id, expected=None):
        """重抽单条 plan_id。expected 为可选的原计划版本号，二者均无单位。

        已排程的正常签到更新系统任务。未提交补签重新报价。返回更新后的记录。
        """
        row = self.item(plan_id)
        if expected is not None and row["revision"] != expected:
            raise CheckinError("计划已变更，请刷新列表后重抽。")
        if not can_redraw(row):
            raise CheckinError("请选择一条仍可重抽的计划。")
        first, last, old = (job_time(row, key) for key in ("window_start", "window_end", "chosen_at"))
        makeup = row["kind"] == "makeup"
        scheduled = row["state"] == "scheduled"
        if makeup:
            start, end = time_window(row["day"], first.time().isoformat(), last.time().isoformat(), self.clock(), makeup=True)
            chosen = pick_time(start, end, self.clock(), makeup=True, exclude=old)
            cost = self.checked_api(row).quote(row["day"], chosen)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.item(plan_id)
            if (current["revision"], current["state"]) != (row["revision"], row["state"]):
                raise CheckinError("计划已变更，请刷新列表后重抽。")
            revision = row["revision"] + 1
            if makeup:
                # 独立报价编号确保原批次的确认无法授权此行的新时刻。
                self.db.execute(
                    """UPDATE plans SET chosen_at=?, quoted_cost=?, batch_id=?, revision=?, state='quoted',
                       detail='已重新报价，请确认此笔补签费用。' WHERE id=?""",
                    (chosen.isoformat(), cost, str(uuid4()), revision, plan_id),
                )
            else:
                chosen = pick_time(first, last, self.clock(), exclude=old)
                try:
                    self.db.execute(
                        """UPDATE plans SET chosen_at=?, revision=?, state=?, quoted_cost=NULL, detail='' WHERE id=?""",
                        (chosen.isoformat(), revision, "scheduled" if scheduled else "draft", plan_id),
                    )
                except sqlite3.IntegrityError:
                    raise CheckinError("该日期和时段已有其他计划。") from None
                if scheduled:
                    new = self.item(plan_id)
                    try:
                        self.scheduler.register(new, revision, chosen)
                    except CheckinError:
                        try:
                            self.scheduler.remove(new)
                        except CheckinError:
                            pass  # 未登记成功的版本不会提交签到。
                        raise
        if scheduled:
            self.remove_task(row)
        return self.item(plan_id)

    def enable(self, plan_id, origin):
        """启用一个正常签到计划。plan_id、origin 为标量字符串。

        返回已登记的单条计划。
        """
        return self.enable_rows([self.item(plan_id)], origin)[0]

    def enable_day(self, day, origin, expected=None):
        """启用某日期的未过期草稿。day 和 origin 为标量字符串。

        expected 为可选的 N 对计划编号和版本。返回当日已启用的一至两条记录。
        """
        day = date.fromisoformat(day).isoformat()
        min_time = self.clock().replace(microsecond=0) + SECOND
        drafts = self.db.execute(
            """SELECT * FROM plans WHERE kind='normal' AND day=? AND state='draft' AND window_end>=?
               ORDER BY window_start""", (day, min_time.isoformat()),
        )
        rows = [dict(row) for row in drafts]
        if expected is not None and set(expected) != {(row["id"], row["revision"]) for row in rows}:
            raise CheckinError("当日草稿已变更，请刷新后确认启用。")
        return self.enable_rows(rows, origin)

    def enable_selected(self, plan_ids, origin, expected=None):
        """启用 N 个明确勾选的草稿编号。origin 为标量基址，expected 为可选版本。

        返回 N 条已启用记录。
        """
        rows = [self.item(plan_id) for plan_id in dict.fromkeys(plan_ids)]
        if expected is not None and set(expected) != {(row["id"], row["revision"]) for row in rows}:
            raise CheckinError("勾选的草稿已变更，请刷新后确认启用。")
        return self.enable_rows(rows, origin)

    def enable_rows(self, rows, origin):
        """登记 N 条草稿 rows。origin 为标量基址，返回 N 条启用记录。"""
        if not rows or any(row["state"] != "draft" for row in rows):
            raise CheckinError("请选择尚未过期的正常签到草稿。")
        api = self.api_factory(origin)
        account = api.account()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            attempted = []
            try:
                for row in rows:
                    current = self.item(row["id"])
                    if current["state"] != "draft" or current["revision"] != row["revision"]:
                        raise CheckinError("计划已变更，请刷新后重新启用。")
                    run_at = max(job_time(row, "chosen_at"), self.clock().replace(microsecond=0) + SECOND)
                    if run_at > job_time(row, "window_end"):
                        raise CheckinError(f"{SLOT_NAME[row['slot']]}窗口已结束或来不及登记。")
                    revision = row["revision"] + 1
                    self.db.execute(
                        """UPDATE plans SET state='scheduled', origin=?, account_key=?,
                           revision=?, detail='' WHERE id=?""",
                        (origin, account, revision, row["id"]),
                    )
                    # 登记第一项时，执行程序会等到本批事务提交才读到已启用状态。
                    attempted.append(dict(row, revision=revision))
                    self.scheduler.register(row, revision, run_at)
            except (CheckinError, sqlite3.Error):
                for row in attempted:
                    try:
                        self.scheduler.remove(row)
                    except CheckinError:
                        pass  # 未提交的版本触发时仍会跳过。
                raise
        return [self.item(row["id"]) for row in rows]

    def cancel(self, plan_id):
        """取消标量 plan_id 对应的计划或同批尚未提交的补签，返回受影响的 N 条记录。"""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.item(plan_id)
            if not can_cancel_plan(row):
                raise CheckinError("只有尚未提交的计划可以取消。")
            if row["kind"] == "makeup":
                self.db.execute(
                    """UPDATE plans SET state='cancelled' WHERE batch_id=?
                       AND (state IN ('quoted','approved') OR (state='price_changed' AND request_body IS NULL))""",
                    (row["batch_id"],),
                )
            else:
                self.db.execute(
                    "UPDATE plans SET state='cancelled', revision=revision+1 WHERE id=?", (plan_id,),
                )
        self.publish()
        if row["kind"] == "makeup":
            return self.batch(row["batch_id"])
        if row["state"] == "scheduled":
            self.remove_task(row)
        return [self.item(plan_id)]

    def cancel_selected(self, plan_ids):
        """取消 N 条明确勾选的未提交记录 plan_ids，返回更新后的记录。"""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = [self.item(plan_id) for plan_id in dict.fromkeys(plan_ids)]
            if not rows or any(not can_cancel_plan(row) for row in rows):
                raise CheckinError("勾选的计划已变化。请选择尚未提交的条目。")
            self.db.executemany(
                "UPDATE plans SET state='cancelled', revision=revision+1 WHERE id=?", [(row["id"],) for row in rows],
            )
        self.publish()
        for row in rows:
            if row["state"] == "scheduled":
                self.remove_task(row)
        return [self.item(row["id"]) for row in rows]

    def archive_finished(self):
        """把已签到的正常签到从当前排程移入历史排程，返回移入的 N 条记录。"""
        finished = [dict(row) for row in self.db.execute(
            """SELECT rowid AS sequence, * FROM plans
               WHERE kind='normal' AND state='succeeded' AND archived=0
               ORDER BY day DESC, chosen_at"""
        )]
        if not finished:
            return []
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("UPDATE plans SET archived=1 WHERE kind='normal' AND state='succeeded' AND archived=0")
        self.publish()
        try:
            self.scheduler.remove_many(finished)
        except CheckinError:
            pass  # 过期的一次性任务触发后由系统自行清理，不影响当前排程。
        return finished

    def preview_makeup(self, days, start, end, origin, slot=None, evening_start=None, evening_end=None):
        """预览 N 个历史日期的早晚时段。days 为日期序列，四个起止参数为秒级时间字符串。

        origin 为标量基址，slot 为早晚标记或 None。返回一至 2N 条报价。
        """
        now = self.clock()
        windows = []
        for day in dict.fromkeys(date.fromisoformat(day).isoformat() for day in days):
            slots = date_windows(day, start, end, now, slot, evening_start, evening_end, makeup=True)
            windows.extend(
                (day, period, first, last, pick_time(first, last, now, makeup=True), None)
                for period, first, last in slots
            )
        api = self.api_factory(origin)
        return self.save_makeup_quotes(windows, api, origin, api.account())

    def save_makeup_quotes(self, windows, api, origin, account):
        """为 N 个补签时段 windows 报价。每项含日期、早晚、秒级时段端点与时刻及原失败编号。

        api 为客户端，origin、account 为基址和账号摘要。
        返回 N 条待确认记录，quoted_cost 以果果计。
        """
        batch_id = str(uuid4())
        prices = []
        for day, period, first, last, chosen, original in windows:
            try:
                prices.append(api.quote(day, chosen))
            except CheckinError as exc:
                raise CheckinError(f"{day} {SLOT_NAME[period]}报价失败。{exc}") from None
        try:
            with self.db:
                self.db.executemany(
                    """INSERT INTO plans(id, batch_id, kind, day, slot, window_start, window_end, chosen_at,
                       state, quoted_cost, origin, account_key, retry_of)
                       VALUES (?, ?, 'makeup', ?, ?, ?, ?, ?, 'quoted', ?, ?, ?, ?)""",
                    [
                        (str(uuid4()), batch_id, day, period, first.isoformat(), last.isoformat(), chosen.isoformat(),
                         cost, origin, account, original)
                        for (day, period, first, last, chosen, original), cost in zip(windows, prices)
                    ],
                )
        except sqlite3.IntegrityError:
            raise CheckinError("其中一笔已有重新补签记录，请刷新列表查看。") from None
        return self.batch(batch_id)

    def preview_retry_makeup(self, plan_ids):
        """为 N 个已失败补签编号 plan_ids 保留原北京时间并重新报价，返回一批待确认的新记录。"""
        rows = [self.item(plan_id) for plan_id in dict.fromkeys(plan_ids)]
        if not rows or any(not can_retry_makeup(row) for row in rows):
            raise CheckinError("请选择已明确失败的补签。结果待核对的请求应使用「核对原请求」。")
        source = rows[0]
        settings = {(row["origin"], row["account_key"]) for row in rows}
        if len(settings) != 1:
            raise CheckinError("请分开处理不同站点或签到账号的失败记录。")
        originals = [row["retry_of"] or row["id"] for row in rows]
        if len(originals) != len(set(originals)):
            raise CheckinError("同一笔补签请选择一次失败记录。")
        for original in originals:
            existing = self.db.execute(
                f"SELECT state FROM plans WHERE retry_of=? AND {ACTIVE_MAKEUP_RETRY}", (original,),
            ).fetchone()
            if existing is not None:
                if existing["state"] == "succeeded":
                    raise CheckinError("有一笔补签已经重新补签成功。")
                raise CheckinError("有一笔补签已有待确认或待核对的重新补签记录。")
        windows = [
            (row["day"], row["slot"], job_time(row, "window_start"), job_time(row, "window_end"),
             job_time(row, "chosen_at"), original)
            for row, original in zip(rows, originals)
        ]
        api = self.checked_api(source)
        return self.save_makeup_quotes(windows, api, source["origin"], source["account_key"])

    def plan_api(self, row):
        """连接记录 row 的原站点。返回供此项计划使用的单个客户端对象。"""
        configured = origin_setting()
        if configured and urlsplit(configured)[:2] != urlsplit(row["origin"])[:2]:
            raise CheckinError("该计划使用另一站点。请先在「设置站点」切回计划的站点。")
        return self.api_factory(row["origin"])

    def checked_api(self, row):
        """按一条已授权计划 row 连接接口并核对绑定账号，返回单个客户端对象。"""
        api = self.plan_api(row)
        if api.account() != row["account_key"]:
            raise CheckinError("当前令牌的签到账号与计划确认时不同。")
        return api

    def makeup_selection(self, batch_id, plan_ids):
        """读取批次编号 batch_id 或 N 个编号 plan_ids，返回原选择与可提交的补签记录。编号均无单位。"""
        rows = self.batch(batch_id) if plan_ids is None else [self.item(plan_id) for plan_id in dict.fromkeys(plan_ids)]
        if not rows or any(row["kind"] != "makeup" or (batch_id and row["batch_id"] != batch_id) for row in rows):
            raise CheckinError("请选择补签预览中的条目。")
        ready = [row for row in rows if row["state"] in {"quoted", "approved"} and row["order_id"] is None]
        if plan_ids is not None and len(ready) != len(rows):
            raise CheckinError("选中的补签状态已变化，请重新选择待确认项。")
        if len({(row["origin"], row["account_key"]) for row in ready}) > 1:
            raise CheckinError("请分开提交不同站点或账号的补签。")
        return rows, sorted(ready, key=makeup_sort_key)

    def packing_fee(self, rows, api):
        """按 N 笔记录 rows 向客户端 api 读取打包费，返回标量整数果果。单笔沿用单笔接口。"""
        if len(rows) == 1:
            return 0
        calendar = api.calendar()
        try:
            limit = min(2, int(calendar["dailyLimit"]))
            fee = int(calendar["packingFees"][len(rows)])
        except (KeyError, IndexError, TypeError, ValueError):
            raise CheckinError("站点没有返回该笔数的打包费。请选择较少的记录重新核价。") from None
        if any(count > limit for count in Counter(row["day"] for row in rows).values()):
            raise CheckinError(f"同一日期在一张补签单中最多 {limit} 笔，请调整勾选。")
        return fee

    def makeup_quote(self, batch_id=None, plan_ids=None):
        """核算选中补签的费用。batch_id 为标量批次编号，plan_ids 为 N 个编号或 None。

        返回单项合计、打包费和总额，金额均为整数果果，并附记录编号及版本。
        """
        _, rows = self.makeup_selection(batch_id, plan_ids)
        if not rows:
            raise CheckinError("请选择尚未提交的补签。")
        fee = self.packing_fee(rows, self.checked_api(rows[0])) if len(rows) > 1 else 0
        subtotal = sum(row["quoted_cost"] for row in rows)
        return {
            "plan_ids": [row["id"] for row in rows],
            "expected": [(row["id"], row["revision"]) for row in rows],
            "subtotal": subtotal, "packing_fee": fee, "total": subtotal + fee,
        }

    def confirm_makeup(self, batch_id, total, plan_ids=None, expected=None):
        """提交已确认的补签。batch_id、plan_ids 为批次编号或 N 个记录编号，expected 为可选版本列表。

        total 为用户确认的整数果果总额。返回 N 条补签记录。
        """
        original, rows = self.makeup_selection(batch_id, plan_ids)
        if not rows:
            return original
        api = self.checked_api(rows[0])
        fee = self.packing_fee(rows, api)
        if sum(row["quoted_cost"] for row in rows) + fee != total:
            raise CheckinError("当前报价或打包费与确认总额不同，请重新核价并确认。")
        if expected is not None and [(row["id"], row["revision"]) for row in rows] != expected:
            raise CheckinError("补签时刻已更新，请重新核价并确认。")
        changed = False
        for row in rows:
            price = api.quote(row["day"], job_time(row, "chosen_at"))
            if price != row["quoted_cost"]:
                self.mark(row, "price_changed", f"原报价 {row['quoted_cost']} 果果，当前报价 {price} 果果。请重新预览。")
                changed = True
        if changed:
            raise CheckinError("补签报价已变化，请重新预览。")
        if len(rows) > 1:
            self.submit_makeup_order(rows, api, total)
        else:
            row = rows[0]
            self.submit(row, api, row["quoted_cost"])
        return [self.item(row["id"]) for row in original]

    def submit_makeup_order(self, rows, api, total):
        """向 api 提交一张包含 N 条 rows 的补签单，total 为确认的整数果果总额。无返回值。"""
        order_id = str(uuid4())
        entries = [{"date": day, "time": moment} for day, moment, _ in map(makeup_sort_key, rows)]
        body = json.dumps({"operationId": order_id, "entries": entries, "expectedTotal": total}, separators=(",", ":"))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = self.clock().isoformat()
            self.db.execute(
                "INSERT INTO makeup_orders(id, request_body, last_post) VALUES (?, ?, ?)", (order_id, body, now),
            )
            for row in rows:
                # 整单先持久化，每笔仍沿用预览时的列表编号。
                result = self.db.execute(
                    """UPDATE plans SET order_id=?, state='pending', last_attempt=?, http_status=NULL, detail=?
                       WHERE id=? AND revision=? AND state=? AND order_id IS NULL""",
                    (order_id, now, "等待 Hola 派发。", row["id"], row["revision"], row["state"]),
                )
                if result.rowcount != 1:
                    raise CheckinError("补签条目已变化，请刷新列表后重试。")
        self.publish()
        self.post_makeup_order(order_id, api, body)

    def post_makeup_order(self, order_id, api, body):
        """用 api POST 一次整单 order_id 的原 JSON body，更新回执。无返回值。"""
        try:
            status, data = api.request("POST", MAKEUP_BATCHES, body=body)
        except CheckinError as exc:
            self.note_makeup_order(order_id, None, str(exc))
        else:
            self.apply_makeup_reply(order_id, api, status, data, lookup=False)

    def note_makeup_order(self, order_id, status, detail, state="pending"):
        """记录整单 order_id 尚未结算条目的状态。status 为 HTTP 状态码或 None。无返回值。"""
        with self.db:
            changed = self.db.execute(
                """UPDATE plans SET state=?, http_status=?, detail=?
                   WHERE order_id=? AND state='pending' AND (state<>? OR http_status IS NOT ? OR detail<>?)""",
                (state, status, detail, order_id, state, status, detail),
            ).rowcount
        if changed:
            self.publish()

    def apply_makeup_reply(self, order_id, api, status, data, lookup):
        """处理整单 order_id 的服务端回执。api 用于提取错误。status 为 HTTP 码，data 为响应对象。

        lookup 为是否来自查询的布尔值。无返回值。
        """
        if status == 200 and data and data.get("operationId") == order_id and isinstance(data.get("entries"), list):
            self.apply_makeup_receipt(order_id, api, status, data)
        elif lookup and status == 404:
            self.note_makeup_order(order_id, status, "站点暂未找到补签单。可用「核对原请求」检查原单。")
        elif not lookup and status in (400, 401, 403, 422):
            self.note_makeup_order(order_id, status, api.reason(status, data), state="failed")
        else:
            detail = "回执缺少逐笔结果，等待核对。" if status == 200 else api.reason(status, data)
            self.note_makeup_order(order_id, status, detail)

    def apply_makeup_receipt(self, order_id, api, status, data):
        """按整单 order_id 的回执 data 逐笔更新。api 用于读取安全错误提示，status 为 HTTP 码。

        每笔果果金额取自回执。无返回值。
        """
        returned = defaultdict(list)
        try:
            for entry in data["entries"]:
                key = (entry["date"], time.fromisoformat(entry["time"]).strftime("%H:%M:%S"))
                result = {"pending": "pending", "succeeded": "succeeded", "refunded": "failed"}[entry["status"]]
                paid = int(entry["fruitCost"]) if result == "succeeded" else 0 if result == "failed" else None
                detail = {
                    "succeeded": "服务端已确认补签成功。",
                    "failed": "已退款。" + (api.reason(status, entry) if entry.get("error") else ""),
                    "pending": "Hola 正在处理这笔补签。",
                }[result]
                returned[key].append((result, paid, detail))
            fee, total = int(data["packingFee"]), int(data["total"])
        except (AttributeError, KeyError, TypeError, ValueError):
            self.note_makeup_order(order_id, status, "回执格式不完整，等待核对。")
            return

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            groups = defaultdict(list)
            for row in self.db.execute("SELECT * FROM plans WHERE order_id=? ORDER BY day, chosen_at, id", (order_id,)):
                groups[makeup_sort_key(row)[:2]].append(row)
            matched = {key: len(rows) for key, rows in groups.items()} == {key: len(vals) for key, vals in returned.items()}
            changed = False
            for key, rows in groups.items() if matched else ():
                values = returned[key]
                terminal = [row["state"] for row in rows if row["state"] != "pending"]
                if Counter(terminal) - Counter(value[0] for value in values):
                    continue  # 较旧的轮询结果不倒退已结算的状态。
                for state in terminal:
                    index = next(i for i, value in enumerate(values) if value[0] == state)
                    values.pop(index)
                for row, (state, paid, detail) in zip((r for r in rows if r["state"] == "pending"), values):
                    if (row["state"], row["paid_cost"], row["http_status"], row["detail"]) != (state, paid, status, detail):
                        self.db.execute(
                            "UPDATE plans SET state=?, paid_cost=?, http_status=?, detail=? WHERE id=?",
                            (state, paid, status, detail, row["id"]),
                        )
                        changed = True
            if changed:
                self.db.execute("UPDATE makeup_orders SET packing_fee=?, total=? WHERE id=?", (fee, total, order_id))
        if changed:
            self.publish()
        if not matched:
            self.note_makeup_order(order_id, status, "回执条目与提交条目不一致，等待核对。")

    def poll_makeup(self, order_ids):
        """查询 N 个有待处理项目的整单 order_ids，只读站点回执，返回当前计划列表。"""
        for order_id in dict.fromkeys(order_ids):
            row = self.db.execute(
                "SELECT * FROM plans WHERE order_id=? AND state='pending' LIMIT 1", (order_id,),
            ).fetchone()
            if row is not None:
                try:
                    api = self.plan_api(row)
                    status, data = api.request("GET", f"{MAKEUP_BATCHES}/{order_id}")
                except CheckinError as exc:
                    self.note_makeup_order(order_id, None, str(exc))
                else:
                    self.apply_makeup_reply(order_id, api, status, data, lookup=True)
        return self.listing()

    def retry_makeup_order(self, row):
        """按记录 row 的整单编号核对回执。明确查不到原单时可沿用原请求发送，无返回值。"""
        order_id = row["order_id"]
        api = self.checked_api(row)
        status, data = api.request("GET", f"{MAKEUP_BATCHES}/{order_id}")
        if status != 404:
            self.apply_makeup_reply(order_id, api, status, data, lookup=True)
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            order = self.db.execute("SELECT * FROM makeup_orders WHERE id=?", (order_id,)).fetchone()
            if order is None:
                raise CheckinError("未找到本地原单，请在 Hola 查询。")
            now = self.clock()
            if now - datetime.fromisoformat(order["last_post"]) < timedelta(seconds=15):
                raise CheckinError("站点暂未找到原单，请稍后再核对。")
            pending = self.db.execute("SELECT 1 FROM plans WHERE order_id=? AND state='pending'", (order_id,)).fetchone()
            if not pending:
                return
            self.db.execute("UPDATE makeup_orders SET last_post=? WHERE id=?", (now.isoformat(), order_id))
        self.post_makeup_order(order_id, api, order["request_body"])

    def mark(self, row, state, detail):
        """按现有版本更新一条 row 的状态与提示。state、detail 为标量字符串，无返回值。"""
        with self.db:
            self.db.execute(
                "UPDATE plans SET state=?, detail=? WHERE id=? AND state=? AND revision=?",
                (state, detail, row["id"], row["state"], row["revision"]),
            )
        self.publish()

    def run_normal(self, plan_id, revision):
        """执行一次排程。plan_id 为标量编号，revision 为无量纲版本号，无返回值。"""
        # 登记任务与库写入有重叠时，等待登记事务完毕后再读已提交的版本。
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.item(plan_id)
        if row["state"] != "scheduled" or row["revision"] != revision:
            return
        now = self.clock()
        if now >= job_time(row, "window_end") + SECOND:
            self.mark(row, "missed", "执行时签到窗口已结束。")
            return
        if now < job_time(row, "chosen_at"):
            return
        try:
            api = self.checked_api(row)
            price = api.quote(row["day"])
        except CheckinError as exc:
            self.mark(row, "failed", str(exc))
            return
        if price > row["max_cost"]:
            self.mark(row, "failed", f"报价 {price} 果果，超过上限 {row['max_cost']} 果果。")
            return
        self.submit(row, api, price)

    def submit(self, row, api, price=None):
        """发送一条已授权计划或核对原请求。row 为单条记录，api 为客户端，price 为整数果果或 None。

        在提交前保存请求和操作编号，并写入服务判定。无返回值。
        """
        retry = row["state"] == "pending"
        makeup = row["kind"] == "makeup"
        body = row["request_body"] if retry else json.dumps({
            "operationId": row["id"],
            "targetDate": row["day"],
            "targetTime": job_time(row, "chosen_at").strftime("%H:%M:%S") if makeup else None,
            "makeUpConfirmed": makeup,
            "expectedFruitCost": price,
        }, separators=(",", ":"))
        attempt_id = str(uuid4())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.item(row["id"])
            if (current["state"], current["revision"]) != (row["state"], row["revision"]):
                return
            now = self.clock()
            if retry and current["attempt_id"] and now - job_time(current, "last_attempt") < timedelta(seconds=45):
                raise CheckinError("原请求仍在处理，请稍后核对。")
            if not makeup and now >= job_time(row, "window_end") + SECOND:
                if retry:
                    raise CheckinError("正常签到窗口已结束，请在 Hola 签到历史核对原结果。")
                self.db.execute(
                    "UPDATE plans SET state='missed', detail='报价完成时签到窗口已结束。' WHERE id=?",
                    (row["id"],),
                )
                return
            self.db.execute(
                """UPDATE plans SET state='pending', request_body=?, quoted_cost=COALESCE(?, quoted_cost),
                   attempt_id=?, last_attempt=?, http_status=NULL, detail='等待服务端结果。' WHERE id=?""",
                (body, price, attempt_id, now.isoformat(), row["id"]),
            )
        self.publish()
        if not makeup and self.clock() >= job_time(row, "window_end") + SECOND:
            state = "pending" if retry else "missed"
            detail, paid, http_status = "签到窗口已结束。", None, None
        else:
            state, detail, paid, http_status = self.send(api, body, row, price)
        with self.db:
            self.db.execute(
                """UPDATE plans SET state=?, detail=?, paid_cost=?, http_status=?, attempt_id=NULL
                   WHERE id=? AND attempt_id=?""",
                (state, detail, paid, http_status, row["id"], attempt_id),
            )
        self.publish()

    def send(self, api, body, row, price):
        """提交持久化的 JSON body。api 为客户端，row 为计划，price 为整数果果或 None。

        返回 (state, detail, paid, http_status)，分别为状态、提示、已扣果果数和 HTTP 状态码。
        未得到扣费或状态码时对应字段为 None。
        """
        try:
            status, data = api.request("POST", "/api/checkin/requests", body=body)
        except CheckinError as exc:
            return "pending", str(exc), None, None
        if (data or {}).get("pending") is True or status in (408, 429) or status >= 500:
            return "pending", api.reason(status, data), None, status
        if status == 200 and data and data.get("succeeded") is True:
            paid = data.get("fruitCost")
            try:
                paid = int(paid) if paid is not None else None
            except (ValueError, TypeError):
                paid = None
            return "succeeded", "服务端已确认签到成功。", paid, status
        if 200 <= status < 400 and (status != 200 or (data or {}).get("succeeded") is not False):
            return "pending", "服务端响应缺少明确结果，请核对原请求。", None, status
        detail = api.reason(status, data)
        if row["kind"] == "makeup" and status in (200, 400) and data:
            expected = row["quoted_cost"] if price is None else price
            try:
                actual = api.quote(row["day"], job_time(row, "chosen_at"))
            except CheckinError:
                pass
            else:
                if actual != expected:
                    detail = f"{detail} 原报价 {expected} 果果，当前报价 {actual} 果果。请重新预览。"
                    return "price_changed", detail, None, status
        return "failed", detail, None, status

    def retry(self, plan_id):
        """按标量 plan_id 使用完全相同的原请求核对结果，返回一条计划记录。"""
        row = self.item(plan_id)
        if row["state"] != "pending":
            raise CheckinError("请选择一条结果待核对的原请求。")
        if row["order_id"]:
            self.retry_makeup_order(row)
            return self.item(plan_id)
        if not row["request_body"]:
            raise CheckinError("请选择一条结果待核对的原请求。")
        if row["kind"] == "normal" and self.clock() >= job_time(row, "window_end") + SECOND:
            raise CheckinError("正常签到窗口已结束，请在 Hola 签到历史核对原结果。")
        api = self.checked_api(row)
        self.submit(row, api)
        return self.item(plan_id)


def operate(command, on_update=None, **inputs):
    """执行界面和命令行共用的操作。command 为标量命令，inputs 是命令参数映射。

    on_update 为可选列表回调。返回一条或 N 条计划记录，内部排程命令无返回值。
    """
    if command in FARM_COMMANDS or command == "_farm-run":
        return operate_farm(command, **inputs)
    if command in FRUIT_COMMANDS:
        origin = inputs.pop("origin", None) or origin_setting()
        api = HolaApi(origin, module="fruit")
        return getattr(api, command)(**inputs)
    if not DB_PATH.is_file() and command not in {"plan", "makeup-preview"}:
        if command in {"list", "poll-makeup", "archive"}:
            return []
        if command == "_run":
            return None
        raise CheckinError("请先保存一条计划。")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_db(DB_PATH)) as db:
        app = Checkin(db, on_update=on_update)
        actions = {
            "list": app.listing, "plan": app.save_normal, "edit": app.save_normal,
            "enable": app.enable, "enable-day": app.enable_day, "cancel": app.cancel, "makeup-preview": app.preview_makeup,
            "makeup-confirm": app.confirm_makeup, "retry-makeup": app.preview_retry_makeup,
            "makeup-quote": app.makeup_quote, "poll-makeup": app.poll_makeup, "enable-selected": app.enable_selected,
            "cancel-selected": app.cancel_selected, "redraw": app.redraw, "retry": app.retry, "_run": app.run_normal,
            "archive": app.archive_finished,
        }
        return actions[command](**inputs)


def cli_parser():
    """建立命令行说明与参数解析器。无输入，返回一个 argparse 解析器，无单位。"""
    parser = argparse.ArgumentParser(description=f"{APP_NAME} 桌面应用。日期和时间均为北京时间。")
    commands = parser.add_subparsers(dest="command", metavar="命令")
    commands.add_parser("list", help="列出计划和结果")
    plan = commands.add_parser("plan", help="保存一日或多日的签到草稿，可同时安排早晚")
    plan.add_argument("days", nargs="+", metavar="YYYY-MM-DD")
    edit = commands.add_parser("edit", help="修改一条正常签到，改动后需再次启用")
    edit.add_argument("edit_id", metavar="计划编号")
    edit.add_argument("days", nargs=1, metavar="YYYY-MM-DD")
    preview = commands.add_parser("makeup-preview", help="抽取补签时间并取得报价")
    preview.add_argument("days", nargs="+", metavar="YYYY-MM-DD")
    for operation in (plan, edit, preview):
        operation.add_argument("--start", required=True, metavar="HH:MM[:SS]", help="窗口开始时间")
        operation.add_argument("--end", required=True, metavar="HH:MM[:SS]", help="窗口结束时间")
    for operation in (plan, preview):
        operation.add_argument("--slot", choices=SLOT_NAME, help="仅安排一个时段时指定早签或晚签")
        operation.add_argument("--evening-start", metavar="HH:MM[:SS]", help="同时安排早晚时，晚签开始时间")
        operation.add_argument("--evening-end", metavar="HH:MM[:SS]", help="同时安排早晚时，晚签结束时间")
    for operation in (plan, edit):
        operation.add_argument("--max-cost", required=True, type=int, metavar="果果", help="每次扣费上限")
    enable = commands.add_parser("enable", help="启用一条计划的后台触发")
    enable.add_argument("plan_id", metavar="计划编号")
    enable_day = commands.add_parser("enable-day", help="启用某日期的早晚草稿")
    enable_day.add_argument("day", metavar="YYYY-MM-DD")
    confirm = commands.add_parser("makeup-confirm", help="以明确确认的合计费用提交补签")
    confirm.add_argument("batch_id", metavar="批次编号")
    confirm.add_argument("--total", required=True, type=int, metavar="果果")
    quote = commands.add_parser("makeup-quote", help="读取待确认的补签金额和打包费")
    quote.add_argument("batch_id", metavar="批次编号")
    for operation in (quote, confirm):
        operation.add_argument("--plans", nargs="+", dest="plan_ids", metavar="计划编号", help="只处理选中的条目")
    commands.add_parser("cancel", help="取消一条计划或同批未提交的补签").add_argument("plan_id", metavar="计划编号")
    commands.add_parser("archive", help="把已签到的排程移入历史排程")
    commands.add_parser("redraw", help="在原时段内为一条计划重抽时刻").add_argument("plan_id", metavar="计划编号")
    commands.add_parser("retry", help="沿用操作编号核对原请求").add_argument("plan_id", metavar="计划编号")
    commands.add_parser("retry-makeup", help="为已失败的补签保留原时刻并重新报价").add_argument(
        "plan_ids", nargs="+", metavar="失败计划编号",
    )
    wallet = commands.add_parser("wallet", help="读取果果余额和今日耕种状态")
    statement = commands.add_parser("statement", help="按日期和方向查询一页果果流水")
    statement.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    statement.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    statement.add_argument("--direction", choices=FRUIT_DIRECTIONS.values(), default="all")
    statement.add_argument("--after", metavar="游标")
    cultivate = commands.add_parser("cultivate", help="提交当前账号的今日耕种")
    commands.add_parser("farm-status", help="读取果果农场状态和自动设置")
    for operation in (enable, enable_day, preview, wallet, statement, cultivate):
        operation.add_argument("--allow-http", action="store_true", help=argparse.SUPPRESS)
    return parser


def public_result(result):
    """将一条或 N 条内部结果 result 转成命令行 JSON 数据，返回记录或 None，无单位。"""
    if isinstance(result, list):
        return [public_result(row) for row in result]
    if isinstance(result, dict):
        return {key: value for key, value in result.items() if key not in {"account_key", "request_body", "attempt_id"}}
    return result


class CalendarDialog:
    """在月历表格里选择一个或多个日期。"""

    def __init__(self, root, tk, ttk, dates, minimum, maximum, single):
        """root、tk、ttk 为父窗与控件模块，dates 为 N 个当前日期。

        minimum、maximum 为可选日期边界，maximum 可为空，single 为无量纲单选标志。无返回值。
        """
        self.ttk = ttk
        self.minimum, self.maximum, self.single = minimum, maximum, single
        self.dates = {day for day in dates if self.available(day)}
        initial = min(self.dates) if self.dates else maximum or minimum
        self.month = initial.replace(day=1)
        self.result = None
        self.window = tk.Toplevel(root)
        self.window.title("选择日期")
        self.window.transient(root)
        self.window.resizable(False, False)
        self.window.bind("<Escape>", self.cancel)
        content = ttk.Frame(self.window, padding=16)
        content.pack(fill="both", expand=True)
        header = ttk.Frame(content)
        header.pack(fill="x", pady=(0, 7))
        self.previous = ttk.Button(header, text="‹", width=4, command=partial(self.shift, -1))
        self.previous.pack(side="left")
        self.next = ttk.Button(header, text="›", width=4, command=partial(self.shift, 1))
        self.next.pack(side="right")
        self.heading = ttk.Label(header, style="PickerTitle.TLabel")
        self.heading.pack()
        self.days_grid = ttk.Frame(content)
        self.days_grid.pack()
        self.selection = ttk.Label(content, style="Quiet.TLabel")
        self.selection.pack(anchor="w", pady=(8, 3))
        controls = ttk.Frame(content)
        controls.pack(fill="x", pady=(7, 0))
        ttk.Button(controls, text="清空", command=self.clear).pack(side="left")
        ttk.Button(controls, text="确定", command=self.accept, style="Primary.TButton").pack(side="right")
        ttk.Button(controls, text="取消", command=self.cancel).pack(side="right", padx=6)
        self.render()
        self.window.wait_visibility()
        self.window.grab_set()

    def available(self, day):
        """判断标量日期 day 是否处于可选范围，返回无量纲布尔值。"""
        return day >= self.minimum and (self.maximum is None or day <= self.maximum)

    def render(self):
        """重绘月份日期和选择状态。无输入，无返回值。"""
        month = self.month
        self.heading.configure(text=f"{month.year} 年 {month.month} 月")
        self.previous.state(["!disabled"] if month > self.minimum.replace(day=1) else ["disabled"])
        later = self.maximum is None or month < self.maximum.replace(day=1)
        self.next.state(["!disabled"] if later and (month.year, month.month) < (9999, 12) else ["disabled"])
        for widget in self.days_grid.winfo_children():
            widget.destroy()
        for col, label in enumerate("一二三四五六日"):
            self.ttk.Label(self.days_grid, text=label, style="Quiet.TLabel").grid(row=0, column=col, pady=(0, 3))
        weeks = Calendar().monthdayscalendar(month.year, month.month)
        for row, week in enumerate(weeks + [[0] * 7] * (6 - len(weeks)), start=1):
            for col, number in enumerate(week):
                if not number:
                    self.ttk.Label(self.days_grid, width=4).grid(row=row, column=col, padx=2, pady=2)
                    continue
                day = month.replace(day=number)
                style = "Picked.TButton" if day in self.dates else "Picker.TButton"
                button = self.ttk.Button(self.days_grid, text=str(number), width=4, style=style, command=partial(self.toggle, day))
                button.state(["!disabled"] if self.available(day) else ["disabled"])
                button.grid(row=row, column=col, padx=2, pady=2, sticky="nsew")
        self.selection.configure(text=f"已选 {len(self.dates)} 天")

    def shift(self, offset):
        """相对当前月份移动标量 offset 个月。无返回值。"""
        index = self.month.year * 12 + self.month.month - 1 + offset
        year, month = divmod(index, 12)
        self.month = date(year, month + 1, 1)
        self.render()

    def toggle(self, day):
        """切换一个标量 day 的选中状态。无返回值。"""
        if day in self.dates:
            self.dates.remove(day)
        else:
            if self.single:
                self.dates.clear()
            self.dates.add(day)
        self.render()

    def clear(self):
        """清空已选日期。无输入，无返回值。"""
        self.dates.clear()
        self.render()

    def accept(self):
        """记录已选日期并关闭。无输入，无返回值。"""
        self.result = sorted(self.dates)
        self.window.destroy()

    def cancel(self, event=None):
        """放弃此次选择。event 为单个 Tk 事件或 None，无返回值。"""
        self.window.destroy()


class TimeWindowDialog:
    """分别从数字表格选择开始、结束的时、分、秒。"""

    def __init__(self, root, tk, ttk, title, start, end, makeup):
        """root、tk、ttk 为父窗与控件模块，title 为时段名。start、end 为标量北京时间。

        makeup 为无量纲补签标志，无返回值。
        """
        self.ttk = ttk
        self.makeup = makeup
        self.values = [[part.hour, part.minute, part.second] for part in (start, end)]
        self.endpoint, self.part = 0, 0
        self.result = None
        self.window = tk.Toplevel(root)
        self.window.title(f"选择{title}时间段")
        self.window.transient(root)
        self.window.resizable(False, False)
        self.window.bind("<Escape>", self.cancel)
        content = ttk.Frame(self.window, padding=16)
        content.pack(fill="both", expand=True)
        bounds = ttk.Frame(content)
        bounds.pack(fill="x", pady=(0, 10))
        self.ends = []
        for index in range(2):
            button = ttk.Button(bounds, width=19, command=partial(self.select, index, None))
            button.pack(side="left", padx=(0, 6))
            self.ends.append(button)
        parts = ttk.Frame(content)
        parts.pack(fill="x", pady=(0, 7))
        self.parts = []
        for index, text in enumerate(("小时", "分钟", "秒")):
            button = ttk.Button(parts, text=text, width=8, command=partial(self.select, None, index))
            button.pack(side="left", padx=(0, 6))
            self.parts.append(button)
        self.grid = ttk.Frame(content)
        self.grid.pack(fill="x")
        self.hint = ttk.Label(content, style="Quiet.TLabel")
        self.hint.pack(fill="x", pady=(7, 0))
        controls = ttk.Frame(content)
        controls.pack(fill="x", pady=(7, 0))
        ttk.Button(controls, text="确定", style="Primary.TButton", command=self.accept).pack(side="right")
        ttk.Button(controls, text="取消", command=self.cancel).pack(side="right", padx=6)
        self.render()
        self.window.wait_visibility()
        self.window.grab_set()

    def render(self):
        """刷新端点、字段和数字表。无输入，无返回值。"""
        for index, button in enumerate(self.ends):
            value = ":".join(f"{n:02d}" for n in self.values[index])
            label = "开始" if index == 0 else "结束"
            button.configure(text=f"{label} {value}", style="Picked.TButton" if index == self.endpoint else "TButton")
        for index, button in enumerate(self.parts):
            button.configure(style="Picked.TButton" if index == self.part else "TButton")
        for widget in self.grid.winfo_children():
            widget.destroy()
        active = self.values[self.endpoint][self.part]
        for number in range(24 if self.part == 0 else 60):
            style = "Picked.TButton" if number == active else "Picker.TButton"
            button = self.ttk.Button(self.grid, text=f"{number:02d}", width=3, style=style, command=partial(self.choose, number))
            if self.makeup and self.part == 0 and not 8 <= number <= 22:
                button.state(["disabled"])
            button.grid(row=number // 10, column=number % 10, padx=2, pady=2, sticky="nsew")

    def select(self, endpoint, part):
        """切换所选端点 endpoint 或时分秒字段 part。二者为无量纲编号或 None。无返回值。"""
        if endpoint is not None:
            self.endpoint = endpoint
        if part is not None:
            self.part = part
        self.render()

    def choose(self, number):
        """为所选字段写入标量 number，单位随字段为时、分或秒。无返回值。"""
        self.values[self.endpoint][self.part] = number
        self.hint.configure(text="")
        self.render()

    def accept(self):
        """记录合法的时间段并关闭。无输入，无返回值。"""
        start, end = (time(*parts) for parts in self.values)
        if start > end:
            self.hint.configure(text="结束时间须等于或晚于开始时间。")
        elif self.makeup and not (time(8) <= start <= end <= time(22, 59, 59)):
            self.hint.configure(text="补签时间范围是 08:00:00–22:59:59。")
        else:
            self.result = (start.isoformat(), end.isoformat())
            self.window.destroy()

    def cancel(self, event=None):
        """放弃此次时间选择。event 为单个 Tk 事件或 None，无返回值。"""
        self.window.destroy()


class NeighborFarmDialog:
    """按名称浏览邻居，并查看其公开地块。"""

    def __init__(self, desktop):
        """desktop 为主窗口控制器。创建一个邻居查询窗口，无返回值。"""
        self.app = desktop
        self.future = None
        self.keyword = ""
        self.page, self.last_page = 1, 1
        tk, ttk = desktop.tk, desktop.ttk
        self.window = window = tk.Toplevel(desktop.root)
        window.title(f"{APP_NAME} · 邻居农场")
        window.transient(desktop.root)
        window.geometry("880x672")
        window.minsize(800, 560)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", self.close)
        self.search = tk.StringVar(window)
        self.details = tk.StringVar(window, "选择邻居后查看地块。")
        self.status = tk.StringVar(window)
        content = ttk.Frame(window, padding=14)
        content.pack(fill="both", expand=True)

        search_row = ttk.Frame(content)
        search_row.pack(fill="x", pady=(0, 6))
        ttk.Label(search_row, text="邻居名称").pack(side="left", padx=(0, 6))
        entry = ttk.Entry(search_row, textvariable=self.search)
        entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        entry.bind("<Return>", partial(self.load, 0))
        self.search_button = ttk.Button(search_row, text="查询", command=self.load)
        self.search_button.pack(side="left")
        self.neighbors = self.table(content, (
            ("name", "邻居", 220), ("level", "农场等级", 120), ("plots", "地块数", 120), ("mature", "成熟地块", 120),
        ), height=4)
        self.neighbors.bind("<<TreeviewSelect>>", self.update_buttons)
        self.neighbors.bind("<Double-1>", self.view)
        self.neighbors.bind("<Return>", self.view)

        browse = ttk.Frame(content)
        browse.pack(fill="x", pady=(6, 10))
        self.previous_button = ttk.Button(browse, text="上一页", command=partial(self.load, -1))
        self.previous_button.pack(side="left", padx=(0, 6))
        self.next_button = ttk.Button(browse, text="下一页", command=partial(self.load, 1))
        self.next_button.pack(side="left", padx=(0, 8))
        ttk.Label(browse, textvariable=self.status, style="Quiet.TLabel", wraplength=400).pack(side="left")
        self.view_button = ttk.Button(browse, text="查看地块", command=self.view, style="Primary.TButton")
        self.view_button.pack(side="right")
        ttk.Label(content, textvariable=self.details, style="PickerTitle.TLabel").pack(fill="x", pady=(0, 4))
        self.plots = self.table(content, (
            ("slot", "地块", 55), ("soil", "土壤等级", 75), ("crop", "作物", 124), ("state", "状态", 80),
            ("mature", "成熟时间（北京）", 144), ("protect", "保护结束（北京）", 144), ("quantity", "可采数量", 74),
        ), height=8, expand=True)
        window.grab_set()
        entry.focus_set()
        self.load()

    def table(self, parent, columns, height, expand=False):
        """创建可滚动列表。parent 为容器，columns 指定 N 组列名、表头和像素宽度，height 为可见行数。

        expand 指定是否纵向拉伸，返回一个 Treeview 控件。
        """
        ttk = self.app.ttk
        frame = ttk.Frame(parent)
        frame.pack(fill="both" if expand else "x", expand=expand)
        tree = ttk.Treeview(frame, columns=[column for column, _, _ in columns], height=height, show="headings", selectmode="browse")
        for column, title, width in columns:
            tree.heading(column, text=title)
            tree.column(column, width=width, minwidth=width, stretch=column in {"name", "crop"})
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    def close(self, event=None):
        """关闭邻居查询窗口。event 为可选 Tk 事件，无返回值。"""
        if self.future:
            self.future.cancel()
        self.window.destroy()

    def load(self, step=0, event=None):
        """搜索或翻页。step 为无量纲页码位移，event 为可选 Tk 事件，无返回值。"""
        keyword = self.search.get().strip()
        page = self.page + step if step and keyword == self.keyword else 1
        self.query(partial(self.draw_neighbors, keyword), search=keyword, page=page)

    def view(self, event=None):
        """查询所选邻居的地块。event 为可选 Tk 事件，无返回值。"""
        selection = self.neighbors.selection()
        if selection and self.future is None:
            self.plots.delete(*self.plots.get_children())
            self.details.set("正在读取地块…")
            self.query(self.draw_plots, owner_id=selection[0])

    def query(self, draw, **inputs):
        """提交只读查询。draw 为界面回调，inputs 为搜索词、页码或邻居编号映射，无返回值。"""
        if self.future is not None:
            return
        self.status.set("查询中…")
        self.future = self.app.read_async(query_neighbor_farm, partial(self.finish, draw), origin=self.app.origin, **inputs)
        self.update_buttons()

    def finish(self, draw, future):
        """显示查询结果。draw 为绘制回调，future 为异步任务，无返回值。"""
        if not self.window.winfo_exists():
            return
        self.future = None
        try:
            draw(future.result())
        except (CheckinError, KeyError, OSError, TypeError, ValueError) as exc:
            self.status.set(str(exc))
            if self.details.get() == "正在读取地块…":
                self.details.set("地块查询失败。")
        self.update_buttons()

    def update_buttons(self, event=None):
        """依据查询、页码和选择状态更新按钮。event 为可选 Tk 事件，无返回值。"""
        idle = self.future is None
        for button, enabled in (
            (self.search_button, idle), (self.previous_button, idle and self.page > 1),
            (self.next_button, idle and self.page < self.last_page), (self.view_button, idle and self.neighbors.selection()),
        ):
            button.state(["!disabled"] if enabled else ["disabled"])

    def draw_neighbors(self, keyword, data):
        """显示一页邻居。keyword 为搜索词，data 为单页响应字典，页码和计数均无量纲，无返回值。"""
        self.keyword = keyword
        count, self.page = int(data["total"]), int(data["page"])
        self.last_page = max(1, (count + 19) // 20)
        self.neighbors.delete(*self.neighbors.get_children())
        for row in data["items"]:
            self.neighbors.insert("", "end", iid=row["userId"], values=(row["name"], row["level"], row["plotCount"], row["matureCount"]))
        self.plots.delete(*self.plots.get_children())
        self.details.set("选择邻居后查看地块。" if count else "没有符合条件的邻居。")
        self.status.set(f"{count} 位邻居 · 第 {self.page}/{self.last_page} 页")

    def draw_plots(self, data):
        """展示 data 中的 N 块邻居地块，以北京时间表示成熟和保护结束时刻，无返回值。"""
        now = farm_time(data["serverUtc"])
        protection = farm_time(data["protectionUntilUtc"])
        self.details.set(f"{data['ownerName']} · 农场 {data['level']} 级")
        for plot in sorted(data["plots"], key=lambda row: int(row["slot"])):
            crop = plot["crop"]
            mature = farm_time(plot["matureUtc"])
            protect = max(protection, farm_time(plot["protectedUntilUtc"])) if crop else 0
            if not plot["unlocked"]:
                state = "未开垦"
            elif not crop:
                state = "空地"
            elif not mature or mature > now:
                state = "生长中"
            elif plot["canSteal"]:
                state = "可采"
            elif protect > now:
                state = "保护中"
            elif plot["attempted"]:
                state = "已尝试"
            else:
                state = "已成熟"
            times = [datetime.fromtimestamp(value, BEIJING).strftime("%m-%d %H:%M:%S") if value else "—"
                     for value in (mature, protect)]
            self.plots.insert("", "end", values=(
                plot["slot"], plot["soilLevel"] if plot["unlocked"] else "—", crop["name"] if crop else "—",
                state, *times, int(plot.get("stealableQuantity", 0)) if plot["canSteal"] else "—",
            ))
        self.status.set(f"已读取 {len(data['plots'])} 块地")


class FarmPanel:
    """果果农场的设置、地块和手动操作界面。"""

    def __init__(self, desktop, parent):
        """desktop 为主窗口控制器，parent 为农场标签页容器。初始化无返回值。"""
        self.app = desktop
        self.data = None
        self.last_refresh = 0
        self.crops = {}
        self.plots = {}
        tk, ttk, root = desktop.tk, desktop.ttk, desktop.root
        self.mode = tk.StringVar(root, FARM_MODES["off"])
        self.crop = tk.StringVar(root)
        self.auto_feed = tk.BooleanVar(root)
        self.steal = tk.BooleanVar(root)
        self.summary = tk.StringVar(root, "刷新农场可查看地块和自动设置。")
        self.activity = tk.StringVar(root)

        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=(0, 6))
        ttk.Label(controls, text="自家农场").pack(side="left")
        mode_box = ttk.Combobox(controls, textvariable=self.mode, values=tuple(FARM_MODES.values()), state="readonly", width=11)
        mode_box.pack(side="left", padx=(6, 12))
        mode_box.bind("<<ComboboxSelected>>", self.update_buttons)
        self.crop_box = ttk.Combobox(controls, textvariable=self.crop, state="disabled", width=16)
        self.crop_box.pack(side="left", padx=(0, 12))
        self.crop_box.bind("<<ComboboxSelected>>", self.update_buttons)
        ttk.Checkbutton(controls, text="自动喂狗", variable=self.auto_feed).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(controls, text="邻居采摘", variable=self.steal).pack(side="left")
        self.save_button = desktop.button(controls, "保存自动设置", self.save, primary=True)
        self.save_button.pack(side="right")

        ttk.Label(parent, textvariable=self.summary, style="Quiet.TLabel").pack(fill="x", pady=(0, 4))
        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(0, 6))
        desktop.button(actions, "刷新农场", self.refresh).pack(side="left", padx=(0, 6))
        self.run_button = desktop.button(actions, "立即检查", self.run)
        self.feed_button = desktop.button(actions, "喂狗", partial(self.confirm, "FeedDog"))
        self.expand_button = desktop.button(actions, "开垦地块", partial(self.confirm, "Expand"))
        self.upgrade_button = desktop.button(actions, "升级土地", partial(self.confirm, "UpgradeSoil"))
        self.reconcile_button = desktop.button(actions, "核对上次操作", self.reconcile)
        for button in (self.run_button, self.feed_button, self.expand_button, self.upgrade_button, self.reconcile_button):
            button.pack(side="left", padx=(0, 6))
        desktop.button(actions, "查询邻居", self.open_neighbors).pack(side="right")

        table = ttk.Frame(parent)
        table.pack(fill="both", expand=True)
        cols = ("slot", "soil", "crop", "mature", "cost")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", selectmode="browse")
        for column, title, width in zip(cols, ("地块", "土壤等级", "当前作物", "成熟时间（北京）", "土地操作"), (65, 95, 165, 180, 255)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width, minwidth=width, anchor="w", stretch=column in {"crop", "cost"})
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.update_buttons)
        ttk.Label(parent, textvariable=self.activity, style="Quiet.TLabel", wraplength=790).pack(fill="x", pady=(6, 0))
        self.update_buttons()

    def update_buttons(self, event=None):
        """依据当前快照和选中地块更新操作入口。event 为可选 Tk 事件，无返回值。"""
        if self.app.busy:
            return
        data = self.data or {}
        snapshot = data.get("snapshot")
        opened = bool(snapshot and snapshot["opened"] and snapshot["isOwner"] and
                      snapshot["rules"]["enabled"] and not snapshot["rules"]["readOnly"])
        pending = data.get("pending", False)
        action, plot_offer = self.selected_offer()
        feed = farm_feed_offer(snapshot) if opened else None
        crop_mode = self.mode.get() == FARM_MODES["crop"]
        self.crop_box.configure(state="readonly" if crop_mode and self.crops else "disabled")
        available = (
            (self.save_button, opened and (not crop_mode or self.crop.get() in self.crops) or data.get("active")),
            (self.run_button, opened and data.get("active") and not pending),
            (self.feed_button, opened and not pending and feed and not feed["reason"]),
            (self.expand_button, opened and not pending and action == "Expand" and not plot_offer["reason"]),
            (self.upgrade_button, opened and not pending and action == "UpgradeSoil" and not plot_offer["reason"]),
            (self.reconcile_button, opened and pending),
        )
        for button, enabled in available:
            button.state(["!disabled"] if enabled else ["disabled"])

    def selected_offer(self):
        """返回所选地块的动作名和报价字典，费用单位为果果。无选择时返回两个 None。"""
        selection = self.tree.selection()
        if selection and self.data and selection[0] in self.plots:
            offer = farm_land_offer(self.data["snapshot"], self.plots[selection[0]])
            if offer:
                return offer["action"], offer
        return None, None

    def refresh(self):
        """异步读取设定账号的农场状态。无输入，无返回值。"""
        self.last_refresh = monotonic()
        self.app.invoke("farm-status")

    def open_neighbors(self):
        """打开邻居农场查询窗口。无输入，无返回值。"""
        NeighborFarmDialog(self.app)

    def tick(self):
        """在农场页显示后台轮次的新结果。无输入，发起刷新时返回 True。"""
        if not self.data or monotonic() - self.last_refresh < 30:
            return False
        try:
            state = load_farm_settings()["accounts"].get(self.data["account"], {})
        except (OSError, ValueError):
            return False
        if state.get("nextRun", 0) != self.data["nextRun"]:
            self.refresh()
            return True
        return False

    def clear(self):
        """站点或令牌切换后清空旧账号的显示。无输入，无返回值。"""
        self.data = None
        self.crops, self.plots = {}, {}
        self.crop_box.configure(values=())
        self.mode.set(FARM_MODES["off"])
        self.crop.set("")
        self.auto_feed.set(False)
        self.steal.set(False)
        self.tree.delete(*self.tree.get_children())
        self.summary.set("刷新农场可查看地块和自动设置。")
        self.activity.set("")
        self.update_buttons()

    def render(self, command, data):
        """绘制农场。command 为完成的动作名，data 为单账号状态字典，费用为果果，无返回值。"""
        previous = self.data
        if data["snapshot"] is None and previous:
            data["snapshot"] = previous["snapshot"]
        self.data = data
        snapshot = data["snapshot"]
        crops = [crop for crop in snapshot["rules"]["crops"] if crop["enabled"]] if snapshot else []
        names = Counter(crop["name"] for crop in crops)
        self.crops = {crop["name"] if names[crop["name"]] == 1 else f"{crop['name']} ({crop['code']})": crop["code"] for crop in crops}
        self.crop_box.configure(values=tuple(self.crops))
        if previous is None or previous["account"] != data["account"] or command == "farm-settings":
            self.mode.set(FARM_MODES[data["config"]["mode"]])
            self.crop.set(next((label for label, code in self.crops.items() if data["config"]["crop"] == code), ""))
            self.auto_feed.set(data["config"]["feed"])
            self.steal.set(data["config"]["steal"])
        if snapshot and snapshot["opened"]:
            dog = farm_feed_offer(snapshot)
            dog_text = "未领养看门狗"
            if dog["level"]:
                dog_text = f"看门狗 {dog['level']} 级 · 狗粮 {dog['price']} 果果/份"
                if farm_time(dog["until"]) > farm_time(snapshot["serverUtc"]):
                    expires = datetime.fromtimestamp(farm_time(dog["until"]), BEIJING).strftime("%m-%d %H:%M")
                    dog_text += f" · 守护至 {expires}"
            self.summary.set(f"农场 {snapshot['level']} 级 · 余额 {int(snapshot['balance']):,} 果果 · {dog_text}")
        else:
            self.summary.set("请先在 Hola 网页开通果果农场。")
        note = data["status"]
        if data["active"] and data["nextRun"]:
            next_run = datetime.fromtimestamp(data["nextRun"], BEIJING).strftime("%m-%d %H:%M")
            note = " · ".join(text for text in (note, f"下次检查 {next_run}（北京）") if text)
        self.activity.set(note)
        selection = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self.plots = {str(plot["slot"]): plot for plot in snapshot["plots"]} if snapshot else {}
        for slot, plot in self.plots.items():
            offer = farm_land_offer(snapshot, plot)
            cost = ""
            if offer:
                label = "升级" if plot["unlocked"] else "开垦"
                cost = f"{label} {offer['price']} 果果 · 需农场 {offer['level']} 级"
            mature = farm_time(plot["matureUtc"])
            if mature:
                when = "已成熟" if mature <= farm_time(snapshot["serverUtc"]) else datetime.fromtimestamp(mature, BEIJING).strftime("%m-%d %H:%M:%S")
            else:
                when = "—"
            soil = plot["soilLevel"] if plot["unlocked"] else "未开垦"
            crop = plot["crop"]["name"] if plot["crop"] else "—"
            self.tree.insert("", "end", iid=slot, values=(slot, soil, crop, when, cost))
        if selection and selection[0] in self.plots:
            self.tree.selection_set(selection[0])
        self.update_buttons()

    def save(self):
        """保存两种模式和开关。无输入，无返回值。"""
        mode = next(mode for mode, label in FARM_MODES.items() if label == self.mode.get())
        config = {"mode": mode, "crop": self.crops.get(self.crop.get(), "") if mode == "crop" else "",
                  "feed": self.auto_feed.get(), "steal": self.steal.get()}
        if mode == "crop" and not config["crop"]:
            self.app.notice.set("请选择要种植的作物。")
            return
        active = self.data["active"]
        if farm_enabled(config) and (not active or config != self.data["config"]):
            details = []
            if mode != "off":
                details.append("缺种时会按需购买可购种子。")
            if config["feed"]:
                price = self.data["snapshot"]["rules"]["dogFoodPrice"]
                details.append(f"守护期结束后会喂食，当前狗粮 {price} 果果/份。")
            if config["steal"]:
                fine = self.data["snapshot"]["rules"]["catchFine"]
                details.append(f"邻居采摘被看门狗拦下时，当前规则扣 {fine} 果果。")
            if not self.app.dialog.askyesno("启用农场自动操作", "\n".join(details), parent=self.app.root):
                return
        self.app.invoke("farm-settings", account=self.data["account"], config=config)

    def run(self):
        """执行一轮已保存的自动设置。无输入，无返回值。"""
        self.app.invoke("farm-once", account=self.data["account"])

    def reconcile(self):
        """核对农场的一笔待确认请求。无输入，无返回值。"""
        self.app.invoke("farm-reconcile", account=self.data["account"])

    def confirm(self, action):
        """确认单次手动操作。action 为无量纲动作名，费用单位为果果，无返回值。"""
        snapshot = self.data["snapshot"]
        if action == "FeedDog":
            expected = farm_feed_offer(snapshot)
            title, prompt = "喂狗", f"支付 {expected['price']} 果果购买一份狗粮并喂食？"
        else:
            _, expected = self.selected_offer()
            if not expected or expected["action"] != action:
                return
            title = "开垦地块" if action == "Expand" else "升级土地"
            prompt = f"支付 {expected['price']} 果果{title[:2]} {expected['slot']} 号地块（目标土壤 {expected['target']} 级）？"
        if expected["reason"]:
            self.app.notice.set(expected["reason"])
            return
        expected["version"] = str(snapshot["version"])
        account = self.data["account"]
        if self.app.dialog.askyesno(title, prompt, parent=self.app.root):
            self.app.invoke("farm-feed" if action == "FeedDog" else "farm-land", account=account, expected=expected)


class Desktop:
    """设置签到日期、查看报价和结果的 Windows 桌面界面。"""

    def __init__(self, root, tk, ttk, messagebox):
        """root 为单个 Tk 窗口，tk、ttk、messagebox 为界面模块，无返回值。"""
        self.root, self.tk, self.ttk, self.dialog = root, tk, ttk, messagebox
        self.jobs = {}
        self.checked = {"normal": set(), "makeup": set()}
        self.current_makeup = None
        self.show_makeup_history = False
        self.show_normal_history = False
        self.edit_id = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.read_executor = ThreadPoolExecutor(max_workers=2)
        self.startup_wallet = None
        self.release_future = None
        self.updates = SimpleQueue()
        self.busy = False
        self.poll_future = None
        self.remembered_windows = load_time_windows()
        self.remembered_cost = load_cost_limit()
        self.setting_windows = False
        self.setting_cost = False
        self.action_buttons = []
        self.origin = origin_setting()
        self.origin_text = tk.StringVar(root, f"{self.origin or '未设置站点'}  ·  北京时间 UTC+8")
        self.release_text = tk.StringVar(root, f"本机 v{APP_VERSION} · 检查 GitHub 更新…")
        self.release_url = GITHUB_URL + "/releases"
        self.notice = tk.StringVar(root, "设置早晚两个时段，保存草稿后从列表启用当天计划。")
        self.credential_status = tk.StringVar(root)
        self.balance_text = tk.StringVar(root, "余额待查询")
        self.cultivation_text = tk.StringVar(root, "刷新余额可查看今日耕种状态。")
        self.wallet_day = None
        self.cultivated_today = False
        root.title(APP_NAME)
        root.geometry("1080x754")
        root.minsize(920, 620)
        root.configure(background="#edf2f5")
        root.protocol("WM_DELETE_WINDOW", self.close)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10), background="#edf2f5", foreground="#1e3442")
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 23, "bold"))
        style.configure("Quiet.TLabel", foreground="#425b6a")
        style.configure("Balance.TLabel", font=("Microsoft YaHei UI", 22, "bold"), foreground="#176752")
        style.configure("TButton", padding=(10, 6))
        style.configure("Link.TButton", font=("Microsoft YaHei UI", 9, "underline"), foreground="#176752",
                        background="#edf2f5", relief="flat", borderwidth=0, padding=0)
        style.configure("Primary.TButton", background="#176752", foreground="white")
        style.map("Primary.TButton", background=[("disabled", "#6b827a"), ("active", "#0f5644")])
        style.configure("TNotebook.Tab", font=("Microsoft YaHei UI", 10), padding=(13, 6))
        style.map(
            "TNotebook.Tab",
            font=[("selected", ("Microsoft YaHei UI", 13, "bold"))],
            padding=[("selected", (22, 11)), ("!selected", (13, 6))],
            foreground=[("selected", "#176752"), ("!selected", "#425b6a")],
        )
        style.configure("PickerTitle.TLabel", font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("Picker.TButton", padding=(4, 4))
        style.configure("Picked.TButton", background="#d2e9e0", foreground="#173e33", padding=(4, 4))
        style.map("Picked.TButton", background=[("active", "#bbdcd0")])
        style.configure("Treeview", rowheight=31, background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"), padding=(6, 6))
        style.map("Treeview", background=[("selected", "#d2e9e0")], foreground=[("selected", "#173e33")])

        frame = ttk.Frame(root, padding=(22, 14))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        settings = ttk.Frame(frame)
        settings.pack(fill="x", pady=(4, 12))
        links = ttk.Frame(settings)
        links.pack(side="left")
        ttk.Label(links, textvariable=self.origin_text, style="Quiet.TLabel", wraplength=390).pack(anchor="w")
        ttk.Button(links, text=GITHUB_URL, style="Link.TButton", cursor="hand2",
                   command=partial(webbrowser.open_new_tab, GITHUB_URL)).pack(anchor="w", pady=(2, 0))
        releases = ttk.Frame(links)
        releases.pack(anchor="w", pady=(2, 0))
        ttk.Button(releases, textvariable=self.release_text, style="Link.TButton", cursor="hand2",
                   command=self.open_release).pack(side="left")
        self.button(releases, "重新检查", self.recheck_release).pack(side="left", padx=(10, 0))
        self.button(settings, "使用说明", self.open_help).pack(side="right")
        self.button(settings, "设置令牌", self.edit_token).pack(side="right", padx=(0, 6))
        self.button(settings, "设置站点", self.edit_origin).pack(side="right", padx=(0, 6))
        ttk.Label(settings, textvariable=self.credential_status, style="Quiet.TLabel").pack(side="right", padx=(0, 10))
        ttk.Label(settings, textvariable=self.balance_text, style="Quiet.TLabel").pack(side="right", padx=(0, 14))

        self.tabs = ttk.Notebook(frame)
        self.tabs.pack(fill="both", expand=True)
        normal, makeup = ttk.Frame(self.tabs, padding=12), ttk.Frame(self.tabs, padding=12)
        fruit, farm = ttk.Frame(self.tabs, padding=12), ttk.Frame(self.tabs, padding=12)
        self.tabs.add(normal, text="定时签到")
        self.tabs.add(makeup, text="历史补签")
        self.tabs.add(farm, text="果果农场")
        self.tabs.add(fruit, text="果果账户")
        self.tab_kinds = {str(normal): "normal", str(makeup): "makeup", str(farm): "farm", str(fruit): "fruit"}
        normal_form, makeup_form = ttk.Frame(normal), ttk.Frame(makeup)
        normal_form.pack(fill="x", pady=(0, 8))
        makeup_form.pack(fill="x", pady=(0, 8))
        self.makeup_slots = {slot: tk.BooleanVar(root, True) for slot in SLOT_NAME}
        self.normal_fields, self.normal_time_entries = self.add_form(normal_form, "normal")
        self.makeup_fields, _ = self.add_form(makeup_form, "makeup", self.makeup_slots)
        ttk.Label(normal_form, text="每次上限（果果）").grid(row=0, column=1, sticky="w")
        self.cost = tk.StringVar(root, str(self.remembered_cost))
        self.cost.trace_add("write", self.remember_cost)
        ttk.Entry(normal_form, width=13, textvariable=self.cost).grid(row=1, column=1, sticky="w", padx=(0, 12))
        self.save_button = self.button(normal_form, "保存早晚草稿", self.save, primary=True)
        self.save_button.grid(row=1, column=2, sticky="w")
        self.button(normal_form, "新计划", self.new_plan).grid(row=1, column=3, padx=(6, 0))
        self.button(makeup_form, "预览补签和报价", self.preview, primary=True).grid(row=1, column=1, sticky="w")
        ttk.Label(makeup_form, text="补签记录时间可选 08:00:00–22:59:59", style="Quiet.TLabel").grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(6, 0),
        )

        normal_actions = (
            ("启用当天", self.enable), ("编辑时段", self.edit), ("重抽时刻", self.redraw),
            ("取消计划", self.cancel), ("核对原请求", self.retry), ("刷新列表", self.refresh),
            ("归档已完成", self.archive_finished), ("历史／当前", self.toggle_normal_view),
        )
        makeup_actions = (
            ("确认补签", self.confirm), ("重新补签", self.retry_makeup), ("重抽时刻", self.redraw),
            ("取消所选", self.cancel), ("核对原请求", self.retry), ("历史／当前", self.toggle_makeup_view),
        )
        self.trees = {"normal": self.add_list(normal, normal_actions, "normal"), "makeup": self.add_list(makeup, makeup_actions, "makeup")}
        self.add_fruit_page(fruit)
        self.farm = FarmPanel(self, farm)
        ttk.Label(frame, textvariable=self.notice, style="Quiet.TLabel", wraplength=795).pack(anchor="w", pady=(8, 0))
        self.refresh()
        self.load_startup_wallet()
        self.release_future = self.read_async(latest_github_release, self.finish_release)
        self.root.after(2000, self.poll_visible)

    def add_fruit_page(self, parent):
        """在果果标签页 parent 创建余额、耕种和账单部件。无返回值。"""
        today = beijing_now().date()
        self.ledger_start = self.tk.StringVar(self.root, today.replace(day=1).isoformat())
        self.ledger_end = self.tk.StringVar(self.root, today.isoformat())
        self.ledger_direction = self.tk.StringVar(self.root, "全部")
        self.ledger_summary = self.tk.StringVar(self.root, "选择日期和收支方向后查询。")
        self.ledger_query = None
        self.ledger_pending = None
        self.ledger_page = 0
        self.ledger_cursors = [None]
        self.ledger_next = None

        wallet = self.ttk.Frame(parent, padding=(0, 4, 0, 12))
        wallet.pack(fill="x")
        balance = self.ttk.Frame(wallet)
        balance.pack(side="left")
        self.ttk.Label(balance, text="果果余额", style="Quiet.TLabel").pack(anchor="w")
        self.ttk.Label(balance, textvariable=self.balance_text, style="Balance.TLabel").pack(anchor="w")
        self.button(balance, "刷新余额", self.refresh_wallet).pack(anchor="w", pady=(5, 0))
        cultivation = self.ttk.Frame(wallet)
        cultivation.pack(side="right", padx=(12, 0))
        self.ttk.Label(cultivation, text="每日耕种", style="PickerTitle.TLabel").pack(anchor="w")
        self.ttk.Label(cultivation, textvariable=self.cultivation_text, style="Quiet.TLabel").pack(anchor="w", pady=(3, 5))
        self.cultivate_button = self.button(cultivation, "今日耕种", self.cultivate, primary=True)
        self.cultivate_button.pack(anchor="w")

        self.ttk.Separator(parent).pack(fill="x", pady=(2, 10))
        filters = self.ttk.Frame(parent)
        filters.pack(fill="x", pady=(0, 8))
        for column, title, value in ((0, "起始日期", self.ledger_start), (1, "截止日期", self.ledger_end)):
            self.ttk.Label(filters, text=title).grid(row=0, column=column, sticky="w")
            choose_date = self.button(filters, "", partial(self.pick_ledger_date, value))
            choose_date.configure(textvariable=value, width=13)
            choose_date.grid(row=1, column=column, sticky="w", padx=(0, 10))
        self.ttk.Label(filters, text="收支方向").grid(row=0, column=2, sticky="w")
        direction = self.ttk.Combobox(filters, textvariable=self.ledger_direction, values=tuple(FRUIT_DIRECTIONS), state="readonly", width=8)
        direction.grid(row=1, column=2, sticky="w", padx=(0, 10))
        direction.bind("<<ComboboxSelected>>", self.update_fruit_buttons)
        self.button(filters, "查询流水", self.query_ledger, primary=True).grid(row=1, column=3, sticky="w")

        ledger = self.ttk.Frame(parent)
        ledger.pack(fill="both", expand=True)
        columns = ("time", "amount", "balance", "source", "description")
        self.ledger_tree = self.ttk.Treeview(ledger, columns=columns, show="headings", selectmode="browse")
        for key, title, width in zip(columns, ("入账时间（北京）", "变动（果果）", "入账后余额", "来源", "说明"), (170, 100, 104, 150, 290)):
            self.ledger_tree.heading(key, text=title, anchor="w")
            self.ledger_tree.column(key, width=width, minwidth=80, stretch=key == "description")
        scroll = self.ttk.Scrollbar(ledger, orient="vertical", command=self.ledger_tree.yview)
        self.ledger_tree.configure(yscrollcommand=scroll.set)
        self.ledger_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.ledger_tree.tag_configure("income", foreground="#176752")
        self.ledger_tree.tag_configure("expense", foreground="#8c3f35")
        footer = self.ttk.Frame(parent)
        footer.pack(fill="x", pady=(8, 0))
        self.ttk.Label(footer, textvariable=self.ledger_summary, style="Quiet.TLabel").pack(side="left")
        self.ledger_next_button = self.button(footer, "下一页", partial(self.query_ledger, 1))
        self.ledger_next_button.pack(side="right")
        self.ledger_previous_button = self.button(footer, "上一页", partial(self.query_ledger, -1))
        self.ledger_previous_button.pack(side="right", padx=(0, 6))
        self.update_fruit_buttons()

    def add_list(self, parent, actions, kind):
        """在标签页 parent 内创建 kind 对应的列表。actions 为 N 组文字及回调。

        返回一个 Treeview。
        """
        controls = self.ttk.Frame(parent)
        controls.pack(fill="x", pady=(0, 8))
        for text, action in actions:
            self.button(controls, text, action).pack(side="left", padx=(0, 6))
        table = self.ttk.Frame(parent)
        table.pack(fill="both", expand=True)
        columns = ("check", "kind", "day", "window", "chosen", "cost", "state", "detail")
        tree = self.ttk.Treeview(table, columns=columns, show="headings", selectmode="extended" if kind == "makeup" else "browse")
        tree.heading("check", text="☐")
        tree.column("check", width=38, minwidth=38, stretch=False, anchor="center")
        for name, title, width in zip(
            columns[1:], ("类型", "日期", "时间段", "抽中时刻", "费用（果果）", "状态", "结果"),
            (75, 107, 163, 90, 103, 112, 240),
        ):
            tree.heading(name, text=title, anchor="w")
            tree.column(name, width=width, minwidth=72, stretch=name == "detail")
        scroll = self.ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        tree.tag_configure("stripe", background="#f2f7f7")
        tree.bind("<<TreeviewSelect>>", self.show_detail)
        tree.bind("<Button-1>", partial(self.click_check, kind))
        tree.bind("<space>", partial(self.key_check, kind))
        return tree

    def click_check(self, kind, event):
        """处理 kind 列表中的勾选列。event 为鼠标事件，返回 Tk 事件控制字符串或 None。"""
        tree = event.widget
        if tree.identify_column(event.x) != "#1":
            return None
        if tree.identify_region(event.x, event.y) == "heading":
            rows = tree.get_children()
            marks = self.checked[kind]
            if set(rows) <= marks:
                marks.difference_update(rows)
            else:
                marks.update(rows)
            self.show_checks(kind)
            return "break"
        row_id = tree.identify_row(event.y)
        if row_id:
            self.toggle_check(kind, row_id)
            return "break"
        return None

    def key_check(self, kind, event):
        """用空格勾选 kind 列表的焦点行。event 为 Tk 键盘事件。返回 Tk 事件控制字符串。"""
        row_id = event.widget.focus()
        if row_id:
            self.toggle_check(kind, row_id)
        return "break"

    def toggle_check(self, kind, row_id):
        """切换 kind 列表中标量 row_id 的勾选。无返回值。"""
        marks = self.checked[kind]
        if row_id in marks:
            marks.remove(row_id)
        else:
            marks.add(row_id)
        self.show_checks(kind)

    def show_checks(self, kind):
        """在 kind 列表中更新行和表头勾选显示。无返回值。"""
        tree = self.trees[kind]
        rows = tree.get_children()
        marks = self.checked[kind]
        for row_id in rows:
            symbol = "☑" if row_id in marks else "☐"
            if tree.set(row_id, "check") != symbol:
                tree.set(row_id, "check", symbol)
        count = len(marks.intersection(rows))
        tree.heading("check", text="☑" if count and count == len(rows) else "▣" if count else "☐")

    def add_form(self, parent, kind, choices=None):
        """创建日期和早晚输入。parent 为容器，kind 为标量签到类型。

        choices 为可选的两个勾选变量。返回输入变量映射和早晚部件映射，时间单位为秒。
        """
        values = {"dates": [], "date_text": self.tk.StringVar(self.root, "尚未选日期")}
        entries = {}
        self.ttk.Label(parent, text="日期").grid(row=0, column=0, sticky="w")
        dates = self.ttk.Frame(parent)
        dates.grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.ttk.Button(dates, text="选择日期", command=partial(self.pick_dates, kind)).pack(side="left")
        self.ttk.Label(dates, textvariable=values["date_text"], style="Quiet.TLabel").pack(side="left", padx=(9, 0))
        times = self.ttk.Frame(parent)
        times.grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        self.ttk.Label(times, text="开始 HH:MM[:SS]").grid(row=0, column=1, sticky="w")
        self.ttk.Label(times, text="结束 HH:MM[:SS]").grid(row=0, column=2, sticky="w")
        for row, (slot, label) in enumerate(SLOT_NAME.items(), start=1):
            bounds = self.remembered_windows.get((kind, slot), DEFAULT_WINDOWS[slot])
            values[slot] = tuple(self.tk.StringVar(self.root, value) for value in bounds)
            selector = self.ttk.Checkbutton(times, text=label, variable=choices[slot]) if choices else self.ttk.Label(times, text=label)
            selector.grid(row=row, column=0, sticky="w", padx=(0, 14), pady=2)
            controls = []
            for column, variable in enumerate(values[slot], start=1):
                variable.trace_add("write", partial(self.remember_window, kind, slot, values[slot]))
                entry = self.ttk.Entry(times, textvariable=variable, width=16)
                entry.grid(row=row, column=column, sticky="w", padx=(0, 12), pady=2)
                controls.append(entry)
            button = self.ttk.Button(times, text="选择时段", command=partial(self.pick_window, kind, slot))
            button.grid(row=row, column=3, sticky="w", pady=2)
            controls.append(button)
            entries[slot] = controls
        return values, entries

    def pick_dates(self, kind):
        """为标量签到类型 kind 打开日期弹窗，确认后更新表单。无返回值。"""
        today = beijing_now().date()
        if kind == "normal":
            fields, minimum, maximum = self.normal_fields, today, None
        else:
            minimum = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
            fields, maximum = self.makeup_fields, today - timedelta(days=1)
        picker = CalendarDialog(
            self.root, self.tk, self.ttk, fields["dates"], minimum, maximum, kind == "normal" and self.edit_id is not None,
        )
        self.root.wait_window(picker.window)
        if picker.result is not None:
            self.set_dates(fields, picker.result)

    def set_dates(self, fields, dates):
        """更新表单 fields 的 N 天日期与摘要。无返回值。"""
        fields["dates"] = dates
        shown = "、".join(day.isoformat() for day in dates[:2])
        if len(dates) > 2:
            shown += f" 等 {len(dates)} 天"
        fields["date_text"].set(shown or "尚未选日期")

    def pick_window(self, kind, slot):
        """为签到类型 kind 的早晚标记 slot 打开时间表格。无返回值。"""
        fields = self.normal_fields if kind == "normal" else self.makeup_fields
        try:
            start, end = (time.fromisoformat(value.get().strip()) for value in fields[slot])
        except ValueError:
            start, end = (time.fromisoformat(value) for value in self.remembered_windows.get((kind, slot), DEFAULT_WINDOWS[slot]))
        picker = TimeWindowDialog(self.root, self.tk, self.ttk, SLOT_NAME[slot], start, end, kind == "makeup")
        self.root.wait_window(picker.window)
        if picker.result is not None:
            self.set_window_fields(fields[slot], picker.result)
            self.remember_window(kind, slot, fields[slot])

    def set_window_fields(self, variables, bounds):
        """向两个输入变量 variables 填入秒级时段 bounds。无返回值。"""
        self.setting_windows = True
        try:
            for variable, value in zip(variables, bounds):
                variable.set(value)
        finally:
            self.setting_windows = False

    def remember_window(self, kind, slot, variables, *_trace):
        """保存用户填写的早晚时段。kind、slot 为无单位标签，variables 含起止时间。无返回值。"""
        if self.setting_windows:
            return
        try:
            bounds = tuple(time.fromisoformat(value.get().strip()).strftime("%H:%M:%S") for value in variables)
        except ValueError:
            return  # 键入一半的时刻沿用最近可用值。
        if bounds[0] > bounds[1]:
            return
        try:
            save_time_window(kind, slot, bounds)
        except OSError:
            self.notice.set("当前 Windows 用户的时段设置暂时无法保存。")
            return
        self.remembered_windows[(kind, slot)] = bounds

    def button(self, parent, title, action, primary=False):
        """创建一个按钮。parent 为容器，title 为标量文字，action 为回调，primary 为无量纲样式标志。

        返回单个 Tk 按钮部件。
        """
        button = self.ttk.Button(parent, text=title, command=action, style="Primary.TButton" if primary else "TButton")
        self.action_buttons.append(button)
        return button

    def fields(self, variables, slots):
        """读取表单变量映射 variables 和一至两个早晚标记 slots，返回日期序列和起止秒级时间。"""
        days = [day.isoformat() for day in variables["dates"]]
        if not days:
            raise CheckinError("请在日历中选择至少一个日期。")
        if not slots:
            raise CheckinError("请选择要补签的时段。")
        start, end = (value.get().strip() for value in variables[slots[0]])
        result = {"days": days, "start": start, "end": end, "slot": slots[0]}
        if len(slots) == 2:
            result["evening_start"], result["evening_end"] = (value.get().strip() for value in variables[slots[1]])
        return result

    def close(self):
        """关闭界面并释放后台线程池。无输入，无返回值。"""
        self.executor.shutdown(wait=False)
        self.read_executor.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def selected(self):
        """仅在选中单条记录时返回该记录，否则返回 None。无输入，无物理单位。"""
        rows = self.selected_rows()
        return rows[0] if len(rows) == 1 else None

    def selected_rows(self):
        """返回当前选中的 N 条记录。无输入，无物理单位。"""
        tree = self.active_tree()
        return [self.jobs[row_id] for row_id in tree.selection()] if tree is not None else []

    def checked_rows(self):
        """返回当前页勾选的 N 条可见记录。无输入，无物理单位。"""
        kind = self.active_kind()
        if kind not in self.trees:
            return []
        return [self.jobs[row_id] for row_id in self.trees[kind].get_children() if row_id in self.checked[kind]]

    def active_kind(self):
        """返回当前标签页标识，标量字符串。无输入。"""
        return self.tab_kinds[self.tabs.select()]

    def active_tree(self):
        """返回当前计划列表的 Treeview 或 None。无输入，无物理单位。"""
        return self.trees.get(self.active_kind())

    def show_detail(self, event=None):
        """显示选中项结果。event 为 Tk 事件或 None，无返回值。"""
        if event is not None and event.widget != self.active_tree():
            return
        rows = self.selected_rows()
        if len(rows) == 1 and rows[0]["detail"]:
            self.notice.set(result_text(rows[0]))
        elif len(rows) > 1:
            self.notice.set(f"已选 {len(rows)} 条。可为所选失败记录重新补签。")

    def invoke(self, command, **inputs):
        """安排命令 command 在后台执行。inputs 为参数映射，无返回值。"""
        if command in {"wallet", "cultivate"} and self.startup_wallet is not None:
            self.discard_startup_wallet()
            self.balance_text.set("余额待查询")
        self.busy = True
        self.poll_future = None  # 此前开始的轮询快照不覆盖新命令的结果。
        for button in self.action_buttons:
            button.state(["disabled"])
        if command != "list":
            self.notice.set("处理中…")
        future = self.executor.submit(self.execute_and_list, command, inputs)
        self.root.after(75, self.finish, future, command)

    def execute_and_list(self, command, inputs, observe=True):
        """执行 command 并读取状态。inputs 为参数映射，observe 为是否推送中间状态的布尔值。

        返回 (操作结果, N 条计划)。
        """
        result = operate(command, on_update=self.updates.put if observe else None, **inputs)
        if command in FRUIT_COMMANDS or command in FARM_COMMANDS:
            return result, None
        return result, result if command in {"list", "poll-makeup"} else operate("list")

    def finish(self, future, command):
        """展示后台命令结果。future 为任务对象，command 为标量命令，无返回值。"""
        latest = None
        while True:
            try:
                latest = self.updates.get_nowait()
            except Empty:
                break
        if latest is not None:
            self.draw_rows(latest, None)
        if not future.done():
            self.root.after(75, self.finish, future, command)
            return
        self.busy = False
        for button in self.action_buttons:
            button.state(["!disabled"])
        self.update_fruit_buttons()
        self.farm.update_buttons()
        try:
            result, rows = future.result()
            if command in FARM_COMMANDS:
                self.farm.render(command, result)
                self.notice.set("")
                return
            if command in FRUIT_COMMANDS:
                self.finish_fruit(command, result)
                return
        except (CheckinError, ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
            self.notice.set(str(exc))
            self.dialog.showerror(APP_NAME, str(exc), parent=self.root)
            return
        focus_id = None
        if command in {"makeup-preview", "retry-makeup"}:
            focus_id = result[0]["id"]
            self.current_makeup = {row["id"] for row in result}
            self.checked["makeup"] = set(self.current_makeup)
            self.show_makeup_history = False
        elif command == "redraw":
            focus_id = result["id"]
        elif command in {"plan", "edit"} and result:
            focus_id = result[0]["id"]
            self.clear_edit()
        self.draw_rows(rows, focus_id)
        if command in {"makeup-preview", "retry-makeup"}:
            subtotal = sum(row["quoted_cost"] for row in result)
            self.notice.set(f"已预览 {len(result)} 笔，单项合计 {subtotal} 果果。确认时显示打包费。")
        elif command == "makeup-quote":
            count = len(result["plan_ids"])
            prompt = (
                f"提交勾选的 {count} 笔补签？\n"
                f"单项合计 {result['subtotal']} 果果，打包费 {result['packing_fee']} 果果。\n"
                f"确认总额 {result['total']} 果果。"
            )
            if self.dialog.askyesno("确认补签费用", prompt, parent=self.root):
                self.invoke(
                    "makeup-confirm", batch_id=None, plan_ids=result["plan_ids"],
                    total=result["total"], expected=result["expected"],
                )
        elif command == "makeup-confirm":
            states = Counter(row["state"] for row in result)
            self.notice.set(f"已签到 {states['succeeded']} 笔，处理中 {states['pending']} 笔，失败 {states['failed']} 笔。")
        elif command in {"enable-day", "enable-selected"}:
            self.notice.set(f"已启用 {len(result)} 条签到计划。")
        elif command == "redraw":
            chosen = job_time(result, "chosen_at").strftime("%H:%M:%S")
            detail = ("后台任务已更新。" if result["state"] == "scheduled" else "") + result["detail"]
            self.notice.set(f"新时刻 {chosen}。{detail}")
        elif command == "retry":
            self.notice.set(result_text(result))
        elif command in {"cancel", "cancel-selected"}:
            self.notice.set("已取消选中的未提交计划。")
        elif command == "archive":
            if result:
                self.notice.set(f"已把 {len(result)} 条已签到的记录移入历史排程。")
            else:
                self.notice.set("当前排程中没有已签到的记录。")
        elif command in {"plan", "edit"}:
            self.notice.set("已保存。可选择该日期并启用当天计划。")

    def poll_visible(self):
        """轮询可见整单及本地状态，把变化应用到现有行。无输入，无返回值。"""
        self.root.after(2000, self.poll_visible)
        if self.busy:
            return
        if self.active_kind() == "farm" and self.farm.tick():
            return
        self.update_fruit_buttons()
        if self.poll_future is not None:
            if not self.poll_future.done():
                return
            try:
                _, rows = self.poll_future.result()
            except (CheckinError, ValueError, OSError, sqlite3.Error):
                pass
            else:
                self.draw_rows(rows, None)
            self.poll_future = None
        orders = {
            self.jobs[row_id]["order_id"] for row_id in self.trees["makeup"].get_children()
            if self.jobs[row_id]["state"] == "pending" and self.jobs[row_id]["order_id"]
        }
        self.poll_future = self.executor.submit(self.execute_and_list, "poll-makeup", {"order_ids": sorted(orders)}, False)

    def toggle_makeup_view(self):
        """切换当前补签预览和历史记录。无输入，无返回值。"""
        self.show_makeup_history = not self.show_makeup_history
        self.draw_rows(list(self.jobs.values()), None)
        self.notice.set("正在查看历史记录。" if self.show_makeup_history else "正在查看当前补签预览。")

    def toggle_normal_view(self):
        """切换定时签到中的当前排程和历史排程。无输入，无返回值。"""
        self.show_normal_history = not self.show_normal_history
        self.draw_rows(list(self.jobs.values()), None)
        self.notice.set("正在查看历史排程。" if self.show_normal_history else "正在查看当前排程。")

    def archive_finished(self):
        """把已签到的排程移入历史排程。无输入，无返回值。"""
        finished = [
            row for row in self.jobs.values()
            if row["kind"] == "normal" and row["state"] == "succeeded" and not row.get("archived")
        ]
        if not finished:
            self.notice.set("当前排程中没有已签到的记录。")
            return
        prompt = f"把 {len(finished)} 条已签到的记录移入历史排程？当前排程只保留尚未完成的计划。"
        if self.dialog.askyesno("归档已完成", prompt, parent=self.root):
            self.invoke("archive")

    def draw_rows(self, rows, focus_id):
        """原位更新两个列表。rows 为 N 条记录，focus_id 为选中编号或 None。无返回值。"""
        self.jobs = {row["id"]: row for row in rows}
        makeup = [row for row in rows if row["kind"] == "makeup"]
        if self.current_makeup is None and makeup:
            latest = max(makeup, key=lambda row: row.get("sequence", 0))["batch_id"]
            self.current_makeup = {row["id"] for row in makeup if row["batch_id"] == latest}
            self.checked["makeup"].update(
                row["id"] for row in makeup if row["id"] in self.current_makeup and row["state"] in {"quoted", "approved"}
            )
        self.update_tree("normal", [
            row for row in rows if row["kind"] == "normal" and bool(row.get("archived")) == self.show_normal_history
        ])
        self.update_tree("makeup", [
            row for row in makeup if self.show_makeup_history or row["id"] in self.current_makeup
        ])
        if focus_id in self.jobs:
            tree = self.trees[self.jobs[focus_id]["kind"]]
            if tree.exists(focus_id):
                tree.selection_set(focus_id)
                tree.see(focus_id)

    def update_tree(self, kind, rows):
        """按无单位 kind 和 N 条 rows 更新一张列表，保留已有行和勾选。无返回值。"""
        tree = self.trees[kind]
        visible = {row["id"] for row in rows}
        self.checked[kind].intersection_update(visible)
        obsolete = [row_id for row_id in tree.get_children() if row_id not in visible]
        if obsolete:
            tree.delete(*obsolete)
        for index, row in enumerate(rows):
            first, last = (job_time(row, field).strftime("%H:%M:%S") for field in ("window_start", "window_end"))
            chosen = job_time(row, "chosen_at").strftime("%H:%M:%S")
            cost = row["paid_cost"] if row["paid_cost"] is not None else row["quoted_cost"]
            cost_text = str(cost) if cost is not None else f"上限 {row['max_cost']}"
            label = ("补" if kind == "makeup" else "") + SLOT_NAME[row["slot"]]
            state = "处理中" if row["order_id"] and row["state"] == "pending" else STATUS[row["state"]]
            mark = "☑" if row["id"] in self.checked[kind] else "☐"
            values = (mark, label, row["day"], f"{first}–{last}", chosen, cost_text, state, result_text(row))
            style = ("stripe",) if index % 2 else ()
            row_id = row["id"]
            if tree.exists(row_id):
                if tuple(map(str, tree.item(row_id, "values"))) != values or tuple(tree.item(row_id, "tags")) != style:
                    tree.item(row_id, values=values, tags=style)
                if tree.index(row_id) != index:
                    tree.move(row_id, "", index)
            else:
                tree.insert("", index, iid=row_id, values=values, tags=style)
        self.show_checks(kind)

    def refresh(self):
        """刷新计划和令牌配置状态。无输入，无返回值。"""
        self.update_credential_badge()
        self.invoke("list")

    def read_async(self, work, done, **inputs):
        """执行后台读取。work 为读取函数，done 为界面回调，inputs 为参数映射，返回一个 Future 对象。"""
        future = self.read_executor.submit(work, **inputs)
        self.root.after(75, self.receive_read, future, done)
        return future

    def receive_read(self, future, done):
        """在界面线程交付异步结果。future 为读取任务，done 为回调，无返回值。"""
        if not future.done():
            self.root.after(75, self.receive_read, future, done)
        elif not future.cancelled():
            done(future)

    def load_startup_wallet(self):
        """打开应用后使用当前站点和令牌读取一次余额。无输入，无返回值。"""
        if not self.origin or not windows_setting("HOLA_API_TOKEN"):
            return
        try:
            api = HolaApi(self.origin, module="fruit")
        except (CheckinError, OSError):
            self.balance_text.set("余额查询失败")
            return
        self.balance_text.set("余额查询中…")
        self.startup_wallet = self.read_async(api.wallet, self.finish_startup_wallet)

    def discard_startup_wallet(self):
        """放弃旧账号或旧余额查询的结果。无输入，无返回值。"""
        if self.startup_wallet is not None:
            self.startup_wallet.cancel()
            self.startup_wallet = None

    def finish_startup_wallet(self, future):
        """应用启动余额结果。future 为返回果果账户字典的任务，无返回值。"""
        if future is not self.startup_wallet:
            return
        self.startup_wallet = None
        try:
            self.finish_fruit("wallet", future.result(), notify=False)
        except (CheckinError, KeyError, OSError, TypeError, ValueError):
            self.balance_text.set("余额查询失败")

    def finish_release(self, future):
        """显示 GitHub 版本检查。future 为返回发布标签与版本顺序的任务，无返回值。"""
        self.release_future = None
        try:
            release = future.result()
            if release is None:
                status = "GitHub 暂无正式发布"
            else:
                tag, order = release
                self.release_url = f"{GITHUB_URL}/releases/tag/{quote(tag, safe='')}"
                if order > 0:
                    status = f"发现更新 {tag}"
                elif order == 0:
                    status = "已是最新正式版"
                else:
                    status = f"GitHub 最新正式版 {tag}"
        except (CheckinError, OSError, KeyError, TypeError, ValueError) as exc:
            status = str(exc) if isinstance(exc, CheckinError) else "暂时无法检查 GitHub 更新"
        self.release_text.set(f"本机 v{APP_VERSION} · {status}")

    def open_release(self):
        """在浏览器中打开显示的 GitHub 发布页。无输入，无返回值。"""
        webbrowser.open_new_tab(self.release_url)

    def recheck_release(self):
        """重新请求 GitHub 版本检查。无输入，无返回值。"""
        if self.release_future is not None and not self.release_future.done():
            self.notice.set("正在检查 GitHub 更新，请稍候。")
            return
        self.release_text.set(f"本机 v{APP_VERSION} · 检查 GitHub 更新…")
        self.notice.set("正在重新检查 GitHub 更新…")
        self.release_future = self.read_async(latest_github_release, self.finish_release)

    def refresh_wallet(self):
        """向站点刷新果果余额和耕种状态。无输入，无返回值。"""
        self.invoke("wallet", origin=self.origin)

    def cultivate(self):
        """提交用户点击的今日耕种。无输入，无返回值。"""
        self.invoke("cultivate", origin=self.origin)

    def pick_ledger_date(self, field):
        """用日历填写记录起始或截止日期的单个控件 field。无返回值。"""
        today = beijing_now().date()
        picker = CalendarDialog(
            self.root, self.tk, self.ttk, [date.fromisoformat(field.get())],
            statement_start_date(today), today, True,
        )
        self.root.wait_window(picker.window)
        if picker.result:
            field.set(picker.result[0].isoformat())
            self.update_fruit_buttons()

    def ledger_filters(self):
        """返回选择的起始日、截止日和收支方向。日期均为标量北京时间字符串。"""
        return self.ledger_start.get(), self.ledger_end.get(), FRUIT_DIRECTIONS[self.ledger_direction.get()]

    def query_ledger(self, step=0):
        """查询账单。step 为上一页、第一页或下一页的无量纲位移。无返回值。"""
        filters = self.ledger_filters()
        page, cursors = 0, [None]
        if step:
            if filters != self.ledger_query:
                self.notice.set("查询条件已变化，请点「查询流水」。")
                return
            page, cursors = self.ledger_page + step, list(self.ledger_cursors)
            if page < 0 or (step > 0 and not self.ledger_next):
                return
            if step > 0:
                cursors = cursors[:page] + [self.ledger_next]
        self.ledger_pending = (filters, page, cursors)
        start, end, direction = filters
        self.invoke("statement", origin=self.origin, start=start, end=end, direction=direction, after=cursors[page])

    def update_fruit_buttons(self, event=None):
        """根据当前日期、账单页码和查询条件更新按钮。event 为 Tk 事件或 None。无返回值。"""
        if self.busy:
            return
        same_filters = self.ledger_filters() == self.ledger_query
        self.ledger_previous_button.state(["!disabled"] if same_filters and self.ledger_page > 0 else ["disabled"])
        self.ledger_next_button.state(["!disabled"] if same_filters and self.ledger_next else ["disabled"])
        if self.wallet_day is not None and self.wallet_day != beijing_now().date():
            self.wallet_day = None
            self.cultivated_today = False
            self.cultivation_text.set("刷新余额可查看今日耕种状态。")
        self.cultivate_button.state(["disabled"] if self.cultivated_today else ["!disabled"])

    def show_cultivation(self, data, done):
        """展示耕种状态。data 是站点结果映射，done 为今日已领取的布尔值。无返回值。"""
        self.wallet_day = beijing_now().date()
        self.cultivated_today = done
        streak = data.get("consecutiveDays")
        state = "今日已耕种" if done else "今日可耕种"
        self.cultivation_text.set(state if streak is None else f"{state} · 连续 {streak} 天")

    def finish_fruit(self, command, result, notify=True):
        """渲染果果响应。command 为命令名，result 含果果余额或流水，notify 控制余额成功提示，无返回值。"""
        if command == "statement":
            self.draw_ledger(result)
            self.notice.set("已更新果果流水。")
        else:
            # 余额以本次服务端返回为准，重复耕种回执不叠加奖励。
            self.balance_text.set(f"{int(result['balance']):,} 果果")
            if command == "wallet":
                cultivation = result.get("cultivation") or {}
                if "cultivatedToday" in cultivation:
                    self.show_cultivation(cultivation, cultivation["cultivatedToday"] is True)
                if notify:
                    self.notice.set("已刷新果果余额。")
            else:
                self.show_cultivation(result, True)
                if result["alreadyCultivated"]:
                    self.notice.set("今天已经耕种，余额已更新。")
                else:
                    reward = result.get("reward")
                    if reward is None:
                        reward = sum(int(result.get(key, 0)) for key in ("dailyReward", "weeklyBonus", "monthlyBonus"))
                    self.notice.set(f"今日耕种完成，领取 {int(reward):,} 果果。")
        self.update_fruit_buttons()

    def draw_ledger(self, result):
        """显示站点返回的单页流水 result。金额为果果，时间转换为北京时间。无返回值。"""
        ledger = []
        for item in result["items"]:
            moment = datetime.fromisoformat(item["createdAt"].replace("Z", "+00:00")).astimezone(BEIJING)
            amount = int(item["amount"])
            source = item.get("sourceDisplayName") or item.get("sourceApplication", "")
            tag = "income" if amount > 0 else "expense" if amount < 0 else ""
            values = (moment.strftime("%Y-%m-%d %H:%M:%S"), f"{amount:+,}", f"{int(item['balanceAfter']):,}",
                      source, item.get("description", ""))
            ledger.append((values, tag))
        income, expense = int(result["income"]), int(result["expense"])
        self.ledger_query, self.ledger_page, self.ledger_cursors = self.ledger_pending
        self.ledger_next = result.get("nextCursor")
        self.ledger_tree.delete(*self.ledger_tree.get_children())
        for values, tag in ledger:
            self.ledger_tree.insert("", "end", values=values, tags=(tag,))
        start, end, _ = self.ledger_query
        self.ledger_summary.set(
            f"{start} 至 {end}   收入 {income:,} · 支出 {expense:,} 果果   第 {self.ledger_page + 1} 页"
        )

    def clear_fruit_view(self):
        """令牌更换时重置账户数据显示。无输入，无返回值。"""
        self.discard_startup_wallet()
        self.balance_text.set("余额待查询")
        self.cultivation_text.set("刷新余额可查看今日耕种状态。")
        self.wallet_day = None
        self.cultivated_today = False
        self.ledger_query, self.ledger_next = None, None
        self.ledger_tree.delete(*self.ledger_tree.get_children())
        self.ledger_summary.set("选择日期和收支方向后查询。")
        self.update_fruit_buttons()

    def update_credential_badge(self):
        """显示令牌是否已配置。无输入，无返回值。"""
        configured = bool(windows_setting("HOLA_API_TOKEN"))
        self.credential_status.set("令牌已设置" if configured else "令牌待设置")

    def open_help(self):
        """在应用内打开随附的 UTF-8 使用说明。无输入，无返回值。"""
        from tkinter.scrolledtext import ScrolledText

        try:
            guide = GUIDE_PATH.read_text(encoding="utf-8")
        except OSError:
            self.dialog.showerror("使用说明", f"找不到 {GUIDE_PATH.name}。", parent=self.root)
            return
        window = self.tk.Toplevel(self.root)
        window.title(f"{APP_NAME} · 使用说明")
        window.transient(self.root)
        window.geometry("720x610")
        text = ScrolledText(
            window, wrap="word", font=("Microsoft YaHei UI", 11), relief="flat",
            background="#f8fbfc", foreground="#1e3442", padx=15, pady=12, spacing3=6,
        )
        text.pack(fill="both", expand=True, padx=12, pady=(12, 0))
        text.insert("1.0", guide)
        text.configure(state="disabled")
        self.ttk.Button(window, text="关闭", command=window.destroy).pack(anchor="e", padx=12, pady=10)

    def edit_token(self):
        """遮盖输入并保存当前用户的个人令牌。无输入，无返回值。"""
        from tkinter import simpledialog

        token = simpledialog.askstring(
            "设置令牌", "输入 Hola 个人令牌。签到需要 checkin 权限，果果账户需要 fruit 权限，果果农场需要 farm 权限。",
            show="●", parent=self.root,
        )
        if token is None:
            return
        if not token.strip():
            self.dialog.showerror("设置令牌", "请输入个人令牌。", parent=self.root)
            return
        try:
            save_token(token)
        except OSError:
            self.dialog.showerror("设置令牌", "无法写入当前 Windows 用户的令牌设置。", parent=self.root)
            return
        self.clear_fruit_view()
        self.farm.clear()
        self.update_credential_badge()
        self.notice.set("令牌已保存。")

    def edit_origin(self):
        """设置本机使用的 Hola HTTP 或 HTTPS 基址。无输入，无返回值。"""
        from tkinter import simpledialog

        entered = simpledialog.askstring(
            "设置站点", "输入 Hola 的 HTTP 或 HTTPS 服务基址。", initialvalue=self.origin, parent=self.root,
        )
        if entered is None:
            return
        try:
            address, _ = parse_origin(entered)
            save_origin(address)
        except (CheckinError, OSError) as exc:
            self.dialog.showerror("设置站点", str(exc), parent=self.root)
            return
        self.origin = address
        self.origin_text.set(f"{address}  ·  北京时间 UTC+8")
        self.clear_fruit_view()
        self.farm.clear()
        self.notice.set("站点地址已保存。")

    def remember_cost(self, *_trace):
        """把用户最近输入的整数果果上限保存到本机。trace 为 Tk 变量事件。无返回值。"""
        if self.setting_cost:
            return
        try:
            cost = int(self.cost.get())
            save_cost_limit(cost)
        except ValueError:
            return
        except OSError:
            self.notice.set("当前 Windows 用户的扣费上限暂时无法保存。")
            return
        self.remembered_cost = cost

    def set_form_cost(self, cost):
        """显示计划中的整数果果上限 cost，保留用户最近输入的默认值。无返回值。"""
        self.setting_cost = True
        try:
            self.cost.set(str(cost))
        finally:
            self.setting_cost = False

    def save(self):
        """保存定时签到草稿或编辑结果。无输入，无返回值。"""
        try:
            slots = [self.jobs[self.edit_id]["slot"]] if self.edit_id else list(SLOT_NAME)
            inputs = self.fields(self.normal_fields, slots)
            inputs["max_cost"] = int(self.cost.get())
            if self.edit_id:
                inputs["edit_id"] = self.edit_id
        except (CheckinError, ValueError) as exc:
            self.dialog.showerror("定时签到", str(exc), parent=self.root)
            return
        self.invoke("edit" if self.edit_id else "plan", **inputs)

    def edit(self):
        """载入选中正常签到计划进行编辑。无输入，无返回值。"""
        row = self.selected()
        if not row or row["kind"] != "normal" or row["state"] not in {"draft", "scheduled"}:
            self.notice.set("请选择一条正常签到草稿或已排程的计划。")
            return
        self.edit_id = row["id"]
        self.tabs.select(0)
        first, last = (job_time(row, field).strftime("%H:%M:%S") for field in ("window_start", "window_end"))
        self.set_dates(self.normal_fields, [date.fromisoformat(row["day"])])
        self.set_window_fields(self.normal_fields[row["slot"]], (first, last))
        for period, entries in self.normal_time_entries.items():
            for entry in entries:
                entry.state(["!disabled"] if period == row["slot"] else ["disabled"])
        self.set_form_cost(row["max_cost"])
        self.save_button.configure(text=f"保存{SLOT_NAME[row['slot']]}修改")
        self.notice.set("修改排程后，请再次启用该计划。")

    def clear_edit(self):
        """退出当前计划的编辑状态。无输入，无返回值。"""
        self.edit_id = None
        self.save_button.configure(text="保存早晚草稿")
        for entries in self.normal_time_entries.values():
            for entry in entries:
                entry.state(["!disabled"])

    def new_plan(self):
        """开始新草稿并沿用上次输入的时段。无输入，无返回值。"""
        self.clear_edit()
        self.set_dates(self.normal_fields, [])
        for slot, bounds in DEFAULT_WINDOWS.items():
            self.set_window_fields(self.normal_fields[slot], self.remembered_windows.get(("normal", slot), bounds))
        self.set_form_cost(self.remembered_cost)
        self.notice.set("选择日期，设置早晚签到时段。")

    def preview(self):
        """抽取历史签到时间并向站点试算。无输入，无返回值。"""
        try:
            slots = [slot for slot, enabled in self.makeup_slots.items() if enabled.get()]
            inputs = self.fields(self.makeup_fields, slots)
        except CheckinError as exc:
            self.dialog.showerror("历史补签", str(exc), parent=self.root)
            return
        self.invoke("makeup-preview", origin=self.origin, **inputs)

    def enable(self):
        """启用用户确认的当日可用草稿。无输入，无返回值。"""
        checked = self.checked_rows()
        row = self.selected()
        if checked:
            drafts = [item for item in checked if item["state"] == "draft"]
        elif row:
            drafts = [item for item in self.jobs.values() if item["day"] == row["day"] and item["state"] == "draft"]
        else:
            self.notice.set("请勾选计划，或选中需要启用的日期。")
            return
        if not drafts:
            self.notice.set("所选记录中没有可启用的草稿。")
            return
        costs = "\n".join(f"{item['day']} {SLOT_NAME[item['slot']]}上限 {item['max_cost']} 果果" for item in drafts[:6])
        if len(drafts) > 6:
            costs += f"\n其余 {len(drafts)-6} 条以上限列为准。"
        prompt = f"启用所选 {len(drafts)} 个时段？\n{costs}"
        if self.dialog.askyesno("启用定时签到", prompt, parent=self.root):
            expected = [(item["id"], item["revision"]) for item in drafts]
            inputs = {"origin": self.origin, "expected": expected}
            if checked:
                self.invoke("enable-selected", plan_ids=[item["id"] for item in drafts], **inputs)
            else:
                self.invoke("enable-day", day=row["day"], **inputs)

    def confirm(self):
        """核算勾选的补签和打包费。无输入，无返回值。"""
        rows = self.checked_rows() or self.selected_rows()
        ready = [row["id"] for row in rows if row["state"] in {"quoted", "approved"}]
        if not ready:
            self.notice.set("请先预览补签，然后勾选待确认的条目。")
            return
        self.invoke("makeup-quote", plan_ids=ready)

    def redraw(self):
        """为列表选中且未提交的一条计划重抽时刻。无输入，无返回值。"""
        row = self.selected()
        if not row or not can_redraw(row):
            self.notice.set("请选择一条尚未提交且仍可重抽的计划。")
            return
        self.invoke("redraw", plan_id=row["id"], expected=row["revision"])

    def retry_makeup(self):
        """为选中的失败补签预览新报价，保留原时刻。无输入，无返回值。"""
        rows = [row for row in (self.checked_rows() or self.selected_rows()) if can_retry_makeup(row)]
        if not rows:
            self.notice.set("请勾选已明确失败的补签。结果待核对的请求可用「核对原请求」。")
            return
        self.invoke("retry-makeup", plan_ids=[row["id"] for row in rows])

    def cancel(self):
        """确认并取消选中的未提交计划。无输入，无返回值。"""
        rows = [row for row in (self.checked_rows() or self.selected_rows()) if can_cancel_plan(row)]
        if not rows:
            self.notice.set("请勾选尚未提交的计划。")
            return
        if self.dialog.askyesno("取消计划", f"取消所选的 {len(rows)} 条未提交计划？", parent=self.root):
            self.invoke("cancel-selected", plan_ids=[row["id"] for row in rows])

    def retry(self):
        """确认并核对选中的待确认原请求。无输入，无返回值。"""
        pending = [row for row in (self.checked_rows() or self.selected_rows()) if row["state"] == "pending"]
        if not pending or (len(pending) > 1 and (not pending[0]["order_id"] or len({row["order_id"] for row in pending}) > 1)):
            self.notice.set("「核对原请求」用于已发出、结果仍待确认的签到。请选中对应记录。")
            return
        row = pending[0]
        prompt = "使用原操作编号和原金额重送请求？如果原请求尚未送达，服务端可能在这次处理。"
        if row["order_id"]:
            prompt = "查询原补签单？如果站点查不到，应用会用原编号和金额重送原单。"
        if self.dialog.askyesno("核对原请求", prompt, parent=self.root):
            self.invoke("retry", plan_id=row["id"])


def launch_desktop():
    """启动桌面界面和消息循环。无输入，关闭后无返回值。"""
    import tkinter as tk
    from tkinter import messagebox, ttk

    window = tk.Tk()
    if os.name == "nt" and ICON_PATH.is_file():
        try:
            # 为主窗口显式指定任务栏图标，并为后续对话框设定默认值。
            icon_file = str(ICON_PATH)
            window.iconbitmap(default=icon_file)
            window.iconbitmap(icon_file)
        except tk.TclError:
            pass
    Desktop(window, tk, ttk, messagebox)
    window.mainloop()


def main(argv=None):
    """以无参数启动界面，或执行参数序列 argv。输出整数进程退出码，无单位。"""
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        launch_desktop()
        return 0
    worker = argv[0] in {"_run", "_farm-run"}
    try:
        if worker:
            if argv[0] == "_farm-run":
                operate("_farm-run")
            else:
                operate("_run", plan_id=argv[1], revision=int(argv[2]))
            return 0
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding="utf-8")
        inputs = vars(cli_parser().parse_args(argv))
        command = inputs.pop("command")
        inputs.pop("allow_http", None)  # 兼容旧版 Agent 的命令行参数。
        if command in {"enable", "enable-day", "makeup-preview"}:
            inputs["origin"] = origin_setting()
        result = operate(command, **inputs)
        print(json.dumps({"ok": True, "result": public_result(result)}, ensure_ascii=False))
        return 0
    except (CheckinError, ValueError, OSError, sqlite3.Error) as exc:
        if not worker:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
