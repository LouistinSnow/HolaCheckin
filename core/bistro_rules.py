"""果果小馆的本地计算。只根据服务端给出的客单、可用批次和报价做选择。"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from core.settings import CheckinError

STRATEGIES = ("利润优先", "优先自备", "全部采购")
DEFAULTS = dict(strategy=STRATEGIES[0], cap=100, minimum=0, rareFirst=True, meet=True,
                farm=False, fish=False, keep={}, exclude=[], rareAlert=True, dailyAlert=True, errorAlert=True)
QUALITY = {"ordinary": "家常", "good": "可口", "great": "绝佳", "normal": "家常", "excellent": "绝佳"}
NAMES = {"shi": "老石", "tao": "陶叔", "che": "阿澈"}
STATES = {"waiting": "待招待", "cooking": "已下锅", "served": "已上菜"}


def number(value):
    if type(value) not in (int, str) or not str(value).isdecimal():
        raise CheckinError("小馆报价或数量不完整，请刷新。")
    return int(value)


def options(raw):
    cfg = {**DEFAULTS, **raw}
    if cfg["strategy"] not in STRATEGIES or not isinstance(cfg["keep"], dict) or not isinstance(cfg["exclude"], list):
        raise CheckinError("请检查备料策略。")
    for key, default in DEFAULTS.items():
        if type(default) is bool and type(cfg[key]) is not bool:
            raise CheckinError("小馆选项格式有误。")
    cfg["keep"] = {k: number(v) for k, v in cfg["keep"].items() if number(v)}
    cfg["exclude"] = sorted(set(cfg["exclude"]))
    cfg["cap"], cfg["minimum"] = number(cfg["cap"]), number(cfg["minimum"])
    return cfg


def check_home(home):
    if not isinstance(home, dict) or not isinstance(home.get("tickets"), list) or not home.get("dishes"):
        raise CheckinError("小馆数据不完整，已停止操作。")
    date.fromisoformat(home["day"])
    datetime.fromisoformat(home["serverUtc"])
    if type(home.get("openingGift")) is not bool or not isinstance(home.get("skill"), dict):
        raise CheckinError("小馆缺少赠料或厨艺信息。")
    for key, field in (("tickets", "id"), ("dishes", "code")):
        ids = [item[field] for item in home[key]]
        if len(ids) != len(set(ids)) or not all(ids):
            raise CheckinError("站点返回了重复或空的编号。")
    for t in home["tickets"]:
        if t["status"] not in STATES or not t["guest"]:
            raise CheckinError("发现未知的来客状态，请刷新。")
    return home


def script(home, ticket):
    return next((s for s in home.get("scripts") or [] if s["ticketId"] == ticket["id"]), {})


def rare(home, ticket):
    voice = script(home, ticket).get("voice") or {}
    return (voice.get("reunion") is not None or ticket.get("rare") is True
            or any(row["guest"] == ticket["guest"] for row in home.get("memories", [])))


def guest(row):
    return row.get("guestName") or NAMES.get(row["guest"], row["guest"])


def quality(row):
    code = row.get("quality") or ""
    return QUALITY.get(code.lower(), code or "待评")


def dishes(home):
    return {d["code"]: d for d in home["dishes"]}


def need(home):
    """每个待招待桌次按配方各需一份，不重复统计已经下锅的菜。"""
    menu = dishes(home)
    return Counter(i["code"] for t in home["tickets"] if t["status"] == "waiting"
                   for i in menu.get(t["dish"], {}).get("ingredients", []))


def ingredients(home):
    return {i["code"]: i for d in home["dishes"] for i in d["ingredients"]}


def can_supply(item, cfg):
    code = item["code"]
    return (code not in cfg["exclude"] and bool(item["lotId"]) and item["saleValue"] is not None
            and number(item["available"]) > cfg["keep"].get(code, 0)
            and number(item["saleValue"]) <= number(item["marketPrice"]))


def quote(home, t, cfg, selected=None):
    dish = dishes(home).get(t["dish"])
    if not dish or t["status"] != "waiting" or not t.get("offer") or not 1 <= len(dish["ingredients"]) <= 2:
        raise CheckinError("此桌没有有效的待下厨报价，请刷新。")
    gift = home["openingGift"]
    own, cost, lots, codes, lines = 0, 0, [], [], []
    for item in dish["ingredients"]:
        code, market = item["code"], number(item["marketPrice"])
        use = (code in selected if selected is not None else
               cfg["strategy"] != "全部采购" and can_supply(item, cfg) and
               (cfg["strategy"] == "优先自备" or number(item["saleValue"]) < market))
        if gift:
            supply = "首桌赠料"
        elif use:
            if not can_supply(item, cfg) or item["lotId"] in lots:
                raise CheckinError("所选食材已变化或受库存保护，请重新选料。")
            own += number(item["saleValue"])
            codes.append(code)
            lots.append(item["lotId"])
            supply = f"{item['source']}自备 · 可售 {item['saleValue']}"
        else:
            cost += market
            supply = f"进货 {market}"
        lines.append(f"{item['name']} × 1　{supply}")
    price = number(dish["price"])
    return dict(day=home["day"], target=t["id"], offer=t["offer"], dish=t["dish"], lots=lots,
                selected=codes, gift=gift, lines=lines, price=price, cost=cost, own=own, net=price-cost-own)


def plan(home, cfg, spent):
    """每轮只作一个决定，首桌赠料、批次和余量在下一桌前重新读取。"""
    waiting = [t for t in home["tickets"] if t["status"] == "waiting"]
    if any(t["status"] == "cooking" for t in home["tickets"]):
        return None, "有手动下厨的客单，请先继续控火或上菜。"
    if cfg["rareFirst"]:
        waiting.sort(key=lambda t: not rare(home, t))
    if cfg["meet"] and not home.get("rareRegistered"):
        for t in waiting:
            if rare(home, t):
                return ("Meet", t, None), ""
    reasons = []
    for t in waiting:
        q = quote(home, t, cfg)
        if spent + q["cost"] > cfg["cap"]:
            reasons.append("超出采购上限")
        elif q["net"] < cfg["minimum"]:
            reasons.append("未达最低净收益")
        else:
            return ("Steady", t, q), ""
    return None, "、".join(dict.fromkeys(reasons)) or ("今日已全部上菜。" if home["tickets"] else "暂无来客。")


def summarize(rows, day, days=1):
    start = (date.fromisoformat(day) - timedelta(days=days-1)).isoformat() if days else ""
    chosen = [r for r in rows if start <= r["day"] <= day]
    meals = [r for r in chosen if r["status"] == "served"]
    totals = {k: sum(int(r.get(k) or 0) for r in meals) for k in ("price", "cost", "ownValue", "tip")}
    totals["cash"] = totals["price"] + totals["tip"] - totals["cost"]
    totals["net"] = totals["cash"] - totals["ownValue"]
    counts, profits = Counter(), defaultdict(int)
    for r in meals:
        counts[r["name"]] += 1
        profits[r["name"]] += int(r["price"]) + int(r["tip"]) - int(r["cost"]) - int(r["ownValue"])
    rank = sorted(((k, counts[k], v) for k, v in profits.items()), key=lambda x: -x[2])
    return dict(totals, served=len(meals), quality=Counter(map(quality, meals)), hot=sum(bool(t["hot"]) for t in meals),
                rare=sum(r["rare"] for r in chosen), hosted=sum(r["rare"] for r in meals), rank=rank)


class Heat:
    """按站点下锅时间对齐帧。客户端仅记录真实按下与释放，品质由站点判定。"""
    def __init__(self, home, t, changes=()):
        data = home.get("heat")
        if not data or not t.get("startedUtc") or not data.get("targets"):
            raise CheckinError("尚未取得控火参数，请刷新后继续。")
        self.targets = list(map(number, data["targets"]))
        self.tick = number(data["tickMs"])
        self.hot = number(data["hotMs"])
        self.band = number(home["skill"]["bandPercent"]) * 10
        self.start = datetime.fromisoformat(t["startedUtc"]).timestamp() + number(data["warmupMs"]) / 1000
        if not self.tick or not 0 < self.band <= 1000 or max(self.targets) > 1000:
            raise CheckinError("站点返回的火候规则异常。")
        self.end = self.start + len(self.targets) * self.tick / 1000
        self.changes = list(changes)
        if (len(changes) > 140 or list(changes) != sorted(set(changes))
                or any(type(i) is not int or not 0 <= i < len(self.targets) for i in changes)):
            raise CheckinError("控火记录格式有误。")

    def frame(self, now):
        return int((now - self.start) * 1000 // self.tick)

    def change(self, now, down):
        frame = self.frame(now)
        if frame < 0 or frame >= len(self.targets) or bool(len(self.changes) % 2) == down:
            return False
        if self.changes and frame == self.changes[-1]:
            self.changes.pop()
        elif len(self.changes) < 140 and (not self.changes or frame > self.changes[-1]):
            self.changes.append(frame)
        else:
            return False
        return True

    def gauge(self, frame):
        # 本地指示器只作操作反馈。站点没有返回绿区速度公式。
        center = 500
        events = set(self.changes)
        down = False
        for i in range(min(frame + 1, len(self.targets))):
            if i in events:
                down = not down
            center = max(self.band / 2, min(1000 - self.band / 2, center + (1 if down else -1) * self.tick * .48))
        return center, self.targets[max(0, min(frame, len(self.targets)-1))]
