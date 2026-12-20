"""签到、站点隔离和 Windows 调度的离线回归。"""

import json
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timedelta
import unittest
from uuid import UUID
from unittest.mock import Mock, patch

from core.checkin import Checkin
from core.api import HolaApi
from core.settings import BEIJING, CheckinError
from core import settings
from core.scheduler import WindowsScheduler
from core.storage import SCHEMA, open_db


class WalletProfileTests(unittest.TestCase):
    def test_public_fields_and_equipped_style(self):
        api = Mock()
        api.request.side_effect = [
            (200, {"displayName": "果农", "userName": "user", "avatarKey": "owl",
                   "phoneNumber": "private", "email": "private", "isSelf": True}),
            (200, {"balance": 9999, "personalization": {
                "avatar": {"equipped": "owl", "skins": [{"key": "owl", "name": "猫头鹰"}]},
                "card": {"equipped": "sun", "skins": [
                    {"key": "default", "name": "原色"}, {"key": "sun", "name": "霞光"}
                ]}
            }}),
        ]
        self.assertEqual(HolaApi.wallet_profile(api), {
            "displayName": "果农", "userName": "user", "avatarKey": "owl", "avatarName": "猫头鹰",
            "cardKey": "sun", "cardName": "霞光"
        })
        self.assertEqual([c.args for c in api.request.call_args_list], [
            ("GET", "/api/profiles/me"), ("GET", "/api/messaging/skin-shop")
        ])

    def test_independent_permissions_and_unavailable_shop(self):
        api = Mock()
        api.request.side_effect = [(403, {}), (200, {"personalization": {"avatar": {"equipped": "cat"}}}),
                                   (200, {"userName": "first"}), CheckinError("超时"),
                                   (200, {"isSelf": False, "userName": "other"}), (403, None)]
        self.assertEqual(HolaApi.wallet_profile(api)["avatarKey"], "cat")
        self.assertEqual(HolaApi.wallet_profile(api)["userName"], "first")
        self.assertFalse(any(HolaApi.wallet_profile(api).values()))


