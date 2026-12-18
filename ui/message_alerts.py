"""各标签页共用一份消息提醒状态，不依赖消息视图已启动。"""

from dataclasses import replace
from time import monotonic
import tkinter as tk

from core import notifications
from core.settings import CheckinError
from ui import windows_notifications as windows
from ui.dpi import font, px
from ui.notices import fit
from ui.theme import label, logo, palette


class MessageAlerts:
    def __init__(self, app, navigate):
        self.app, self.root, self.navigate = app, app.root, navigate
        self.settings = notifications.load_settings()
        self.desktop = app.tray
        self.popup = self.expiry = self.timer = self.displayed = None
        self.auto_sound = None
        self.pending = {}
        self.reset()

    def dismiss(self):
        self.deferred = None
        if self.auto_sound:
            self.auto_sound.cancel()
            self.auto_sound = None
        if self.expiry:
            self.root.after_cancel(self.expiry)
            self.expiry = None
        if self.popup:
            self.popup.destroy()
            self.popup = None
        self.desktop.dismiss()
        self.displayed = None

    def cancel(self):
        if self.timer:
            self.root.after_cancel(self.timer)
            self.timer = None
        self.pending.clear()
        self.dismiss()

    def reset(self):
        self.cancel()
        self.inbox = notifications.InboxChanges()
        self.next_alert = 0

    def configure(self, values):
        self.settings = notifications.save_settings(values)
        self.cancel()
        return self.settings

    def update(self, data):
        arrivals = self.inbox.update(data)
        if notifications.silenced(self.settings):
            self.cancel()
            return
        unread = self.inbox.unread
        if self.displayed and not unread.get(self.displayed.chat):
            self.dismiss()
        for key in list(self.pending):
            if not unread.get(key):
                del self.pending[key]
        for item in arrivals:
            old = self.pending.get(item.chat)
            self.pending[item.chat] = replace(item, count=item.count + (old.count if old else 0))
        if self.pending and not self.timer:
            # 留出当前会话上报已读的时间。后续几秒的增量合并为下一次提醒。
            delay = max(850, round(1000 * (self.next_alert - monotonic())))
            self.timer = self.root.after(delay, self.deliver)

    def deliver(self):
        self.timer = None
        if not self.pending or notifications.silenced(self.settings) or getattr(self.app, "closing", False):
            self.cancel()
            return
        latest = max(self.pending.values(), key=lambda item: item.at)
        total = sum(min(item.count, self.inbox.unread[key]) for key, item in self.pending.items())
        self.pending.clear()
        self.dismiss()
        self.next_alert = monotonic() + 8
        self.displayed = latest
        prefs = self.settings
        title, body = latest.content(total, prefs["preview"])
        if prefs["sound"] and prefs["volume"]:
            self.auto_sound = self.sound(prefs["volume"])
        if windows.foreground(self.root):
            if prefs["popup"]:
                self.show_popup(title, body)
        elif prefs["desktop"]:
            if not self.desktop.show(title, body, self.open) and prefs["popup"]:
                self.deferred = title, body

    def resume(self):
        # 只在系统明确拒绝投递时补一次前台弹窗，不重播声音。已读或切换账号会清空它。
        if self.deferred and windows.foreground(self.root):
            title, body = self.deferred
            self.deferred = None
            if not notifications.silenced(self.settings):
                self.show_popup(title, body)

    def sound(self, volume, done=None):
        if not notifications.valid("volume", volume):
            raise CheckinError("提示音音量应为 0 至 100。")

        def finish(job):
            if job.exception():
                self.app.notice.set("未能播放消息提示音，请检查音频设备。")
            if done:
                done(job.exception() is None)

        return self.app.read_async(windows.play_sound, finish, volume=volume)

    def open(self, _event=None):
        if self.displayed:
            destination = self.displayed.destination()
            self.dismiss()
            self.navigate(destination)

    def show_popup(self, title, body):
        frame = self.popup = tk.Frame(self.root, bg=palette.PAPER, highlightthickness=1,
                                      highlightbackground=palette.BORDER, cursor="hand2")
        tk.Frame(frame, bg=palette.GREEN, width=px(4)).pack(side="left", fill="y")
        logo(frame).pack(side="left", padx=(px(14), px(10)))
        close = tk.Button(frame, text="×", command=self.dismiss, font=font(frame, 19),
                          relief="flat", bd=0, bg=palette.PAPER, fg=palette.SUB,
                          activebackground=palette.MINT, activeforeground=palette.GREEN, cursor="hand2")
        close.pack(side="right", anchor="n", padx=px(5), pady=px(4))
        copy = tk.Frame(frame, bg=palette.PAPER, width=px(237), height=px(86))
        copy.pack(side="left")
        copy.pack_propagate(False)
        label(copy, fit(title, font(frame, 15, True), px(233)), 15, bold=True).pack(
            fill="x", pady=(px(11), px(3)))
        first = fit(body, font(frame, 13), px(228), "")
        rest = body[len(first):].strip()
        text = first + ("\n" + fit(rest, font(frame, 13), px(228)) if rest else "")
        label(copy, text, 13, palette.SUB, justify="left").pack(fill="x")
        for widget in (frame, *frame.winfo_children(), *copy.winfo_children()):
            if widget != close:
                widget.bind("<Button-1>", self.open)
        frame.place(relx=1, x=-px(30), y=px(88), anchor="ne")
        frame.lift()
        self.expiry = self.root.after(5000, self.dismiss)
