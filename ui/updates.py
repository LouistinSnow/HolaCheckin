"""新版本提示、下载、重启与恢复。"""

from http.client import HTTPException
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk
from queue import Empty, SimpleQueue
from urllib.parse import quote
import webbrowser
import zipfile

from core.settings import APP_VERSION, CheckinError, FROZEN, GITHUB_URL
from core import releases
from ui.dpi import font, px
from ui.theme import Action, label, palette


class UpdatePanel:
    """只在交互主窗口检查 GitHub，不在计划任务进程联网查更新。"""

    def __init__(self, app, banner):
        """输入 app 为主控制器、banner 为通知条容器。无单位，无返回值。"""
        self.app, self.root, self.banner = app, app.root, banner
        self.info = self.staged = self.download = self.check = None
        self.checking_manual = False
        self.progress = SimpleQueue()
        self.detail_win = None
        self.status = tk.StringVar(self.root, f"Hola v{APP_VERSION}")
        self.message = tk.StringVar(self.root)
        self.check_error = tk.StringVar(self.root)
        self.bar = tk.Frame(banner, bg=palette.GOLD_BG, padx=20, pady=6)
        label(self.bar, textvariable=self.message, color=palette.GOLD, bold=True, bg=palette.GOLD_BG).pack(side="left")
        for title, fn in (("稍后提醒", self.later), ("查看详情", self.details)):
            tk.Button(self.bar, text=title, command=fn, fg=palette.GOLD, bg=palette.GOLD_BG, bd=0, cursor="hand2").pack(
                side="right", padx=10
            )
        self.now = Action(self.bar, "立即更新", self.install_or_download, True)
        self.now.pack(side="right")
        if releases.options()[0]:
            self.recheck(False)
        self.root.after(21600000, self.periodic)

    def periodic(self):
        """按六小时周期检查，无输入，无返回值。"""
        if releases.options()[1]:
            self.recheck(False)
        self.root.after(21600000, self.periodic)

    def recheck(self, manual=True):
        """输入 manual 为用户是否主动检查的布尔标志。无返回值。"""
        if self.check or self.download or self.staged:
            return
        self.checking_manual = manual
        self.status.set("正在检查更新…")
        self.check_error.set("")
        self.check = self.app.read_async(releases.release_info, self.finish)

    def finish(self, future):
        """输入 future 为 GitHub 查询结果对象，无单位。无返回值。"""
        self.check = None
        try:
            self.info = future.result()
        except (OSError, ValueError, KeyError, TypeError, CheckinError) as exc:
            self.info = None
            self.bar.pack_forget()
            self.check_error.set(str(exc))
            self.status.set(f"Hola v{APP_VERSION}  ·  检查失败")
            if self.detail_win and self.detail_win.winfo_exists():
                self.details()
            if self.checking_manual:
                self.app.notice.set(str(exc))
            return
        if self.detail_win and self.detail_win.winfo_exists():
            self.details()
        if not self.info or self.info["order"] <= 0:
            self.bar.pack_forget()
            if self.info and self.info["order"] < 0:
                self.status.set(f"本机 v{APP_VERSION}  ·  发布版 {self.info['tag']}")
            else:
                self.status.set(f"Hola v{APP_VERSION}  ·  已是最新版" if self.info else "暂无正式发布")
            return
        self.status.set(f"● 新版本 {self.info['tag']}")
        self.message.set(f"发现新版本 {self.info['tag']}    ·    当前 v{APP_VERSION}")
        self.bar.pack(fill="x")
        if FROZEN and self.info["asset"] and releases.options()[2]:
            self.install_or_download(False)

    def later(self):
        """收起通知条，保留可点击的新版本提示。无输入，无返回值。"""
        self.bar.pack_forget()

    def details(self):
        """显示版本日志、公开发布页和更新偏好。无输入，无返回值。"""
        win = self.detail_win
        if win and win.winfo_exists():
            for child in win.winfo_children():
                child.destroy()
        else:
            win = self.detail_win = tk.Toplevel(self.root, bg=palette.PAPER)
            win.title("版本与更新")
            win.transient(self.root)
        frame = ttk.Frame(win, padding=px(18))
        frame.pack(fill="both", expand=True)
        label(frame, f"Hola   v{APP_VERSION}", 22, bold=True).pack(anchor="w")
        label(frame, textvariable=self.status, color=palette.GOLD).pack(anchor="w", pady=7)
        if self.check_error.get():
            label(frame, textvariable=self.check_error, color=palette.GOLD, wraplength=px(410), justify="left").pack(
                anchor="w", pady=(0, px(8))
            )
        url = GITHUB_URL + "/releases"
        if self.info:
            url += "/tag/" + quote(self.info["tag"], safe="")
            if self.info.get("source"):
                label(frame, self.info["source"], 13, palette.SUB).pack(anchor="w", pady=(0, px(5)))
            box = tk.Text(frame, width=54, height=9, wrap="char", font=font(win, 13), relief="flat",
                          bg=palette.BG, padx=px(8), pady=px(8))
            box.insert("1.0", self.info["notes"] or "暂无更新说明")
            box.configure(state="disabled")
            box.pack(fill="x", pady=6)
        flags = []
        for text, flag in zip(("打开应用时检查", "每 6 小时检查", "自动下载可验证的更新包", "退出时安装已下载的更新"), releases.options()):
            var = tk.BooleanVar(win, flag)
            flags.append(var)
            ttk.Checkbutton(
                frame,
                text=text,
                variable=var,
                command=lambda: releases.save_options([v.get() for v in flags]),
            ).pack(anchor="w")
        label(frame, "自动安装仅适用于打包版，源码版通过发布页下载。", 13, palette.SUB).pack(pady=(6, 14))
        Action(frame, "打开发布页", lambda: webbrowser.open_new_tab(url)).pack(side="left")
        Action(frame, "重新检查", self.recheck).pack(side="left", padx=6)
        if self.info and self.info["order"] > 0:
            Action(frame, "立即更新", lambda: (win.destroy(), self.install_or_download()), True).pack(
                side="right"
            )

    def install_or_download(self, manual=True):
        """输入 manual 为手动确认标志。自动模式仅下载，安装时另行判断。无返回值。"""
        if self.download or self.check or not self.info or self.info["order"] <= 0:
            return
        if not FROZEN or not self.info["asset"]:
            self.app.dialog.showinfo("更新提示", "源码版或当前未取得可校验的安装包。请稍后重新检查或打开发布页。", parent=self.root)
            self.details()
            return
        if self.staged:
            self.app.close(install=True)
            return
        size = int(self.info["asset"]["size"]) / 1024**2
        if manual and not self.app.dialog.askyesno(
            "下载更新", f"从 GitHub 下载 {self.info['tag']}（{size:.1f} MB）？校验完成后可重启安装。", parent=self.root
        ):
            return
        self.bar.pack(fill="x")
        self.message.set("正在连接 GitHub…")
        self.now.state(["disabled"])
        self.download = self.app.read_async(
            releases.stage_update,
            self.downloaded,
            info=self.info,
            notify=self.progress.put,
            target=Path(sys.executable),
        )
        self.root.after(200, self.advance)

    def advance(self):
        """读取进度队列，按百分比展示后台下载状态。无输入，无返回值。"""
        if not self.download:
            return
        try:
            while True:
                self.message.set(f"正在下载 {self.info['tag']}    {self.progress.get_nowait()}%")
        except Empty:
            self.root.after(200, self.advance)

    def downloaded(self, future):
        """输入 future 为下载结果。只保留已验证的临时文件，无返回值。"""
        self.download = None
        self.now.state(["!disabled"])
        try:
            self.staged = future.result()
        except (CheckinError, OSError, ValueError, HTTPException, zipfile.BadZipFile, RuntimeError) as exc:
            self.message.set("下载未完成，可重新尝试。")
            self.app.notice.set(str(exc))
            return
        self.message.set(f"{self.info['tag']} 已下载并通过 SHA-256 校验。")
        self.now.configure(text="重启安装")

    def closing(self, install):
        """输入 install 为是否主动安装的布尔值。返回当前是否能关闭窗口的布尔值。"""
        if self.download:
            self.app.notice.set("更新正在下载，请等待下载结束。")
            return False
        if self.staged:
            if install or releases.options()[3]:
                if install and not self.app.dialog.askyesno(
                    "重启更新", "关闭 Hola 并在原路径更新，完成后自动重新启动？", parent=self.root
                ):
                    return False
                try:
                    releases.start_install(self.staged)
                except (CheckinError, OSError) as exc:
                    self.app.dialog.showerror("无法开始更新", str(exc), parent=self.root)
                    return False
            else:
                self.staged[0].cleanup()
        return True
