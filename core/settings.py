"""运行路径、北京时间及当前用户的站点偏好。"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import urlsplit


SCRIPT = Path(__file__).resolve().parents[1] / "hola_checkin.py"
APP_NAME = "Hola"
APP_VERSION = "1.7.1"
GITHUB_REPO = "LouistinSnow/HolaCheckin"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
FROZEN = getattr(sys, "frozen", False)
DATA_DIR = (
    Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "HolaCheckin"
    if FROZEN
    else SCRIPT.parent
)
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
FARM_MODES = {"off": "暂停种植（浇水收菜）", "orders": "订单交付", "crop": "指定作物"}
# 没有 sell 字段的旧配置沿用原出售范围。是否暂停全部由 FarmState.active 单独决定。
FARM_DEFAULTS = {"mode": "off", "crop": "", "spareCrop": "", "feed": False, "steal": False}
FARM_COMMANDS = {
    "farm-status",
    "farm-settings",
    "farm-options",
    "farm-pause-breeding",
    "farm-once",
    "farm-feed",
    "farm-land",
    "farm-reconcile",
    "farm-view",
    "farm-action",
    "farm-pause",
    "farm-resume",
}
FARM_RECHECK_SECONDS = 300
_TASK_USER = sha256(
    "\\".join(os.environ.get(name, "").casefold() for name in ("USERDOMAIN", "USERNAME")).encode("utf-8")
).hexdigest()[:12]
FARM_TASK = "HolaCheckin-Farm-" + _TASK_USER
FISHING_TASK = "HolaCheckin-Fishing-" + _TASK_USER
BISTRO_TASK = "HolaCheckin-Bistro-" + _TASK_USER
BISTRO_COMMANDS = {"bistro-view", "bistro-action", "bistro-settings", "bistro-once", "bistro-reconcile",
                   "bistro-pause", "bistro-status", "bistro-discard"}
FISHING_COMMANDS = {
    "fishing-status", "fishing-view", "fishing-start", "fishing-pause",
    "fishing-practice", "fishing-reconcile", "fishing-sell", "fishing-lock", "fishing-upgrade",
}
STATUS = {
    "draft": "草稿",
    "scheduled": "已排程",
    "site_exists": "站点已有签到",
    "quoted": "待确认",
    "approved": "已确认",
    "price_changed": "费用变化",
    "pending": "结果待核对",
    "succeeded": "已签到",
    "failed": "失败",
    "missed": "已错过",
    "cancelled": "已取消",
    "held": "手动打卡待核对",
}

ACTIVE_MAKEUP_RETRY = """(state IN ('quoted','approved','pending','succeeded')
                          OR (state='price_changed' AND request_body IS NULL))"""


class CheckinError(Exception):
    """可向用户显示的应用错误。"""


class ReadUnavailable(CheckinError):
    """尚未提交时，允许在原窗口内重新检查的临时读取错误。"""

    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


class FarmRateLimited(CheckinError):
    """农场服务要求降低请求频率。"""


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
        except OSError:
            pass
    return os.environ.get(name, "").strip()


def load_time_windows():
    """读取当前用户在两个标签页的最近时段。返回 (签到类型, 早晚) 到开始及结束时间字符串的映射。"""
    preferences = {}
    if DB_PATH.is_file():
        try:
            with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
                # 首次升级时，已有计划可提供比内置默认值更符合用户习惯的时段。
                # 即时打卡的核对截止时刻并非用户选择的签到时段。
                scheduled = (
                    "WHERE manual_at IS NULL" if db.execute("PRAGMA user_version").fetchone()[0] >= 6 else ""
                )
                rows = db.execute(
                    f"""SELECT kind, slot, substr(window_start, 12, 8), substr(window_end, 12, 8) FROM plans
                       WHERE rowid IN (SELECT MAX(rowid) FROM plans {scheduled} GROUP BY kind, slot)"""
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
                scheduled = (
                    "AND manual_at IS NULL" if db.execute("PRAGMA user_version").fetchone()[0] >= 6 else ""
                )
                row = db.execute(
                    f"SELECT max_cost FROM plans WHERE kind='normal' AND max_cost IS NOT NULL {scheduled} ORDER BY rowid DESC LIMIT 1",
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
    previous = origin_setting()
    if not get_option("LegacyOrigin"):
        set_option("LegacyOrigin", previous or windows_setting("HOLA_API_URL") or "-")
    if previous and previous != address:
        # 首次切站前只给原站点接管旧版全局配置，绝不带到新站。
        old = token_for(previous)
        if old:
            save_token(old, previous)
    set_option("ApiOrigin", address)


def get_option(name, default=""):
    """读取应用偏好。输入 name 为键名、default 为默认值，输出单个字符串，均无单位。"""
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_PREFERENCES) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            pass
    return default


def set_option(name, value):
    """保存当前用户偏好。输入 name、value 分别为单个键名、字符串值，均无单位。无返回值。"""
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def site_id(origin):
    """为完整基址（含部署路径）生成键。输入 origin 为标量站点地址，输出标量摘要，无单位。"""
    return sha256(origin.rstrip("/").encode("utf-8")).hexdigest()


def token_for(origin):
    """读取指定站点的凭据。输入 origin 为标量完整地址，输出标量令牌或空字符串，无单位。"""
    if not origin:
        return ""
    scoped = get_option("Token_" + site_id(origin))
    if scoped:
        return scoped
    # 兼容旧版环境变量。没有明确归属的令牌不能借切站传给另一站点。
    source = get_option("LegacyOrigin") or get_option("ApiOrigin") or windows_setting("HOLA_API_URL")
    if source.rstrip("/") == origin.rstrip("/"):
        return windows_setting("HOLA_API_TOKEN")
    return ""


def save_token(token, origin=None):
    """按站点记录令牌。输入 token 为标量凭据，origin 为可选标量基址，均无单位。无返回值。"""
    site = origin or origin_setting()
    if not site:
        raise CheckinError("请先设置站点，再保存此站点的令牌。")
    set_option("Token_" + site_id(site), token.strip())


def identity_key(origin, token):
    """输入 origin 为基址、token 为凭据，均为无单位标量。返回绑定账号缓存键字符串。"""
    return "Binding_" + sha256((origin + "\n" + token).encode()).hexdigest()


def known_account(origin):
    """读取当前凭据最近核实的签到账号。输入 origin 为标量基址。输出账号摘要或空字符串，无单位。"""
    return get_option(identity_key(origin, token_for(origin))) if origin else ""
