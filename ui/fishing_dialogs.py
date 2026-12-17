"""每日钓鱼计划、单条时段编辑和自动出售保护。关闭弹窗不会启动托管。"""

from copy import deepcopy
from datetime import timedelta
import tkinter as tk
from tkinter import ttk

from core.angling import recommend
from core.fishing_plans import (
    DAY, active_plans, current_plan, fits_hours, hours, next_transition, open_state,
    rarities, spot_options, time_span, windows,
)
from core.settings import CheckinError
from ui.dpi import font, px
from ui.fishing_log import countdown
from ui.theme import Action, label, row_hover, toggle_switch, palette


def plan_names(places, rule):
    match = places.get((rule["region"], rule["spot"]))
    if not match:
        return "钓点不可用", "—"
    area, spot, fish = match
    name = next((f["name"] for f in fish if f["code"] == rule.get("target")), "鱼种不可用")
    return f"{area['region']['name']} · {spot['name']}", name if rule.get("target") else "不限鱼种"


def plan_summary(home, options, now):
    """一行当前策略，一行下一次切换。正在运行与待启用共用同一套计划预览。"""
    if not active_plans(options):
        return "未启用定时计划，托管全程使用主面板设置。", ""
    places = spot_options(home)
    rule = current_plan(options, now)
    delay, upcoming = next_transition(options, now)
    if rule:
        _, target = plan_names(places, rule)
        match = places.get((rule["region"], rule["spot"]))
        if (match and match[2] and home["rules"]["enabled"] and open_state(match[0], now)[0]
                and int(match[0]["region"]["requiredLevel"]) <= int(home["level"])):
            text = f"{match[1]['name']}  ·  {target}"
        else:
            mode = "等待开放" if options["unavailable"] == "pause" else "使用默认设置"
            text = f"钓点暂不可用  ·  {mode}"
    else:
        text = "等待计划" if options["outside"] == "pause" else "默认托管"
    if delay is None:
        return text, ""
    first = text + "  ·  剩余 " + countdown(delay)
    when = now + timedelta(seconds=delay)
    if upcoming is None:
        gap, upcoming = next_transition(options, when)
        if gap:
            when += timedelta(seconds=gap)
    if upcoming:
        place, target = plan_names(places, upcoming)
        day = "明天 " if when.date() != now.date() else ""
        return first, f"下一计划    {day}{when:%H:%M}    {place}  ·  {target}"
    return first, ""


class Dialog:
    def __init__(self, parent, title, subtitle):
        self.parent = parent
        win = self.window = tk.Toplevel(parent, bg=palette.PAPER)
        win.title(title)
        win.transient(parent)
        win.resizable(False, False)
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.body = tk.Frame(win, bg=palette.PAPER, padx=px(21), pady=px(18))
        self.body.pack(fill="both", expand=True)
        label(self.body, title, 19, palette.INK, True).pack(anchor="w")
        label(self.body, subtitle, 13, palette.SUB).pack(anchor="w", pady=(px(3), px(12)))

    def actions(self, text=None):
        row = tk.Frame(self.body, bg=palette.PAPER)
        row.pack(fill="x", pady=(px(15), 0))
        if text:
            Action(row, text, self.accept, True).pack(side="right", padx=(px(8), 0))
        Action(row, "取消" if text else "关闭", self.close).pack(side="right")
        self.window.update_idletasks()
        w, h = self.window.winfo_reqwidth(), self.window.winfo_reqheight()
        x = self.parent.winfo_rootx() + (self.parent.winfo_width() - w) // 2
        y = self.parent.winfo_rooty() + (self.parent.winfo_height() - h) // 2
        self.window.geometry(f"+{x}+{y}")
        self.window.grab_set()
        return row

    def close(self):
        self.window.destroy()
        if isinstance(self.parent, tk.Toplevel) and self.parent.winfo_exists():
            self.parent.grab_set()


