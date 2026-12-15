"""按站点隔离的 Hola 客户端。每次业务操作内复用已连接的 HTTP 会话。"""

from datetime import date
from hashlib import sha256
import http.client
import json
from urllib.parse import urlencode
from threading import local

from core.settings import CheckinError, get_option, set_option, identity_key, parse_origin, token_for


_connections = local()


def close_connection():
    """释放当前工作线程的直连会话。无输入，无返回值。"""
    client = getattr(_connections, "client", None)
    if client is not None:
        client.close()
        _connections.client = None


class HolaApi:
    """面向当前 Hola 账号的签到和果果接口客户端。"""

    def __init__(self, origin, module="checkin"):
        """初始化接口。origin 为标量基址，module 为令牌权限模块名。无返回值。"""
        self.origin, self.url = parse_origin(origin)
        self.module = module
        self.token = token_for(self.origin)
        if not self.token:
            raise CheckinError(f"请在「设置令牌」中填写具备 {module} 权限的 Hola 个人令牌。")

    def request(self, method, endpoint, query=None, body=None):
        """发送一次请求。method、endpoint 为标量字符串，query 为查询映射，body 为 JSON 字符串。

        输出 (status, data)，status 为无量纲 HTTP 状态码，data 为解析出的对象或 None。
        """
        status, data = self.request_json(method, endpoint, query, body)
        return status, data if isinstance(data, dict) else None

    def request_json(self, method, endpoint, query=None, body=None):
        """消息接口也会返回数组、布尔回执、会话编号和未读数，保留原始 JSON 类型。"""
        connection = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        path = self.url.path.rstrip("/") + endpoint
        if query:
            path += "?" + urlencode(query)
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        # 直连当前基址，HTTP 重定向只作为响应返回。
        # 独立线程、独立基址。只有 GET 可以在复用连接已关闭时透明重试。
        for attempt in range(2 if method == "GET" else 1):
            client = getattr(_connections, "client", None)
            if client is None or _connections.origin != self.origin:
                close_connection()
                client = connection(self.url.hostname, self.url.port, timeout=10)
                _connections.client, _connections.origin = client, self.origin
            try:
                payload = body.encode("utf-8") if body is not None else None
                client.request(method, path, body=payload, headers=headers)
                response = client.getresponse()
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    close_connection()
                    raise CheckinError("站点响应过大，请缩小查询范围。")
                break
            except (OSError, ValueError, http.client.HTTPException) as exc:
                close_connection()
                if (
                    attempt == 0
                    and method == "GET"
                    and isinstance(exc, (ConnectionError, http.client.RemoteDisconnected))
                ):
                    continue
                raise CheckinError(f"Hola 请求未获完整响应（{type(exc).__name__}）。") from None
        try:
            data = json.loads(raw) if raw else None
        except (ValueError, UnicodeError):
            data = None
        return response.status, data

    def reason(self, status, data):
        """提取界面提示。status 为 HTTP 状态码，data 为响应对象，返回标量提示字符串。"""
        if status == 308:
            return "Hola 返回 HTTP 308。请在「设置站点」中核对网页使用的 HTTPS 基址及端口，切站后需重新设置令牌。"
        detail = (data or {}).get("error") or (data or {}).get("detail") or (data or {}).get("message")
        if isinstance(detail, str):
            return detail.replace(self.token, "[令牌]")
        if status in (401, 403):
            return f"HTTP {status}。请核对令牌有效期和 {self.module} 权限。"
        return f"Hola 返回 HTTP {status}。"

    def fruit_data(self, method, path, query=None):
        """调用果果接口。method 和 path 为标量字符串，query 为可选查询映射，返回 JSON 对象。"""
        status, data = self.request(method, path, query=query)
        if status != 200:
            raise CheckinError(self.reason(status, data))
        if data is None:
            raise CheckinError("服务端响应缺少账户数据。")
        return data

    def wallet(self):
        """查询可用果果余额、今日耕种状态和连续天数。返回账户概览对象，金额单位为果果。"""
        data = self.fruit_data("GET", "/api/fruit/wallet", {"includeTransactions": "false"})
        if data.get("balance") is None:
            raise CheckinError("服务端响应缺少果果余额。")
        return data

    def wallet_profile(self):
        """两个只读模块分别授权。仅保留展示所需字段，丢弃联系方式和商城库存。"""
        def read(path):
            try:
                status, data = self.request("GET", path)
            except CheckinError:
                return {}
            return data if status == 200 and isinstance(data, dict) else {}

        def text(value):
            return value.strip() if isinstance(value, str) else ""

        profile = read("/api/profiles/me")
        if profile.get("isSelf") is False:
            profile = {}
        shop = read("/api/messaging/skin-shop").get("personalization")
        shop = shop if isinstance(shop, dict) else {}
        result = {key: text(profile.get(key)) for key in ("displayName", "userName", "avatarKey")}
        for category in ("avatar", "card"):
            entry = shop.get(category)
            entry = entry if isinstance(entry, dict) else {}
            key = result.get(category + "Key") or text(entry.get("equipped"))
            skins = entry.get("skins")
            result[category + "Key"] = key
            result[category + "Name"] = next(
                (text(s.get("name")) for s in (skins if isinstance(skins, list) else [])
                 if isinstance(s, dict) and s.get("key") == key), ""
            )
        return result

    def statement(self, start, end, direction="all", after=None):
        """查询一页账单。start、end 为北京时间日期，direction 为收支方向，after 为游标或 None。

        返回流水、下一页游标和日期区间合计。金额单位为果果。
        """
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last:
            raise CheckinError("截止日期须等于或晚于起始日期。")
        query = {"start": first.isoformat(), "end": last.isoformat(), "direction": direction}
        if after:
            query["after"] = after
        data = self.fruit_data("GET", "/api/fruit/statement", query)
        if "items" not in data or "income" not in data or "expense" not in data:
            raise CheckinError("服务端响应缺少账单明细或区间合计。")
        return data

    def cultivate(self):
        """提交今日耕种。无输入，返回是否新领取、余额和连续天数，金额单位为果果。"""
        data = self.fruit_data("POST", "/api/fruit/cultivation")
        if data.get("alreadyCultivated") is not True and data.get("succeeded") is not True:
            raise CheckinError(self.reason(200, data) if data.get("error") else "Hola 尚未确认耕种成功。")
        if data.get("balance") is None:
            raise CheckinError("耕种已确认，请刷新钱包查看余额。")
        return data

    def account(self):
        """读取签到绑定。返回与当前绑定账号对应的标量摘要，无单位。"""
        status, data = self.request("GET", "/api/checkin/binding")
        if status == 204:
            raise CheckinError("当前 Hola 账号尚未绑定签到服务。")
        if status != 200 or not (data or {}).get("applicationUserId"):
            raise CheckinError(self.reason(status, data))
        account = sha256(data["applicationUserId"].encode("utf-8")).hexdigest()
        key = identity_key(self.origin, self.token)
        if get_option(key) != account:
            set_option(key, account)
        return account

    def quote(self, day, chosen_at=None):
        """试算一笔签到。day 为标量北京时间日期，chosen_at 为标量历史时间或 None。

        返回标量整数果果费用，服务拒绝时报告原因。
        """
        query = {"targetDate": day, "isMakeUp": "true" if chosen_at is not None else "false"}
        if chosen_at is not None:
            query["targetTime"] = chosen_at.strftime("%H:%M:%S")
        status, data = self.request("GET", "/api/checkin/quote", query=query)
        if status != 200 or not data or data.get("allowed") is not True:
            raise CheckinError(self.reason(status, data))
        if data.get("isMakeUp") is not (chosen_at is not None) or data.get("targetDate") != day:
            raise CheckinError("服务端报价的日期或签到类型与计划不同。")
        try:
            return int(data["fruitCost"])
        except (KeyError, TypeError, ValueError):
            raise CheckinError("服务端报价缺少可用的果果金额。") from None

    def calendar(self):
        """读取补签日历的打包费和同日上限。返回单个服务端对象，费用以果果计。"""
        status, data = self.request("GET", "/api/checkin/calendar")
        if status != 200 or not data:
            raise CheckinError(self.reason(status, data))
        return data
