"""图鉴、渔场榜单和本人勋章。只读模型不参与交易、托管或授予判定。"""

from datetime import datetime

from hola_sdk import HolaApiError, HolaClient, HolaTransportError

from core.api import HolaApi, retry_delay
from core.settings import BEIJING, CheckinError, identity_key


MODULES = {"atlas": "farm", "catches": "fishing", "species": "fishing", "king": "fishing", "badges": "badges"}
SOURCES = {"shop": "种子商店", "order": "订单奖励", "gift": "商城赠种", "history": "历史品种"}
QUALITIES = {"bronze": "青铜", "silver": "白银", "gold": "黄金", "platinum": "铂金", "stellar": "星耀"}
ACTIONS = {"unlock": "获得", "upgrade": "升级", "revoke": "撤销", "grant": "授予", "restore": "恢复"}


def number(value):
    """处理站点以数字或十进制文本返回的非负整数，避免浮点精度丢失。"""
    if not isinstance(value, (int, str)) or not str(value).isascii() or not str(value).isdecimal():
        raise ValueError
    return int(value)


def flag(value):
    if type(value) is not bool:
        raise ValueError
    return value


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    return value


def items(data, key="items"):
    rows = data[key]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError
    return rows


def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError
    return dt.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def atlas(data):
    rows = []
    seen = set()
    for entry in items(data, "entries"):
        crop, source = entry["crop"], text(entry["source"])
        code = text(crop["code"])
        if code in seen:
            raise ValueError
        seen.add(code)
        # 图鉴只保留展示信息。仓库和出售确认始终使用库存批次的单价。
        rows.append(dict(code=code, name=text(crop["name"]), harvested=flag(entry["harvested"]),
                         source=source, description=crop.get("description") or "",
                         seed=number(crop["seedPrice"]) if source == "shop" and "seedPrice" in crop else None,
                         reference=number(crop["unitPrice"]) if "unitPrice" in crop else None,
                         level=number(crop["requiredLevel"]) if "requiredLevel" in crop else None,
                         minutes=number(crop["growthMinutes"]) if "growthMinutes" in crop else None,
                         quantity=number(crop["yield"]) if "yield" in crop else None))
    return dict(items=rows, harvested=sum(row["harvested"] for row in rows))


def measurement(value, metric):
    if metric == "length":
        return f"{value // 10:,}.{value % 10} cm"
    return f"{value:,} g" if metric == "weight" else f"{value:,} 尾"


def player(row, metric, personal=False):
    rank = None if row["rank"] is None else number(row["rank"])
    if rank == 0 or (not personal and rank is None):
        raise ValueError
    raw = row.get("record")
    record = None
    if raw is not None:
        record = dict(length=measurement(number(raw["lengthMm"]), "length"),
                      weight=measurement(number(raw["weightGrams"]), "weight"),
                      region=text(raw["region"]), spot=text(raw["spot"]), at=stamp(raw["caughtUtc"]))
    return dict(name=text(row["displayName"]), avatar=row.get("avatarKey") or "sprout", rank=rank,
                score=measurement(number(row["score"]), metric), mine=flag(row["isSelf"]), record=record)


def species(data, period, metric):
    if data["period"] != period or data["metric"] != metric:
        raise CheckinError("鱼王榜的统计周期或指标已变化，请刷新。")
    regions, spots, rows = {}, {}, []
    for region in items(data, "regions"):
        code = text(region["code"])
        regions[code] = text(region["name"])
        for spot in items(region, "spots"):
            spots[code, text(spot["code"])] = text(spot["name"])
    for group in items(data):
        fish = group["fish"]
        top = player(group["champion"], metric) if group["champion"] is not None else None
        tied = number(group["jointChampions"])
        rows.append(dict(code=text(fish["code"]), name=text(fish["name"]), region=text(fish["region"]),
                         enabled=flag(fish["enabled"]), champion=top, tied=tied))
    if len({row["code"] for row in rows}) != len(rows):
        raise ValueError
    return dict(items=rows, regions=regions, spots=spots, updated=stamp(data["updatedUtc"]))


def fishing_board(data, board, period, metric, fish, page):
    if (data["board"] != board or data["period"] != period or number(data["page"]) != page
            or (board == "king" and (data["metric"] != metric or data["fish"]["code"] != fish))):
        raise CheckinError("站点返回的榜单、鱼种、指标或页码与请求不一致。")
    # 数量榜也可能返回默认 metric=weight，成绩的单位始终为尾。
    unit = metric if board == "king" else "catches"
    size, count = number(data["pageSize"]), number(data["totalCount"])
    pages = max(1, number(data["totalPages"]))
    rows = items(data)
    if not size or page > pages or len(rows) > min(size, count):
        raise ValueError
    return dict(items=[player(row, unit) for row in rows], me=player(data["me"], unit, personal=True),
                page=page, pages=pages, total=count, eligible=flag(data["canRank"]),
                updated=stamp(data["updatedUtc"]), rewards=[])


