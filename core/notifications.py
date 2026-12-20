"""消息提醒的本机偏好与收件箱差量。只在内存中保留当前账号的同步状态。"""

from dataclasses import dataclass
import json
import re

from core.settings import CheckinError, beijing_now, get_option, set_option


OPTION = "MessageNotifications"
DEFAULTS = dict(enabled=True, popup=True, desktop=False, sound=True, volume=50,
                preview=True, golden=True, quiet=False, start="22:00", end="08:00")


def valid(key, value):
    if key not in DEFAULTS or type(value) is not type(DEFAULTS[key]):
        return False
    if key == "volume":
        return 0 <= value <= 100
    if key in ("start", "end"):
        return bool(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value))
    return True


def load_settings():
    try:
        saved = json.loads(get_option(OPTION, "{}"))
    except (ValueError, TypeError):
        saved = {}
    if not isinstance(saved, dict):
        return DEFAULTS.copy()
    return {k: saved[k] if valid(k, saved.get(k)) else v for k, v in DEFAULTS.items()}


def save_settings(values):
    if (not isinstance(values, dict) or values.keys() != DEFAULTS.keys()
            or not all(valid(k, v) for k, v in values.items())):
        raise CheckinError("请检查通知开关、音量和免打扰时间。")
    try:
        set_option(OPTION, json.dumps(values, separators=(",", ":")))
    except OSError as exc:
        raise CheckinError("Windows 未能保存通知设置，请重试。") from exc
    return values.copy()


def silenced(settings, now=None):
    if not settings["enabled"]:
        return True
    if not settings["quiet"]:
        return False
    clock = (now or beijing_now()).strftime("%H:%M")
    start, end = settings["start"], settings["end"]
    if start < end:
        return start <= clock < end
    # 跨午夜，起止相同表示全天。
    return clock >= start or clock < end


def compact(text, limit):
    text = " ".join(str(text or "").replace("\0", "").split())
    return text if len(text) <= limit else text[:limit-1] + "…"


@dataclass(frozen=True)
class Arrival:
    chat: str | None  # 系统通知没有会话编号
    at: str
    title: str
    body: str
    count: int
    mention: bool = False
    channel: str | None = None
    notice_id: str | None = None

    @property
    def key(self):
        return ("channel", self.channel) if self.channel else self.chat

    def content(self, total, preview):
        if not preview:
            return "Hola · 消息中心", f"你有 {total} 条新消息"
        prefix = f"{total} 条新消息 · " if total > 1 else ""
        return compact(prefix + self.title, 48), compact(self.body, 120) or "点击查看详情"

    def destination(self):
        target = dict(chat=self.chat, at=self.at, mention=self.mention)
        if self.notice_id:
            target["noticeId"] = self.notice_id
        if self.channel:
            target["channel"] = self.channel
        return target


class InboxChanges:
    """按会话比较，避免一个会话被读完时抵消另一个会话的新消息。"""

    def __init__(self):
        self.previous = None
        self.unread = {}
        self.sequences = {}
        self.muted_channels = set()

    def update(self, data):
        current, unread, arrivals, sequences = {}, {}, [], {}
        for row in data["conversations"]:
            chat = row["id"]
            counts = int(row["unread"]), int(row.get("unreadMentions") or 0)
            # 两种计数都保留。取消静音不会把原有未读当作新消息。
            muted = bool(row.get("muted"))
            current[chat] = counts
            sequences[chat] = row.get("lastUnreadSequence"), row.get("lastUnreadMentionSequence")
            unread[chat] = counts[muted]
            if self.previous is None:
                continue
            delta = counts[muted] - self.previous.get(chat, (0, 0))[muted]
            old_seq = self.sequences.get(chat, (None, None))[muted]
            seq = sequences[chat][muted]
            if old_seq is not None and seq is not None and int(seq) > int(old_seq):
                delta = max(1, delta)
            if delta > 0 and not row.get("blocked"):
                body = "有人在会话中提到了你" if muted else row.get("preview")
                arrivals.append(Arrival(chat, row.get("updatedAt") or "", row.get("name") or "新消息",
                                        body, delta, muted))
        channels = data.get("notificationChannels")
        if channels is None:
            channels = [dict(id=None, unread=data.get("unreadNotifications"), latest=data.get("latestNotification"))]
        muted_channels = set()
        for channel in channels:
            name = channel.get("id")
            key = ("channel", name) if name else None
            notice = channel.get("latest") or {}
            count = int(channel.get("unread") or 0)
            current[key] = count, notice.get("id")
            if channel.get("muted"):
                muted_channels.add(key)
            unread[key] = 0 if key in muted_channels else count
            # 后台用轻量未读接口时，免打扰期间收到的记录可能直到解除时才同步。
            if self.previous is None or not unread[key] or key in self.muted_channels:
                continue
            old, previous_id = self.previous.get(key, (0, None))
            delta = count - old
            if notice.get("id") and notice["id"] != previous_id and notice.get("read") is False:
                delta = max(1, delta)
            if delta > 0:
                arrivals.append(Arrival(None, notice.get("createdAt") or "", notice.get("title") or "系统通知",
                                        notice.get("excerpt"), delta, channel=name, notice_id=notice.get("id")))
        self.previous, self.unread, self.sequences = current, unread, sequences
        self.muted_channels = muted_channels
        return arrivals
