"""农场、订单、仓库和邻居操作全部使用模拟数据。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import nullcontext

from core.settings import CheckinError, FARM_DEFAULTS
from core.farm import Farm, farm_time, operate_farm, order_plots, order_reserve, run_farm_worker
from core.manual import action_preview, trade_quantity, order_demand, order_shortages


def example():
    """无输入。返回单个离线农场视图，作物单位为个、价格为果果、时间为 UTC。"""
    carrots = dict(
        code="carrot",
        name="胡萝卜",
        unitPrice=2,
        seedPrice=4,
        growthMinutes=30,
        enabled=True,
        requiredLevel=1,
        orderOnly=False,
        maxRewardYield=0,
        **{"yield": 8},
    )
    crops = [dict(carrots, code=c, name=n) for c, n in (("carrot", "胡萝卜"), ("tomato", "番茄"), ("corn", "玉米"))]
    plots = [
        dict(
            slot=i,
            unlocked=i < 6,
            soilLevel=2,
            seasonId=str(i) if i < 5 else None,
            crop=crops[(i - 1) % 3] if i < 5 else None,
            plantedUtc="2026-12-12T05:30:00Z",
            matureUtc=("2026-12-12T07:00:00Z" if i == 1 else "2026-12-12T09:00:00Z") if i < 5 else None,
            waterCount=0,
            maxWaters=3,
            attempted=False,
            canSteal=i == 1,
            stealableQuantity=2,
            stolen=0,
            protectedUntilUtc=None,
            **{"yield": 8},
        )
        for i in range(1, 7)
    ]
    s = dict(
        ownerName="测试账号",
        ownerId="owner",
        serverUtc="2026-12-12T07:45:00Z",
        version=1,
        isOwner=True,
        rules=dict(
            enabled=True,
            readOnly=False,
            crops=crops,
            purchasesEnabled=True,
            theftDailyAttempts=10,
            theftDailyValue=200,
            theftPerFarmAttempts=4,
            theftEnabled=True,
            theftMinLevel=2,
            soils=[dict(level=2, yieldPercent=0)],
            tutorialYield=5,
            dogFoodPrice=5,
            dogMaxHours=24,
            allowNeighborWater=True,
            catchFine=5,
            catchCooldownMinutes=10,
        ),
        level=8,
        opened=True,
        plots=plots,
        dogLevel=2,
        dogFedUntilUtc="2026-12-12T10:30:00Z",
        balance=1280,
        experience=60,
        nextLevelExperience=120,
        dailyTheftAttempts=0,
        dailyTheftValue=0,
        protectionUntilUtc=None,
        dogCatchPercent=15,
    )
    customer = dict(title="新鲜蔬菜", name="邻居", message="测试")
    order = dict(
        id="order",
        slot=1,
        customer=customer,
        items=[dict(crop=carrots, owned=20, quantity=5)],
        acceptedUtc="2026-12-12T01:02:03Z",
        completedUtc=None,
        status="Accepted",
        canDeliver=True,
        saleValue=10,
        bonus=3,
        experience=5,
    )
    board = dict(
        enabled=True,
        version=1,
        slots=2,
        needsRefresh=False,
        items=[order, dict(deepcopy(order), id="other", slot=2, acceptedUtc=None, status="Available")],
        completedToday=2,
        completedTotal=27,
        replacementsLeft=1,
        nextRefreshUtc="2026-12-12T16:00:00Z",
        seedRewardsLeft=1,
    )
    return dict(
        snapshot=s,
        neighbor=dict(deepcopy(s), ownerId="neighbor", ownerName="小林", isOwner=False),
        account="mock",
        active=False,
        pending=False,
        status="",
        config=FARM_DEFAULTS,
        nextRun=0,
        section="plots",
        board=board,
        seeds=[dict(crop=carrots, id="batch", quantity=3, tutorial=False)],
        produce=[dict(crop=carrots, quantity=20, reservedQuantity=5, stolen=x) for x in (False, True)],
    )


def breeding_example():
    data = example()
    data["snapshot"]["rules"].update(breedingUnlockPrice=100)
    data["snapshot"]["breedingRoom"] = dict(unlocked=True, job=None)
    data["seeds"][0]["breeding"] = dict(
        version="1", fee="5", basisPrice=25, usesHarvestValue=False, successPercent=50, durationSeconds=90,
    )
    return data


class FarmTests(TestCase):
    def setUp(self):
        """无输入。建立模拟客户端、账号和收成，无返回值。"""
        work = self.enterContext(TemporaryDirectory())
        self.enterContext(patch("core.farm_journal.HISTORY_PATH", Path(work) / "test.sqlite3"))
        self.data = example()
        self.api = Mock(origin="https://example.invalid", token="test")
        self.api.request.return_value = 200, self.data["snapshot"]
        self.farm = Farm(self.api, dict(active=None, accounts={}))
        self.farm.save = Mock()

    def test_reserve_counts_only_plots_covering_net_demand(self):
        s, order = self.farm.snapshot, self.data["board"]["items"][0]
        order["items"][0].update(quantity=20, owned=8)
        demand = order_demand(dict(items=[order, dict(order, id="second"), dict(order, completedUtc="done"),
                                          dict(order, acceptedUtc=None)]))
        self.assertEqual(demand, {"carrot":32})
        base = s["plots"][3]
        s["plots"] = [dict(base, slot=i, seasonId=str(i)) for i in range(1, 11)]
        self.assertEqual(order_plots(s, demand, {}), 4)
        s["plots"][0]["stolen"] = 6
        self.assertEqual(order_plots(s, demand, {}), 5)
        s["plots"][1]["crop"] = dict(base["crop"], shopGift=True)
        s["plots"][2]["crop"] = dict(base["crop"], code="other")
        s["plots"][3]["seasonId"] = None
        s["plots"][4]["matureUtc"] = s["serverUtc"]
        s["plots"][5]["stolen"] = 8
        s["plots"][6]["unlocked"] = False
        s["plots"][7].pop("yield")
        self.assertEqual(order_plots(s, demand, {"9":"9", "10":"last-season"}), 2)

    def test_six_reserved_four_growing_six_free_only_two_remain_empty(self):
        farm = self.farm
        farm.config.update(mode="orders", spareCrop="carrot")
        farm.reserve = 6
        farm.demand["carrot"] = 32
        s = farm.snapshot
        s["plots"] = ([dict(s["plots"][3], slot=i, seasonId=str(i)) for i in range(1,5)]
                      + [dict(s["plots"][4], slot=i) for i in range(5,11)])
        farm.inventory = Mock(return_value=([dict(self.data["seeds"][0], quantity=8)], {}))
        farm.send = Mock(return_value=dict(succeeded=True))
        needs = [(s["rules"]["crops"][0], None)]
        farm.plant(needs, spare=True)
        self.assertEqual(farm.send.call_args.kwargs["slots"], [5,6,7,8])
        self.assertIn("实际预留 2 块", farm.messages[-1])
        farm.state["sparePlots"] = {"2":"2"}
        farm.plant(needs, spare=True)
        self.assertEqual(farm.send.call_args.kwargs["slots"], [5,6,7])
        farm.demand["carrot"] = 33
        self.assertFalse(farm.plant(needs, spare=True))
        self.assertEqual(farm.send.call_count, 2)

    def test_schedule_after_water_uses_earliest_server_time_without_cap(self):
        farm = self.farm
        s = farm.snapshot
        s["plots"] = s["plots"][1:3]
        farm.config.update(mode="crop", crop="carrot")
        farm.own_crops = Mock()
        refreshed = deepcopy(s)
        refreshed["plots"][1]["matureUtc"] = "2026-12-12T08:42:13Z"
        self.api.request.reset_mock()
        self.api.request.side_effect = [(200, {"succeeded":True}), (200, refreshed)]
        farm.run()
        self.assertAlmostEqual(farm.state["maturesAt"] + farm.clock_offset,
                               farm_time(refreshed["plots"][1]["matureUtc"]), delta=.01)
        self.assertGreater(farm.state["nextRun"] - farm.state["lastRun"], 1100)
        self.assertTrue(farm.state["probe"])
        self.assertIn("3 号地", farm.state["nextReason"])
        self.assertEqual(self.api.request.call_count, 2)

    def test_two_midpoints_are_consumed_once_then_wait_for_maturity(self):
        farm, s = self.farm, self.farm.snapshot
        farm.config.update(mode="crop", crop="carrot")
        s["plots"] = [s["plots"][3]]
        plot = s["plots"][0]
        plot["matureUtc"] = "2026-12-12T08:15:00Z"
        farm.plan_next(plot, None)
        self.api.request.reset_mock()
        for when in ("2026-12-12T07:55:00Z", "2026-12-12T08:05:00Z"):
            self.assertAlmostEqual(farm.state["nextRun"] + farm.clock_offset, farm_time(when), places=3)
            s["serverUtc"] = when
            farm.refresh()
            self.assertTrue(farm.check_maturity())
        self.assertEqual(self.api.request.call_count, 2)
        self.assertTrue(all(c.args[0]=="GET" for c in self.api.request.call_args_list))
        self.assertFalse(farm.state["probe"])
        self.assertAlmostEqual(farm.state["nextRun"] + farm.clock_offset, farm_time(plot["matureUtc"]) + 2, places=3)

    def test_midpoint_sees_earlier_maturity_or_harvest_and_other_work(self):
        farm, s = self.farm, self.farm.snapshot
        farm.config.update(mode="orders")
        s["plots"] = [s["plots"][3]]
        plot = s["plots"][0]
        farm.plan_next(plot, (farm_time("2026-12-12T08:20:00Z"), "订单刷新"))
        s["serverUtc"] = "2026-12-12T08:10:01Z"
        plot["matureUtc"] = "2026-12-12T08:14:00Z"
        farm.refresh()
        original = deepcopy(farm.state)
        self.assertTrue(farm.check_maturity())
        self.assertFalse(farm.state["probe"])
        self.assertAlmostEqual(farm.state["nextRun"] + farm.clock_offset, farm_time(plot["matureUtc"])+2)
        farm.state.update(original)
        plot["matureUtc"] = "2026-12-12T08:35:00Z"
        self.assertTrue(farm.check_maturity())
        self.assertEqual(farm.state["nextReason"], "订单刷新")
        farm.state.update(original)
        plot["matureUtc"] = s["serverUtc"]
        self.assertFalse(farm.check_maturity())

    def test_probes_allow_for_large_water_reduction_across_plots(self):
        farm, s = self.farm, self.farm.snapshot
        s["rules"].update(waterReductionPercent="10", waterMaxReductionPercent="30")
        s["plots"] = [s["plots"][1],s["plots"][2]]
        first, other = s["plots"]
        first.update(waterCount=1, maxWaters=1, matureUtc="2026-12-12T22:45:00Z")
        other.update(waterCount=0, maxWaters=1, matureUtc="2026-12-12T23:00:00Z")
        other["crop"]["growthMinutes"] = 900
        start = farm_time(s["serverUtc"])
        self.assertEqual(farm.crop_checks(start+900*60), [start+300*60, start+825*60+2])
        other["waterCount"] = 1
        self.assertEqual(farm.crop_checks(start+900*60), [])
        other["waterCount"] = 0
        self.assertEqual(farm.crop_checks(start+12*60), [start+360])
        self.assertEqual(farm.crop_checks(start+599), [])

    def test_idle_and_earlier_independent_events(self):
        farm = self.farm
        farm.config.update(mode="orders", feed=True)
        farm.own_crops = Mock()
        farm.snapshot["plots"] = []
        farm.run()
        self.assertEqual(farm.state["nextReason"], "看门狗守护到期")
        farm.own_crops.side_effect = lambda: farm.wake(farm_time("2026-12-12T09:00:00Z"), "订单刷新")
        farm.run()
        self.assertEqual(farm.state["nextReason"], "订单刷新")
        farm.config["feed"] = False
        farm.own_crops.side_effect = None
        farm.run()
        self.assertAlmostEqual(farm.state["nextRun"]+farm.clock_offset, farm_time("2026-12-12T16:00:02Z"))
        self.assertIn("次日", farm.state["nextReason"])

    def test_worker_rearms_after_persistent_failure_respects_retry_after(self):
        farm = self.farm
        farm.settings["active"] = farm.account
        farm.state.update(config=dict(FARM_DEFAULTS, mode="orders"), origin=self.api.origin)
        self.api.retry_after = 720
        self.api.request.return_value = 429, {"message":"请稍后再试"}
        self.api.reason.return_value = "请稍后再试"
        with (
            patch("core.farm.farm_lock", return_value=nullcontext()),
            patch("core.farm.load_farm_settings", return_value=farm.settings),
            patch("core.farm.save_farm_settings"),
            patch("core.farm.origin_setting", return_value=self.api.origin),
            patch("core.farm.HolaApi", return_value=self.api),
            patch("core.farm.WindowsScheduler") as scheduler,
        ):
            run_farm_worker()
            scheduler.return_value.register_farm.assert_called_once_with(farm.state["nextRun"])
            self.assertGreaterEqual(farm.state["nextRun"]-farm.state["lastRun"],720)
            self.api.request.reset_mock()
            run_farm_worker()
            self.api.request.assert_not_called()
            operate_farm("farm-pause", account=farm.account)
            scheduler.return_value.remove_task.assert_called_once()
            self.assertEqual(farm.state["nextRun"],0)

    def test_confirmed_soil_upgrade_includes_previous_level_and_version(self):
        s = self.farm.snapshot
        s["rules"]["soils"].append(dict(level=3, price=20, requiredLevel=2))
        self.api.request.side_effect = [(200, dict(succeeded=True)), (200,s)]
        self.farm.manual(self.farm.offer("UpgradeSoil", 1))
        command = json.loads(self.api.request.call_args_list[-2].kwargs["body"])
        self.assertEqual(command["expectedLevel"], 2)
        self.assertEqual(command["version"], s["version"])

    def test_preview_actions(self):
        """所有手动动作必须产生已确认的指令。无输入，无返回值。"""
        for intent in [
            dict(action="Plant", slots=[5], id="batch"),
            dict(action="Water", slots=[2, 3]),
            dict(action="Water", slots=[2], owner="neighbor"),
            dict(action="Harvest", slots=[1]),
            dict(action="BuySeeds", code="carrot", quantity=2),
            dict(action="AcceptOrder", id="other"),
            dict(action="DeliverOrder", id="order"),
            dict(action="ReplaceOrder", id="other"),
            dict(action="AbandonOrder", id="order"),
            dict(action="Steal", owner="neighbor", slots=[1]),
        ]:
            with self.subTest(intent=intent):
                preview = action_preview(self.data, intent)
                self.assertEqual(preview["action"], intent["action"])
                if intent.get("owner") and intent["action"] == "Water":
                    self.assertEqual(preview["fields"]["itemId"], "2")
                if intent["action"] == "Steal":
                    self.assertEqual(preview["fields"]["expectedCatchPercent"], 15)

    def test_sale(self):
        """只出售订单预留之外的自种或采摘作物。无输入，无返回值。"""
        for stolen in (True, False):
            intent = dict(action="Sell", group=("carrot", 2, stolen), quantity=15, all=True)
            fields = action_preview(self.data, intent)["fields"]
            self.assertEqual(fields["expectedSale"], dict(quantity=15, amount=30))
            self.assertTrue(fields["preserveOrderProduce"])
            self.assertEqual(fields["saleGroup"]["stolen"], stolen)
            self.assertEqual(trade_quantity(self.data["produce"][0]), 15)
            with self.assertRaises(CheckinError):
                action_preview(self.data, dict(intent, quantity=16))

    def test_unlock_and_begin_require_available_batch_and_same_quote(self):
        data = breeding_example()
        s, seed = data["snapshot"], data["seeds"][0]
        room = s["breedingRoom"]
        begin = dict(action="StartBreeding", id=seed["id"])
        unlock = dict(action="UnlockBreeding")
        with self.assertRaises(CheckinError):
            action_preview(data, unlock)
        room["unlocked"] = False
        self.assertEqual(action_preview(data, unlock)["guard"]["fee"], 100)
        with self.assertRaises(CheckinError):
            action_preview(data, begin)
        room["unlocked"] = True
        for change in (dict(tutorial=True), dict(quantity=0), dict(breeding=None),
                       dict(breeding=dict(seed["breeding"], version=2))):
            with self.assertRaises(CheckinError):
                action_preview(dict(data, seeds=[dict(seed, **change)]), begin)
        preview = action_preview(data, begin)
        self.assertEqual(preview["fields"], dict(itemId="batch"))
        self.assertIn("00:01:30", preview["text"])
        self.farm.snapshot = s
        self.farm.inventory = Mock(return_value=([dict(seed, breeding=dict(seed["breeding"], fee=6))], {}))
        self.api.request.reset_mock()
        result = self.farm.manual_batch([dict(intent=begin, preview=preview, section="breeding")])
        self.assertTrue(result["failure"])
        self.api.request.assert_not_called()
        s["balance"] = 4
        with self.assertRaises(CheckinError):
            action_preview(data, begin)

    def test_collect_existing_job_when_store_closed_and_zero_extra_seeds(self):
        data = breeding_example()
        s, seed = data["snapshot"], data["seeds"][0]
        self.farm.snapshot = s
        s["rules"]["purchasesEnabled"] = False
        job = dict(id="job-99", crop=seed["crop"], quote=seed["breeding"], readyUtc="2026-12-12T07:45:01Z")
        s["breedingRoom"]["job"] = job
        intent = dict(action="CollectBreeding", id=job["id"])
        with self.assertRaisesRegex(CheckinError, "尚未"):
            action_preview(data, intent)
        s["serverUtc"] = job["readyUtc"]
        with self.assertRaises(CheckinError):
            action_preview(data, dict(intent, id="batch"))
        self.api.request.return_value = 200, dict(succeeded=True, quantity=0)
        result = self.farm.manual_batch([dict(intent=intent, preview=action_preview(data, intent), section="breeding")])
        self.assertFalse(result["failure"])
        self.assertEqual(result["receipts"][0]["quantity"], 0)
        command = json.loads(self.api.request.call_args.kwargs["body"])
        self.assertEqual(command["itemId"], "job-99")
        self.assertEqual(command["action"], "CollectBreeding")

    def test_breeding_unknown_outcome_preserves_operation_and_never_auto_retries(self):
        data = breeding_example()
        self.farm.snapshot = data["snapshot"]
        self.farm.inventory = Mock(return_value=(data["seeds"], {}))
        intent = dict(action="StartBreeding", id="batch")
        job = dict(section="breeding", intent=intent, preview=action_preview(data, intent))
        self.api.request.reset_mock()
        self.api.request.side_effect = [CheckinError("断线"), (200, dict(succeeded=True, alreadyProcessed=True))]
        self.assertTrue(self.farm.manual_batch([job])["pending"])
        self.assertFalse(self.farm.reconcile(automatic=True))
        self.api.request.assert_called_once()
        self.farm.refresh = Mock()
        self.assertTrue(self.farm.reconcile())
        first, second = self.api.request.call_args_list
        self.assertEqual(first, second)
        self.assertTrue(json.loads(first.kwargs["body"])["operationId"])

    def test_order_needs(self):
        """只统计已接订单，扣除库存和预计净收成。无输入，无返回值。"""
        self.data["board"]["items"][0]["items"][0]["quantity"] = 40
        self.assertEqual(order_shortages(self.data["board"], self.data["snapshot"]), {"carrot": 4})

    def test_stop_on_change(self):
        """检查防止种子改价和自动模式下手动提交。无输入，无返回值。"""
        intent = dict(action="BuySeeds", code="carrot", quantity=2)
        job = dict(section="shop", intent=intent, preview=action_preview(self.data, intent))
        self.farm.settings["active"] = self.farm.account
        with self.assertRaises(CheckinError):
            self.farm.manual_batch([job])
        self.farm.settings["active"] = None
        self.api.reset_mock()
        self.farm.snapshot["rules"]["crops"][0]["seedPrice"] = 9
        self.assertTrue(self.farm.manual_batch([job])["failure"])
        self.api.request.assert_not_called()

    def test_pause_offline(self):
        """不联网暂停任务，原配置保留。无输入，无返回值。"""
        cfg = dict(FARM_DEFAULTS, mode="orders", feed=True, steal=True)
        settings = {"active": "a", "accounts": {"a": {"config": cfg}}}
        with (
            patch("core.farm.farm_lock", return_value=nullcontext()),
            patch("core.farm.load_farm_settings", return_value=settings),
            patch("core.farm.save_farm_settings"),
            patch("core.farm.WindowsScheduler"),
            patch("core.farm.HolaApi") as api,
        ):
            operate_farm("farm-pause", account="a")
            self.assertIsNone(settings["active"])
            self.assertTrue(settings["accounts"]["a"]["config"]["feed"])
            api.assert_not_called()

    def test_pending(self):
        """结果未知时托管不得重发手动指令，核对时保留请求编号。无输入，无返回值。"""
        intent = dict(action="Water", slots=[2])
        job = dict(section="plots", intent=intent, preview=action_preview(self.data, intent))
        self.api.request.side_effect = [
            CheckinError("超时"),
            (200, dict(succeeded=True)),
            (200, self.data["snapshot"]),
        ]
        self.assertTrue(self.farm.manual_batch([job])["pending"])
        saved = deepcopy(self.farm.state["pending"])
        self.assertFalse(self.farm.reconcile(True))
        self.assertTrue(self.farm.reconcile(False))
        self.assertEqual(self.api.request.call_args_list[-2].kwargs["body"], saved["body"])
        self.assertEqual(json.loads(saved["body"])["slots"], [2])

    def test_source_groups(self):
        """完整仓库包含邻居收成，托管出售仅使用自种部分。无输入，无返回值。"""
        self.farm.read = Mock(
            return_value=dict(
                page=1, seeds=[], seedTotal=0, produceGroupTotal=2, produceGroups=self.data["produce"]
            )
        )
        self.assertEqual(len(self.farm.inventory()[1]), 1)
        self.assertEqual(len(self.farm.inventory(True)[1]), 2)

    def test_delivery_batch(self):
        """第二单提交前重新检查库存，库存若被前一单耗尽则保留第一单结果。无输入，无返回值。"""
        board = self.data["board"]
        first, second = board["items"]
        second.update(status="Accepted", acceptedUtc=first["acceptedUtc"])
        jobs = []
        for order in board["items"]:
            intent = dict(action="DeliverOrder", id=order["id"])
            jobs.append(dict(section="orders", intent=intent, preview=action_preview(self.data, intent)))
        for available in (False, True):
            with self.subTest(available=available):
                updated = deepcopy(board)
                updated["items"][0]["completedUtc"] = "2026-12-12T07:55:00Z"
                updated["items"][1]["canDeliver"] = available
                self.api.request.reset_mock()
                self.api.request.side_effect = [
                    (200, board),
                    (200, dict(succeeded=True, orderReceipt=first)),
                    (200, self.data["snapshot"]),
                    (200, updated),
                    (200, dict(succeeded=True, orderReceipt=second)),
                ]
                result = self.farm.manual_batch(jobs)
                posts = [
                    json.loads(c.kwargs["body"])
                    for c in self.api.request.call_args_list
                    if c.args[0] == "POST"
                ]
                self.assertEqual([p["itemId"] for p in posts], ["order", "other"] if available else ["order"])
                self.assertEqual(len(result["receipts"]), len(posts))
                self.assertEqual(bool(result["failure"]), not available)
                self.assertEqual(len(set(p["operationId"] for p in posts)), len(posts))

    def visits(self, result=None):
        """输入 result 为单次模拟采摘回执或 None，产量单位为个。返回所有已提交的模拟指令列表。"""
        farm = self.farm
        farm.config = dict(FARM_DEFAULTS, steal=True)
        # 邻居用例只安排串门，避免自家成熟时间参与排序。
        farm.snapshot["plots"] = []
        neighbor = self.data["neighbor"]
        neighbor["plots"][0].update(slot=8, seasonId="season-z")
        submitted = []

        def request(method, endpoint, query=None, body=None):
            """输入 method、endpoint、query、body 为方法、路径、查询和请求，均无单位。返回状态码和模拟农场数据。"""
            if method == "POST":
                fields = json.loads(body)
                submitted.append(fields)
                return 200, result or dict(succeeded=True, quantity=2, message="采摘完成")
            if endpoint.endswith("/neighbors"):
                return 200, dict(page=1, total=1, items=[dict(userId="neighbor", matureCount=1)])
            self.assertEqual(query, {"ownerId": "neighbor"})
            return 200, neighbor

        self.api.request.side_effect = request
        return submitted

    def test_steal_same_payload(self):
        """同一地块的手动与自动请求须包含完全相同的季次、地块、农场主及拦截率。无输入，无返回值。"""
        posts = self.visits()
        intent = dict(action="Steal", owner="neighbor", slots=[8])
        job = dict(section="neighbors", intent=intent, preview=action_preview(self.data, intent))
        self.assertFalse(self.farm.manual_batch([job])["failure"])
        now = farm_time(self.data["snapshot"]["serverUtc"])
        self.farm.state["neighbors"] = {"neighbor": now + 260}
        self.farm.run()
        self.assertEqual(len(posts), 2)
        self.assertNotEqual(posts[0].pop("operationId"), posts[1].pop("operationId"))
        self.assertEqual(posts[0], posts[1])
        self.assertEqual(posts[0]["slots"], [8])
        self.assertEqual(posts[0]["itemId"], "season-z")
        self.assertEqual(posts[0]["targetUserId"], "neighbor")
        self.assertIn("采摘 1 块", self.farm.state["status"])

    def test_steal_season_changed(self):
        """确认与提交之间换季时，即使新一季也能采摘，仍须终止。无输入，无返回值。"""
        posts = self.visits()
        intent = dict(action="Steal", owner="neighbor", slots=[8])
        job = dict(section="neighbors", intent=intent, preview=action_preview(self.data, intent))
        self.data["neighbor"]["plots"][0]["seasonId"] = "new-season"
        self.assertTrue(self.farm.manual_batch([job])["failure"])
        self.assertEqual(posts, [])

    def test_neighbor_water_two_absolute_checks_then_actual_protection(self):
        posts = self.visits()
        farm, n = self.farm, self.data["neighbor"]
        n["rules"].update(waterReductionPercent="10", waterMaxReductionPercent="30", matureProtectionMinutes=15)
        p = n["plots"][0]
        n["plots"] = [p]
        p["crop"]["growthMinutes"] = 900
        p.update(matureUtc="2026-12-12T22:45:00Z", protectedUntilUtc="2026-12-12T23:00:00Z",
                 maxWaters=1, waterCount=0, canSteal=False)
        start = farm_time(n["serverUtc"])
        first, second = start + 810*60+2, start + 855*60+2
        self.assertEqual(farm.neighbor_due(n,start,set()),first)
        self.assertEqual(farm.neighbor_due(n,first,set()),second)
        self.assertEqual(farm.neighbor_due(n,second,set()), start+915*60)
        p.update(waterCount=1, matureUtc="2026-12-12T21:15:00Z", protectedUntilUtc="2026-12-12T21:30:00Z")
        self.assertEqual(farm.neighbor_due(n,first,set()),start+825*60)
        self.assertNotIn("neighbor",farm.state["neighborChecks"])
        self.assertEqual(posts, [])

    def test_neighbor_probe_only_reads_due_neighbor_and_replans_after_watering(self):
        posts = self.visits()
        farm, n = self.farm, self.data["neighbor"]
        n["rules"].update(waterReductionPercent=10, waterMaxReductionPercent=30, matureProtectionMinutes=15)
        p = n["plots"][0]
        n["plots"] = [p]
        p["crop"]["growthMinutes"] = 100
        p.update(matureUtc="2026-12-12T09:25:00Z", protectedUntilUtc="2026-12-12T09:40:00Z",
                 maxWaters=1, waterCount=0, canSteal=False)
        start = farm_time(n["serverUtc"])
        farm.state.update(neighbors={"neighbor":start, "future":start+50000}, scanAt=start+40000)
        farm.run()
        self.assertEqual(farm.state["nextReason"],"复查邻居浇水和成熟时间")
        self.assertAlmostEqual(farm.state["nextRun"]+farm.clock_offset, start+5402, places=3)
        farm.config.update(mode="orders",feed=True)
        farm.snapshot["plots"] = []
        farm.snapshot["serverUtc"] = n["serverUtc"] = "2026-12-12T09:15:02Z"
        farm.clock_offset += 5402
        p.update(waterCount=1,matureUtc="2026-12-12T09:15:00Z",protectedUntilUtc="2026-12-12T09:30:00Z")
        farm.own_crops = Mock()
        farm.auto_feed = Mock()
        self.api.request.reset_mock()
        farm.run(scheduled=True)
        farm.own_crops.assert_not_called()
        farm.auto_feed.assert_not_called()
        self.api.request.assert_called_once()
        self.assertEqual(self.api.request.call_args.kwargs["query"], {"ownerId":"neighbor"})
        self.assertAlmostEqual(farm.state["nextRun"]+farm.clock_offset,start+6300,places=3)
        self.assertEqual(posts, [])
        n["serverUtc"] = "2026-12-12T09:30:01Z"
        farm.clock_offset += 899
        p["canSteal"] = True
        farm.run(scheduled=True)
        self.assertEqual([row["action"] for row in posts], ["Steal"])
        self.assertEqual(posts[0]["itemId"], "season-z")

    def test_watered_neighbor_fixed_protection_and_attempts(self):
        self.visits()
        farm, n = self.farm, self.data["neighbor"]
        n["rules"].update(waterReductionPercent=10, waterMaxReductionPercent=30, matureProtectionMinutes=15)
        p = n["plots"][0]
        n["plots"] = [p]
        p.update(matureUtc="2026-12-12T09:25:00Z", maxWaters=1, waterCount=1, canSteal=False)
        start = farm_time(n["serverUtc"])
        self.assertEqual(farm.neighbor_due(n,start,set()),start+115*60)
        p.update(waterCount=0)
        n["protectionUntilUtc"]="2026-12-12T11:00:00Z"
        self.assertEqual(farm.neighbor_due(n,start,set()),start+195*60)
        self.assertGreater(farm.neighbor_due(n,start,{8}),start+195*60)

    def test_steal_protection(self):
        """成熟地块处于保护期时等待准确到期时间，保护解除后才能提交。无输入，无返回值。"""
        posts = self.visits()
        neighbor = self.data["neighbor"]
        plot = neighbor["plots"][0]
        plot.update(protectedUntilUtc="2026-12-12T07:45:19Z", canSteal=False, stealBlockedReason="保护中")
        self.farm.run()
        self.assertFalse(posts)
        self.assertIn("保护中", self.farm.state["status"])
        self.assertAlmostEqual(
            self.farm.state["nextRun"] + self.farm.clock_offset,
            farm_time(plot["protectedUntilUtc"]),
            delta=0.5,
        )
        neighbor["serverUtc"] = "2026-12-12T07:45:20Z"
        plot.update(canSteal=True, stealBlockedReason=None)
        self.farm.clock_offset += 20
        self.farm.run()
        self.assertEqual(len(posts), 1)

    def test_steal_limits(self):
        """重复采摘、失效地块、每日次数、价值上限和冷却均不可触发写请求。无输入，无返回值。"""
        posts = self.visits()
        neighbor = self.data["neighbor"]
        p = neighbor["plots"][0]
        for fields in (
            dict(attempted=True),
            dict(seasonId=None),
            dict(stealableQuantity=0),
            dict(matureUtc="2026-12-12T10:00:00Z"),
            dict(canSteal=False),
        ):
            neighbor["plots"][0] = dict(p, **fields)
            self.farm.reset_visits()
            self.farm.neighbor_harvest()
        neighbor["plots"][0] = p
        for key, amount in (("dailyTheftAttempts", 10), ("dailyTheftValue", 200), ("level", 1)):
            with patch.dict(self.farm.snapshot, {key: amount}):
                self.farm.reset_visits()
                self.farm.neighbor_harvest()
        self.farm.state["stealCooldown"] = farm_time(neighbor["serverUtc"]) + 100
        self.farm.neighbor_harvest()
        self.assertFalse(posts)

    def test_caught_stops_other_plots(self):
        """看门狗拦截后立即停止并保存冷却时间（分钟转秒）。无输入，无返回值。"""
        posts = self.visits(dict(succeeded=False, caught=True, balance=0, message="被拦截"))

        def refresh_balance():
            """无输入。只有重新读取的自家余额才代表实际扣费，单位为果果。无返回值。"""
            self.assertEqual(self.farm.snapshot["balance"], 1280)
            self.farm.snapshot["balance"] = 1275

        self.farm.refresh = Mock(side_effect=refresh_balance)
        n = self.data["neighbor"]
        n["plots"][1] = dict(n["plots"][0], slot=2, seasonId="other-season")
        self.farm.run()
        self.assertEqual(len(posts), 1)
        self.assertAlmostEqual(self.farm.state["stealCooldown"], farm_time(n["serverUtc"]) + 600, delta=1)
        self.assertEqual(self.farm.snapshot["balance"], 1275)
        self.farm.run()
        self.assertEqual(len(posts), 1)

    def test_auto_accept_multiple_and_share_stock(self):
        """首单缺料时继续接单，所有在途委托只抵扣一次共享库存和已种作物。无输入，无返回值。"""
        board = self.data["board"]
        for o in board["items"]:
            o.update(status="Available", acceptedUtc=None, canDeliver=False)
            o["items"][0].update(owned=5, quantity=15)
        self.farm.read = Mock(return_value=board)
        self.farm.inventory = Mock(return_value=([], {}))
        accepted = []

        def accept(action, **fields):
            """输入 action 为指令名、fields 为订单参数，无单位。输出模拟接单结果。"""
            self.assertEqual(action, "AcceptOrder")
            o = next(i for i in board["items"] if i["id"] == fields["itemId"])
            o.update(status="Accepted", acceptedUtc="2026-12-12T07:46:00Z")
            accepted.append(o["id"])
            return {"succeeded": True}

        self.farm.send = Mock(side_effect=accept)
        needs = self.farm.order_needs()
        self.assertEqual(accepted, ["order", "other"])
        self.assertEqual(needs[0][1], 30 - 5 - 16)
        self.farm.inventory.assert_called_once()

    def test_existing_order_no_longer_blocks_other(self):
        """保留第一张未完成订单，并自动接受及交付另一张库存足够的订单。无输入，无返回值。"""
        board = self.data["board"]
        first, second = board["items"]
        first["canDeliver"] = False
        self.farm.read = Mock(return_value=board)
        self.farm.refresh = Mock()

        def submit(action, **fields):
            """输入 action 为动作、fields 为订单参数，无单位。返回本次模拟回执。"""
            self.assertEqual(fields["itemId"], second["id"])
            if action == "AcceptOrder":
                second.update(status="Accepted", acceptedUtc="2026-12-12T07:47:00Z")
            else:
                second.update(status="Completed", completedUtc="2026-12-12T07:48:00Z")
            return {"succeeded": True}

        self.farm.send = Mock(side_effect=submit)
        self.farm.order_needs()
        self.assertEqual([c.args[0] for c in self.farm.send.call_args_list], ["AcceptOrder", "DeliverOrder"])
        self.assertIsNone(first["completedUtc"])

    def test_no_duplicate_when_stale_board(self):
        """收到旧订单板或明确拒绝时不反复提交相同动作，也不阻断其他订单。无输入，无返回值。"""
        board = self.data["board"]
        self.farm.read = Mock(return_value=board)
        self.farm.send = Mock(side_effect=[dict(succeeded=False), dict(succeeded=True)])
        self.farm.order_needs()
        self.assertEqual([c.kwargs["itemId"] for c in self.farm.send.call_args_list], ["order", "other"])

    def test_plant_then_buy_and_feed(self):
        """优先播种已有批次，补买缺口后播种，看门狗守护有效时不重复喂。无输入，无返回值。"""
        s = self.farm.snapshot
        s["plots"] = [dict(s["plots"][4], slot=i) for i in (1, 2, 3)]
        crop = s["rules"]["crops"][0]
        self.farm.inventory = Mock(return_value=([dict(self.data["seeds"][0], quantity=1)], {}))
        self.farm.send = Mock(return_value=dict(succeeded=True, seedBatchId="bought"))
        self.farm.plant([(crop, 15)])
        self.farm.auto_feed()
        calls = self.farm.send.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["Plant", "BuySeeds", "Plant"])
        self.assertEqual(calls[1].kwargs["quantity"], 1)
        self.assertEqual(calls[2].kwargs["itemId"], "bought")
        self.assertEqual(calls[2].kwargs["slots"], [2])
        s["dogFedUntilUtc"] = None
        self.farm.auto_feed()
        self.assertEqual(calls[-1].args[0], "FeedDog")

    def test_worker_early_logon_migrates_once_without_http(self):
        settings = {"active": "a", "accounts": {"a": {"nextRun": 123}}}
        with (
            patch("core.farm.load_farm_settings", return_value=settings),
            patch("core.farm.epoch_now", return_value=100),
            patch("core.farm.farm_lock", return_value=nullcontext()),
            patch("core.farm.save_farm_settings"),
            patch("core.farm.WindowsScheduler") as scheduler,
            patch("core.farm.HolaApi") as api,
        ):
            run_farm_worker()
            run_farm_worker()
            settings["active"] = None
            run_farm_worker()
            scheduler.return_value.register_farm.assert_called_once_with(123)
            api.assert_not_called()

    def test_sell_preserves_bistro_needs_on_top_of_order_reserves(self):
        farm = self.farm
        farm.config = dict(FARM_DEFAULTS, mode="crop", crop="carrot")
        farm.state["sales"] = {"2:carrot": dict(crop="carrot", price=2, quantity=10, keep=4)}
        groups = {"2:carrot": dict(quantity=12, reservedQuantity=5)}
        with patch.object(farm, "inventory", return_value=(None, groups)), \
                patch.object(farm, "send", return_value={"succeeded": True}) as send, \
                patch("core.bistro_store.protected", return_value={"*": 1}) as protected:
            farm.sell()
            send.assert_not_called()
            protected.return_value = {"carrot": 2}
            farm.sell()
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.kwargs["quantity"], 5)

    def test_harvest_sell_and_replant(self):
        """整轮指定作物模式只卖本轮收获，并保留订单预留和旧库存，再用原有种子播种。无输入，无返回值。"""
        farm = self.farm
        farm.config = dict(FARM_DEFAULTS, mode="crop", crop="carrot")
        s = self.data["snapshot"]
        s["plots"] = s["plots"][:1]
        owned = dict(self.data["produce"][0], quantity=12, reservedQuantity=11)
        batch = self.data["seeds"][0]
        posts = []

        def request(method, endpoint, query=None, body=None):
            """输入 method 为方法、endpoint 为路径、query 为查询、body 为指令文本。返回状态码和收成回执，数量单位个。"""
            if method == "GET":
                if endpoint.endswith("inventory"):
                    return 200, dict(
                        page=1,
                        seeds=[batch],
                        seedTotal=1,
                        produceGroupTotal=1,
                        produceGroups=[deepcopy(owned)],
                    )
                return 200, s
            fields = json.loads(body)
            posts.append(fields)
            if fields["action"] == "Harvest":
                s["plots"][0].update(crop=None, seasonId=None, matureUtc=None)
                owned.update(quantity=20, reservedQuantity=14)
                return 200, dict(succeeded=True, quantity=8)
            if fields["action"] == "Sell":
                owned["quantity"] -= fields["quantity"]
            return 200, dict(succeeded=True)

        self.api.request.side_effect = request
        farm.run()
        self.assertEqual([post["action"] for post in posts], ["Harvest", "Sell", "Plant"])
        self.assertTrue(posts[1]["preserveOrderProduce"])
        self.assertEqual(posts[1]["expectedSale"], dict(amount=12, quantity=6))
        self.assertEqual(owned["quantity"], 14)
        self.assertEqual(posts[2]["itemId"], batch["id"])
        self.assertEqual(farm.state["sales"]["2:carrot"]["quantity"], 2)

    def test_order_spare_cycle_tracks_seasons_and_reserves_stock(self):
        """同品种订单、旧季和空地分别记账。两轮巡查后仅出售空地当季的非预留收成。"""
        farm, s, board = self.farm, self.farm.snapshot, self.data["board"]
        farm.config = dict(FARM_DEFAULTS, mode="orders", spareCrop="carrot")
        s["plots"] = [dict(s["plots"][4], slot=i) for i in range(1, 7)]
        s["rules"]["orders"] = dict(ordinaryPerDay=3, ordinary=dict(cropKinds=1, maxYieldPercent=100))
        crop = s["rules"]["crops"][0]
        batch = dict(self.data["seeds"][0], quantity=2)
        owned = dict(self.data["produce"][0], quantity=10, reservedQuantity=10)
        board["items"] = board["items"][:1]
        order = board["items"][0]
        order.update(canDeliver=False)
        order["items"][0].update(quantity=18, owned=10)
        posts = []

        def request(method, endpoint, query=None, body=None):
            if method == "GET":
                if endpoint.endswith("inventory"):
                    return 200, dict(page=1, seeds=[batch.copy()], seedTotal=1, produceGroupTotal=1,
                                     produceGroups=[owned.copy()])
                return 200, deepcopy(board if endpoint.endswith("orders") else s)
            fields = json.loads(body)
            posts.append(fields)
            action = fields["action"]
            reply = {"succeeded": True}
            if action == "Plant":
                for slot in fields["slots"]:
                    p = s["plots"][slot - 1]
                    self.assertIsNone(p["crop"])
                    second = s["serverUtc"] >= "2026-12-12T08:00:00Z"
                    p.update(crop=crop, seasonId=f"next-{slot}" if second else f"new-{slot}", waterCount=0,
                             matureUtc="2026-12-12T08:40:00Z" if second else "2026-12-12T08:00:00Z")
                    batch["quantity"] -= 1
                    self.assertGreaterEqual(batch["quantity"], 0)
            elif action == "BuySeeds":
                batch["quantity"] += fields["quantity"]
                reply.update(seedBatchId="batch")
            elif action == "Water":
                for slot in fields["slots"]:
                    s["plots"][slot - 1]["waterCount"] += 1
            elif action == "Harvest":
                for slot in fields["slots"]:
                    s["plots"][slot - 1].update(crop=None, seasonId=None, matureUtc=None)
                reply["quantity"] = 8 * len(fields["slots"])
                owned["quantity"] += reply["quantity"]
                order["items"][0].update(owned=owned["quantity"])
            elif action == "Sell":
                self.assertTrue(fields["preserveOrderProduce"])
                self.assertFalse(fields["saleGroup"]["stolen"])
                owned["quantity"] -= fields["quantity"]
                reply.update(saleAmount=fields["quantity"] * 2)
            else:
                self.fail(action)
            return 200, reply

        self.api.request.side_effect = request
        farm.run()
        self.assertEqual([p["slots"] for p in posts if p["action"] == "Plant"], [[1], [2], [3, 4]])
        self.assertEqual(farm.state["sparePlots"], {"2": "new-2", "3": "new-3", "4": "new-4"})
        self.assertEqual([p["slots"] for p in posts if p["action"] == "Water"], [[1, 2, 3, 4]])
        self.assertTrue(all(not p["crop"] for p in s["plots"][4:]))
        self.assertIn("订单在种 1 块", farm.state["status"])
        s["serverUtc"] = "2026-12-12T08:05:00Z"
        s["plots"][2]["seasonId"] = "manually-replanted"
        owned.update(reservedQuantity=29)
        order["items"][0].update(quantity=29)
        posts.clear()
        farm = Farm(self.api, {"active": None, "accounts": {
            farm.account: dict(deepcopy(farm.state), config=farm.config)
        }})
        farm.save = Mock()
        farm.run()
        self.assertEqual([p["slots"] for p in posts if p["action"] == "Harvest"], [[1, 3], [2, 4]])
        self.assertEqual([p["quantity"] for p in posts if p["action"] == "Sell"], [13])
        self.assertEqual(owned["quantity"], 29)
        self.assertEqual(farm.state["sales"]["spare:2:carrot"]["quantity"], 3)
        self.assertEqual(posts[-1]["slots"], [1, 2, 3])
        self.assertEqual(posts[-1]["action"], "Water")
        self.assertTrue(all(not p["crop"] for p in s["plots"][3:]))
        self.assertIn("出售收入 26 果果", farm.state["status"])

    def test_three_order_estimate_and_insufficient_land(self):
        farm, board = self.farm, self.data["board"]
        farm.config.update(mode="orders", spareCrop="carrot")
        s = farm.snapshot
        s["rules"]["orders"] = dict(ordinaryPerDay="2", featuredPerDay=1,
                                    ordinary=dict(cropKinds=2, maxYieldPercent=90),
                                    featured=dict(cropKinds="3", maxYieldPercent=150))
        self.assertEqual(order_reserve(s, board), 10)
        s["plots"] = [dict(s["plots"][4], slot=i) for i in range(1, 11)]
        farm.read = Mock(return_value=dict(board, items=[]))
        farm.refresh = Mock()
        farm.inventory = Mock(return_value=([], {}))
        farm.send = Mock(return_value=dict(succeeded=True, seedBatchId="new"))
        farm.own_crops()
        farm.send.assert_not_called()
        s["plots"].extend(dict(s["plots"][0], slot=i) for i in (11, 12))
        farm.own_crops()
        self.assertEqual(farm.send.call_args_list[0].kwargs["quantity"], 2)
        self.assertEqual(farm.send.call_args_list[1].kwargs["slots"], [1, 2])

    def test_water_eligible_only_once_and_guard_retry(self):
        farm = self.farm
        farm.config.update(mode="crop", crop="carrot")
        s = farm.snapshot
        s["plots"][1]["waterCount"] = 3
        s["plots"][2]["unlocked"] = False
        farm.refresh = Mock()
        self.api.request.return_value = 200, dict(succeeded=True)
        farm.auto_water()
        self.assertEqual(json.loads(self.api.request.call_args.kwargs["body"])["slots"], [4])
        self.assertEqual(farm.totals["浇水"], 1)
        farm.totals.clear()
        self.api.request.reset_mock()
        farm.auto_water()
        self.api.request.assert_not_called()
        s["plots"][3]["waterCount"] = 1
        self.api.request.side_effect = CheckinError("连接中断")
        with self.assertRaises(CheckinError):
            farm.auto_water()
        s["plots"][3]["seasonId"] = "next"
        self.assertTrue(farm.reconcile(automatic=True))
        self.assertNotIn("pending", farm.state)
        self.assertEqual(self.api.request.call_count, 1)

    def test_water_rejection_does_not_stop_feeding(self):
        farm = self.farm
        farm.config.update(feed=True)
        farm.snapshot["plots"] = farm.snapshot["plots"][1:]
        self.api.request.return_value = 200, dict(succeeded=False, message="浇水次数已满")
        farm.auto_feed = Mock()
        farm.run()
        self.assertIn("浇水次数已满", farm.state["status"])
        farm.auto_feed.assert_called_once()
        self.assertNotIn("watered", farm.state)

    def test_order_spare_off_and_blocked(self):
        """旧版配置不补种，订单缺种时保留土地，订单板异常时不卖不种空地。"""
        farm = self.farm
        farm.config = dict(mode="orders", crop="", feed=False, steal=False)
        farm.harvest = Mock()
        farm.refresh = Mock()
        farm.send = Mock()
        farm.inventory = Mock(return_value=([], {}))
        board = self.data["board"]
        board["items"] = []
        farm.read = Mock(return_value=board)
        farm.own_crops()
        farm.send.assert_not_called()
        farm.config["spareCrop"] = "tomato"
        board["enabled"] = False
        farm.own_crops()
        farm.send.assert_not_called()
        board["enabled"] = True
        crop = dict(farm.snapshot["rules"]["crops"][0], orderOnly=True)
        farm.order_needs = Mock(return_value=[(crop, 32)])
        farm.orders_ready = True
        farm.own_crops()
        farm.send.assert_not_called()

    def test_spare_no_orders_and_no_money(self):
        farm = self.farm
        farm.config.update(mode="orders", spareCrop="carrot")
        farm.snapshot["plots"] = [dict(farm.snapshot["plots"][4], slot=i) for i in range(5, 9)]
        farm.snapshot["balance"] = 0
        farm.read = Mock(return_value=dict(self.data["board"], items=[]))
        farm.refresh = Mock()
        farm.inventory = Mock(return_value=([], {}))
        farm.send = Mock(return_value={"succeeded": True})
        farm.own_crops()
        farm.send.assert_not_called()
        self.assertIn("余额不足", farm.messages[-1])
        farm.inventory.return_value = (self.data["seeds"], {})
        farm.own_crops()
        self.assertEqual(farm.send.call_args.args, ("Plant",))
        self.assertEqual(farm.send.call_args.kwargs["slots"], [5])

    def test_spare_config_validation_and_change(self):
        farm = self.farm
        old = dict(FARM_DEFAULTS, mode="orders", spareCrop="carrot")
        farm.state.update(config=old, sparePlots={"1": "old"}, sales={"spare:2:carrot": {}, "2:carrot": {}})
        with (
            patch("core.farm.farm_lock", return_value=nullcontext()),
            patch("core.farm.origin_setting", return_value=self.api.origin),
            patch("core.farm.load_farm_settings", return_value=farm.settings),
            patch("core.farm.save_farm_settings"),
            patch("core.farm.WindowsScheduler") as scheduler,
            patch("core.farm.HolaApi", return_value=self.api),
        ):
            locked = dict(old, spareCrop="corn")
            farm.snapshot["rules"]["crops"][2]["requiredLevel"] = 99
            with self.assertRaisesRegex(CheckinError, "已解锁"):
                operate_farm("farm-settings", account=farm.account, config=locked)
            scheduler.return_value.register_farm.assert_not_called()
            operate_farm("farm-resume", account=farm.account)
            self.assertEqual(farm.state["sparePlots"], {"1": "old"})
            new = dict(old, spareCrop="tomato")
            view = operate_farm("farm-settings", account=farm.account, config=new)
            self.assertEqual(view["config"]["spareCrop"], "tomato")
            self.assertNotIn("sparePlots", farm.state)
            self.assertEqual(farm.state["sales"], {"2:carrot": {}})

    def test_spare_pending_change_and_long_status(self):
        farm = self.farm
        farm.config.update(mode="orders", spareCrop="carrot")
        self.api.request.side_effect = CheckinError("超时")
        with self.assertRaisesRegex(CheckinError, "待核对"):
            farm.send("Plant", feature="own", guard={"spareCrop": "carrot"}, slots=[5], itemId="batch")
        farm.config["spareCrop"] = ""
        self.api.reset_mock()
        self.assertFalse(farm.reconcile(automatic=True))
        self.api.request.assert_not_called()
        farm.messages.append("订单和农场长回执" * 100 + "末尾")
        farm.record_status()
        self.assertTrue(farm.state["status"].endswith("末尾"))

    def test_resume_and_check_now(self):
        """恢复时重建任务并刷新旧巡查缓存，立即检查必须访问尚未到旧检查时刻的邻居。无输入，无返回值。"""
        farm = self.farm
        farm.state.update(config=dict(FARM_DEFAULTS, steal=True), scanAt=1e11, neighbors={"neighbor": 1e11})
        s = self.data["snapshot"]
        with (
            patch("core.farm.farm_lock", return_value=nullcontext()),
            patch("core.farm.origin_setting", return_value=self.api.origin),
            patch("core.farm.load_farm_settings", return_value=farm.settings),
            patch("core.farm.save_farm_settings"),
            patch("core.farm.WindowsScheduler") as scheduler,
            patch("core.farm.HolaApi", return_value=self.api),
        ):
            view = operate_farm("farm-resume", account=farm.account)
            self.assertTrue(view["active"])
            scheduler.return_value.register_farm.assert_called_once()
            self.assertEqual(farm.state["scanAt"], 0)
            farm.state.update(scanAt=1e11, neighbors={"neighbor": 1e11})
            after = deepcopy(s)
            after["plots"][0].update(crop=None, seasonId=None, matureUtc=None)
            self.api.request.side_effect = [
                (200, s),
                (200, dict(succeeded=True, quantity=8)),
                (200, after),
                (200, dict(succeeded=True)),
                (200, after),
                (200, dict(items=[], total=0, page=1)),
                (200, self.data["neighbor"]),
                (200, dict(succeeded=True, quantity=1)),
                (200, self.data["neighbor"]),
            ]
            view = operate_farm("farm-once", account=farm.account)
            self.assertIn("收获 8 个", view["status"])
            self.assertIn("采摘 1 块", view["status"])
            self.assertIn("浇水 3 块", view["status"])
            self.assertGreater(view["nextRun"], view["lastRun"])

    def test_wrong_account_worker(self):
        """站点一致但用户已换号，后台任务只能读取快照，不能提交。无输入，无返回值。"""
        settings = {
            "active": "old",
            "accounts": {"old": {"origin": self.api.origin, "config": dict(FARM_DEFAULTS, steal=True)}},
        }
        self.api.request.reset_mock()
        with (
            patch("core.farm.farm_lock", return_value=nullcontext()),
            patch("core.farm.origin_setting", return_value=self.api.origin),
            patch("core.farm.load_farm_settings", return_value=settings),
            patch("core.farm.save_farm_settings"),
            patch("core.farm.HolaApi", return_value=self.api),
            patch("core.farm.WindowsScheduler"),
        ):
            operate_farm("_farm-run")
        self.assertIn("账号已切换", settings["accounts"]["old"]["status"])
        self.assertEqual(self.api.request.call_count, 1)
        self.assertEqual(self.api.request.call_args.args[0], "GET")

    def test_rate_limit_stops_actions(self):
        """服务器限流应停止其他动作并推迟复查，无输入，无返回值。"""
        self.farm.config = dict(FARM_DEFAULTS, mode="orders", feed=True, steal=True)
        self.api.request.return_value = 429, {"error": "稍后再试"}
        self.api.reason.return_value = "稍后再试"
        self.api.request.reset_mock()
        self.farm.run()
        self.api.request.assert_called_once()
        self.assertGreaterEqual(self.farm.state["nextRun"] - self.farm.state["lastRun"], 300)
        self.assertTrue(self.farm.state["pending"])

    def test_eligible_second_plot_after_first(self):
        """同一农场有多块可摘时，每次提交一块并重新读取，尝试额度耗尽后停止。无输入，无返回值。"""
        posts = self.visits()
        n = self.data["neighbor"]
        n["plots"][1] = dict(n["plots"][0], slot=2, seasonId="second")
        n["plots"][2] = dict(n["plots"][0], slot=3, seasonId="third")
        self.farm.snapshot["dailyTheftAttempts"] = 8
        self.farm.run()
        self.assertEqual([p["itemId"] for p in posts], ["season-z", "second"])
        self.assertEqual([p["slots"] for p in posts], [[8], [2]])
