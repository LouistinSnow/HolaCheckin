"""渔场的开放时间、每日计划和稀有度保护。所有日内分钟均按北京时间计算。"""

from datetime import timedelta

from core.angling import bait_options, fish_spots, recommend, targets, timestamp
from core.settings import CheckinError

DAY = 1440
# 站点仅返回名称，没有等级编号。未列入常见顺序的名称也展示，默认保留。
TIERS = (
    ("普通", "常见", "common"), ("优秀", "少见", "不常见", "uncommon"),
    ("精良", "稀有", "rare"), ("珍贵", "珍稀", "罕见"), ("史诗", "epic"),
    ("传说", "传奇", "legendary"), ("神话", "神秘", "mythic", "mythical"),
)
RANK = {name: rank for rank, names in enumerate(TIERS) for name in names}


def rarities(home):
    names = {f["rarity"] for f in home["rules"]["fish"] if (f.get("rarity") or "").strip()}
    return sorted(names, key=lambda name: (RANK.get(name.strip().lower(), len(TIERS)), name))


def default_protected(home):
    names = rarities(home)
    known = [name for name in names if name.strip().lower() in RANK]
    return [name for name in names if name not in known or name in known[-2:]]


def hhmm(minute):
    return f"{minute // 60 % 24:02d}:{minute % 60:02d}"


def time_span(start, end):
    if end - start >= DAY:
        return "全天"
    return hhmm(start) + "–" + ("次日 " if end >= DAY or end < start else "") + hhmm(end)


def windows(region):
    for item in region.get("windows", []):
        start, end = int(item["startMinute"]), int(item["endMinute"])
        yield start, end + DAY if end <= start else end


def hours(region):
    days = sorted(map(int, region.get("days", [])), key=lambda day: (day - 1) % 7)
    prefix = "" if not days or len(days) == 7 else "周" + "、".join("日一二三四五六"[d] for d in days) + "  "
    return prefix + ("  /  ".join(time_span(a, b) for a, b in windows(region)) or "全天")


def intervals(region, midnight, count):
    """从前一天算起，合并相接的时段。跨午夜的时段按开始日判断星期。"""
    days = set(map(int, region.get("days", [])))
    spans = sorted(windows(region)) or [(0, DAY)]
    previous = None
    for offset in range(-1, count):
        day = midnight + timedelta(days=offset)
        if days and day.isoweekday() % 7 not in days:
            continue
        for a, b in spans:
            first, last = day + timedelta(minutes=a), day + timedelta(minutes=b)
            if previous and first <= previous[1]:
                previous = previous[0], max(last, previous[1])
            else:
                if previous:
                    yield previous
                previous = first, last
    if previous:
        yield previous


def open_state(area, now):
    """优先用站点的实时结论，快照过期后按周规则推算，供页面刷新间隙显示。"""
    region = area["region"]
    if not region.get("enabled", True):
        return False, None
    change = area.get("nextChangeUtc")
    if change:
        remaining = timestamp(change) - now.timestamp()
        if remaining > 0:
            return area["open"], remaining
    if not region.get("windows") and not region.get("days"):
        return area["open"], None
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for first, last in intervals(region, midnight, 9):
        if last <= now:
            continue
        opened = first <= now
        delay = ((last if opened else first) - now).total_seconds()
        return (opened if change else area["open"]), delay if delay <= 7 * 86400 else None
    return area["open"], None


def fits_hours(region, start, end, now):
    """检查每日计划是否整段都能在该水域执行。"""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    spans = list(intervals(region, midnight, 8))
    for day in range(7):
        first = midnight + timedelta(days=day, minutes=start)
        last = first + timedelta(minutes=(end - start) % DAY)
        if not any(a <= first and last <= b for a, b in spans):
            return False
    return True


def spot_options(home):
    """钓点编码只在水域内唯一。图鉴、计划编辑和后台共用同一鱼种匹配规则。"""
    result = {}
    for area in home["regions"]:
        region = area["region"]
        for spot in region["spots"]:
            result[region["code"], spot["code"]] = (area, spot, [])
    for fish, area in targets(home):
        for spot in fish_spots(area["region"], fish["code"]):
            result[fish["region"], spot["code"]][2].append(fish)
    return result


