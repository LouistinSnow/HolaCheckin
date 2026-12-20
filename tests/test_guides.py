"""四个只读接口使用官方 SDK 的真实序列化，网络与账号均隔离。"""

from copy import deepcopy
from email.message import Message
import json
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from core import guides as g
from core.settings import CheckinError, identity_key


AT = "2026-12-19T17:03:00Z"
ORIGIN = "https://example.invalid/club"
TOKEN = "test-only-token"


def crops():
    rows = []
    for code, name, source, harvested in (("radish", "萝卜", "shop", False), ("moonberry", "月光莓", "order", True),
                                         ("gift:stardew", "星露果", "gift", False), ("wheat", "小麦", "history", True)):
        crop = dict(code=code, name=name, seedPrice="7", unitPrice=3, requiredLevel=2, growthMinutes=125,
                    description="示例作物", **{"yield": 9})
        rows.append(dict(crop=crop, source=source, harvested=harvested))
    return dict(version="1", entries=rows)


def player(name, rank, mine=False, metric="weight"):
    record = dict(lengthMm="325", weightGrams=970, region="brook", spot="bank", caughtUtc=AT)
    score = {"length":325, "weight":970, "catches":156}[metric]
    return dict(displayName=name, avatarKey="sprout", rank=rank, score=str(score) if rank else 0, isSelf=mine,
                record=record if rank and metric!="catches" else None)


def kings(metric="weight", period="week"):
    regions = [dict(code="brook", name="溪畔营地", spots=[dict(code="bank", name="青草岸")])]
    fish = dict(code="crucian", name="银鲫", region="brook", enabled=True, shape=1, color="#629681")
    items = [dict(fish=fish, champion=player("小禾",1,metric=metric), jointChampions=2),
             dict(fish=dict(fish,code="carp",name="青鲤",enabled=False), champion=None, jointChampions="0")]
    return dict(period=period, metric=metric, items=items, regions=regions, updatedUtc=AT)


def board(kind="king", metric="weight", period="week", page=1, fish="crucian"):
    unit = metric if kind=="king" else "catches"
    return dict(board=kind, metric=metric, period=period, page=page, pageSize=20, totalCount="22", totalPages=2,
                fish=dict(code=fish) if kind=="king" else None, canRank=True, updatedUtc=AT,
                items=[player("小禾",1,metric=unit),player("小满",1,metric=unit),player("林间",3,metric=unit)],
                me=player("本人",None,True,unit))


def badge_page():
    tiers = [dict(quality="bronze",name="初来乍到",target="7"),dict(quality="gold",name="日积月累",target=100)]
    def series(key,name,progress,owned=False,revoked=False):
        definition = dict(key=key,name=name,tiers=tiers,description="累计签到并解锁称号。")
        award = dict(tier=tiers[1],acquiredUtc=AT,revoked=revoked) if owned else None
        return dict(definition=definition,progress=progress,award=award)

    return dict(isSelf=True, maxFeatured=8, series=[
        series("days","日复一日","105",True),series("farm","耕耘时光",150,True,True),
        series("fish","溪边垂钓",15),series("profile","初遇",101,True),series("secret","星落浮波",None)],
        featured=[dict(seriesKey="profile",quality=None),dict(seriesKey="days",quality="bronze"),
                  dict(seriesKey="farm",quality=None)],
        recentHistory=[dict(seriesName="日复一日",tierName="日积月累",action="upgrade",createdUtc=AT,
                            quality="gold",reason="累计签到满 100 天")])


