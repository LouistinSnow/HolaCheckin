"""消息中心的请求白名单。私聊、通知和装扮沿用桌面个人令牌，通讯录走独立站点会话。"""

import json
from urllib.parse import quote, urlencode

from core.api import HolaApi, close_connection, operation_id, same_operation
from core.settings import CheckinError, identity_key, origin_setting

CONV = "conversations/{c}"
MSG = CONV + "/messages/{m}"
CHANNELS = "notifications/channels/"
CHANNEL_FIELDS = {
    "channelMute": "muted", "channelTopic": "enabled", "channelRead": "throughId",
    "walletDelivery": "delivery", "walletThreshold": "threshold",
}
# 方法、资源、解析后回执类型。只有声明为 bool 的操作接受 204。
ROUTES = {
    "inbox": ("GET", "inbox", dict),
    "unread": ("GET", "unread", int),
    "search": ("GET", "users", list),
    "private": ("POST", "direct-conversations", str),
    "group": ("POST", "groups", str),
    "manage": ("POST", "groups/{c}/actions", bool),
    "member": ("PUT", "groups/{c}/members/{u}/settings", bool),
    "chat": ("GET", CONV, dict),
    "messages": ("GET", CONV + "/messages", list),
    "item": ("GET", MSG, dict),
    "context": ("GET", MSG + "/context", dict),
    "thread": ("GET", MSG + "/thread", dict),
    "recalls": ("GET", CONV + "/recalls", list),
    "recall": ("PUT", MSG + "/recall", dict),
    "bundle": ("POST", CONV + "/forward-bundles", bool),
    "quota": ("GET", "media/quota", dict),
    "stickers": ("GET", "media/stickers", list),
    "sticker": ("PUT", "media/stickers/{media}", bool),
    "imageAccess": ("GET", "media/{media}/access", dict),
    "fileAccess": ("GET", "media/files/{media}/access", dict),
    "send": ("POST", CONV + "/messages", dict),
    "card": ("POST", CONV + "/cards", bool),
    "forward": ("POST", CONV + "/forwards", bool),
    "react": ("PUT", MSG + "/reaction", bool),
    "vote": ("PUT", MSG + "/vote", bool),
    "claims": ("GET", MSG + "/red-packet/claims", list),
    "read": ("PUT", CONV + "/read", bool),
    "mention": ("PUT", CONV + "/mentions/{m}/read", bool),
    "report": ("POST", "messages/{m}/reports", bool),
    "muted": ("PUT", CONV + "/muted", bool),
    "pinned": ("PUT", CONV + "/pinned", bool),
    "blocked": ("PUT", CONV + "/blocked", bool),
    "notices": ("GET", "notifications", list),
    "readAll": ("PUT", "notifications/read", bool),
    "readOne": ("PUT", "notifications/{m}/read", bool),
    "channelMute": ("PUT", CHANNELS + "{channel}/muted", bool),
    "channelTopic": ("PUT", CHANNELS + "{channel}/topics/{topic}", bool),
    "channelRead": ("PUT", CHANNELS + "{channel}/read", bool),
    "walletDelivery": ("PUT", CHANNELS + "wallet/delivery", bool),
    "walletThreshold": ("PUT", CHANNELS + "wallet/threshold", bool),
    "skins": ("GET", "bubble-skins", dict),
    "equip": ("PUT", "bubble-skins/equipped", dict),
    "shop": ("GET", "skin-shop", dict),
    "checkout": ("POST", "skin-shop/checkout", dict),
    "history": ("GET", "skin-shop/history", dict),
    "me": ("GET", "/api/profiles/me", dict),
    "catches": ("GET", "/api/fishing/inventory", dict),
}
PROFILES = {"directory": "", "profile": "{u}", "badges": "{u}/badges", "games": "{u}/games"}


def segment(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 450 or value in (".", "..")
            or any(ch in value for ch in "/\\%\r\n\x00")):
        raise CheckinError("无效的会话、消息或成员编号。")
    return quote(value, safe="")


def profile_path(op, args):
    """只允许网站会话读取指定成员和分页通讯录，包括站点部署在子路径的情况。"""
    route = PROFILES[op]
    if route:
        return "/api/profiles/" + route.format(u=segment(args.get("u")))
    query = {k: v for k, v in args.get("query", {}).items() if k in ("search", "status", "page")}
    return "/api/profiles/?" + urlencode(query)


