"""果果渔场。每分钟最多一竿，只对本人发起的会话结算，按北京时间累计每日用量。"""

from datetime import datetime, timedelta
import json
from time import perf_counter as monotonic, time
from uuid import uuid4

from core.angling import hook, line_estimate, next_length, recommend, reel, timestamp, wait_until
from core.api import HolaApi, not_submitted
from core.fishing_plans import (
    active_plans, check_delay, current_plan, default_protected, planned_choice, validate_options,
)
from core.scheduler import WindowsScheduler, task_lock
from core.settings import (
    BEIJING, FISHING_TASK, CheckinError, get_option, identity_key, origin_setting, set_option, token_for,
)

ROOT = "/api/fishing/"
ACTIVE = "FishingActive"


def current_account():
    # FishingHome 没有账号 ID。绑定完整站点和当前令牌的摘要，不要求另开 profile 或签到权限。
    origin = origin_setting()
    token = token_for(origin)
    return identity_key(origin, token) if origin and token else ""


def load_state(account):
    return json.loads(get_option("Fishing_" + account, "{}"))


def save_state(account, state):
    state["updated"] = time()
    set_option("Fishing_" + account, json.dumps(state, ensure_ascii=False))


def save_options(account, home, options):
    """单独保存暂停时编辑的策略，不能覆盖正在写入的渔获或核对记录。"""
    if not account or account != current_account() or get_option(ACTIVE) == account:
        raise CheckinError("渔场账号或托管状态已变化，请刷新后再设置。")
    validate_options(home, options)
    set_option("FishingOptions_" + account, json.dumps(options, ensure_ascii=False))