class ProtectionDialog(Dialog):
    def __init__(self, panel):
        self.panel = panel
        super().__init__(panel.root, "稀有度保护", "勾选的鱼不会自动出售。手动出售时仍可选择它们。")
        names = rarities(panel.data["snapshot"])
        readonly = panel.data["active"]
        grid = tk.Frame(self.body, bg=palette.PAPER)
        grid.pack(fill="x")
        self.checks = {}
        for i, name in enumerate(names):
            var = self.checks[name] = tk.BooleanVar(grid, name in panel.options["protected"])
            button = toggle_switch(grid, var, name)
            button.grid(row=i // 2, column=i % 2, sticky="w", pady=px(8), padx=(0, px(22)))
            grid.columnconfigure(i % 2, weight=1)
            if readonly:
                button.configure(state="disabled")
        label(self.body, "暂停托管后可修改保护范围。" if readonly else "稀有度缺失或与图鉴不符时，自动保留。",
              13, palette.GREEN, bg=palette.BG, padx=px(9), pady=px(8)).pack(fill="x", pady=(px(9), 0))
        self.actions(None if readonly else "保存设置")

    def accept(self):
        selected = [name for name, var in self.checks.items() if var.get()]
        if self.panel.store_options(self.window, protected=selected):
            self.close()


class PlanDialog(Dialog):
    def __init__(self, panel):
        self.panel, self.home = panel, panel.data["snapshot"]
        self.readonly = panel.data["active"]
        self.options = deepcopy(panel.options)
        self.rules = self.options["plans"]
        self.places = spot_options(self.home)
        super().__init__(panel.root, "定时钓鱼计划", "每天按北京时间重复。时段重叠时优先执行靠前的计划，计划内自动配饵。")
        bar = tk.Frame(self.body, bg=palette.SOFT, padx=px(10), pady=px(6))
        bar.pack(fill="x", pady=(0, px(10)))
        self.live = label(bar, size=13, color=palette.GREEN, bold=True, bg=bar["bg"], width=1)
        self.live.pack(fill="x")
        self.upcoming = label(bar, size=13, color=palette.SUB, bg=bar["bg"], width=1)
        self.upcoming.pack(fill="x")
        table = tk.Frame(self.body, bg=palette.PAPER)
        table.pack(fill="both", expand=True)
        keys = ["index", "time", "spot", "target", "enabled"]
        self.tree = ttk.Treeview(table, columns=keys, show="headings", height=4, selectmode="browse")
        for key, name, width in zip(keys, ("顺序", "执行时段", "水域 / 钓点", "目标鱼", "状态"),
                                    (55, 156, 190, 116, 74)):
            self.tree.column(key, width=px(width), anchor="center")
            self.tree.heading(key, text=name, anchor="center")
        self.tree.tag_configure("disabled", foreground=palette.SUB)
        self.tree.tag_configure("on", foreground=palette.GREEN)
        self.tree.tag_configure("alt", background=palette.STRIPE)
        row_hover(self.tree)
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.empty = label(self.tree, "还没有计划，点击「新增」选择钓点和时段", 14, palette.SUB)
        self.tree.bind("<<TreeviewSelect>>", self.update_controls)
        self.tree.bind("<Double-1>", lambda _: self.edit(self.index()))
        controls = tk.Frame(self.body, bg=palette.PAPER)
        controls.pack(fill="x", pady=px(10))
        self.buttons = {}
        if not self.readonly:
            for title, command in (("新增", self.edit), ("编辑", lambda: self.edit(self.index())),
                                   ("停用", self.toggle), ("上移", lambda: self.move(-1)),
                                   ("下移", lambda: self.move(1)), ("删除", self.remove)):
                button = Action(controls, title, command, title == "新增")
                button.pack(side="left", padx=(0, px(7)))
                self.buttons[title] = button
        else:
            label(controls, "暂停托管后可以编辑计划和默认行为。", 13, palette.GREEN).pack(anchor="w")
        fallback = tk.Frame(self.body, bg=palette.PAPER)
        fallback.pack(fill="x")
        fallback.columnconfigure((0, 1), weight=1, uniform="behavior")
        self.modes = {}
        for i, (key, name, waiting) in enumerate((("outside", "非计划时段", "等待下一条计划"),
                                                  ("unavailable", "计划钓点暂不可用", "等待钓点开放"))):
            gap = (0, px(6)) if i == 0 else (px(6), 0)
            label(fallback, name, 13, palette.SUB, True).grid(row=0, column=i, sticky="w", padx=gap, pady=(0, px(4)))
            combo = self.modes[key] = ttk.Combobox(fallback, width=1, font=font(fallback),
                                                    values=("按主面板设置钓鱼", waiting), state="readonly")
            combo.grid(row=1, column=i, sticky="ew", padx=gap)
            combo.current(1 if self.options[key] == "pause" else 0)
            if self.readonly:
                combo.state(["disabled"])
            combo.bind("<<ComboboxSelected>>", self.update_modes)
        self.render()
        self.update_live()
        self.actions(None if self.readonly else "保存计划")

    def update_live(self):
        first, second = plan_summary(self.panel.data["snapshot"], self.options, self.panel.server_now())
        rule = current_plan(self.options, self.panel.server_now())
        period = time_span(rule["start"], rule["end"]) + "    " if rule else ""
        self.live.configure(text=("托管中    " if self.readonly else "计划预览    ") + period + first)
        self.upcoming.configure(text=second or "定时计划与默认托管共用每日竿数和饵费上限。")
        self.timer = self.window.after(1000, self.update_live)

    def close(self):
        self.window.after_cancel(self.timer)
        super().close()

    def update_modes(self, event=None):
        for key, combo in self.modes.items():
            self.options[key] = "pause" if combo.current() == 1 else "default"

    def index(self):
        selection = self.tree.selection()
        return int(selection[0]) if selection else None

    def render(self, index=0):
        self.tree.delete(*self.tree.get_children())
        for i, rule in enumerate(self.rules):
            place, target = plan_names(self.places, rule)
            values = (i + 1, time_span(rule["start"], rule["end"]), place, target,
                      "启用" if rule["enabled"] else "停用")
            tags = ["on" if rule["enabled"] else "disabled"]
            if i % 2:
                tags.append("alt")
            self.tree.insert("", "end", iid=str(i), values=values, tags=tags)
        if self.rules:
            self.empty.place_forget()
            key = str(min(index, len(self.rules) - 1))
            self.tree.selection_set(key)
            self.tree.see(key)
        else:
            self.empty.place(relx=.5, rely=.56, anchor="center")
        self.update_controls()

    def update_controls(self, event=None):
        if self.readonly:
            return
        i = self.index()
        for key in ("编辑", "停用", "上移", "下移", "删除"):
            enabled = i is not None and not (key == "上移" and i == 0 or key == "下移" and i == len(self.rules) - 1)
            self.buttons[key].state(["!disabled" if enabled else "disabled"])
        self.buttons["停用"].configure(text="启用" if i is not None and not self.rules[i]["enabled"] else "停用")
        self.buttons["新增"].state(["!disabled" if any(p[2] for p in self.places.values()) else "disabled"])

    def edit(self, index=None, selected=None):
        if self.readonly or not any(p[2] for p in self.places.values()):
            return
        return RuleEditor(self, index, selected)

    def toggle(self):
        i = self.index()
        self.rules[i]["enabled"] = not self.rules[i]["enabled"]
        self.render(i)

    def move(self, step):
        i = self.index()
        self.rules.insert(i + step, self.rules.pop(i))
        self.render(i + step)

    def remove(self):
        i = self.index()
        self.rules.pop(i)
        self.render(i)

    def accept(self):
        self.update_modes()
        if self.panel.store_options(self.window, **self.options):
            self.close()


class RuleEditor(Dialog):
    def __init__(self, dialog, index, selected):
        self.dialog, self.index = dialog, index
        rule = dialog.rules[index] if index is not None else {}
        super().__init__(dialog.window, "编辑计划" if rule else "新增计划", "结束时刻早于开始时刻时，计划跨午夜执行。")
        self.places = [p for p in dialog.places.values() if p[2]]
        self.spot = self.field("水域 / 钓点")
        self.spot.configure(values=[f"{a['region']['name']}   /   {s['name']}    ·    Lv. {a['region']['requiredLevel']}"
                                    for a, s, _ in self.places])
        self.opening = label(self.body, size=13, color=palette.GREEN, wraplength=px(385), justify="left")
        self.opening.pack(anchor="w", pady=(px(4), px(9)))
        self.target = self.field("目标鱼种")
        self.bait = label(self.body, size=13, color=palette.SUB, width=1)
        self.bait.pack(fill="x", pady=(px(4), px(10)))
        times = tk.Frame(self.body, bg=palette.BG, padx=px(12), pady=px(10))
        times.pack(fill="x")
        times.columnconfigure((0, 1), weight=1, uniform="times")
        self.clocks = []
        for col, caption in enumerate(("开始时间", "结束时间")):
            label(times, caption, 13, palette.SUB, True, bg=palette.BG).grid(row=0, column=col, sticky="w", pady=(0, px(5)))
            frame = tk.Frame(times, bg=palette.BG)
            frame.grid(row=1, column=col, sticky="w")
            pair = []
            for maximum in (23, 59):
                if pair:
                    label(frame, "  :  ", 14, palette.INK, True, bg=palette.BG).pack(side="left")
                spin = ttk.Spinbox(frame, from_=0, to=maximum, wrap=True, width=3, justify="center",
                                   font=font(frame, 15, True), format="%02.0f")
                spin.pack(side="left")
                pair.append(spin)
            self.clocks.append(pair)
        self.enabled = tk.BooleanVar(self.body, rule.get("enabled", True))
        toggle_switch(self.body, self.enabled, "启用这条计划").pack(anchor="w", pady=(px(12), 0))
        key = (rule.get("region"), rule.get("spot"))
        if selected:
            key = (selected[0]["region"]["code"], selected[1]["code"])
        self.spot.current(next((i for i, (a, s, _) in enumerate(self.places)
                                if (a["region"]["code"], s["code"]) == key), 0))
        self.spot.bind("<<ComboboxSelected>>", self.change_place)
        self.target.bind("<<ComboboxSelected>>", self.change_target)
        self.change_place(rule=rule)
        self.actions("确定")

    def field(self, caption):
        label(self.body, caption, 13, palette.SUB, True).pack(anchor="w", pady=(0, px(4)))
        combo = ttk.Combobox(self.body, width=41, font=font(self.body), state="readonly")
        combo.pack(fill="x")
        return combo

    def change_place(self, event=None, rule=None):
        area, _, species = self.places[self.spot.current()]
        region = area["region"]
        self.opening.configure(text="开放时间    " + hours(region))
        self.target.configure(values=["不限鱼种"] + [
            f"{fish['name']}    ·    {fish.get('rarity') or '未知'}" for fish in species])
        self.target.current(next((i for i, f in enumerate(species, 1) if f["code"] == (rule or {}).get("target")), 0))
        start, end = next(windows(region), (480, 600))
        if (end - start) % DAY == 0:
            start, end = 480, 600
        if rule:
            start, end = rule["start"], rule["end"]
        for (h, m), minute in zip(self.clocks, (start, end)):
            h.set(f"{minute // 60 % 24:02d}")
            m.set(f"{minute % 60:02d}")
        self.change_target()

    def change_target(self, event=None):
        _, spot, species = self.places[self.spot.current()]
        index = self.target.current()
        if not index:
            self.bait.configure(text="不限鱼种时优先选择本竿花费最低的鱼饵。", fg=palette.SUB)
            return
        try:
            choice = recommend(self.dialog.home, species[index - 1]["code"], spot["code"])
            self.bait.configure(text=f"自动配饵    {choice['bait']['name']}    ·    当前 {choice['cost']} 果果 / 竿", fg=palette.SUB)
        except CheckinError as exc:
            self.bait.configure(text=str(exc), fg=palette.GOLD)

    def accept(self):
        ui = self.dialog.panel.app.dialog
        try:
            values = [(int(h.get()), int(m.get())) for h, m in self.clocks]
            if values[0] == values[1] or any(not (0 <= h < 24 and 0 <= m < 60) for h, m in values):
                raise ValueError
        except ValueError:
            ui.showerror("执行时段", "请填写不同的起止时刻，小时为 00–23，分钟为 00–59。", parent=self.window)
            return
        start, end = [h * 60 + m for h, m in values]
        area, spot, species = self.places[self.spot.current()]
        region = area["region"]
        if not fits_hours(region, start, end, self.dialog.panel.server_now()):
            if not ui.askyesno("确认开放时段", f"该水域开放时间为 {hours(region)}。\n部分计划时段可能休渔，"
                               "届时将按钓点不可用时的设置处理。继续添加吗？", parent=self.window):
                return
        index = self.target.current()
        rule = dict(region=region["code"], spot=spot["code"], target=species[index - 1]["code"] if index else None,
                    start=start, end=end, enabled=self.enabled.get())
        if self.index is None:
            self.index = len(self.dialog.rules)
            self.dialog.rules.append(rule)
        else:
            self.dialog.rules[self.index] = rule
        self.dialog.render(self.index)
        self.close()
