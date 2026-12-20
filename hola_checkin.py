"""Hola 桌面、命令行和旧版 Windows 计划任务共用入口。"""

import argparse
import io
import json
import sqlite3
import sys

from core.settings import APP_NAME, APP_VERSION, FRUIT_DIRECTIONS, SLOT_NAME, CheckinError, origin_setting
from core.operations import operate
from core.checkin import Checkin
from core.storage import open_db
from core.api import HolaApi
from core.scheduler import WindowsScheduler
from core.farm import Farm
from core.timing import date_windows, pick_time, time_window

# 延续 v1.1 的脚本导入方式，计划任务和命令行沿用原模块路径。
__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "Checkin",
    "HolaApi",
    "Farm",
    "WindowsScheduler",
    "open_db",
    "operate",
    "date_windows",
    "pick_time",
    "time_window",
    "main",
]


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
        "plan_ids",
        nargs="+",
        metavar="失败计划编号",
    )
    wallet = commands.add_parser("wallet", help="读取果果余额和今日耕种状态")
    statement = commands.add_parser("statement", help="按日期和方向查询一页果果流水")
    statement.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    statement.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    statement.add_argument("--direction", choices=FRUIT_DIRECTIONS.values(), default="all")
    statement.add_argument("--after", metavar="游标")
    statement.add_argument("--snapshot", metavar="入账上限")
    cultivate = commands.add_parser("cultivate", help="提交当前账号的今日耕种")
    commands.add_parser("farm-status", help="读取果果农场状态和自动设置")
    commands.add_parser("fishing-status", help="只读查询果果渔场和托管状态")
    commands.add_parser("bistro-status", help="只读查询果果小馆营业情况和托管状态")
    for operation in (enable, enable_day, preview, wallet, statement, cultivate):
        operation.add_argument("--allow-http", action="store_true", help=argparse.SUPPRESS)
    return parser


def public_result(result):
    """将一条或 N 条内部结果 result 转成命令行 JSON 数据，返回记录或 None，无单位。"""
    if isinstance(result, list):
        return [public_result(row) for row in result]
    if isinstance(result, dict):
        return {
            key: value
            for key, value in result.items()
            if key not in {"account_key", "request_body", "attempt_id"}
        }
    return result


def main(argv=None):
    """以无参数启动界面，或执行参数序列 argv。输出整数进程退出码，无单位。"""
    argv = sys.argv[1:] if argv is None else argv
    # pythonw / windowed 环境没有标准错误流，第三方控件仍可能输出字体回退提示。
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    if argv == ["--self-test", "--checkin-read"]:
        # 仅显式指定时使用已保存的个人令牌。两次 GET，不打开计划库或输出个人数据。
        from core.checkin import calendar_today

        try:
            api = HolaApi(origin_setting())
            calendar_today(api.calendar())
            api.history()
        except (CheckinError, OSError, ValueError):
            return 1
        return 0
    if argv == ["--self-test", "--check-updates"]:
        # 仅显式启用时从成品 EXE 验证公开发布信息，不启动桌面、安装更新或访问账户。
        from core.releases import release_info

        try:
            info = release_info()
        except (CheckinError, OSError, ValueError, KeyError, TypeError):
            return 1
        return 0 if info and info["asset"] else 2
    if not argv or argv in (["--self-test"], ["--self-test", "--messages"], ["--self-test", "--tray"]):
        from ui.dpi import enable_dpi

        enable_dpi()
    if argv == ["--self-test", "--tray"]:
        from ui.tray import smoke_test

        return smoke_test()
    if not argv:
        from ui.desktop import launch_desktop

        launch_desktop()
        return 0
    if argv in (["--self-test"], ["--self-test", "--messages"]):
        # 打包烟雾测试只加载资源和内存库，不读取站点、令牌或本地签到计划。
        import tkinter as tk
        from contextlib import closing
        from ui.theme import setup, logo, Action
        from ui.scenery import SCENES, Scene
        from core.releases import github_tls_context
        from core.settings import GUIDE_PATH, ICON_PATH
        from ui.webhost import HERE, host_path
        from ui.account_card import SKINS, WALLET, designs, resource
        from ui.atlas_art import CROPS, FISH, thumbnail
        from ui.bistro_art import PLATES, portrait
        from ui.bistro_hearth import kitchen

        github_tls_context()  # 在打包时就发现证书资源遗漏或损坏。
        if kitchen((110, 62)).getbbox() is None:
            return 2
        with closing(open_db(":memory:")) as db:
            db.execute("SELECT id FROM plans").fetchall()
        root = tk.Tk()
        root.withdraw()
        setup(root)
        logo(root).pack()
        Action(root, "立即打卡", root.quit).pack()
        for kind in SCENES:
            scene = Scene(root, kind, 150)
            scene.backdrop(600, 150)
            scene.destroy()
        root.update_idletasks()
        if "--messages" in argv:
            from ui.messaging import smoke_test
            if not smoke_test(root):
                root.destroy()
                return 3
        root.destroy()
        assets = [GUIDE_PATH, ICON_PATH, *(HERE / "messages" / name for name in
                  ("index.html", "style.css", "common.js", "notifications.js", "chat.js", "cards.js", "people.js", "extras.js",
                   "conversation.js", "games.js", "media.js", "emojis.js",
                   "appearance.js", "skins/artwork.js", "skins/bubbles.css", "skins/cards.css", "skins/portraits.css"))]
        emoji_dir = HERE / "messages" / "emoji"
        stills = list(emoji_dir.glob("*-still.webp"))
        if len(stills) != 12:
            return 2
        assets.extend(stills)
        assets.extend(path.with_name(path.name.replace("-still.webp", ".webp")) for path in stills)
        colors, faces, portraits = designs()
        if not colors or not faces or not portraits:
            return 2
        sprites = (*CROPS.values(), *FISH.values(), *PLATES.values(), portrait("shi"), portrait("rare", True))
        if any(not thumbnail(sprite, 48, 36).getbbox() for sprite in sprites):
            return 2
        assets.extend(WALLET / (key + ".webp") for key in colors)
        # 校验单文件包中是否包含 WebP 解码器和各类装扮。
        if any(resource(path) is None for path in (SKINS / "av-stag.webp", SKINS / "b-dragon.webp",
                                                    SKINS / "c-tide.webp", WALLET / "faces.webp", WALLET / "c-tide.webp")):
            return 2
        if getattr(sys, "frozen", False):
            assets.extend(host_path().with_name(name) for name in
                          ("HolaView.exe", "Microsoft.Web.WebView2.WinForms.dll",
                           "Microsoft.Web.WebView2.Core.dll", "WebView2Loader.dll"))
        return 0 if all(item.is_file() for item in assets) else 2
    worker = argv[0] in {"_run", "_farm-run", "_fishing-run", "_bistro-run"}
    try:
        if worker:
            if argv[0] in {"_farm-run", "_fishing-run", "_bistro-run"}:
                operate(argv[0])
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