def valid_catch_id(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 32


def check_catch_command(action, fields):
    """首次提交和断线核对都必须指定单尾编号，解锁必须显式传入 False。"""
    if action in ("Lock", "Sell") and not valid_catch_id(fields.get("id")):
        raise CheckinError("缺少单尾渔获编号，不会执行操作。")
    if action == "Lock" and not isinstance(fields.get("locked"), bool):
        raise CheckinError("请明确选择锁定或解锁。")


def can_lock_catch(catch):
    return (valid_catch_id(catch.get("id")) and catch.get("sold") is False
            and isinstance(catch.get("locked"), bool))


def sale_offer(catch):
    """单尾确认信息。站点收到空编号会整篓出售，所有路径都禁止提交空编号。"""
    if not can_lock_catch(catch) or catch["locked"]:
        return None
    fish = catch["fish"]
    return dict(id=catch["id"], code=fish["code"], rarity=fish.get("rarity"), price=int(catch["price"]))


def rod_offer(home):
    """用站点规则生成本次升级报价。满级时不假设还存在下一档。"""
    try:
        level = int(home["rodLevel"])
        rods = {int(r["level"]): r for r in home["rules"]["rods"]}
        current = rods[level]
        target = min((key for key in rods if key > level), default=None)
        if target is None:
            return None
        rod = rods[target]
        offer = dict(version=home["version"], level=level, name=current["name"], control=int(current["control"]),
                     target=target, newName=rod["name"], newControl=int(rod["control"]),
                     required=int(rod["requiredLevel"]), price=int(rod["price"]), balance=int(home["balance"]))
        if offer["price"] >= 0 and offer["required"] >= 0:
            return offer
    except (KeyError, TypeError, ValueError):
        pass
    raise CheckinError("鱼竿配置不完整，请刷新渔场。")


def rod_blocker(home, offer):
    if not offer:
        return "鱼竿已满级。"
    if not home["rules"]["enabled"] or home.get("session"):
        return "渔场未开放或当前有未结束的垂钓。"
    if int(home["level"]) < offer["required"]:
        return f"垂钓等级达到 Lv. {offer['required']} 后可升级。"
    if offer["balance"] < offer["price"]:
        return f"还差 {offer['price'] - offer['balance']:,} 果果。"
    return ""


def protected_catch(home, config, catch):
    fish = catch["fish"]
    rarity = fish.get("rarity")
    if not rarity or not rarity.strip() or rarity not in config.get("knownRarities", [rarity]) or not any(
        f.get("code") == fish.get("code") and f.get("rarity") == rarity for f in home["rules"]["fish"]
    ):
        return True
    protected = config["protected"] if "protected" in config else default_protected(home)
    return rarity in protected


def fishing_status(account):
    """只读本机状态。独立的暂停标记可在工作进程等待咬钩时立即生效。"""
    state = load_state(account)
    active = get_option(ACTIVE)
    pending = state.get("pending")
    action = pending["action"] if pending else ("本竿" if state.get("owned") else "")
    meter = (state.get("owned") or {}).get("meter")
    if active != account or pending or time() - state.get("updated", 0) > 2:
        meter = None
    return dict(
        account=account, active=active == account, other=bool(active and active != account),
        config=state.get("config"), status=state.get("status", ""), nextRun=state.get("nextRun", 0),
        totals=state.get("totals", {}), pending=action, updated=state.get("updated", 0), meter=meter,
    )


def read(api, resource="", **query):
    status, data = api.request("GET", ROOT + resource, query=query or None)
    if status != 200:
        raise CheckinError(api.reason(status, data))
    if not isinstance(data, dict):
        raise CheckinError("站点没有返回有效的渔场数据。")
    return data


def today(home):
    return datetime.fromtimestamp(timestamp(home["serverUtc"]), BEIJING)


def totals_for(state, home):
    day = today(home).date().isoformat()
    if state.get("totals", {}).get("day") == day:
        return state["totals"]
    return dict(day=day, casts=0, cost=0, caught=0, sold=0)


def check_rules(home, config):
    if not home["rules"]["enabled"]:
        raise CheckinError("站点已暂停开放渔场。")
    if str(home["version"]) != str(config["version"]):
        raise CheckinError("渔场规则已更新，请刷新并确认托管设置。")
    if not (1 <= config["limit"] <= 1440 and 0 <= config["budget"] <= 999999999):
        raise CheckinError("每日竿数请填 1 到 1440，饵费上限请填非负整数。")


def plan(home, config):
    """练习和默认托管使用主面板的目标鱼、钓点及配饵。"""
    check_rules(home, config)
    choice = recommend(home, config["target"], config["spot"], config.get("bait"))
    area = choice["area"]
    if int(area["region"]["requiredLevel"]) > int(home["level"]):
        raise CheckinError("垂钓等级不足，暂时不能进入该水域。")
    return choice


def strategy(home, config, totals):
    """计划仅替换本竿的钓点和配饵，全部时段共用同一套额度。"""
    check_rules(home, config)
    now = today(home)
    choice, reason = planned_choice(home, config, now)
    if reason:
        delay = 86400 if not current_plan(config, now) else 300
    else:
        choice = choice or plan(home, config)
        reason, delay = wait_reason(home, choice, config, totals)
    return choice, reason, check_delay(home, config, now, delay) if delay else 0


def wait_reason(home, choice, config, totals):
    """返回未满足的条件和建议等待秒数。仅使用站点公布的开渔和耐心恢复时间。"""
    now = today(home)
    tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    def delay(value):
        return max(15, timestamp(value) - now.timestamp()) if value else 300

    if totals["casts"] >= config["limit"]:
        return "今日竿数已达上限，明天继续。", (tomorrow - now).total_seconds()
    if not choice["area"]["open"]:
        return "水域休渔中，等待开放。", delay(choice["area"].get("nextChangeUtc"))
    if int(home["patience"]) < 1:
        return "等待耐心恢复。", delay(home.get("nextPatienceUtc"))
    if choice["cost"] + totals["cost"] > config["budget"]:
        return "鱼饵超出今日剩余预算，等待赠饵或调整预算。", 900
    if choice["cost"] > int(home["balance"]):
        return "果果余额不足，暂不抛竿。", 900
    return "", 0


class Fishing:
    def __init__(self, api, account, on_update=None):
        self.api, self.account = api, account
        self.state = load_state(account)
        self.on_update = on_update

    def save(self, status=None, delay=0):
        if status is not None:
            self.state["status"] = status.replace(self.api.token, "[令牌]")
            self.state["nextRun"] = time() + delay if delay else 0
        save_state(self.account, self.state)
        if status is not None and self.on_update:
            self.on_update(self.state["status"])

    def active(self):
        return get_option(ACTIVE) == self.account

    def refresh(self):
        sent = monotonic()
        self.home = read(self.api)
        self.clock = (sent + monotonic()) / 2 - timestamp(self.home["serverUtc"])

    def check_account(self):
        if current_account() != self.account:
            raise CheckinError("站点或令牌已变更，渔场操作已停止。")

    def post(self, action, *, manual=False, offer=None, **fields):
        if self.state.get("pending"):
            raise CheckinError("请先核对上一笔渔场操作。")
        check_catch_command(action, fields)
        body = json.dumps(dict(operationId=uuid4().hex, action=action, **fields),
                          ensure_ascii=False, separators=(",", ":"))
        self.state["pending"] = dict(action=action, body=body, manual=manual)
        if offer is not None:
            self.state["pending"]["offer"] = offer
        self.save()
        return self.submit(first=True)

    def submit(self, first=False):
        """先持久化原始 JSON，再写入站点。回执和用量一起落盘，异常时不创建新编号。"""
        self.check_account()
        pending = self.state["pending"]
        body = pending["body"]
        action = pending["action"]
        command = json.loads(body)
        sent = monotonic()
        status, data = self.api.request("POST", ROOT + "commands", body=body)
        received = monotonic()
        if action == "Finish" and data and self.adjust_line(command, status, data):
            return None
        if status != 200 or not isinstance((data or {}).get("succeeded"), bool):
            if (status in (400, 413, 415) or (action in ("Begin", "UpgradeRod") and status in (401, 403))
                    or (first and not_submitted(status, data))):
                self.state.pop("pending")
                self.save()
            raise CheckinError(self.api.reason(status, data) if status != 200 else "渔场回执不完整，待核对。")
        message = data.get("message") or ""
        if not data["succeeded"]:
            self.state.pop("pending")
            self.save()
            raise CheckinError(message.replace(self.api.token, "[令牌]") or "站点未确认渔场操作成功。")

        session = data.get("session") or {}
        if action == "Begin":
            if not session.get("id") or any(
                session.get(k) != command[k] for k in ("practice", "region", "spot", "bait")
            ) or str(session.get("version")) != str(command["version"]) or session.get("thrownUtc"):
                raise CheckinError("准备回执与所选钓点、鱼饵或模式不一致，请核对。")
            self.state["owned"] = dict(id=session["id"], practice=command["practice"])
        elif action == "Throw":
            if session.get("id") != command["id"] or not session.get("thrownUtc"):
                raise CheckinError("站点未确认本竿已抛出，请核对。")
            # 新竿一定在本次请求发出与收到回执之间抛出，排除校时偏差。重放回执仍用原时刻。
            if not data.get("alreadyProcessed"):
                thrown = timestamp(session["thrownUtc"])
                self.clock = min(received, max(sent, self.clock + thrown)) - thrown
            self.record_throw(session)
        elif action == "Finish":
            if session and session.get("id") != command["id"]:
                raise CheckinError("收竿回执与本竿不符，请核对。")
            catch = data.get("catch") or session.get("catch")
            if catch and not self.state["owned"]["practice"]:
                self.state["totals"]["caught"] += 1
            estimate = self.state["owned"].get("estimate")
            if estimate and (catch or session.get("status") == "caught") and command["durationTicks"] > 0:
                self.state["lastLine"] = dict(estimate, ticks=command["durationTicks"])
            if not catch and command["hookAtMs"] >= 0:
                self.learn_result(session, message)
            self.state.pop("owned")
        elif action == "Cancel":
            self.state.pop("owned", None)
        elif action == "Sell" and not pending.get("manual"):
            self.state["totals"]["sold"] += 1
        self.state.pop("pending")
        self.save()
        return data

    def learn_result(self, session, message):
        """同档鱼竿与难度才共用反馈；错过咬钩、超时或结果不明时不改变收放力度。"""
        owned = self.state["owned"]
        key = owned.get("gear")
        outcome = (session.get("status") or "").casefold()
        if not key or outcome in ("missed", "caught"):
            return
        detail = message + (session.get("message") or "")
        old = owned["caution"]
        if outcome in ("broken", "snapped") or any(x in detail for x in ("断线", "绷断", "拉断", "鱼线断")):
            value = min(2, old + 1)
        elif outcome in ("unhooked", "slipped") or any(x in detail for x in ("脱钩", "鱼线太松")):
            value = max(-1, old - 1)
        else:
            return
        self.state.setdefault("lineCaution", {})[key] = value

    def adjust_line(self, command, status, data):
        """仅两种已明确拒绝该长度的回执允许更改步数。网络错误保留原请求和幂等编号。"""
        owned = self.state.get("owned") or {}
        if (owned.get("id") != command["id"] or command["hookAtMs"] < 0
                or (data.get("session") and data["session"].get("id") != command["id"])):
            return False
        message = (data.get("message") or "").strip().rstrip("。")
        if status == 400 and message == "收线记录超过本次结束时间":
            owned["overrun"] = command["durationTicks"]
        elif status == 200 and data.get("succeeded") is False and message == "这条鱼还没收上来，请继续收放鱼线":
            owned["unfinished"] = command["durationTicks"]
        else:
            return False
        # 旧版的待核对请求有原始 JSON，但未单独保存收线动作。
        if "line" not in owned:
            owned["line"] = {k: command[k] for k in ("hookAtMs", "durationTicks", "inputs")}
        owned["adjustments"] = owned.get("adjustments", 0) + 1
        self.state.pop("pending")
        self.save("已提竿，正在核对本竿收线时间。")
        return True

    def record_throw(self, session):
        owned = self.state["owned"]
        if session.get("practice") is not owned["practice"]:
            raise CheckinError("站点返回的练习模式与本竿不同。")
        if not owned["practice"] and not owned.get("counted"):
            self.state["totals"] = totals_for(self.state, {"serverUtc": session["thrownUtc"]})
            self.state["totals"]["casts"] += 1
            self.state["totals"]["cost"] += owned["cost"]
            owned["counted"] = True

    def settle(self, session):
        """一次抛竿只计时提竿一次。收线回执未完成时延续原动作，超长时只提交已记录的前段。"""
        owned = self.state["owned"]
        if "line" not in owned:
            self.save("已抛竿，等待咬钩。")
            owned["line"] = hook(session, self.clock + timestamp(session["thrownUtc"]))
            self.save("已咬钩，正在按预估张力收放鱼线。" if owned["line"]["hookAtMs"] >= 0 else "已错过提竿窗口。")
        line = owned["line"]
        if line["hookAtMs"] < 0:
            return self.post("Finish", id=owned["id"], **line)
        if not session.get("fight"):
            self.refresh()
            live = self.home.get("session") or {}
            if (live.get("id") != owned["id"] or live.get("practice") is not owned["practice"]
                    or live.get("thrownUtc") != session["thrownUtc"]):
                raise CheckinError("抛竿会话已变化，请先核对本竿。")
            session = live
        fight = session.get("fight") or {}
        maximum = int(fight.get("maxTicks", 0))
        if maximum <= 0:
            raise CheckinError("站点未返回收线参数，请核对本竿。")
        gear = f"{int(fight.get('control', 24))}/{int(fight.get('difficulty', 1))}"
        owned["gear"] = gear
        caution = owned.setdefault("caution", self.state.get("lineCaution", {}).get(gear, 0))
        owned["estimate"] = line_estimate(fight, self.state.get("lastLine", {}), caution)

        def report(meter):
            # 前台练习直接推送。后台低频保存快照，界面读取本机进度，不逐步访问站点。
            if self.on_update:
                self.on_update(meter)
            elif line["durationTicks"] % 5 == 0:
                owned["meter"] = meter
                self.save()

        while True:
            ticks = next_length(owned, maximum, owned["estimate"]["ticks"])
            result = reel(line, ticks, fight, caution, report)
            owned.pop("meter", None)
            receipt = self.post("Finish", id=owned["id"], **result)
            if receipt is not None:
                return receipt
            wait_until(monotonic() + 1)

    def lock_catch(self, page, catch_id, locked):
        """按编号复查鱼篓。明确设置目标状态，旧页面或重复点击不会反向切换。"""
        check_catch_command("Lock", dict(id=catch_id, locked=locked))
        latest = read(self.api, "inventory", page=page, filter="all")
        catch = next((c for c in latest["items"] if c.get("id") == catch_id), None)
        if not catch or not can_lock_catch(catch):
            raise CheckinError("这尾鱼已不在当前鱼篓页或状态已变化，请刷新后重试。")
        if catch["locked"] != locked:
            self.post("Lock", manual=True, id=catch_id, locked=locked)
        self.save(f"已{'锁定' if locked else '解锁'}{catch['fish']['name']}。")

    def sell_selected(self, page, selected):
        """重新核对本页的完整选择，再逐尾提交。中断时只保留在途的单笔请求。"""
        if not isinstance(selected, list) or not 1 <= len(selected) <= 24 or any(
            not isinstance(item, dict) or not valid_catch_id(item.get("id")) for item in selected
        ) or len({item["id"] for item in selected}) != len(selected):
            raise CheckinError("请选择本页中未锁定且未出售的渔获。")
        latest = read(self.api, "inventory", page=page, filter="all")
        offers = {c["id"]: sale_offer(c) for c in latest["items"]}
        if any(offers.get(item["id"]) != item for item in selected):
            raise CheckinError("鱼篓或估值已变化，请刷新后重新选择。")
        for index, item in enumerate(selected):
            try:
                self.post("Sell", manual=True, id=item["id"], expectedSale={"quantity": 1, "amount": item["price"]})
            except (CheckinError, OSError) as exc:
                raise CheckinError(f"已确认售出 {index} 尾，后续出售已停止。{exc}") from exc
        self.save(f"已手动售出 {len(selected)} 尾，合计 {sum(item['price'] for item in selected)} 果果。")

    def finish(self, session, config=None):
        """仅允许出售这次新回执明确标识的未锁定单尾鱼。"""
        owned = self.state["owned"]
        receipt = self.settle(session)
        end = receipt.get("session") or {}
        catch = receipt.get("catch") or end.get("catch")
        message = receipt.get("message") or end.get("message") or "本竿已结算。"
        if owned["practice"]:
            return "免费练习 · " + message
        if catch:
            message = f"钓获 {catch['fish']['name']} · {catch['weightGrams']} 克 · {catch['price']} 果果"
            if config and config["sell"] and self.active() and not receipt.get("alreadyProcessed"):
                from core.bistro_store import protected
                reserves = protected(self.api, "鱼篓")
                if reserves.get("*") or reserves.get(catch["fish"].get("code")):
                    message += " · 小馆预留，已保留"
                elif protected_catch(self.home, config, catch):
                    message += " · 稀有度保护，已保留"
                elif sale_offer(catch):
                    self.post("Sell", id=catch["id"], expectedSale={"quantity": 1, "amount": int(catch["price"])})
                    message += " · 已售出"
                else:
                    message += " · 未自动出售"
        if receipt.get("badge"):
            message += " · 获得勋章 " + receipt["badge"]["name"]
        return message

    def cast(self, config, practice=False):
        """只认本机 Begin 得到的会话。正式抛竿前再次读取库存、价格、任务开关及每日额度。"""
        self.refresh()
        if self.home.get("session"):
            raise CheckinError("已有未结束的垂钓，请在原页面完成或取消后再开始。")
        if practice:
            choice = plan(self.home, config)
            if not choice["area"]["open"]:
                raise CheckinError("该水域当前休渔，请选择开放水域练习。")
        else:
            self.state["totals"] = totals_for(self.state, self.home)
            choice, reason, delay = strategy(self.home, config, self.state["totals"])
            rule = current_plan(config, today(self.home))
            if reason or not self.active():
                self.save(reason or "托管已暂停。", delay)
                return
        self.save(f"准备抛竿 · {choice['spot']['name']} · {choice['bait']['name']}")
        session = self.post("Begin", version=self.home["version"], region=choice["area"]["region"]["code"],
                            spot=choice["spot"]["code"], bait=choice["bait"]["code"], practice=practice)["session"]
        # aimTarget 是力度，蓄力上升段每 100 ms 约增加 5 点。取首次接近目标的步数。
        charge = max(0, min(60, round(int(session["aimTarget"]) / 5)))
        wait_until(monotonic() + charge / 10)
        if not practice:
            self.refresh()
            current = self.home.get("session") or {}
            if current.get("id") != session["id"] or current.get("thrownUtc") or current.get("practice") is not False:
                raise CheckinError("垂钓会话已变化，未自动抛竿。")
            try:
                self.state["totals"] = totals_for(self.state, self.home)
                latest, reason, delay = strategy(self.home, config, self.state["totals"])
            except CheckinError:
                self.post("Cancel", id=session["id"])
                raise
            if (not self.active() or reason or current_plan(config, today(self.home)) is not rule
                    or latest["area"]["region"]["code"] != session["region"]
                    or latest["spot"]["code"] != session["spot"] or latest["bait"]["code"] != session["bait"]):
                self.post("Cancel", id=session["id"])
                self.save(reason or "已暂停或时段、钓点、鱼饵变化，未抛竿。", delay or 30)
                return
            self.state["owned"]["cost"] = latest["cost"]
        thrown = self.post("Throw", id=session["id"], chargeTicks=charge)["session"]
        message = self.finish(thrown, config=None if practice else config)
        now = datetime.fromtimestamp(monotonic() - self.clock, BEIJING)
        self.save(message, 0 if practice else check_delay(self.home, config, now, 30))

    def upgrade(self, offer):
        self.refresh()
        fresh = rod_offer(self.home)
        reason = rod_blocker(self.home, fresh)
        if reason:
            raise CheckinError(reason)
        if fresh != offer:
            raise CheckinError("鱼竿、规则或余额已变化，请重新确认升级。")
        result = self.post("UpgradeRod", manual=True, offer=fresh, version=fresh["version"], expectedLevel=fresh["level"])
        self.save(result.get("message") or f"鱼竿已升级为{fresh['newName']}。")

    def reconcile(self):
        """不重新抛竿。优先从本人未结束会话恢复，结算请求只原样重试。"""
        self.refresh()
        live = self.home.get("session") or {}
        pending = self.state.get("pending") or {}
        action = pending.get("action")
        if action == "UpgradeRod":
            # 断线后可能已扣款。装备或报价有变化时只刷新，禁止按新条件购买下一档。
            offer = pending.get("offer")
            if not offer or rod_offer(self.home) != offer or rod_blocker(self.home, offer):
                self.state.pop("pending")
                self.save("装备或升级条件已变化，未再次提交。请核对当前鱼竿和余额。")
                return
        if action in ("Sell", "Lock", "Finish", "UpgradeRod"):
            command = json.loads(pending["body"])
            if command.get("action") != action:
                raise CheckinError("待核对的渔场操作与原始请求不符。")
            check_catch_command(action, command)
            receipt = self.submit()
            if receipt is not None:
                self.save(receipt.get("message") or "已核对原请求。")
                return
        if action == "Begin" and live:
            command = json.loads(pending["body"])
            if any(command[k] != live.get(k) for k in ("practice", "region", "spot", "bait")):
                raise CheckinError("当前垂钓与原请求不同，请先在网页核对。")
            self.submit()
        owned = self.state.get("owned")
        if owned and owned["id"] == live.get("id"):
            if live["practice"] is not owned["practice"]:
                raise CheckinError("当前会话模式不同，请先在网页核对。")
            if live.get("thrownUtc"):
                self.record_throw(live)
                self.state.pop("pending", None)
                self.save(self.finish(live))
            else:
                if action == "Cancel":
                    self.submit()
                else:
                    self.state.pop("pending", None)
                    self.post("Cancel", id=owned["id"])
                self.save("已撤销本机尚未抛出的准备。")
            return
        if action == "Throw" and owned and not owned.get("counted") and not owned["practice"]:
            # 回执丢失且会话已结束，按可能已扣费保留额度，绝不再抛一竿。
            self.state["totals"]["casts"] += 1
            self.state["totals"]["cost"] += owned["cost"]
        self.state.pop("owned", None)
        self.state.pop("pending", None)
        self.save("原会话已结束或已更换，未再次抛竿。请核对垂钓记录。")


def view(api, account, section, page):
    home = read(api)
    result = fishing_status(account)
    result["totals"] = totals_for(result, home)
    result.update(snapshot=home, section=section)
    if section:
        if not result["active"]:
            result["options"] = json.loads(get_option("FishingOptions_" + account, "{}"))
        if section == "collection":
            result["page"] = read(api, section)
        elif section == "spots":
            result["page"] = {}
        elif section in ("history", "inventory"):
            result["page"] = read(api, section, page=page, filter="all")
        else:
            raise CheckinError("未知渔场页面。")
    return result


def worker():
    """一次触发至多抛一竿。未到时刻不访问网络，失去身份或回执不明时停止新操作。"""
    account = get_option(ACTIVE)
    if not account:
        return
    state = load_state(account)
    same = account == current_account()
    if not same or state.get("pending") or state.get("owned"):
        set_option(ACTIVE, "")
        state["status"] = "上次操作待核对。" if same else "站点或令牌已更换，托管已暂停。"
        save_state(account, state)
        WindowsScheduler().remove_task(FISHING_TASK)
        return
    if state.get("nextRun", 0) > time():
        return
    api = HolaApi(origin_setting(), module="fishing")
    job = Fishing(api, account)
    try:
        if identity_key(api.origin, api.token) != account:
            raise CheckinError("凭据已更换，托管已暂停。")
        job.cast(state["config"])
    except (CheckinError, ValueError, KeyError, TypeError, OSError) as exc:
        stopping = job.active()
        if stopping:
            set_option(ACTIVE, "")
        job.save(f"托管已暂停。{exc}")
        if stopping:
            WindowsScheduler().remove_task(FISHING_TASK)


def operate_fishing(command, *, account=None, config=None, section="inventory", page=1, selected=None,
                    catch_id=None, locked=None, on_update=None):
    """桌面只读视图不阻塞后台收线。暂停立即撤销授权，已抛出的这一竿仍会结算。"""
    scheduler = WindowsScheduler()
    if command == "fishing-pause":
        if account and get_option(ACTIVE) == account:
            set_option(ACTIVE, "")
            scheduler.remove_task(FISHING_TASK)
        return {"status": "托管已暂停。已抛出的竿会完成结算，不再自动出售。"}
    if command == "_fishing-run":
        with task_lock(FISHING_TASK, "渔场"):
            return worker()
    api = HolaApi(origin_setting(), module="fishing")
    key = identity_key(api.origin, api.token)
    if command in ("fishing-view", "fishing-status"):
        return view(api, key, section if command == "fishing-view" else None, page)
    if account != key:
        raise CheckinError("站点或令牌已更换，请刷新渔场。")
    with task_lock(FISHING_TASK, "渔场"):
        job = Fishing(api, key, on_update)
        job.check_account()
        if job.active():
            raise CheckinError("请先暂停当前托管。")
        if command == "fishing-reconcile":
            job.reconcile()
        elif job.state.get("pending") or job.state.get("owned"):
            raise CheckinError("请先核对上一笔渔场操作。")
        elif command == "fishing-upgrade":
            job.upgrade(config)
        elif command == "fishing-sell":
            job.sell_selected(page, selected)
        elif command == "fishing-lock":
            job.lock_catch(page, catch_id, locked)
            return dict(fishing_status(account), catch_id=catch_id, locked=locked)
        elif command == "fishing-practice":
            job.cast(config, practice=True)
        elif command == "fishing-start":
            job.refresh()
            if job.home.get("session"):
                raise CheckinError("已有未结束的垂钓，请先在原页面完成或取消。")
            check_rules(job.home, config)
            validate_options(job.home, config)
            if not active_plans(config) or "default" in (config.get("outside", "default"),
                                                         config.get("unavailable", "default")):
                choice = plan(job.home, config)
                if choice["cost"] > config["budget"] and not active_plans(config):
                    raise CheckinError("鱼饵单价超过每日饵费上限，请调整预算或等待赠饵。")
            if not isinstance(config["sell"], bool):
                raise CheckinError("请确认是否出售本次渔获。")
            scheduler.register_fishing()
            job.state["config"] = config
            job.save("已启用托管，等待后台检查。")
            set_option(ACTIVE, account)
        else:
            raise CheckinError("未知渔场操作。")
        return fishing_status(account)
