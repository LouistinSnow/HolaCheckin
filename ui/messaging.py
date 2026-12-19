"""消息页生命周期。每次更换站点或令牌都释放视图与登录会话，旧任务不能回填新账号。"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from queue import SimpleQueue, Empty
import subprocess
from threading import Thread
from time import monotonic, sleep
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont, ImageTk

from core import messaging
from core.settings import CheckinError, identity_key, origin_setting, parse_origin, token_for
from ui import windows_notifications as windows
from ui.dpi import px
from ui.message_alerts import MessageAlerts
from ui.theme import Action, label, palette
from ui.webhost import HERE, build_host


class View:
    """仅通过继承的匿名管道通信，无监听端口。Tk 线程不阻塞在读写或浏览器启动上。"""
    def __init__(self, parent, account, folder=None):
        self.inbox, self.outbox = SimpleQueue(), SimpleQueue()
        self.closed = False
        if folder is None:
            folder = Path(os.environ["LOCALAPPDATA"]) / "HolaCheckin" / "WebView" / account
        self.thread = Thread(target=self.run, args=(parent.winfo_id(), folder), daemon=True)
        self.thread.start()

    def run(self, hwnd, folder):
        try:
            exe = build_host()
            if self.closed:
                return
            with subprocess.Popen([str(exe), str(hwnd), str(HERE), str(folder)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, encoding="utf-8", errors="replace",
                                  creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                Thread(target=self.write, args=(proc.stdin,), daemon=True).start()
                for line in proc.stdout:
                    if not self.closed:
                        self.inbox.put(json.loads(line.lstrip("\ufeff")))
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            pass
        finally:
            self.outbox.put(None)
            if not self.closed:
                self.inbox.put({"event": "failed"})

    def write(self, pipe):
        try:
            while (command := self.outbox.get()) is not None:
                pipe.write(json.dumps(command, ensure_ascii=False, separators=(",", ":")) + "\n")
                pipe.flush()
        except (ValueError, OSError):
            pass
        finally:
            pipe.close()

    def send(self, op, **kwargs):
        if not self.closed:
            self.outbox.put(dict(op=op, **kwargs))

    def close(self):
        self.closed = True
        self.outbox.put(None)


def smoke_test(root):
    """从打包程序验证微软控件、页面、双向管道和首屏渲染，不初始化任何站点或个人令牌。"""
    import tempfile

    root.attributes("-alpha", 0)
    root.geometry("940x640")
    frame = tk.Frame(root)
    frame.pack(fill="both", expand=True)
    root.deiconify()
    root.update()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        view = View(frame, "", Path(folder))
        deadline = monotonic() + 35
        try:
            while monotonic() < deadline:
                root.update()
                try:
                    event = view.inbox.get_nowait()
                except Empty:
                    sleep(.015)
                    continue
                if event.get("event") == "failed":
                    return False
                if event.get("event") == "ready":
                    view.send("post", value={"active": True})
                if event.get("action") == "inbox":
                    view.send("post", value={"id": event["id"], "data": {
                        "conversations": [], "unread": 0, "unreadNotifications": 0}})
                    view.send("capture")
                if event.get("shot"):
                    return event["shot"].startswith("iVBOR") and len(event["shot"]) > 10000
            return False
        finally:
            view.close()
            deadline = monotonic() + 5
            while view.thread.is_alive() and monotonic() < deadline:
                root.update()
                sleep(.02)


class MessagePanel:
    def __init__(self, app, parent):
        self.app, self.parent = app, parent
        self.view = self.account = self.me = self.badge = self.timer = None
        self.writer = None
        self.writes = set()
        self.packet_id = None
        self.visible = self.ready = self.active = False
        self.epoch = self.next_poll = self.unread = 0
        self.request_no = self.last_inbox = 0
        self.destination = None
        self.alerts = MessageAlerts(app, self.navigate)
        self.polling = False
        self.button = app.tabs.buttons[5][0]
        self.holder = tk.Frame(parent, bg=palette.BG)
        self.holder.pack(fill="both", expand=True)
        self.holder.bind("<Configure>", self.fit)
        self.holder.hola_scale = lambda: self.count(self.unread, force=True)
        self.placeholder = tk.Frame(self.holder, bg=palette.BG)
        label(self.placeholder, "消息中心", 24, palette.GREEN, True, palette.BG).pack()
        self.info = label(self.placeholder, color=palette.SUB, bg=palette.BG, wraplength=px(470))
        self.info.pack(pady=px(14))
        self.start = Action(self.placeholder, "设置站点", self.connect, True, width=130)
        self.start.pack()

    @property
    def writing(self):
        return self.packet_id is not None or any(not job.done() for job in self.writes)

    def fit(self, _event=None):
        if self.view and self.ready:
            self.view.send("fit")

    def count(self, value, force=False):
        value = max(0, int(value))
        if not force and self.unread == value:
            return
        self.unread = value
        self.app.tray.count(value)
        if value:
            text = "99+" if value > 99 else str(value)
            w, h = px(20 if value < 10 else 29), px(19)
            img = Image.new("RGBA", (w, h))
            pen = ImageDraw.Draw(img)
            pen.rounded_rectangle((0, 0, w-1, h-1), h//2, fill=palette.RED)
            try:
                face = ImageFont.truetype("arialbd.ttf", px(12))
            except OSError:
                face = ImageFont.load_default()
            pen.text((w//2, h//2), text, anchor="mm", font=face, fill="white")
            self.badge = ImageTk.PhotoImage(img, master=self.parent)
        else:
            self.badge = None
        self.button.configure(image=self.badge or "", compound="right")
        self.app.tabs.fit_features()

    def clear(self):
        self.packet_id = None
        self.epoch += 1
        self.alerts.reset()
        self.destination = None
        if self.view:
            self.view.close()
        if self.timer:
            self.parent.after_cancel(self.timer)
        if self.writer:
            self.writer.shutdown(wait=False, cancel_futures=True)
        self.view = self.account = self.me = self.timer = self.writer = None
        self.visible = self.ready = self.active = self.polling = False
        self.next_poll = 0
        self.count(0)

    def set_visible(self, visible):
        self.visible = visible
        if self.view and self.ready:
            self.view.send("show", visible=visible)
            self.sync_activity(force=True)
        elif visible and not self.view:
            self.open()

    def sync_activity(self, force=False):
        # 切到其他程序时 WebView2 仍可能可见。暂停网页的已读上报，改由 Tk 同步收件箱。
        active = self.visible and windows.foreground(self.app.root)
        if force or self.active != active:
            self.active = active
            self.post(active=active, dark=palette.dark)
        if active and self.destination:
            self.post(openMessage=self.destination)
            self.destination = None

    def navigate(self, destination):
        if getattr(self.app, "closing", False):
            return
        self.destination = destination
        self.app.tray.restore()
        self.app.tabs.select(5)
        if self.ready:
            self.sync_activity()
        elif not self.view:
            self.open()

    def connect(self):
        if not self.app.origin:
            self.app.edit_origin()
        elif not token_for(self.app.origin):
            self.app.edit_token()
        elif not self.view:
            self.open()

    def open(self):
        site = self.app.origin
        token = token_for(site) if site else ""
        self.placeholder.place(relx=.5, rely=.48, anchor="center")
        if not token:
            self.info.configure(text="连接 Hola 后即可使用私聊、群聊与通讯录。请授予 chat 读写和 profile 读取权限。")
            self.start.configure(text="设置令牌" if site else "设置站点")
            return
        self.account = identity_key(site, token)
        self.info.configure(text="正在加载消息中心…")
        self.start.pack_forget()
        self.view = View(self.holder, self.account)
        self.deadline = monotonic() + 25
        self.pump()

    def post(self, **kwargs):
        if self.view:
            self.view.send("post", value=kwargs)

    def pump(self):
        self.timer = None
        if self.ready and self.visible:
            self.sync_activity()
        while self.view:
            try:
                event = self.view.inbox.get_nowait()
            except Empty:
                if self.ready or monotonic() < self.deadline:
                    break
                event = {"event": "failed"}
            if event.get("event") == "failed":
                self.clear()
                self.visible = self.app.active_kind() == "messaging"
                self.placeholder.place(relx=.5, rely=.48, anchor="center")
                self.start.configure(text="重新加载")
                self.start.pack()
                self.info.configure(text="消息中心启动失败。请检查 Microsoft Edge WebView2 运行时与程序文件。")
                return
            if event.get("event") == "packet" and event.get("id") == self.packet_id:
                self.packet_id = None
                if event.get("success"):
                    self.app.load_startup_wallet()
                continue
            if event.get("event") == "ready":
                self.ready = True
                self.placeholder.place_forget()
                self.fit()
                self.set_visible(self.visible)
            elif event.get("event") == "request" and self.ready:
                self.dispatch(event)
        if self.view:
            self.timer = self.parent.after(40 if self.visible else 250, self.pump)

    def profiles(self, op, args, key):
        if op == "signin":
            base, url = parse_origin(self.app.origin)
            if url.scheme != "https":
                raise CheckinError("请使用 HTTPS 站点登录通讯录。")
            if not self.me:
                raise CheckinError("请授予个人令牌 profile 读取权限，便于核对网页和令牌账号。")
            self.view.send("signin", origin=base, user=self.me["userId"], id=key)
        elif op == "signout":
            self.view.send("signout", id=key)
        else:
            self.view.send("profiles", path=messaging.profile_path(op, args), id=key)

    def dispatch(self, event):
        key, op, args = event["id"], event["action"], event.get("args", {})
        try:
            if getattr(self.app, "closing", False):
                raise CheckinError("当前操作不可用。")
            if op == "notificationSettings":
                values = self.alerts.configure(args["values"]) if "values" in args else self.alerts.settings
                self.post(id=key, data=values)
                return
            if op == "testSound":
                epoch = self.epoch

                def played(ok):
                    if epoch == self.epoch:
                        self.post(id=key, data=ok, error=None if ok else "播放失败，请检查音频设备。")

                self.alerts.sound(args.get("volume"), played)
                return
            if op in ("read", "mention") and not self.active:
                raise CheckinError("请在前台阅读消息。")
            packet = op == "claim" or op == "card" and (args.get("body") or {}).get("kind") == "chat.red-packet"
            if self.packet_id is not None and (packet or op in ("signin", "signout")):
                raise CheckinError("红包操作正在确认，请稍后再试。")
            if packet:
                site = origin_setting()
                if (not self.active or not self.me or not site.startswith("https://")
                        or identity_key(site, token_for(site)) != self.account):
                    raise CheckinError("请在前台用同一账号登录 HTTPS 站点后收发红包。")
                request = messaging.packet_request(op, args)
                self.view.send("packet", id=key, origin=site, user=self.me["userId"], **request)
                self.packet_id = key
                return
            if op in messaging.PROFILES or op in ("signin", "signout"):
                self.profiles(op, args, key)
                return
            if op not in messaging.ROUTES:
                raise CheckinError("当前操作不可用。")
            self.submit(self.account, op, args, key)
        except (CheckinError, KeyError, ValueError) as exc:
            self.post(id=key, error=str(exc))

    def submit(self, account, op, args, key):
        epoch = self.epoch
        self.request_no += 1
        request_no = self.request_no

        def finish(job):
            self.writes.discard(job)
            if epoch != self.epoch:
                return
            internal = key is None
            if internal:
                self.polling = False
            try:
                result = job.result()
                if op == "me":
                    self.me = result
                # 快速切页时网页刷新与后台读取可能交错，旧回执不得回滚角标或重复提醒。
                if op in ("unread", "inbox") and request_no > self.last_inbox:
                    self.last_inbox = request_no
                    self.count(result if op == "unread" else result.get("unread", 0))
                    if op == "inbox":
                        self.alerts.update(result)
                        self.next_poll = monotonic() + 15
                    elif internal and self.unread:
                        # 轻量查询发现新消息后立即补取来源与摘要，不等下一轮。
                        self.polling = True
                        self.submit(account, "inbox", {"query": {"take": 200}}, None)
                if op in ("shop", "checkout"):
                    self.app.show_balance(result.get("balance"))
                if op == "checkout":
                    self.app.load_startup_wallet()
                if not internal:
                    self.post(id=key, data=result)
            except Exception as exc:
                if internal and request_no > self.last_inbox:
                    self.next_poll = monotonic() + max(30, getattr(exc, "retry_after", 0))
                elif not internal:
                    message = str(exc) if isinstance(exc, CheckinError) else "请求未完成，请刷新后核对。"
                    self.post(id=key, error=message, code=getattr(exc, "message_code", None),
                              retryAfter=getattr(exc, "retry_after", 0))

        if messaging.ROUTES[op][0] == "GET":
            self.app.read_async(messaging.request, finish, account=account, op=op, args=args)
        else:
            if not self.writer:
                self.writer = ThreadPoolExecutor(max_workers=1)
            future = self.writer.submit(messaging.request, account, op, args)
            self.writes.add(future)
            self.parent.after(50, self.app.receive_read, future, finish)

    def tick(self):
        self.alerts.resume()
        # 前台消息页已定期读取相同摘要。后台不依赖最小化时可能被节流的网页计时器。
        if self.polling or monotonic() < self.next_poll or self.active:
            return
        self.next_poll = monotonic() + 15
        site = self.app.origin
        token = token_for(site) if site else ""
        if token:
            self.polling = True
            account = identity_key(site, token)
            # 首次建立基线。有未读时需按会话比较，防止总数不变掩盖新消息。
            if self.unread or self.alerts.inbox.previous is None:
                self.submit(account, "inbox", {"query": {"take": 200}}, None)
            else:
                self.submit(account, "unread", {}, None)