def tier_info(tier):
    return dict(name=text(tier["name"]), quality=text(tier["quality"]), target=number(tier["target"]))


def badges(data):
    if data["isSelf"] is not True:
        raise CheckinError("站点未确认勋章属于当前账号。")
    rows, by_key = [], {}
    for series in items(data, "series"):
        definition = series["definition"]
        key = text(definition["key"])
        if key in by_key:
            raise ValueError
        tiers = sorted((tier_info(t) for t in items(definition, "tiers")), key=lambda t: t["target"])
        award = series["award"]
        revoked = award is not None and flag(award["revoked"])
        # 单纯达到门槛不会在本地点亮勋章。撤销后也不以历史记录恢复。
        current = tier_info(award["tier"]) if award is not None and not revoked else None
        higher = next((t for t in tiers if not current or t["target"] > current["target"]), None)
        # 站点可能为隐藏进度返回 null。保留未知值，不能按零进度计算差额。
        progress = number(series["progress"]) if series["progress"] is not None else None
        result = dict(name=text(definition["name"]), description=definition.get("description") or "",
                      progress=progress, current=current, next=higher, revoked=revoked,
                      acquired=stamp(award["acquiredUtc"]) if current else "", tiers=tiers, display=None)
        by_key[key] = result
        rows.append(result)
    featured = []
    for f in items(data, "featured"):
        row = by_key.get(f["seriesKey"])
        if not row or not row["current"] or row["display"]:
            continue
        fixed = f.get("quality")
        tier = next((t for t in row["tiers"] if t["quality"] == fixed), None) if fixed else row["current"]
        if tier and tier["target"] <= row["current"]["target"]:
            row["display"] = tier
            featured.append(row)
    history = [dict(name=text(r["seriesName"]), tier=text(r["tierName"]), quality=text(r["quality"]),
                    action=text(r["action"]), reason=r.get("reason") or "", at=stamp(r["createdUtc"]))
               for r in items(data, "recentHistory")]
    return dict(items=rows, featured=featured, history=history, limit=number(data["maxFeatured"]),
                owned=sum(bool(row["current"]) for row in rows))


def read_guide(origin, account, view, *, period="all", metric="weight", fish=None, page=1, farm_account=None):
    """每次只请求当前页面所需的一个接口。请求前核对提交查询时的凭据摘要。"""
    if view not in MODULES or type(page) is not int or page < 1:
        raise CheckinError("请选择有效的页面。")
    if view in ("king", "species") and (period not in ("all", "week") or metric not in ("weight", "length")):
        raise CheckinError("鱼王榜仅支持周榜或总榜，按重量或长度比较。")
    if view == "king" and (not isinstance(fish, str) or not fish.strip()):
        raise CheckinError("请选择要查看的鱼种。")
    if view == "catches" and period not in ("all", "week", "month"):
        raise CheckinError("请选择渔获数量的统计周期。")
    module = MODULES[view]
    api = HolaApi(origin, module)
    if account != identity_key(api.origin, api.token):
        raise CheckinError("站点或令牌已切换，请重新打开页面。")
    try:
        with HolaClient(base_url=api.origin, token=api.token, timeout=10, max_read_retries=0) as client:
            if view == "atlas":
                from core.farm_journal import FarmJournal
                journal = FarmJournal()
                journal.account = farm_account
                journal.request("GET")
                try:
                    return atlas(client.farm.get_atlas())
                finally:
                    journal.finish()
            if view == "badges":
                return badges(client.badges.get())
            if view == "species":
                return species(client.fishing.get_species_leaderboard(period=period, metric=metric), period, metric)
            query = dict(board=view, period=period, page=page)
            if view == "king":
                query.update(fish=fish, metric=metric)
            return fishing_board(client.fishing.get_leaderboards(**query), view, period, metric, fish, page)
    except HolaApiError as exc:
        if exc.status_code in (401, 403):
            raise CheckinError(f"请检查当前令牌的 {module} 读取权限。") from None
        raise CheckinError(api.reason(exc.status_code, dict(message=exc.message, code=exc.code,
                           requestId=exc.request_id, retryAfterSeconds=retry_delay(exc.retry_after)))) from None
    except HolaTransportError:
        raise CheckinError("站点暂时无法连接，请稍后刷新。") from None
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise CheckinError("请核对 HTTPS 站点地址，或刷新获取完整的站点数据。") from None