def validate_options(home, config):
    protected = config.get("protected", [])
    if not isinstance(protected, list) or not all(isinstance(r, str) and r.strip() for r in protected):
        raise CheckinError("请重新选择要保留的稀有度。")
    plans = config.get("plans", [])
    if not isinstance(plans, list) or any(config.get(k, "default") not in ("default", "pause")
                                          for k in ("outside", "unavailable")):
        raise CheckinError("请重新设置定时钓鱼策略。")
    options = spot_options(home)
    for i, rule in enumerate(plans, 1):
        if (not isinstance(rule, dict) or not isinstance(rule.get("enabled"), bool)
                or any(type(rule.get(k)) is not int or not 0 <= rule[k] < DAY for k in ("start", "end"))
                or rule["start"] == rule["end"]):
            raise CheckinError(f"第 {i} 条计划的时间无效，请填写不同的开始和结束时刻。")
        if not rule["enabled"]:
            continue
        option = options.get((rule.get("region"), rule.get("spot")))
        if not option or not option[2] or (rule.get("target") and not any(
                f["code"] == rule["target"] for f in option[2])):
            raise CheckinError(f"第 {i} 条计划的钓点或目标鱼不可用，请重新选择。")


def active_plans(config):
    return [r for r in config.get("plans", []) if r["enabled"]]


def current_plan(config, now):
    minute = now.hour * 60 + now.minute
    for rule in active_plans(config):
        start, end = rule["start"], rule["end"]
        if (minute - start) % DAY < (end - start) % DAY:
            return rule
    return None


def seconds_until(now, minute):
    elapsed = now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
    return (minute * 60 - elapsed) % 86400 or 86400


def next_transition(config, now):
    """仅在生效计划真的切换时通知界面，跳过被更高优先级完全覆盖的计划。"""
    current = current_plan(config, now)
    times = {seconds_until(now, r[k]) for r in active_plans(config) for k in ("start", "end")}
    for delay in sorted(times):
        upcoming = current_plan(config, now + timedelta(seconds=delay))
        if upcoming is not current:
            return delay, upcoming
    return None, None


def planned_choice(home, config, now):
    """返回本轮计划选项及等待原因。两者都为空时沿用默认托管。"""
    rule = current_plan(config, now)
    if not rule:
        if active_plans(config) and config.get("outside") == "pause":
            return None, "非计划时段，等待下一条定时计划。"
        return None, ""
    option = spot_options(home).get((rule["region"], rule["spot"]))
    if option:
        area, spot, fish = option
        if area["open"] and int(area["region"]["requiredLevel"]) <= int(home["level"]) and fish:
            if rule.get("target") and any(f["code"] == rule["target"] for f in fish):
                return recommend(home, rule["target"], rule["spot"]), ""
            if not rule.get("target"):
                # 不限鱼种不偏向某条鱼，优先最低实付，再用赠饵较多的品种。
                baits = bait_options(home)
                if baits:
                    bait = min(baits, key=lambda b: (b["cost"], -b["gifts"], int(b["bait"]["price"])))
                    return dict(area=area, spot=spot, fish=None, manual=False, **bait), ""
    if config.get("unavailable") == "pause":
        return None, "计划钓点暂不可用，等待开放或下一时段。"
    return None, ""


def check_delay(home, config, now, delay):
    """等待饵费、耐心或休渔结束时，也不能睡过其他计划或限时钓点开放。"""
    if not active_plans(config):
        return delay
    boundary, _ = next_transition(config, now)
    if boundary:
        delay = min(delay, boundary)
    rule = current_plan(config, now)
    if rule:
        for area in home["regions"]:
            if area["region"]["code"] == rule["region"]:
                _, change = open_state(area, now)
                if change:
                    delay = min(delay, change)
    return delay
