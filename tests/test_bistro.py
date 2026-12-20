"""小馆使用内存账本和模拟站点，无任何真实食材、任务或凭据操作。"""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from core.bistro import Bistro, ROOT, operate_bistro
from core.bistro_rules import Heat, options, plan, quote, summarize
from core.bistro_store import Ledger, SCHEMA, database, protected
from core.settings import BEIJING, BISTRO_TASK, CheckinError, identity_key

ORIGIN = "https://example.invalid"
KEY = identity_key(ORIGIN, "mock")


def example():
    now = datetime.now(BEIJING)
    def ingredient(code, name, market, value, source="仓库"):
        return dict(code=code, name=name, source=source, available=2, marketPrice=market, saleValue=value, lotId="lot-"+code)
    fish = ingredient("crucian", "银鲫", 4, 2, "鱼篓")
    wheat = ingredient("wheat", "小麦", 2, 1)
    items = [("chowder", "白菜鱼片汤", ingredient("cabbage", "白菜", 2, 1), fish),
             ("fritters", "椒盐茄条", ingredient("eggplant", "茄子", 2, 1), wheat),
             ("pockets", "薯泥茄盒", ingredient("potato", "土豆", 3, 2), ingredient("eggplant", "茄子", 2, 1)),
             ("tart", "草莓麦香派", ingredient("strawberry", "草莓", 4, 3), wheat),
             ("cake", "玉米土豆饼", ingredient("corn", "玉米", 2, 1), ingredient("potato", "土豆", 3, 2)),
             ("noodles", "番茄汤面", ingredient("tomato", "番茄", 2, 1), wheat)]
    dishes = [dict(name=name, code=code, price=9, margin=9-a["marketPrice"]-b["marketPrice"], ingredients=[a, b])
              for code, name, a, b in items]
    guests = ["shi", "tao", "che"]
    tickets = [dict(id="t"+str(i), guest=k, mood="颇合胃口", dish=dishes[i]["code"], status="waiting", offer="offer"+str(i),
                    startedUtc=None, price=9, cost=0, ownValue=0, quality=None, tip=0, hot=False, line=0)
               for i, k in enumerate(guests)]
    scripts = [dict(ticketId=t["id"], order=dict(opening=["今天想吃点家常菜。"], clue="想念家乡的味道。"),
                    voice=dict(reunion=None, exchanges=["好久不见！"])) for t in tickets]
    return dict(day=now.date().isoformat(), serverUtc=now.isoformat(), tickets=tickets, dishes=dishes, scripts=scripts,
                balance=1280, skill=dict(level=3, served=11, untilNext=4, bandPercent=38), heat=None,
                unlocked=["chowder", "cake"], openingGift=True, play=dict(regularCount=3, rarePercent=1),
                memories=[], rareRegistered=False)


def cooking(home):
    t = home["tickets"][0]
    t.update(status="cooking", startedUtc=home["serverUtc"])
    home["heat"] = dict(warmupMs=1000, tickMs=50, hotMs=8000, targets=[(i*25+100)%1000 for i in range(140)])
    return t


class Site:
    origin, token = ORIGIN, "mock"
    url = Mock(scheme="https")

    def __init__(self):
        self.home, self.posts = example(), []
        self.error = 0

    def request(self, method, path, body=None):
        if method == "GET":
            assert path == ROOT and body is None
            return 200, deepcopy(self.home)
        assert method == "POST" and path == ROOT + "/commands"
        payload = json.loads(body)
        self.posts.append(payload)
        if self.error == 1:
            raise CheckinError("断线")
        if self.error == 2:
            return 403, {}
        t = next(t for t in self.home["tickets"] if t["id"] == payload["target"])
        if payload["action"] == "Meet":
            self.home["rareRegistered"] = True
        elif payload["action"] == "Cook":
            cooking(self.home)
        else:
            t.update(status="served", hot=True, quality="good", tip="1",
                     cost=0 if self.home["openingGift"] else 4)
            self.home["openingGift"] = False
        return 200, dict(succeeded=True, message="成功")


