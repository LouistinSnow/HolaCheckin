"""排行榜的读取权限、名次和精度。"""

from unittest import TestCase
from unittest.mock import patch

from core.leaderboards import BOARDS, periods, read_board, score_text
from core.settings import CheckinError


def sample():
    me = dict(displayName="小禾", avatarKey="bear", rank="1", score="1256", maxTile="128", isSelf=True)
    return dict(board="2048", period="month", page="1", pageSize=20, totalCount=23, canRank=True,
                items=[dict(me, isSelf=False, displayName="小满"), me, dict(me, rank=3, isSelf=False)],
                me=me, monthlyRewards=["50", "30", "10"], updatedUtc="2026-12-17T02:14:15Z")


class LeaderboardTests(TestCase):
    def setUp(self):
        self.factory = self.enterContext(patch("core.leaderboards.HolaApi"))
        self.request = self.factory.return_value.request
        self.origin = "https://example.invalid"

    def test_board_period_matrix(self):
        self.assertEqual(len(BOARDS), 10)
        for board in BOARDS:
            self.assertEqual("week" in periods(board), board != "fruit")
            self.assertEqual("month" in periods(board), board != "fruit")
        for board, period, page in (("unknown", "week", 1), ("fruit", "week", 1), ("fishing-catches", "year", 1),
                                    ("snake", "all", 0)):
            with self.assertRaises(CheckinError):
                read_board(self.origin, board, period, page)
        self.request.assert_not_called()

    def test_catches_month_uses_fishing_only(self):
        with patch("core.leaderboards.read_guide", return_value={"items": []}) as reader:
            self.assertEqual(read_board(self.origin, "fishing-catches", "month", 2, account="key"), {"items": []})
            reader.assert_called_once_with(self.origin, "key", "catches", period="month", page=2)
            self.factory.assert_not_called()

    def test_tied_ranks_server_paging_and_monthly_rewards(self):
        self.request.return_value = (200, sample())
        data = read_board(self.origin, "2048", "month", 1)
        self.factory.assert_called_once_with(self.origin, "rank")
        self.request.assert_called_once_with("GET", "/api/leaderboards", query=dict(board="2048", period="month", page=1))
        self.assertEqual(data["pages"], 2)
        self.assertEqual(data["rewards"], [50, 30, 10])
        self.assertEqual([row["rank"] for row in data["items"]], [1,1,3])
        self.assertIn("128", data["me"]["score"])
        self.assertEqual(data["updated"], "12-17 10:14:15")

    def test_unranked_empty_rejected_and_precision(self):
        self.assertEqual(score_text("minesweeper", dict(score=2, elapsedMilliseconds="1001")), "1.001 秒")
        self.assertEqual(score_text("scratch", dict(score="-123")), "-123 果果")
        raw = sample()
        raw.update(items=[], totalCount=0, canRank=False, totalPages=0)
        raw["me"]["rank"] = None
        self.request.return_value = (200, raw)
        data = read_board(self.origin, "2048", "month", 1)
        self.assertEqual(data["pages"], 1)
        self.assertIsNone(data["me"]["rank"])
        for response in [(200,dict(raw, period="week")), (200,dict(raw, pageSize=0)), (403,None)]:
            self.request.return_value = response
            with self.assertRaises(CheckinError):
                read_board(self.origin, "2048", "month", 1)
