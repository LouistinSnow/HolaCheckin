"""本机农场巡查记录。按站点和农场主隔离，使用北京时间，独立于计划库和交易状态。"""

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
from time import time

from core.settings import BEIJING, DATA_DIR, FARM_MODES


HISTORY_PATH = DATA_DIR / "farm_history.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS rounds (
    account TEXT, day TEXT, at REAL, kind TEXT, status TEXT, details TEXT, reads INTEGER, writes INTEGER
);
CREATE INDEX IF NOT EXISTS by_round ON rounds(account, at DESC);
CREATE TABLE IF NOT EXISTS fields (
    account TEXT, day TEXT, owner TEXT, details TEXT, PRIMARY KEY (account, owner)
);
CREATE TABLE IF NOT EXISTS receipts (
    account TEXT, day TEXT, operation TEXT, metrics TEXT, PRIMARY KEY (account, operation)
);
CREATE TABLE IF NOT EXISTS requests (
    account TEXT, day TEXT, method TEXT, n INTEGER, PRIMARY KEY (account, day, method)
);
CREATE TABLE IF NOT EXISTS observations (
    account TEXT, day TEXT, season TEXT, reason TEXT, PRIMARY KEY (account, day, season, reason)
);
"""


def day_of(stamp, offset=0):
    return (datetime.fromtimestamp(stamp, BEIJING).date() + timedelta(days=offset)).isoformat()


def connect():
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(HISTORY_PATH, timeout=.5)
    try:
        db.executescript(SCHEMA)
        return db
    except sqlite3.Error:
        db.close()
        raise


def expire(db, today):
    # 包含今天在内共七个自然日。即使用户暂停托管，打开记录也会清理过期数据。
    cutoff = day_of(today, -6)
    for table in ("rounds", "fields", "receipts", "requests", "observations"):
        db.execute(f"DELETE FROM {table} WHERE day < ?", (cutoff,))


def settlement(command, pending, result):
    """仅以托管回执入账。种子奖励和出售利润都不再叠加到现金收入。"""
    if pending.get("feature") not in ("own", "steal", "breeding"):
        return {}
    action = command["action"]
    if action == "Steal" and result.get("caught"):
        return {"拦截": 1}
    if not result.get("succeeded"):
        return {"采摘失败": 1} if action == "Steal" else {}
    qty = int(result.get("quantity") or 0)
    if action == "StartBreeding":
        return {"开始育种": 1, "育种支出": int(pending["guard"]["fee"])}
    if action == "CollectBreeding":
        return {"育种领取": 1, "新增种子": qty}
    if action == "Steal":
        return {"采摘成功": 1, "采摘数量": qty}
    if action == "Harvest":
        return {"收获": qty}
    if action == "Sell":
        amount = result.get("saleAmount")
        if amount is None:
            amount = command["expectedSale"]["amount"]
        return {"出售收入": int(amount), "售出": int(command["quantity"])}
    if action == "BuySeeds" and pending.get("cost") is not None:
        return {"购种支出": int(pending["cost"])}
    if action == "DeliverOrder" and result.get("orderReceipt"):
        order = result["orderReceipt"]
        return {"交付": 1, "订单货款": int(order["saleValue"]), "订单加奖": int(order["bonus"]),
                "奖励种子": int(bool(order.get("rewardSeed")))}
    return {}


class FarmJournal:
    """请求计数和巡查数据随一次调用收集，写库失败不改变站点操作及重试判断。"""

    def __init__(self):
        self.account = None
        self.calls = Counter()
        self.visits = {}
        self.observations = set()
        self.kind = ""
        self.plan = None
        self.failed = False

    def request(self, method):
        self.calls[day_of(time()), method] += 1

    def receipt(self, command, pending, result):
        if not self.account:
            return
        try:
            metrics = settlement(command, pending, result)
            if not metrics:
                return
            # 成功重放的首次提交可能在昨天。旧版待核对请求没有时间，避免将其计入今天。
            at = pending.get("submitted") if result.get("alreadyProcessed") else time()
            order = result.get("orderReceipt") or {}
            if order.get("completedUtc"):
                at = datetime.fromisoformat(order["completedUtc"]).timestamp()
            if pending.get("feature") == "breeding":
                job = result.get("breedingJob") or {}
                at = datetime.fromisoformat(job.get("startedUtc") or pending["guard"]["serverUtc"]).timestamp()
            if at and day_of(at) >= day_of(time(), -6):
                with closing(connect()) as db, db:
                    db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?)",
                               (self.account, day_of(at), command["operationId"], json.dumps(metrics)))
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
            self.failed = True

    def observe(self, owner, row):
        key = str(owner)
        fields = self.visits.setdefault(key, {})
        initial = fields.get(row["slot"])
        if initial and initial.get("outcome") and initial["season"] == row["season"]:
            return
        fields[row["slot"]] = row
        if not row["own"] and row["season"]:
            for flag in ("保护中", "已被摘", "已尝试"):
                if row.get(flag):
                    self.observations.add((f"{key}/{row['slot']}/{row['season']}", flag))

    def save_fields(self, db, day):
        records = []
        for owner, fields in self.visits.items():
            previous = db.execute("SELECT details FROM fields WHERE account=? AND owner=?",
                                  (self.account, owner)).fetchone()
            last = {p["slot"]: p for p in json.loads(previous[0])} if previous else {}
            for slot, row in fields.items():
                before = last.get(slot)
                if before:
                    row["previous"] = before["mature"]
                    if before["season"] != row["season"]:
                        row["changed"] = True
                records.append(row)
            for slot in last.keys() - fields.keys():
                records.append(dict(last[slot], previous=last[slot]["mature"], mature=0, advance=0,
                                    protected=0, checks=[], available=0, reason="原季已结束", changed=True))
            db.execute("INSERT OR REPLACE INTO fields VALUES (?,?,?,?)",
                       (self.account, day, owner, json.dumps(list(fields.values()), ensure_ascii=False)))
        return records

    def finish(self, status=""):
        if not self.account:
            return
        now = time()
        day = day_of(now)
        try:
            with closing(connect()) as db, db:
                expire(db, now)
                for (date, method), count in self.calls.items():
                    db.execute("INSERT INTO requests VALUES (?,?,?,?) ON CONFLICT(account,day,method) "
                               "DO UPDATE SET n=n+excluded.n", (self.account, date, method, count))
                if self.kind:
                    rows = self.save_fields(db, day)
                    db.executemany("INSERT OR IGNORE INTO observations VALUES (?,?,?,?)",
                                   ((self.account, day, season, why) for season, why in self.observations))
                    counts = Counter()
                    for (_, method), n in self.calls.items():
                        counts[method] += n
                    details = json.dumps(dict(rows=rows, plan=self.plan), ensure_ascii=False)
                    db.execute("INSERT INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                               (self.account, day, now, self.kind, status[:4000], details, counts["GET"], counts["POST"]))
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            self.failed = True


def journal_data(account, limit=100, before=None):
    """只访问本机。巡查按游标翻页，统计始终覆盖北京当天的全部已确认记录。"""
    now = time()
    day = day_of(now)
    result = dict(day=day, stats=Counter(), rounds=[], fields={}, more=False, error="")
    if not HISTORY_PATH.is_file():
        return result
    try:
        with closing(connect()) as db, db:
            expire(db, now)
            params = (account, day)
            stats = result["stats"]
            for metrics, in db.execute("SELECT metrics FROM receipts WHERE account=? AND day=?", params):
                stats.update(json.loads(metrics))
            for key, value in db.execute("SELECT method,n FROM requests WHERE account=? AND day=?", params):
                stats[key] = value
            for key, value in db.execute("SELECT reason,count(*) FROM observations WHERE account=? AND day=? "
                                         "GROUP BY reason", params):
                stats[key] = value
            stats["巡查"] = db.execute("SELECT count(*) FROM rounds WHERE account=? AND day=?", params).fetchone()[0]
            for owner, details in db.execute("SELECT owner,details FROM fields WHERE account=?", (account,)):
                result["fields"][owner] = json.loads(details)
            query = ("SELECT rowid,at,kind,status,details,reads,writes FROM rounds WHERE account=? "
                     "AND rowid < ? ORDER BY rowid DESC LIMIT ?")
            for key, at, kind, status, details, reads, writes in db.execute(
                    query, (account, before or 2**63-1, limit+1)):
                if len(result["rounds"]) == limit:
                    result["more"] = True
                    break
                result["rounds"].append(dict(id=key, at=at, kind=kind, status=status, reads=reads,
                                             writes=writes, **json.loads(details)))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        result["error"] = "本机巡查记录暂不可用，请稍后刷新。"
    return result


def timeline(state, fields, now):
    """展开同一轮调度留下的候选时间。首个任务由 nextRun 决定，其余时刻只作预计。"""
    if not state.get("nextRun"):
        return []
    config = state.get("config", {})
    offset = state.get("clockOffset", 0)
    events = set()

    def add(when, action, detail):
        if when and when - offset > now:
            events.add((when - offset, action, detail))

    for at, reason in state.get("ownEvents", []):
        add(at, reason, "自家农场")
    if config.get("mode") in FARM_MODES:
        watch = state.get("cropWatch") or {}
        for t in watch.get("checks", []):
            add(t, "自家复查", "核对浇水与最早成熟时间")
        for row in fields.get("self", []):
            if row["at"] >= state.get("startedAt", 0):
                add(row["mature"], "预计收获", f"自家 {row['slot']} 号地 · {row['name']}")
    if config.get("steal"):
        cooldown = state.get("stealCooldown", 0)
        add(cooldown, "冷却结束", "重新核对采摘资格")
        add(state.get("scanAt", 0), "邻居目录", "按原托管范围更新")
        for owner, due in state.get("neighbors", {}).items():
            if not due:
                continue
            plots = fields.get(str(owner), [])
            for row in plots:
                if row["at"] < state.get("scanStart", 0):
                    continue
                detail = f"{row['owner']} · {row['slot']} 号地 · {row['name']}"
                for check in row["checks"]:
                    if check >= max(due, cooldown):
                        add(check, "邻居复查", detail)
                if row["available"] >= max(due, cooldown):
                    add(row["available"], "采摘资格检查", detail)
            if not plots:
                add(due, "邻居复查", "检查地块状态")
    due = state["nextRun"]
    # 到期的一项任务可能覆盖多块地。不要把同一次唤醒列为两轮检查。
    reason = state.get("nextReason") or "检查农场"
    same = sorted({detail for at, _, detail in events if abs(at-due) <= 2 and detail != "自家农场"})
    if same:
        reason += "   ·   " + same[0] + (f" 等 {len(same)} 项" if len(same) > 1 else "")
    later = sorted(e for e in events if e[0] > due+2)
    return [(due, "下次执行", reason), *later]
