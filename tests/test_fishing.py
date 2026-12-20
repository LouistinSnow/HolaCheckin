"""渔场离线模拟。使用虚拟时钟、内存偏好和模拟回执，不会创建系统任务或访问真实站点。"""

from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest import TestCase
from unittest.mock import patch

from core import angling as a, fishing as f, fishing_plans as plans
from core.settings import CheckinError, identity_key
from core.operations import operate
from core.scheduler import WindowsScheduler
from core.settings import FARM_TASK, FISHING_TASK


def home():
    def fish(code, name, temperament, color, rarity, shape):
        return dict(code=code, name=name, region="lake", enabled=True, weight=10,
                    lengthMm=320, weightGrams=750, basePrice=120,
                    temperament=temperament, color=color, rarity=rarity, shape=shape)

    species = [
        fish("rainbow", "虹鳟", "活跃", "#438aab", "稀有", 1),
        fish("gold", "金鳞鲤", "温和", "#e79c39", "珍稀", 0),
        fish("bass", "大口黑鲈", "活跃", "#6f965c", "普通", 2),
        fish("sun", "太阳鱼", "温和", "#e97956", "普通", 0),
        fish("silver", "银鲫", "温和", "#91a2b4", "普通", 1),
    ]
    spots = [dict(code="bridge", name="木桥浅滩", specialFish=[]),
             dict(code="reef", name="白鹭礁", specialFish=["rainbow"])]
    region = dict(code="lake", name="松月湖", enabled=True, requiredLevel=2, spots=spots)
    baits = [
        dict(code="corn", name="甜玉米", price=0, preference="温和", description="适合性情温和的鱼。"),
        dict(code="shrimp", name="鲜虾饵", price="3", preference="活跃", description="适合活跃的鱼。"),
        dict(code="worm", name="红虫饵", price=5, preference="活跃", description="适合活跃的鱼。"),
    ]
    return dict(version="3", serverUtc="2026-12-13T04:00:00Z", level=8, experience=1260, nextExperience=1800,
                rodLevel=3, patience=8, nextPatienceUtc="2026-12-13T04:15:00Z", balance=16255, session=None,
                giftStock={"shrimp": 6}, specialBait=None,
                rules=dict(enabled=True, patienceCapacity=12, baits=baits, fish=species,
                           rods=[dict(name="青竹竿", level=3)]),
                regions=[dict(region=region, open=True, nextChangeUtc=None)])


def caught(species, i=0):
    return dict(id=f"catch{i}", fish=species, lengthMm=426-i*38, weightGrams=1320-i*185,
                price=168-i*26, locked=i in (1, 4), sold=False, caughtUtc="2026-12-13T03:15:00Z")


def config(**params):
    return dict(dict(version="3", target="rainbow", spot="reef", limit=10, budget=0, sell=False), **params)


def schedule(**changes):
    return dict(dict(start=720, end=780, enabled=True, target="gold", region="lake", spot="bridge"), **changes)


def example(section="inventory", active=False):
    h = home()
    items = [caught(fish, i) for i, fish in enumerate(h["rules"]["fish"])]
    if section == "collection":
        items = [dict(fish=c["fish"], count=0 if i == 2 else i + 1, maxLengthMm=c["lengthMm"],
                      maxWeightGrams=c["weightGrams"], firstCaughtUtc=None if i == 2 else c["caughtUtc"])
                 for i, c in enumerate(items)]
    if section == "history":
        items = [dict(id=str(i), practice=False, message="已钓获", status="Caught", region="lake",
                      spot="reef", createdUtc=item["caughtUtc"], catch=item) for i, item in enumerate(items)]
        items[2].update(catch=None, practice=True, message="鱼脱钩了")
    return dict(account="mock", active=active, other=False, config=config() if active else None,
                pending="", updated=0, status="等待耐心恢复。" if active else "", nextRun=0,
                snapshot=h, totals=dict(day="2026-12-13", casts=6, caught=5, sold=0, cost=0),
                section=section, page=dict(page=1, items=items, total=len(items), sellableCount=3,
                                           totalCaught=12, discovered=4,
                                           sellableValue=374))


