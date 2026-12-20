"""桌面与 CLI 共享的命令路由，所有界面调用均在工作线程完成。"""

from contextlib import closing

from core.settings import DB_PATH, CheckinError, FARM_COMMANDS, FISHING_COMMANDS, FRUIT_COMMANDS, origin_setting
from core.api import HolaApi, close_connection
from core.storage import open_db
from core.checkin import Checkin
from core.farm import operate_farm, run_farm_worker
from core.fishing import operate_fishing
from core.bistro import operate_bistro
from core.settings import BISTRO_COMMANDS


def operate(command, on_update=None, **inputs):
    """输入 command 为命令名、on_update 为回调、inputs 为参数映射，均无单位。返回对应命令的结果。"""
    try:
        return dispatch(command, on_update, **inputs)
    finally:
        close_connection()


def dispatch(command, on_update=None, **inputs):
    """执行界面和命令行共用的操作。command 为标量命令，inputs 是命令参数映射。

    on_update 为可选列表回调。返回一条或 N 条计划记录，内部排程命令无返回值。
    """
    if command in BISTRO_COMMANDS or command == "_bistro-run":
        return operate_bistro(command, **inputs)
    if command == "_farm-run":
        return run_farm_worker()
    if command in FARM_COMMANDS:
        return operate_farm(command, **inputs)
    if command in FISHING_COMMANDS or command == "_fishing-run":
        return operate_fishing(command, on_update=on_update, **inputs)
    if command in FRUIT_COMMANDS:
        origin = inputs.pop("origin", None) or origin_setting()
        api = HolaApi(origin, module="fruit")
        return getattr(api, command)(**inputs)
    if not DB_PATH.is_file() and command not in {"plan", "makeup-preview", "immediate-quote", "immediate"}:
        if command in {"list", "poll-makeup", "archive"}:
            return []
        if command == "_run":
            return None
        raise CheckinError("请先保存一条计划。")
    memory = command == "immediate-quote" and not DB_PATH.is_file()
    if not memory and not DB_PATH.parent.exists():
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_db(":memory:" if memory else DB_PATH)) as db:
        app = Checkin(db, on_update=on_update, history_limit=inputs.pop("history_limit", None))
        actions = {
            "list": app.listing,
            "plan": app.save_normal,
            "edit": app.save_normal,
            "enable": app.enable,
            "enable-day": app.enable_day,
            "cancel": app.cancel,
            "makeup-preview": app.preview_makeup,
            "makeup-confirm": app.confirm_makeup,
            "retry-makeup": app.preview_retry_makeup,
            "makeup-quote": app.makeup_quote,
            "poll-makeup": app.poll_makeup,
            "enable-selected": app.enable_selected,
            "cancel-selected": app.cancel_selected,
            "redraw": app.redraw,
            "retry": app.retry,
            "receipt": app.apply_receipt,
            "_run": app.run_normal,
            "archive": app.archive_finished,
            "immediate-quote": app.immediate_quote,
            "immediate": app.immediate,
        }
        return actions[command](**inputs)