def module_for(op):
    if op in ("skins", "equip", "shop", "checkout", "history"):
        return "shop"
    if op in ("notices", "readAll", "readOne") or op in CHANNEL_FIELDS:
        return "notice"
    return {"me": "profile", "catches": "fishing"}.get(op, "chat")


def outbound(body):
    """迁移旧待发编号时保留同一 UUID，不在重试中补造编号。"""
    if not isinstance(body, dict):
        raise CheckinError("缺少待发送的消息。")
    body = body.copy()
    previous = body.pop("nonce", None)
    body["operationId"] = operation_id(body.get("operationId", previous))
    if previous is not None and not same_operation(previous, body["operationId"]):
        raise CheckinError("消息操作编号不一致。")
    return body


def packet_request(op, args):
    """仅构造两个本人网页登录操作，调用方不能指定路径、方法或请求头。"""
    path = "/api/messaging/conversations/" + segment(args.get("c"))
    if op == "claim":
        return dict(path=path + "/messages/" + segment(args.get("m")) + "/red-packet/claim", body=None)
    body = outbound(args.get("body"))
    if op != "card" or body.get("kind") != "chat.red-packet" or not isinstance(body.get("data"), dict):
        raise CheckinError("网页登录仅可收发红包。")
    data = body["data"]
    shares, total = data.get("shares"), data.get("total")
    if (type(shares) is not int or type(total) is not int or not 1 <= shares <= total <= 20 * shares
            or data.get("mode") not in ("equal", "lucky") or (data["mode"] == "equal" and total % shares)):
        raise CheckinError("请核对红包金额与份数。")
    return dict(path=path + "/cards", body=body)


def validate_channel_write(op, args):
    """只接受对应接口的单个目标字段。保留站点标识和已读边界的原始大小写。"""
    field = CHANNEL_FIELDS[op]
    body, channel = args.get("body"), args.get("channel")
    if not isinstance(body, dict) or set(body) != {field} or args.get("query"):
        raise CheckinError("请一次修改一项频道设置。")
    value = body[field]
    if channel == "system" and op != "channelRead":
        raise CheckinError("系统通知始终接收，不能设置免打扰。")
    if op in ("walletDelivery", "walletThreshold") and channel != "wallet":
        raise CheckinError("收支范围和金额门槛仅用于钱包频道。")
    if op == "channelTopic" and channel == "wallet":
        raise CheckinError("请在钱包频道设置收支范围。")
    if field in ("muted", "enabled") and type(value) is not bool:
        raise CheckinError("频道开关必须为布尔值。")
    if field == "delivery" and value not in ("expense", "income", "all", "none"):
        raise CheckinError("请选择有效的钱包收支范围。")
    if field == "threshold" and (type(value) is not int or not 0 <= value <= 2147483647):
        raise CheckinError("钱包门槛须为 0 至 2147483647 的整数。")
    if field == "throughId" and (not isinstance(value, str) or not 1 <= len(value) <= 32):
        raise CheckinError("请先查看本频道要标为已读的通知。")


