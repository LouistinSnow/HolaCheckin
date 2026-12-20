"""签到、补签、即时打卡与后台排程的一致性管理。"""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import json
import sqlite3
from uuid import uuid4

from core.settings import (
    ACTIVE_MAKEUP_RETRY,
    BEIJING,
    SECOND,
    MAKEUP_BATCHES,
    SLOT_NAME,
    CheckinError,
    ReadUnavailable,
    beijing_now,
    origin_setting,
    known_account,
)
from core.api import HolaApi, not_submitted, operation_id, same_operation
from core.scheduler import WindowsScheduler
from core.timing import (
    NotStarted,
    can_cancel_plan,
    can_redraw,
    can_retry_makeup,
    date_windows,
    job_time,
    makeup_sort_key,
    pick_time,
    random_second,
    time_window,
)


PRECHECK_DELAYS = (30, 60, 120)


def calendar_today(calendar):
    """只信任站点今天的完整占用列表。历史记录和本机推测不能证明某时段空闲。"""
    try:
        now = datetime.fromisoformat(calendar["serverNow"])
        if now.tzinfo is None:
            raise ValueError
        now = now.astimezone(BEIJING).replace(microsecond=0)
        if now.date().isoformat() != calendar["today"] or calendar.get("bound") is False:
            raise ValueError
        today, = [day for day in calendar["days"] if day["date"] == calendar["today"]]
        if not isinstance(today["usedTimes"], list):
            raise ValueError
        used = [time.fromisoformat(stamp) for stamp in today["usedTimes"]]
        return now, [datetime.combine(now.date(), stamp, BEIJING).replace(microsecond=0) for stamp in used]
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ReadUnavailable("站点日历缺少有效的今日日期或签到时刻。") from None


def slot_for(moment, plans):
    """按用户自定义窗口分配站点时刻，窗口之外沿用北京时间中午的分界。"""
    for plan in plans:
        if not plan["manual_at"] and job_time(plan, "window_start") <= moment <= job_time(plan, "window_end"):
            return plan["slot"]
    return "morning" if moment.hour < 12 else "evening"


def conflict_time(slot, used, plans):
    return next((stamp.strftime("%H:%M:%S") for stamp in used if slot_for(stamp, plans) == slot), None)