class BistroTests(TestCase):
    def setUp(self):
        self.site = Site()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.book = Ledger(self.db, KEY)
        self.shop = Bistro(self.site, self.book)
        self.bound = self.enterContext(patch("core.bistro.binding", return_value=KEY))
        self.home = self.shop.read()
        self.t = self.home["tickets"][0]

    def test_refresh_never_registers_or_cooks(self):
        self.site.home["scripts"][2]["voice"]["reunion"] = "又见面了"
        for _ in range(3):
            self.shop.read()
        self.assertEqual(len(self.book.rows()), 3)
        self.assertEqual(len(self.book.recent()), 1)
        self.assertFalse(self.site.posts)
        self.assertFalse(Ledger(self.db, "another").rows())

    def test_quote_gift_exclusions_and_market_cost(self):
        self.assertEqual(quote(self.home, self.t, options({}))["cost"], 0)
        self.home["openingGift"] = False
        q = quote(self.home, self.t, options({"keep": {"cabbage": 2}}))
        self.assertEqual((q["lots"], q["cost"], q["net"]), (["lot-crucian"], 2, 5))
        cfg = options({"strategy": "全部采购", "exclude": ["crucian"]})
        self.assertEqual(quote(self.home, self.t, cfg)["net"], 3)
        with self.assertRaises(CheckinError):
            quote(self.home, self.t, cfg, ["crucian"])
        self.assertIsNone(plan(self.home, options({"minimum": 15}), 0)[0])
        self.assertIsNone(plan(self.home, options({"cap": 3,"strategy":"全部采购"}), 0)[0])
        self.home["dishes"][0]["ingredients"][0]["lotId"] = None
        self.assertNotIn("cabbage", quote(self.home, self.t, options({}))["selected"])

    def test_automatic_meet_once_requotes_gift_and_stats(self):
        self.site.home["scripts"][2]["voice"]["reunion"] = "重逢"
        self.shop.read()
        self.shop.cfg = options({"strategy": "全部采购", "cap": 6})
        self.shop.run(False)
        self.assertEqual([(p["target"], p["action"]) for p in self.site.posts],
                         [("t2", "Meet"), ("t2", "Steady"), ("t0", "Steady")])
        self.assertEqual(len(set(p["operationId"] for p in self.site.posts)), 3)
        self.shop.read()
        totals = summarize(self.book.rows(), self.home["day"])
        self.assertEqual((totals["served"], totals["rare"], totals["cash"], totals["net"]), (2, 1, 16, 16))
        self.assertEqual(totals["quality"]["可口"], 2)

    def test_timeout_replay_and_forbidden_do_not_duplicate(self):
        q = quote(self.home, self.t, self.shop.cfg)
        self.site.error = 1
        with self.assertRaises(CheckinError):
            self.shop.submit("Steady", "t0", q)
        with self.assertRaises(CheckinError):
            self.shop.run(False)
        self.site.error = 0
        self.shop.reconcile(self.site.posts[0]["operationId"])
        self.assertEqual(self.site.posts[0], self.site.posts[1])
        self.assertIsNone(self.book.get("pending"))
        self.site.error = 2
        t = self.shop.home["tickets"][1]
        with self.assertRaisesRegex(CheckinError, "读写权限"):
            self.shop.submit("Steady", "t1", quote(self.shop.home, t, self.shop.cfg))
        self.assertIsNone(self.book.get("pending"))

    def test_account_change_and_requote_block_posts(self):
        q = quote(self.home, self.t, self.shop.cfg)
        self.site.home["tickets"][0]["offer"] = "different"
        self.shop.read()
        with self.assertRaises(CheckinError):
            self.shop.submit("Steady", "t0", q)
        self.bound.return_value = "other"
        with self.assertRaises(CheckinError):
            self.shop.run(False)
        self.assertFalse(self.site.posts)

    def test_heat_frames_and_manual_cooking(self):
        self.shop.submit("Cook", "t0", quote(self.home, self.t, self.shop.cfg))
        self.shop.run(False)
        self.assertEqual(len(self.site.posts), 1)
        m = Heat(self.shop.home, self.shop.home["tickets"][0])
        for offset, state in [(-1,True), (.01,True), (.02,False), (.15,True), (.22,False), (8, True)]:
            m.change(m.start + offset, state)
        self.assertEqual(m.changes, [3,4])
        with self.assertRaises(CheckinError):
            self.shop.submit("Serve", "t0", changes=[5,5])
        with self.assertRaises(CheckinError):
            self.shop.submit("Serve", "t0", changes=m.changes)
        self.site.home["serverUtc"] = (datetime.now(BEIJING)+timedelta(seconds=10)).isoformat()
        self.shop.read()
        self.shop.submit("Serve","t0",changes=m.changes)
        self.assertEqual(self.site.posts[-1]["heatChanges"], [3,4])
        self.assertNotEqual(self.site.posts[0]["operationId"], self.site.posts[-1]["operationId"])

    def test_pending_resolved_by_read_and_prior_day_not_recounted(self):
        self.site.error = 1
        with self.assertRaises(CheckinError):
            self.shop.submit("Cook", "t0", quote(self.home, self.t, self.shop.cfg))
        cooking(self.site.home)
        self.site.home["day"] = "2099-01-01"
        self.shop.read()
        self.assertIsNone(self.book.get("pending"))
        self.assertEqual(len(self.site.posts), 1)
        self.assertEqual(self.book.rows()[0]["day"],self.home["day"])

    def test_worker_disabled_then_active_then_pause(self):
        with TemporaryDirectory() as temp, patch("core.bistro_store.PATH", Path(temp)/"test.db"), \
                patch("core.bistro.HolaApi",return_value=self.site), patch("core.bistro.origin_setting",return_value=ORIGIN), \
                patch("core.bistro.task_lock"), patch("core.bistro.WindowsScheduler") as scheduler:
            operate_bistro("_bistro-run")
            self.assertFalse(self.site.posts)
            operate_bistro("bistro-settings",account=KEY,config={"farm":True, "fish":True},enable=True)
            scheduler.return_value.register_recurring.assert_called_once_with(BISTRO_TASK, "_bistro-run")
            self.assertEqual(protected(self.site,"仓库")["eggplant"],2)
            self.assertEqual(protected(self.site,"鱼篓")["crucian"],1)
            operate_bistro("_bistro-run")
            self.assertEqual(len(self.site.posts),3)
            self.assertFalse(protected(self.site,"仓库"))
            operate_bistro("bistro-pause",account=KEY)
            scheduler.return_value.remove_task.assert_called_once_with(BISTRO_TASK)
            with database() as db:
                self.assertFalse(Ledger(db,KEY).active())

    def test_discard_never_resubmits_even_if_order_expires(self):
        self.site.error = 1
        with self.assertRaises(CheckinError):
            self.shop.submit("Steady", "t0", quote(self.home, self.t, self.shop.cfg))
        operation = self.site.posts[0]["operationId"]
        self.site.home["day"] = "2099-01-01"
        self.shop.read()
        with self.assertRaises(CheckinError):
            self.shop.reconcile(operation)
        with self.assertRaises(CheckinError):
            self.shop.discard("stale-id")
        self.assertTrue(self.book.get("pending"))
        self.shop.discard(operation)
        self.assertIsNone(self.book.get("pending"))
        self.assertEqual(len(self.site.posts), 1)

    def test_status_empty_tables_permission_and_daily_guards(self):
        with TemporaryDirectory() as temp, patch("core.bistro_store.PATH", Path(temp)/"test.db"), \
                patch("core.bistro.HolaApi", return_value=self.site), patch("core.bistro.origin_setting", return_value=ORIGIN), \
                patch("core.bistro.task_lock"), patch("core.bistro.WindowsScheduler") as scheduler:
            self.site.home["tickets"] = []
            status = operate_bistro("bistro-status")
            self.assertEqual(status["tables"], 0)
            self.assertNotIn("account", status)
            self.site.home = example()
            for cfg, day in [(options({}), "2001-01-01"), (options({"cap": 1}), status["day"])]:
                with self.assertRaisesRegex(CheckinError, "刷新"):
                    operate_bistro("bistro-once", account=KEY, config=cfg, day=day)
            self.assertFalse(self.site.posts)
            operate_bistro("bistro-settings", account=KEY, config={}, enable=True)
            with patch.object(self.site, "request", return_value=(403, {})) as request:
                with self.assertRaisesRegex(CheckinError, "读取权限"):
                    operate_bistro("_bistro-run")
                operate_bistro("_bistro-run")
                request.assert_called_once_with("GET", ROOT)
            scheduler.return_value.remove_task.assert_called_once_with(BISTRO_TASK)
            self.assertFalse(operate_bistro("bistro-status")["active"])