class MockSite:
    origin, token = "https://hola.invalid", "dummy-token"

    def __init__(self):
        self.home = home()
        self.inventory = example()["page"]
        self.commands, self.calls = [], []
        self.now = a.timestamp(self.home["serverUtc"])
        self.receipts = {}
        self.lost = None
        self.locked = False
        self.aim = 50
        self.fight = dict(maxTicks=24, control=24, difficulty=1, initialProgress=600, seed=2312, pattern=0)
        self.end_tick = None
        self.throw_latency = 0
        self.fight_lag = 0

    def sleep(self, seconds):
        self.now += seconds

    def utc(self):
        return datetime.fromtimestamp(self.now, timezone.utc).isoformat()

    def reason(self, status, data):
        return f"HTTP {status}"

    def request(self, method, path, query=None, body=None):
        self.calls.append((method, path, query, body))
        if method == "GET":
            if path == f.ROOT:
                if (self.home.get("session") or {}).get("thrownUtc") and self.fight_lag:
                    self.sleep(self.fight_lag)
                self.home["serverUtc"] = self.utc()
                return 200, deepcopy(self.home)
            if path == f.ROOT + "inventory":
                return 200, deepcopy(self.inventory)
            if path == f.ROOT + "collection":
                return 200, example("collection")["page"]
            raise AssertionError(path)
        assert path == f.ROOT + "commands"
        cmd = json.loads(body)
        self.commands.append(cmd)
        if body in self.receipts:
            return 200, dict(self.receipts[body], alreadyProcessed=True)
        action = cmd["action"]
        session = self.home["session"]
        data = dict(succeeded=True, message="完成", alreadyProcessed=False)
        if action == "Begin":
            assert not session
            self.home["session"] = dict(cmd, id="owned", aimTarget=self.aim, thrownUtc=None, fight=None)
            data["session"] = deepcopy(self.home["session"])
        elif action == "Throw":
            assert cmd["id"] == session["id"]
            session.update(thrownUtc=self.utc(), biteAfterMs=1500, biteWindowMs=600, fight=self.fight)
            self.sleep(self.throw_latency)
            data["session"] = deepcopy(session)
            if self.fight_lag:
                data["session"]["fight"] = None
        elif action == "Finish":
            assert session["id"] == cmd["id"]
            assert self.now + .001 >= a.timestamp(session["thrownUtc"]) + cmd["hookAtMs"]/1000 + cmd["durationTicks"]/10
            ticks = cmd["durationTicks"]
            changes = [e["tick"] for e in cmd["inputs"]]
            assert 0 <= ticks <= int(session["fight"]["maxTicks"])
            assert sorted(set(changes)) == changes and all(0 <= t < ticks for t in changes)
            assert len(changes) <= 400
            missed = not session["biteAfterMs"] <= cmd["hookAtMs"] < session["biteAfterMs"] + session["biteWindowMs"]
            if not missed and self.end_tick is not None:
                if ticks > self.end_tick:
                    return 400, dict(message="收线记录超过本次结束时间。")
                if ticks < self.end_tick:
                    return 200, dict(succeeded=False, message="这条鱼还没收上来，请继续收放鱼线。")
            self.home["session"] = None
            if missed:
                data.update(session=dict(session, status="missed"), message="鱼已经游走，下次留意浮漂下沉。")
            elif session["practice"]:
                data.update(session=dict(session, status="caught"), message="练习钓获成功。")
            else:
                data["catch"] = dict(caught(self.home["rules"]["fish"][0]), locked=self.locked)
        elif action == "Cancel":
            assert cmd["id"] == session["id"]
            self.home["session"] = None
        elif action == "Sell":
            assert cmd["id"] in ("catch0", "catch2", "catch3")
            assert cmd["expectedSale"] == {"quantity": 1, "amount": 168 - 26 * int(cmd["id"][-1])}
        elif action == "UpgradeRod":
            offer = f.rod_offer(self.home)
            assert cmd["expectedLevel"] == offer["level"] and cmd["version"] == offer["version"]
            self.home["rodLevel"] = offer["target"]
            self.home["balance"] -= offer["price"]
        elif action == "Lock":
            assert isinstance(cmd["locked"], bool)
            item = next(c for c in self.inventory["items"] if c["id"] == cmd["id"])
            item["locked"] = cmd["locked"]
            available = [c for c in self.inventory["items"] if not c["locked"] and not c["sold"]]
            self.inventory.update(sellableCount=len(available), sellableValue=sum(c["price"] for c in available))
        else:
            raise AssertionError(action)
        self.receipts[body] = data
        if action == self.lost:
            self.lost = None
            raise CheckinError("connection lost")
        return 200, data


