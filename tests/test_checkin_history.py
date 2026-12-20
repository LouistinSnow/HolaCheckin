"""用真实 SDK、内存计划库与模拟站点验证站点历史、复查和结果核对。"""
from datetime import datetime, timedelta
from email.message import Message
from email.utils import format_datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, MagicMock, patch

from hola_sdk import API_VERSION
from core.api import HolaApi, history_page, retry_delay
from core.checkin import Checkin, calendar_today
from core.settings import BEIJING, CheckinError, ReadUnavailable, identity_key
from core.storage import open_db, SCHEMA
from ui.messaging import MessagePanel


def history_item(record="r", status="succeeded"):
    return dict(id=record, date="2026-12-20", time="08:45:00", isMakeUp=False, fruitCost="3", status=status)


def page(*items, current=1, total=None):
    count = len(items) if total is None else total
    return dict(page=current, pageSize=5, totalPages=(count+4)//5, totalCount=count, items=list(items))


class SDKTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(API_VERSION, "2026-12-20")
        self.enterContext(patch("core.api.token_for", return_value="test-only-secret"))
        self.api = HolaApi("https://example.invalid/sub/site/")
        self.connect = self.enterContext(patch("http.client.HTTPSConnection"))
        self.conn = self.connect.return_value

    def response(self, data, status=200, delay=None):
        body = json.dumps(data).encode()
        response = MagicMock(status=status, length=len(body), will_close=False)
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        if delay:
            response.headers["Retry-After"] = delay
        response.getheader.side_effect = response.headers.get
        response.read.return_value = body
        self.conn.getresponse.return_value.__enter__.return_value = response

    def test_history_checks_real_sdk_path_pagination_and_duplicates(self):
        self.response(page(history_item(), history_item("r2", "refunded"), history_item("r3", "pending"),
                           current=2, total=8))
        res = self.api.history(2)
        self.assertEqual((res["page"], res["totalPages"], res["totalCount"]), (2, 2, 8))
        self.assertEqual([i["id"] for i in res["items"]], ["r", "r2", "r3"])
        self.assertEqual(res["items"][1]["fruitCost"], 3)
        self.assertEqual(self.conn.request.call_args.args[:2], ("GET", "/sub/site/api/checkin/history?page=2"))
        self.assertEqual(self.connect.call_args.kwargs["timeout"], 10)
        self.conn.close.assert_called()

    def test_calendar_no_post_or_sdk_auto_retry(self):
        self.response({"days": []})
        self.assertEqual(self.api.calendar(), {"days": []})
        self.assertEqual(self.conn.request.call_args.args[:2], ("GET", "/sub/site/api/checkin/calendar"))
        self.conn.request.side_effect = TimeoutError
        with self.assertRaises(ReadUnavailable):
            self.api.calendar()
        self.assertEqual(self.conn.request.call_count, 2)

    def test_permission_denied_no_redirect_or_token_in_message(self):
        for status in (401, 403, 308):
            self.response({"message":"test-only-secret", "code":"denied"}, status)
            with self.assertRaises(CheckinError) as caught:
                self.api.history()
            self.assertNotIsInstance(caught.exception, ReadUnavailable)
            self.assertNotIn("test-only-secret", str(caught.exception))
        self.assertEqual(self.conn.request.call_count, 3)

    def test_429_respects_server_wait(self):
        self.response(dict(message="slow", requestId="r1"), 429, "125")
        with self.assertRaises(ReadUnavailable) as cm:
            self.api.calendar()
        self.assertEqual(cm.exception.retry_after, 125)
        self.assertIn("r1", str(cm.exception))
        self.conn.request.assert_called_once()
        later = datetime.now(BEIJING) + timedelta(minutes=3)
        self.assertTrue(175 <= retry_delay(format_datetime(later)) <= 181)

    def test_history_empty_pages_bad_fields(self):
        self.assertEqual(history_page(page())["totalPages"], 1)
        for change in (dict(id=""), dict(time="bad"), dict(isMakeUp=0), dict(status="unknown"), dict(fruitCost=-1)):
            with self.assertRaises(CheckinError):
                history_page(page(dict(history_item(), **change)))
        for value in (-1, 0, True, "1"):
            with self.assertRaises(CheckinError):
                self.api.history(value)
        self.conn.request.assert_not_called()

    def test_batch_lookup_is_get_with_original_id(self):
        from hola_sdk import HolaClient
        self.response({"items": []})
        with HolaClient(base_url=self.api.origin, token=self.api.token) as client:
            client.checkin.get_makeup_batch("old-id")
        self.assertEqual(self.conn.request.call_args.args[:2], ("GET", "/sub/site/api/checkin/makeup-batches/old-id"))


class PrecheckTests(unittest.TestCase):
    def setUp(self):
        self.db = open_db(":memory:")
        self.addCleanup(self.db.close)
        self.origin = "https://example.invalid/sub"
        self.user = sha256(b"u1").hexdigest()
        self.enterContext(patch("core.checkin.origin_setting", return_value=self.origin))
        self.api = Mock(origin=self.origin)
        self.api.account.return_value = self.user
        self.api.quote.return_value = 1
        self.api.request.return_value = 200, dict(succeeded=True, fruitCost=1)
        self.scheduler = Mock()
        self.day = "2026-12-20"
        self.now = datetime(2026, 12, 20, 8, 0, tzinfo=BEIJING)
        self.svc = Checkin(self.db, lambda: self.now, lambda origin: self.api, self.scheduler,
                           origin=self.origin, account_key=self.user)
        self.api.calendar.side_effect = lambda: self.calendar()

    def calendar(self, *used):
        return dict(today=self.day, serverNow=self.now.isoformat(), bound=True,
                    days=[dict(date=self.day, usedTimes=list(used))])

    def plan(self, start="08:30", end="10:00"):
        self.svc.save_normal([self.day], start, end, 2, evening_start="19:00", evening_end="21:00")
        early, late = self.svc.enable_day(self.day, self.origin)
        self.db.execute("UPDATE plans SET chosen_at=window_start")
        self.db.commit()
        self.now = datetime.fromisoformat(early["window_start"]) + timedelta(minutes=30)
        return self.svc.item(early["id"]), self.svc.item(late["id"])

    def trigger(self, row):
        self.svc.run_normal(row["id"], row["revision"])
        return self.svc.item(row["id"])

    def test_remote_early_skips_and_evening_still_charged_once(self):
        early, late = self.plan()
        self.api.calendar.side_effect = lambda: self.calendar("08:45:00", "08:45:00")
        item = self.trigger(early)
        self.assertEqual(item["state"], "site_exists")
        self.assertIsNone(item["request_body"])
        self.assertIn("08:45:00", item["detail"])
        self.api.quote.assert_not_called()
        self.api.request.assert_not_called()
        self.assertEqual(len(self.svc.archive_finished()), 1)
        self.now = datetime.fromisoformat(late["chosen_at"])
        self.assertEqual(self.trigger(late)["state"], "succeeded")
        self.trigger(late)
        self.api.request.assert_called_once()

    def test_custom_morning_after_noon_blocks_both_modes(self):
        early, late = self.plan("13:00", "14:00")
        self.api.calendar.side_effect = lambda: self.calendar("14:00:00.550")
        with self.assertRaisesRegex(CheckinError, "14:00:00"):
            self.svc.immediate_quote(self.origin)
        self.assertEqual(self.trigger(early)["state"], "site_exists")
        self.api.request.assert_not_called()
        self.now = datetime.fromisoformat(late["chosen_at"])
        self.assertEqual(self.trigger(late)["state"], "succeeded")
        self.api.request.assert_called_once()

    def test_price_cap_after_transient_error(self):
        early, _ = self.plan()
        self.api.quote.side_effect = [ReadUnavailable("offline"), 3]
        retry = self.trigger(early)
        self.now = datetime.fromisoformat(retry["precheck_at"])
        self.assertEqual(self.trigger(retry)["state"], "failed")
        self.api.request.assert_not_called()

    def test_crossing_end_during_quote_does_not_submit(self):
        early, _ = self.plan()
        def slow_quote(day):
            self.now = datetime.fromisoformat(early["window_end"]) + timedelta(seconds=1)
            return 1
        self.api.quote.side_effect = slow_quote
        self.assertEqual(self.trigger(early)["state"], "missed")
        self.api.request.assert_not_called()

    def test_new_attempt_can_be_cancelled_or_redrawn(self):
        early, _ = self.plan()
        self.api.calendar.side_effect = ReadUnavailable("offline")
        retry = self.trigger(early)
        self.svc.redraw(retry["id"])
        updated = self.svc.item(retry["id"])
        self.assertIsNone(updated["precheck_at"])
        self.assertEqual(updated["precheck_count"], 0)
        self.assertEqual(updated["state"], "scheduled")
        self.svc.cancel(updated["id"])
        self.assertEqual(self.trigger(retry)["state"], "cancelled")
        self.api.request.assert_not_called()

    def test_refunded_history_alone_does_not_block(self):
        early, _ = self.plan()
        self.api.history.return_value = page(history_item(status="refunded"))
        self.assertEqual(self.trigger(early)["state"], "succeeded")
        self.api.history.assert_not_called()

    def test_precheck_delays_persistent_and_no_replay(self):
        early, _ = self.plan()
        self.api.calendar.side_effect = ReadUnavailable("offline")
        original = early["chosen_at"]
        for n, delay in enumerate((30, 60, 120), 1):
            row = self.trigger(early)
            self.assertEqual(row["precheck_count"], n)
            self.assertEqual(row["chosen_at"], original)
            self.assertEqual(row["revision"], early["revision"] + 1)
            self.assertIsNone(row["request_body"])
            due = self.now + timedelta(seconds=delay)
            self.assertEqual(datetime.fromisoformat(row["precheck_at"]), due)
            self.scheduler.register.assert_called_with(early, row["revision"], due)
            self.trigger(row)
            self.now = due
            self.trigger(early)
            early = row
        self.assertEqual(self.trigger(early)["state"], "failed")
        self.assertEqual(self.api.calendar.call_count, 4)
        self.assertEqual(self.scheduler.register.call_count, 3)
        self.api.request.assert_not_called()

    def test_recheck_observes_other_device(self):
        early, _ = self.plan()
        self.api.calendar.side_effect = [ReadUnavailable("limited", 160), self.calendar("08:32:45")]
        waiting = self.trigger(early)
        self.now += timedelta(seconds=160)
        self.assertEqual(self.now.isoformat(), waiting["precheck_at"])
        self.assertEqual(self.trigger(waiting)["state"], "site_exists")
        self.api.request.assert_not_called()

    def test_no_more_attempts_when_retry_outside_window(self):
        early, _ = self.plan()
        self.now = self.now.replace(hour=9, minute=59, second=40)
        self.api.calendar.side_effect = ReadUnavailable("offline")
        self.assertEqual(self.trigger(early)["state"], "missed")
        self.scheduler.register.assert_not_called()
        self.api.request.assert_not_called()

    def test_calendar_missing_today_never_means_available(self):
        bad = self.calendar()
        for change in (dict(days=[]), dict(days=[{"date":self.day}]), dict(days=bad["days"]*2),
                       dict(serverNow="bad"), dict(bound=False), dict(today="2026-12-21")):
            with self.assertRaises(ReadUnavailable):
                calendar_today(dict(bad, **change))
        early, _ = self.plan()
        self.api.calendar.side_effect = lambda: self.calendar("bad")
        self.assertEqual(self.trigger(early)["precheck_count"], 1)
        self.api.request.assert_not_called()

    def test_new_identity_or_denied_stops_precheck(self):
        early, late = self.plan()
        self.api.account.return_value = "other"
        self.assertEqual(self.trigger(early)["state"], "failed")
        self.api.account.return_value = self.user
        self.now = datetime.fromisoformat(late["chosen_at"])
        self.api.calendar.side_effect = CheckinError("403")
        self.assertEqual(self.trigger(late)["state"], "failed")
        self.api.request.assert_not_called()
        self.scheduler.register.assert_not_called()

    def test_rearm_registration_failure_safe(self):
        early, _ = self.plan()
        self.api.quote.side_effect = ReadUnavailable("offline")
        self.scheduler.register.side_effect = CheckinError("denied")
        item = self.trigger(early)
        self.assertEqual((item["state"], item["precheck_count"]), ("failed", 0))
        self.api.request.assert_not_called()

    def test_cancel_during_precheck_does_not_rearm(self):
        early, _ = self.plan()
        def cancel():
            self.svc.cancel(early["id"])
            raise ReadUnavailable("gone")
        self.api.calendar.side_effect = cancel
        self.assertEqual(self.trigger(early)["state"], "cancelled")
        self.scheduler.register.assert_not_called()
        self.api.request.assert_not_called()

    def test_post_timeout_never_queues_a_new_check(self):
        early, _ = self.plan()
        self.api.request.side_effect = ReadUnavailable("lost")
        pending = self.trigger(early)
        self.assertEqual(pending["state"], "pending")
        self.trigger(early)
        self.api.request.assert_called_once()
        self.scheduler.register.assert_not_called()

    def test_readonly_receipt_after_window_checks_identity_and_original_body(self):
        early, _ = self.plan()
        self.api.request.side_effect = CheckinError("timeout")
        row = self.trigger(early)
        self.now += timedelta(days=1)
        data = dict(pending=False, succeeded=True, alreadyProcessed=True, fruitCost="1")
        for op, account, reply in ((row["id"], "other", data), ("other", self.user, data),
                                   (row["id"], self.user, dict(data, pending=True)), (row["id"], self.user, {})):
            with self.assertRaises(CheckinError):
                self.svc.apply_receipt(row["id"], op, account, reply)
            self.assertEqual(self.svc.item(row["id"])["state"], "pending")
        done = self.svc.apply_receipt(row["id"], row["id"], self.user, data)
        self.assertEqual((done["state"], done["paid_cost"]), ("succeeded", 1))
        self.assertEqual(row["request_body"], done["request_body"])
        self.api.request.assert_called_once()

    def test_session_lookup_ignores_stale_result_and_never_replays(self):
        early, _ = self.plan()
        self.api.request.side_effect = CheckinError("timeout")
        row = self.trigger(early)
        panel = MessagePanel.__new__(MessagePanel)
        panel.ready, panel.receipt, panel.view = True, None, Mock()
        panel.app = Mock(origin=self.origin, busy=False)
        panel.me = dict(userId="u1")
        panel.account = identity_key(self.origin, "token")
        self.enterContext(patch("ui.messaging.token_for", return_value="token"))
        panel.check_receipt(row)
        key = panel.receipt[0]
        self.assertEqual(panel.view.send.call_args.kwargs["operation"], early["id"])
        panel.finish_receipt(dict(id="bogus", status="200"))
        panel.finish_receipt(dict(id=key, status="404"))
        panel.app.invoke.assert_not_called()
        panel.me = dict(userId="u2")
        with self.assertRaises(CheckinError):
            panel.check_receipt(row)
        panel.me = dict(userId="u1")
        panel.check_receipt(row)
        panel.finish_receipt(dict(id=panel.receipt[0], status="200", data={"pending":True}))
        self.assertEqual(panel.app.invoke.call_args.args, ("receipt",))
        self.api.request.assert_called_once()

    def test_v6_migration_preserves_tasks_and_inflight_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"old.db"
            db = sqlite3.connect(path)
            db.executescript(SCHEMA)
            for field in ("manual_at", "replaces_id", "replaces_state"):
                db.execute(f"ALTER TABLE plans ADD COLUMN {field} TEXT")
            db.execute("PRAGMA user_version=6")
            db.execute("""INSERT INTO plans(id,kind,day,window_start,window_end,chosen_at,state,request_body,revision)
                          VALUES ('p','normal','day','start','end','at','pending','original request',8)""")
            db.commit()
            db.close()
            db = open_db(path)
            try:
                row = db.execute("SELECT * FROM plans").fetchone()
                self.assertEqual((row["revision"], row["request_body"], row["state"]), (8,"original request","pending"))
                self.assertEqual((row["precheck_count"], row["precheck_at"]), (0,None))
            finally:
                db.close()
