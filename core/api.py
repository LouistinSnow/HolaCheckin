"""按站点隔离的 Hola 客户端。每次业务操作内复用已连接的 HTTP 会话。"""

from datetime import date, datetime, time, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from uuid import UUID
from hashlib import sha256
import http.client
import json
from urllib.parse import urlencode
from threading import local

from hola_sdk import HolaApiError, HolaClient, HolaTransportError

from core.settings import CheckinError, ReadUnavailable, get_option, set_option, identity_key, parse_origin, token_for


_connections = local()


def retry_delay(value):
    """Retry-After 可用秒数或 HTTP 日期表示。超过一天的等待不在本次窗口内重试。"""
    value = (value or "").strip()
    if value.isascii() and value.isdecimal():
        return min(86400, int(value)) if len(value) < 10 else 86400
    if value:
        try:
            delta = parsedate_to_datetime(value) - datetime.now(timezone.utc)
            return min(86400, max(0, ceil(delta.total_seconds())))
        except (ValueError, TypeError, OverflowError):
            pass
    return 0


def history_page(data):
    """只保留展示字段。同一时间的多笔签到必须按各自的记录编号展示。"""
    try:
        page, pages, count = (int(data[k]) for k in ("page", "totalPages", "totalCount"))
        size = int(data["pageSize"])
        if (size <= 0 or count < 0 or pages < 0 or not 1 <= page <= max(1, pages)
                or not isinstance(data["items"], list) or len(data["items"]) > min(count, size)):
            raise ValueError
        rows = []
        for item in data["items"]:
            if (not isinstance(item["id"], str) or not item["id"] or type(item["isMakeUp"]) is not bool
                    or item["status"] not in ("pending", "succeeded", "refunded")
                    or not str(item["fruitCost"]).isdecimal()):
                raise ValueError
            rows.append(dict(id=item["id"], date=date.fromisoformat(item["date"]).isoformat(),
                             time=time.fromisoformat(item["time"]).isoformat(), isMakeUp=item["isMakeUp"],
                             fruitCost=int(item["fruitCost"]), status=item["status"]))
        return dict(items=rows, page=page, totalPages=max(1, pages), totalCount=count)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise CheckinError("站点签到历史格式异常，请刷新重试。") from None


def close_connection():
    """释放当前工作线程的直连会话。无输入，无返回值。"""
    client = getattr(_connections, "client", None)
    if client is not None:
        client.close()
        _connections.client = None


def not_submitted(status, data):
    """只说明这一次部署期间的请求，绝不能覆盖更早的不确定结果。"""
    return (status == 503 and isinstance(data, dict) and data.get("submitted") is False
            and data.get("code") in ("deployment_draining", "deployment_maintenance"))


def operation_id(value):
    """允许旧 UUID 的两种写法。其他输入不生成替代编号。"""
    if isinstance(value, str):
        try:
            uid = UUID(value)
        except ValueError:
            pass
        else:
            if uid.int and value.lower() in (uid.hex, str(uid)):
                return uid.hex
    raise CheckinError("操作编号无效，请核对原请求。")


def same_operation(left, right):
    try:
        return operation_id(left) == operation_id(right)
    except CheckinError:
        return False