class FishingTests(TestCase):
    def setUp(self):
        self.site, self.prefs = MockSite(), {}
        self.account = identity_key(self.site.origin, self.site.token)
        for name, replacement in (
            ("get_option", lambda k, default="": self.prefs.get(k, default)),
            ("set_option", self.prefs.__setitem__),
            ("origin_setting", lambda: self.site.origin),
            ("token_for", lambda origin: self.site.token),
            ("HolaApi", lambda *args, **kwargs: self.site),
            ("task_lock", lambda *args: nullcontext()),
        ):
            self.enterContext(patch.object(f, name, replacement))
        self.scheduler = self.enterContext(patch.object(f, "WindowsScheduler")).return_value
        for module in (a, f):
            self.enterContext(patch.object(module, "monotonic", lambda: self.site.now))
        self.enterContext(patch.object(a, "sleep", self.site.sleep))
        self.enterContext(patch.object(f, "time", lambda: self.site.now))

    def start(self, **changes):
        return operate("fishing-start", account=self.account, config=config(**changes))

    def run_job(self):
        operate("_fishing-run")
        return f.fishing_status(self.account)

    @property
    def actions(self):
        return [call["action"] for call in self.site.commands]

    def quote_upgrade(self):
        self.site.home["rules"]["rods"] = [
            dict(level="4", name="碧海竿", price="800", requiredLevel="8", control=29),
            dict(level=3, name="青竹竿", price=0, requiredLevel=1, control="12"),
        ]
        return f.rod_offer(self.site.home)

    def test_upgrade_one_tier_and_maximum(self):
        offer = self.quote_upgrade()
        self.assertEqual((offer["newControl"], offer["price"]), (29, 800))
        operate("fishing-upgrade", account=self.account, config=offer)
        self.assertEqual(self.actions, ["UpgradeRod"])
        self.assertEqual(self.site.home["balance"], 15455)
        self.assertIsNone(f.rod_offer(self.site.home))
        self.assertNotIn("offer", self.site.commands[0])
        with self.assertRaisesRegex(CheckinError, "满级"):
            operate("fishing-upgrade", account=self.account, config=offer)

    def test_upgrade_rejects_stale_quote_and_unavailable_home(self):
        for change in (dict(balance=150), dict(level=7), dict(balance=18000), dict(session={"id":"x"}),
                       dict(rodLevel=4), dict(version=4)):
            self.site.home = home()
            offer = self.quote_upgrade()
            self.site.home.update(change)
            with self.assertRaises(CheckinError):
                operate("fishing-upgrade", account=self.account, config=offer)
        self.site.home = home()
        offer = self.quote_upgrade()
        self.site.home["rules"]["rods"][0]["price"] = 801
        with self.assertRaises(CheckinError):
            operate("fishing-upgrade", account=self.account, config=offer)
        self.prefs[f.ACTIVE] = self.account
        with self.assertRaisesRegex(CheckinError, "暂停"):
            operate("fishing-upgrade", account=self.account, config=f.rod_offer(self.site.home))
        self.assertFalse(self.actions)

    def test_upgrade_lost_receipt_never_buys_another_tier(self):
        offer = self.quote_upgrade()
        self.site.home["rules"]["rods"].append(dict(level=5, name="月光竿", price=1000, requiredLevel=8, control=33))
        self.site.lost = "UpgradeRod"
        with self.assertRaisesRegex(CheckinError, "lost"):
            operate("fishing-upgrade", account=self.account, config=offer)
        self.assertEqual(f.fishing_status(self.account)["pending"], "UpgradeRod")
        with self.assertRaisesRegex(CheckinError, "核对"):
            operate("fishing-upgrade", account=self.account, config=offer)
        operate("fishing-reconcile", account=self.account)
        self.assertEqual(self.actions, ["UpgradeRod"])
        self.assertFalse(f.fishing_status(self.account)["pending"])

    def test_matches_temperament_before_cost_then_gifts_and_special_spot(self):
        h = self.site.home
        h["giftStock"] = {}
        match = a.recommend(h, "rainbow")
        self.assertEqual((match["bait"]["code"], match["cost"], match["spot"]["code"]), ("shrimp", 3, "reef"))
        self.assertTrue(match["match"])
        self.assertEqual(a.recommend(h, "gold")["bait"]["code"], "corn")
        with self.assertRaises(CheckinError):
            a.recommend(h, "rainbow", "bridge")
        h["giftStock"] = {"worm": 2}
        self.assertEqual(a.recommend(h, "rainbow")["bait"]["code"], "worm")
        h["specialBait"] = dict(h["rules"]["baits"][1], code="star", price=0)
        h["giftStock"] = {}
        self.assertEqual(a.recommend(h, "rainbow")["bait"]["code"], "shrimp")
        h["giftStock"]["star"] = 1
        self.assertEqual(a.recommend(h, "rainbow")["bait"]["code"], "star")
        h["rules"]["fish"][0]["temperament"] = "other"
        self.assertFalse(a.recommend(h, "rainbow")["match"])

    def test_read_only_and_registration(self):
        status = operate("fishing-status")
        self.assertEqual(status["snapshot"]["balance"], 16255)
        self.assertFalse(status["active"])
        self.assertFalse(self.prefs)
        self.assertEqual(operate("fishing-view", page=2)["page"]["total"], 5)
        self.assertEqual(self.site.calls[-1][1:3], ("/api/fishing/inventory", dict(page=2, filter="all")))
        self.start()
        self.scheduler.register_fishing.assert_called_once()
        self.assertEqual(self.actions, [])
        self.assertNotIn(self.site.token, str(self.prefs))

    def test_full_cast_real_elapsed_time_and_no_sale_by_default(self):
        self.start()
        state = self.run_job()
        self.assertEqual(self.actions, ["Begin", "Throw", "Finish"])
        self.assertEqual(state["totals"], dict(day="2026-12-13", casts=1, caught=1, cost=0, sold=0))
        begin, throw, finish = self.site.commands
        self.assertFalse(begin["practice"])
        self.assertEqual((begin["region"], begin["spot"], begin["bait"]), ("lake", "reef", "shrimp"))
        self.assertEqual(throw["chargeTicks"], 10)
        self.assertTrue(1500 <= finish["hookAtMs"] < 2100)
        self.assertEqual(finish["durationTicks"], 24)
        changes = finish["inputs"]
        self.assertEqual(changes[0], {"tick": 0, "held": True})
        self.assertTrue(all(old["held"] != new["held"] for old, new in zip(changes, changes[1:])))
        durations = [b["tick"]-a["tick"] for a, b in zip(changes, changes[1:]) if a["held"]]
        self.assertGreater(len(set(durations)), 1)
        self.assertLessEqual(max(durations), 4)
        self.assertEqual(len({c["operationId"] for c in self.site.commands}), 3)
        self.assertNotIn(self.site.token, str(self.prefs))
        self.run_job()
        self.assertEqual(len(self.actions), 3)

    def test_no_bite_window_and_long_fight(self):
        session = dict(biteAfterMs="500", biteWindowMs="600", fight=dict(maxTicks=5000))
        missed = a.hook(session, self.site.now-2)
        self.assertEqual(missed, dict(hookAtMs=-1, durationTicks=0, inputs=[]))
        row = a.reel(a.hook(session, self.site.now), session["fight"]["maxTicks"])
        self.assertLessEqual(len(row["inputs"]), 400)
        self.assertLess(row["inputs"][-1]["tick"], row["durationTicks"])
        self.assertFalse(row["inputs"][-1]["held"])

    def test_practice_handles_realistic_timing_and_reports_progress(self):
        self.site.aim = 60
        self.site.fight.update(maxTicks="300", initialProgress="1000")
        self.site.end_tick = 82
        updates = []
        result = operate("fishing-practice", account=self.account, config=config(bait="corn"),
                         on_update=updates.append)
        begin, throw, finish = self.site.commands
        self.assertEqual((begin["bait"], throw["chargeTicks"], finish["durationTicks"]), ("corn", 12, 82))
        self.assertEqual(self.actions, ["Begin", "Throw", "Finish"])
        self.assertTrue(any("等待咬钩" in s for s in updates))
        self.assertTrue(any("已咬钩" in s for s in updates))
        self.assertIn("钓获成功", result["status"])
        self.assertEqual(result["totals"], {})
        self.site.fight["initialProgress"] = 600
        self.site.end_tick = 87
        self.start()
        self.run_job()
        self.assertEqual(self.actions.count("Finish"), 2)
        self.assertEqual(self.site.commands[-1]["durationTicks"], 87)

    def test_early_end_keeps_real_hook_and_prefix_charges_and_sells_only_once(self):
        self.site.fight["maxTicks"] = 300
        self.site.end_tick = 79
        self.start(sell=True, protected=[], bait="worm", budget=5)
        status = self.run_job()
        self.assertFalse(status["pending"])
        self.assertEqual(status["totals"], dict(day="2026-12-13", casts=1, cost=5, sold=1, caught=1))
        self.assertEqual(self.actions.count("Throw"), 1)
        self.assertEqual(self.actions.count("Sell"), 1)
        self.assertEqual(self.site.commands[0]["bait"], "worm")
        finishes = [c for c in self.site.commands if c["action"] == "Finish"]
        self.assertEqual((finishes[0]["durationTicks"], finishes[-1]["durationTicks"]), (87, 79))
        self.assertTrue(any(c["durationTicks"] < 79 for c in finishes))
        self.assertEqual(len(set(c["operationId"] for c in finishes)), len(finishes))
        for c in finishes:
            self.assertEqual(c["hookAtMs"], finishes[0]["hookAtMs"])
            self.assertGreaterEqual(c["hookAtMs"], 1500)
            self.assertEqual(c["inputs"], [e for e in finishes[0]["inputs"] if e["tick"] < c["durationTicks"]])

    def test_longer_fight_extends_same_record_without_restarting_keys(self):
        self.site.fight["maxTicks"] = 300
        self.site.end_tick = 103
        self.start()
        self.assertEqual(self.run_job()["totals"]["caught"], 1)
        self.assertEqual(self.actions.count("Throw"), 1)
        final = self.site.commands[-1]
        self.assertEqual(final["durationTicks"], 103)
        continuous = a.reel(dict(hookAtMs=final["hookAtMs"], inputs=[], durationTicks=0), 103, self.site.fight)
        self.assertEqual(final["inputs"], continuous["inputs"])
        self.assertEqual({c["hookAtMs"] for c in self.site.commands if c["action"] == "Finish"}, {final["hookAtMs"]})

    def test_hook_before_slow_parameter_refresh_and_true_miss(self):
        self.site.fight_lag = 3
        self.start()
        self.assertEqual(self.run_job()["totals"]["caught"], 1)
        self.assertTrue(1500 <= self.site.commands[-1]["hookAtMs"] < 2100)
        self.site.sleep(61)
        self.site.throw_latency = 2.3
        status = self.run_job()
        self.assertIn("游走", status["status"])
        self.assertEqual(status["totals"]["caught"], 1)
        self.assertEqual(self.site.commands[-1]["hookAtMs"], -1)
        self.assertEqual(self.site.commands[-1]["inputs"], [])

    def test_line_zone_rules_red_to_green_and_surge(self):
        ctrl = a.LineControl(self.site.fight)
        for tension, expected in ((3, True), (39, True), (72, False), (82, False), (84, False), (98, False)):
            ctrl.tension = tension
            self.assertEqual(ctrl.should_hold(), expected)
        ctrl.tension = 96
        while ctrl.tension >= a.YELLOW_START:
            self.assertFalse(ctrl.should_hold())
            ctrl.advance(False)
        self.assertFalse(ctrl.should_hold())  # 刚回绿区仍留出缓冲空间
        for _ in range(3):
            if ctrl.should_hold():
                break
            ctrl.advance(False)
        self.assertGreaterEqual(ctrl.tension, a.GREEN_START)
        self.assertTrue(ctrl.should_hold())
        ctrl.tick, ctrl.held_ticks, ctrl.tension = 0, 2, 52
        self.assertTrue(ctrl.should_hold())
        surge = a.LineControl(dict(self.site.fight, seed=0))
        surge.held_ticks, surge.tension = 2, 52
        self.assertFalse(surge.should_hold())

    def test_different_struggles_and_gear_alter_release_timing(self):
        def run(**fields):
            readings = []
            a.reel(dict(hookAtMs=1700, inputs=[], durationTicks=0), 150,
                   dict(self.site.fight, **fields), on_progress=readings.append)
            self.assertTrue(all(not r["held"] or r["tension"] < a.YELLOW_START for r in readings))
            self.assertTrue(any(r["surge"] and not r["held"] for r in readings))
            return [r["held"] for r in readings]

        normal = run()
        self.assertNotEqual(normal, run(pattern="2"))
        self.assertNotEqual(normal, run(seed="5769"))
        self.assertLess(sum(run(difficulty="4")), sum(normal))
        self.assertLess(sum(run(control=8)), sum(normal))
        self.assertGreater(sum(run(control=55)), sum(normal))

    def test_late_wakeup_holds_real_key_then_releases_and_recovers(self):
        line = dict(hookAtMs=1700, inputs=[], durationTicks=0)
        readings = []

        def blocked(seconds):
            self.site.sleep(seconds + .85 if len(line["inputs"]) == 1 else seconds)

        with patch.object(a, "sleep", blocked):
            result = a.reel(line, 30, self.site.fight, on_progress=readings.append)
        self.assertGreaterEqual(readings[1]["tension"], a.RED_START)
        self.assertFalse(readings[1]["held"])
        self.assertEqual(result["inputs"][1], dict(tick=9, held=False))
        self.assertTrue(any(r["held"] for r in readings[2:]))
        self.assertTrue(all(not r["held"] for r in readings if r["tension"] >= a.YELLOW_START))

    def test_two_observed_difficulty_two_fights_use_different_timing(self):
        for pattern, seed, initial, end in ((1, 4139, 980, 88), (2, 5769, 1000, 89)):
            self.site.fight.update(maxTicks=300, initialProgress=initial, pattern=pattern,
                                   difficulty=2, seed=seed)
            self.site.end_tick = end
            updates = []
            operate("fishing-practice", account=self.account, config=config(), on_update=updates.append)
            readings = [entry for entry in updates if isinstance(entry, dict)]
            self.assertTrue(any(entry["held"] for entry in readings))
            self.assertTrue(any(not entry["held"] for entry in readings))
            self.assertEqual(self.site.commands[-1]["durationTicks"], end)
            self.assertNotIn("meter", self.site.commands[-1])
        self.assertEqual(self.actions.count("Throw"), 2)

    def test_break_and_slip_feedback_only_affects_matching_gear(self):
        job = f.Fishing(self.site, self.account)
        job.state["owned"] = dict(gear="24/2", caution=0)
        job.learn_result(dict(status="missed"), "错过提竿")
        self.assertNotIn("lineCaution", job.state)
        job.learn_result(dict(status="broken"), "鱼线绷断了")
        self.assertEqual(job.state["lineCaution"], {"24/2": 1})
        job.state["owned"].update(gear="24/3")
        job.learn_result(dict(message="鱼脱钩了"), "")
        self.assertEqual(job.state["lineCaution"], {"24/2": 1, "24/3": -1})

    def test_worker_snapshots_only_include_completed_steps_and_clear_after_cast(self):
        self.start()
        readings = []

        def monitor(seconds):
            status = f.fishing_status(self.account)
            if status.get("meter"):
                readings.append(status["meter"])
                line = f.load_state(self.account)["owned"]["line"]
                self.assertTrue(all(e["tick"] < line["durationTicks"] for e in line["inputs"]))
            self.site.sleep(seconds)

        with patch.object(a, "sleep", monitor):
            state = self.run_job()
        self.assertGreater(len(readings), 0)
        self.assertIsNone(state["meter"])

    def test_reconcile_unknown_finish_repeats_same_body_before_timing_correction(self):
        self.site.fight["maxTicks"] = 300
        self.site.end_tick = 82
        self.start(sell=True)
        send = self.site.request

        def connection_lost(*args, **kwargs):
            result = send(*args, **kwargs)
            if result[0] == 400:
                raise CheckinError("connection lost")
            return result

        with patch.object(self.site, "request", connection_lost):
            self.assertEqual(self.run_job()["pending"], "Finish")
        original = self.site.calls[-1][-1]
        self.site.sleep(60)
        status = operate("fishing-reconcile", account=self.account)
        finishes = [b for m, _, _, b in self.site.calls if m == "POST" and json.loads(b)["action"] == "Finish"]
        self.assertEqual(finishes[:2], [original, original])
        self.assertEqual(len({json.loads(b)["hookAtMs"] for b in finishes}), 1)
        self.assertEqual(self.actions.count("Throw"), 1)
        self.assertNotIn("Sell", self.actions)
        self.assertEqual(status["totals"]["caught"], 1)
        self.assertFalse(status["pending"])

    def test_unknown_error_does_not_trigger_automatic_adjustment(self):
        self.start()
        send = self.site.request

        def reject(*args, **kwargs):
            if kwargs.get("body") and json.loads(kwargs["body"])["action"] == "Finish":
                return 400, {"message": "其他校验失败"}
            return send(*args, **kwargs)

        with patch.object(self.site, "request", side_effect=reject) as requests:
            status = self.run_job()
            self.assertEqual(sum(1 for call in requests.call_args_list if call.kwargs.get("body")), 3)
        self.assertFalse(status["active"])
        self.assertEqual(status["pending"], "本竿")
        self.site.sleep(60)
        operate("fishing-reconcile", account=self.account)
        self.assertGreater(self.site.commands[-1]["hookAtMs"], 0)

    def test_length_correction_is_bounded_by_maximum_and_never_repeats(self):
        for estimate in (1, 25, 82, 87, 120, 300):
            for end in range(1, 301):
                owned, attempted = {}, set()
                for attempt in range(15):
                    ticks = a.next_length(owned, 300, estimate)
                    self.assertNotIn(ticks, attempted)
                    attempted.add(ticks)
                    if ticks == end:
                        break
                    owned["overrun" if ticks > end else "unfinished"] = ticks
                    owned["adjustments"] = attempt + 1
                self.assertEqual(ticks, end)
        with self.assertRaises(CheckinError):
            a.next_length(dict(unfinished=30, overrun=31), 300, 87)

    def test_manual_bait_and_gift_depletion_never_substitute(self):
        h = self.site.home
        self.assertFalse(a.recommend(h, "rainbow", bait_code="corn")["match"])
        with self.assertRaisesRegex(CheckinError, "指定鱼饵"):
            self.start(bait="unknown")
        with self.assertRaisesRegex(CheckinError, "上限"):
            self.start(bait="worm")
        self.start(bait="shrimp")
        h["giftStock"] = {"worm": 1}
        self.assertIn("预算", self.run_job()["status"])
        self.assertEqual(self.actions, [])
        self.assertEqual(f.fishing_status(self.account)["config"]["bait"], "shrimp")

    def test_special_bait_runs_out_during_charge_cancels_without_spending(self):
        h = self.site.home
        h["specialBait"] = dict(h["rules"]["baits"][1], code="star", price=0)
        h["giftStock"]["star"] = 1
        self.start(bait="star")

        def consume(seconds):
            self.site.sleep(seconds)
            h["giftStock"].pop("star", None)

        with patch.object(a, "sleep", consume):
            status = self.run_job()
        self.assertEqual(self.actions, ["Begin", "Cancel"])
        self.assertEqual(self.site.commands[0]["bait"], "star")
        self.assertIn("指定鱼饵", status["status"])
        self.assertFalse(status["active"])
        self.assertFalse(status["pending"])

    def test_charge_only_confirmed_throws_and_daily_reset(self):
        self.site.home["giftStock"] = {}
        with self.assertRaisesRegex(CheckinError, "上限"):
            self.start()
        self.start(budget=3, limit=2)
        self.assertEqual(self.run_job()["totals"]["cost"], 3)
        self.site.sleep(120)
        self.assertIn("预算", self.run_job()["status"])
        self.assertEqual(self.actions.count("Throw"), 1)
        self.site.sleep(86400)
        state = self.run_job()
        self.assertEqual(self.actions.count("Throw"), 2)
        self.assertEqual((state["totals"]["cost"], state["totals"]["casts"]), (3, 1))

    def test_idle_if_no_patience_closed_or_quota(self):
        self.start(limit=1)
        h = self.site.home
        h["patience"] = "0"
        self.assertEqual(self.run_job()["nextRun"] - self.site.now, 900)
        self.site.sleep(905)
        h["patience"] = 3
        h["regions"][0].update(open=False)
        self.assertIn("休渔", self.run_job()["status"])
        self.assertEqual(self.actions, [])
        self.site.sleep(310)
        h["regions"][0].update(open=True)
        self.run_job()
        self.site.sleep(61)
        self.assertIn("上限", self.run_job()["status"])
        self.assertEqual(self.actions.count("Throw"), 1)

    def test_launch_limits_and_other_session(self):
        for kwargs in (dict(limit=0), dict(budget=-1), dict(version=2), dict(target="unknown")):
            with self.assertRaises(CheckinError):
                self.start(**kwargs)
        self.site.home["level"] = 1
        with self.assertRaisesRegex(CheckinError, "等级"):
            self.start()
        self.site.home["level"] = 4
        self.start()
        self.site.home["session"] = {"id": "foreign"}
        self.assertFalse(self.run_job()["active"])
        self.assertEqual(self.actions, [])

    def test_practice_and_locked_fish_do_not_sell(self):
        self.site.home["patience"] = 0
        self.site.home["giftStock"] = {}
        result = operate("fishing-practice", account=self.account, config=config(sell=True))
        self.assertFalse(result["active"])
        self.assertTrue(self.site.commands[0]["practice"])
        self.assertEqual(result["totals"], {})
        self.site.home["patience"] = 1
        self.site.locked = True
        self.start(sell=True, budget=3, protected=[])
        self.run_job()
        self.assertNotIn("Sell", self.actions)

    def test_bistro_reserves_block_auto_sale_even_with_no_rarity_filters(self):
        self.start(sell=True, protected=[])
        with patch("core.bistro_store.protected", return_value={"rainbow": 1}) as protected:
            self.run_job()
            self.assertTrue(protected.called)
            self.assertNotIn("Sell", self.actions)

    def test_sale_only_current_catch_and_same_body_on_reconcile(self):
        self.start(sell=True, protected=[])
        self.site.lost = "Sell"
        state = self.run_job()
        self.assertFalse(state["active"])
        self.assertEqual(state["pending"], "Sell")
        self.assertEqual(self.site.commands[-1]["id"], "catch0")
        original = self.site.calls[-1][-1]
        self.run_job()
        state = operate("fishing-reconcile", account=self.account)
        self.assertEqual(self.site.calls[-1][-1], original)
        self.assertEqual(state["totals"]["sold"], 1)
        self.assertEqual(state["totals"]["caught"], 1)
        self.assertFalse(state["pending"])
        self.assertNotIn(self.site.token, str(self.prefs))

    def test_uncertain_finish_no_second_throw_or_sale(self):
        self.start(sell=True)
        self.site.lost = "Finish"
        self.assertEqual(self.run_job()["pending"], "Finish")
        body = self.site.calls[-1][-1]
        with self.assertRaises(CheckinError):
            self.start()
        state = operate("fishing-reconcile", account=self.account)
        self.assertEqual(self.actions, ["Begin", "Throw", "Finish", "Finish"])
        self.assertEqual(body, self.site.calls[-1][-1])
        self.assertEqual(state["totals"]["caught"], 1)

    def test_uncertain_throw_check_live_session_only(self):
        self.start(sell=True)
        self.site.lost = "Throw"
        self.assertEqual(self.run_job()["pending"], "Throw")
        state = operate("fishing-reconcile", account=self.account)
        self.assertEqual(self.actions, ["Begin", "Throw", "Finish"])
        self.assertEqual(state["totals"]["casts"], 1)

    def test_change_during_charge_cancel_without_spending(self):
        self.start()
        def consume(seconds):
            self.site.sleep(seconds)
            self.site.home["giftStock"] = {}
        with patch.object(a, "sleep", consume):
            self.assertIn("预算", self.run_job()["status"])
        self.assertEqual(self.actions, ["Begin", "Cancel"])

    def test_pause_offline_and_token_switch(self):
        self.start()
        with patch.object(f, "HolaApi", side_effect=AssertionError):
            operate("fishing-pause", account=self.account)
            self.run_job()
        self.scheduler.remove_task.assert_called_once_with(f.FISHING_TASK)
        self.start()
        self.site.token = "other-token"
        self.assertFalse(self.run_job()["active"])
        self.assertEqual(self.actions, [])

    def test_real_worker_command_and_independent_scheduler(self):
        scheduler = WindowsScheduler()
        with patch.object(scheduler, "run_ps") as ps:
            scheduler.register_fishing()
            script = ps.call_args.args[0]
            self.assertIn("_fishing-run", script)
            self.assertIn(FISHING_TASK, script)
            self.assertNotIn(FARM_TASK, script)
            self.assertNotIn(self.site.token, script)
            scheduler.register_farm(1900000000)
            script = ps.call_args.args[0]
            self.assertIn("_farm-run", script)
            self.assertNotIn("RepetitionInterval", script)
            self.assertIn("-Once", script)
            self.assertIn("-AtLogOn", script)
            self.assertIn("-StartWhenAvailable", script)
            self.assertIn(FARM_TASK, script)
            self.assertNotIn(FISHING_TASK, script)

    def test_missing_sale_id_never_sells_inventory(self):
        for value in ("", None, " ", "a"*33):
            with self.subTest(value=value), self.assertRaises(CheckinError):
                f.Fishing(self.site, self.account).post("Sell", id=value)
        self.assertEqual(self.site.calls, [])

    def test_collection_spots_and_preferences_are_read_only(self):
        view = operate("fishing-view", section="collection")
        self.assertEqual(view["page"]["discovered"], 4)
        self.assertEqual(self.site.calls[-1][1:3], ("/api/fishing/collection", None))
        options = dict(plans=[schedule()], protected=["珍稀"], outside="pause")
        f.save_options(self.account, view["snapshot"], options)
        self.assertEqual(operate("fishing-view", section="spots")["options"], options)
        self.assertFalse(self.actions)
        self.assertFalse(f.load_state(self.account))

    def test_single_lock_unlock_and_stale_sale(self):
        item = self.site.inventory["items"][0]
        old_offer = f.sale_offer(item)
        args = dict(account=self.account, catch_id=item["id"], page=2)
        locked = operate("fishing-lock", **args, locked=True)
        self.assertIs(locked["locked"], True)
        self.assertEqual(locked["totals"], {})
        self.assertEqual(self.site.calls[0][2], {"page": 2, "filter": "all"})
        self.assertEqual(self.actions, ["Lock"])
        self.assertEqual(self.site.commands[0]["id"], "catch0")
        self.assertTrue(item["locked"])
        self.assertIsNone(f.sale_offer(item))
        with self.assertRaisesRegex(CheckinError, "变化"):
            operate("fishing-sell", account=self.account, selected=[old_offer])
        operate("fishing-lock", **args, locked=True)
        self.assertEqual(self.actions, ["Lock"])
        operate("fishing-lock", **args, locked=False)
        self.assertIs(self.site.commands[-1]["locked"], False)
        self.assertEqual(f.sale_offer(item), old_offer)
        self.assertEqual(self.actions, ["Lock", "Lock"])

    def test_lock_rejects_invalid_sold_wrong_account_and_busy(self):
        for catch_id, locked in (("", True), (None, False), ("catch1", 0), ("catch1", None), ("missing", True)):
            with self.assertRaises(CheckinError):
                operate("fishing-lock", account=self.account, catch_id=catch_id, locked=locked)
        self.site.inventory["items"][0]["sold"] = True
        with self.assertRaisesRegex(CheckinError, "变化"):
            operate("fishing-lock", account=self.account, catch_id="catch0", locked=True)
        with self.assertRaisesRegex(CheckinError, "更换"):
            operate("fishing-lock", account="another", catch_id="catch1", locked=False)
        self.start()
        with self.assertRaisesRegex(CheckinError, "暂停"):
            operate("fishing-lock", account=self.account, catch_id="catch1", locked=False)
        self.assertFalse(self.actions)

    def test_lock_reconcile_reuses_original_state_and_operation_id(self):
        self.site.lost = "Lock"
        with self.assertRaises(CheckinError):
            operate("fishing-lock", account=self.account, catch_id="catch1", locked=False)
        self.assertEqual(f.fishing_status(self.account)["pending"], "Lock")
        original = self.site.calls[-1][-1]
        with self.assertRaisesRegex(CheckinError, "核对"):
            operate("fishing-lock", account=self.account, catch_id="catch1", locked=True)
        state = operate("fishing-reconcile", account=self.account)
        self.assertEqual(self.site.calls[-1][-1], original)
        self.assertEqual(self.actions, ["Lock", "Lock"])
        self.assertFalse(self.site.inventory["items"][1]["locked"])
        self.assertFalse(state["pending"])
        self.assertFalse(state["totals"])

    def test_manual_selection_never_sells_locked_unknown_or_changed_fish(self):
        items = example()["page"]["items"]
        first, second = f.sale_offer(items[0]), f.sale_offer(items[2])
        for selection in ([], [first, first], [dict(first, price=999)], [dict(first, id="")],
                          [first, dict(second, id="catch1")], [dict(second, id="missing")]):
            with self.assertRaises(CheckinError):
                operate("fishing-sell", account=self.account, selected=selection)
        self.assertFalse(self.actions)
        result = operate("fishing-sell", account=self.account, selected=[first, second])
        self.assertIn("2 尾", result["status"])
        self.assertEqual([cmd["id"] for cmd in self.site.commands], ["catch0", "catch2"])
        self.assertEqual(result["totals"], {})
        self.start()
        with self.assertRaisesRegex(CheckinError, "暂停"):
            operate("fishing-sell", account=self.account, selected=[first])

    def test_manual_sale_partial_failure_replays_only_uncertain_single_id(self):
        self.site.lost = "Sell"
        selected = [f.sale_offer(item) for item in example()["page"]["items"] if not item["locked"]]
        with self.assertRaisesRegex(CheckinError, "已停止"):
            operate("fishing-sell", account=self.account, selected=selected)
        self.assertEqual(f.fishing_status(self.account)["pending"], "Sell")
        state = operate("fishing-reconcile", account=self.account)
        self.assertEqual(self.site.commands, [self.site.commands[0]] * 2)
        self.assertEqual(state["totals"], {})
        self.assertFalse(state["pending"])

    def test_auto_sale_protects_default_custom_and_unknown(self):
        h = self.site.home
        self.assertEqual(plans.default_protected(h), ["稀有", "珍稀"])
        self.start(sell=True)
        self.assertIn("保护", self.run_job()["status"])
        self.assertNotIn("Sell", self.actions)
        self.site.sleep(65)
        operate("fishing-pause", account=self.account)
        self.start(sell=True, protected=["稀有"])
        self.run_job()
        self.assertNotIn("Sell", self.actions)
        self.assertTrue(f.protected_catch(h, {"protected": []}, caught(dict(h["rules"]["fish"][0], rarity=""))))
        self.assertTrue(f.protected_catch(h, {"protected": []}, caught(dict(h["rules"]["fish"][0], rarity="未知"))))
        self.assertTrue(f.protected_catch(h, {"protected": [], "knownRarities": ["普通"]}, caught(h["rules"]["fish"][0])))

    def test_daily_schedule_boundaries_priority_and_override(self):
        h = self.site.home
        now = f.today(h)
        night = schedule(start=1320, end=120)
        cfg = config(plans=[night, schedule(start=60, end=180, target=None)])
        for hour in (22, 23, 0, 1):
            self.assertIs(plans.current_plan(cfg, now.replace(hour=hour)), night)
        self.assertIsNone(plans.current_plan(cfg, now.replace(hour=3)))
        self.assertEqual(plans.next_transition(cfg, now.replace(hour=23))[0], 3 * 3600)
        self.start(plans=[schedule(enabled=False), schedule(), schedule(spot="reef", target="rainbow")],
                   bait="worm")
        self.run_job()
        self.assertEqual((self.site.commands[0]["spot"], self.site.commands[0]["bait"]), ("bridge", "corn"))
        self.site.sleep(3600)
        self.run_job()
        self.assertEqual(self.actions.count("Throw"), 1)  # 恢复原手动饵，已超预算

    def test_schedule_idle_wakes_at_boundary_and_uses_cheapest_for_any_fish(self):
        self.start(plans=[schedule(start=721, end=722, target=None)], outside="pause")
        status = self.run_job()
        self.assertEqual(status["nextRun"] - self.site.now, 60)
        self.assertFalse(self.actions)
        self.site.sleep(60)
        self.run_job()
        self.assertEqual(self.site.commands[0]["spot"], "bridge")
        self.site.sleep(60)
        self.assertIn("非计划", self.run_job()["status"])

    def test_schedule_ends_during_charge(self):
        self.site.sleep(59.5)
        self.start(plans=[schedule(end=721)])
        self.run_job()
        self.assertEqual(self.actions, ["Begin", "Cancel"])

    def test_schedule_fallback_and_closed_recheck(self):
        h = self.site.home
        river = deepcopy(h["regions"][0])
        river.update(open=False, nextChangeUtc="2026-12-13T04:02:00Z")
        river["region"].update(code="river")
        h["regions"].append(river)
        h["rules"]["fish"].append(dict(h["rules"]["fish"][1], code="new", region="river"))
        rules = [schedule(region="river", target="new")]
        self.start(plans=rules, unavailable="pause")
        self.assertEqual(self.run_job()["nextRun"] - self.site.now, 120)
        self.assertFalse(self.actions)
        operate("fishing-pause", account=self.account)
        self.start(plans=rules)
        self.run_job()
        self.assertEqual(self.site.commands[0]["region"], "lake")
        self.site.sleep(120)
        river.update(open=True, nextChangeUtc=None)
        self.run_job()
        self.assertEqual(self.site.commands[3]["region"], "river")

    def test_invalid_schedules_and_overnight_opening(self):
        for rule in (schedule(end=720), schedule(start=-1), schedule(target="rainbow"), schedule(spot="missing")):
            with self.assertRaises(CheckinError):
                self.start(plans=[rule])
        area = self.site.home["regions"][0]
        region = area["region"]
        region.update(days=["0"], windows=[dict(startMinute="1320", endMinute="1560")])
        now = f.today(self.site.home)
        self.assertIn("周日", plans.hours(region))
        self.assertIn("次日 02:00", plans.hours(region))
        area.update(open=False, nextChangeUtc="2026-12-13T14:00:00Z")
        self.assertEqual(plans.open_state(area, now), (False, 36000))
        self.assertEqual(plans.open_state(area, now.replace(day=14, hour=1)), (True, 3600))
        self.assertFalse(plans.open_state(area, now.replace(day=14, hour=2))[0])
        self.assertFalse(plans.fits_hours(region, 1380, 60, now))
        region.update(days=[])
        self.assertTrue(plans.fits_hours(region, 1380, 60, now))

    def test_pause_during_wait_finishes_only_that_cast(self):
        self.start(sell=True)

        def pause_after_throw(seconds):
            self.site.sleep(seconds)
            if self.actions[-1] == "Throw" and self.prefs.get(f.ACTIVE):
                operate("fishing-pause", account=self.account)

        with patch.object(a, "sleep", pause_after_throw):
            self.assertFalse(self.run_job()["active"])
        self.assertEqual(self.actions, ["Begin", "Throw", "Finish"])

    def test_business_rejection_and_redaction(self):
        self.start()
        request = self.site.request

        def reject(method, *args, **kwargs):
            if method == "POST":
                return 200, dict(succeeded=False, message="拒绝 " + self.site.token)
            return request(method, *args, **kwargs)

        with patch.object(self.site, "request", reject):
            status = self.run_job()
        self.assertFalse(status["active"])
        self.assertFalse(status["pending"])
        self.assertIn("拒绝", status["status"])
        self.assertNotIn(self.site.token, str(self.prefs))

    def test_uncertain_begin_checks_id_then_cancels_without_throw(self):
        self.start()
        self.site.lost = "Begin"
        self.assertEqual(self.run_job()["pending"], "Begin")
        state = operate("fishing-reconcile", account=self.account)
        self.assertFalse(state["pending"])
        self.assertEqual(self.actions, ["Begin", "Begin", "Cancel"])
        self.assertEqual(self.site.commands[0], self.site.commands[1])