class Checkin:
    """共用计划、费用确认、执行和异常恢复逻辑。"""

    def __init__(
        self,
        db,
        clock=beijing_now,
        api_factory=HolaApi,
        scheduler=None,
        on_update=None,
        origin=None,
        account_key=None,
        history_limit=None,
    ):
        """db 为单个库连接，clock 为 UTC+8 时间函数，api_factory 为接口工厂。

        scheduler 为调度器或 None，on_update 为可选的列表更新回调。origin、account_key 为站点与账号标量，history_limit 为历史条数上限，均无单位。初始化无返回值。
        """
        self.db = db
        self.clock = clock
        self.api_factory = api_factory
        self.scheduler = scheduler if scheduler is not None else WindowsScheduler()
        self.on_update = on_update
        self.origin = origin_setting() if origin is None else origin
        self.account = known_account(self.origin) if account_key is None else account_key
        self.history_limit = history_limit
        self.scope = "(origin IS NULL OR origin=?) AND (account_key IS NULL OR account_key=?)"

    @property
    def identity(self):
        """当前可见范围。无输入，返回基址与账号摘要两个无单位字符串。"""
        return self.origin, self.account

    def bind(self, api):
        """核实账号。输入 api 为单个客户端，返回无单位账号摘要。"""
        self.account = api.account()
        self.origin = api.origin
        return self.account

    def require_visible(self, row):
        """阻止旧窗口操作另一身份的记录。输入 row 为一条计划，字段无单位。无返回值。"""
        if (row["origin"] and row["origin"] != self.origin) or (
            row["account_key"] and row["account_key"] != self.account
        ):
            raise CheckinError("该计划属于另一站点或账号，请切回原账号后刷新。")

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
        """无输入。输出当前账号未归档计划、近期历史和待核对记录，共 N 条。"""
        now = self.clock()
        sql = f"SELECT rowid AS sequence,* FROM plans WHERE state<>'cancelled' AND {self.scope}"
        order = " ORDER BY day DESC, chosen_at, sequence"
        if self.history_limit:
            # 当前排程与进行中的订单始终可见，仅限制历史读取量。
            active = "((kind='normal' AND archived=0) OR state IN ('pending','held'))"
            result = self.db.execute(
                f"SELECT * FROM ({sql} AND {active} UNION ALL SELECT * FROM "
                f"({sql} AND NOT {active} ORDER BY sequence DESC LIMIT ?))" + order,
                (*self.identity, *self.identity, self.history_limit),
            )
        else:
            result = self.db.execute(sql + order, self.identity)
        rows = [dict(row) for row in result]
        for row in rows:
            if row["state"] in {"draft", "scheduled"} and now >= job_time(row, "window_end") + SECOND:
                detail = "复查前签到窗口已结束，未提交。" if row["precheck_at"] else "签到窗口已结束。"
                row.update(state="missed", detail=detail)
        return rows

    def publish(self):
        """推送当前计划列表给界面。无输入，无返回值。"""
        if self.on_update is not None:
            self.on_update(self.listing())

    def save_normal(
        self, days, start, end, max_cost, edit_id=None, slot=None, evening_start=None, evening_end=None
    ):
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
                f"""UPDATE plans SET state='missed', detail='签到窗口已结束。'
                    WHERE state IN ('draft','scheduled') AND window_end < ? AND {self.scope}""",
                (now.isoformat(timespec="seconds"), *self.identity),
            )
            previous = self.item(edit_id) if edit_id is not None else None
            if previous and previous["state"] not in {"draft", "scheduled"}:
                raise CheckinError("选择一条草稿或已排程的正常签到计划进行编辑。")
            if previous:
                self.require_visible(previous)
                slot = previous["slot"]
            for day in dict.fromkeys(date.fromisoformat(day).isoformat() for day in days):
                if date.fromisoformat(day) < now.date():
                    raise CheckinError(f"{day} 已经过去，请使用历史补签。")
                slots = date_windows(day, start, end, now, slot, evening_start, evening_end)
                for period, first, last in slots:
                    item = self.save_slot(day, period, first, last, max_cost, now, previous, paired)
                    saved.append(item)
                    if (
                        previous
                        and previous["state"] == "scheduled"
                        and item["revision"] != previous["revision"]
                    ):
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
            f"""SELECT * FROM plans WHERE kind='normal' AND day=? AND slot=? AND {self.scope}
               AND state IN ('draft','scheduled','pending','succeeded')""",
            (day, slot, *self.identity),
        ).fetchone()
        same_window = previous and (start_text, end_text) == (
            previous["window_start"],
            previous["window_end"],
        )
        if same_window and max_cost == previous["max_cost"]:
            return previous
        if active and (not previous or active["id"] != previous["id"]):
            same = (start_text, end_text, max_cost) == (
                active["window_start"],
                active["window_end"],
                active["max_cost"],
            )
            if previous is None and (same or (paired and active["state"] in {"pending", "succeeded"})):
                return dict(active)
            raise CheckinError(f"{day} 已有{SLOT_NAME[slot]}计划，请编辑原计划。")
        # 即时打卡可在当日核对请求，但只占用实际打卡时刻，不能挡住新建的晚签。
        other = self.db.execute(
            f"""SELECT window_start, COALESCE(manual_at, window_end) AS window_end FROM plans
                WHERE kind='normal' AND day=? AND slot<>? AND {self.scope}
               AND state IN ('draft','scheduled','pending','succeeded')""",
            (day, slot, *self.identity),
        ).fetchone()
        if other and (
            end_text >= other["window_start"] if slot == "morning" else start_text <= other["window_end"]
        ):
            raise CheckinError(f"{day} 的早晚时间段重叠或顺序颠倒。")
        expired = now.replace(microsecond=0) + SECOND > last
        state, detail = "draft", ""
        if expired and paired:
            state, detail = "missed", "保存计划时该时段已过。"
            existing = self.db.execute(
                f"""SELECT * FROM plans WHERE kind='normal' AND day=? AND slot=? AND state='missed' AND {self.scope}
                   AND window_start=? AND window_end=? ORDER BY rowid DESC LIMIT 1""",
                (day, slot, *self.identity, start_text, end_text),
            ).fetchone()
            if existing is not None:
                return dict(existing)
        if same_window:
            chosen = previous["chosen_at"]
        elif expired and paired:
            chosen = random_second(first, last).isoformat()
        else:
            chosen = pick_time(first, last, now).isoformat()
        plan_id = previous["id"] if previous else str(uuid4())
        if previous:
            self.db.execute(
                """UPDATE plans SET day=?, window_start=?, window_end=?, chosen_at=?, max_cost=?,
                   state='draft', detail='', precheck_count=0, precheck_at=NULL, revision=revision+1 WHERE id=?""",
                (day, start_text, end_text, chosen, max_cost, plan_id),
            )
        else:
            self.db.execute(
                """INSERT INTO plans(id, kind, day, slot, window_start, window_end, chosen_at, state, max_cost, detail, origin, account_key)
                   VALUES (?, 'normal', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    plan_id,
                    day,
                    slot,
                    start_text,
                    end_text,
                    chosen,
                    state,
                    max_cost,
                    detail,
                    self.origin or None,
                    self.account or None,
                ),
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
        self.require_visible(row)
        if expected is not None and row["revision"] != expected:
            raise CheckinError("计划已变更，请刷新列表后重抽。")
        if not can_redraw(row):
            raise CheckinError("请选择一条仍可重抽的计划。")
        first, last, old = (job_time(row, key) for key in ("window_start", "window_end", "chosen_at"))
        makeup = row["kind"] == "makeup"
        scheduled = row["state"] == "scheduled"
        if not makeup:
            time_window(row["day"], first.time().isoformat(), last.time().isoformat(), self.clock())
        if makeup:
            start, end = time_window(
                row["day"], first.time().isoformat(), last.time().isoformat(), self.clock(), makeup=True
            )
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
                        """UPDATE plans SET chosen_at=?, revision=?, state=?, quoted_cost=NULL, detail='',
                           precheck_count=0, precheck_at=NULL WHERE id=?""",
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
            f"""SELECT * FROM plans WHERE kind='normal' AND day=? AND state='draft' AND window_end>=? AND {self.scope}
               ORDER BY window_start""",
            (day, min_time.isoformat(), *self.identity),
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
        for row in rows:
            time_window(row["day"], job_time(row, "window_start").time().isoformat(),
                        job_time(row, "window_end").time().isoformat(), self.clock())
        api = self.api_factory(origin)
        account = self.bind(api)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            attempted = []
            try:
                for row in rows:
                    current = self.item(row["id"])
                    self.require_visible(current)
                    if current["state"] != "draft" or current["revision"] != row["revision"]:
                        raise CheckinError("计划已变更，请刷新后重新启用。")
                    run_at = max(job_time(row, "chosen_at"), self.clock().replace(microsecond=0) + SECOND)
                    if run_at > job_time(row, "window_end"):
                        raise CheckinError(f"{SLOT_NAME[row['slot']]}窗口已结束或来不及登记。")
                    revision = row["revision"] + 1
                    self.db.execute(
                        """UPDATE plans SET state='scheduled', origin=?, account_key=?,
                           revision=?, chosen_at=?, detail='' WHERE id=?""",
                        (origin, account, revision, run_at.isoformat(), row["id"]),
                    )
                    # 登记第一项时，执行程序会等到本批事务提交才读到已启用状态。
                    attempted.append((row, revision, run_at))
                self.scheduler.register_many(attempted)
            except (CheckinError, sqlite3.Error):
                try:
                    self.scheduler.remove_many([dict(item, revision=rev) for item, rev, _ in attempted])
                except CheckinError:
                    pass  # 事务回滚后，系统任务无法通过版本核对。
                raise
        return [self.item(row["id"]) for row in rows]

    def cancel(self, plan_id):
        """取消标量 plan_id 对应的计划或同批尚未提交的补签，返回受影响的 N 条记录。"""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.item(plan_id)
            self.require_visible(row)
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
                    "UPDATE plans SET state='cancelled', revision=revision+1 WHERE id=?",
                    (plan_id,),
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
            for item in rows:
                self.require_visible(item)
            if not rows or any(not can_cancel_plan(row) for row in rows):
                raise CheckinError("勾选的计划已变化。请选择尚未提交的条目。")
            self.db.executemany(
                "UPDATE plans SET state='cancelled', revision=revision+1 WHERE id=?",
                [(row["id"],) for row in rows],
            )
        self.publish()
        try:
            self.scheduler.remove_many([row for row in rows if row["state"] == "scheduled"])
        except CheckinError:
            pass  # 已取消的计划无法再次提交。
        return [self.item(row["id"]) for row in rows]

    def archive_finished(self):
        """归档当前站点账号的已成功签到。无输入，返回 N 条归档记录。"""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            finished = [
                dict(row)
                for row in self.db.execute(
                    f"""UPDATE plans SET archived=1 WHERE kind='normal' AND state IN ('succeeded','site_exists')
                    AND archived=0 AND {self.scope} RETURNING *""",
                    self.identity,
                )
            ]
        if finished:
            self.publish()
            try:
                self.scheduler.remove_many(finished)
            except CheckinError:
                pass  # 一次性任务在到期后由 Windows 清理。
        return finished

    def preview_makeup(self, days, start, end, origin, slot=None, evening_start=None, evening_end=None):
        """预览 N 个历史日期的早晚时段。days 为日期序列，四个起止参数为秒级时间字符串。

        origin 为标量基址，slot 为早晚标记或 None。返回一至 2N 条报价。
        """
        now = self.clock()
        windows = []
        for day in dict.fromkeys(date.fromisoformat(day).isoformat() for day in days):
            try:
                slots = date_windows(day, start, end, now, slot, evening_start, evening_end, makeup=True)
            except NotStarted:
                continue
            windows.extend(
                (day, period, first, last, pick_time(first, last, now, makeup=True), None)
                for period, first, last in slots
            )
        if not windows:
            raise CheckinError("没有可补签的时间。今天所选时段尚未到达，请选择当前秒之前的时间。")
        api = self.api_factory(origin)
        return self.save_makeup_quotes(windows, api, origin, self.bind(api))

    def save_makeup_quotes(self, windows, api, origin, account):
        """为 N 个补签时段 windows 报价。每项含日期、早晚、秒级时段端点与时刻及原失败编号。

        api 为客户端，origin、account 为基址和账号摘要。
        返回 N 条待确认记录，quoted_cost 以果果计。
        """
        batch_id = str(uuid4())
        prices = []
        now = self.clock()
        estimates = {}
        if len(windows) > 1:
            for item in api.calendar().get("days", []):
                cost = item.get("fruitCost")
                if str(cost).isdecimal():
                    estimates[item["date"]] = int(cost)
        for day, period, first, last, chosen, original in windows:
            moment = chosen.time().isoformat()
            time_window(day, moment, moment, now, makeup=True)
            try:
                prices.append(estimates[day] if day in estimates else api.quote(day, chosen))
            except CheckinError as exc:
                raise CheckinError(f"{day} {SLOT_NAME[period]}报价失败。{exc}") from None
        try:
            with self.db:
                self.db.executemany(
                    """INSERT INTO plans(id, batch_id, kind, day, slot, window_start, window_end, chosen_at,
                       state, quoted_cost, origin, account_key, retry_of)
                       VALUES (?, ?, 'makeup', ?, ?, ?, ?, ?, 'quoted', ?, ?, ?, ?)""",
                    [
                        (
                            str(uuid4()),
                            batch_id,
                            day,
                            period,
                            first.isoformat(),
                            last.isoformat(),
                            chosen.isoformat(),
                            cost,
                            origin,
                            account,
                            original,
                        )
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
                f"SELECT state FROM plans WHERE retry_of=? AND {ACTIVE_MAKEUP_RETRY}",
                (original,),
            ).fetchone()
            if existing is not None:
                if existing["state"] == "succeeded":
                    raise CheckinError("有一笔补签已经重新补签成功。")
                raise CheckinError("有一笔补签已有待确认或待核对的重新补签记录。")
        windows = [
            (
                row["day"],
                row["slot"],
                job_time(row, "window_start"),
                job_time(row, "window_end"),
                job_time(row, "chosen_at"),
                original,
            )
            for row, original in zip(rows, originals)
        ]
        api = self.checked_api(source)
        return self.save_makeup_quotes(windows, api, source["origin"], source["account_key"])

    def plan_api(self, row):
        """连接记录 row 的原站点。返回供此项计划使用的单个客户端对象。"""
        configured = origin_setting()
        if configured and configured.rstrip("/") != row["origin"].rstrip("/"):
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
        rows = (
            self.batch(batch_id)
            if plan_ids is None
            else [self.item(plan_id) for plan_id in dict.fromkeys(plan_ids)]
        )
        if not rows or any(
            row["kind"] != "makeup" or (batch_id and row["batch_id"] != batch_id) for row in rows
        ):
            raise CheckinError("请选择补签预览中的条目。")
        ready = [row for row in rows if row["state"] in {"quoted", "approved"} and row["order_id"] is None]
        if plan_ids is not None and len(ready) != len(rows):
            raise CheckinError("选中的补签状态已变化，请重新选择待确认项。")
        if len({(row["origin"], row["account_key"]) for row in ready}) > 1:
            raise CheckinError("请分开提交不同站点或账号的补签。")
        now = self.clock()
        for row in ready:
            moment = job_time(row, "chosen_at").time().isoformat()
            time_window(row["day"], moment, moment, now, makeup=True)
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
            "subtotal": subtotal,
            "packing_fee": fee,
            "total": subtotal + fee,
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
        order_id = uuid4().hex
        entries = [{"date": day, "time": moment} for day, moment, _ in map(makeup_sort_key, rows)]
        body = json.dumps(
            {"operationId": order_id, "entries": entries, "expectedTotal": total}, separators=(",", ":")
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = self.clock().isoformat()
            self.db.execute(
                "INSERT INTO makeup_orders(id, request_body, last_post) VALUES (?, ?, ?)",
                (order_id, body, now),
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

    def post_makeup_order(self, order_id, api, body, retry=False):
        """用 api POST 一次整单 order_id 的原 JSON body，更新回执。无返回值。"""
        try:
            status, data = api.request("POST", MAKEUP_BATCHES, body=body)
        except CheckinError as exc:
            self.note_makeup_order(order_id, None, str(exc))
        else:
            self.apply_makeup_reply(order_id, api, status, data, lookup=False, retry=retry)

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

    def apply_makeup_reply(self, order_id, api, status, data, lookup, retry=False):
        """处理整单 order_id 的服务端回执。api 用于提取错误。status 为 HTTP 码，data 为响应对象。

        lookup 为是否来自查询的布尔值。无返回值。
        """
        if (
            status == 200
            and data
            and same_operation(data.get("operationId"), order_id)
            and isinstance(data.get("entries"), list)
        ):
            self.apply_makeup_receipt(order_id, api, status, data)
        elif lookup and status == 404:
            self.note_makeup_order(order_id, status, "站点暂未找到补签单。可用「核对原请求」检查原单。")
        elif not lookup and (status in (400, 401, 403, 422) or (not retry and not_submitted(status, data))):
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
                result = {"pending": "pending", "succeeded": "succeeded", "refunded": "failed"}[
                    entry["status"]
                ]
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
            for row in self.db.execute(
                "SELECT * FROM plans WHERE order_id=? ORDER BY day, chosen_at, id", (order_id,)
            ):
                groups[makeup_sort_key(row)[:2]].append(row)
            matched = {key: len(rows) for key, rows in groups.items()} == {
                key: len(vals) for key, vals in returned.items()
            }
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
                    if (row["state"], row["paid_cost"], row["http_status"], row["detail"]) != (
                        state,
                        paid,
                        status,
                        detail,
                    ):
                        self.db.execute(
                            "UPDATE plans SET state=?, paid_cost=?, http_status=?, detail=? WHERE id=?",
                            (state, paid, status, detail, row["id"]),
                        )
                        changed = True
            if changed:
                self.db.execute(
                    "UPDATE makeup_orders SET packing_fee=?, total=? WHERE id=?", (fee, total, order_id)
                )
        if changed:
            self.publish()
        if not matched:
            self.note_makeup_order(order_id, status, "回执条目与提交条目不一致，等待核对。")

    def poll_makeup(self, order_ids=None):
        """查询 N 个有待处理项目的整单 order_ids，只读站点回执，返回当前计划列表。"""
        # 订单是否继续查询只取决于持久化状态，和哪一张表正在显示无关。
        if order_ids is None:
            order_ids = [
                row[0]
                for row in self.db.execute(
                    f"""SELECT DISTINCT order_id FROM plans WHERE state='pending'
                    AND order_id IS NOT NULL AND {self.scope}""",
                    self.identity,
                )
            ]
        clients = {}
        for order_id in dict.fromkeys(order_ids):
            row = self.db.execute(
                "SELECT * FROM plans WHERE order_id=? AND state='pending' LIMIT 1",
                (order_id,),
            ).fetchone()
            if row is not None:
                try:
                    key = row["origin"], row["account_key"]
                    if key not in clients:
                        clients[key] = self.checked_api(row)
                    api = clients[key]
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
            pending = self.db.execute(
                "SELECT 1 FROM plans WHERE order_id=? AND state='pending'", (order_id,)
            ).fetchone()
            if not pending:
                return
            body = order["request_body"]
            payload = json.loads(body)
            if not same_operation(order_id, payload.get("operationId")):
                raise CheckinError("补签编号与本机原单不一致，请在 Hola 核对。")
            canonical = operation_id(order_id)
            if payload["operationId"] != canonical:
                payload["operationId"] = canonical
                body = json.dumps(payload, separators=(",", ":"))
            self.db.execute("UPDATE makeup_orders SET last_post=? WHERE id=?", (now.isoformat(), order_id))
        self.post_makeup_order(order_id, api, body, retry=True)

    def mark(self, row, state, detail):
        """按现有版本更新一条 row 的状态与提示。state、detail 为标量字符串，无返回值。"""
        with self.db:
            self.db.execute(
                "UPDATE plans SET state=?, detail=? WHERE id=? AND state=? AND revision=?",
                (state, detail, row["id"], row["state"], row["revision"]),
            )
        self.publish()

    def normal_plans(self, day, origin, account):
        # 早签窗口可以在中午以后。保留已跳过的窗口，避免晚签把同一条站点记录算第二次。
        # 新建窗口优先于旧的已跳过窗口。
        return [dict(row) for row in self.db.execute(
            f"""SELECT * FROM plans WHERE kind='normal' AND day=? AND {self.scope}
                AND state IN ('scheduled','draft','succeeded','pending','held','site_exists')
                ORDER BY state='site_exists',rowid DESC""", (day, origin, account)
        )]

    def defer_precheck(self, row, error):
        """同一任务的旧版本在登记后失效。只允许推迟尚未写入请求的排程。"""
        count = row["precheck_count"]
        if count >= len(PRECHECK_DELAYS):
            self.mark(row, "failed", f"站点复查次数已用尽，未提交签到。{error}")
            return
        delay = max(PRECHECK_DELAYS[count], error.retry_after)
        now = self.clock()
        when = now.replace(microsecond=0) + timedelta(seconds=delay + bool(now.microsecond))
        if when > job_time(row, "window_end"):
            self.mark(row, "missed", f"窗口内已来不及再次检查，未提交签到。{error}")
            return
        rev = row["revision"] + 1
        note = f"将在 {when:%H:%M:%S} 第 {count + 1} 次复查，尚未提交。{error}"
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                changed = self.db.execute(
                    """UPDATE plans SET precheck_at=?,precheck_count=?,revision=?,detail=?
                       WHERE id=? AND revision=? AND state='scheduled' AND request_body IS NULL""",
                    (when.isoformat(), count + 1, rev, note, row["id"], row["revision"]),
                ).rowcount
                if not changed:
                    return
                self.scheduler.register(row, rev, when)
        except CheckinError as exc:
            self.mark(row, "failed", f"复查登记失败，未提交签到。{exc}")
            return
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
        if now < job_time(row, "precheck_at" if row["precheck_at"] else "chosen_at"):
            return
        try:
            api = self.checked_api(row)
            server, used = calendar_today(api.calendar())
            if server.date().isoformat() != row["day"]:
                raise CheckinError("站点日期与计划不符，未提交签到。")
            plans = self.normal_plans(row["day"], row["origin"], row["account_key"])
            stamp = conflict_time(row["slot"], used, plans)
            if stamp:
                self.mark(row, "site_exists", f"站点 {stamp} 已成功或正在处理，本机未提交。请查看「站点历史」。")
                return
            if server > job_time(row, "window_end"):
                self.mark(row, "missed", "站点时间已超过计划窗口，未提交签到。")
                return
            if server < job_time(row, "window_start"):
                raise ReadUnavailable("站点时间尚未进入计划窗口。")
            price = api.quote(row["day"])
        except ReadUnavailable as exc:
            self.defer_precheck(row, exc)
            return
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
        body = (
            row["request_body"]
            if retry
            else json.dumps(
                {
                    "operationId": row["id"],
                    "targetDate": row["day"],
                    "targetTime": job_time(row, "chosen_at").strftime("%H:%M:%S") if makeup else None,
                    "makeUpConfirmed": makeup,
                    "expectedFruitCost": price,
                },
                separators=(",", ":"),
            )
        )
        attempt_id = str(uuid4())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.item(row["id"])
            if (current["state"], current["revision"]) != (row["state"], row["revision"]):
                return
            now = self.clock()
            if (
                retry
                and current["attempt_id"]
                and now - job_time(current, "last_attempt") < timedelta(seconds=45)
            ):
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
            state, detail, paid, http_status = self.send(api, body, row, price, retry=retry)
        with self.db:
            changed = self.db.execute(
                """UPDATE plans SET state=?, detail=?, paid_cost=?, http_status=?, attempt_id=NULL
                   WHERE id=? AND attempt_id=?""",
                (state, detail, paid, http_status, row["id"], attempt_id),
            ).rowcount
            if changed and row.get("manual_at"):
                self.finish_immediate(row, state)
        if changed and row.get("manual_at"):
            self.clean_replaced(row, state)
        self.publish()

    def send(self, api, body, row, price, *, retry=False):
        """提交持久化的 JSON body。api 为客户端，row 为计划，price 为整数果果或 None。

        返回 (state, detail, paid, http_status)，分别为状态、提示、已扣果果数和 HTTP 状态码。
        未得到扣费或状态码时对应字段为 None。
        """
        try:
            status, data = api.request("POST", "/api/checkin/requests", body=body)
        except CheckinError as exc:
            return "pending", str(exc), None, None
        if not retry and not_submitted(status, data):
            return "failed", api.reason(status, data), None, status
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

    def apply_receipt(self, plan_id, operation, account, result):
        """同站点本人会话 GET 返回的单笔回执。即使过窗也可核对，未明确的结果始终保留。"""
        if (not isinstance(result, dict) or type(result.get("pending")) is not bool
                or type(result.get("succeeded")) is not bool or type(result.get("alreadyProcessed")) is not bool
                or not str(result.get("fruitCost")).isdecimal()):
            raise CheckinError("回执不完整，仍需核对原请求。")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.item(plan_id)
            self.require_visible(row)
            if (not account or row["account_key"] != account or row["origin"] != self.origin
                    or row["state"] != "pending" or row["order_id"] or not row["request_body"]
                    or not operation or json.loads(row["request_body"]).get("operationId") != operation):
                raise CheckinError("账号或原请求已变化，请刷新后核对。")
            if result["pending"]:
                raise CheckinError("站点仍在处理，已保留原请求，请稍后核对。")
            paid = int(result["fruitCost"])
            if result["succeeded"]:
                state, detail = "succeeded", "已按原操作编号查到成功回执。"
            else:
                state, detail, paid = "failed", "站点已确认本次未成功，请在站点历史和流水中核对。", None
            self.db.execute(
                """UPDATE plans SET state=?,detail=?,http_status=200,paid_cost=?,attempt_id=NULL
                   WHERE id=?""", (state, detail, paid, plan_id),
            )
            if row["manual_at"]:
                self.finish_immediate(row, state)
        if row["manual_at"]:
            self.clean_replaced(row, state)
        self.publish()
        return self.item(plan_id)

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

    def immediate_quote(self, origin, include_balance=True):
        """为当前账号试算立即打卡。origin 为站点，include_balance 为是否读余额。返回含时间、果果费用和冲突计划的字典。"""
        api = self.api_factory(origin)
        account = self.bind(api)
        now, used = calendar_today(api.calendar())
        day = now.date().isoformat()
        plans = self.normal_plans(day, *self.identity)
        slot = slot_for(now, plans)
        existing = next((r for r in plans if r["slot"] == slot and r["state"] not in ("held", "site_exists")), None)
        if existing and existing["state"] in {"pending", "succeeded"}:
            raise CheckinError("这个时段已有成功或待核对的签到，请先查看记录。")
        if stamp := conflict_time(slot, used, plans):
            raise CheckinError(f"站点已有 {stamp} 的成功或处理中记录，请先核对，避免重复打卡。")
        price = api.quote(day)
        balance = None
        if include_balance:
            try:
                balance = int(api.wallet()["balance"])
            except CheckinError:
                pass  # 仅有 checkin 权限也可以正常签到。
        guard = (existing["id"], existing["revision"], existing["state"]) if existing else None
        result = {
            "day": day,
            "now": now.isoformat(),
            "slot": slot,
            "price": price,
            "balance": balance,
            "account": account,
            "origin": origin,
            "guard": guard,
        }
        return result if include_balance else (result, api)

    def immediate(self, expected):
        """执行已确认的一次打卡。expected 为上次报价字典，金额为果果，返回本次持久化的单条记录。"""
        fresh, api = self.immediate_quote(expected["origin"], include_balance=False)
        if any(fresh[key] != expected[key] for key in ("origin", "account", "day", "slot", "price", "guard")):
            raise CheckinError("账号、时段、排程或报价已变化，请重新确认立即打卡。")
        now = datetime.fromisoformat(fresh["now"])
        day, slot, price = fresh["day"], fresh["slot"], fresh["price"]
        plan_id, attempt = str(uuid4()), str(uuid4())
        body = json.dumps(
            {
                "operationId": plan_id,
                "targetDate": day,
                "targetTime": None,
                "makeUpConfirmed": False,
                "expectedFruitCost": price,
            },
            separators=(",", ":"),
        )
        guard = fresh["guard"]
        with self.db:
            # 在与定时执行共用的写锁内先占用当日时段，再发送唯一的原请求。
            self.db.execute("BEGIN IMMEDIATE")
            if guard:
                changed = self.db.execute(
                    "UPDATE plans SET state='held',detail='等待手动打卡结果。' WHERE id=? AND revision=? AND state=?",
                    guard,
                ).rowcount
                if not changed:
                    raise CheckinError("原计划已执行或变化，请刷新。")
            if self.db.execute(
                f"""SELECT 1 FROM plans WHERE kind='normal' AND day=? AND slot=? AND {self.scope}
                                  AND state IN ('scheduled','draft','pending','succeeded')""",
                (day, slot, *self.identity),
            ).fetchone():
                raise CheckinError("已有同一时段的任务，请先刷新。")
            self.db.execute(
                """INSERT INTO plans
                (id,kind,day,slot,window_start,window_end,chosen_at,manual_at,origin,account_key,
                 state,max_cost,quoted_cost,request_body,attempt_id,last_attempt,replaces_id,replaces_state,detail)
                VALUES (?,'normal',?,?,?,?,?,?,?,?,'pending',?,?,?,?,?,?,?,'等待即时打卡回执。')""",
                (
                    plan_id,
                    day,
                    slot,
                    now.isoformat(),
                    now.replace(hour=22, minute=59, second=59).isoformat(),
                    now.isoformat(),
                    now.isoformat(),
                    *self.identity,
                    price,
                    price,
                    body,
                    attempt,
                    self.clock().isoformat(),
                    guard[0] if guard else None,
                    guard[2] if guard else None,
                ),
            )
        self.publish()
        row = self.item(plan_id)
        state, detail, paid, status = self.send(api, body, row, price)
        with self.db:
            changed = self.db.execute(
                """UPDATE plans SET state=?, detail=?, paid_cost=?, http_status=?, attempt_id=NULL
                                         WHERE id=? AND attempt_id=?""",
                (state, detail, paid, status, plan_id, attempt),
            ).rowcount
            if changed:
                self.finish_immediate(row, state)
        if changed:
            self.clean_replaced(row, state)
        self.publish()
        return self.item(plan_id)

    def finish_immediate(self, row, state):
        """在事务内处理被手动打卡暂挂的计划。输入 row 为记录、state 为结果枚举，无单位，无返回值。"""
        if not row["replaces_id"] or state == "pending":
            return
        old = self.item(row["replaces_id"])
        if old["state"] != "held":
            return
        resume = row["replaces_state"]
        chosen = job_time(old, "chosen_at")
        revision, note = old["revision"], ""
        if state == "succeeded":
            resume = "cancelled"
            revision += 1
        elif resume == "scheduled" and job_time(old, "precheck_at" if old["precheck_at"] else "chosen_at") <= self.clock():
            # 暂挂期间系统可能已触发过一次，明确失败后重新登记尚未结束的时段。
            chosen = self.clock().replace(microsecond=0) + SECOND
            revision += 1
            if chosen > job_time(old, "window_end"):
                resume, note = "missed", "核对期间原时段已结束。"
            else:
                try:
                    self.scheduler.register(old, revision, chosen)
                except CheckinError:
                    resume, note = "draft", "原排程恢复失败，请重新启用。"
        self.db.execute(
            "UPDATE plans SET state=?,revision=?,chosen_at=?,detail=? WHERE id=?",
            (resume, revision, chosen.isoformat(), note, old["id"]),
        )

    def clean_replaced(self, row, state):
        """成功后移除原定时任务。输入 row 是立即打卡记录、state 为结果枚举，均无单位。无返回值。"""
        if state == "succeeded" and row["replaces_state"] == "scheduled":
            old = self.item(row["replaces_id"])
            self.remove_task(dict(old, revision=old["revision"] - 1))
