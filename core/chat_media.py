"""桌面消息附件。站点授权地址只在当前工作线程内使用，不传入页面或日志。"""

from base64 import b64decode, b64encode
from datetime import datetime, timezone
import http.client
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from PIL import Image

from core.api import HolaApi, close_connection, operation_id, retry_delay
from core.messaging import perform, segment
from core.settings import CheckinError, identity_key, origin_setting

ROOT = "/api/messaging/media/"
MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
MAX_DISPLAY = 8 * 1024 * 1024  # 管道单次 JSON 上限为 12 MB，预留 Base64 膨胀空间。


def valid_name(name):
    if (not isinstance(name, str) or not name or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', name)
            or name.endswith((" ", ".")) or len(name.encode("utf-16-le")) > 320
            or len(name.encode("utf-8")) > 240 or Path(name).is_reserved()):
        raise CheckinError("文件名不可用，请更名后重新选择。")
    return name


def media_id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value) or not int(value, 16):
        raise CheckinError("媒体编号无效。")
    return value


def validate_upload(quota, name, data, file, replay=False):
    size = len(data)
    if not size:
        raise CheckinError("不能上传空文件。")
    if not replay and (int(quota["usedCount"]) >= int(quota["limitCount"])
                       or size > int(quota["limitBytes"]) - int(quota["usedBytes"])):
        raise CheckinError("今日剩余上传次数或容量不足。")
    if file:
        ext = Path(valid_name(name)).suffix.lower().lstrip(".")
        if not quota.get("filesEnabled") or not ext or ext not in quota["extensions"]:
            raise CheckinError("站点不支持此文件类型。")
        if size > int(quota["maxFileBytes"]):
            raise CheckinError("文件超过站点单文件限制。")
        return "application/octet-stream"
    if size > min(2097152, int(quota["maxImageBytes"])):
        raise CheckinError("图片超过站点单张限制。")
    try:
        with Image.open(BytesIO(data), formats=list(MIME)) as image:
            w, h = image.size
            if max(w, h) > 4096 or w*h > 12_000_000:
                raise CheckinError("图片单边最多 4096 像素，每帧最多 1200 万像素。")
            n = getattr(image, "n_frames", 1)
            if n > 120 or (n > 1 and image.format != "GIF") or (image.format == "GIF" and w*h*n > 24_000_000):
                raise CheckinError("动图仅支持 GIF，最多 120 帧，合计最多 2400 万像素。")
            return MIME[image.format]
    except (OSError, ValueError, Image.DecompressionBombError):
        raise CheckinError("请选择有效的 JPEG、PNG、WebP 或 GIF。") from None


