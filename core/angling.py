"""从 FishingHome 选钓点、配饵，按真实经过时间记录提竿和收线。"""

from datetime import datetime
from time import perf_counter as monotonic, sleep

from core.settings import CheckinError


def targets(home):
    """只列出已配置钓点的有效鱼种，保留休渔和等级限制供界面说明。"""
    regions = {
        r["region"]["code"]: r for r in home["regions"]
        if r["region"].get("enabled", True) and r["region"].get("spots")
    }
    result = []
    for fish in home["rules"]["fish"]:
        area = regions.get(fish["region"])
        if area and fish["enabled"] and int(fish["weight"]) > 0:
            result.append((fish, area))
    return sorted(result, key=lambda item: (
        int(item[1]["region"]["requiredLevel"]) > int(home["level"]), not item[1]["open"]
    ))


def bait_options(home):
    """列出本竿可选的鱼饵、赠饵库存和预计实付。特殊饵不能花果果购买。"""
    stock = home.get("giftStock") or {}
    special = home.get("specialBait") or {}
    baits = {b["code"]: b for b in home["rules"]["baits"]}
    if special:
        baits[special["code"]] = special
    options = []
    for code, bait in baits.items():
        gifts = max(0, int(stock.get(code, 0)))
        price = int(bait["price"])
        if price < 0 or (code == special.get("code") and not gifts):
            continue
        options.append(dict(bait=bait, gifts=gifts, cost=0 if gifts else price))
    return options


def fish_spots(region, target):
    """有专属钓点时只列这些钓点，其他鱼可以出现在同水域的所有钓点。"""
    exclusive = [s for s in region["spots"] if target in s["specialFish"]]
    return exclusive or sorted(region["spots"], key=lambda s: bool(s["specialFish"]))


def recommend(home, target, spot=None, bait_code=None):
    """未指定鱼饵时优先匹配性情，再比较实付和赠饵。指定的鱼饵不可用时禁止自动替换。"""
    pair = next((p for p in targets(home) if p[0]["code"] == target), None)
    if not pair:
        raise CheckinError("目标鱼或水域已不可用，请刷新后重新选择。")
    fish, area = pair
    region = area["region"]
    spots = fish_spots(region, target)
    selected = next((s for s in spots if s["code"] == spot), None) if spot else spots[0]
    if not selected:
        raise CheckinError("该钓点不适合目标鱼，请重新选择。")

    options = bait_options(home)
    if bait_code is not None:
        options = [o for o in options if o["bait"]["code"] == bait_code]
        if not options:
            raise CheckinError("指定鱼饵已用完或不可用，请重新选饵。")
    if not options:
        raise CheckinError("当前没有可用鱼饵。")
    temperament = fish["temperament"].strip().casefold()
    for option in options:
        preference = option["bait"]["preference"].strip().casefold()
        option["match"] = bool(temperament) and preference == temperament
    selected_bait = min(options, key=lambda o: (not o["match"], o["cost"], -o["gifts"], int(o["bait"]["price"])))
    return dict(fish=fish, area=area, spot=selected, spots=spots, special=target in selected["specialFish"],
                manual=bait_code is not None, **selected_bait)


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def wait_until(deadline):
    """按单调时钟等待，线程调度延迟不会逐步累积。"""
    remaining = deadline - monotonic()
    if remaining > 0:
        sleep(remaining)


def hook(session, thrown_at):
    """按抛竿回执计时，记录实际提竿时刻。先提竿，再处理可能需要补取的收线参数。"""
    bite = int(session["biteAfterMs"])
    window = int(session["biteWindowMs"])
    if bite < 0 or window <= 0:
        raise CheckinError("咬钩时间无效，请核对本竿。")
    wait_until(thrown_at + (bite + min(250, window / 2)) / 1000)
    elapsed = int((monotonic() - thrown_at) * 1000)
    return dict(hookAtMs=elapsed if bite <= elapsed < bite + window else -1, durationTicks=0, inputs=[])


# 从网页的张力条读取近似分界，黄、红两区均须松手。API 没有逐步张力读数。
GREEN_START, YELLOW_START, RED_START = 7, 72, 84
INPUT_LIMIT = 400


