"""Hola 桌面控制器。仅主线程读写 Tk 控件。"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, time, timedelta
from functools import partial
from queue import SimpleQueue, Empty
import os
import sqlite3
from time import monotonic
import webbrowser

import tkinter as tk
from tkinter import ttk, messagebox
import customtkinter as ctk

from core.settings import (
    APP_NAME,
    DB_PATH,
    GITHUB_URL,
    GUIDE_PATH,
    ICON_PATH,
    DEFAULT_WINDOWS,
    SLOT_NAME,
    STATUS,
    FARM_COMMANDS,
    FISHING_COMMANDS,
    BISTRO_COMMANDS,
    FRUIT_COMMANDS,
    CheckinError,
    beijing_now,
    get_option,
    set_option,
    load_time_windows,
    load_cost_limit,
    save_time_window,
    save_cost_limit,
    parse_origin,
    save_origin,
    save_token,
    token_for,
    origin_setting,
)
from core.api import HolaApi, close_connection
from core.operations import operate
from core.timing import job_time, can_cancel_plan, can_retry_makeup, can_redraw, result_text
from core.releases import acknowledge_install
from ui.dialogs import CalendarDialog, TimeWindowDialog
from ui.checkin_history import SiteHistory
from ui.guides import AtlasWindow, BadgeWindow, FishingBoards
from ui.dpi import font, on_scale, px, resize_window
from ui.notices import NoticeBar, show_details
from ui.farm import FarmPanel
from ui.fishing import FishingPanel
from ui.bistro import BistroPanel
from ui.messaging import MessagePanel
from ui.tray import SystemTray
from ui.leaderboards import Leaderboards
from ui.palette import MODES
from ui.scenery import PageBanner
from ui.wallet import WalletPage
from ui.theme import (
    setup,
    switch_theme,
    Action,
    Navigation,
    logo,
    panel,
    label,
    table,
    symbol,
    toggle_switch,
    FONT,
    palette,
)
from ui.updates import UpdatePanel


def database_time():
    """读取数据库文件最近修改时间。无输入，返回整数纳秒。库尚未创建时返回零。"""
    try:
        return DB_PATH.stat().st_mtime_ns
    except OSError:
        return 0


def load_account(origin):
    """输入 origin 为站点字符串。独立读取账号绑定和余额，输出二者结果（余额单位果果）。"""
    account = wallet = None
    try:
        api = HolaApi(origin, module="fruit")
        try:
            account = api.account()
        except CheckinError:
            pass  # 只有 fruit 权限时仍可读取余额。
        try:
            wallet = api.wallet()
        except CheckinError:
            pass
        return account, wallet
    finally:
        close_connection()


class Desktop(WalletPage):
    """设置签到日期、查看报价和结果的 Windows 桌面界面。"""

    def __init__(self, root):
        """输入 root 为单个 Tk 窗口，无单位，无返回值。"""
        self.root, self.tk, self.ttk, self.dialog = root, tk, ttk, messagebox
        self.jobs = {}
        self.checked = {"normal": set(), "makeup": set()}
        self.current_makeup = None
        self.preview_count = 0
        self.show_makeup_history = False
        self.show_normal_history = False
        self.site_history = None
        self.guides = {}
        self.edit_id = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.read_executor = ThreadPoolExecutor(max_workers=2)
        self.startup_wallet = None
        self.updates = SimpleQueue()
        self.busy = False
        self.poll_future = None
        self.remembered_windows = load_time_windows()
        self.remembered_cost = load_cost_limit()
        self.setting_windows = False
        self.setting_cost = False
        self.action_buttons = []
        self.origin = origin_setting()
        self.history_limit = 160
        self.local_stamp = 0
        self.next_check = self.next_poll = self.expiry = 0
        self.preference_timers = {}
        self.has_orders = False
        self.overlays = {k: [] for k in self.checked}
        self.paint_jobs = {}
        self.balance_text = tk.StringVar(root, "余额待查询")
        self.credential_status = tk.StringVar(root)
        self.cultivation_text = tk.StringVar(root, "刷新账户可查看今日耕种状态。")
        self.notice = tk.StringVar(root, "选择日期，保存草稿，再勾选并启用。")
        self.next_text = tk.StringVar(root, "暂无已启用计划")
        self.mark_text = {k: tk.StringVar(root) for k in self.checked}
        self.wallet_day, self.cultivated_today = None, False
        root.title("Hola")
        mode = get_option("Appearance", "light")
        self.appearance = tk.StringVar(root, mode if mode in MODES else "light")
        setup(root, self.appearance.get())
        resize_window(root)

        header = tk.Frame(root, bg=palette.PAPER)
        on_scale(header, lambda: header.configure(height=px(64), padx=px(18)))
        header.pack(fill="x")
        header.pack_propagate(False)
        logo(header).pack(side="left")
        label(header, "Hola", 24, palette.GREEN, True).pack(side="left", padx=(6, 16))
        self.button(header, "帮助", self.open_help).pack(side="right")
        self.button(header, "设置", self.settings_menu).pack(side="right", padx=8)
        account = tk.Frame(header, bg=palette.PAPER)
        account.pack(side="right", fill="y", padx=(0, 10))
        divider = tk.Frame(account, bg=palette.LINE, width=1)
        on_scale(divider, lambda: divider.configure(height=px(22)))
        divider.pack(side="left", padx=(0, 5))
        self.balance_badge = ctk.CTkLabel(account, textvariable=self.balance_text, text="", height=32,
                                         fg_color=palette.MINT, bg_color=palette.PAPER, corner_radius=16, padx=12,
                                         font=(FONT, 15, "bold"), text_color=palette.GREEN)
        self.balance_badge.pack(side="right", padx=(4, 0))
        features = tk.Frame(header, bg=palette.PAPER)
        features.pack(side="left", fill="both", expand=True)
        features.pack_propagate(False)
        tk.Frame(root, bg=palette.LINE, height=1).pack(fill="x")
        banner = tk.Frame(root, bg=palette.BG)
        banner.pack(fill="x")
        footer = tk.Frame(root, bg=palette.BG)
        on_scale(footer, lambda: footer.configure(padx=px(18), pady=px(6)))
        footer.pack(side="bottom", fill="x")
        self.credential_label = label(footer, textvariable=self.credential_status, color=palette.GREEN, size=12, bg=palette.BG)
        self.credential_label.pack(side="left")
        tk.Frame(footer, bg=palette.BORDER, width=1, height=px(15)).pack(side="left", padx=px(12))
        self.version_btn = tk.Button(
            footer, bg=palette.BG, fg=palette.GREEN, relief="flat", bd=0, cursor="hand2", font=font(root, 12)
        )
        self.version_btn.pack(side="right")
        self.notice_bar = NoticeBar(footer, self.notice)
        self.notice_bar.pack(side="left", fill="x", expand=True, padx=(0, 8))
        body = tk.Frame(root, bg=palette.BG)
        on_scale(body, lambda: body.configure(padx=px(18)))
        body.pack(fill="both", expand=True, pady=(12, 0))
        self.tabs = Navigation(features, body, ["定时签到", "历史补签", "果果农场", "果果账户", "果果渔场", "消息中心", "排行榜", "果果小馆"],
                               self.on_tab, pinned={3: account}, order=(0, 1, 2, 4, 7, 5, 6))
        normal, makeup, farm, fruit, fishing, messaging, rankings, bistro = self.tabs.pages
        self.tab_kinds = dict(zip(map(str, self.tabs.pages),
                                  ("normal", "makeup", "farm", "fruit", "fishing", "messaging", "rank", "bistro")))
        selected = get_option("DraftSlots", ",".join(SLOT_NAME)).split(",")
        self.normal_slots = {slot: tk.BooleanVar(root, slot in selected) for slot in SLOT_NAME}
        self.normal_switches = {}
        self.makeup_slots = {slot: tk.BooleanVar(root, True) for slot in SLOT_NAME}
        self.makeup_switches = {}
        self.trees, self.view_buttons, self.enable_btn = {}, {}, None
        self.build_plan(normal, "normal")
        self.build_plan(makeup, "makeup")
        self.update_slots()
        if not any(v.get() for v in self.normal_slots.values()):
            self.notice.set("请至少开启一个签到时段，再保存草稿。")
        wallet = panel(fruit, 20)
        wallet.shell.pack(fill="both", expand=True)
        self.add_fruit_page(wallet)
        self.farm = FarmPanel(self, farm)
        self.fishing = FishingPanel(self, fishing)
        self.bistro = BistroPanel(self, bistro)
        action = "exit" if get_option("CloseAction", "tray") == "exit" else "tray"
        self.close_action = tk.StringVar(root, action)
        self.tray = SystemTray(self)
        root.protocol("WM_DELETE_WINDOW", self.tray.window_close if os.name == "nt" else self.close)
        self.messaging = MessagePanel(self, messaging)
        self.rankings = Leaderboards(self, rankings)
        self.updater = UpdatePanel(self, banner)
        self.version_btn.configure(textvariable=self.updater.status, command=self.updater.details)
        self.refresh()
        self.load_startup_wallet()
        root.after(1800, self.poll_visible)
        if acknowledge_install():
            self.notice.set("上次升级未完成，已重新启动原版本。")

    def settings_menu(self):
        """打开站点、更新与帮助菜单。无输入，无返回值。"""
        menu = tk.Menu(
            self.root,
            tearoff=False,
            bg=palette.PAPER,
            font=font(self.root),
            activebackground=palette.MINT,
            activeforeground=palette.GREEN,
        )
        menu.add_command(label=self.origin or "未设置站点", state="disabled")
        menu.add_command(label="设置站点", command=self.edit_origin)
        menu.add_command(label="设置令牌", command=self.edit_token)
        choices = tk.Menu(menu, tearoff=False, font=font(self.root))
        for value, title in MODES.items():
            choices.add_radiobutton(label=title, variable=self.appearance, value=value, command=self.change_theme)
        menu.add_cascade(label="外观", menu=choices)
        if os.name == "nt":
            actions = tk.Menu(menu, tearoff=False, font=font(self.root))
            for value, title in (("tray", "最小化到托盘"), ("exit", "退出程序")):
                actions.add_radiobutton(label=title, variable=self.close_action, value=value,
                                        command=self.save_close_action)
            menu.add_cascade(label="关闭按钮", menu=actions)
        menu.add_separator()
        menu.add_command(label="版本与更新", command=self.updater.details)
        menu.add_command(label="GitHub 仓库", command=partial(webbrowser.open_new_tab, GITHUB_URL))
        if os.name == "nt":
            menu.add_separator()
            menu.add_command(label="退出 Hola", command=self.close)
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def save_close_action(self):
        try:
            set_option("CloseAction", self.close_action.get())
        except OSError:
            self.notice.set("关闭按钮的行为已切换，Windows 未能保存偏好。")

    def change_theme(self, save=True):
        mode = self.appearance.get()
        if switch_theme(self.root, mode):
            self.messaging.post(dark=palette.dark)
        if save:
            try:
                set_option("Appearance", mode)
            except OSError:
                self.notice.set("外观已切换，Windows 未能保存偏好。")

    def on_tab(self):
        """切换页面时按需加载农场和最近账单状态。无输入，无返回值。"""
        self.notice.set("")
        self.messaging.set_visible(self.active_kind() == "messaging")
        if self.active_kind() == "bistro":
            self.bistro.open()
            return
        if (self.active_kind() == "farm" and not self.busy and (not self.farm.data or self.farm.bistro_changed)
                and self.origin and token_for(self.origin)):
            self.farm.refresh()
        elif self.active_kind() == "fishing":
            self.fishing.open()
        elif self.active_kind() == "fruit":
            self.load_profile()
        elif self.active_kind() == "rank":
            self.rankings.open()
        elif self.active_kind() in self.trees:
            self.show_detail()

    def build_plan(self, parent, kind):
        """输入 parent 为单页容器、kind 为签到类型。创建表单及列表，无返回值。"""
        normal = kind == "normal"
        banner = PageBanner(parent, kind)
        banner.pack(fill="x", pady=(0, 11))
        top = tk.Frame(banner.content, bg=banner.base)
        top.pack(anchor="w")
        label(top, "定时签到" if normal else "历史补签", 26, "white", True, bg=banner.base).pack(side="left")
        if normal:
            now = self.button(top, "立即打卡", self.check_now, True)
            now.configure(fg_color=palette.MINT, text_color=palette.GREEN, hover_color=palette.MINT_HOVER)
            now.pack(side="left", padx=(18, 0))
            subtitle = label(banner.content, textvariable=self.next_text, color="#cef0e7", bg=banner.base)
        else:
            subtitle = label(banner.content, "上月 1 日至当前时刻前    ·    08:00:00 – 22:59:59",
                             color="#dde5ff", bg=banner.base)
        subtitle.pack(anchor="w", pady=(px(9), 0))
        form = panel(parent, 14)
        form.shell.pack(fill="x", pady=(0, 12))
        fields = {"dates": [], "date_text": tk.StringVar(self.root, "选择日期")}
        label(form, "签到日期" if normal else "补签日期", 13, palette.SUB, True).grid(
            row=0, column=0, sticky="w", pady=(0, 5)
        )
        datebtn = ttk.Button(form, textvariable=fields["date_text"], command=partial(self.pick_dates, kind))
        datebtn.grid(row=1, column=0, sticky="ew", padx=(0, 12))
        on_scale(form, lambda: form.grid_columnconfigure(0, weight=1, minsize=px(128)))
        entries = {}
        for col, (slot, title) in enumerate(SLOT_NAME.items(), 1):
            heading = tk.Frame(form, bg=palette.PAPER)
            heading.grid(row=0, column=col, sticky="w", pady=(0, 5))
            slot_label = label(heading, f"  {title}时段", 13, palette.GOLD if col == 1 else palette.VIOLET, True)
            symbol(slot_label, slot)
            slot_label.pack(side="left")
            variables = self.normal_slots if normal else self.makeup_slots
            switches = self.normal_switches if normal else self.makeup_switches
            toggle = toggle_switch(heading, variables[slot])
            toggle.pack(side="left", padx=8)
            switches[slot] = toggle
            variables[slot].trace_add("write", partial(self.update_slots, kind))
            frame = tk.Frame(form, bg=palette.PAPER)
            frame.grid(row=1, column=col, sticky="ew", padx=(0, 12))
            bounds = self.remembered_windows.get((kind, slot), DEFAULT_WINDOWS[slot])
            fields[slot] = tuple(tk.StringVar(self.root, value) for value in bounds)
            controls = []
            for i, variable in enumerate(fields[slot]):
                variable.trace_add("write", partial(self.remember_window, kind, slot, fields[slot]))
                if i:
                    label(frame, "–", 13, palette.SUB).pack(side="left", padx=2)
                entry = ttk.Entry(frame, textvariable=variable, width=8, justify="center")
                entry.pack(side="left", fill="x", expand=True)
                controls.append(entry)
            btn = ttk.Button(frame, style="Clock.TButton", width=0, command=partial(self.pick_window, kind, slot))
            symbol(btn, "clock")
            btn.pack(side="left", padx=(3, 0))
            entries[slot] = controls + [btn]
            form.grid_columnconfigure(col, weight=2)
        if normal:
            self.normal_fields, self.normal_time_entries = fields, entries
            label(form, "上限 / 果果", 13, palette.SUB, True).grid(row=0, column=3, sticky="w", pady=(0, 5))
            self.cost = tk.StringVar(self.root, str(self.remembered_cost))
            self.cost.trace_add("write", self.remember_cost)
            ttk.Entry(form, width=7, textvariable=self.cost, justify="center").grid(
                row=1, column=3, padx=(0, 12)
            )
            self.save_button = self.button(form, "保存草稿", self.save, True)
            self.save_button.grid(row=1, column=4)
            self.button(form, "重置", self.new_plan).grid(row=1, column=5, padx=(6, 0))
        else:
            self.makeup_fields, self.makeup_time_entries = fields, entries
            self.preview_button = self.button(form, "预览补签和报价", self.preview, True)
            self.preview_button.grid(row=1, column=3)
        card = panel(parent, 12)
        card.shell.pack(fill="both", expand=True)
        controls = tk.Frame(card, bg=palette.PAPER)
        controls.pack(fill="x", pady=(0, 10))
        tab = self.button(
            controls, "当前排程" if normal else "本次预览", partial(self.switch_view, kind, False), True
        )
        tab.pack(side="left")
        history = self.button(controls, "历史排程" if normal else "历史记录", partial(self.switch_view, kind, True))
        history.pack(side="left", padx=5)
        self.view_buttons[kind] = (tab, history)
        Action(controls, "站点历史", self.open_site_history).pack(side="left")
        self.button(controls, "刷新", self.refresh).pack(side="right")
        self.button(controls, "更多 ▾", partial(self.more, kind)).pack(side="right", padx=6)
        if normal:
            self.enable_btn = self.button(controls, "启用当天", self.enable, True)
            self.enable_btn.pack(side="right")
        else:
            self.button(controls, "确认补签", self.confirm, True).pack(side="right")
            self.button(controls, "重新补签", self.retry_makeup).pack(side="right", padx=6)
        label(controls, textvariable=self.mark_text[kind], size=13, color=palette.SUB).pack(side="left", padx=7)
        cols = [
            ("check", "☐", 45),
            ("day", "日期", 112),
            ("kind", "类型", 68),
            ("window", "时间段", 171),
            ("chosen", "打卡时刻", 103),
            ("cost", "费用 / 果果", 110),
            ("state", "状态", 120),
            ("detail", "结果", 145),
            ("menu", "", 48),
        ]
        tree = table(card, cols, many=not normal)
        tree.empty = tk.Frame(tree, bg=palette.PAPER)
        label(tree.empty, "还没有签到计划" if normal else "还没有补签预览", 17, palette.INK, True).pack(pady=(0, 7))
        prompt = "选择日期和时段，保存草稿后勾选启用。" if normal else "选择已过去的时段，今天也可以补签。"
        label(tree.empty, prompt, 14, palette.SUB).pack()
        tree.tag_configure("checked", background=palette.CHECKED)
        tree.column("check", stretch=False, anchor="center")
        tree.column("menu", stretch=False, anchor="center")
        self.trees[kind] = tree
        tree.bind("<<TreeviewSelect>>", self.show_detail)
        tree.bind("<Button-1>", partial(self.click_check, kind))
        tree.bind("<Button-3>", partial(self.row_menu, kind))
        tree.bind("<space>", partial(self.key_check, kind))
        for event in ("<Configure>", "<ButtonRelease-1>", "<KeyRelease>", "<MouseWheel>", "<Map>"):
            tree.bind(event, partial(self.defer_badges, kind), add="+")
        scroll = tree.master.winfo_children()[1]
        tree.configure(yscrollcommand=partial(self.scrolled, kind, scroll))

    def update_slots(self, changed=None, *_):
        """停用的时间仍保留原值。单条编辑临时锁定时段，不覆盖新草稿偏好。"""
        for slots, entries, button in (
            (self.normal_slots, self.normal_time_entries, self.save_button),
            (self.makeup_slots, self.makeup_time_entries, self.preview_button),
        ):
            for slot, var in slots.items():
                for entry in entries[slot]:
                    entry.state(["!disabled" if var.get() else "disabled"])
            enabled = any(v.get() for v in slots.values())
            button.state(["!disabled" if enabled and not self.busy else "disabled"])
        for switch in self.normal_switches.values():
            switch.configure(state="disabled" if self.edit_id else "normal")
        if changed == "normal" and not self.edit_id:
            selected = ",".join(s for s, v in self.normal_slots.items() if v.get())
            self.defer_preference("DraftSlots", partial(set_option, "DraftSlots", selected))
            self.notice.set("请选择至少一个签到时段。" if not selected else "保存草稿只会添加已开启的时段。")

    def scrolled(self, kind, scroll, first, last):
        """输入 kind 为页名，scroll 为滚动条，first、last 为可见区间比例。同步状态标签，无返回值。"""
        scroll.set(first, last)
        self.defer_badges(kind)

    def defer_badges(self, kind, event=None):
        """输入 kind 为页名、event 为可选视图事件。合并连续重绘，无返回值。"""
        if kind not in self.paint_jobs and not getattr(self, "closing", False):
            self.paint_jobs[kind] = self.root.after_idle(self.paint_badges, kind)

    def paint_badges(self, kind):
        """输入 kind 为列表类别。复用可见行的状态与早晚标识控件，避免为历史全表创建标签。无返回值。"""
        self.paint_jobs.pop(kind, None)
        tree = self.trees[kind]
        if not tree.winfo_ismapped():
            return
        badges = self.overlays[kind]
        slots = tree.get_children()
        index = int(tree.yview()[0] * len(slots) + 0.5)
        used = 0
        for rid in slots[index : index + tree.winfo_height() // px(43) + 2]:
            bbox = tree.bbox(rid, "state")
            if not bbox or rid not in self.jobs:
                continue
            x, y, w, h = bbox
            if x + w > tree.winfo_width() + 2 or w < px(73) or y + h > tree.winfo_height():
                continue
            if used == len(badges):
                badge = label(tree, size=13)
                badge.bind("<Button-1>", partial(self.badge_select, tree))
                badge.bind("<MouseWheel>", lambda e, t=tree: t.yview_scroll(-int(e.delta / 120) * 3, "units"))
                badges.append(badge)
            badge = badges[used]
            used += 1
            row = self.jobs[rid]
            fg, bg = {
                "scheduled": (palette.BLUE, palette.BLUE_BG),
                "succeeded": (palette.GREEN, palette.MINT),
                "missed": (palette.RED, palette.RED_BG),
                "failed": (palette.RED, palette.RED_BG),
                "quoted": (palette.BLUE, palette.BLUE_BG),
                "draft": (palette.SUB, palette.NEUTRAL),
            }.get(row["state"], (palette.GOLD, palette.GOLD_BG))
            badge.rid = rid
            badge.configure(text=tree.set(rid, "state"), bg=bg, fg=fg, anchor="center")
            badge.place(
                x=x, y=y + (h - px(25)) // 2,
                width=min(w - 2, max(px(73), badge.winfo_reqwidth() + px(12))), height=px(25)
            )
        for badge in badges[used:]:
            badge.place_forget()

    def badge_select(self, tree, event):
        """输入 tree 为列表、event 为状态标签点击事件。选中关联行，无返回值。"""
        tree.selection_set(event.widget.rid)
        tree.focus(event.widget.rid)
        tree.focus_set()

    def open_guide(self, view):
        key = "fishing" if view in ("catches", "species") else view
        win = self.guides.get(key)
        if win is not None and win.winfo_exists() and win.current_account() != win.account:
            win.destroy()
        if win is None or not win.winfo_exists():
            if key == "fishing":
                win = FishingBoards(self, view)
            else:
                win = {"atlas": AtlasWindow, "badges": BadgeWindow}[key](self)
            self.guides[key] = win
        else:
            if key == "fishing":
                win.switch(view)
            win.deiconify()
            win.lift()
        return win

    def open_site_history(self):
        if self.site_history and self.site_history.winfo_exists():
            self.site_history.deiconify()
            self.site_history.lift()
        elif self.origin and token_for(self.origin):
            self.site_history = SiteHistory(self)
        else:
            self.notice.set("请设置站点及拥有签到读取权限的令牌。")

    def more(self, kind):
        """输入 kind 为当前签到类型。弹出批量和选中项操作菜单，无返回值。"""
        if self.busy:
            return
        menu = tk.Menu(self.root, tearoff=False, bg=palette.PAPER, font=font(self.root))
        if kind == "normal":
            menu.add_command(label="编辑时段", command=self.edit)
            menu.add_command(label="归档已完成", command=self.archive_finished)
        for text, fn in (
            ("重抽时刻", self.redraw),
            ("查看站点历史", self.open_site_history),
            ("核对原请求（只读）", self.retry),
            ("重送原请求…", partial(self.retry, True)),
            ("取消所选", self.cancel),
            ("加载更多历史", self.load_more),
        ):
            menu.add_command(label=text, command=fn)
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def row_menu(self, kind, event):
        """输入 kind 为列表类型、event 为点击事件。行内菜单只作用于对应一行，返回事件停止标志。"""
        tree = self.trees[kind]
        row = tree.identify_row(event.y)
        if row and not self.busy:
            tree.selection_set(row)
            self.checked[kind].clear()
            self.show_checks(kind)
            self.more(kind)
        return "break"

    def load_more(self):
        """增加历史查询上限，单位条。无输入，无返回值。"""
        self.history_limit += 160
        self.refresh()

    def switch_view(self, kind, history):
        """输入 kind 为列表类别、history 为历史视图布尔标志。无返回值。"""
        if kind == "normal":
            self.show_normal_history = history
        else:
            self.show_makeup_history = history
        self.draw_rows(list(self.jobs.values()), None)
        self.notice.set("可从「更多」继续加载更早记录。" if history else "")

    def check_now(self):
        """读取当前账号的服务器时间、报价与冲突计划。无输入，无返回值。"""
        self.invoke("immediate-quote", origin=self.origin)

    def confirm_now(self, info):
        """输入 info 为单笔即时打卡报价，费用和余额为果果。提交前确认替换范围，无返回值。"""
        cost, balance = info["price"], info["balance"]
        body = [
            f"{info['day']}  {info['now'][11:19]}  ·  {SLOT_NAME[info['slot']]}（北京时间）",
            f"按服务器当前时间打卡，费用 {cost} 果果。",
        ]
        if balance is not None:
            body.append(f"可用 {balance:,} 果果，预计剩余 {balance-cost:,} 果果。")
        if info["guard"]:
            body.append("成功后替代本时段原计划。结果待核对时暂停原计划，另一时段不受影响。")
        if self.dialog.askyesno("确认立即打卡", "\n".join(body), parent=self.root):
            self.invoke("immediate", expected=info)
        else:
            self.notice.set("未提交打卡。")

    def click_check(self, kind, event):
        """处理 kind 列表中的勾选列。event 为鼠标事件，返回 Tk 事件控制字符串或 None。"""
        tree = event.widget
        if tree.identify_column(event.x) == "#9":
            return self.row_menu(kind, event)
        if tree.identify_column(event.x) != "#1":
            return None
        if tree.identify_region(event.x, event.y) == "heading":
            rows = tree.get_children()
            marks = self.checked[kind]
            if set(rows) <= marks:
                marks.difference_update(rows)
            else:
                marks.update(rows)
            self.show_checks(kind)
            return "break"
        row_id = tree.identify_row(event.y)
        if row_id:
            self.toggle_check(kind, row_id)
            return "break"
        return None

    def key_check(self, kind, event):
        """用空格勾选 kind 列表的焦点行。event 为 Tk 键盘事件。返回 Tk 事件控制字符串。"""
        row_id = event.widget.focus()
        if row_id:
            self.toggle_check(kind, row_id)
        return "break"

    def toggle_check(self, kind, row_id):
        """切换 kind 列表中标量 row_id 的勾选。无返回值。"""
        marks = self.checked[kind]
        if row_id in marks:
            marks.remove(row_id)
        else:
            marks.add(row_id)
        self.show_checks(kind)

    def show_checks(self, kind):
        """在 kind 列表中更新行和表头勾选显示。无返回值。"""
        tree = self.trees[kind]
        rows = tree.get_children()
        marks = self.checked[kind]
        for row_id in rows:
            symbol = "☑" if row_id in marks else "☐"
            if tree.set(row_id, "check") != symbol:
                tree.set(row_id, "check", symbol)
                tree.item(
                    row_id,
                    tags=("checked",) if row_id in marks else (("stripe",) if tree.index(row_id) % 2 else ()),
                )
        count = len(marks.intersection(rows))
        tree.heading("check", text="☑" if count and count == len(rows) else "▣" if count else "☐")

        note = f"已勾选 {count} 条" if count else f"共 {len(rows)} 条"
        if kind == "normal":
            self.enable_btn.configure(text="启用所选" if count else "启用当天")
        elif count:
            total = sum(
                self.jobs[x]["quoted_cost"] or 0
                for x in marks.intersection(rows)
                if self.jobs[x]["state"] in {"quoted", "approved"}
            )
            note += f"  ·  小计 {total} 果果"
        self.mark_text[kind].set(note)
        self.defer_badges(kind)

    def pick_dates(self, kind):
        """为标量签到类型 kind 打开日期弹窗，确认后更新表单。无返回值。"""
        today = beijing_now().date()
        if kind == "normal":
            fields, minimum, maximum = self.normal_fields, today, None
        else:
            minimum = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
            fields, maximum = self.makeup_fields, today
        picker = CalendarDialog(
            self.root,
            self.tk,
            self.ttk,
            fields["dates"],
            minimum,
            maximum,
            kind == "normal" and self.edit_id is not None,
        )
        self.root.wait_window(picker.window)
        if picker.result is not None:
            self.set_dates(fields, picker.result)

    def set_dates(self, fields, dates):
        """更新表单 fields 的 N 天日期与摘要。无返回值。"""
        fields["dates"] = dates
        shown = dates[0].isoformat() if len(dates) == 1 else f"已选 {len(dates)} 天" if dates else "选择日期"
        fields["date_text"].set(shown + "  ▾")

    def pick_window(self, kind, slot):
        """为签到类型 kind 的早晚标记 slot 打开滚动时间选择器。"""
        fields = self.normal_fields if kind == "normal" else self.makeup_fields
        try:
            start, end = (time.fromisoformat(value.get().strip()) for value in fields[slot])
        except ValueError:
            start, end = (
                time.fromisoformat(value)
                for value in self.remembered_windows.get((kind, slot), DEFAULT_WINDOWS[slot])
            )
        picker = TimeWindowDialog(self.root, self.tk, self.ttk, SLOT_NAME[slot], start, end, kind == "makeup")
        self.root.wait_window(picker.window)
        if picker.result is not None:
            self.set_window_fields(fields[slot], picker.result)
            self.remember_window(kind, slot, fields[slot])

    def set_window_fields(self, variables, bounds):
        """向两个输入变量 variables 填入秒级时段 bounds。无返回值。"""
        self.setting_windows = True
        try:
            for variable, value in zip(variables, bounds):
                variable.set(value)
        finally:
            self.setting_windows = False

    def remember_window(self, kind, slot, variables, *_trace):
        """保存用户填写的早晚时段。kind、slot 为无单位标签，variables 含起止时间。无返回值。"""
        if self.setting_windows:
            return
        try:
            bounds = tuple(
                time.fromisoformat(value.get().strip()).strftime("%H:%M:%S") for value in variables
            )
        except ValueError:
            return  # 键入一半的时刻沿用最近可用值。
        if bounds[0] > bounds[1]:
            return
        self.remembered_windows[(kind, slot)] = bounds
        self.defer_preference((kind, slot), partial(save_time_window, kind, slot, bounds))

    def defer_preference(self, key, save):
        """输入 key 为偏好键、save 为保存回调。合并 450 毫秒内的连续输入，无返回值。"""
        if key in self.preference_timers:
            self.root.after_cancel(self.preference_timers[key][0])
        self.preference_timers[key] = (self.root.after(450, self.flush, key), save)

    def flush(self, key):
        """输入 key 为单个偏好键。写入最新有效偏好，无返回值。"""
        try:
            self.preference_timers.pop(key)[1]()
        except OSError:
            self.notice.set("Windows 偏好保存失败。")

    def button(self, parent, title, action, primary=False):
        """创建一个按钮。parent 为容器，title 为标量文字，action 为回调，primary 为无量纲样式标志。

        返回单个 Tk 按钮部件。
        """
        button = Action(parent, title, action, primary)
        self.action_buttons.append(button)
        return button

    def fields(self, variables, slots):
        """读取表单变量映射 variables 和一至两个早晚标记 slots，返回日期序列和起止秒级时间。"""
        days = [day.isoformat() for day in variables["dates"]]
        if not days:
            raise CheckinError("请在日历中选择至少一个日期。")
        if not slots:
            raise CheckinError("请至少开启一个时段。")
        start, end = (value.get().strip() for value in variables[slots[0]])
        result = {"days": days, "start": start, "end": end, "slot": slots[0]}
        if len(slots) == 2:
            result["evening_start"], result["evening_end"] = (
                value.get().strip() for value in variables[slots[1]]
            )
        return result

    def close(self, install=False):
        """输入 install 为是否确认重启安装标志。等待写操作结束再退出，无返回值。"""
        if self.busy or self.messaging.writing or self.poll_future and not self.poll_future.done():
            self.notice.set("正在完成当前操作，完成后将自动关闭。")
            self.root.after(250, self.close, install)
            self.closing = True
            return
        self.closing = False
        if not self.updater.closing(install):
            return
        for key in list(self.preference_timers):
            self.flush(key)
        for timer in list(self.paint_jobs.values()):
            self.root.after_cancel(timer)
        self.paint_jobs.clear()
        self.closing = True
        self.messaging.clear()
        self.tray.close()
        self.executor.shutdown(wait=False)
        self.read_executor.shutdown(wait=False, cancel_futures=True)
        # 一并取消控件库的缩放及主题计时器，避免窗口销毁后仍回调旧控件。
        for timer in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", timer)
        self.root.destroy()

    def selected(self):
        """仅在选中单条记录时返回该记录，否则返回 None。无输入，无物理单位。"""
        rows = self.selected_rows()
        return rows[0] if len(rows) == 1 else None

    def selected_rows(self):
        """返回当前选中的 N 条记录。无输入，无物理单位。"""
        tree = self.active_tree()
        return [self.jobs[row_id] for row_id in tree.selection()] if tree is not None else []

    def checked_rows(self):
        """返回当前页勾选的 N 条可见记录。无输入，无物理单位。"""
        kind = self.active_kind()
        if kind not in self.trees:
            return []
        return [
            self.jobs[row_id] for row_id in self.trees[kind].get_children() if row_id in self.checked[kind]
        ]

    def active_kind(self):
        """返回当前标签页标识，标量字符串。无输入。"""
        return self.tab_kinds[self.tabs.select()]

    def active_tree(self):
        """返回当前计划列表的 Treeview 或 None。无输入，无物理单位。"""
        return self.trees.get(self.active_kind())

    def show_detail(self, event=None):
        """显示选中项结果。event 为 Tk 事件或 None，无返回值。"""
        if event is not None and event.widget != self.active_tree():
            return
        rows = self.selected_rows()
        if len(rows) == 1 and rows[0]["detail"]:
            self.notice.set(result_text(rows[0]))
        elif len(rows) > 1:
            self.notice.set(f"已选 {len(rows)} 条。可为所选失败记录重新补签。")

    def invoke(self, command, **inputs):
        """安排命令 command 在后台执行。inputs 为参数映射，无返回值。"""
        if self.busy or getattr(self, "closing", False):
            return
        if command in {"wallet", "cultivate"} and self.startup_wallet is not None:
            self.discard_startup_wallet()
            self.balance_text.set("余额待查询")
        self.busy = True
        # 读写分离，丢弃旧轮询的展示结果，避免覆盖较新的用户操作。
        if self.poll_future:
            self.poll_future.cancel()
            self.poll_future = None
        self.local_stamp = 0
        for button in self.action_buttons:
            button.state(["disabled"])
        if command in FISHING_COMMANDS:
            self.fishing.update_buttons()
        if command == "fishing-practice":
            self.notice.set("免费练习中，正在按实际时间抛竿、等候咬钩和收线…")
        elif command not in ("list", "farm-view", "fishing-view", "bistro-view"):
            self.notice.set("处理中…")
        future = self.executor.submit(self.execute_and_list, command, inputs)
        self.root.after(75, self.finish, future, command)

    def execute_and_list(self, command, inputs, observe=True):
        """执行 command 并读取状态。inputs 为参数映射，observe 为是否推送中间状态的布尔值。

        返回 (操作结果, N 条计划)。
        """
        standalone = (command in FRUIT_COMMANDS or command in FARM_COMMANDS or command in FISHING_COMMANDS
                      or command in BISTRO_COMMANDS)
        if not standalone:
            inputs["history_limit"] = self.history_limit
        result = operate(command, on_update=self.updates.put if observe else None, **inputs)
        if standalone:
            return result, None
        return result, result if command in {"list", "poll-makeup"} else operate(
            "list", history_limit=self.history_limit
        )

    def finish(self, future, command):
        """展示后台命令结果。future 为任务对象，command 为标量命令，无返回值。"""
        latest = fishing_text = None
        while True:
            try:
                latest = self.updates.get_nowait()
                if command in FISHING_COMMANDS and isinstance(latest, str):
                    fishing_text = latest
            except Empty:
                break
        if latest is not None and command in FISHING_COMMANDS:
            self.fishing.lake.set_meter(latest if isinstance(latest, dict) else None)
            if fishing_text is not None:
                self.notice.set(fishing_text)
                self.fishing.tip.configure(text=fishing_text)
        elif latest is not None:
            self.draw_rows(latest, None)
        if not future.done():
            self.root.after(75, self.finish, future, command)
            return
        self.busy = False
        for button in self.action_buttons:
            button.state(["!disabled"])
        self.update_fruit_buttons()
        self.update_slots()
        self.farm.update_buttons()
        self.fishing.update_buttons()
        try:
            result, rows = future.result()
            if command in BISTRO_COMMANDS:
                self.bistro.render(command, result)
                return
            if command in FISHING_COMMANDS:
                self.fishing.render(command, result)
                return
            if command in FARM_COMMANDS:
                self.farm.render(command, result)
                return
            if command in FRUIT_COMMANDS:
                self.finish_fruit(command, result)
                return
        except (CheckinError, ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
            if command in BISTRO_COMMANDS:
                self.bistro.failed(command, str(exc))
            if command in FISHING_COMMANDS:
                self.fishing.failed(command, str(exc))
            self.notice.set(str(exc))
            if len(str(exc)) > 220:
                show_details(self.root, f"{APP_NAME} · 操作失败", str(exc))
            else:
                self.dialog.showerror(APP_NAME, str(exc), parent=self.root)
            return
        if getattr(self, "closing", False) and command in {"immediate-quote", "makeup-quote"}:
            return
        if command == "immediate-quote":
            self.draw_rows(rows, None)
            self.confirm_now(result)
            return
        if command == "immediate":
            self.show_normal_history = False
            self.draw_rows(rows, result["id"])
            self.notice.set(f"立即打卡 · {STATUS[result['state']]}  {result_text(result)}")
            self.load_startup_wallet()
            return
        focus_id = None
        if command in {"makeup-preview", "retry-makeup"}:
            focus_id = result[0]["id"]
            self.current_makeup = {row["id"] for row in result}
            self.checked["makeup"] = set(self.current_makeup)
            self.show_makeup_history = False
        elif command == "redraw":
            focus_id = result["id"]
        elif command in {"plan", "edit"} and result:
            self.show_normal_history = False
            focus_id = result[0]["id"]
            self.clear_edit()
        self.draw_rows(rows, focus_id)
        if command in {"makeup-preview", "retry-makeup"}:
            subtotal = sum(row["quoted_cost"] for row in result)
            skipped = command == "makeup-preview" and len(result) < self.preview_count
            hint = "已跳过今天尚未开始的时段。" if skipped else ""
            self.notice.set(f"{hint}已预览 {len(result)} 笔，单项合计 {subtotal} 果果。确认时显示打包费。")
        elif command == "makeup-quote":
            count = len(result["plan_ids"])
            prompt = (
                f"提交勾选的 {count} 笔补签？\n"
                f"单项合计 {result['subtotal']} 果果，打包费 {result['packing_fee']} 果果。\n"
                f"确认总额 {result['total']} 果果。"
            )
            if self.dialog.askyesno("确认补签费用", prompt, parent=self.root):
                self.invoke(
                    "makeup-confirm",
                    batch_id=None,
                    plan_ids=result["plan_ids"],
                    total=result["total"],
                    expected=result["expected"],
                )
        elif command == "makeup-confirm":
            states = Counter(row["state"] for row in result)
            self.notice.set(
                f"已签到 {states['succeeded']} 笔，处理中 {states['pending']} 笔，失败 {states['failed']} 笔，费用变化 {states['price_changed']} 笔。"
            )
            self.load_startup_wallet()
        elif command in {"enable-day", "enable-selected"}:
            self.notice.set(f"已启用 {len(result)} 条签到计划。")
        elif command == "redraw":
            chosen = job_time(result, "chosen_at").strftime("%H:%M:%S")
            detail = ("后台任务已更新。" if result["state"] == "scheduled" else "") + result["detail"]
            self.notice.set(f"新时刻 {chosen}。{detail}")
        elif command in {"retry", "receipt"}:
            self.load_startup_wallet()
            self.notice.set(result_text(result))
        elif command == "poll-makeup":
            self.notice.set("已查询原补签单，请查看对应行的处理结果。此次查询未重送。")
        elif command in {"cancel", "cancel-selected"}:
            self.notice.set("已取消选中的未提交计划。")
        elif command == "archive":
            if result:
                self.notice.set(f"已把 {len(result)} 条已签到或因站点记录跳过的计划移入历史排程。")
            else:
                self.notice.set("当前没有可归档记录。")
        elif command in {"plan", "edit"}:
            self.notice.set("已保存。可选择该日期并启用当天计划。")

    def poll_visible(self):
        """低成本检测外部写入和窗口到期，独立轮询所有在途整单。无输入，无返回值。"""
        self.root.after(1500, self.poll_visible)
        if self.appearance.get() == "system":
            self.change_theme(save=False)
        if getattr(self, "closing", False):
            return
        self.messaging.tick()
        self.farm.check_goldens()
        self.bistro.tick()
        if self.busy:
            return
        self.update_fruit_buttons()
        if self.active_kind() == "farm" and self.farm.tick():
            return
        if self.active_kind() == "fishing":
            self.fishing.tick()
        if self.poll_future:
            if not self.poll_future.done():
                return
            try:
                _, rows = self.poll_future.result()
                if self.poll_stamp == self.local_stamp:
                    # 前台提交在各自的回执中刷新余额，此处只补查后台任务引起的变化。
                    if any(
                        row["state"] == "succeeded"
                        and row["id"] in self.jobs
                        and self.jobs[row["id"]]["state"] != "succeeded"
                        for row in rows
                    ):
                        self.load_startup_wallet()
                    self.draw_rows(rows, None)
            except (CheckinError, ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
                self.notice.set(f"后台刷新未完成：{exc}")
                self.next_poll = monotonic() + 30
            self.poll_future = None
        now = monotonic()
        changed = (
            database_time() != self.local_stamp
            or now >= self.next_check
            or (self.expiry and beijing_now().timestamp() >= self.expiry)
        )
        pending = now >= self.next_poll and self.has_orders
        if pending or changed:
            self.local_stamp = database_time()
            self.poll_stamp = self.local_stamp
            self.next_check = now + 90
            self.next_poll = now + 8
            self.poll_future = self.read_executor.submit(
                self.execute_and_list, "poll-makeup" if pending else "list", {}, False
            )

    def archive_finished(self):
        """把已签到的排程移入历史排程。无输入，无返回值。"""
        finished = [
            row
            for row in self.jobs.values()
            if row["kind"] == "normal" and row["state"] in {"succeeded", "site_exists"} and not row.get("archived")
        ]
        if not finished:
            self.notice.set("当前没有可归档记录。")
            return
        prompt = f"把 {len(finished)} 条已签到或因站点记录跳过的计划移入历史排程？"
        if self.dialog.askyesno("归档已完成", prompt, parent=self.root):
            self.invoke("archive")

    def draw_rows(self, rows, focus_id):
        """原位更新两个列表。rows 为 N 条记录，focus_id 为选中编号或 None。无返回值。"""
        self.jobs = {row["id"]: row for row in rows}
        self.has_orders = any(r["order_id"] and r["state"] == "pending" for r in rows)
        ends = [
            job_time(r, "window_end").timestamp() + 1 for r in rows if r["state"] in {"draft", "scheduled"}
        ]
        self.expiry = min(ends, default=0)
        upcoming = min((job_time(r, "precheck_at" if r.get("precheck_at") else "chosen_at")
                        for r in rows if r["state"] == "scheduled"), default=None)
        self.next_text.set(upcoming.strftime("下一次   %m月%d日  %H:%M:%S") if upcoming else "暂无已启用计划")
        if self.edit_id and (
            self.edit_id not in self.jobs or self.jobs[self.edit_id]["state"] not in {"scheduled", "draft"}
        ):
            self.new_plan()
        for k, history in (("normal", self.show_normal_history), ("makeup", self.show_makeup_history)):
            for index, btn in enumerate(self.view_buttons[k]):
                on = bool(index) == history
                btn.configure(
                    fg_color=palette.MINT if on else palette.PAPER,
                    text_color=palette.GREEN if on else palette.SUB,
                    hover_color=palette.MINT_HOVER,
                    border_width=0 if on else 1,
                )
        makeup = [row for row in rows if row["kind"] == "makeup"]
        if self.current_makeup is None and makeup:
            latest = max(makeup, key=lambda row: row.get("sequence", 0))["batch_id"]
            self.current_makeup = {row["id"] for row in makeup if row["batch_id"] == latest}
            self.checked["makeup"].update(
                row["id"]
                for row in makeup
                if row["id"] in self.current_makeup and row["state"] in {"quoted", "approved"}
            )
        self.update_tree(
            "normal",
            [
                row
                for row in rows
                if row["kind"] == "normal" and bool(row.get("archived")) == self.show_normal_history
            ],
        )
        self.update_tree(
            "makeup", [row for row in makeup if self.show_makeup_history or row["id"] in self.current_makeup]
        )
        if focus_id in self.jobs:
            tree = self.trees[self.jobs[focus_id]["kind"]]
            if tree.exists(focus_id):
                tree.selection_set(focus_id)
                tree.see(focus_id)

    def update_tree(self, kind, rows):
        """按无单位 kind 和 N 条 rows 更新一张列表，保留已有行和勾选。无返回值。"""
        tree = self.trees[kind]
        if rows or (self.show_normal_history if kind == "normal" else self.show_makeup_history):
            tree.empty.place_forget()
        else:
            tree.empty.place(relx=0.5, rely=0.53, anchor="center")
        visible = {row["id"] for row in rows}
        self.checked[kind].intersection_update(visible)
        obsolete = [row_id for row_id in tree.get_children() if row_id not in visible]
        if obsolete:
            tree.delete(*obsolete)
        for index, row in enumerate(rows):
            first, last = (
                job_time(row, field).strftime("%H:%M:%S") for field in ("window_start", "window_end")
            )
            chosen = job_time(row, "chosen_at").strftime("%H:%M:%S")
            cost = row["paid_cost"] if row["paid_cost"] is not None else row["quoted_cost"]
            cost_text = str(cost) if cost is not None else f"上限 {row['max_cost']}"
            label = ("补" if kind == "makeup" else "") + SLOT_NAME[row["slot"]]
            state = "处理中" if row["order_id"] and row["state"] == "pending" else STATUS[row["state"]]
            if row["state"] == "scheduled" and row.get("precheck_at"):
                state = "待检查站点"
            mark = "☑" if row["id"] in self.checked[kind] else "☐"
            if row.get("manual_at"):
                label = "即时" + SLOT_NAME[row["slot"]]
            elif kind == "normal":
                label = ("☀  " if row["slot"] == "morning" else "☾  ") + label
            window = "立即打卡" if row.get("manual_at") else f"{first}–{last}"
            values = (mark, row["day"], label, window, chosen, cost_text, "● " + state, result_text(row), "⋯")
            style = ("stripe",) if index % 2 else ()
            if row["id"] in self.checked[kind]:
                style = ("checked",)
            row_id = row["id"]
            if tree.exists(row_id):
                if (
                    tuple(map(str, tree.item(row_id, "values"))) != values
                    or tuple(tree.item(row_id, "tags")) != style
                ):
                    tree.item(row_id, values=values, tags=style)
                if tree.index(row_id) != index:
                    tree.move(row_id, "", index)
            else:
                tree.insert("", index, iid=row_id, values=values, tags=style)
        self.show_checks(kind)

    def refresh(self):
        """刷新计划和令牌配置状态。无输入，无返回值。"""
        self.update_credential_badge()
        self.invoke("list")

    def read_async(self, work, done, **inputs):
        """执行后台读取。work 为读取函数，done 为界面回调，inputs 为参数映射，返回一个 Future 对象。"""
        future = self.read_executor.submit(work, **inputs)
        self.root.after(75, self.receive_read, future, done)
        return future

    def receive_read(self, future, done):
        """在界面线程交付异步结果。future 为读取任务，done 为回调，无返回值。"""
        if not future.done():
            self.root.after(75, self.receive_read, future, done)
        elif not future.cancelled():
            done(future)

    def load_startup_wallet(self):
        """独立获取当前绑定和余额，无输入，无返回值。"""
        if not self.origin or not token_for(self.origin):
            return
        self.discard_startup_wallet()
        self.startup_wallet = self.read_async(load_account, self.finish_startup_wallet, origin=self.origin)

    def show_balance(self, value):
        """输入 value 为单个果果余额或 None。放弃较旧的启动查询并更新显示，无返回值。"""
        if value is not None:
            self.discard_startup_wallet()
            self.balance_text.set(f"{int(value):,} 果果")

    def discard_startup_wallet(self):
        """放弃旧账号或旧余额查询的结果。无输入，无返回值。"""
        if self.startup_wallet is not None:
            self.startup_wallet.cancel()
            self.startup_wallet = None

    def finish_startup_wallet(self, future):
        """应用启动余额结果。future 为返回果果账户字典的任务，无返回值。"""
        if future is not self.startup_wallet:
            return
        self.startup_wallet = None
        try:
            account, wallet = future.result()
            if account:
                self.local_stamp = -1
            if wallet:
                self.finish_fruit("wallet", wallet, notify=False)
            else:
                self.balance_text.set("余额暂不可用")
        except (CheckinError, KeyError, OSError, ValueError, TypeError):
            self.balance_text.set("余额查询失败")

    def update_credential_badge(self):
        """显示令牌是否已配置。无输入，无返回值。"""
        configured = bool(token_for(self.origin))
        self.credential_status.set("●  令牌已设置" if configured else "●  令牌待设置")
        self.credential_label.configure(fg=palette.GREEN if configured else palette.GOLD)

    def open_help(self):
        """在应用内打开随附的 UTF-8 使用说明。无输入，无返回值。"""
        from tkinter.scrolledtext import ScrolledText

        try:
            guide = GUIDE_PATH.read_text(encoding="utf-8")
        except OSError:
            self.dialog.showerror("使用说明", f"找不到 {GUIDE_PATH.name}。", parent=self.root)
            return
        window = self.tk.Toplevel(self.root)
        window.title(f"{APP_NAME} · 使用说明")
        window.transient(self.root)
        window.geometry(f"{px(720)}x{px(610)}")
        text = ScrolledText(
            window,
            wrap="word",
            font=("Microsoft YaHei UI", 11),
            relief="flat",
            background=palette.BG,
            foreground=palette.INK,
            padx=15,
            pady=12,
            spacing3=6,
        )
        text.pack(fill="both", expand=True, padx=12, pady=(12, 0))
        text.insert("1.0", guide)
        text.configure(state="disabled")
        self.ttk.Button(window, text="关闭", command=window.destroy).pack(anchor="e", padx=12, pady=10)

    def edit_token(self):
        """遮盖输入并保存当前用户的个人令牌。无输入，无返回值。"""
        from tkinter import simpledialog

        if not self.origin:
            self.dialog.showinfo("设置令牌", "请先在设置中指定站点。", parent=self.root)
            return
        token = simpledialog.askstring(
            "设置令牌",
            "签到、账户、农场、渔场和小馆分别使用 checkin、fruit、farm、fishing、bistro。\n"
            "消息中心使用 chat 读写，通知与装扮使用 notice、shop，排行榜需要 rank 读取权限。\n"
            "建议授予 profile 读取权限，用于核对通讯录身份和区分本人消息。",
            show="●",
            parent=self.root,
        )
        if token is None:
            return
        if not token.strip():
            self.dialog.showerror("设置令牌", "请输入个人令牌。", parent=self.root)
            return
        try:
            save_token(token, self.origin)
        except (OSError, CheckinError):
            self.dialog.showerror("设置令牌", "无法写入当前 Windows 用户的令牌设置。", parent=self.root)
            return
        self.reset_account()
        self.notice.set("令牌已保存。")

    def edit_origin(self):
        """设置本机使用的 Hola HTTP 或 HTTPS 基址。无输入，无返回值。"""
        from tkinter import simpledialog

        entered = simpledialog.askstring(
            "设置站点",
            "输入 Hola 的 HTTP 或 HTTPS 服务基址。",
            initialvalue=self.origin,
            parent=self.root,
        )
        if entered is None:
            return
        try:
            address, _ = parse_origin(entered)
            save_origin(address)
        except (CheckinError, OSError) as exc:
            self.dialog.showerror("设置站点", str(exc), parent=self.root)
            return
        self.origin = address
        self.reset_account()
        self.notice.set("站点地址已保存。")

    def reset_account(self):
        """清空旧站点的可见缓存，再异步加载当前凭据。无输入，无返回值。"""
        for window in self.guides.values():
            if window.winfo_exists():
                window.destroy()
        self.guides.clear()
        if self.site_history and self.site_history.winfo_exists():
            self.site_history.destroy()
        self.site_history = None
        self.clear_fruit_view()
        self.farm.clear()
        self.fishing.clear()
        self.bistro.clear()
        self.messaging.clear()
        self.rankings.clear()
        self.current_makeup = None
        self.draw_rows([], None)
        self.refresh()
        self.load_startup_wallet()
        self.messaging.set_visible(self.active_kind() == "messaging")
        if self.active_kind() == "bistro":
            self.bistro.open()
        if self.active_kind() == "fruit":
            self.load_profile()
        elif self.active_kind() == "fishing":
            self.fishing.open()
        elif self.active_kind() == "rank":
            self.rankings.open()

    def remember_cost(self, *_trace):
        """把用户最近输入的整数果果上限保存到本机。trace 为 Tk 变量事件。无返回值。"""
        if self.setting_cost:
            return
        try:
            cost = int(self.cost.get())
            self.defer_preference("cost", partial(save_cost_limit, cost))
        except ValueError:
            return
        except OSError:
            self.notice.set("当前 Windows 用户的扣费上限暂时无法保存。")
            return
        self.remembered_cost = cost

    def set_form_cost(self, cost):
        """显示计划中的整数果果上限 cost，保留用户最近输入的默认值。无返回值。"""
        self.setting_cost = True
        try:
            self.cost.set(str(cost))
        finally:
            self.setting_cost = False

    def save(self):
        """保存定时签到草稿或编辑结果。无输入，无返回值。"""
        if self.edit_id and self.edit_id not in self.jobs:
            self.new_plan()
            return
        try:
            slots = [self.jobs[self.edit_id]["slot"]] if self.edit_id else [
                s for s, enabled in self.normal_slots.items() if enabled.get()
            ]
            inputs = self.fields(self.normal_fields, slots)
            inputs["max_cost"] = int(self.cost.get())
            if self.edit_id:
                inputs["edit_id"] = self.edit_id
        except (CheckinError, ValueError) as exc:
            self.dialog.showerror("定时签到", str(exc), parent=self.root)
            return
        self.invoke("edit" if self.edit_id else "plan", **inputs)

    def edit(self):
        """载入选中正常签到计划进行编辑。无输入，无返回值。"""
        row = self.selected()
        if not row or row["kind"] != "normal" or row["state"] not in {"draft", "scheduled"}:
            self.notice.set("请选择一条正常签到草稿或已排程的计划。")
            return
        if not self.edit_id:
            self.draft_selection = {s: var.get() for s, var in self.normal_slots.items()}
        self.edit_id = row["id"]
        self.tabs.select(0)
        first, last = (job_time(row, field).strftime("%H:%M:%S") for field in ("window_start", "window_end"))
        self.set_dates(self.normal_fields, [date.fromisoformat(row["day"])])
        self.set_window_fields(self.normal_fields[row["slot"]], (first, last))
        for period, var in self.normal_slots.items():
            var.set(period == row["slot"])
        self.set_form_cost(row["max_cost"])
        self.save_button.configure(text=f"保存{SLOT_NAME[row['slot']]}修改")
        self.notice.set("修改排程后，请再次启用该计划。")

    def clear_edit(self):
        """退出当前计划的编辑状态。无输入，无返回值。"""
        if self.edit_id:
            for slot, var in self.normal_slots.items():
                var.set(self.draft_selection[slot])
        self.edit_id = None
        self.save_button.configure(text="保存草稿")
        self.update_slots()

    def new_plan(self):
        """开始新草稿并沿用上次输入的时段。无输入，无返回值。"""
        self.clear_edit()
        self.set_dates(self.normal_fields, [])
        for slot, bounds in DEFAULT_WINDOWS.items():
            self.set_window_fields(
                self.normal_fields[slot], self.remembered_windows.get(("normal", slot), bounds)
            )
        self.set_form_cost(self.remembered_cost)
        self.notice.set("选择日期，设置早晚签到时段。")

    def preview(self):
        """抽取历史签到时间并向站点试算。无输入，无返回值。"""
        try:
            slots = [slot for slot, enabled in self.makeup_slots.items() if enabled.get()]
            inputs = self.fields(self.makeup_fields, slots)
        except CheckinError as exc:
            self.dialog.showerror("历史补签", str(exc), parent=self.root)
            return
        self.preview_count = len(set(inputs["days"])) * len(slots)
        self.invoke("makeup-preview", origin=self.origin, **inputs)

    def enable(self):
        """启用用户确认的当日可用草稿。无输入，无返回值。"""
        checked = self.checked_rows()
        row = self.selected()
        if checked:
            drafts = [item for item in checked if item["state"] == "draft"]
        elif row:
            drafts = [
                item for item in self.jobs.values() if item["day"] == row["day"] and item["state"] == "draft"
            ]
        else:
            self.notice.set("请勾选计划，或选中需要启用的日期。")
            return
        if not drafts:
            self.notice.set("所选记录中没有可启用的草稿。")
            return
        costs = "\n".join(
            f"{item['day']} {SLOT_NAME[item['slot']]}上限 {item['max_cost']} 果果" for item in drafts[:6]
        )
        if len(drafts) > 6:
            costs += f"\n其余 {len(drafts)-6} 条以上限列为准。"
        prompt = f"启用所选 {len(drafts)} 个时段？\n{costs}"
        if self.dialog.askyesno("启用定时签到", prompt, parent=self.root):
            expected = [(item["id"], item["revision"]) for item in drafts]
            inputs = {"origin": self.origin, "expected": expected}
            if checked:
                self.invoke("enable-selected", plan_ids=[item["id"] for item in drafts], **inputs)
            else:
                self.invoke("enable-day", day=row["day"], **inputs)

    def confirm(self):
        """核算勾选的补签和打包费。无输入，无返回值。"""
        rows = self.checked_rows() or self.selected_rows()
        ready = [row["id"] for row in rows if row["state"] in {"quoted", "approved"}]
        if not ready:
            self.notice.set("请先预览补签，然后勾选待确认的条目。")
            return
        self.invoke("makeup-quote", plan_ids=ready)

    def redraw(self):
        """为列表选中且未提交的一条计划重抽时刻。无输入，无返回值。"""
        row = self.selected()
        if not row or not can_redraw(row):
            self.notice.set("请选择一条尚未提交且仍可重抽的计划。")
            return
        self.invoke("redraw", plan_id=row["id"], expected=row["revision"])

    def retry_makeup(self):
        """为选中的失败补签预览新报价，保留原时刻。无输入，无返回值。"""
        rows = [row for row in (self.checked_rows() or self.selected_rows()) if can_retry_makeup(row)]
        if not rows:
            self.notice.set("请勾选已明确失败的补签。结果待核对的请求可用「核对原请求」。")
            return
        self.invoke("retry-makeup", plan_ids=[row["id"] for row in rows])

    def cancel(self):
        """确认并取消选中的未提交计划。无输入，无返回值。"""
        rows = [row for row in (self.checked_rows() or self.selected_rows()) if can_cancel_plan(row)]
        if not rows:
            self.notice.set("请勾选尚未提交的计划。")
            return
        if self.dialog.askyesno("取消计划", f"取消所选的 {len(rows)} 条未提交计划？", parent=self.root):
            self.invoke("cancel-selected", plan_ids=[row["id"] for row in rows])

    def retry(self, resend=False):
        """确认并核对选中的待确认原请求。无输入，无返回值。"""
        pending = [row for row in (self.checked_rows() or self.selected_rows()) if row["state"] == "pending"]
        if not pending or (
            len(pending) > 1 and (not pending[0]["order_id"] or len({row["order_id"] for row in pending}) > 1)
        ):
            self.notice.set("「核对原请求」用于已发出、结果仍待确认的签到。请选中对应记录。")
            return
        row = pending[0]
        if not resend:
            if row["order_id"]:
                self.invoke("poll-makeup", order_ids=[row["order_id"]])
                return
            try:
                self.messaging.check_receipt(row)
            except (CheckinError, ValueError) as exc:
                self.notice.set(str(exc))
                if self.dialog.askyesno("只读核对", f"{exc}\n\n要先查看站点签到历史吗？", parent=self.root):
                    self.open_site_history()
            return
        if self.messaging.receipt:
            self.notice.set("请等待只读回执查询结束，再决定是否重送。")
            return
        if row["kind"] == "normal" and beijing_now() >= job_time(row, "window_end") + timedelta(seconds=1):
            self.notice.set("签到窗口已结束，请使用「核对原请求（只读）」或「站点历史」。")
            return
        prompt = "使用原操作编号和原金额重送请求？如果原请求尚未送达，服务端可能在这次处理。"
        if row["order_id"]:
            prompt = "查询原补签单？如果站点查不到，应用会用原编号和金额重送原单。"
        if self.dialog.askyesno("重送原请求", prompt, parent=self.root):
            self.invoke("retry", plan_id=row["id"])


def launch_desktop():
    """启动桌面界面和消息循环。无输入，关闭后无返回值。"""

    window = tk.Tk()
    if os.name == "nt" and ICON_PATH.is_file():
        try:
            # 为主窗口显式指定任务栏图标，并为后续对话框设定默认值。
            icon_file = str(ICON_PATH)
            window.iconbitmap(default=icon_file)
            window.iconbitmap(icon_file)
        except tk.TclError:
            pass
    Desktop(window)
    window.mainloop()