def upload(api, args, progress):
    op = operation_id(args["operationId"])
    file = args["kind"] == "file"
    name = args.get("name", "")
    data = b64decode(args["bytes"], validate=True)
    quota = perform(api, "quota", {})
    content = validate_upload(quota, name, data, file, args.get("replay") is True)
    resource = "files/" + op + "?" + urlencode({"name": name}) if file else "uploads/" + op
    path = api.url.path.rstrip("/") + ROOT + resource
    conn = http.client.HTTPSConnection(api.url.hostname, api.url.port, timeout=45)
    try:
        conn.putrequest("PUT", path)
        conn.putheader("Authorization", "Bearer " + api.token)
        conn.putheader("Content-Type", content)
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders()
        step = 256 * 1024
        for i in range(0, len(data), step):
            conn.send(data[i:i+step])
            if progress:
                progress(min(100, (i+step)*100//len(data)))
        response = conn.getresponse()
        raw = response.read(65536)
        if response.status != 200:
            delay = retry_delay(response.getheader("Retry-After"))
            error = CheckinError(api.reason(response.status, {"retryAfterSeconds": delay}))
            error.retry_after = delay
            raise error
        item = json.loads(raw)
        if not isinstance(item, dict) or item.get("error") or item.get("succeeded") is False:
            raise CheckinError("上传未获确认，请用原文件重试。")
        media_id(item.get("mediaId"))
        if file and (int(item["bytes"]) != len(data) or item["fileName"] != name):
            raise CheckinError("文件回执不匹配，请核对。")
        if not file and (int(item["width"]) <= 0 or int(item["height"]) <= 0):
            raise CheckinError("图片回执缺少尺寸，请核对。")
        return {"mediaId": item["mediaId"]}
    finally:
        conn.close()


def resource(api, access, media, file, query):
    """只给精确的站内内容路由带令牌。绝对 HTTPS 链接使用新连接和空凭据。"""
    url = access.get("url")
    if not url or "\\" in url or any(ord(c) < 32 for c in url):
        raise CheckinError("站点未提供有效的下载地址。")
    dest = urlsplit(url)
    if dest.fragment or dest.username is not None or dest.password is not None:
        raise CheckinError("下载地址无效。")
    path = dest.path
    headers = {}
    if dest.scheme == "https" and dest.hostname:
        host, port = dest.hostname, dest.port
    else:
        expected = ROOT + ("files/" if file else "") + media + "/content"
        base = api.url.path.rstrip("/")
        if (dest.scheme or dest.netloc or url.startswith("//") or path not in (expected, base+expected, expected[1:])
                or parse_qs(dest.query, keep_blank_values=True) != {k: [v] for k, v in query.items()}):
            raise CheckinError("下载地址与站点授权的附件不一致。")
        path = base + expected
        host, port = api.url.hostname, api.url.port
        headers["Authorization"] = "Bearer " + api.token
    if dest.query:
        path += "?" + dest.query
    return host, port, path, headers


def download(api, args, target=None):
    file = args.get("kind") == "file"
    media = media_id(args["media"])
    query = {}
    if file or args.get("m"):
        segment(args.get("m"))
        query["messageId"] = args["m"]
    if not file:
        variant = args.get("variant", "thumb")
        if variant not in ("thumb", "full"):
            raise CheckinError("图片规格无效。")
        query["variant"] = variant
    elif not target:
        raise CheckinError("请先选择保存位置。")
    if args.get("expiresAt") and datetime.fromisoformat(args["expiresAt"]).timestamp() <= datetime.now(timezone.utc).timestamp():
        raise CheckinError("附件已过期。")
    op = "fileAccess" if file else "imageAccess"
    access = perform(api, op, {"media": media, "query": query})
    until = datetime.fromisoformat(access["expiresAt"])
    if until.tzinfo is None or until <= datetime.now(timezone.utc):
        raise CheckinError("授权已过期，请重新获取。")
    host, port, path, headers = resource(api, access, media, file, query)
    limit = int(args["size"]) if file else MAX_DISPLAY
    if limit <= 0:
        raise CheckinError("附件大小无效。")
    conn = http.client.HTTPSConnection(host, port, timeout=45)
    try:
        conn.request("GET", path, headers=headers)
        reply = conn.getresponse()
        if reply.status != 200:
            raise CheckinError(f"附件下载失败（HTTP {reply.status}），请重新申请。")
        length = reply.getheader("Content-Length")
        if length is not None and int(length) > limit:
            raise CheckinError("附件超过预期大小。")
        raw = reply.read(limit+1)
        if not raw or len(raw) > limit or file and len(raw) != limit or length and len(raw) != int(length):
            raise CheckinError("附件大小不符或下载不完整。")
        if not file and not (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"):
            raise CheckinError("站点未返回可用的 WebP 图片。")
        if target:
            return raw
        return {"src": "data:image/webp;base64," + b64encode(raw).decode("ascii"), "expiresAt": access["expiresAt"]}
    finally:
        conn.close()


def transfer(account, op, args, target=None, progress=None):
    try:
        api = HolaApi(origin_setting(), "chat")
        if api.url.scheme != "https" or identity_key(api.origin, api.token) != account:
            raise CheckinError("请重新打开已连接的 HTTPS 会话。")
        if op == "upload":
            return upload(api, args, progress)
        return download(api, args, target)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, http.client.HTTPException):
        raise CheckinError("附件传输未完成，请保留原请求重试。") from None
    finally:
        close_connection()
