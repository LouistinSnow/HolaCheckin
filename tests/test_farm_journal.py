"""隔离的农场七日巡查、请求统计、原图与留地决策回归。"""

from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from core import farm_journal as history
from core.api import HolaApi, close_connection
from core.farm import Farm, farm_time, operate_farm, order_plan
from core.settings import CheckinError
from tests.test_farm import example


NOW = datetime.fromisoformat("2026-12-20T23:59:59+08:00").timestamp()


def observed(slot=1, season="one", **changes):
    row = dict(own=False, slot=slot, season=season, mature=NOW+3600, checks=[NOW+1800], name="小麦",
               owner="小禾", reason="尚未到期", protected=NOW+4400, available=NOW+4400,
               advance=1800, at=NOW)
    row.update(changes)
    return row


class FarmHistoryTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "history.sqlite3"
        self.enterContext(patch.object(history, "HISTORY_PATH", self.path))
        self.clock = self.enterContext(patch.object(history, "time", return_value=NOW))
        self.data = example()
        self.api = Mock(origin="https://example.invalid", token="test-credential")
        self.api.request.return_value = 200, self.data["snapshot"]
        self.j = history.FarmJournal()
        self.farm = Farm(self.api, dict(active=None, accounts={}), self.j)
        self.farm.save = Mock()
        self.account = self.farm.account

    def load(self, **kw):
        return history.journal_data(self.account, **kw)

    def test_rounds_across_restarts_compare_maturity_and_ignore_other_accounts(self):
        for i, season in enumerate(("one", "one", "two", None)):
            j = history.FarmJournal()
            j.account = self.account
            j.kind = "邻居复查"
            j.visits["neighbor"] = {}
            if season:
                j.observe("neighbor", observed(season=season, mature=NOW+3600-i*60))
            j.finish("检查完成")
        recent = self.load(limit=2)
        self.assertTrue(recent["more"])
        self.assertEqual(recent["rounds"][0]["rows"][0]["reason"], "原季已结束")
        self.assertTrue(recent["rounds"][1]["rows"][0]["changed"])
        self.assertEqual(recent["fields"]["neighbor"], [])
        older = self.load(before=recent["rounds"][-1]["id"])
        self.assertEqual(len(older["rounds"]), 2)
        row = older["rounds"][0]["rows"][0]
        self.assertEqual((row["previous"], row["mature"]), (NOW+3600, NOW+3540))
        self.assertFalse(history.journal_data("another")["rounds"])

    def test_beijing_midnight_and_seven_days_with_no_service_calls(self):
        self.j.kind = "定时巡查"
        self.j.request("GET")
        self.j.observe("neighbor", observed(保护中=True))
        self.j.receipt(dict(action="Harvest", operationId="old"), dict(feature="own"),
                       dict(succeeded=True, quantity=4))
        self.j.finish()
        self.assertEqual(self.load()["stats"]["GET"], 1)
        self.clock.return_value = NOW + 1
        self.assertEqual(self.load()["stats"]["收获"], 0)
        self.assertEqual(self.load()["stats"]["GET"], 0)
        self.clock.return_value = NOW + 6*86400
        self.assertEqual(len(self.load()["rounds"]), 1)
        self.clock.return_value += 1
        self.assertEqual(self.load()["rounds"], [])
        self.assertFalse(self.load()["fields"])
        self.api.request.assert_called_once()

    def test_settlements_use_receipts_and_dedupe_replays(self):
        for i, (command, result) in enumerate((
            (dict(action="Harvest"), dict(quantity="24")),
            (dict(action="Sell", quantity=10), dict(profit=8, saleAmount="51")),
            (dict(action="Sell", quantity=3, expectedSale=dict(amount=9)), dict(saleAmount=0)),
            (dict(action="BuySeeds"), dict(balance=12000)),
            (dict(action="DeliverOrder"), dict(orderReceipt=dict(saleValue=120, bonus=0,
                                                              rewardSeed=dict(code="x"), rewardSeedValue=15))),
            (dict(action="Steal"), dict(quantity=3)),
            (dict(action="Steal"), dict(succeeded=False, caught=True)),
            (dict(action="Steal"), dict(succeeded=False)),
        )):
            pending = dict(feature="steal" if command["action"] == "Steal" else "own", cost=14, submitted=NOW)
            command.update(operationId=str(i))
            result.setdefault("succeeded", True)
            self.j.receipt(command, pending, result)
            self.j.receipt(command, pending, dict(result, alreadyProcessed=True))
        self.j.receipt(dict(action="Sell", operationId="manual", quantity=3), dict(feature="hand"),
                       dict(succeeded=True, saleAmount=100))
        stats = self.load()["stats"]
        self.assertEqual(stats["收获"], 24)
        self.assertEqual((stats["出售收入"], stats["购种支出"], stats["售出"]), (51, 14, 13))
        self.assertEqual((stats["订单货款"], stats["订单加奖"], stats["奖励种子"]), (120, 0, 1))
        self.assertEqual([stats[k] for k in ("采摘成功", "采摘数量", "拦截", "采摘失败")], [1, 3, 1, 1])

    def test_cross_day_receipt_no_double_count_or_secrets(self):
        self.clock.return_value = NOW+5
        self.j.receipt(dict(action="Harvest", operationId="one"), dict(feature="own", submitted=NOW),
                       dict(succeeded=True, quantity=7, alreadyProcessed=True))
        self.assertEqual(self.load()["stats"]["收获"], 0)
        self.api.request.return_value = 200, dict(succeeded=True, quantity=2, balance=9999)
        self.farm.send("BuySeeds", feature="own", cropCode="carrot", quantity=2)
        self.assertEqual(self.load()["stats"]["购种支出"], 8)
        self.assertNotIn(self.api.token.encode(), self.path.read_bytes())

    def test_fields_advance_stolen_protected_and_attempted_per_season(self):
        n = self.data["neighbor"]
        p = n["plots"][0]
        p.update(stolen=2, protectedUntilUtc="2026-12-12T08:30:00Z")
        n["plots"] = [p]
        self.j.kind = "邻居复查"
        for _ in range(2):
            self.farm.neighbor_due(n, farm_time(n["serverUtc"]), set())
            self.j.finish()
        p["attempted"] = True
        self.farm.neighbor_due(n, farm_time(n["serverUtc"]), set())
        self.j.finish()
        stats = self.load()["stats"]
        self.assertEqual((stats["保护中"], stats["已被摘"], stats["已尝试"]), (1, 1, 1))
        self.assertEqual(self.load()["fields"]["neighbor"][0]["reason"], "本季已尝试")

    def test_timeline_rejects_stale_points_and_suppresses_cooldown(self):
        fields = {"neighbor": [observed(checks=[NOW-60, NOW+1800, NOW+2500])],
                  "self": [observed(own=True, owner="自家")]}
        state = dict(nextRun=NOW+60, nextReason="订单刷新", ownEvents=[(NOW+60, "订单刷新")],
                     neighbors={"neighbor": NOW+10}, config=dict(mode="orders", steal=True),
                     stealCooldown=NOW+2000, cropWatch=dict(checks=[NOW-120, NOW+240]))
        rows = history.timeline(state, fields, NOW)
        self.assertEqual(rows[0][0], NOW+60)
        self.assertEqual([r[0] for r in rows if r[1] == "邻居复查"], [NOW+2500])
        self.assertEqual([r[0] for r in rows if r[1] == "自家复查"], [NOW+240])
        self.assertEqual([r[0] for r in rows], sorted(r[0] for r in rows))
        self.assertFalse(history.timeline(dict(state, nextRun=0), fields, NOW))
        self.assertFalse(any("邻居复查" == r[1] for r in history.timeline(dict(state, scanStart=NOW+1), fields, NOW)))

    def test_selected_filters_only_reach_the_right_endpoint(self):
        f = self.farm
        self.api.request.return_value = 200, dict(items=[])
        f.inspect("neighbors", page=2, search="田", following=True)
        self.assertEqual(self.api.request.call_args.kwargs["query"], dict(page=2, search="田", followingOnly="true"))
        f.inspect("neighbors")
        self.assertNotIn("followingOnly", self.api.request.call_args.kwargs["query"])
        for category in ("stolen", "guard", "golden"):
            f.inspect("logs", page=2, category=category)
            self.assertEqual(self.api.request.call_args.kwargs["query"], dict(page=2, category=category))
        for section in ("history", "breeding_logs"):
            f.inspect(section, category="guard", following=True)
            self.assertEqual(self.api.request.call_args.kwargs["query"], {"page": 1})
        self.api.request.reset_mock()
        with self.assertRaises(CheckinError):
            f.inspect("logs", category="invalid")
        with self.assertRaises(CheckinError):
            f.inspect("neighbors", search="x"*81)
        self.api.request.assert_not_called()

    def test_http_counter_includes_retry_without_replaying_post(self):
        api = HolaApi.__new__(HolaApi)
        api.request_observer = self.j.request
        api.origin, api.token = "https://example.invalid", "test"
        from urllib.parse import urlsplit
        api.url = urlsplit(api.origin)
        close_connection()
        self.addCleanup(close_connection)
        with patch("core.api.http.client.HTTPSConnection") as conn:
            c = conn.return_value
            c.request.side_effect = [ConnectionResetError(), None, ConnectionResetError()]
            c.getresponse.return_value.status = 200
            c.getresponse.return_value.read.return_value = b"{}"
            api.request("GET", "/api/farm/")
            with self.assertRaises(CheckinError):
                api.request("POST", "/api/farm/commands", body="{}")
        self.j.finish()
        stats = self.load()["stats"]
        self.assertEqual((stats["GET"], stats["POST"]), (2, 1))

    def test_worker_probe_records_local_result_and_no_requests_when_early(self):
        f = self.farm
        s = f.snapshot
        s["plots"] = [s["plots"][1]]
        p = s["plots"][0]
        now = farm_time(s["serverUtc"])
        state = dict(config=dict(mode="orders", steal=False, feed=False), armed=True, origin=self.api.origin,
                     nextRun=NOW+3, probe=True, cropWatch=dict(season=["2", p["seasonId"]],
                     checks=[now, now+600], other=None))
        settings = dict(accounts={self.account: state}, active=self.account)
        self.api.request.reset_mock()
        with patch("core.farm.farm_lock", return_value=nullcontext()), patch("core.farm.save_farm_settings"), \
                patch("core.farm.load_farm_settings", return_value=settings), patch("core.farm.WindowsScheduler"), \
                patch("core.farm.origin_setting", return_value=self.api.origin), \
                patch("core.farm.HolaApi", return_value=self.api), patch("core.farm.epoch_now", return_value=NOW):
            operate_farm("_farm-run")
            self.api.request.assert_not_called()
            self.assertFalse(self.path.exists())
            state["nextRun"] = NOW
            operate_farm("_farm-run")
            self.api.request.assert_called_once()
        self.assertEqual(self.load()["rounds"][0]["kind"], "自家复查")
        self.assertEqual(self.load()["fields"]["self"][0]["checks"], [now+600])

    def test_order_plan_uses_shared_stock_and_actual_spare_slots(self):
        f = self.farm
        b, s = self.data["board"], f.snapshot
        s["rules"]["orders"] = dict(ordinaryPerDay=3, ordinary=dict(cropKinds=2, maxYieldPercent=100))
        b["items"][0]["items"][0].update(quantity=26, owned=20)
        b["items"] = [b["items"][0], dict(deepcopy(b["items"][0]), id="2", slot=2)]
        s["plots"] = [dict(s["plots"][3], slot=i, seasonId=str(i)) for i in range(1,5)] + [
            dict(s["plots"][4], slot=i) for i in range(5,11)]
        plan = order_plan(s, b, {})
        self.assertEqual((plan["expected"], plan["growing"], plan["free"], plan["reserved"]), (6, 4, 6, 2))
        self.assertEqual(plan["slots"], [5, 6, 7, 8])
        self.assertEqual(sum(r["used"] for r in plan["rows"]), 32)
        f.reserve, f.demand = 6, Counter(carrot=32)
        f.inventory = Mock(return_value=([dict(self.data["seeds"][0], quantity=8)], {}))
        f.send = Mock(return_value=dict(succeeded=True))
        f.plant([(s["plots"][0]["crop"], None)], spare=True)
        self.assertEqual(f.send.call_args.kwargs["slots"], plan["slots"])
        self.assertEqual(order_plan(s, b, {"1":"1"})["slots"], [5, 6, 7])
        s["plots"][0]["stolen"] = 1
        self.assertEqual(order_plan(s, b, {})["slots"], [])
        b["needsRefresh"] = True
        self.assertFalse(order_plan(s, b, {})["ready"])

    def test_journal_failure_does_not_change_a_confirmed_transaction(self):
        self.path.write_bytes(b"invalid database")
        self.api.request.return_value = 200, dict(succeeded=True, quantity=7)
        self.farm.send("Harvest", feature="own", slots=[1])
        self.assertNotIn("pending", self.farm.state)
        self.assertTrue(self.j.failed)
        self.assertTrue(self.load()["error"])