class CheckinTests(unittest.TestCase):
    def setUp(self):
        """准备内存数据库和模拟账号。无输入，无返回值。"""
        self.site = "https://hola.invalid/a"
        self.api = Mock(origin=self.site)
        self.api.account.return_value = "account-a"
        self.api.quote.return_value = 3
        self.api.wallet.return_value = {"balance": 100}
        self.day = "2026-12-12"
        self.now = datetime(2026, 12, 12, 8, 10, tzinfo=BEIJING)
        self.api.calendar.return_value = dict(
            serverNow=self.now.isoformat(), today=self.day, days=[dict(date=self.day, usedTimes=[])],
            dailyLimit=2, packingFees=[0, 0, 1]
        )
        self.api.request.return_value = (200, dict(succeeded=True, fruitCost=3))
        self.db = open_db(":memory:")
        self.addCleanup(self.db.close)
        self.scheduler = Mock()
        self.service = Checkin(
            self.db,
            lambda: self.now,
            lambda site: self.api,
            self.scheduler,
            origin=self.site,
            account_key="account-a",
            history_limit=160,
        )
        self.enterContext(patch("core.checkin.origin_setting", return_value=self.site))

    def test_today_makeup_skips_future_slots_and_clamps_seconds(self):
        self.now = self.now.replace(hour=15, minute=30, microsecond=998000)
        with patch("core.timing.randbelow", side_effect=lambda n: n-1):
            rows = self.service.preview_makeup(["2026-12-11", self.day], "14:00", "16:00", self.site,
                                               evening_start="19:00", evening_end="21:00")
            self.assertEqual(len(rows), 3)
            item = next(r for r in rows if r["day"] == self.day)
            self.assertEqual(item["chosen_at"], "2026-12-12T15:29:59+08:00")
            self.assertEqual(self.service.redraw(item["id"])["chosen_at"], "2026-12-12T15:29:58+08:00")
        self.assertEqual(self.api.quote.call_count, 4)

    def test_makeup_bounds_and_confirmation_after_clock_change(self):
        svc = self.service
        for day, start, end in ((self.day,"08:10","08:11"), (self.day,"07:00","07:59"),
                                ("2026-12-13","08:00","12:00"), ("2026-10-31","08:00","09:00")):
            with self.assertRaises(CheckinError):
                svc.preview_makeup([day], start, end, self.site)
        self.api.quote.assert_not_called()
        row, = svc.preview_makeup([self.day], "08:09:59", "08:30", self.site)
        self.assertEqual(row["window_end"], "2026-12-12T08:09:59+08:00")
        self.now -= timedelta(seconds=1)
        with self.assertRaises(CheckinError):
            svc.confirm_makeup(row["batch_id"], 3)
        self.api.request.assert_not_called()
        self.now += timedelta(seconds=1)
        self.assertEqual(svc.confirm_makeup(row["batch_id"], 3)[0]["state"], "succeeded")
        self.assertEqual(json.loads(self.api.request.call_args.kwargs["body"])["targetTime"], "08:09:59")

    def plan(self):
        """建立今日两条排程。无输入，返回两条计划记录，金额为果果。"""
        self.service.save_normal([self.day], "08:30", "10:00", 5, evening_start="19:00", evening_end="21:00")
        return self.service.enable_day(self.day, self.site)

    def test_immediate(self):
        """验证即时早签保留晚签，避免重复。无输入，无返回值。"""
        early, late = self.plan()
        svc = self.service
        quote = svc.immediate_quote(self.site)
        self.assertEqual(quote["balance"], 100)
        row = svc.immediate(quote)
        self.assertEqual(row["state"], "succeeded")
        self.assertEqual(svc.item(early["id"])["state"], "cancelled")
        self.assertEqual(svc.item(late["id"])["state"], "scheduled")
        self.assertIsNone(json.loads(row["request_body"])["targetTime"])
        svc.run_normal(early["id"], early["revision"])
        with self.assertRaises(CheckinError):
            svc.immediate(quote)
        self.assertEqual(self.api.request.call_count, 1)

    def test_failed_instant_restores_schedule(self):
        """验证站点拒绝后恢复既有计划。无输入，无返回值。"""
        early, _ = self.plan()
        self.api.request.return_value = (400, {"error": "refused"})
        self.api.reason.return_value = "测试拒绝"
        result = self.service.immediate(self.service.immediate_quote(self.site))
        self.assertEqual(result["state"], "failed")
        self.assertEqual(self.service.item(early["id"])["state"], "scheduled")

    def test_pending_retry_same_body(self):
        """验证回执不明时保留相同请求并暂挂原排程。无输入，无返回值。"""
        early, _ = self.plan()
        svc = self.service
        self.api.request.side_effect = [CheckinError("超时"), (200, {"succeeded": True, "fruitCost": 3})]
        result = svc.immediate(svc.immediate_quote(self.site))
        self.assertEqual(result["state"], "pending")
        self.assertEqual(svc.item(early["id"])["state"], "held")
        self.now += timedelta(seconds=60)
        self.assertEqual(svc.retry(result["id"])["state"], "succeeded")
        self.assertEqual(self.api.request.call_args_list[0], self.api.request.call_args_list[1])
        self.assertEqual(svc.item(early["id"])["state"], "cancelled")

    def test_duplicate_and_price_change(self):
        """检查服务器已用时刻和改价时都停止扣费。无输入，无返回值。"""
        svc = self.service
        preview = svc.immediate_quote(self.site)
        self.api.quote.return_value = 4
        with self.assertRaises(CheckinError):
            svc.immediate(preview)
        self.api.calendar.return_value["days"] = [{"date": self.day, "usedTimes": ["08:05:00"]}]
        with self.assertRaises(CheckinError):
            svc.immediate_quote(self.site)
        self.api.request.assert_not_called()

    def test_rollback(self):
        """注册不完整时草稿保持原状。无输入，无返回值。"""
        self.scheduler.register_many.side_effect = CheckinError("任务计划不可用")
        with self.assertRaises(CheckinError):
            self.plan()
        self.assertEqual([r["state"] for r in self.service.listing()], ["draft", "draft"])
        self.scheduler.remove_many.assert_called_once()

    def test_schedule_batch(self):
        """覆盖实际登记时间、单次 PowerShell 批量参数。无输入，无返回值。"""
        svc = self.service
        days = [(self.now.date() + timedelta(days=n)).isoformat() for n in range(7)]
        with patch("core.timing.randbelow", return_value=0):
            rows = svc.save_normal(days, "08:30", "10:00", 5, evening_start="19:00", evening_end="21:00")
        self.now = self.now.replace(hour=9, minute=0)
        scheduler = svc.scheduler = WindowsScheduler()
        scheduler.run_ps = Mock()
        result = svc.enable_selected([r["id"] for r in rows], self.site)
        scheduler.run_ps.assert_called_once()
        tasks = scheduler.run_ps.call_args.args[1]
        self.assertEqual(len(tasks), 14)
        self.assertEqual(result[0]["chosen_at"], tasks[0]["at"])
        self.assertEqual(tasks[0]["at"][11:19], "09:00:01")

    def test_cross_site(self):
        """验证相同日期和时段可用于不同站点及不同账号。无输入，无返回值。"""
        self.plan()
        for origin, key in ((self.site, "account-b"), ("https://hola.invalid/b", "account-a")):
            other = Checkin(self.db, lambda: self.now, origin=origin, account_key=key)
            self.assertFalse(other.listing())
            other.save_normal([self.day], "08:30", "10:00", 5)
            self.assertEqual(len(other.listing()), 1)
        self.assertEqual(len(self.service.listing()), 2)
        with patch("core.checkin.origin_setting", return_value="https://hola.invalid/b"), self.assertRaises(
            CheckinError
        ):
            self.service.plan_api(self.service.listing()[0])

    def test_token_scope(self):
        """令牌不会被自动带到不同站点或路径。无输入，无返回值。"""
        options = {"ApiOrigin": self.site}
        with (
            patch.object(settings, "get_option", side_effect=options.get),
            patch.object(settings, "set_option", side_effect=options.__setitem__),
            patch.object(settings, "origin_setting", return_value=self.site),
            patch.object(settings, "windows_setting", return_value="test-token"),
        ):
            other = "https://hola.invalid/b"
            settings.save_origin(other)
            self.assertEqual(settings.token_for(other), "")
            self.assertEqual(settings.token_for(self.site), "test-token")
            settings.save_token("new-token", other)
            self.assertEqual(settings.token_for(other), "new-token")

    def test_normal_schedule_bounds_on_create_and_legacy_enable(self):
        for start, end in [("07:00", "07:59"), ("07:59", "08:01"), ("22:00", "23:00")]:
            with self.assertRaisesRegex(CheckinError, "08:00:00"):
                self.service.save_normal([self.day], start, end, 5, slot="morning")
        plan, = self.service.save_normal([self.day], "08:00", "22:59:59", 5, slot="morning")
        with self.db:
            self.db.execute("UPDATE plans SET window_start=?", (self.now.replace(hour=7).isoformat(),))
        with self.assertRaises(CheckinError):
            self.service.enable(plan["id"], self.site)
        self.scheduler.register_many.assert_not_called()

    def test_preview_calendar_single_quote_and_confirm_rechecks_every_price(self):
        service = self.service
        day = "2026-12-10"
        self.api.calendar.return_value["days"] = [dict(date=day, fruitCost="3", usedTimes=[])]
        rows = service.preview_makeup([day], "08:30", "10:00", self.site,
                                      evening_start="19:00", evening_end="21:00")
        self.api.quote.assert_not_called()
        self.api.quote.side_effect = [3, 4]
        with self.assertRaisesRegex(CheckinError, "报价已变化"):
            service.confirm_makeup(rows[0]["batch_id"], 7)
        self.assertEqual(self.api.quote.call_count, 2)
        self.api.request.assert_not_called()

    def test_legacy_makeup_keeps_original_lookup_and_replays_same_uuid(self):
        service = self.service
        rows = service.preview_makeup(["2026-12-10"], "08:30", "10:00", self.site,
                                      evening_start="19:00", evening_end="21:00")
        self.api.request.side_effect = CheckinError("超时")
        pending = service.confirm_makeup(rows[0]["batch_id"], 7)
        original = json.loads(self.api.request.call_args.kwargs["body"])
        self.assertRegex(original["operationId"], r"^[a-f0-9]{32}$")
        legacy = str(UUID(original["operationId"]))
        with self.db:
            self.db.execute("UPDATE makeup_orders SET id=?, request_body=?",
                            (legacy, json.dumps(dict(original, operationId=legacy))))
            self.db.execute("UPDATE plans SET order_id=?", (legacy,))
        self.now += timedelta(minutes=1)
        self.api.request.reset_mock()
        self.api.reason.return_value = "部署中"
        self.api.request.side_effect = [(404, None), (503, dict(code="deployment_draining", submitted=False))]
        result = service.retry(pending[0]["id"])
        lookup, sent = self.api.request.call_args_list
        self.assertTrue(lookup.args[1].endswith("/" + legacy))
        self.assertEqual(json.loads(sent.kwargs["body"]), original)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["order_id"], legacy)

    def test_pending_makeup_other_batch(self):
        """新预览不可阻断历史订单的回执核对。无输入，无返回值。"""
        svc = self.service
        first = svc.preview_makeup(
            ["2026-12-10"], "08:30", "10:00", self.site, evening_start="19:00", evening_end="21:00"
        )
        self.api.request.side_effect = CheckinError("超时")
        submitted = svc.confirm_makeup(first[0]["batch_id"], 7)
        svc.preview_makeup(["2026-12-11"], "08:00", "09:00", self.site)
        self.api.request.side_effect = None
        self.api.request.return_value = (
            200,
            {
                "operationId": str(UUID(submitted[0]["order_id"])),
                "total": 7,
                "packingFee": 1,
                "entries": [
                    dict(date=r["day"], time=r["chosen_at"][11:19], status="succeeded", fruitCost=3)
                    for r in submitted
                ],
            },
        )
        svc.poll_makeup()
        self.assertTrue(all(svc.item(r["id"])["state"] == "succeeded" for r in submitted))

    def test_db_index(self):
        """检查数据库迁移创建新版唯一索引。无输入，无返回值。"""
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 7)
        self.plan()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE plans SET slot='morning'")

    def test_racing_trigger(self):
        """模拟定时触发器在手动提交等待回执时运行，只允许一次提交。无输入，无返回值。"""
        early, _ = self.plan()
        svc = self.service

        def before_reply(method, endpoint, body):
            """输入 method 为方法、endpoint 为路径、body 为单笔请求正文，无单位。输出模拟状态码和回执。"""
            self.assertEqual(svc.item(early["id"])["state"], "held")
            self.now = datetime.fromisoformat(early["chosen_at"])
            svc.run_normal(early["id"], early["revision"])
            return 200, {"succeeded": True, "fruitCost": 3}

        self.api.request.side_effect = before_reply
        result = svc.immediate(svc.immediate_quote(self.site))
        self.assertEqual(result["state"], "succeeded")
        self.api.request.assert_called_once()

    def test_trigger_wins_before_submit(self):
        """模拟先到达的定时执行已成功，手动确认必须拒绝重复签到。无输入，无返回值。"""
        early, _ = self.plan()
        quote = self.service.immediate_quote(self.site)
        self.now = datetime.fromisoformat(early["chosen_at"])
        self.api.calendar.return_value["serverNow"] = self.now.isoformat()
        self.service.run_normal(early["id"], early["revision"])
        with self.assertRaises(CheckinError):
            self.service.immediate(quote)
        self.api.request.assert_called_once()

    def test_migration_v5(self):
        """使用临时的 v5 示例库验证编号、版本和触发时间原样保留。无输入，无返回值。"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample.sqlite3"
            old = sqlite3.connect(path)
            old.executescript(SCHEMA)
            old.execute("CREATE UNIQUE INDEX one_normal_plan_per_slot ON plans(day,slot) WHERE kind='normal'")
            old.execute("PRAGMA user_version=5")
            at = "2026-12-12T08:46:31+08:00"
            old.execute(
                """INSERT INTO plans(id,kind,day,slot,window_start,window_end,chosen_at,state,revision,origin,account_key)
                VALUES ('old','normal',?,'morning',?,?,?,'scheduled',7,?,'account-a')""",
                (self.day, at, at, at, self.site),
            )
            old.commit()
            old.close()
            db = open_db(path)
            try:
                saved = db.execute("SELECT * FROM plans WHERE id='old'").fetchone()
                self.assertEqual(
                    (saved["revision"], saved["chosen_at"], saved["state"]), (7, at, "scheduled")
                )
                self.assertIsNone(saved["manual_at"])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                db.close()

    def test_due_history_limit(self):
        """超出历史首屏限制后，进行中的整单仍可查询。无输入，无返回值。"""
        svc = self.service
        svc.history_limit = 2
        for n in range(6, 11):
            svc.preview_makeup([f"2026-12-{n:02d}"], "08:30", "10:00", self.site)
        self.assertEqual(len(svc.listing()), 2)
        with self.db:
            self.db.execute("UPDATE plans SET state='pending',order_id='e' WHERE day='2026-12-06'")
        self.assertEqual(len(svc.listing()), 3)

    def test_evening_after_immediate(self):
        """早签已即时完成时仍可新建当天晚签，且不会再生成早签草稿。无输入，无返回值。"""
        svc = self.service
        instant = svc.immediate(svc.immediate_quote(self.site))
        early, late = svc.save_normal(
            [self.day], "08:30", "10:00", 5, evening_start="19:00", evening_end="21:00"
        )
        self.assertEqual(instant["id"], early["id"])
        self.assertEqual(late["state"], "draft")
        self.assertEqual([r["slot"] for r in svc.enable_day(self.day, self.site)], ["evening"])