class LineControl:
    """本机张力估算。每步用实际按键推进，重新接管同一竿时可从头重放。"""

    def __init__(self, fight, caution=0):
        control = int(fight.get("control", 24))
        difficulty = int(fight.get("difficulty", 1))
        self.pattern = int(fight.get("pattern", 0))
        self.seed = int(fight.get("seed", 0))
        # 按已实测的控制力 24、难度 1 作为基线。强鱼、低控制力、上次断线都增加留量。
        self.risk = max(-0.12, min(0.65, (difficulty - 1) * .14 + (24 - control) * .01 + caution * .14))
        self.tension = 39.0  # 没有初值字段，以指南配图的绿区读数作为估算起点。
        self.tick = self.held_ticks = 0

    def pull(self):
        """按模式和种子错开预留卸力的时段。波峰用于保守估算，实际挣扎由站点判定。"""
        period = (24, 19, 15, 21)[self.pattern % 4]
        phase = (self.tick + self.seed) % period
        return max(0.0, 1 - min(phase, period - phase) / (period / 4))

    def change(self, held, pull):
        # 平静时以轻鱼练习的收放比例为基准。鱼发力会加速绷紧，松线时张力也下降得更慢。
        load = self.risk * 4 + pull * (2.8 + self.risk * 2)
        return (6.3 if held else -14) + load

    def should_hold(self):
        """黄红区不收线。松线后等到绿区留有余量再按，蓝区及时补收，防止松脱。"""
        if self.tension >= YELLOW_START:
            return False
        if self.tension < GREEN_START:
            return True
        pull = self.pull()
        limit = 2 if pull >= .7 else (3 if self.risk >= .25 else 4)
        if self.held_ticks >= limit or self.tension + self.change(True, pull) >= YELLOW_START:
            return False
        return self.held_ticks > 0 or self.tension <= 52 - 7 * pull

    def advance(self, held):
        self.tension = min(100.0, max(0.0, self.tension + self.change(held, self.pull())))
        self.held_ticks = self.held_ticks + 1 if held else 0
        self.tick += 1

    def replay(self, line):
        """只回放已实际发生的动作，不在已提交的时间段插入按键。"""
        entries = iter(line["inputs"])
        change = next(entries, None)
        held = False
        while self.tick < line["durationTicks"]:
            if change and self.tick == change["tick"]:
                held = change["held"]
                change = next(entries, None)
            self.advance(held)


def reel(line, ticks, fight=None, caution=0, on_progress=None):
    """每 100 ms 重估一次张力。缩短时只截取副本，保留原始记录以便继续。"""
    if line["hookAtMs"] < 0:
        return dict(line)
    if ticks <= 0:
        raise CheckinError("站点未返回有效的收线步数，请核对本竿。")
    changes = line["inputs"]
    if ticks > line["durationTicks"]:
        controller = LineControl(fight or {}, caution)
        controller.replay(line)
        start = monotonic() - controller.tick / 10
        while controller.tick < ticks:
            # 最后一个切换名额留给松手，防止用尽按键额度时仍在拉线。
            held = len(changes) < INPUT_LIMIT - 1 and controller.should_hold()
            if held != bool(controller.held_ticks) and len(changes) < INPUT_LIMIT:
                changes.append({"tick": controller.tick, "held": held})
            meter = dict(tension=round(controller.tension), held=held, surge=controller.pull() >= .7)
            wait_until(start + (controller.tick + 1) / 10)
            # 电脑调度迟到时按真实按键状态跨过已过去的步长，不能补造中途松手。
            end = min(ticks, max(controller.tick + 1, int((monotonic() - start) * 10)))
            while controller.tick < end:
                controller.advance(held)
            line["durationTicks"] = controller.tick
            if on_progress:
                on_progress(meter)
    return dict(hookAtMs=line["hookAtMs"], durationTicks=ticks,
                inputs=[e for e in changes if e["tick"] < ticks])


def next_length(owned, maximum, estimate):
    """仅根据本站明确回复的未完成和已超长边界，确定下一次提交的记录长度。"""
    lo, hi = owned.get("unfinished", 0), owned.get("overrun", maximum + 1)
    if hi <= lo + 1 or owned.get("adjustments", 0) >= 15:
        raise CheckinError("站点未确认收线结束时间，请在渔场核对本竿。")
    if owned.get("adjustments") == 1:
        # 和上一竿相差几步时优先在附近校正，减少无谓的长距离回退。
        if hi <= maximum and hi > 4:
            return hi - 4
        if lo:
            return min(maximum, lo + 4)
    if hi <= maximum:
        return (lo + hi) // 2
    if lo:
        # 站点连续提示尚未结束时延长下一段，限制长时间搏鱼的请求次数。
        return min(maximum, lo + (16 << max(0, owned["adjustments"] - 2)))
    return max(1, min(maximum, estimate))


def line_estimate(fight, previous, caution):
    """同档优先复用钓获耗时。轻鱼练习约需 82～87 步，难度 2 多卸力约 6 步。"""
    key = [int(fight.get("control", 24)), int(fight.get("difficulty", 1)), int(fight.get("pattern", 0)), caution]
    progress = int(fight.get("initialProgress", 600))
    if previous.get("key") != key:
        previous = {"ticks": 87 + round(40 * LineControl(fight, caution).risk), "progress": 600}
    ticks = previous["ticks"] + round((previous["progress"] - progress) / 80)
    return dict(key=key, progress=progress, ticks=ticks)
