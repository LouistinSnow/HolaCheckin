"""农场手动动作。界面与提交阶段共用一份业务报价逻辑。"""

from collections import Counter
from datetime import datetime

from core.settings import CheckinError


def duration_text(seconds):
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def breeding_preview(data, intent):
    """按服务器的批次报价确认费用。领取绑定任务编号，不能复用原种批次编号。"""
    s, action = data["snapshot"], intent["action"]
    rules, room = s["rules"], s.get("breedingRoom")
    if not s["isOwner"] or not s["opened"] or not room or not rules["enabled"] or rules["readOnly"]:
        raise CheckinError("当前农场的育种室不可用。")
    job = room.get("job")
    guard, fields = {"version": str(s["version"])}, {}
    if action == "CollectBreeding":
        if not job or not job.get("id") or job["id"] != intent.get("id"):
            raise CheckinError("育种任务已变化，请刷新后重新选择。")
        if datetime.fromisoformat(s["serverUtc"]) < datetime.fromisoformat(job["readyUtc"]):
            raise CheckinError("尚未到达育种领取时间。")
        fields["itemId"] = job["id"]
        guard["readyUtc"] = job["readyUtc"]
        text = (f"领取「{job['crop']['name']}」的育种结果？原种将归还仓库，"
                f"有 {job['quote']['successPercent']}% 的概率额外获得 1 颗。无需再次付费。")
    else:
        if not rules["purchasesEnabled"] or job:
            raise CheckinError("当前暂停购买或已有育种任务。")
        if action == "UnlockBreeding":
            if room["unlocked"]:
                raise CheckinError("育种室已解锁。")
            fee = int(rules["breedingUnlockPrice"])
            text = "永久解锁育种室？每次可培育 1 颗种子，开始育种时另行计费。"
        else:
            if not room["unlocked"]:
                raise CheckinError("请先解锁育种室。")
            seed = next((b for b in data["seeds"] if b.get("id") and b["id"] == intent.get("id")), None)
            if not seed or seed["tutorial"] or int(seed["quantity"]) < 1 or not seed.get("breeding"):
                raise CheckinError("该批次无可培育的种子，请刷新仓库。")
            quote = seed["breeding"]
            if str(quote["version"]) != guard["version"]:
                raise CheckinError("育种报价已过期，请刷新农场。")
            fee, seconds, chance = int(quote["fee"]), int(quote["durationSeconds"]), int(quote["successPercent"])
            if seconds <= 0 or not 1 <= chance <= 100:
                raise CheckinError("站点的育种报价不完整，请刷新农场。")
            fields["itemId"] = seed["id"]
            guard.update(quantity=seed["quantity"], quote=quote, crop=seed["crop"]["code"])
            text = (f"培育「{seed['crop']['name']}」？占用 1 颗种子，耗时 {duration_text(seconds)}。\n"
                    f"领取时归还原种，有 {chance}% 的概率额外获得 1 颗同品种种子。")
        balance = int(s["balance"])
        if fee <= 0 or balance < fee:
            raise CheckinError("果果余额不足或育种费用无效。")
        guard.update(fee=fee, balance=balance)
        text += f"\n本次扣除 {fee} 果果，预计余额 {balance - fee} 果果。"
    return {"action": action, "fields": fields, "guard": guard, "text": text}


def trade_quantity(group):
    """输入 group 为一组收成。输出扣除订单预留后的最大可售个数（标量，个）。"""
    return max(0, int(group["quantity"]) - int(group.get("reservedQuantity", 0)))


def steal_reason(neighbor, plot):
    """检查邻居快照 neighbor 中单块土地 plot 的采摘资格。返回原因文本，可采时为空串，无单位。"""
    if not plot["unlocked"]:
        return "未开垦"
    if not plot["crop"]:
        return "空地"
    if not plot["seasonId"]:
        return "本季编号缺失，请刷新农场。"
    if plot["attempted"]:
        return "本季作物已尝试采摘。"
    now = datetime.fromisoformat(neighbor["serverUtc"])
    if not plot["matureUtc"] or datetime.fromisoformat(plot["matureUtc"]) > now:
        return "作物尚未成熟。"
    if any(
        t and datetime.fromisoformat(t) > now
        for t in (plot["protectedUntilUtc"], neighbor["protectionUntilUtc"])
    ):
        return plot.get("stealBlockedReason") or "仍在采摘保护期。"
    # 预计可摘数量是可选字段，能否采摘始终以本次访问获得的服务器资格为准。
    if not plot["canSteal"] or int(plot.get("stealableQuantity", 1)) <= 0:
        return plot.get("stealBlockedReason") or "此地块当前不可采摘。"
    return ""


