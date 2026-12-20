"""黄金收藏、跨日统计、只读分享和自动收获提示的离线用例。"""

from unittest import TestCase
from unittest.mock import Mock, patch

from core import goldens
from core.farm import Farm
from core.settings import CheckinError, FarmRateLimited, identity_key
from tests.test_farm import example
from ui.golden import GoldenFarm, farm_share
from core.notifications import DEFAULTS


class GoldensTests(TestCase):
    def setUp(self):
        self.s = example()["snapshot"]
        self.crop = self.s["rules"]["crops"][0]
        self.s["goldens"] = [dict(code="carrot", count="3", crop=self.crop, firstUtc=self.s["serverUtc"],
                                  lastUtc=self.s["serverUtc"])]

    def test_distinct_collection_and_actual_inventory(self):
        rows = goldens.collection(self.s, [dict(crop=dict(name="星露果", code="gift:stardew", goldenChancePercent="1.25"))])
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(r["count"] for r in rows), 3)
        self.assertEqual(goldens.match_crop("收获黄金胡萝卜", rows), rows[0])
        self.assertEqual(farm_share(self.s, golden=rows[0])["data"], dict(goldenCode="carrot"))
        with self.assertRaises(CheckinError):
            farm_share(self.s, golden=rows[-1])
        with self.assertRaises(CheckinError):
            farm_share(dict(self.s, isOwner=False))
        with self.assertRaises(CheckinError):
            farm_share(self.s, plot=self.s["plots"][-1])
        self.assertEqual(farm_share(self.s, plot=self.s["plots"][0])["data"], dict(seasonId="1"))
        self.assertNotIn("unitPrice", rows[0])

    def test_golden_log_beijing_days_stop_at_cutoff_and_deduplicate(self):
        def log(i, when):
            return dict(id=i, createdUtc=when)
        yesterday = log(2, "2026-12-19T15:59:59Z")
        read = Mock(side_effect=[
            dict(totalPages=4, items=[log(1, "2026-12-19T16:00:00Z"), yesterday]),
            dict(totalPages=4, items=[yesterday, log(3, "2026-12-13T16:00:00Z"), log(4, "2026-12-13T15:59:59Z")])])
        self.assertEqual(goldens.golden_history(read, "2026-12-20T01:00:00Z"), (1, 3, True))
        self.assertEqual(read.call_count, 2)
        read.assert_called_with("logs", {"category": "golden", "page": 2})

    def test_partial_data_and_throttle_do_not_hide_collection(self):
        read = Mock(side_effect=FarmRateLimited("limit"))
        data = goldens.details(self.s, read)
        self.assertEqual(read.call_count, 1)
        self.assertTrue(data["warning"])
        self.assertIsNone(data["stats"])
        self.assertEqual(data["rows"][0]["count"], 3)
        self.assertEqual(goldens.increments(None, self.s["goldens"], {"carrot"}), [])
        self.assertEqual(goldens.increments([], self.s["goldens"], {"tomato"}), [])

    def test_automatic_harvest_detects_only_confirmed_changes_without_extra_request(self):
        api = Mock(origin="https://example.invalid", token="fake")
        api.request.return_value = 200, self.s
        farm = Farm(api, dict(active=None, accounts={}))
        def harvest(*args, **kwargs):
            self.s["goldens"][0]["count"] = "5"
            self.s["plots"][0]["crop"] = None
            return dict(succeeded=True)
        farm.send = harvest
        farm.harvest()
        self.assertEqual(api.request.call_count, 2)
        event = farm.state["goldenEvent"]
        self.assertEqual(event["binding"], identity_key(api.origin, api.token))
        self.assertEqual(event["items"], [dict(name="胡萝卜", code="carrot", quantity=2)])
        self.assertIn("黄金收获", farm.messages[0])

    def test_alert_uses_current_binding_once_and_respects_quiet_hours(self):
        farm = GoldenFarm()
        farm.app = Mock(origin="https://example.invalid")
        alerts = farm.app.messaging.alerts
        alerts.settings = DEFAULTS.copy()
        farm.golden_seen = farm.golden_check = 0
        event = dict(at=1, items=[dict(name="番茄", code="tomato", quantity=1)], binding="stale")
        state = dict(active="account", accounts={"account": dict(goldenEvent=event)})
        with patch("ui.golden.load_farm_settings", return_value=state), patch("ui.golden.token_for", return_value="fake"):
            farm.check_goldens()
            alerts.golden.assert_not_called()
            event.update(at=2, binding=identity_key(farm.app.origin, "fake"))
            for _ in range(2):
                farm.golden_check = 0
                farm.check_goldens()
            alerts.golden.assert_called_once_with(event["items"], farm.open_goldens)
            alerts.settings.update(quiet=True, start="00:00", end="00:00")
            event.update(at=3)
            farm.golden_check = 0
            farm.check_goldens()
            self.assertEqual(alerts.golden.call_count, 1)
