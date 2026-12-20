"""只读黄金收藏与黄金日志。累计个数、日志条数和可售库存互相独立。"""

from collections import Counter
from datetime import datetime, timedelta

from core.settings import BEIJING, CheckinError, FarmRateLimited


def collection(snapshot, atlas=()):
    crops = {c["code"]: c for c in snapshot["rules"].get("crops", [])}
    crops.update((e["crop"]["code"], e["crop"]) for e in atlas)
    found = {row["code"]: row for row in snapshot.get("goldens") or []}
    for code, row in found.items():
        crops.setdefault(code, row["crop"])
    rows = []
    for code, crop in crops.items():
        item = found.get(code, {})
        count = int(item.get("count", 0))
        chance = crop.get("goldenChancePercent")
        rows.append(dict(code=code, crop=crop, name=crop["name"], count=count, chance=chance,
                         firstUtc=item.get("firstUtc"), lastUtc=item.get("lastUtc")))
    return sorted(rows, key=lambda x: (x["count"] == 0, -x["count"], x["code"]))


def increments(before, after, harvested):
    if before is None or after is None:
        return []
    previous = {r["code"]: int(r["count"]) for r in before}
    changes = []
    for row in after:
        code = row["code"]
        diff = int(row["count"]) - previous.get(code, 0)
        if code in harvested and diff > 0:
            changes.append(dict(code=code, name=row["crop"]["name"], quantity=diff))
    return changes


def golden_history(read, now):
    today = datetime.fromisoformat(now).astimezone(BEIJING).date()
    start = today - timedelta(days=6)
    counts, seen = Counter(), set()
    # 按站点倒序分页。遇到重复页或过多记录时标明部分统计，仍可从操作记录翻页。
    for page in range(1, 21):
        result = read("logs", {"category": "golden", "page": page})
        n = len(seen)
        for row in result["items"]:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            day = datetime.fromisoformat(row["createdUtc"]).astimezone(BEIJING).date()
            if day < start:
                return counts[today], sum(counts.values()), True
            if day <= today:
                counts[day] += 1
        if page >= int(result["totalPages"]):
            return counts[today], sum(counts.values()), True
        if len(seen) == n:
            break
    return counts[today], sum(counts.values()), False


def details(snapshot, read):
    warnings = []
    entries = []
    limited = False
    try:
        entries = read("atlas")["entries"]
    except (CheckinError, KeyError, TypeError, ValueError) as exc:
        limited = isinstance(exc, FarmRateLimited)
        warnings.append("图鉴暂不可用，仅列出农场快照中的品种。")
    stats = None
    if not limited:
        try:
            stats = golden_history(read, snapshot["serverUtc"])
        except (CheckinError, KeyError, TypeError, ValueError):
            warnings.append("黄金日志暂不可用。")
    return dict(rows=collection(snapshot, entries), stats=stats, warning=" ".join(warnings))


def match_crop(text, rows):
    matches = [r for r in rows if r["name"] and r["name"] in text and r["count"] > 0]
    return matches[0] if len(matches) == 1 else None