class GuidesTests(TestCase):
    def setUp(self):
        self.enterContext(patch("core.api.token_for",return_value=TOKEN))
        self.conn = self.enterContext(patch("http.client.HTTPSConnection")).return_value
        self.key = identity_key(ORIGIN,TOKEN)

    def read(self, data, view, status=200, **kwargs):
        body = json.dumps(data).encode()
        res = MagicMock(status=status, length=len(body), will_close=False)
        res.headers = Message()
        res.headers["Content-Type"] = "application/json"
        res.getheader.side_effect = res.headers.get
        res.read.return_value = body
        self.conn.getresponse.return_value.__enter__.return_value = res
        return g.read_guide(ORIGIN,self.key,view,**kwargs)

    def check_request(self, resource, **query):
        method, raw = self.conn.request.call_args.args[:2]
        url = urlsplit(raw)
        self.assertEqual((method,url.path), ("GET","/club/api/"+resource))
        self.assertEqual(parse_qs(url.query),{key:[str(v)] for key,v in query.items()})

    def test_atlas_uses_only_harvest_flag_and_keeps_prices_separate(self):
        original=crops()
        data=self.read(original,"atlas")
        self.check_request("farm/atlas")
        self.assertEqual(data["harvested"],2)
        self.assertEqual([r["seed"] for r in data["items"]],[7,None,None,None])
        self.assertEqual(data["items"][0]["reference"],3)
        self.assertNotIn("unitPrice",data["items"][0])
        original["entries"][0].update(stolen=True,quantity=55)
        original["entries"][-1]["crop"]=dict(code="old",name="旧品种")
        actual=g.atlas(original)["items"]
        self.assertFalse(actual[0]["harvested"])
        self.assertIsNone(actual[-1]["reference"])
        self.assertTrue(actual[-1]["harvested"])

    def test_atlas_rejects_invalid_harvest_and_duplicate_codes(self):
        raw=crops()
        raw["entries"][0]["harvested"]="false"
        with self.assertRaises(CheckinError):
            self.read(raw,"atlas")
        raw=crops()
        raw["entries"].append(deepcopy(raw["entries"][0]))
        with self.assertRaises(CheckinError):
            self.read(raw,"atlas")

    def test_monthly_totals_use_catches_not_default_weight(self):
        data=self.read(board("catches",period="month"),"catches",period="month")
        self.check_request("fishing/leaderboards",board="catches",period="month",page=1)
        self.assertEqual(data["items"][0]["score"],"156 尾")
        self.assertEqual([r["rank"] for r in data["items"]],[1,1,3])
        self.assertIsNone(data["me"]["rank"])
        self.assertEqual(data["updated"],"2026-12-20 01:03")

    def test_kings_tied_champion_actual_size_and_retired_species(self):
        data=self.read(kings("length"),"species",period="week",metric="length")
        self.check_request("fishing/leaderboards/species",metric="length",period="week")
        row,empty=data["items"]
        self.assertEqual(row["tied"],2)
        self.assertEqual(row["champion"]["score"],"32.5 cm")
        self.assertEqual(row["champion"]["record"]["weight"],"970 g")
        self.assertEqual(data["spots"]["brook","bank"],"青草岸")
        self.assertIsNone(empty["champion"])
        self.assertFalse(empty["enabled"])

    def test_single_fish_page_and_unranked(self):
        data=self.read(board(page=2),"king",period="week",fish="crucian",page=2)
        self.check_request("fishing/leaderboards",board="king",metric="weight",period="week",fish="crucian",page=2)
        self.assertEqual((data["page"],data["pages"],data["total"]),(2,2,22))
        self.assertEqual(data["items"][0]["score"],"970 g")
        blank=dict(board(),items=[],totalCount=0,totalPages=0,canRank=False)
        data=self.read(blank,"king",period="week",fish="crucian")
        self.assertEqual((data["pages"],data["items"],data["eligible"]),(1,[],False))

    def test_unmatched_board_species_period_metric_and_page(self):
        for change in (dict(period="all"),dict(board="catches"),dict(metric="length"),dict(page=2),
                       dict(fish={"code":"other"}),dict(pageSize=0)):
            with self.subTest(change=change),self.assertRaises(CheckinError):
                self.read(dict(board(),**change),"king",period="week",fish="crucian")
        with self.assertRaises(CheckinError):
            self.read(kings(),"species",period="all")

    def test_badges_order_fixed_quality_revoked_hidden_and_history(self):
        data=self.read(badge_page(),"badges")
        self.check_request("badges/me")
        self.assertEqual(data["owned"],2)
        self.assertEqual([r["name"] for r in data["featured"]],["初遇","日复一日"])
        self.assertEqual([r["display"]["quality"] for r in data["featured"]],["gold","bronze"])
        self.assertEqual(data["items"][0]["current"]["quality"],"gold")
        self.assertTrue(data["items"][1]["revoked"])
        self.assertIsNone(data["items"][1]["current"])
        self.assertIsNone(data["items"][2]["current"])
        self.assertIsNone(data["items"][4]["progress"])
        self.assertEqual(data["history"][0]["at"],"2026-12-20 01:03")
        with self.assertRaises(CheckinError):
            self.read(dict(badge_page(),isSelf=False),"badges")

    def test_reject_account_switch_and_invalid_queries_before_network(self):
        for view,query in (("king",{"period":"month","fish":"carp"}),("king",{}),
                           ("species",{"period":"month"}),("species",{"metric":"unknown"}),
                           ("catches",{"page":True}),("catches",{"period":"year"}),("bad",{})):
            with self.subTest(view=view,query=query),self.assertRaises(CheckinError):
                g.read_guide(ORIGIN,self.key,view,**query)
        with self.assertRaises(CheckinError):
            g.read_guide(ORIGIN,identity_key(ORIGIN,"old"),"badges")
        self.conn.request.assert_not_called()

    def test_permissions_timeouts_and_malformed_payloads_are_isolated(self):
        for view, module in (("atlas","farm"),("species","fishing"),("badges","badges")):
            with self.assertRaisesRegex(CheckinError,module):
                self.read({"message":TOKEN},view,status=403)
            with self.assertRaises(CheckinError):
                self.read({},view)
        self.assertEqual(self.read(crops(),"atlas")["harvested"],2)
        self.conn.request.reset_mock()
        self.conn.request.side_effect=TimeoutError
        with self.assertRaisesRegex(CheckinError,"连接"):
            self.read({},"badges")
        self.conn.request.assert_called_once()