def page_info(data, default_size, default_page=1):
    """部分接口仍使用旧 total。以服务端校正后的页码、总页数为准。"""
    count = int(data.get("totalCount", data.get("total", 0)))
    size = max(1, int(data.get("pageSize") or default_size))
    pages = max(1, int(data.get("totalPages") or (count + size - 1) // size))
    return max(1, int(data.get("page") or default_page)), pages, count


class HolaApi:
    """面向当前 Hola 账号的签到和果果接口客户端。"""

    request_observer = None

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
                if self.request_observer is not None:
                    self.request_observer(method)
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
                error = ReadUnavailable if method == "GET" else CheckinError
                raise error(f"Hola 请求未获完整响应（{type(exc).__name__}）。") from None
        try:
            data = json.loads(raw) if raw else None
        except (ValueError, UnicodeError):
            data = None
        self.retry_after = 0
        if response.status >= 400:
            data = data if isinstance(data, dict) else {}
            self.retry_after = retry_delay(response.getheader("Retry-After"))
            if self.retry_after:
                data["retryAfterSeconds"] = self.retry_after
            if message_code := response.getheader("X-Hola-Message-Error"):
                data["messageError"] = message_code
            if request_id := response.getheader("X-Request-Id"):
                data.setdefault("requestId", request_id)
        return response.status, data

    def reason(self, status, data):
        """提取界面提示。status 为 HTTP 状态码，data 为响应对象，返回标量提示字符串。"""
        if status == 308:
            return "Hola 返回 HTTP 308。请在「设置站点」中核对网页使用的 HTTPS 基址及端口，切站后需重新设置令牌。"
        info = data if isinstance(data, dict) else {}
        detail = info.get("error") or info.get("detail") or info.get("message")
        if not isinstance(detail, str):
            detail = (f"HTTP {status}。请核对令牌有效期和 {self.module} 权限。"
                      if status in (401, 403) else f"Hola 返回 HTTP {status}。")
        for key, title in (("code", "错误码"), ("errorField", "字段"), ("requestId", "请求号")):
            if info.get(key):
                detail += f"  {title} {info[key]}"
        if info.get("retryAfterSeconds"):
            detail += f"  请在 {info['retryAfterSeconds']} 秒后再试。"
        return detail.replace(self.token, "[令牌]")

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

    def statement(self, start, end, direction="all", after=None, snapshot=None):
        """查询一页账单。start、end 为北京时间日期，direction 为收支方向，after 为游标或 None。

        返回流水、下一页游标和日期区间合计。金额单位为果果。
        """
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last:
            raise CheckinError("截止日期须等于或晚于起始日期。")
        query = {"start": first.isoformat(), "end": last.isoformat(), "direction": direction}
        if after:
            query["after"] = after
        if snapshot is not None:
            query["snapshot"] = str(snapshot)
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

    def check_read(self, status, data):
        if status in (408, 429) or status >= 500:
            raise ReadUnavailable(self.reason(status, data), getattr(self, "retry_after", 0))
        if status != 200:
            raise CheckinError(self.reason(status, data))

    def account(self):
        """读取签到绑定。返回与当前绑定账号对应的标量摘要，无单位。"""
        status, data = self.request("GET", "/api/checkin/binding")
        if status == 204:
            raise CheckinError("当前 Hola 账号尚未绑定签到服务。")
        self.check_read(status, data)
        if not isinstance((data or {}).get("applicationUserId"), str) or not data["applicationUserId"]:
            raise CheckinError("站点未返回签到账号。")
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
        self.check_read(status, data)
        if not data or data.get("allowed") is not True:
            raise CheckinError(self.reason(status, data))
        if data.get("isMakeUp") is not (chosen_at is not None) or data.get("targetDate") != day:
            raise CheckinError("服务端报价的日期或签到类型与计划不同。")
        try:
            return int(data["fruitCost"])
        except (KeyError, TypeError, ValueError):
            raise CheckinError("服务端报价缺少可用的果果金额。") from None

    def _read_checkin(self, page=None):
        """仅用 SDK 做只读查询。连接和凭据不跨账号共享，复查由计划任务统一控制。"""
        self.retry_after = 0
        try:
            with HolaClient(base_url=self.origin, token=self.token, timeout=10, max_read_retries=0) as client:
                if page is None:
                    return client.checkin.get_calendar()
                return client.checkin.get_history(page=page)
        except HolaApiError as exc:
            self.retry_after = retry_delay(exc.retry_after)
            self.check_read(exc.status_code, dict(code=exc.code, message=exc.message, requestId=exc.request_id,
                                                  errorField=exc.error_field, retryAfterSeconds=self.retry_after))
        except HolaTransportError as exc:
            raise ReadUnavailable("读取站点签到数据超时或响应不完整。") from exc
        except ValueError:
            raise CheckinError("请检查 HTTPS 站点地址、部署子路径和签到令牌。") from None

    def history(self, page=1):
        if type(page) is not int or page < 1:
            raise CheckinError("页码须为正整数。")
        return history_page(self._read_checkin(page))

    def calendar(self):
        data = self._read_checkin()
        if not isinstance(data, dict) or not isinstance(data.get("days"), list):
            raise ReadUnavailable("站点日历不完整，请稍后重试。")
        return data
