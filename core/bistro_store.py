"""小馆独立账本。主键包含站点与凭据绑定摘要，日志不写入令牌或完整请求。"""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from time import time

from core.bistro_rules import dishes, guest, ingredients, need, options, rare, script, summarize
from core.settings import BEIJING, DATA_DIR, CheckinError, identity_key, origin_setting, token_for

PATH = DATA_DIR / "bistro.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS prefs (account TEXT, k TEXT, v TEXT NOT NULL, PRIMARY KEY(account,k));
CREATE TABLE IF NOT EXISTS meals (account TEXT, id TEXT, day TEXT, row TEXT, PRIMARY KEY(account,id));
CREATE TABLE IF NOT EXISTS events (account TEXT, at REAL, message TEXT, kind TEXT, tag TEXT,
                                    UNIQUE(account,tag));
CREATE INDEX IF NOT EXISTS recent ON events(account,at);
"""


def binding():
    origin = origin_setting()
    token = token_for(origin) if origin else None
    return identity_key(origin, token) if token else ""


@contextmanager
def database():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(PATH, timeout=3)) as db:
        db.executescript(SCHEMA)
        yield db


def encode(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


class Ledger:
    def __init__(self, db, account):
        if not account:
            raise CheckinError("请先配置小馆令牌。")
        self.db, self.key = db, account

    def get(self, name, default=None):
        result = self.db.execute("SELECT v FROM prefs WHERE account=? AND k=?", (self.key, name)).fetchone()
        return json.loads(result[0]) if result else default

    def set(self, name, value):
        self.db.execute("INSERT OR REPLACE INTO prefs VALUES(?,?,?)", (self.key, name, encode(value)))

    def active(self):
        return Ledger(self.db, "*").get("active") == self.key

    def log(self, message, kind="", tag=None):
        self.db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)", (self.key, time(), message, kind, tag))

    def rows(self):
        return [json.loads(r[0]) for r in self.db.execute(
            "SELECT row FROM meals WHERE account=? ORDER BY day DESC", (self.key,))]

    def remember(self, home):
        """只根据站点快照更新账本，重读同一桌不重复记账，跨日客单沿用首次记录的营业日。"""
        day = home["day"]
        menu = dishes(home)
        cfg = options(self.get("config", {}))
        memories = self.get("voices", {})
        for t in home["tickets"]:
            existing = self.db.execute("SELECT day,row FROM meals WHERE account=? AND id=?",
                                       (self.key, t["id"])).fetchone()
            is_rare = rare(home, t)
            original = existing[0] if existing else day
            if is_rare:
                dialogue = script(home, t)
                if dialogue:
                    memories.setdefault(t["guest"], dialogue)
                if cfg["rareAlert"]:
                    self.log(f"{guest(t)} 来到小馆了。", "rare", "rare:" + t["id"])
            item = {k: t.get(k) for k in ("id", "guest", "status", "dish", "price", "cost", "ownValue",
                                          "quality", "hot", "tip", "startedUtc")}
            item.update(day=original, rare=is_rare, name=menu.get(t["dish"], {}).get("name", t["dish"]))
            if existing and json.loads(existing[1])["status"] == "served" and item["status"] != "served":
                continue
            self.db.execute("INSERT OR REPLACE INTO meals VALUES(?,?,?,?)",
                            (self.key, t["id"], original, encode(item)))
        self.set("voices", memories)
        demands = need(home)
        self.set("need", dict(day=day, quantities=dict(demands),
                              items={k: dict(name=v["name"], source=v["source"], available=v["available"])
                                     for k, v in ingredients(home).items() if k in demands}))
        if home["tickets"] and all(t["status"] == "served" for t in home["tickets"]) and cfg["dailyAlert"]:
            total = summarize(self.rows(), day)
            self.log(f"今日已完成 {total['served']} 桌，到账 {total['cash']} 果果。", "daily", "daily:" + day)

    def recent(self):
        return list(self.db.execute("SELECT at,message FROM events WHERE account=? ORDER BY at DESC LIMIT 120",
                                    (self.key,)))

    def spent(self, day):
        return sum(int(r.get("cost") or 0) for r in self.rows()
                   if r["day"] == day and r["status"] != "waiting")


def local_state(key, after):
    if not key or not PATH.is_file():
        return None, None
    with database() as db:
        event = db.execute("SELECT at,message,kind FROM events WHERE account=? AND kind<>'' AND at>? "
                           "ORDER BY at LIMIT 1", (key, after)).fetchone()
        return Ledger(db, key).get("updated"), event


def is_active(key):
    if not key or not PATH.is_file():
        return False
    with database() as db:
        return Ledger(db, key).active()


def inventory_plan(source, key=None):
    """自动出售只使用当前账号的小馆预留。昨日需求不作为今日建议。"""
    if not PATH.is_file():
        return {}, {}
    key = key or binding()
    if not key:
        return {}, {}
    with database() as db:
        ledger = Ledger(db, key)
        cfg = options(ledger.get("config", {}))
        cache = ledger.get("need", {})
        current = cache.get("day") == datetime.now(BEIJING).date().isoformat()
        items = {k: dict(v, amount=cache["quantities"][k]) for k, v in cache.get("items", {}).items()
                 if v["source"] == source and current}
        if not cfg["fish" if source == "鱼篓" else "farm"]:
            return items, {}
        keeps = dict(cfg["keep"])
        if cfg["strategy"] != "全部采购":
            for code, item in items.items():
                if code not in cfg["exclude"]:
                    keeps[code] = keeps.get(code, 0) + item["amount"]
        return items, keeps


def protected(api, source):
    """跨进程看同一份预留。启用联动后，换日未读取菜单前暂缓自动出售。"""
    if not PATH.is_file():
        return {}
    key = identity_key(api.origin, api.token)
    with database() as db:
        ledger = Ledger(db, key)
        cfg = ledger.get("config", {})
        if not cfg.get("fish" if source == "鱼篓" else "farm"):
            return {}
        if ledger.get("pending") or ledger.get("need", {}).get("day") != datetime.now(BEIJING).date().isoformat():
            return {"*": 1}
    return inventory_plan(source, key)[1]


def save_heat(key, target, changes):
    with database() as db, db:
        Ledger(db, key).set("heat", dict(target=target, changes=changes))
