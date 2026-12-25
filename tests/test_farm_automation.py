"""暂停种植、出售开关和育种托管的离线回归。每次巡查都重新加载账号状态。"""

from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from core import breeding, farm_journal
from core.farm import Farm, farm_enabled, farm_time, operate_farm, sale_scope
from core.settings import CheckinError, FARM_DEFAULTS
from tests.test_farm import breeding_example


class FarmAutomationTests(TestCase):
    def setUp(self):
        self.data = breeding_example()
        self.s = self.data["snapshot"]
        self.plots, self.s["plots"] = self.s["plots"], []
        self.seeds, self.room = self.data["seeds"], self.s["breedingRoom"]
        self.stock, self.posts, self.receipts = {}, [], {}
        self.disconnect = None
        self.extra = 0
        self.api = Mock(origin="https://example.invalid", token="unused")
        self.api.request.side_effect = self.request
        self.settings = {"active": None, "accounts": {}}
        self.config = dict(FARM_DEFAULTS, sell=False)
        self.options = dict(enabled=True, mode="continuous", crop="carrot", name="胡萝卜",
                            keepSeed=True, budget=10, minBalance=500, feeLimit=5)
        self.enterContext(patch("core.farm.save_farm_settings"))
        self.enterContext(patch("core.farm.load_farm_settings", return_value=self.settings))
        self.enterContext(patch("core.farm.farm_lock", return_value=nullcontext()))
        self.enterContext(patch("core.farm.HolaApi", return_value=self.api))
        self.enterContext(patch("core.farm.origin_setting", return_value=self.api.origin))
        self.scheduler = self.enterContext(patch("core.farm.WindowsScheduler")).return_value
        self.protected = self.enterContext(patch("core.bistro_store.protected", return_value={}))
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(farm_journal, "HISTORY_PATH", Path(folder) / "farm.sqlite3"))
        self.enterContext(patch.object(farm_journal, "time", side_effect=lambda: farm_time(self.s["serverUtc"])))
        farm = Farm(self.api, self.settings)
        self.account, self.state = farm.account, farm.state
        self.state["config"] = self.config

    def request(self, method, path, query=None, body=None):
        if method == "GET":
            if path.endswith("inventory"):
                return 200, dict(page=1, seedTotal=len(self.seeds), seeds=deepcopy(self.seeds),
                                 produceGroupTotal=len(self.stock), produceGroups=deepcopy(list(self.stock.values())))
            if path.endswith("orders"):
                return 200, deepcopy(self.data["board"])
            if path.endswith("neighbors"):
                return 200, dict(page=1, total=0, items=[])
            self.assertTrue(path.endswith("/farm/"))
            return 200, deepcopy(self.s)
        command = json.loads(body)
        self.posts.append(command)
        op, action = command["operationId"], command["action"]
        if op in self.receipts:
            original, result = self.receipts[op]
            self.assertEqual(body, original)
            return 200, dict(result, alreadyProcessed=True)
        result = {"succeeded": True}
        if action == "Harvest":
            quantity = 0
            for slot in command["slots"]:
                p = next(p for p in self.s["plots"] if p["slot"] == slot)
                crop = p["crop"]
                group = self.stock.setdefault(crop["code"], dict(crop=crop, stolen=False, quantity=0))
                quantity += p["yield"]
                group["quantity"] += p["yield"]
                p.update(crop=None, seasonId=None, matureUtc=None)
            result["quantity"] = quantity
        elif action == "Water":
            for p in self.s["plots"]:
                if p["slot"] in command["slots"]:
                    p.update(waterCount=p["waterCount"] + 1, matureUtc="2026-12-12T07:50:00Z")
        elif action == "Sell":
            self.assertTrue(command["preserveOrderProduce"])
            self.assertFalse(command["saleGroup"]["stolen"])
            group = self.stock[command["saleGroup"]["cropCode"]]
            group["quantity"] -= command["quantity"]
        elif action == "DeliverOrder":
            order = next(o for o in self.data["board"]["items"] if o["id"] == command["itemId"])
            order["completedUtc"] = self.s["serverUtc"]
            self.stock["carrot"]["quantity"] -= 5
        elif action == "Plant":
            seed = next(b for b in self.seeds if b["id"] == command["itemId"])
            seed["quantity"] -= len(command["slots"])
            self.assertGreaterEqual(seed["quantity"], 0)
        elif action == "StartBreeding":
            self.assertIsNone(self.room["job"])
            seed = next(b for b in self.seeds if b["id"] == command["itemId"])
            self.assertGreater(seed["quantity"], 0)
            seed["quantity"] -= 1
            quote = seed["breeding"]
            self.s["balance"] -= int(quote["fee"])
            ready = datetime.fromisoformat(self.s["serverUtc"]) + timedelta(seconds=int(quote["durationSeconds"]))
            self.room["job"] = dict(id="task-" + op, seedBatchId=seed["id"], crop=seed["crop"],
                                    startedUtc=self.s["serverUtc"], readyUtc=ready.isoformat(), quote=quote)
            result.update(breedingJob=deepcopy(self.room["job"]), balance=self.s["balance"])
        elif action == "CollectBreeding":
            job = self.room["job"]
            self.assertEqual(command["itemId"], job["id"])
            self.assertGreaterEqual(farm_time(self.s["serverUtc"]), farm_time(job["readyUtc"]))
            seed = next(b for b in self.seeds if b["id"] == job["seedBatchId"])
            seed["quantity"] += 1 + self.extra
            self.room["job"] = None
            result.update(quantity=self.extra, balance=self.s["balance"])
        else:
            self.fail(action)
        self.receipts[op] = body, result
        if self.disconnect == action:
            self.disconnect = None
            raise CheckinError("模拟站点已处理但回执丢失")
        return 200, result

    def patrol(self, scheduled=False):
        farm = Farm(self.api, self.settings, farm_journal.FarmJournal())
        farm.run(scheduled=scheduled)
        return farm

    def actions(self):
        return [c["action"] for c in self.posts]

    def test_pause_planting_runs_without_other_options_and_replans_after_water(self):
        self.assertTrue(farm_enabled(self.config))
        self.assertFalse(farm_enabled(None))
        self.s["plots"] = self.plots[:2]
        self.assertFalse(operate_farm("farm-status")["active"])
        result = operate_farm("farm-settings", account=self.account, config=self.config)
        self.assertTrue(result["active"])
        self.scheduler.register_farm.assert_called_once()
        self.state["nextRun"] = 0
        operate_farm("_farm-run")
        self.assertEqual(self.actions(), ["Harvest", "Water"])
        self.assertEqual(self.posts[0]["slots"], [1])
        self.assertEqual(self.stock["carrot"]["quantity"], 8)
        due = farm_time(self.s["plots"][1]["matureUtc"])
        self.assertAlmostEqual(self.state["nextRun"] + self.state["clockOffset"], due + 2, places=3)
        self.assertIn("2 号地", self.state["nextReason"])
        self.assertNotIn("sales", self.state)
        operate_farm("farm-pause", account=self.account)
        self.s["serverUtc"] = self.s["plots"][1]["matureUtc"]
        operate_farm("_farm-run")
        self.assertEqual(self.actions(), ["Harvest", "Water"])
        self.assertTrue(operate_farm("farm-resume", account=self.account)["active"])
        operate_farm("farm-once", account=self.account)
        self.assertEqual(self.actions()[-1], "Harvest")
        self.assertEqual(self.posts[-1]["slots"], [2])

    def test_all_modes_preserve_stock_when_sale_is_off(self):
        self.data["board"]["items"] = []
        for mode in ("off", "orders", "crop"):
            with self.subTest(mode=mode):
                self.config.update(mode=mode, crop="carrot", sell=False)
                self.s["plots"] = [dict(self.plots[0], unlocked=True)]
                self.s["balance"] = 0
                self.seeds.clear()
                self.posts.clear()
                self.patrol()
                self.assertEqual(self.actions(), ["Harvest"])
                self.assertNotIn("sales", self.state)
        self.assertEqual(self.stock["carrot"]["quantity"], 24)

    def test_off_sales_group_by_crop_and_keep_old_produce_and_reservations(self):
        self.s["plots"] = self.plots[:2]
        self.s["plots"][1]["matureUtc"] = self.s["serverUtc"]
        self.stock["carrot"] = dict(self.data["produce"][0], reservedQuantity=22)
        self.protected.return_value = {"carrot": 2}
        self.config.update(sell=True)
        self.patrol()
        self.assertEqual(self.actions(), ["Harvest", "Harvest", "Sell", "Sell"])
        self.assertEqual([p["quantity"] for p in self.posts[2:]], [4, 8])
        self.assertEqual(self.stock["carrot"]["quantity"], 24)
        self.assertEqual(self.stock["tomato"]["quantity"], 0)
        operate_farm("farm-settings", account=self.account, config=dict(self.config, sell=False))
        self.assertFalse(self.state.get("sales"))
        self.stock["carrot"]["reservedQuantity"] = 0
        operate_farm("farm-settings", account=self.account, config=dict(self.config, sell=True))
        self.patrol()
        self.assertEqual(len(self.posts), 4)

    def test_order_delivery_before_sale_without_spare_planting(self):
        self.s["plots"] = self.plots[:1]
        self.data["board"]["items"] = self.data["board"]["items"][:1]
        self.stock["carrot"] = dict(self.data["produce"][0], reservedQuantity=0)
        self.config.update(mode="orders", sell=True)
        self.patrol()
        self.assertEqual(self.actions(), ["Harvest", "DeliverOrder", "Sell"])
        self.assertEqual(self.posts[-1]["quantity"], 3)
        self.assertEqual(self.stock["carrot"]["quantity"], 20)

    def test_pending_sale_rechecks_changed_bistro_protection(self):
        self.config["sell"] = True
        self.s["plots"] = self.plots[:1]
        farm = Farm(self.api, self.settings)
        farm.harvest()
        with patch.object(farm, "apply_pending", side_effect=CheckinError("出售回执未知")):
            with self.assertRaises(CheckinError):
                farm.sell()
        self.assertIn("pending", self.state)
        self.protected.return_value = {"carrot": 1}
        self.patrol()
        self.assertEqual(self.actions(), ["Harvest"])
        self.assertNotIn("pending", self.state)
        self.assertEqual(self.stock["carrot"]["quantity"], 8)

    def test_legacy_sale_scope_and_early_maturity_check(self):
        self.assertEqual(sale_scope(FARM_DEFAULTS), "")
        self.assertEqual(sale_scope(dict(FARM_DEFAULTS, mode="crop")), "crop")
        self.assertEqual(sale_scope(dict(FARM_DEFAULTS, mode="orders")), "")
        self.assertEqual(sale_scope(dict(FARM_DEFAULTS, mode="orders", spareCrop="corn")), "spare")
        self.s["plots"] = [self.plots[1]]
        farm = Farm(self.api, self.settings)
        farm.plan_next(farm.next_crop(), None)
        self.assertTrue(self.state["probe"])
        self.s["serverUtc"] = "2026-12-12T08:10:00Z"
        self.s["plots"][0]["matureUtc"] = self.s["serverUtc"]
        farm.refresh()
        self.assertFalse(farm.check_maturity())
        farm.run(scheduled=True)
        self.assertEqual(self.actions(), ["Harvest"])

    def test_continuous_zero_extra_restarts_and_budget_resets_in_beijing(self):
        self.config["breeding"] = self.options
        self.patrol()
        first = self.room["job"]
        self.assertEqual(self.posts[0]["itemId"], "batch")
        self.assertAlmostEqual(self.state["nextRun"] + self.state["clockOffset"], farm_time(first["readyUtc"]) + 1)
        self.patrol(scheduled=True)
        self.assertEqual(self.actions(), ["StartBreeding"])
        self.s["serverUtc"] = first["readyUtc"]
        self.patrol(scheduled=True)
        self.assertEqual(self.actions(), ["StartBreeding", "CollectBreeding", "StartBreeding"])
        self.assertEqual(self.posts[1]["itemId"], first["id"])
        self.assertIn("新增 0 颗", self.state["status"])
        self.extra = 1
        self.s["serverUtc"] = self.room["job"]["readyUtc"]
        self.patrol()
        self.assertIsNone(self.room["job"])
        self.assertEqual(self.seeds[0]["quantity"], 4)
        self.assertEqual(self.state["breedingDaily"], dict(day="2026-12-12", spent=10, starts=2, collects=2, extra=1))
        self.assertEqual(self.state["nextReason"], "育种预算重置")
        self.assertAlmostEqual(self.state["nextRun"] + self.state["clockOffset"], farm_time("2026-12-12T16:00:02Z"))
        stats = farm_journal.journal_data(self.account)["stats"]
        self.assertEqual([stats[k] for k in ("开始育种", "育种领取", "新增种子", "育种支出")], [2, 2, 1, 10])
        self.s["serverUtc"] = "2026-12-12T16:00:02Z"
        self.patrol()
        self.assertEqual(self.actions()[-1], "StartBreeding")
        self.assertEqual(self.state["breedingDaily"]["spent"], 5)

    def test_collect_only_even_when_store_closed_and_competing_neighbor_due(self):
        self.config["breeding"] = self.options
        self.patrol()
        self.s["rules"]["purchasesEnabled"] = False
        self.config.update(breeding=dict(mode="collect", enabled=True), steal=True)
        self.s["plots"] = [self.plots[1]]
        self.s["serverUtc"] = self.room["job"]["readyUtc"]
        now = farm_time(self.s["serverUtc"])
        self.state.update(probe=True, cropWatch=dict(other=None), ownWake=None, nextNeighbor=now)
        f = Farm(self.api, self.settings)
        self.assertFalse(f.check_maturity())
        f.run(scheduled=True)
        self.assertEqual(self.actions(), ["StartBreeding", "Water", "CollectBreeding"])
        self.assertIsNone(self.room["job"])
        self.s["rules"]["purchasesEnabled"] = True
        self.patrol()
        self.assertNotIn("StartBreeding", self.actions()[1:])

    def test_target_combines_batches_ignores_tutorial_and_resumes_after_depletion(self):
        self.config["breeding"] = dict(self.options, mode="target", target=4)
        seed = self.seeds[0]
        self.seeds.extend([dict(seed, id="gift", breeding=dict(seed["breeding"], fee=3), quantity=1),
                           dict(seed, id="tutorial", tutorial=True, quantity=20)])
        self.patrol()
        self.assertFalse(self.posts)
        self.assertIn("已达到目标", self.state["status"])
        seed["quantity"] -= 1
        self.patrol()
        self.assertEqual(self.posts[0]["itemId"], "gift")
        self.extra = 1
        self.s["serverUtc"] = self.room["job"]["readyUtc"]
        self.patrol()
        self.assertEqual(self.actions(), ["StartBreeding", "CollectBreeding"])
        self.assertIn("已达到目标", self.state["status"])

    def test_no_start_when_locked_unavailable_expensive_stale_or_low_on_funds(self):
        self.config["breeding"] = self.options
        for target, changes, text in (
            (self.room, dict(unlocked=False), "解锁"),
            (self.s["rules"], dict(purchasesEnabled=False), "暂停购买"),
            (self.seeds[0], dict(tutorial=True), "原种"),
            (self.seeds[0], dict(quantity=0), "原种"),
            (self.seeds[0]["breeding"], dict(fee=6), "单次上限"),
            (self.seeds[0]["breeding"], dict(version=2), "过期"),
            (self.s, dict(balance=504), "保留余额"),
            (self.options, dict(budget=4), "剩余预算"),
        ):
            with self.subTest(reason=text), patch.dict(target, changes):
                self.patrol()
                self.assertIn(text, self.state["status"])
                self.assertFalse(self.posts)
        self.room.update(unlocked=False)
        with self.assertRaisesRegex(CheckinError, "手动解锁"):
            operate_farm("farm-settings", account=self.account, config=self.config)
        self.scheduler.register_farm.assert_not_called()

    def test_lost_start_and_collect_replay_same_operation_without_second_charge(self):
        self.config["breeding"] = self.options
        self.disconnect = "StartBreeding"
        self.patrol()
        self.assertIn("pending", self.state)
        self.assertEqual(self.s["balance"], 1275)
        self.patrol()
        self.assertNotIn("pending", self.state)
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.state["breedingDaily"]["spent"], 5)
        self.s["serverUtc"] = self.room["job"]["readyUtc"]
        self.extra = 1
        self.disconnect = "CollectBreeding"
        self.patrol()
        self.assertIn("pending", self.state)
        self.patrol()
        self.assertEqual(self.posts[2], self.posts[3])
        self.assertEqual(self.actions()[-1], "StartBreeding")
        self.assertEqual(len(self.receipts), 3)
        self.assertEqual(self.state["breedingDaily"]["extra"], 1)
        self.assertEqual(self.s["balance"], 1270)

    def test_lost_start_checks_current_authorization_when_no_job_exists(self):
        self.config["breeding"] = self.options
        farm = Farm(self.api, self.settings)
        with patch.object(farm, "apply_pending", side_effect=CheckinError("请求未发出")):
            farm.run()
        self.assertIn("pending", self.state)
        self.seeds[0]["breeding"]["fee"] = 8
        self.patrol()
        self.assertFalse(self.posts)
        self.assertIn("未重送", self.state["status"])
        self.assertIn("pending", self.state)
        operate_farm("farm-reconcile", account=self.account)
        self.assertNotIn("pending", self.state)
        self.assertFalse(self.posts)

    def test_paused_breeding_requires_manual_reconciliation_of_paid_job(self):
        self.config["breeding"] = self.options
        self.disconnect = "StartBreeding"
        self.patrol()
        operate_farm("farm-pause-breeding", account=self.account)
        self.patrol()
        self.assertEqual(len(self.posts), 1)
        self.assertIn("pending", self.state)
        operate_farm("farm-reconcile", account=self.account)
        self.assertNotIn("pending", self.state)
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.state["breedingDaily"]["spent"], 5)
        self.assertEqual(self.s["balance"], 1275)

    def test_protect_one_seed_across_planting_sources_and_no_double_hold(self):
        self.config.update(mode="crop", crop="carrot", breeding=self.options)
        self.s["plots"] = [dict(self.plots[4], slot=i) for i in range(1, 4)]
        crop = self.seeds[0]["crop"]
        crop["orderOnly"] = True
        self.s["rules"]["crops"][0]["orderOnly"] = True
        farm = Farm(self.api, self.settings)
        self.assertEqual(farm.planting_stock()[0]["quantity"], 2)
        farm.run()
        self.assertEqual(self.actions(), ["Plant", "StartBreeding"])
        self.assertEqual(self.posts[0]["slots"], [1, 2])
        self.seeds[0]["quantity"] = 1
        self.assertEqual(farm.planting_stock()[0]["quantity"], 1)
        self.room["job"] = None
        farm.refresh()
        farm.config.update(mode="orders", spareCrop="carrot")
        self.assertFalse(farm.plant([(crop, 8)]))
        self.assertFalse(farm.plant([(crop, None)], spare=True))
        self.assertEqual(self.actions(), ["Plant", "StartBreeding"])
        self.options["keepSeed"] = False
        self.assertEqual(farm.planting_stock()[0]["quantity"], 1)

    def test_breeding_pause_is_local_and_harvest_remains_enabled(self):
        self.config["breeding"] = self.options
        operate_farm("farm-settings", account=self.account, config=self.config)
        self.patrol()
        self.api.request.reset_mock()
        operate_farm("farm-pause-breeding", account=self.account)
        self.api.request.assert_not_called()
        self.assertFalse(breeding.plan(self.state["config"]))
        self.assertEqual(self.settings["active"], self.account)
        self.s["plots"] = self.plots[:1]
        self.s["serverUtc"] = self.room["job"]["readyUtc"]
        self.patrol()
        self.assertEqual(self.actions(), ["StartBreeding", "Harvest"])
        self.assertIsNotNone(self.room["job"])
