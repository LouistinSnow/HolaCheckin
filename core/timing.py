"""签到时间窗、状态和报价展示。"""

from datetime import date, datetime, time, timedelta
from secrets import randbelow

from core.settings import BEIJING, SECOND, CheckinError


class NotStarted(CheckinError):
    """仅表示本日尚无可用秒，允许多日预览保留其他有效时段。"""


def makeup_end(first, last, now):
    """当前秒不参与抽取，即使系统时钟已走过该秒的一部分。"""
    last = min(last, now.replace(microsecond=0) - SECOND)
    if first > last:
        raise NotStarted("今天所选时段尚未到达，只能补签当前秒之前的时间。")
    return last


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
        if not previous_month <= target <= now.date():
            raise CheckinError(f"{day} 的补签日期须在 {previous_month} 至今天之间。")
        first = max(first, first.replace(hour=8, minute=0, second=0))
        last = min(last, last.replace(hour=22, minute=59, second=59))
    elif first.hour < 8 or last.hour >= 23:
        raise CheckinError(f"{day} 的正常签到须在北京时间 08:00:00 至 22:59:59 内，请调整起止时间。")
    if first > last:
        raise CheckinError(f"{day} 的时间段为空，请填写当天可用的起止时间。")
    return first, makeup_end(first, last, now) if makeup else last


def pick_time(first, last, now, makeup=False, exclude=None):
    """在包含两端的秒级窗口内均匀抽样。first、last、now 为标量 UTC+8 时间。

    makeup 为无量纲补签标志，exclude 为须跳过的原 UTC+8 时间或 None。
    返回标量 UTC+8 datetime，精度为秒。
    """
    if makeup:
        last = makeup_end(first, last, now)
    else:
        # 当天添加计划时，从当前秒之后仍可触发的整数秒抽样。
        first = max(first, now.replace(microsecond=0) + SECOND)
    return random_second(first, last, exclude)


def random_second(first, last, exclude=None):
    """在已校验的闭区间内随机选一秒，也用于记录已错过的正常签到计划。"""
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
    if makeup and evening_start is not None:
        if time.fromisoformat(end) >= time.fromisoformat(evening_start):
            raise CheckinError("晚签的开始时间须晚于早签的结束时间。")
    first, last = time_window(day, start, end, now, makeup)
    if evening_start is None:
        slot = slot or ("morning" if first.hour < 12 else "evening")
        return [(slot, first, last)]
    try:
        late_first, late_last = time_window(day, evening_start, evening_end, now, makeup)
    except NotStarted:
        return [("morning", first, last)]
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
        row["kind"] == "makeup"
        and (row["request_body"] is not None or row["order_id"] is not None)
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
