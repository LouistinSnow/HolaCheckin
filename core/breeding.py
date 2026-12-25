"""育种托管。报价、任务编号和领取条件与手动育种共用，扣费按账号和北京时间记账。"""

from datetime import datetime

from core.farm_journal import day_of
from core.manual import breeding_preview
from core.settings import CheckinError, FARM_RECHECK_SECONDS


MODES = {"collect": "仅自动领取", "continuous": "连续育种", "target": "目标数量育种"}


def plan(config):
    options = config.get("breeding") or {}
    return options if options.get("enabled") else {}


def validate(options, room):
    """启用时校验授权范围。缺少上限或品种时不能发起付费操作。"""
    if not options:
        return
    if not room or not room.get("unlocked"):
        raise CheckinError("请先在育种室手动解锁，再启用育种托管。")
    if options.get("mode") not in MODES:
        raise CheckinError("请选择育种模式。")
    if options["mode"] == "collect":
        return
    if not options.get("crop"):
        raise CheckinError("请选择育种品种。")
    for key, name in (("feeLimit", "单次费用上限"), ("budget", "每日预算"),
                      ("minBalance", "保留余额"), ("target", "目标库存")):
        if key == "target" and options["mode"] != "target":
            continue
        value = options.get(key)
        if type(value) is not int or value < (0 if key == "minBalance" else 1):
            raise CheckinError(name + ("必须为非负整数。" if key == "minBalance" else "必须为正整数。"))


def batches(seeds, code):
    """仅按品种匹配可用非新手批次，优先用较低的有效报价。"""
    return [s for s in seeds if s["crop"]["code"] == code and s.get("id") and not s["tutorial"]
            and int(s["quantity"]) > 0 and s.get("breeding")]


def cheapest(rows, version):
    return min((s for s in rows if str(s["breeding"]["version"]) == str(version)),
               key=lambda s: int(s["breeding"]["fee"]), default=None)


def plantable(seeds, config, room, version):
    """仅扣一次库存中的原种。正在培育该品种时，原种已经由站点占用。"""
    options = plan(config)
    code = options.get("crop")
    job = (room or {}).get("job")
    if (not code or options["mode"] == "collect" or not options.get("keepSeed", True)
            or job and job["crop"]["code"] == code):
        return seeds
    rows = batches(seeds, code)
    if not rows:
        return seeds
    held = cheapest(rows, version) or rows[0]
    return [dict(s, quantity=int(s["quantity"]) - 1) if s is held else s for s in seeds]


def daily(state, server_utc):
    day = day_of(datetime.fromisoformat(server_utc).timestamp())
    data = state.get("breedingDaily", {})
    if data.get("day") == day:
        return data
    return dict(day=day, spent=0, starts=0, collects=0, extra=0)


def record(farm, action, guard, result):
    """与清除待核对请求一同保存。重放使用原任务的开始日期，避免跨日重复计费。"""
    job = result.get("breedingJob") or {}
    at = job.get("startedUtc") or guard["serverUtc"]
    stats = daily(farm.state, at)
    if action == "StartBreeding":
        fee = guard["fee"]
        stats["spent"] += fee
        stats["starts"] += 1
        farm.totals["育种支出"] += fee
        farm.totals["开始育种"] += 1
        farm.messages.append(f"已开始培育{guard['name']}，扣除 {fee} 果果。")
    else:
        extra = int(result.get("quantity") or 0)
        stats["collects"] += 1
        stats["extra"] += extra
        farm.totals["育种领取"] += 1
        farm.totals["新增种子"] += extra
        farm.messages.append(f"已领取{guard['name']}，原种已归还，新增 {extra} 颗。")
    if stats["day"] >= farm.state.get("breedingDaily", {}).get("day", ""):
        farm.state["breedingDaily"] = stats


