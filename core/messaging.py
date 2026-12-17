"""消息中心的请求白名单。私聊、通知和装扮沿用桌面个人令牌，通讯录走独立站点会话。"""

import json
from urllib.parse import quote, urlencode

from core.api import HolaApi, close_connection
from core.settings import CheckinError, identity_key, origin_setting

CONV = "conversations/{c}"
MSG = CONV + "/messages/{m}"
# 方法、资源、成功回执的类型。布尔响应必须为 true，空白或 false 不可当作已发送。
ROUTES = {
    "inbox": ("GET", "inbox", dict),
    "unread": ("GET", "unread", int),
    "search": ("GET", "users", list),
    "private": ("POST", "direct-conversations", str),
    "group": ("POST", "groups", str),
    "manage": ("POST", "groups/{c}/actions", bool),
    "chat": ("GET", CONV, dict),
    "messages": ("GET", CONV + "/messages", list),
    "item": ("GET", MSG, dict),
    "context": ("GET", MSG + "/context", dict),
    "thread": ("GET", MSG + "/thread", dict),
    "send": ("POST", CONV + "/messages", bool),
    "card": ("POST", CONV + "/cards", bool),
    "forward": ("POST", CONV + "/forwards", bool),
    "react": ("PUT", MSG + "/reaction", bool),
    "vote": ("PUT", MSG + "/vote", bool),
    "claim": ("PUT", MSG + "/red-packet/claim", int),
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
    if op in ("notices", "readAll", "readOne"):
        return "notice"
    return {"me": "profile", "catches": "fishing"}.get(op, "chat")


def perform(api, op, args):
    method, template, expected = ROUTES[op]
    path = template.format(**{key: segment(args.get(key)) for key in ("c", "m") if "{"+key+"}" in template})
    if not path.startswith("/"):
        path = "/api/messaging/" + path
    body = args.get("body")
    if body is not None and (not isinstance(body, dict) or method == "GET"):
        raise CheckinError("消息请求格式不正确。")
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")) if body is not None else None
    status, result = api.request_json(method, path, query=args.get("query"), body=payload)
    info = result if isinstance(result, dict) else None
    if status != 200 or (info and (info.get("succeeded") is False or info.get("error"))):
        if status in (401, 403):
            raise CheckinError(f"请检查令牌的 {module_for(op)} 权限或当前账号的访问范围。")
        raise CheckinError(api.reason(status, info))
    if expected is int and isinstance(result, str) and result.isdecimal():
        result = int(result)
    if type(result) is not expected or result is False or result == "":
        raise CheckinError("站点没有确认本次操作，请刷新核对。")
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
    if op == "checkout" and (not result.get("operationId") or result.get("operationId") != body.get("operationId")):
        raise CheckinError("商城回执与订单不符，请先核对余额和抽卡记录。")
    return result


def request(account, op, args):
    try:
        api = HolaApi(origin_setting(), module_for(op))
        if identity_key(api.origin, api.token) != account:
            raise CheckinError("站点或令牌已更换，请重新打开会话。")
        return perform(api, op, args)
    finally:
        close_connection()
