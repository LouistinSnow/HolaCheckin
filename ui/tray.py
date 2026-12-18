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
        # 普通最小化由 Windows 保留任务栏按钮，只暂停前台消息的已读上报。
        if event.widget is self.root and not self.hidden and self.app.messaging.ready:
            self.root.after_idle(self.app.messaging.sync_activity)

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

    def window_close(self):
        """仅处理主窗口的关闭请求。菜单退出和更新重启直接调用 app.close。"""
        if self.hidden or getattr(self.app, "closing", False):
            return
        if self.app.close_action.get() == "exit":
            self.app.close()
            return
        # 注册失败时保留任务栏按钮，绝不让用户失去恢复入口。
        if not self.ensure_icon():
            self.root.iconify()
            return
        self.hidden = True
        self.root.withdraw()
        if self.app.messaging.ready:
            self.app.messaging.sync_activity()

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
    """检查托盘恢复和一条无声测试通知，不读取站点与账号。"""
    import ctypes
    from time import monotonic, sleep
    import tkinter as tk
    from types import SimpleNamespace
    from core.settings import APP_VERSION

    root = tk.Tk()
    root.title("Hola · 托盘自检")
    root.attributes("-alpha", 0)
    app = SimpleNamespace(root=root, close_action=tk.StringVar(root, "tray"), notice=tk.StringVar(root),
                          messaging=SimpleNamespace(ready=False), tabs=SimpleNamespace(select=lambda _: None))
    tray = SystemTray(app)
    app.close = tray.restore
    root.protocol("WM_DELETE_WINDOW", tray.window_close)

    def close_to_tray():
        # WM_CLOSE 经 Tk 的主窗口关闭协议处理，和点击标题栏的关闭按钮一致。
        if not ctypes.windll.user32.PostMessageW(windows.window_handle(root), 0x0010, 0, 0):
            return False
        root.after(500, root.quit)
        root.mainloop()
        return tray.hidden and tray.icon.registered and root.state() == "withdrawn"

    try:
        root.update()
        root.iconify()
        root.update()
        if root.state() != "iconic" or tray.hidden or tray.icon.registered:
            return 8
        root.deiconify()
        root.update()
        if not close_to_tray():
            return 4
        # 像 Shell 一样异步投递点击，必须让主循环从 Windows 消息队列接收。
        icon, data = tray.icon, tray.icon.data
        if not ctypes.windll.user32.PostMessageW(ctypes.c_void_p(data.hwnd), icon.MESSAGE, 0,
                                                (data.uid << 16) | icon.SELECT):
            return 7
        root.after(1000, root.quit)
        root.mainloop()
        if tray.hidden or icon.registered or root.state() != "normal" or not root.winfo_viewable():
            return 7
        if not close_to_tray():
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