def start_offer(farm, options, tomorrow):
    """每轮按库存重新选批次，返回本次可提交的报价。等待条件只影响育种。"""
    s = farm.snapshot

    def wait(message, budget=False):
        farm.messages.append(message)
        if budget:
            farm.wake(tomorrow, "育种预算重置")
        else:
            farm.wake(datetime.fromisoformat(s["serverUtc"]).timestamp() + 1800, "复查育种条件")

    if not s["rules"]["purchasesEnabled"]:
        return wait("站点暂停购买，暂不开始育种。")
    seeds, _ = farm.inventory()
    rows = batches(seeds, options["crop"])
    quantity = sum(int(b["quantity"]) for b in rows)
    if options["mode"] == "target" and quantity >= options["target"]:
        return wait(f"育种库存 {quantity} 颗，已达到目标 {options['target']} 颗。")
    if not rows:
        return wait("育种等待原种入库，不会自动购买原种。")
    seed = cheapest(rows, s["version"])
    if not seed:
        return wait("育种报价已过期，等待新的批次报价。")
    fee = int(seed["breeding"]["fee"])
    if fee > options["feeLimit"]:
        return wait(f"育种费用 {fee} 果果，超过单次上限 {options['feeLimit']}，暂不开始。")
    spent = daily(farm.state, s["serverUtc"])["spent"]
    if spent + fee > options["budget"]:
        return wait(f"今日育种已支出 {spent} 果果，剩余预算不足，明日再查。", budget=True)
    if int(s["balance"]) - fee < options["minBalance"]:
        return wait("扣费后余额不足或低于育种保留余额，暂不开始。")
    offer = breeding_preview(dict(snapshot=s, seeds=seeds), dict(action="StartBreeding", id=seed["id"]))
    offer["guard"].update(name=seed["crop"]["name"], serverUtc=s["serverUtc"], options=options)
    return offer


def can_replay(farm, command, guard, tomorrow, automatic):
    """只核对原命令。尚未受理的扣费仍须满足现有库存、报价和预算。"""
    options = plan(farm.config)
    authorized = bool(options) and options == guard["options"]
    if automatic and not authorized:
        return False
    room = farm.snapshot.get("breedingRoom")
    if not room:
        return False
    job = room.get("job")
    if command["action"] == "CollectBreeding":
        # 领取绑定旧任务编号，重放不会领取新任务。
        return not job or job["id"] != command["itemId"] or (authorized and job["readyUtc"] == guard["readyUtc"])
    if job:
        # 暂停前已扣费的任务仍能由用户按原编号核对，避免漏记当天预算。
        return job.get("seedBatchId") == command["itemId"] and job["crop"]["code"] == guard["crop"]
    if not authorized:
        return False
    validate(options, room)
    offer = start_offer(farm, options, tomorrow)
    return bool(offer and offer["fields"]["itemId"] == command["itemId"]
                and offer["guard"]["quote"] == guard["quote"])


def run(farm, tomorrow):
    """一轮最多领取一次、开始一次。任务到期时间始终取自站点。"""
    options = plan(farm.config)
    if not options:
        return
    s = farm.snapshot
    room = s.get("breedingRoom")
    now = datetime.fromisoformat(s["serverUtc"]).timestamp()
    if not room or not room.get("unlocked"):
        farm.messages.append("育种室不可用或尚未解锁，托管不会自动解锁。")
        return
    validate(options, room)
    job = room.get("job")
    if job:
        ready = datetime.fromisoformat(job["readyUtc"]).timestamp()
        if ready > now:
            farm.wake(ready + 1, job["crop"]["name"] + "育种完成")
            return
        offer = breeding_preview(dict(snapshot=s), dict(action="CollectBreeding", id=job["id"]))
        guard = dict(offer["guard"], name=job["crop"]["name"], options=options, serverUtc=s["serverUtc"])
        result = farm.send("CollectBreeding", feature="breeding", guard=guard, **offer["fields"])
        if not result["succeeded"]:
            farm.wake(now + FARM_RECHECK_SECONDS, "复查育种领取")
            return
        farm.refresh()
        farm.require_open()
        room = farm.snapshot.get("breedingRoom")
        if not room or not room.get("unlocked") or room.get("job"):
            farm.wake(now + FARM_RECHECK_SECONDS, "复查育种室")
            return
    if options["mode"] == "collect":
        farm.messages.append("仅自动领取，等待新的育种任务。")
        return
    if farm.totals["开始育种"]:
        # 刚核对了开始请求，快照可能还没显示任务。
        farm.wake(now + 60, "核对育种进度")
        return
    offer = start_offer(farm, options, tomorrow)
    if not offer:
        return
    result = farm.send("StartBreeding", feature="breeding", guard=offer["guard"], **offer["fields"])
    new_job = result.get("breedingJob") if result["succeeded"] else None
    if new_job and new_job.get("readyUtc"):
        room["job"] = new_job
        farm.wake(datetime.fromisoformat(new_job["readyUtc"]).timestamp() + 1, offer["guard"]["name"] + "育种完成")
    else:
        farm.wake(now + FARM_RECHECK_SECONDS, "复查育种室")
