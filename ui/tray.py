"""协调主窗口最小化、任务栏图标和桌面通知，所有操作均在 Tk 线程执行。"""

import os

from ui import windows_notifications as windows


class SystemTray:
    def __init__(self, app):
        self.app, self.root = app, app.root
        self.icon = windows.TrayIcon(self.root, self.restore, self.menu, self.restart)
        self.hidden = self.zoomed = False
        self.unread = 0
        self.error = None
        if os.name == "nt":
            self.root.bind("<Unmap>", self.unmapped, add="+")
            self.root.bind("<Configure>", self.configured, add="+")

    def configured(self, event):
        if event.widget is self.root and not self.hidden:
            state = self.root.state()
            if state in ("normal", "zoomed"):
                self.zoomed = state == "zoomed"

    def unmapped(self, event):
        if event.widget is self.root and not self.hidden:
            # 等 Windows 完成最小化，区分用户按下最小化按钮和应用自身 withdraw。
            self.root.after_idle(self.minimize)

    @property
    def tooltip(self):
        return f"Hola · {self.unread} 条未读消息" if self.unread else "Hola · 点击恢复窗口"

    def failed(self, exc):
        self.error = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        if self.error == 5:
            message = "Windows 拒绝访问托盘（错误 5）。请将 ZIP 解压到普通用户文件夹后运行。"
        else:
            detail = f"（错误 {self.error}）" if self.error else ""
            message = f"Windows 托盘暂不可用{detail}，请检查任务栏和通知设置。"
        self.app.notice.set(message)

    def ensure_icon(self):
        if os.name != "nt" or getattr(self.app, "closing", False):
            return False
        try:
            self.icon.register(self.tooltip)
            self.error = None
            return True
        except (AttributeError, OSError) as exc:
            self.failed(exc)
            return False

    def minimize(self):
        if self.hidden or self.root.state() != "iconic" or not self.app.minimize_to_tray.get():
            return
        # 注册失败时保留任务栏按钮，绝不让用户失去恢复入口。
        if self.ensure_icon():
            self.hidden = True
            self.root.withdraw()
            panel = self.app.messaging
            if panel.ready:
                panel.sync_activity()

    def restore(self):
        if getattr(self.app, "closing", False):
            return
        zoomed = self.hidden and self.zoomed
        self.hidden = False
        windows.activate(self.root)
        if zoomed:
            self.root.state("zoomed")
        if not self.icon.clicked:
            self.icon.close()

    def open_messages(self):
        self.restore()
        self.app.tabs.select(5)

    def menu(self, x, y):
        chosen = self.icon.choose(x, y, [
            ("显示 Hola", self.restore),
            ("消息中心" + (f"（{self.unread} 条未读）" if self.unread else ""), self.open_messages),
            (None, None),
            ("退出 Hola", self.app.close),
        ])
        if chosen:
            chosen()

    def restart(self):
        """Explorer 重建任务栏后旧图标失效。恢复不了图标时，直接恢复主窗口。"""
        self.icon.close()
        if self.hidden and not self.ensure_icon():
            self.restore()

    def count(self, unread):
        if self.unread == unread:
            return
        self.unread = unread
        if self.icon.registered:
            try:
                self.icon.tooltip(self.tooltip)
            except OSError:
                self.restart()

    def show(self, title, body, clicked):
        for attempt in range(2):
            if not self.ensure_icon():
                break
            try:
                self.icon.show(title, body, clicked)
                return True
            except OSError as exc:
                # 图标可能刚好被 Explorer 清除，重建后再投递一次。
                self.icon.close()
                if attempt or getattr(exc, "winerror", None) == 5:
                    self.failed(exc)
                    break
        if self.hidden and not self.ensure_icon():
            self.restore()
        return False

    def dismiss(self):
        if self.hidden:
            try:
                self.icon.dismiss()
            except OSError:
                self.restart()
        else:
            self.icon.close()

    def close(self):
        self.hidden = False
        self.icon.close()


def smoke_test():
    """仅显式调用时最小化空白测试窗，向系统发送一条无声测试通知，不读取站点与账号。"""
    from time import monotonic, sleep
    import tkinter as tk
    from types import SimpleNamespace
    from core.settings import APP_VERSION

    root = tk.Tk()
    root.title("Hola · 托盘自检")
    root.attributes("-alpha", 0)
    app = SimpleNamespace(root=root, minimize_to_tray=tk.BooleanVar(root, True), notice=tk.StringVar(root),
                          messaging=SimpleNamespace(ready=False), tabs=SimpleNamespace(select=lambda _: None))
    tray = SystemTray(app)
    app.close = tray.restore
    try:
        root.update()
        root.iconify()
        root.update()
        if not tray.hidden or not tray.icon.registered or root.state() != "withdrawn":
            return 4
        if not tray.show(f"Hola {APP_VERSION} · 桌面通知测试", "已最小化到托盘。此为离线测试，无需操作。", tray.restore):
            return 5
        # API 接受请求不等于已显示，等待 Shell 的 NIN_BALLOONSHOW 回调。
        deadline = monotonic() + 10
        while not tray.icon.shown and tray.hidden and monotonic() < deadline:
            root.update()
            sleep(.025)
        if not tray.icon.shown:
            return 6
        deadline = monotonic() + 3
        while tray.hidden and monotonic() < deadline:
            root.update()
            sleep(.025)
        return 0
    finally:
        tray.close()
        root.destroy()