def perform(api, op, args):
    if op not in ROUTES:
        raise CheckinError("个人令牌不支持此操作。")
    method, template, expected = ROUTES[op]
    if op in CHANNEL_FIELDS:
        validate_channel_write(op, args)
    path = template.format(**{key: segment(args.get(key)) for key in ("c", "m", "u", "media", "channel", "topic")
                              if "{"+key+"}" in template})
    if not path.startswith("/"):
        path = "/api/messaging/" + path
    body = args.get("body")
    if body is not None and (not isinstance(body, dict) or method == "GET"):
        raise CheckinError("消息请求格式不正确。")
    if op == "card" and str((body or {}).get("kind", "")).strip().lower() == "chat.red-packet":
        raise CheckinError("收发红包需要本人网页登录。")
    if op in ("send", "card", "forward", "bundle", "checkout"):
        body = outbound(body)
    if op == "bundle":
        ids = body.get("messageIds")
        segment(body.get("sourceConversationId"))
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 20
                or len({segment(item) for item in ids}) != len(ids)):
            raise CheckinError("请选择同一会话内 1 至 20 条不重复的消息。")
    if op == "member":
        if not isinstance(body, dict) or set(body) != {"action", "value", "joinedSequence", "version"}:
            raise CheckinError("请刷新成员信息并重新确认。")
        action, value = body["action"], body["value"]
        if (not isinstance(value, str) or not str(body["version"]).isdecimal()
                or not str(body["joinedSequence"]).isdecimal() or int(body["joinedSequence"]) < 1
                or action not in ("nickname", "hide", "silence")
                or action == "nickname" and (len(value.strip().encode("utf-16-le")) > 48
                                             or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value))
                or action == "hide" and value not in ("true", "false")
                or action == "silence" and value not in ("10", "60", "1440", "10080", "forever", "off")):
            raise CheckinError("请核对群成员设置。")
    if op == "recall" and body is not None:
        raise CheckinError("撤回只需原消息编号。")
    if op == "sticker":
        if (not isinstance(body, dict) or type(body.get("enabled")) is not bool
                or (body["enabled"] and set(body) not in ({"enabled", "messageId"}, {"enabled", "uploadOperationId"}))
                or (not body["enabled"] and len(body) != 1)):
            raise CheckinError("收藏时请选择一个来源，取消收藏无需来源。")
        if "uploadOperationId" in body:
            operation_id(body["uploadOperationId"])
        if "messageId" in body:
            segment(body["messageId"])
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")) if body is not None else None
    status, result = api.request_json(method, path, query=args.get("query"), body=payload)
    info = result if isinstance(result, dict) else None
    if status == 204 and expected is bool and result is None:
        return True
    if op in ("member", "bundle", "sticker") and 200 <= status < 300:
        raise CheckinError("站点未返回预期的空回执，请刷新核对。")
    if op in CHANNEL_FIELDS and 200 <= status < 300:
        raise CheckinError("站点未返回预期的频道回执，请刷新核对。")
    if status != 200 or (info and (info.get("succeeded") is False or info.get("error"))):
        if status in (401, 403):
            raise CheckinError(f"请检查令牌的 {module_for(op)} 权限或当前账号的访问范围。")
        error = CheckinError(api.reason(status, info))
        error.message_code = (info or {}).get("messageError")
        error.retry_after = (info or {}).get("retryAfterSeconds", 0)
        raise error
    if info is not None and op in ("unread", "private", "group"):
        result = info.get("unread" if op == "unread" else "conversationId")
    if expected is int and isinstance(result, str) and result.isdecimal():
        result = int(result)
    if type(result) is not expected or result is False or result == "":
        raise CheckinError("站点没有确认本次操作，请刷新核对。")
    if op == "recall" and (result.get("id") != args["m"] or not result.get("recalledAt")):
        raise CheckinError("撤回回执不完整，请重读原消息。")
    if op == "send":
        if (result.get("conversationId") != args["c"] or result.get("operationId") != body["operationId"]
                or not isinstance(result.get("messageId"), str) or not result["messageId"].strip()
                or not str(result.get("sequence")).isdecimal() or int(result["sequence"]) <= 0):
            raise CheckinError("文字回执不完整或与原请求不符，请核对后重试。")
    if op == "claims":
        rows = []
        for item in result:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or not str(item.get("amount")).isdecimal() or not 1 <= int(item["amount"]) <= 20):
                raise CheckinError("站点返回的红包明细不完整，请刷新重试。")
            rows.append(dict(name=item["name"], avatarKey=item.get("avatarKey"), amount=int(item["amount"]),
                             mine=item.get("mine") is True, bestLuck=item.get("bestLuck") is True))
        return rows
    if op == "me":
        if not result.get("userId") or result.get("isSelf") is False:
            raise CheckinError("无法核对当前用户。")
        return {k: result.get(k) for k in ("userId", "displayName", "userName", "avatarKey")}
    if op == "checkout" and not same_operation(result.get("operationId"), body["operationId"]):
        raise CheckinError("商城回执与订单不符，请先核对余额和抽卡记录。")
    return result


def request(account, op, args):
    try:
        api = HolaApi(origin_setting(), module_for(op))
        if identity_key(api.origin, api.token) != account:
            raise CheckinError("站点或令牌已更换，请重新打开会话。")
        result = perform(api, op, args)
        if op == "inbox" and args.get("query", {}).get("take") == 200:
            # 多页期间新消息会让会话跨页移动。最后再读首页以更新摘要。
            rows = result["conversations"]
            by_id = {row["id"]: row for row in rows}
            skip = 0
            while len(rows) == 200:
                skip += 200
                rows = perform(api, op, {"query": {"skip": skip, "take": 200}})["conversations"]
                size = len(by_id)
                for row in rows:
                    by_id.setdefault(row["id"], row)
                if size == len(by_id):
                    break
            if skip:
                result = perform(api, op, args)
                latest = {row["id"]: row for row in result["conversations"]}
                result["conversations"] = list(latest.values()) + [v for k, v in by_id.items() if k not in latest]
        return result
    finally:
        close_connection()
