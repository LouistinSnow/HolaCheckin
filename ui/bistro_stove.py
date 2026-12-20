"""手动灶台。空格与鼠标共享一条输入时间线，关闭窗口不提交也不结算。"""
from math import ceil
from time import monotonic, time
import sqlite3
import tkinter as tk

import customtkinter as ctk

from core.bistro_rules import Heat
from core.bistro_store import save_heat
from ui.bistro_hearth import Hearth
from ui.dpi import px
from ui.theme import Action, label, palette


class Stove:
    def __init__(self, panel, ticket):
        self.panel, self.ticket = panel, ticket
        self.key = panel.data["account"]
        prior = panel.data["heat"]
        changes = prior.get("changes", []) if prior.get("target") == ticket["id"] else []
        self.model = Heat(panel.home, ticket, changes)
        self.offset = panel.server_time() - time()
        self.win = w = panel.dialog("控火与上菜")
        self.timer = None
        self.held = set()
        self.release_job = None
        self.warned = False
        self.warmup = int(panel.home["heat"]["warmupMs"])/1000
        head = tk.Frame(w, bg=palette.PAPER)
        head.pack(fill="x")
        label(head, panel.menu[ticket["dish"]]["name"], 19, bold=True).pack(side="left")
        self.countdown = label(head, "", 14, palette.GREEN, True)
        self.countdown.pack(side="right")
        self.meter = Hearth(w, self.model.band)
        self.meter.pack(pady=px(10))
        self.progress = ctk.CTkProgressBar(w, height=6, corner_radius=3, fg_color=palette.NEUTRAL,
                                           bg_color=palette.PAPER, progress_color=palette.GREEN)
        self.progress.pack(fill="x", pady=(0, 10))
        self.prompt = label(w, "", 14, palette.GREEN, True)
        self.prompt.pack()
        self.press = Action(w, "按住加热　·　松开降温", lambda: None, True, width=240)
        self.press.pack(pady=px(9))
        self.press.bind("<ButtonPress-1>", lambda _: self.set_input("mouse", True), add="+")
        self.press.bind("<ButtonRelease-1>", lambda _: self.set_input("mouse", False), add="+")
        w.bind("<KeyPress-space>", self.space)
        w.bind("<KeyRelease-space>", self.release)
        w.bind("<FocusOut>", lambda e: self.reset() if e.widget == w else None)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.bind("<Escape>", self.close)
        w.bind("<Destroy>", self.clean, add="+")
        self.serve = Action(w, "确认上菜", self.finish, True)
        label(w, "按住空格或按钮升温，松开降温。火候为本地估算，品质由站点判定。", 12,
              palette.SUB, wraplength=px(480), justify="center").pack()
        w.focus_set()
        self.step()

    def space(self, event):
        if self.release_job:
            self.win.after_cancel(self.release_job)
            self.release_job = None
        self.set_input("key", True)
        return "break"

    def release(self, event):
        def release_key():
            self.release_job = None
            self.set_input("key", False)

        if not self.release_job:
            self.release_job = self.win.after_idle(release_key)
        return "break"

    def set_input(self, key, active):
        if active:
            self.held.add(key)
        else:
            self.held.discard(key)
        self.sample()

    def sample(self):
        if self.model.change(time()+self.offset, bool(self.held)):
            frames = self.model.changes.copy()
            self.panel.data["heat"] = dict(target=self.ticket["id"], changes=frames)
            try:
                save_heat(self.key, self.ticket["id"], frames)
            except (sqlite3.Error, OSError):
                self.warned = True

    def reset(self):
        self.held.clear()
        self.sample()

    def close(self, *_):
        self.reset()
        self.win.destroy()

    def clean(self, event):
        if event.widget == self.win:
            if self.timer:
                self.win.after_cancel(self.timer)
            if self.release_job:
                self.win.after_cancel(self.release_job)

    def finish(self):
        changes = self.model.changes.copy()
        self.close()
        self.panel.perform("Serve", self.ticket, changes=changes)

    def step(self):
        self.timer = None
        started = monotonic()
        m, now = self.model, time()+self.offset
        self.sample()
        frame = m.frame(now)
        center, target = m.gauge(frame)
        left = m.end-now
        heat_left = left + m.hot/1000
        self.meter.draw(now, bool(self.held), center, target, left)
        if left <= 0:
            if not self.serve.winfo_manager():
                self.press.pack_forget()
                self.serve.pack(after=self.prompt, pady=px(9))
            hot = max(0, ceil(heat_left))
            phase = f"趁热上菜  {hot} 秒" if hot else "已出锅"
            progress = max(0., heat_left/(m.hot/1000)) if m.hot else 0
            tip = "菜做好了，趁热上桌吧" if hot else "趁热时间已过，仍可上菜"
            color = palette.GOLD if hot else palette.SUB
        elif frame < 0:
            phase = f"预热  {m.start-now:.1f} 秒"
            progress = 1 - (m.start-now)/max(.001, self.warmup)
            tip, color = "即将开火，可以提前按住空格", palette.GOLD
        else:
            phase = f"控火剩余  {left:.1f} 秒"
            progress = 1 - left/(m.end-m.start)
            if abs(center-target) <= m.band/2:
                tip, color = "火候合适，保持小锅在绿区内", palette.GREEN
            elif target > center:
                tip, color = "↑  按住加热，让绿区上升", palette.GOLD
            else:
                tip, color = "↓  松开降温，让绿区下降", palette.BLUE
        if self.countdown.cget("text") != phase or self.countdown.cget("fg") != color:
            self.countdown.configure(text=phase, fg=color)
        tip += "　记录暂未落盘" if self.warned else ""
        if self.prompt.cget("text") != tip or self.prompt.cget("fg") != color:
            self.prompt.configure(text=tip, fg=color)
        if self.progress.cget("progress_color") != color:
            self.progress.configure(progress_color=color)
        self.progress.set(min(1, max(0, progress)))
        if heat_left > 0 or left > -1.3:
            # 预留帧间的按键处理时间，尽量保持 30 fps，收火后降低刷新频率。
            interval = 33 if left > -1.3 else 90
            self.timer = self.win.after(max(10, interval-round((monotonic()-started)*1000)), self.step)