def steal_fields(neighbor, plot):
    """输入 neighbor 为邻居快照，plot 为单个目标地块。返回含种植季编号及拦截概率（%）的请求字段。"""
    reason = steal_reason(neighbor, plot)
    if reason:
        raise CheckinError(reason)
    # 地块号会跨季复用。手动和托管都同时提交唯一地块和本季种植编号。
    return dict(
        version=neighbor["version"],
        targetUserId=neighbor["ownerId"],
        slots=[int(plot["slot"])],
        itemId=plot["seasonId"],
        expectedCatchPercent=int(neighbor["dogCatchPercent"]),
    )


def action_preview(data, intent):
    """输入 data 为单账号视图、intent 为手动操作选择。输出请求字段、交易条件及确认文字，价格为果果。"""
    s, action = data["snapshot"], intent["action"]
    rules = s["rules"]
    fields, guard = {}, {"version": str(s["version"])}
    if action in {"UnlockBreeding", "StartBreeding", "CollectBreeding"}:
        return breeding_preview(data, intent)
    if action == "BuySeeds":
        crop = next((c for c in rules["crops"] if c["code"] == intent["code"]), None)
        if not (
            crop
            and rules["purchasesEnabled"]
            and crop["enabled"]
            and not crop["orderOnly"]
            and not crop.get("shopGift")
            and int(crop["requiredLevel"]) <= int(s["level"])
        ):
            raise CheckinError("该种子当前不可购买。")
        quantity = intent["quantity"]
        total = quantity * int(crop["seedPrice"])
        if total > int(s["balance"]):
            raise CheckinError("果果不足，请减少购买数量。")
        fields.update(cropCode=crop["code"], quantity=quantity)
        guard.update(amount=total, balance=s["balance"])
        text = f"购买 {crop['name']} 种子 {quantity} 包，花费 {total} 果果。购买后余额 {int(s['balance']) - total}。"
    elif action == "Sell":
        code, price, stolen = intent["group"]
        group = next(
            (
                g
                for g in data["produce"]
                if (g["crop"]["code"], int(g["crop"]["unitPrice"]), g["stolen"]) == (code, price, stolen)
            ),
            None,
        )
        if not group or trade_quantity(group) < intent["quantity"]:
            raise CheckinError("库存或订单预留已变化，请刷新仓库。")
        qty = trade_quantity(group) if intent["all"] else intent["quantity"]
        if not qty:
            raise CheckinError("本组库存均已预留。")
        fields.update(
            saleGroup=dict(cropCode=code, unitPrice=price, stolen=stolen, all=intent["all"]),
            expectedSale=dict(quantity=qty, amount=qty * price),
            preserveOrderProduce=True,
        )
        if not intent["all"]:
            fields["quantity"] = qty
        text = f"出售 {group['crop']['name']} × {qty}，预计到账 {price * qty} 果果。保留订单所需库存。"
    elif action in {"PrepareOrders", "AcceptOrder", "DeliverOrder", "ReplaceOrder", "AbandonOrder"}:
        board = data["board"]
        if not board["enabled"]:
            raise CheckinError("订单板尚未开放。")
        fields["version"] = board["version"]
        if action == "PrepareOrders":
            if not board["needsRefresh"]:
                raise CheckinError("当前订单板无需生成。")
            text = "生成或刷新今日订单，已接受的订单保留。"
        else:
            order = next((o for o in board["items"] if o["id"] == intent["id"]), None)
            if not order or order["completedUtc"]:
                raise CheckinError("该订单已完成或不在当前订单板。")
            accepted = bool(order["acceptedUtc"])
            if action in ("ReplaceOrder", "AcceptOrder") and (
                accepted or order["status"].lower() != "available"
            ):
                raise CheckinError("请选择可接的订单。")
            if action == "ReplaceOrder" and not int(board["replacementsLeft"]):
                raise CheckinError("今日换单次数已用完。")
            if action in ("DeliverOrder", "AbandonOrder") and not accepted:
                raise CheckinError("请先接受此订单。")
            if action == "DeliverOrder" and not order["canDeliver"]:
                raise CheckinError("订单所需的库存还不足。")
            fields["itemId"] = order["id"]
            guard["accepted"] = accepted
            label = {"ReplaceOrder": "更换", "AcceptOrder": "接受", "DeliverOrder": "交付", "AbandonOrder": "放弃"}[
                action
            ]
            needs = "、".join(f"{i['crop']['name']} × {i['quantity']}" for i in order["items"])
            text = (
                f"{label}「{order['customer']['title']}」？\n{needs}\n货款 {order['saleValue']} 果果 · "
                f"经验 {order['experience']} · 加奖 {order['bonus']} 果果或种子回礼"
            )
    else:
        neighbor = intent.get("owner")
        target = data["neighbor"] if neighbor else s
        if not target or (neighbor and target["ownerId"] != neighbor):
            raise CheckinError("邻居的农场状态已变化。")
        slots = intent["slots"]
        plots = {int(p["slot"]): p for p in target["plots"]}
        chosen = [plots[slot] for slot in slots if slot in plots]
        if not chosen or len(chosen) != len(slots) or any(not p["unlocked"] for p in chosen):
            raise CheckinError("请选择已开垦的地块。")
        fields.update(slots=slots, version=target["version"])
        guard["seasons"] = [p["seasonId"] for p in chosen]
        if neighbor:
            fields["targetUserId"] = neighbor
            guard["owner"] = target["ownerName"]
        where = "、".join(str(x) for x in slots) + " 号地"
        if action == "Plant":
            batch = next((b for b in data["seeds"] if b["id"] == intent["id"]), None)
            if not batch or int(batch["quantity"]) < len(slots) or any(p["crop"] for p in chosen):
                raise CheckinError("空地或所选批次的种子不足。")
            fields["itemId"] = batch["id"]
            text = f"在 {where} 种植 {batch['crop']['name']}，使用 {len(slots)} 包种子。"
        elif action == "Harvest":
            now = datetime.fromisoformat(s["serverUtc"])
            if any(
                not p["crop"] or not p["matureUtc"] or datetime.fromisoformat(p["matureUtc"]) > now
                for p in chosen
            ):
                raise CheckinError("仅可收获成熟作物。")
            text = f"收获 {where} 的成熟作物，收成存入仓库。"
        elif action == "Water":
            if neighbor and not target["rules"]["allowNeighborWater"]:
                raise CheckinError("该农场不允许邻居浇水。")
            now = datetime.fromisoformat(target["serverUtc"])
            if any(
                not p["crop"]
                or int(p["waterCount"]) >= int(p["maxWaters"])
                or (p["matureUtc"] and datetime.fromisoformat(p["matureUtc"]) <= now)
                for p in chosen
            ):
                raise CheckinError("请选择生长中且还有浇水次数的作物。")
            if neighbor:
                fields["itemId"] = chosen[0]["seasonId"]
            guard["counts"] = [p["waterCount"] for p in chosen]
            text = f"为{target['ownerName'] if neighbor else '自家'}的 {where} 浇水。"
        elif action == "Steal":
            if not neighbor or len(chosen) != 1:
                raise CheckinError("请在邻居农场选中一块成熟地。")
            plot = chosen[0]
            fields = steal_fields(target, plot)
            guard["fine"] = int(rules["catchFine"])
            text = (
                f"到 {target['ownerName']} 的 {where} 偷菜？预计可摘 {plot['crop']['name']} × "
                f"{plot.get('stealableQuantity','待结算')}。\n看门狗拦截概率 {target['dogCatchPercent']}%，"
                f"拦截扣 {rules['catchFine']} 果果，冷却 {rules['catchCooldownMinutes']} 分钟。"
            )
        else:
            raise CheckinError("农场不支持此操作。")
    return {"action": action, "fields": fields, "guard": guard, "text": text}


def growing_yields(snapshot):
    """输入 snapshot 为自家农场快照，返回各作物当前预计净收成（个）。"""
    growing = Counter()
    for plot in snapshot["plots"]:
        if plot["crop"] and not plot["crop"].get("shopGift"):
            growing[plot["crop"]["code"]] += max(0, int(plot.get("yield") or 0) - int(plot.get("stolen") or 0))
    return growing


def order_demand(board):
    """合并已接未交订单。相同品种共用同一份库存。"""
    stock, need = Counter(), Counter()
    for o in board["items"]:
        if not o["acceptedUtc"] or o["completedUtc"]:
            continue
        for item in o["items"]:
            code = item["crop"]["code"]
            stock[code] = max(stock[code], int(item["owned"]))
            need[code] += int(item["quantity"])
    return need - stock


def order_shortages(board, snapshot):
    """返回按品种扣除库存与在田净收成后的缺口。"""
    return order_demand(board) - growing_yields(snapshot)
