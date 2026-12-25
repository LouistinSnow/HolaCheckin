"""农场托管和手动操作，共用账号锁、快照、请求编号与核对记录。"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import ceil
from hashlib import sha256
import json
from time import monotonic, time as epoch_now
from uuid import uuid4

from core import breeding, bistro_store, goldens
from core.settings import (
    APP_PREFERENCES,
    BEIJING,
    CheckinError,
    FarmRateLimited,
    FARM_TASK,
    FARM_ROOT,
    FARM_DEFAULTS,
    FARM_MODES,
    FARM_RECHECK_SECONDS,
    origin_setting,
    identity_key,
)
from core.api import HolaApi, page_info, not_submitted
from core.scheduler import WindowsScheduler, task_lock
from core.farm_journal import FarmJournal
from core.manual import action_preview, growing_yields, order_demand, steal_fields, steal_reason


def load_farm_settings():
    """读取当前 Windows 用户的农场设置。无输入，返回按站点和账号分组的无量纲状态字典。"""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_PREFERENCES) as key:
            return json.loads(winreg.QueryValueEx(key, "FarmState")[0])
    except FileNotFoundError:
        return {"active": None, "accounts": {}}


def save_farm_settings(settings):
    """保存农场设置。settings 为各账号的状态字典，含秒级调度时间和一笔待核对请求，无返回值。"""
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "FarmState", 0, winreg.REG_SZ, json.dumps(settings, ensure_ascii=False))


def farm_lock(wait_ms=0):
    return task_lock(FARM_TASK, "农场", wait_ms)


def farm_time(value):
    """将可空 UTC 时间字符串 value 转为 Unix 时间戳，返回标量秒数，空值为 0。"""
    return datetime.fromisoformat(value).timestamp() if value else 0


def farm_enabled(config):
    """保存过的三种模式都需要后台收菜。全局暂停由 active 控制。"""
    return bool(config) and config.get("mode") in FARM_MODES


def sale_scope(config):
    """旧订单只卖已登记的补种季，显式开启后可卖交单剩余的新收成。"""
    mode = config["mode"]
    if "sell" in config:
        return mode if config["sell"] is True else ""
    if mode == "orders":
        return "spare" if config.get("spareCrop") else ""
    return "crop" if mode == "crop" else ""


def sale_prefix(scope):
    # 沿用指定作物和补种的历史账本键，其他模式各自隔离。
    return "" if scope == "crop" else scope + ":"


def order_sizes(snapshot, board):
    """为下一批三单估算空地。未知订单不重复抵扣已经分配给当前订单的库存和在田收成。"""
    rules = snapshot["rules"].get("orders") or {}
    sizes = []
    for kind in ("ordinary", "featured"):
        spec = rules.get(kind) or {}
        count = min(3, int(rules.get(kind + "PerDay", 0)))
        level = int(snapshot["level"])
        if (not count or level < int(spec.get("minimumLevel", 0))
                or 0 < int(spec.get("maximumLevel", 0)) < level):
            continue
        kinds, percent = int(spec.get("cropKinds", 0)), int(spec.get("maxYieldPercent", 0))
        if kinds > 0 and percent > 0:
            # 不同作物不能共用一块地，按每种作物的基础产量分别向上取整。
            sizes.extend([kinds * ((percent + 99) // 100)] * count)
    if len(sizes) < 3:
        # 较旧站点可能缺少订单规则，按已知最大单估算，最少每单一块。
        largest = max(sizes, default=1)
        for order in board["items"]:
            plots = 0
            for item in order["items"]:
                base = max(1, int(item["crop"]["yield"]))
                plots += (int(item["quantity"]) + base - 1) // base
            largest = max(largest, plots)
        sizes.extend([largest] * (3 - len(sizes)))
    return sorted(sizes, reverse=True)[:3]


def order_reserve(snapshot, board):
    return sum(order_sizes(snapshot, board))


def order_allocation(snapshot, demand, spare_plots, expected):
    """一次分配生成托管可补种的地块和界面明细。demand 已经扣除共享库存。"""
    remaining = demand.copy()
    now = farm_time(snapshot["serverUtc"])
    seen, free, rows = set(), [], []
    for p in snapshot["plots"]:
        slot, season = str(p["slot"]), p.get("seasonId")
        crop = p.get("crop") or {}
        code = crop.get("code")
        gross, stolen = p.get("yield"), p.get("stolen")
        net = max(0, int(gross) - int(stolen)) if crop and gross is not None and stolen is not None else None
        used = 0
        if not p["unlocked"]:
            reason = "未开垦"
        elif not crop:
            free.append(p)
            reason = "空地"
        elif not season:
            reason = "缺少季次"
        elif crop.get("shopGift"):
            reason = "商城赠种"
        elif spare_plots.get(slot) == season:
            reason = "补种作物，不抵扣"
        elif farm_time(p.get("matureUtc")) <= now:
            reason = "已到期或缺少成熟时间"
        elif net is None:
            reason = "产量数据不完整"
        elif not net:
            reason = "无净收成"
        elif slot in seen:
            reason = "地块已分配"
        elif not remaining.get(code):
            reason = "其他地块已覆盖" if demand.get(code) else "无待种需求"
        else:
            used = min(remaining[code], net)
            seen.add(slot)
            remaining[code] -= used
            reason = "抵扣 1 块"
        rows.append(dict(slot=p["slot"], code=code, name=crop.get("name", "—"), need=demand.get(code, 0),
                         net=net, used=used, reason=reason, mature=p.get("matureUtc")))
    missing = demand - growing_yields(snapshot)
    reserved = min(len(free), max(0, expected - len(seen)))
    slots = [] if missing else [p["slot"] for p in free[:len(free)-reserved]]
    for row in rows:
        if row["reason"] == "空地":
            row["reason"] = "优先补当前缺口" if missing else "可补种" if row["slot"] in slots else "下批预留"
    return dict(expected=expected, growing=len(seen), free=len(free), reserved=0 if missing else reserved,
                slots=slots, missing=dict(missing), rows=rows)


def order_plots(snapshot, demand, spare_plots):
    return order_allocation(snapshot, demand, spare_plots, 0)["growing"]


def order_plan(snapshot, board, spare_plots):
    sizes = order_sizes(snapshot, board)
    plan = order_allocation(snapshot, order_demand(board), spare_plots, sum(sizes))
    plan.update(sizes=sizes, ready=bool(board["enabled"] and not board["needsRefresh"]))
    if not plan["ready"]:
        plan.update(slots=[], reserved=0)
        for row in plan["rows"]:
            if not row["code"] and row["reason"] != "未开垦":
                row["reason"] = "等待订单板更新"
    return plan


def next_day(now):
    midnight = datetime.fromtimestamp(now, BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight + timedelta(days=1)).timestamp() + 2


def retry_farm(state, reason, retry_after=0):
    """失败单独退避。服务端指定的等待时间优先于本地上限。"""
    failures = min(5, state.get("failures", 0) + 1)
    delay = max(min(3600, FARM_RECHECK_SECONDS * 2 ** (failures - 1)), retry_after)
    now = epoch_now()
    state.update(failures=failures, lastRun=now, nextRun=ceil(now + delay), nextReason=reason, probe=False)


def waterable(plot, now):
    return (plot["unlocked"] and bool(plot["crop"]) and bool(plot.get("seasonId"))
            and int(plot["waterCount"]) < int(plot["maxWaters"])
            and farm_time(plot["matureUtc"]) > now)


def water_advance(plot, rules):
    """预估再浇水最多提前多少秒。只用于安排查询，不能据此判断可采。"""
    used = int(plot.get("waterCount") or 0)
    remaining = int(plot.get("maxWaters", rules.get("waterTimes")) or 0) - used
    reduction = int(rules.get("waterReductionPercent") or 0)
    cap = int(rules.get("waterMaxReductionPercent") or 0)
    percent = max(0, min(remaining * reduction, cap - used * reduction))
    return int(plot["crop"].get("growthMinutes") or 0) * 60 * percent / 100


def farm_feed_offer(snapshot):
    """计算单次喂食的可用性。snapshot 为农场快照，返回含狗等级、守护时间和果果价格的字典。"""
    rules = snapshot["rules"]
    level = int(snapshot["dogLevel"])
    until = snapshot["dogFedUntilUtc"]
    price = int(rules["dogFoodPrice"])
    remaining = farm_time(until) - farm_time(snapshot["serverUtc"])
    if level == 0:
        reason = "请先在果果农场领养看门狗。"
    elif remaining >= int(rules["dogMaxHours"]) * 3600:
        reason = "看门狗守护时长已满。"
    elif int(snapshot["balance"] or 0) < price:
        reason = "果果余额不足以购买狗粮。"
    else:
        reason = ""
    return {"action": "FeedDog", "level": level, "until": until, "price": price, "reason": reason}


def farm_land_offer(snapshot, plot):
    """读取地块的开垦或升一级条件。snapshot 为农场快照，plot 为单地块，返回费用为果果的字典或 None。"""
    slot, soil = int(plot["slot"]), int(plot["soilLevel"])
    if plot["unlocked"]:
        action = "UpgradeSoil"
        target = soil + 1
        rule = next((item for item in snapshot["rules"]["soils"] if int(item["level"]) == target), None)
    else:
        action = "Expand"
        target = 1
        rule = next(
            (
                item
                for item in snapshot["rules"]["expansions"]
                if int(item["slot"]) == slot and item["enabled"]
            ),
            None,
        )
    if rule is None:
        return None
    price, level = int(rule["price"]), int(rule["requiredLevel"])
    reason = ""
    if int(snapshot["level"]) < level:
        reason = f"需要农场 {level} 级。"
    elif int(snapshot["balance"] or 0) < price:
        reason = "果果余额不足。"
    return {
        "action": action,
        "slot": slot,
        "soil": soil,
        "target": target,
        "price": price,
        "level": level,
        "reason": reason,
    }


def read_farm(api, resource="", query=None, *, neighbor=False):
    """读取农场资源。api 为账号客户端，resource 为资源名，query 为查询映射，neighbor 为串门标志。

    返回单个 JSON 数据字典，串门失效时返回 None。
    """
    status, data = api.request("GET", FARM_ROOT + resource, query=query)
    if neighbor and status in (400, 403, 404):
        return None
    if status == 429:
        raise FarmRateLimited(api.reason(status, data))
    if status != 200:
        raise CheckinError(api.reason(status, data))
    if data is None:
        raise CheckinError("服务端响应缺少农场数据。")
    return data


class Farm:
    """在同一个账号的农场快照、设置及操作回执上运行业务逻辑。"""

    def __init__(self, api, settings, journal=None):
        """api 为当前账号客户端，settings 为用户级农场状态字典。初始化无返回值。"""
        self.api = api
        self.settings = settings
        self.journal = journal or FarmJournal()
        self.rate_limited = False
        self.refresh()
        self.account = sha256(f"{api.origin}\n{self.snapshot['ownerId']}".encode("utf-8")).hexdigest()
        if journal is not None:
            journal.account = self.account
        self.state = settings["accounts"].setdefault(self.account, {})
        self.config = {**FARM_DEFAULTS, **self.state.get("config", {})}
        self.messages = []
        self.totals = Counter()
        self.orders_ready = False
        self.reserve = 0
        self.demand = Counter()
        self.water_replayed = {}
        self.wake_times = []

    @property
    def spare_crop(self):
        """旧配置缺少空地作物时沿用只种订单的行为。"""
        return self.config.get("spareCrop", "") if self.config["mode"] == "orders" else ""

    def read(self, resource="", query=None, *, neighbor=False):
        """读农场接口。resource 为资源名，query 为可选查询映射，neighbor 为串门标志。返回 JSON 字典或 None。"""
        try:
            return read_farm(self.api, resource, query, neighbor=neighbor)
        except FarmRateLimited:
            self.rate_limited = True
            raise

    def refresh(self):
        """刷新自家农场及服务器时钟偏移（秒）。无输入，无返回值。"""
        self.snapshot = self.read()
        self.clock_offset = farm_time(self.snapshot["serverUtc"]) - epoch_now()

    def view(self):
        """返回界面使用的单个状态字典，含快照、配置、是否待核对及下次检查的 Unix 秒数。"""
        return {
            "account": self.account,
            "snapshot": self.snapshot,
            "config": self.config,
            "configured": farm_enabled(self.state.get("config")),
            "status": self.state.get("status", ""),
            "nextRun": self.state.get("nextRun", 0),
            "lastRun": self.state.get("lastRun", 0),
            "nextReason": self.state.get("nextReason", ""),
            "maturesAt": self.state.get("maturesAt", 0),
            "lastProbe": self.state.get("lastProbe", 0),
            "pending": bool(self.state.get("pending")),
            "active": self.settings["active"] == self.account,
        }

    def require_open(self):
        """根据服务器状态确认当前农场可写。无输入，无返回值。"""
        if not self.snapshot["isOwner"] or not self.snapshot["opened"]:
            raise CheckinError("请先在 Hola 网页开通自家果果农场。")
        rules = self.snapshot["rules"]
        if not rules["enabled"] or rules["readOnly"]:
            raise CheckinError("果果农场当前暂停操作。")

    def save(self):
        """保存当前设置及事务进度。无输入，无返回值。"""
        save_farm_settings(self.settings)

    def inspect(self, section="plots", page=1, search="", owner=None, following=False, category="all"):
        """读取页面所需数据。section 为页名，page 为页码，search 为关键词，owner 为邻居编号，无单位。输出单账号视图。"""
        data = self.view()
        data["section"] = section
        if not self.snapshot["opened"]:
            return data
        if section in ("inventory", "plant"):
            seeds, groups = self.inventory(include_stolen=True)
            data.update(seeds=seeds, produce=list(groups.values()))
        if section == "goldens":
            data["golden"] = goldens.details(self.snapshot, self.read)
        if section in ("breeding", "options") and self.snapshot.get("breedingRoom"):
            # 手动领取只依赖任务编号，不要求仓库可读。
            with_seeds = section == "options" or not self.snapshot["breedingRoom"].get("job") or (
                data["active"] and breeding.plan(self.config).get("crop"))
            data["seeds"] = self.inventory()[0] if with_seeds else []
            data["breedingDaily"] = breeding.daily(self.state, self.snapshot["serverUtc"])
        if section == "orders":
            data["board"] = self.read("orders")
            data["allocation"] = order_plan(self.snapshot, data["board"], self.state.get("sparePlots", {}))
        if section in ("history", "logs", "breeding_logs"):
            query = {"page": page}
            if section == "logs" and category != "all":
                if category not in ("stolen", "golden", "guard"):
                    raise CheckinError("请选择有效的农场记录分类。")
                query["category"] = category
            data["page"] = self.read("orders/history" if section == "history" else "logs", query)
            data["category"] = query.get("category", "all")
        if section == "neighbors" and not owner:
            if len(search) > 80:
                raise CheckinError("搜索关键词最多 80 个字符。")
            query = {"search": search, "page": page}
            if following:
                query["followingOnly"] = "true"
            data.update(page=self.read("neighbors", query), following=following)
        if owner:
            data["neighbor"] = self.read(query={"ownerId": owner}, neighbor=True)
        return data

    def manual_batch(self, jobs):
        """执行 N 个已确认动作 jobs，价格单位果果。输出按顺序收到的回执及可能的中止原因。"""
        self.require_open()
        if self.settings["active"] == self.account:
            raise CheckinError("请先暂停全部自动操作。")
        receipts, failure = [], ""
        for job in jobs:
            intent, expected = job["intent"], job["preview"]
            try:
                if receipts:
                    self.refresh()
                view = self.inspect(job["section"], owner=intent.get("owner"))
                current = action_preview(view, intent)
                if current != expected:
                    raise CheckinError("农场状态、库存或报价有变化，请刷新后重新确认。")
                # 手动动作的核对不会被恢复托管的后台线程代为执行。
                result = self.send(current["action"], feature="hand", guard=job, **current["fields"])
                receipts.append(result)
                if not result["succeeded"]:
                    failure = result.get("message") or "站点未确认本次操作成功。"
                    break
            except CheckinError as exc:
                failure = str(exc)
                break
        if failure:
            self.messages.append(failure)
        self.record_status()
        return {"receipts": receipts, "failure": failure, "pending": bool(self.state.get("pending"))}

    def inventory(self, include_stolen=False):
        """分页读取仓库。include_stolen 为是否含邻居收成的无单位布尔值，返回种子批次列表和自种收成分组映射，价格单位为果果。"""
        seeds, groups = [], {}
        page = 1
        while True:
            data = self.read("inventory", {"page": page})
            if int(data["page"]) != page:
                break
            seeds.extend(data["seeds"])
            for group in data.get("produceGroups", []):
                if include_stolen or not group["stolen"]:
                    crop = group["crop"]
                    key = f"{int(crop['unitPrice'])}:{crop['code']}"
                    groups[(key, group["stolen"]) if include_stolen else key] = group
            total = max(int(data["seedTotal"]), int(data.get("produceGroupTotal", 0)))
            if page * 30 >= total:
                break
            page += 1
        return seeds, groups

    def send(self, action, *, feature="", guard=None, credit=None, **fields):
        """提交农场动作。action、feature 为无量纲动作与功能名，guard 为当前条件，credit 为待售数量记录。

        fields 为 OpenAPI 字段映射。返回单个操作回执，价格单位为果果，数量以动作为准。
        """
        if self.state.get("pending"):
            raise CheckinError("上次农场操作待核对。")
        body = json.dumps(
            {
                "operationId": uuid4().hex,
                "version": self.snapshot["version"],
                "action": action,
                "slots": [],
                "itemIds": [],
                **fields,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
        self.state["pending"] = {
            "body": body,
            "submitted": epoch_now(),
            "cost": next((int(c["seedPrice"]) * int(fields["quantity"]) for c in self.snapshot["rules"]["crops"]
                          if c["code"] == fields.get("cropCode")), None) if action == "BuySeeds" else None,
            "feature": feature,
            "guard": guard,
            "credit": credit,
            "mode": self.config["mode"],
            "crop": self.config["crop"],
            "spareCrop": self.spare_crop,
        }
        # 先保存带幂等编号的完整请求，进程退出后也可按原请求核对。
        self.save()
        return self.apply_pending()

    def apply_pending(self, retry=False):
        """提交已保存的请求。retry 为无量纲核对标志，返回单个服务端回执，价格单位为果果。"""
        pending = self.state["pending"]
        try:
            status, result = self.api.request("POST", FARM_ROOT + "commands", body=pending["body"])
        except CheckinError as exc:
            raise CheckinError(f"农场操作待核对。{exc}") from None
        if status == 429:
            self.rate_limited = True
        if (
            status in (408, 409, 429)
            or (status >= 500 and (retry or not not_submitted(status, result)))
            or (retry and status in (401, 403))
            or (status == 200 and (result or {}).get("succeeded") is None)
        ):
            raise CheckinError(f"农场操作待核对。{self.api.reason(status, result)}")
        del self.state["pending"]
        if status != 200:
            self.save()
            raise CheckinError(self.api.reason(status, result))
        command = json.loads(pending["body"])
        action = command["action"]
        self.journal.receipt(command, pending, result)
        if result["succeeded"]:
            if pending["feature"] == "breeding":
                breeding.record(self, action, pending["guard"], result)
            if pending["feature"] == "own":
                if action == "Harvest":
                    self.totals["收获"] += int(result.get("quantity") or 0)
                    for slot in command["slots"]:
                        self.state.get("sparePlots", {}).pop(str(slot), None)
                elif action == "Plant":
                    label = "空地播种" if pending["guard"] else (
                        "订单播种" if pending["mode"] == "orders" else "指定播种"
                    )
                    self.totals[label] += len(command["slots"])
                elif action == "Water":
                    self.totals["浇水"] += len(command["slots"])
                    self.state.setdefault("watered", {}).update(pending["guard"])
                    if retry:
                        self.water_replayed = pending["guard"]
                elif action == "BuySeeds" and result.get("balance") is not None and not retry:
                    self.totals["购种支出"] += max(0, int(self.snapshot["balance"]) - int(result["balance"]))
                elif action == "Sell":
                    self.totals["售出"] += command["quantity"]
                    self.totals["出售收入"] += int(result.get("saleAmount") or command["expectedSale"]["amount"])
            # 失败回执中的余额可能为默认值，不能覆盖最近一次成功结算。
            if result.get("balance") is not None:
                self.snapshot["balance"] = result["balance"]
            credit = pending["credit"]
            if credit:
                sales = self.state.setdefault("sales", {})
                key = credit["key"]
                if credit["change"] == "add":
                    credit["quantity"] += int(result.get("quantity") or 0)
                    sales[key] = {k: credit[k] for k in ("crop", "price", "keep", "quantity")}
                else:
                    sales[key]["quantity"] -= credit["quantity"]
                    if sales[key]["quantity"] <= 0:
                        del sales[key]
        if result.get("caught"):
            cooldown = int(self.snapshot["rules"]["catchCooldownMinutes"]) * 60
            self.state["stealCooldown"] = epoch_now() + self.clock_offset + cooldown
        message = str(result.get("message", "")).replace(self.api.token, "[令牌]")
        if message:
            self.messages.append(message)
        self.save()
        if result["succeeded"] and action == "Plant" and pending["feature"] == "own" and pending["guard"]:
            # 播种回执没有季次。只认本次刚种下并由新快照证实的地块，旧请求重放时不认领其他季次。
            if not retry or not result.get("alreadyProcessed"):
                self.refresh()
                for plot in self.snapshot["plots"]:
                    if (
                        int(plot["slot"]) in command["slots"] and plot.get("seasonId")
                        and (plot.get("crop") or {}).get("code") == pending["guard"]["spareCrop"]
                    ):
                        self.state.setdefault("sparePlots", {})[str(plot["slot"])] = plot["seasonId"]
                self.save()
        return result

    def offer(self, action, slot=None):
        """读取一次手动操作报价。action 为农场动作名，slot 为单个地块编号，返回报价字典或 None。"""
        if action == "FeedDog":
            result = farm_feed_offer(self.snapshot)
        else:
            plot = next((plot for plot in self.snapshot["plots"] if int(plot["slot"]) == slot), None)
            result = farm_land_offer(self.snapshot, plot) if plot else None
        if result:
            result["version"] = str(self.snapshot["version"])
        return result

    def manual(self, expected):
        """执行一次已确认的手动喂食或土地操作。expected 含单笔报价和地块条件，费用单位为果果，无返回值。"""
        self.require_open()
        if self.settings["active"] == self.account:
            raise CheckinError("请先暂停自动托管。")
        current = self.offer(expected["action"], expected.get("slot"))
        if current != expected or current.get("reason"):
            raise CheckinError("操作条件已变化，请刷新农场后重新确认。")
        fields = {"expectedLevel": current["soil"]} if current["action"] == "UpgradeSoil" else {}
        self.send(current["action"], guard=current, slots=[current["slot"]] if "slot" in current else [], **fields)
        self.refresh()

    def sale_quantity(self, sale, groups, reserves):
        """首次提交和重试都保护原库存、订单及本机小馆的预留。"""
        if reserves.get("*"):
            return 0
        group = groups.get(f"{sale['price']}:{sale['crop']}", {})
        current = int(group.get("quantity", 0))
        reserved = int(group.get("reservedQuantity", 0)) + reserves.get(sale["crop"], 0)
        return max(0, min(100, sale["quantity"], current - max(sale["keep"], reserved)))

    def reconcile(self, automatic=False):
        """读取当前条件后核对原请求。automatic 为无量纲后台标志，返回是否可继续的布尔值。"""
        pending = self.state.get("pending")
        if not pending:
            return True
        self.require_open()
        body, guard = json.loads(pending["body"]), pending["guard"]
        feature, action = pending["feature"], body["action"]
        if automatic and (
            (
                feature == "own"
                and (self.config["mode"], self.config["crop"], self.spare_crop)
                != (pending["mode"], pending["crop"], pending.get("spareCrop", ""))
            )
            or (feature in {"feed", "steal"} and not self.config[feature])
        ):
            self.messages.append("有待核对的操作，请在果果农场页核对。")
            return False

        if feature == "hand":
            if automatic:
                self.messages.append("请先手动核对上次操作。")
                return False
            # 重新核对只允许原单原条件，地块换季后不能继续操作新作物。
            intent = guard["intent"]
            view = self.inspect(guard["section"], owner=intent.get("owner"))
            try:
                same = action_preview(view, intent) == guard["preview"]
            except CheckinError:
                same = False
            if not same:
                del self.state["pending"]
                self.messages.append("农场状态已变化，未重送请求。请在操作记录核对结果。")
                self.save()
                return False
            self.apply_pending(retry=True)
            self.refresh()
            return True
        same = True
        if feature == "breeding":
            same = breeding.can_replay(self, body, guard, next_day(farm_time(self.snapshot["serverUtc"])), automatic)
            if not same and automatic:
                self.messages.append("育种条件已变化，未重送请求，请在农场核对上次操作。")
                return False
        elif not feature or feature == "feed":
            same = self.offer(action, guard.get("slot")) == guard
        elif action == "Water":
            current = self.water_candidates()
            same = all(current.get(slot) == stamp for slot, stamp in guard.items())
        elif action == "Harvest":
            # 已清空的原地块可以核对回执，进入新一季的地块不能再次提交旧操作。
            same = all(
                plot["seasonId"] in (None, guard[str(plot["slot"])])
                for plot in self.snapshot["plots"]
                if str(plot["slot"]) in guard
            )
        elif action == "Steal":
            neighbor = self.read(query={"ownerId": body["targetUserId"]}, neighbor=True)
            same = bool(
                neighbor
                and body.get("itemId") == guard
                and any(
                    int(plot["slot"]) == body["slots"][0]
                    and plot["seasonId"] == guard
                    and not steal_reason(neighbor, plot)
                    for plot in neighbor["plots"]
                )
            )
        elif action == "Sell":
            _, groups = self.inventory()
            credit = pending["credit"]
            sale = self.state["sales"][credit["key"]]
            scope = sale_scope(self.config)
            same = bool(scope and credit["key"] == f"{sale_prefix(scope)}{sale['price']}:{sale['crop']}"
                        and self.sale_quantity(sale, groups, bistro_store.protected(self.api, "仓库")) >= body["quantity"])
            if not same:
                sale["quantity"] = max(0, sale["quantity"] - body["quantity"])
                if not sale["quantity"]:
                    del self.state["sales"][credit["key"]]
        if same and automatic and not feature:
            self.messages.append("有待核对的手动操作，请在果果农场页核对。")
            return False
        if same:
            self.apply_pending(retry=True)
            self.refresh()
        else:
            del self.state["pending"]
            self.messages.append("服务器状态已变化，请查看当前农场结果。")
            self.save()
        return True

    def water_candidates(self):
        now = farm_time(self.snapshot["serverUtc"])
        previous = self.state.get("watered", {})
        candidates = {}
        for plot in self.snapshot["plots"]:
            if waterable(plot, now):
                slot = str(plot["slot"])
                stamp = [plot["seasonId"], int(plot["waterCount"])]
                replayed = self.water_replayed.get(slot)
                if previous.get(slot) != stamp and (not replayed or replayed[0] != plot["seasonId"]):
                    candidates[slot] = stamp
        return candidates

    def auto_water(self):
        """每次巡查批量浇一次。使用种植季和次数识别旧快照，浇完重读提前后的成熟时间。"""
        candidates = self.water_candidates()
        if candidates:
            result = self.send("Water", feature="own", guard=candidates, slots=list(map(int, candidates)))
            if result["succeeded"]:
                self.refresh()
            elif not result.get("message"):
                self.messages.append("浇水未成功，下轮重新检查。")

    def harvest(self):
        """按可售范围和单价分开收获，只为已启用出售的自家新收成记账。"""
        scope = sale_scope(self.config)
        now = farm_time(self.snapshot["serverUtc"])
        tracked = self.state.get("sparePlots", {})
        if tracked:
            tracked = self.state["sparePlots"] = {
                str(p["slot"]): p["seasonId"] for p in self.snapshot["plots"]
                if p.get("seasonId") and tracked.get(str(p["slot"])) == p["seasonId"]
            }
        ready = [
            plot
            for plot in self.snapshot["plots"]
            if plot["unlocked"] and plot["crop"] and plot["matureUtc"] and farm_time(plot["matureUtc"]) <= now
        ]
        if not ready:
            return
        groups = defaultdict(list)
        for plot in ready:
            crop = plot["crop"]
            sale = scope in ("off", "orders") or scope == "crop" and crop["code"] == self.config["crop"]
            if scope == "spare" and crop["code"] == self.spare_crop:
                sale = bool(plot.get("seasonId")) and tracked.get(str(plot["slot"])) == plot["seasonId"]
            key = (crop["code"], int(crop["unitPrice"])) if sale else None
            groups[key].append(plot)
        _, inventory = self.inventory() if any(key is not None for key in groups) else ([], {})
        before_goldens = [r.copy() for r in self.snapshot["goldens"]] if self.snapshot.get("goldens") is not None else None
        harvested = set()
        for sale_key, plots in groups.items():
            credit = None
            if sale_key:
                crop, price = sale_key
                key = f"{price}:{crop}"
                before = int(inventory.get(key, {}).get("quantity", 0))
                key = sale_prefix(scope) + key
                old = self.state.get("sales", {}).get(key, {})
                quantity = min(old.get("quantity", 0), max(0, before - old.get("keep", 0)))
                # 只售本模式确认收到的作物，保留该分组原有库存。
                credit = {
                    "change": "add",
                    "key": key,
                    "crop": crop,
                    "price": price,
                    "keep": before - quantity,
                    "quantity": quantity,
                }
            codes = {p["crop"]["code"] for p in plots}
            result = self.send(
                "Harvest",
                feature="own",
                credit=credit,
                guard={str(plot["slot"]): plot["seasonId"] for plot in plots},
                slots=[int(plot["slot"]) for plot in plots],
            )
            if result and result.get("succeeded") and not result.get("alreadyProcessed"):
                harvested.update(codes)
        self.refresh()
        # 只比较本轮已确认收获前后的自家收藏。统计异常不影响订单、补种或售卖。
        try:
            changes = goldens.increments(before_goldens, self.snapshot.get("goldens"), harvested)
            if changes:
                self.messages.append("黄金收获 · " + "、".join(f"{v['name']} × {v['quantity']}" for v in changes))
                self.state["goldenEvent"] = dict(at=epoch_now(), items=changes,
                    binding=identity_key(self.api.origin, self.api.token))
        except (KeyError, TypeError, ValueError, AttributeError):
            self.journal.failed = True

    def sell(self):
        """按来源隔离可售额度，订单交付后重读库存与预留量。"""
        scope = sale_scope(self.config)
        if not scope:
            return
        prefix = sale_prefix(scope)
        sales = self.state.get("sales", {})
        eligible = [
            (key, sale) for key, sale in sales.items()
            if key == f"{prefix}{sale['price']}:{sale['crop']}"
            and (scope != "crop" or sale["crop"] == self.config["crop"])
            and (scope != "spare" or sale["crop"] == self.spare_crop)
        ]
        if not eligible:
            return
        reserves = bistro_store.protected(self.api, "仓库")
        if reserves.get("*"):
            return
        _, groups = self.inventory()
        for key, sale in eligible:
            group = groups.get(key.removeprefix(prefix), {})
            sale["quantity"] = min(sale["quantity"], max(0, int(group.get("quantity", 0)) - sale["keep"]))
            if not sale["quantity"]:
                del sales[key]
                continue
            while (quantity := self.sale_quantity(sale, groups, reserves)) > 0:
                result = self.send(
                    "Sell",
                    feature="own",
                    credit={"key": key, "quantity": quantity, "change": "subtract"},
                    saleGroup={
                        "cropCode": sale["crop"],
                        "unitPrice": sale["price"],
                        "stolen": False,
                        "all": False,
                    },
                    expectedSale={"quantity": quantity, "amount": quantity * sale["price"]},
                    preserveOrderProduce=True,
                    quantity=quantity,
                )
                if not result["succeeded"]:
                    break
                group["quantity"] = int(group["quantity"]) - quantity

    def can_plant(self, crop):
        """判断作物解锁情况。crop 为单条作物规则，返回无量纲布尔值。"""
        return crop["enabled"] and int(crop["requiredLevel"]) <= int(self.snapshot["level"])

    def can_buy(self, crop):
        """判断作物是否可在商店购买。crop 为单条作物规则，返回无量纲布尔值。"""
        return self.snapshot["rules"]["purchasesEnabled"] and not (crop["orderOnly"] or crop.get("shopGift"))

    def planting_stock(self):
        """接单可行性与实际播种使用相同的原种预留规则。"""
        seeds, _ = self.inventory()
        return breeding.plantable(seeds, self.config, self.snapshot.get("breedingRoom"), self.snapshot["version"])

    def order_needs(self):
        """逐单交付、接下所有可完成的委托，返回按接单时间排序的（作物规则，缺少个数）序列。无输入。"""
        self.orders_ready = False
        board = self.read("orders")
        if not board["enabled"]:
            self.messages.append("当前农场订单板未开放。")
            return []
        if board["needsRefresh"]:
            prepared = self.send("PrepareOrders", feature="own", version=board["version"])
            if not prepared["succeeded"]:
                self.messages.append("生成今日订单未成功，仅处理已接委托。")
            board = self.read("orders")

        # 只处理本轮已见的委托。同一单可先接受再交付，站点回传旧快照时也不会重复发单。
        eligible = {o["id"] for o in board["items"]}
        tried = set()
        stocked = None
        accepted = delivered = 0
        for _ in range(len(eligible) * 2):
            active = [o for o in board["items"] if o["acceptedUtc"] and not o["completedUtc"]]
            active.sort(key=lambda o: (farm_time(o["acceptedUtc"]), int(o["slot"])))
            action = "DeliverOrder"
            target = next(
                (
                    o
                    for o in active
                    if o["id"] in eligible and o["canDeliver"] and (action, o["id"]) not in tried
                ),
                None,
            )
            if target is None:
                action = "AcceptOrder"
                offers = [
                    o
                    for o in board["items"]
                    if o["id"] in eligible
                    and not o["acceptedUtc"]
                    and not o["completedUtc"]
                    and o["status"].lower() == "available"
                    and (action, o["id"]) not in tried
                ]
                if not offers or board["needsRefresh"]:
                    break
                # 预留其他已接订单的库存和预计收成，避免重复把同一批作物算给不同订单。
                demand = Counter()
                for o in active:
                    for item in o["items"]:
                        demand[item["crop"]["code"]] += int(item["quantity"])
                growing = growing_yields(self.snapshot)
                options = []
                for offer in offers:
                    missing = [
                        i["crop"]
                        for i in offer["items"]
                        if int(i["owned"]) + growing[i["crop"]["code"]]
                        < demand[i["crop"]["code"]] + int(i["quantity"])
                    ]
                    if missing and stocked is None:
                        seeds = self.planting_stock()
                        stocked = {b["crop"]["code"] for b in seeds if int(b["quantity"]) > 0}
                    if all(
                        self.can_plant(c)
                        and (
                            c["code"] in stocked
                            or (self.can_buy(c) and int(c["seedPrice"]) <= int(self.snapshot["balance"]))
                        )
                        for c in missing
                    ):
                        options.append((len(missing), int(offer["slot"]), offer))
                if not options:
                    self.messages.append("剩余委托所需种子尚未解锁或暂时无法取得。")
                    break
                target = min(options, key=lambda x: x[:2])[2]
            tried.add((action, target["id"]))
            result = self.send(action, feature="own", version=board["version"], itemId=target["id"])
            if result["succeeded"]:
                if action == "DeliverOrder":
                    delivered += 1
                    self.refresh()
                    stocked = None  # 交付可能奖励种子，也可能提升农场等级。
                else:
                    accepted += 1
            board = self.read("orders")

        self.wake(farm_time(board["nextRefreshUtc"]), "订单刷新")
        self.orders_ready = not board["needsRefresh"]
        if self.spare_crop and self.orders_ready:
            self.reserve = order_reserve(self.snapshot, board)
        active = sorted(
            (o for o in board["items"] if o["acceptedUtc"] and not o["completedUtc"]),
            key=lambda o: (farm_time(o["acceptedUtc"]), int(o["slot"])),
        )
        self.messages.insert(0, f"订单已接 {accepted} 单，已交付 {delivered} 单，进行中 {len(active)} 单。")
        self.demand = order_demand({"items": active})
        self.journal.plan = order_plan(self.snapshot, board, self.state.get("sparePlots", {}))
        missing = self.demand - growing_yields(self.snapshot)
        crops = {i["crop"]["code"]: i["crop"] for o in active for i in o["items"]}
        return [(crops[code], qty) for code, qty in missing.items()]

    def planting_slots(self, crop, plots, count, need, tutorial=False):
        """选择播种地块。crop 为作物规则，plots 为可用地块，count 为种子包数，need 为缺少的作物个数。

        tutorial 表示新手种子。返回（地块编号列表，预计作物个数）。
        """
        rules = self.snapshot["rules"]
        soils = {int(item["level"]): int(item["yieldPercent"]) for item in rules["soils"]}
        base = int(rules["tutorialYield"] if tutorial else crop["yield"])
        cap = int(crop["maxRewardYield"])
        slots, total = [], 0
        for plot in plots[:count]:
            estimate = base * (100 + soils.get(int(plot["soilLevel"]), 0)) // 100
            total += min(estimate, cap) if cap else estimate
            slots.append(int(plot["slot"]))
            if need is not None and total >= need:
                break
        return slots, total

    def plant(self, needs, *, spare=False):
        """优先用库存种子。返回是否已满足全部订单缺口，失败时保留空地供下轮重试。"""
        free = [plot for plot in self.snapshot["plots"] if plot["unlocked"] and not plot["crop"]]
        if spare:
            plan = order_allocation(self.snapshot, self.demand, self.state.get("sparePlots", {}), self.reserve)
            self.journal.plan = plan
            if plan["missing"]:
                self.messages.append("在田净收成还不足以完成已接订单，暂不补种。")
                return False
            self.messages.append(
                f"下一批三单预计需要 {self.reserve} 块，订单在种 {plan['growing']} 块，"
                f"当前空地 {len(free)} 块，实际预留 {plan['reserved']} 块，可补种 {len(plan['slots'])} 块。"
            )
            free = [p for p in free if p["slot"] in plan["slots"]]
        if not free or not needs:
            return not needs
        seeds = self.planting_stock()
        complete = True
        guard = {"spareCrop": self.spare_crop} if spare else None
        for crop, need in needs:
            if not free:
                return False
            if not self.can_plant(crop):
                self.messages.append(f"{crop['name']}当前尚未解锁。")
                complete = False
                continue
            code = crop["code"]
            batches = [
                batch for batch in seeds if batch["crop"]["code"] == code and int(batch["quantity"]) > 0
            ]
            blocked = False
            for batch in batches:
                if not free or (need is not None and need <= 0):
                    break
                slots, estimate = self.planting_slots(
                    batch["crop"], free, int(batch["quantity"]), need, batch["tutorial"]
                )
                planted = self.send("Plant", feature="own", guard=guard, itemId=batch["id"], slots=slots)
                if not planted["succeeded"]:
                    blocked = True
                    complete = False
                    break
                free = free[len(slots) :]
                if need is not None:
                    need -= estimate
            if not free or blocked or (need is not None and need <= 0):
                if need is not None and need > 0:
                    complete = False
                continue
            if not self.can_buy(crop):
                self.messages.append(f"{crop['name']}当前种子不足。")
                complete = False
                continue
            price = int(crop["seedPrice"])
            affordable = int(self.snapshot["balance"]) // price if price else len(free)
            slots, estimate = self.planting_slots(crop, free, affordable, need)
            if not slots:
                self.messages.append(f"果果余额不足以购买{crop['name']}种子。")
                complete = False
                continue
            purchased = self.send("BuySeeds", feature="own", cropCode=code, quantity=len(slots))
            if not purchased["succeeded"]:
                complete = False
                continue
            batch_id = purchased.get("seedBatchId")
            if not batch_id:
                fresh = self.planting_stock()
                batch_id = next(
                    (
                        batch["id"]
                        for batch in fresh
                        if batch["crop"]["code"] == code and int(batch["quantity"]) >= len(slots)
                    ),
                    None,
                )
            if batch_id and self.send("Plant", feature="own", guard=guard, itemId=batch_id, slots=slots)["succeeded"]:
                free = free[len(slots) :]
                if need is not None and estimate < need:
                    complete = False
                if free and len(slots) == affordable and (need is None or estimate < need):
                    self.messages.append(f"果果余额不足，{crop['name']}仅补种了 {len(slots)} 块。")
            else:
                complete = False
        return complete

    def own_crops(self):
        """按当前模式收获并完成交付或出售，再播种。无输入，无返回值。"""
        self.harvest()
        if self.config["mode"] == "off":
            if sale_scope(self.config):
                self.sell()
            return
        if self.config["mode"] == "orders":
            needs = self.order_needs()
            if self.orders_ready and sale_scope(self.config):
                self.sell()
            complete = self.plant(needs)
            if self.spare_crop and self.orders_ready and complete:
                # 订单刚用过的地块和种子批次均不能重复使用，尤其是两个用途选了同一种作物时。
                if needs:
                    self.refresh()
                crop = next((c for c in self.snapshot["rules"]["crops"] if c["code"] == self.spare_crop), None)
                if crop:
                    self.plant([(crop, None)], spare=True)
                else:
                    self.messages.append("空地作物不可用，请重新选择。")
        else:
            if sale_scope(self.config):
                self.sell()
            needs = [
                (crop, None)
                for crop in self.snapshot["rules"]["crops"]
                if crop["code"] == self.config["crop"]
            ]
            self.plant(needs)
        self.refresh()

    def wake(self, when, reason):
        if when:
            self.wake_times.append((when, reason))

    def auto_breeding(self):
        breeding.run(self, next_day(farm_time(self.snapshot["serverUtc"])))

    def breeding_due(self, now):
        job = (self.snapshot.get("breedingRoom") or {}).get("job")
        return bool(breeding.plan(self.config) and job and farm_time(job["readyUtc"]) <= now)

    def auto_feed(self):
        """看门狗的守护期结束后购粮喂食一次。无输入，无返回值。"""
        offer = self.offer("FeedDog")
        until = farm_time(offer["until"])
        if until > farm_time(self.snapshot["serverUtc"]):
            self.wake(until, "看门狗守护到期")
        elif offer["reason"]:
            self.messages.append(offer["reason"])
        else:
            self.send("FeedDog", feature="feed", guard=offer)
            self.refresh()
            self.wake(farm_time(self.snapshot["dogFedUntilUtc"]), "看门狗守护到期")

    def reset_visits(self):
        """立即检查或重新启用采摘时忽略旧的巡查时间，保留服务端冷却和待核对请求。无输入，无返回值。"""
        self.state.update(scanAt=0, neighborPage=1, neighborChecks={}, scanStart=epoch_now())
        for owner in self.state.get("neighbors", {}):
            self.state["neighbors"][owner] = 0

    def observe_own(self):
        """只读复查和完整巡查都保留同一轮最终快照，包含已耗尽的浇水空间。"""
        watch = self.state.get("cropWatch") or {}
        s = self.snapshot
        now = farm_time(s["serverUtc"])
        self.journal.visits["self"] = {}
        for p in s["plots"]:
            if not p.get("crop") or not p["unlocked"]:
                continue
            season = p.get("seasonId") or p.get("plantedUtc")
            mature = farm_time(p.get("matureUtc"))
            checks = watch.get("checks", []) if watch.get("season") == [str(p["slot"]), season] else []
            reason = "尚未到期" if mature > now else "已到期" if mature else "缺少成熟时间"
            self.journal.observe("self", dict(own=True, owner="自家", slot=p["slot"], season=season,
                name=p["crop"]["name"], mature=mature, advance=water_advance(p, s["rules"]) if mature > now else 0,
                checks=checks, protected=farm_time(p.get("protectedUntilUtc")), available=mature+2 if mature else 0,
                reason=reason, at=epoch_now()))

    def neighbor_due(self, neighbor, now, attempted):
        """同一份候选时刻用于唤醒和巡查明细。绝对复查点不随每次访问递归拆分。"""
        times = []
        rules = neighbor.get("rules") or self.snapshot["rules"]
        fixed = max(farm_time(neighbor.get("protectionUntilUtc")), farm_time(self.snapshot.get("protectionUntilUtc")))
        owner = neighbor["ownerId"]
        self.journal.visits.setdefault(str(owner), {})
        for plot in neighbor["plots"]:
            if not plot["crop"] or not plot["unlocked"]:
                continue
            maturity = farm_time(plot.get("matureUtc"))
            protected = farm_time(plot.get("protectedUntilUtc"))
            if not protected and maturity > now:
                protected = maturity + int(rules.get("matureProtectionMinutes") or 0) * 60
            protected = max(protected, fixed)
            visited = bool(plot["attempted"] or int(plot["slot"]) in attempted)
            available = max(maturity + 2, protected) if maturity and plot.get("seasonId") and not visited else 0
            advance = water_advance(plot, rules) if maturity > now else 0
            checks = []
            if available > now:
                times.append((available, False))
                if advance > 0:
                    first = max(fixed, maturity - advance + 2)
                    second = max(fixed, maturity - advance / 2 + 2)
                    if now < first <= available - 300:
                        checks.append(first)
                    if second >= first + 300 and now < second <= available - 300:
                        checks.append(second)
                    times.extend((t, True) for t in checks)
            guarded = bool(maturity and maturity <= now < protected)
            if visited:
                reason = "本季已尝试"
            elif not plot.get("seasonId") or not maturity:
                reason = "缺少季次或成熟时间"
            elif maturity > now:
                reason = "尚未到期"
            elif guarded:
                reason = "保护中"
            else:
                reason = steal_reason(neighbor, plot) or "可采摘"
            self.journal.observe(owner, dict(own=False, owner=neighbor.get("ownerName") or "邻居",
                slot=plot["slot"], season=plot.get("seasonId"), name=plot["crop"]["name"], mature=maturity,
                advance=advance, protected=protected, checks=checks, available=available, reason=reason,
                at=epoch_now(), 保护中=guarded, 已尝试=bool(plot["attempted"]), 已被摘=int(plot.get("stolen") or 0) > 0))
        due, probe = min(times, default=(next_day(now), False))
        owner = neighbor["ownerId"]
        checks = self.state.setdefault("neighborChecks", {})
        if probe:
            checks[owner] = due
        else:
            checks.pop(owner, None)
        return due

    def neighbor_harvest(self):
        """按服务端成熟及保护时间复查邻居，逐次核对本季、资格、次数、价值和冷却。无输入，无返回值。"""
        rules = self.snapshot["rules"]
        now = epoch_now() + self.clock_offset
        if not rules["theftEnabled"] or int(self.snapshot["level"]) < int(rules["theftMinLevel"]):
            self.messages.append("邻居采摘未开放或农场等级不足。")
            return
        if self.state.get("stealCooldown", 0) > now:
            self.wake(self.state["stealCooldown"], "邻居采摘冷却结束")
            self.messages.append("邻居采摘仍在冷却，结束后复查。")
            return
        remaining = int(rules["theftDailyAttempts"]) - int(self.snapshot["dailyTheftAttempts"])
        value_left = int(rules["theftDailyValue"]) - int(self.snapshot["dailyTheftValue"])
        if remaining <= 0 or value_left <= 0:
            self.wake(next_day(now), "采摘额度重置")
            self.messages.append("今日采摘次数或价值已达上限。")
            return
        targets = self.state.setdefault("neighbors", {})
        scan_at = self.state.get("scanAt", 0)
        mature = set()
        if scan_at <= now:
            page = self.read("neighbors", {"page": self.state.get("neighborPage", 1)})
            for item in page["items"]:
                owner = item["userId"]
                if owner == self.snapshot["ownerId"]:
                    continue
                if int(item["matureCount"]) > 0:
                    # 浇水可能提前成熟。目录若已有成熟地块，应覆盖缓存的预计时间。
                    mature.add(owner)
                    targets[owner] = min(targets.get(owner, now), now)
                else:
                    targets.setdefault(owner, now)
            current_page, pages, _ = page_info(page, 20)
            last = current_page >= pages
            self.state["neighborPage"] = 1 if last else current_page + 1
            # 仅未读完的目录分批续查，完整读完后等到次日或手动刷新。
            scan_at = self.state["scanAt"] = next_day(now) if last else now + 90
        deadline = monotonic() + 35
        visits = picked = 0
        skipped = Counter()
        # 兼顾刚成熟的邻居和已排队较久的下一页邻居，避免某一页长期占满扫描名额。
        due = [owner for owner in targets if targets[owner] <= now]
        due.sort(key=lambda owner: (targets[owner] > now - 60, owner not in mature, targets[owner]))
        for owner in due[:20]:
            if monotonic() >= deadline or remaining <= 0 or value_left <= 0:
                break
            attempted = set()
            visits += 1
            while True:
                neighbor = self.read(query={"ownerId": owner}, neighbor=True)
                if (
                    not neighbor
                    or not neighbor["opened"]
                    or neighbor["isOwner"]
                    or neighbor["ownerId"] != owner
                ):
                    del targets[owner]
                    self.state.get("neighborChecks", {}).pop(owner, None)
                    break
                current = farm_time(neighbor["serverUtc"])
                targets[owner] = self.neighbor_due(neighbor, current, attempted)
                target = None
                for plot in neighbor["plots"]:
                    if not plot["crop"] or int(plot["slot"]) in attempted:
                        continue
                    reason = steal_reason(neighbor, plot)
                    if not reason:
                        target = plot
                        break
                    if plot["matureUtc"] and farm_time(plot["matureUtc"]) <= current:
                        skipped[reason] += 1
                if not target or monotonic() >= deadline or remaining <= 0 or value_left <= 0:
                    break
                result = self.send(
                    "Steal", feature="steal", guard=target["seasonId"], **steal_fields(neighbor, target)
                )
                entry = self.journal.visits[str(owner)][target["slot"]]
                entry.update(outcome=True, checks=[], available=0,
                             reason="看门狗拦截 · 冷却中" if result.get("caught") else
                             f"采摘成功 {result.get('quantity') or 0} 个" if result["succeeded"] else "采摘未成功")
                attempted.add(int(target["slot"]))
                targets[owner] = self.neighbor_due(neighbor, current, attempted)
                remaining -= 1
                if result.get("caught"):
                    self.wake(self.state["stealCooldown"], "邻居采摘冷却结束")
                    self.messages.insert(0, "本次采摘被看门狗拦截，已暂停至冷却结束。")
                    if not result["succeeded"]:
                        self.refresh()  # 有可能被扣费，只取自家快照中的实际余额。
                    return
                if not result["succeeded"]:
                    skipped[(result.get("message") or "站点未确认采摘成功。").replace(self.api.token, "[令牌]")] += 1
                    break
                picked += 1
                value_left -= int(result.get("quantity", 0)) * int(target["crop"]["unitPrice"])
                if remaining <= 0 or value_left <= 0 or len(attempted) >= int(rules["theftPerFarmAttempts"]):
                    break
        if remaining <= 0 or value_left <= 0:
            self.wake(next_day(now), "采摘额度重置")
        else:
            self.wake(scan_at, "邻居目录更新")
            for owner, due_at in targets.items():
                if due_at <= now:
                    self.wake(now + 90, "继续巡查剩余邻居")
                else:
                    probe = self.state.get("neighborChecks", {}).get(owner) == due_at
                    self.wake(due_at, "复查邻居浇水和成熟时间" if probe else "邻居作物成熟或保护结束")
        detail = f"巡查 {visits} 户，采摘 {picked} 块。"
        if not picked and skipped:
            detail += skipped.most_common(1)[0][0]
        elif not visits:
            detail = "尚未到邻居复查时间。" if targets else "暂无可访问邻居。"
        self.messages.insert(0, detail)

    def record_status(self):
        """只保存最近一轮，摘要后附各笔回执，详情窗口可查看全文。"""
        units = {"收获": "个", "售出": "个", "出售收入": "果果", "购种支出": "果果",
                 "育种支出": "果果", "开始育种": "次", "育种领取": "次", "新增种子": "颗"}
        summary = " · ".join(f"{k} {n} {units.get(k, '块')}" for k, n in self.totals.items() if n)
        if self.messages or summary:
            self.state["status"] = "\n".join(filter(None, [summary, *self.messages]))
        self.save()

    def next_crop(self):
        return min((p for p in self.snapshot["plots"] if p["unlocked"] and p["crop"]),
                   key=lambda p: (farm_time(p.get("matureUtc")), int(p["slot"])), default=None)

    def crop_checks(self, maturity):
        """预留最多两次复查。尚可浇水的其他地块也可能比当前最早的一块更早成熟。"""
        now = farm_time(self.snapshot["serverUtc"])
        duration = maturity - now
        count = min(2, max(0, int(duration // 300) - 1))
        if not count:
            return []
        checks = [now + duration * i / (count + 1) for i in range(1, count + 1)]
        rules = self.snapshot["rules"]
        growing = [p for p in self.snapshot["plots"] if waterable(p, now)]
        if not growing:
            return []
        earliest = min(farm_time(p["matureUtc"]) - water_advance(p, rules) + 2 for p in growing)
        guard = max(now + 300, earliest)
        if guard > maturity - 300:
            return checks
        if count == 1:
            return [guard]
        if guard < checks[0] + 300:
            return [guard, max(guard + 300, checks[1])] if guard + 300 <= maturity - 300 else [guard]
        return [checks[0], guard]

    def plan_next(self, plot, other, *, checked=False):
        """以服务器时间比较各事件。中间复查只消耗已有时间点，不递归拆分剩余时长。"""
        local_now = epoch_now()
        now = local_now + self.clock_offset
        candidates = [(other[0], other[1], False)] if other else []
        previous = self.state.get("cropWatch") or {}
        watch = None
        if plot:
            maturity = farm_time(plot.get("matureUtc"))
            name = f"{plot['slot']} 号地{plot['crop']['name']}"
            season = [str(plot["slot"]), plot.get("seasonId") or plot.get("plantedUtc")]
            candidates.append((maturity + 2, name + "成熟", False))
            if previous.get("season") == season:
                checks = previous["checks"] if any(waterable(p, now) for p in self.snapshot["plots"]) else []
                # 实际执行可能比计划晚，越过的检查点一起跳过。
                if checked:
                    checks = checks[1:]
                checks = [t for t in checks if now + 300 <= t <= maturity - 300]
            else:
                checks = self.crop_checks(maturity)
            watch = dict(season=season, checks=checks, other=other, matureUtc=plot["matureUtc"])
            if checks:
                candidates.append((checks[0], "复查" + name + "成熟时间", True))
        when, reason, probe = min(candidates, default=(next_day(now), "无待成熟作物，次日检查", False))
        if when <= now - 2:
            retry_farm(self.state, f"{reason}，复查状态")
            return
        self.state.update(lastRun=local_now, lastProbe=local_now if checked else 0, failures=0,
                          clockOffset=self.clock_offset,
                          cropWatch=watch, maturesAt=maturity - self.clock_offset if plot else 0,
                          nextRun=max(local_now + 1, when - self.clock_offset), nextReason=reason, probe=probe)

    def check_maturity(self):
        """构造 Farm 时已读取自家快照。未成熟且没有其他到期工作时不再查询或发命令。"""
        watch = self.state.get("cropWatch")
        if not self.state.get("probe") or not watch or self.state.get("pending"):
            return False
        self.require_open()
        now = farm_time(self.snapshot["serverUtc"])
        plot, other = self.next_crop(), watch["other"]
        if not plot or farm_time(plot.get("matureUtc")) <= now or (other and other[0] <= now) or self.breeding_due(now):
            return False
        self.plan_next(plot, other, checked=True)
        self.save()
        return True

    def run(self, *, scheduled=False):
        """仅邻居事件到期时，跳过未到期的订单、种植和喂食。"""
        self.wake_times.clear()
        self.state["clockOffset"] = self.clock_offset
        failed = False
        actions = []
        now = farm_time(self.snapshot["serverUtc"])
        own = self.state.get("ownWake")
        crop = self.next_crop()
        visit_only = (scheduled and self.config["steal"] and not self.state.get("pending")
                      and not self.breeding_due(now)
                      and not self.state.get("failures") and 0 < self.state.get("nextNeighbor", 0) <= now
                      and (not own or own[0] > now) and (not crop or farm_time(crop["matureUtc"]) > now))
        if visit_only:
            self.journal.kind = "邻居复查"
            if own:
                self.wake(*own)
        else:
            self.state["ownEvents"] = []
            actions.extend((self.own_crops, self.auto_water))
            if self.config["feed"]:
                actions.append(self.auto_feed)
            if breeding.plan(self.config):
                actions.append(self.auto_breeding)
        if self.config["steal"]:
            actions.append(self.neighbor_harvest)
        try:
            self.require_open()
            self.water_replayed = {}
            allowed = self.reconcile(automatic=True)
            for action in actions if allowed else ():
                try:
                    if action == self.neighbor_harvest:
                        self.state["ownWake"] = min(self.wake_times, default=None)
                        if not visit_only:
                            self.state["ownEvents"] = list(self.wake_times)
                        start = len(self.wake_times)
                        action()
                        self.state["nextNeighbor"] = min((t for t, _ in self.wake_times[start:]), default=0)
                    else:
                        action()
                except CheckinError as exc:
                    failed = True
                    self.messages.append(str(exc))
                    if self.state.get("pending") or self.rate_limited:
                        break
        except CheckinError as exc:
            failed = True
            self.messages.append(str(exc))
        if not self.config["steal"]:
            self.state["ownEvents"] = list(self.wake_times)
        plot = self.next_crop()
        if plot and not plot.get("matureUtc"):
            failed = True
            self.messages.append(f"{plot['slot']} 号地缺少成熟时间，稍后重试。")
        if self.rate_limited or self.state.get("pending") or failed:
            reason = "限流后重试" if self.rate_limited else "核对上次操作" if self.state.get("pending") else "异常后重试"
            delay = getattr(self.api, "retry_after", 0)
            retry_farm(self.state, reason, delay if isinstance(delay, int) else 0)
        else:
            self.plan_next(plot, min(self.wake_times, default=None))
        if not self.messages:
            self.messages.append("本轮检查完成。")
        self.record_status()


def run_farm_worker():
    """计划任务每次仅执行一轮，在互斥锁内重新核对到期时间。"""
    operate_farm("_farm-run")


def arm_farm(scheduler, settings):
    """调度失败向 Windows 报错以触发有限重试，同时保留最新的业务状态。"""
    state = settings["accounts"][settings["active"]]
    try:
        scheduler.register_farm(state["nextRun"])
    except CheckinError as exc:
        state.update(armed=False, status=f"{state.get('status', '')}\n后台任务登记失败。{exc}")
        save_farm_settings(settings)
        raise
    state["armed"] = True
    save_farm_settings(settings)


def operate_farm(command, *, account=None, config=None, expected=None, jobs=None, **view):
    """执行农场命令。command 为动作名，account 为账号摘要，config 为设置，expected 为含果果价格的手动报价。

    jobs 为 N 个已确认手动动作，view 为页面查询映射，无单位。返回界面状态字典，后台任务无返回值。
    """
    worker = command == "_farm-run"
    with farm_lock(12000 if worker else 45000 if command in {"farm-pause", "farm-pause-breeding"} else 0):
        settings = load_farm_settings()
        active = settings["active"]
        accounts = settings["accounts"]
        scheduler = WindowsScheduler()
        if worker:
            if active is None:
                return None
            if accounts[active].get("nextRun", 0) > epoch_now():
                if not accounts[active].get("armed"):
                    arm_farm(scheduler, settings)
                return None
        if command == "farm-pause":
            if active == account:
                settings["active"] = None
                accounts[active].update(nextRun=0, status="手动模式，全部自动操作已暂停。")
                save_farm_settings(settings)
                scheduler.remove_task(FARM_TASK)
            return {"paused": True}
        if command == "farm-pause-breeding":
            state = accounts.get(account, {})
            options = breeding.plan(state.get("config", {}))
            if options:
                options["enabled"] = False
                state["ownEvents"] = [event for event in state.get("ownEvents", []) if "育种" not in event[1]]
                if "育种" in state.get("nextReason", ""):
                    state["nextReason"] = "育种已暂停，重新检查农场"
                save_farm_settings(settings)
            return {"status": "已暂停育种托管，其他农场设置不变。"}
        if command == "farm-resume":
            config = accounts.get(account, {}).get("config")
            if not farm_enabled(config):
                raise CheckinError("请先选择托管模式或自动操作。")
            command = "farm-settings"
        if command == "farm-settings" and not farm_enabled(config):
            raise CheckinError("请选择有效的农场托管模式。")
        api = farm = None
        journal = FarmJournal()
        try:
            api = HolaApi(origin_setting(), module="farm")
            if worker and api.origin != accounts[active]["origin"]:
                raise CheckinError("站点已切换，请在当前农场重新保存自动设置。")
            api.request_observer = journal.request
            if worker:
                journal.account = active
                journal.kind = "定时巡查"
            farm = Farm(api, settings, journal)
            if worker and farm.account != active:
                journal.kind = ""
                raise CheckinError("Hola 账号已切换，请在当前农场重新保存自动设置。")
            if account and farm.account != account:
                raise CheckinError("当前账号已变化，请重新读取果果农场。")
            if command == "farm-view":
                return farm.inspect(**view)
            if command == "farm-options":
                return farm.inspect("options")
            if command == "farm-action":
                return farm.manual_batch(jobs)
            if worker or command == "farm-once":
                if active != farm.account or not farm_enabled(farm.state.get("config")):
                    raise CheckinError("请先保存要启用的农场自动设置。")
                if command == "farm-once" and farm.config["steal"]:
                    farm.reset_visits()
                if worker and farm.check_maturity():
                    journal.kind = "自家复查"
                else:
                    journal.kind = "定时巡查" if worker else "立即检查"
                    farm.run(scheduled=worker)
                farm.observe_own()
            elif command == "farm-settings":
                farm.require_open()
                config = {**FARM_DEFAULTS, **config}
                breeding.validate(breeding.plan(config), farm.snapshot.get("breedingRoom"))
                if config["mode"] != "orders":
                    config["spareCrop"] = ""
                if config["spareCrop"] and not any(
                    c["code"] == config["spareCrop"] and farm.can_plant(c)
                    for c in farm.snapshot["rules"]["crops"]
                ):
                    raise CheckinError("请选择已解锁且可用的空地作物。")
                if config["mode"] == "crop" and not any(
                    crop["code"] == config["crop"] and crop["enabled"]
                    for crop in farm.snapshot["rules"]["crops"]
                ):
                    raise CheckinError("请选择当前农场可用的指定作物。")
                if farm.state.get("pending"):
                    raise CheckinError("请先核对上次操作，再开启自动托管。")
                first_run = ceil(epoch_now() + 5)
                scheduler.register_farm(first_run)
                # 换模式、关闭出售或更换指定品种后，不再追售上一种策略下留下的库存。
                if (sale_scope(farm.config) != sale_scope(config)
                        or config["mode"] == "crop" and config["crop"] != farm.config["crop"]):
                    farm.state.pop("sales", None)
                if config["spareCrop"] != farm.spare_crop:
                    farm.state.pop("sparePlots", None)
                    for key in list(farm.state.get("sales", {})):
                        if key.startswith("spare:"):
                            del farm.state["sales"][key]
                farm.config = config
                if config["steal"]:
                    farm.reset_visits()
                farm.state.update(
                    config=config, origin=api.origin, startedAt=epoch_now(), nextRun=first_run, nextReason="首次检查", armed=True,
                    failures=0, probe=False, lastProbe=0, cropWatch=None, maturesAt=0,
                    ownWake=None, ownEvents=[], nextNeighbor=0, status="已保存，将在下一次后台触发时检查农场。"
                )
                settings["active"] = farm.account
                farm.save()
            elif command in {"farm-feed", "farm-land", "farm-reconcile"}:
                try:
                    if command == "farm-reconcile":
                        farm.reconcile()
                    else:
                        farm.manual(expected)
                except CheckinError as exc:
                    farm.messages.append(str(exc))
                farm.record_status()
        except (CheckinError, KeyError, TypeError, ValueError, OSError) as exc:
            if not worker:
                raise
            delay = getattr(api, "retry_after", 0)
            accounts[active]["status"] = str(exc)
            retry_farm(accounts[active], "异常后重试", delay if isinstance(delay, int) else 0)
        finally:
            summary = ""
            if journal.kind:
                state = accounts.get(journal.account, {})
                summary = ("仅复查成熟时间，未执行交易。" if journal.kind == "自家复查"
                           else str(state.get("status", "")))
            journal.finish(summary.replace(api.token, "[令牌]") if summary and api and api.token else summary)
        if worker or command == "farm-once":
            arm_farm(scheduler, settings)
        return None if worker else farm.view()
