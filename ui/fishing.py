"""果果渔场。选定目标鱼后联动水域、钓点和鱼饵，后台托管与免费练习共用同一套规则。"""

from datetime import datetime, timedelta
from time import monotonic
import tkinter as tk
from tkinter import ttk

from core.angling import bait_options, recommend, targets, timestamp
from core.fishing import current_account, fishing_status, rod_offer, save_options, strategy, today, totals_for
from core.fishing_plans import active_plans, default_protected, hours, rarities, validate_options
from core.operations import operate
from core.settings import BEIJING, CheckinError, token_for
from ui.dpi import font, px
from ui.fishing_art import Lake
from ui.fishing_dialogs import PlanDialog, ProtectionDialog, plan_summary
from ui.fishing_log import FishingLog
from ui.notices import fit, show_details
from ui.rod import RodDialog
from ui.theme import Action, label, panel, toggle_switch, palette


class FishingPanel(FishingLog):
    def __init__(self, app, parent):
        self.app, self.root, self.parent = app, app.root, parent
        self.lake = Lake(parent)
        self.lake.pack(fill="x", pady=(0, 12))
        self.rod_dialog = None
        self.upgrade = Action(self.lake, "升级鱼竿", self.show_upgrade, primary=True, width=106)
        self.upgrade.configure(height=30, corner_radius=12, fg_color="#ffe4a7", text_color="#483616",
                               text_color_disabled="#846833", hover_color="#fff1cc", bg_color=self.lake.base)
        self.lake.bind("<Configure>", lambda _: self.position_upgrade(), add="+")
        parent.bind("<Configure>", self.resize)
        body = tk.Frame(parent, bg=palette.BG)
        body.pack(fill="both", expand=True)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=39, uniform="columns")
        body.grid_columnconfigure(1, weight=61, uniform="columns")
        setup = panel(body, 16)
        setup.shell.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        log = panel(body, 16)
        log.shell.grid(row=0, column=1, sticky="nsew")
        self.make_settings(setup)
        self.make_log(log)
        self.clear()

    def resize(self, event):
        height = min(px(208), max(px(99), event.height - px(420)))
        if self.lake.winfo_reqheight() != height:
            self.lake.configure(height=height)

    def make_settings(self, box):
        box.grid_columnconfigure((0, 1), weight=1, uniform="inputs")
        for row in (1, 3, 4, 6, 7, 9):
            box.grid_rowconfigure(row, weight=1)
        title = tk.Frame(box, bg=palette.PAPER)
        title.grid(row=0, column=0, columnspan=2, sticky="ew")
        label(title, "钓鱼托管", 19, palette.INK, True).pack(side="left")
        self.badge = tk.Button(title, bg=palette.PAPER, bd=0, cursor="hand2", font=font(title, 13, True),
                               activebackground=palette.MINT, command=self.details)
        self.badge.pack(side="left", padx=(px(7), 0))
        self.plans_button = self.app.button(title, "定时计划", self.show_plans)
        self.plans_button.configure(fg_color=palette.MINT, text_color=palette.GREEN, border_width=0)
        self.plans_button.pack(side="right")
        self.target = ttk.Combobox(box, width=1, font=font(box), state="readonly")
        self.spot = ttk.Combobox(box, width=1, font=font(box), state="readonly")
        self.target.bind("<<ComboboxSelected>>", self.change_target)
        self.spot.bind("<<ComboboxSelected>>", self.change_spot)
        self.limit = tk.StringVar(box, "10")
        self.budget = tk.StringVar(box, "0")
        self.sell = tk.BooleanVar(box, False)
        fields = (
            ("默认目标鱼", self.target), ("默认钓点", self.spot),
            ("每日竿数上限", ttk.Spinbox(box, from_=1, to=1440, width=1, textvariable=self.limit, font=font(box))),
            ("每日饵费上限 / 果果", ttk.Spinbox(box, from_=0, to=999999999, width=1,
                                               textvariable=self.budget, font=font(box))),
        )
        self.fields = [item for title, item in fields]
        for i, (title, item) in enumerate(fields):
            row, col = (1 if i < 2 else 4), i % 2
            gap = (0, 6) if not col else (6, 0)
            label(box, title, 13, palette.SUB, True).grid(row=row, column=col, sticky="sw", padx=gap, pady=(3, 4))
            item.grid(row=row+1, column=col, sticky="ew", padx=gap)
        mint = palette.SOFT
        card = tk.Frame(box, bg=mint, padx=px(10), pady=px(6))
        card.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(9, 3))
        card.columnconfigure(1, weight=1)
        label(card, "鱼饵", 14, palette.GREEN, True, bg=mint).grid(row=0, column=0, padx=(0, 10))
        self.bait = ttk.Combobox(card, width=1, font=font(card), state="readonly")
        self.bait.grid(row=0, column=1, sticky="ew")
        self.bait.bind("<<ComboboxSelected>>", self.change_bait)
        self.fields.append(self.bait)
        self.match = label(card, size=13, color=palette.SUB, bg=mint, width=1)
        self.match.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        sales = tk.Frame(box, bg=palette.PAPER)
        sales.grid(row=6, column=0, columnspan=2, sticky="ew", pady=6)
        self.sell_button = toggle_switch(sales, self.sell, "自动出售本次渔获")
        self.sell_button.pack(side="left")
        self.protection = tk.Button(sales, bg=palette.PAPER, fg=palette.GREEN, activebackground=palette.MINT, font=font(box, 13, True),
                                    bd=0, padx=0, cursor="hand2", command=lambda: ProtectionDialog(self))
        self.protection.pack(side="right")
        self.live_plan = tk.Button(box, font=font(box, 13, True), anchor="w", width=1, bd=0, padx=2, pady=0,
                                   cursor="hand2", bg=palette.PAPER, activebackground=palette.MINT, fg=palette.GREEN, command=self.show_plans)
        self.live_plan.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        self.tip = tk.Button(box, font=font(box, 13), anchor="w", width=1, bd=0, padx=2, pady=0,
                             cursor="hand2", bg=palette.PAPER, activebackground=palette.PAPER, fg=palette.SUB, command=self.details)
        self.tip.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.primary = self.app.button(box, "开始托管", self.action, True)
        self.primary.grid(row=9, column=0, sticky="sew", padx=(0, 6))
        self.practice = self.app.button(box, "免费练习一竿", self.try_once)
        self.practice.grid(row=9, column=1, sticky="sew", padx=(6, 0))

    def clear(self):
        if self.rod_dialog:
            self.rod_dialog.close()
        self.data = self.choice = self.future = None
        self.offline_account = None
        self.section, self.page, self.pages = "inventory", 1, 1
        self.options = dict(plans=[], protected=[], outside="default", unavailable="default")
        self.checked_fish.clear()
        self.search.set("")
        for combo in (self.inventory_filter, self.rarity_filter, self.place_filter):
            combo.set("")
        self.found_filter.current(0)
        self.last_refresh = 0
        self.lake.home = None
        self.lake.meter = None
        self.lake.draw()
        self.fish, self.spots = [], []
        self.bait_code, self.bait_codes = None, []
        for item in (self.target, self.spot, self.bait):
            item.configure(values=())
            item.set("")
        self.sell.set(False)
        self.limit.set("10")
        self.budget.set("0")
        self.bait.set("自动匹配")
        self.match.configure(text="选择目标鱼后可自动匹配或手动选饵", fg=palette.SUB)
        self.tip.configure(text="每天按北京时间结算托管用量")
        self.draw_log()
        self.update_buttons()

    def server_now(self):
        return today(self.data["snapshot"]) + timedelta(seconds=monotonic() - self.snapshot_at)

    def show_upgrade(self):
        if not self.data or self.app.busy or self.future or self.rod_dialog:
            return
        try:
            offer = rod_offer(self.data["snapshot"])
        except CheckinError as exc:
            self.app.notice.set(str(exc))
            return
        if offer:
            self.rod_dialog = RodDialog(self, offer)
            return self.rod_dialog

    def position_upgrade(self):
        if self.data:
            # 画布上的文字宽度已经是实际像素，避免再次按 DPI 缩放。
            tk.Place.place_configure(self.upgrade, x=px(44)+self.lake.info_width, rely=.45, anchor="w")

    def show_plans(self, selected=None, add=False):
        if self.data and not self.future and not self.app.busy:
            dialog = PlanDialog(self)
            if add:
                dialog.edit(selected=selected)
            return dialog

    def store_options(self, parent, **changes):
        options = {**self.options, **changes}
        try:
            save_options(self.data["account"], self.data["snapshot"], options)
        except (CheckinError, OSError) as exc:
            self.app.dialog.showerror("保存托管设置", str(exc), parent=parent)
            return False
        self.options = options
        self.update_buttons()
        self.app.notice.set("策略已保存，点击「开始托管」后执行。")
        return True

    def show_live_plan(self):
        if not self.data or not active_plans(self.options):
            self.live_plan.grid_remove()
            return
        summary, _ = plan_summary(self.data["snapshot"], self.options, self.server_now())
        if not self.data["active"]:
            summary = "预览  ·  " + summary
        self.live_plan.configure(text=fit(summary, font(self.root, 13, True),
                                          max(px(280), self.tip.winfo_width() - px(7))))
        self.live_plan.grid()

    def open(self):
        self.update_buttons()
        if token_for(self.app.origin) and (not self.data or monotonic() - self.last_refresh > 20):
            self.refresh()

    def refresh(self, section=None, page=None):
        """只读请求不占用桌面的写任务队列，切换账号时丢弃旧回调。"""
        if self.future or not token_for(self.app.origin):
            return
        self.last_refresh = monotonic()
        self.future = self.app.read_async(operate, self.receive, command="fishing-view",
                                          section=section or self.section, page=page or self.page)
        self.update_buttons()

    def receive(self, future):
        if future is not self.future:
            return
        self.future = None
        try:
            self.render("fishing-view", future.result())
        except (CheckinError, OSError, KeyError, ValueError, TypeError) as exc:
            self.failed("fishing-view", str(exc))

    def sync_status(self):
        """尚未正式抛竿时本地没有今日用量，保留视图中根据站点日期计算的零值。"""
        if self.data:
            status = fishing_status(self.data["account"])
            status["totals"] = totals_for(status, self.data["snapshot"])
            self.data.update(status)
        else:
            account = current_account()
            self.offline_account = account if account and fishing_status(account)["active"] else None

    def failed(self, command, message):
        self.lake.set_meter(None)
        if self.app.active_kind() == "fishing":
            self.app.notice.set(message)
        self.tip.configure(text="读取失败，请刷新重试" if command == "fishing-view" else "操作未完成，请查看通知")
        self.sync_status()
        if command == "fishing-sell":
            self.checked_fish.clear()
            self.draw_log()
        if command in ("fishing-lock", "fishing-sell", "fishing-upgrade", "fishing-reconcile"):
            self.refresh()
        self.update_buttons()

    def render(self, command, data):
        if command != "fishing-view":
            self.lake.set_meter(None)
            self.app.notice.set(data.get("status", ""))
            self.sync_status()
            if (command == "fishing-lock" and self.section == "inventory" and self.data
                    and self.data["account"] == data["account"]):
                self.apply_lock(data["catch_id"], data["locked"])
            else:
                self.checked_fish.clear()
            self.update_buttons()
            self.refresh(page=self.page if command in ("fishing-lock", "fishing-sell") else 1)
            return
        if self.data and data["account"] != self.data["account"]:
            self.clear()
        init = self.data is None or self.data["active"] != data["active"]
        before, location = self.target.current(), self.spot.current()
        self.data = data
        self.offline_account = None
        home = data["snapshot"]
        self.snapshot_at = monotonic()
        page = int(data["page"].get("page", 1))
        if self.section != data["section"] or self.page != page or init:
            self.checked_fish.clear()
            self.log_rows.clear()
            self.tree.yview_moveto(0)
        if data["active"]:
            self.checked_fish.clear()
        self.section = data["section"]
        self.page = page
        self.lake.home = home
        self.lake.meter = data.get("meter")
        self.lake.draw()
        self.app.show_balance(home["balance"])
        config = data.get("config") or {}
        if init or data["active"]:
            options = {**config, **(data.get("options") or {})}
            self.options = dict(plans=options.get("plans", []), protected=options.get("protected", default_protected(home)),
                                knownRarities=options.get("knownRarities", rarities(home)),
                                outside=options.get("outside", "default"), unavailable=options.get("unavailable", "default"))
            self.limit.set(str(config.get("limit", 10)))
            self.budget.set(str(config.get("budget", 0)))
            self.sell.set(config.get("sell", False))
            self.bait_code = config.get("bait")
            target, spot = config.get("target"), config.get("spot")
        else:
            target = self.fish[before][0]["code"] if before >= 0 else None
            spot = self.spots[location]["code"] if location >= 0 else None
        names = rarities(home)
        self.options["protected"] = [r for r in names if r in self.options["protected"]
                                     or r not in self.options["knownRarities"]]
        self.options["knownRarities"] = names
        self.fish = targets(home)
        self.target.configure(values=[
            f"{f['name']}  ·  {a['region']['name']}" for f, a in self.fish
        ])
        self.target.set("")
        if self.fish:
            self.target.current(next((i for i, (f, a) in enumerate(self.fish) if f["code"] == target), 0))
        self.change_target(spot=spot)
        self.draw_log()
        self.update_buttons()

    @staticmethod
    def bait_text(option):
        cost = f"赠饵 {option['gifts']} 份" if option["gifts"] else f"{option['cost']} 果果/竿"
        return f"{option['bait']['name']}  ·  {cost}"

    def change_target(self, event=None, spot=None):
        self.spot.set("")
        self.spot.configure(values=())
        self.bait.set("")
        self.bait.configure(values=())
        self.bait_codes = []
        self.choice = None
        try:
            if not self.fish or self.target.current() < 0:
                raise CheckinError("当前没有可用的目标鱼。")
            home = self.data["snapshot"]
            auto = recommend(home, self.fish[self.target.current()][0]["code"])
            self.spots = auto["spots"]
            self.spot.configure(values=[s["name"] for s in self.spots])
            self.spot.current(next((i for i, s in enumerate(self.spots) if s["code"] == spot), 0))
            options = bait_options(home)
            self.bait_codes = [None] + [o["bait"]["code"] for o in options]
            labels = ["自动匹配  ·  " + self.bait_text(auto)]
            labels.extend("手动  ·  " + self.bait_text(o) for o in options)
            if self.bait_code not in self.bait_codes:
                self.bait_codes.append(self.bait_code)
                labels.append("手动  ·  原鱼饵已不可用")
            self.bait.configure(values=labels)
            self.bait.current(self.bait_codes.index(self.bait_code))
            self.change_spot()
        except CheckinError as exc:
            self.bait.set("暂时无法配饵")
            self.match.configure(text=str(exc), fg=palette.GOLD)
        self.update_buttons()

    def change_bait(self, event=None):
        index = self.bait.current()
        if index >= 0:
            self.bait_code = self.bait_codes[index]
            self.change_spot()

    def change_spot(self, event=None):
        if self.spot.current() < 0 or self.target.current() < 0:
            return
        try:
            choice = recommend(self.data["snapshot"], self.fish[self.target.current()][0]["code"],
                               self.spots[self.spot.current()]["code"], self.bait_code)
        except CheckinError as exc:
            self.choice = None
            self.match.configure(text=str(exc), fg=palette.GOLD)
            self.update_buttons()
            return
        self.choice = choice
        reason = "性情匹配" if choice["match"] else ("性情不匹配" if choice["manual"] else "无匹配偏好，优先低价")
        reason += "  ·  特殊钓点" if choice["special"] else ""
        area = choice["area"]
        level = int(area["region"]["requiredLevel"])
        availability = "开放中" if area["open"] else "休渔中"
        if level > int(self.data["snapshot"]["level"]):
            availability = f"Lv. {level} 解锁"
        text = f"{availability}  ·  {hours(area['region'])}  ·  {reason}"
        self.match.configure(text=fit(text, font(self.root, 13), max(px(270), self.match.winfo_width()-5)),
                             fg=palette.SUB if choice["match"] else palette.GOLD)
        self.update_buttons()

    def update_buttons(self):
        data = self.data or {}
        active = bool(self.offline_account or data.get("active"))
        pending = data.get("pending") and not active
        configured = bool(token_for(self.app.origin))
        enabled = not self.app.busy and not self.future
        if data:
            try:
                full = rod_offer(data["snapshot"]) is None
            except CheckinError:
                full = False
            self.upgrade.configure(text="鱼竿已满级" if full else "↑  升级鱼竿",
                                   state="normal" if enabled and not full else "disabled")
            self.position_upgrade()
        else:
            self.upgrade.place_forget()
        editable = bool(self.data and enabled and not active and not pending)
        available = self.choice and self.data["snapshot"]["rules"]["enabled"] and not self.data["snapshot"]["session"]
        if available:
            needed = self.choice["area"]["region"]["requiredLevel"]
            available = int(needed) <= int(self.data["snapshot"]["level"])
        for control in self.fields:
            control.configure(state=("readonly" if control in (self.target, self.spot, self.bait) else "normal")
                              if editable else "disabled")
        self.sell_button.configure(state="normal" if editable else "disabled")
        count = len(active_plans(self.options))
        self.plans_button.configure(text=f"定时计划 · {count}" if count else "定时计划")
        self.plans_button.state(["!disabled" if data and enabled else "disabled"])
        self.live_plan.configure(state="normal" if enabled else "disabled")
        self.protection.configure(text=f"稀有度保护 · {len(self.options['protected'])}  ›" if data else "稀有度保护  ›",
                                  state="normal" if data and enabled else "disabled")
        self.spot_button.state(["!disabled" if editable else "disabled"])
        self.show_live_plan()
        self.update_sales()
        if active:
            text, badge, color = "暂停托管", "●  托管中", palette.GREEN
        elif pending:
            text, badge, color = "核对上次操作", "●  待核对", palette.GOLD
        elif not self.data:
            text = "设置站点" if not self.app.origin else "设置令牌" if not configured else "加载渔场"
            badge, color = ("连接中" if self.future else "未连接"), palette.SUB
        else:
            text, badge, color = "开始托管", ("●  已暂停" if data.get("config") else "●  未启用"), palette.SUB
        self.badge.configure(text=badge + "  ›", fg=color)
        self.primary.configure(text=text)
        can_act = not self.app.busy if active else enabled and (pending or available or not self.data)
        self.primary.state(["!disabled" if can_act else "disabled"])
        self.practice.state(["!disabled" if editable and available and self.choice["area"]["open"] else "disabled"])
        for btn in (*self.tabs.values(), self.reload):
            btn.state(["!disabled" if enabled and configured else "disabled"])
        self.prev.state(["!disabled" if enabled and self.page > 1 else "disabled"])
        self.next.state(["!disabled" if enabled and self.page < self.pages else "disabled"])
        if data:
            totals = data["totals"]
            message = f"今日托管  {totals['casts']} 竿  ·  钓获 {totals['caught']} 尾  ·  饵费 {totals['cost']} 果果"
            if not active and not pending and data["snapshot"].get("session"):
                message = "已有未结束的垂钓，请在原页面完成"
            if data.get("status") and (pending or active or "暂停" in data["status"]):
                message = data["status"]
            self.tip.configure(text=fit(message, font(self.root, 13), max(px(270), self.tip.winfo_width()-10)),
                               fg=palette.GOLD if pending else palette.SUB)

    def settings(self):
        try:
            limit, budget = int(self.limit.get()), int(self.budget.get())
            if not (1 <= limit <= 1440 and 0 <= budget <= 999999999):
                raise ValueError
        except ValueError:
            raise CheckinError("每日竿数请填 1 到 1440，饵费上限请填 0 到 999999999 的整数。") from None
        validate_options(self.data["snapshot"], self.options)
        return dict(target=self.choice["fish"]["code"], spot=self.choice["spot"]["code"], bait=self.bait_code,
                    version=self.data["snapshot"]["version"], limit=limit, budget=budget, sell=self.sell.get(),
                    **self.options)

    def try_once(self):
        if self.choice:
            config = dict(target=self.choice["fish"]["code"], spot=self.choice["spot"]["code"], bait=self.bait_code,
                          version=self.data["snapshot"]["version"], limit=1, budget=0, sell=False)
            self.app.invoke("fishing-practice", account=self.data["account"], config=config)

    def action(self):
        if self.offline_account or (self.data and self.data["active"]):
            self.future = None
            self.app.invoke("fishing-pause", account=self.offline_account or self.data["account"])
            return
        if not self.data:
            if not self.app.origin:
                self.app.edit_origin()
            elif not token_for(self.app.origin):
                self.app.edit_token()
            else:
                self.refresh()
            return
        d = self.data
        if d.get("pending"):
            detail = {
                "Sell": "将按原编号核对出售这尾鱼的请求。",
                "Lock": "将按原编号核对这尾鱼的锁定或解锁请求，不会出售渔获。",
                "UpgradeRod": "核对鱼竿与余额。条件未变时按原编号重试已确认的升级，可能扣除原报价的果果。",
            }.get(d["pending"], "核对原请求，完成或撤销本机这竿，不会重新抛竿。")
            if self.app.dialog.askyesno("核对上次操作", detail, parent=self.root):
                self.app.invoke("fishing-reconcile", account=d["account"])
        elif self.choice:
            try:
                config = self.settings()
                _, reason, _ = strategy(d["snapshot"], config, d["totals"])
            except CheckinError as exc:
                self.app.dialog.showerror("托管设置", str(exc), parent=self.root)
                return
            c = self.choice
            bait = c["bait"]
            plans = active_plans(config)
            if not plans and c["cost"] > config["budget"]:
                self.app.dialog.showinfo("饵费上限", f"{bait['name']}每竿需要 {c['cost']} 果果，"
                                        "请调整每日饵费上限或等待赠饵。", parent=self.root)
                return
            mode = "手动选饵" if c["manual"] else "自动选饵"
            prompt = [
                f"默认目标  {c['fish']['name']}    ·    {c['area']['region']['name']} / {c['spot']['name']}",
                f"默认{mode}  {bait['name']}    ·    赠饵 {c['gifts']} 份    ·    预计 {c['cost']} 果果 / 竿",
                f"每天最多 {config['limit']} 竿，饵费最多 {config['budget']} 果果，每竿消耗 1 点耐心。",
                ("只自动出售未锁定的新渔获。保留稀有度为 " + ("、".join(config["protected"]) or "无") +
                 "，未知稀有度一律保留。") if config["sell"] else "新渔获全部留在鱼篓。",
                "后台每天运行，直至暂停。请勿同时在网页消耗同一份赠饵。",
            ]
            if plans:
                outside = "等待下一计划" if config["outside"] == "pause" else "使用默认设置"
                closed = "等待开放" if config["unavailable"] == "pause" else "使用默认设置"
                prompt.insert(0, f"已启用 {len(plans)} 条定时计划，计划内自动配饵。\n"
                              f"非计划时段{outside}，钓点暂不可用时{closed}。")
            if c["manual"] and not plans:
                if bait["code"] == (d["snapshot"].get("specialBait") or {}).get("code"):
                    prompt.append("只用指定特殊饵，库存耗尽后暂停托管。")
                elif c["gifts"] and int(bait["price"]):
                    prompt.append(f"只用指定鱼饵，赠饵用完后每竿 {bait['price']} 果果，受每日饵费上限限制。")
            if not c["match"] and not plans:
                prompt.append("指定鱼饵与目标鱼性情不匹配，仍将按你的选择使用。" if c["manual"]
                              else "没有偏好完全匹配的鱼饵，将按当前花费优先使用低价饵。")
            if d.get("other"):
                prompt.append("开始后会替换其他账号的钓鱼托管。")
            if reason:
                prompt.append(reason)
            if self.app.dialog.askyesno("确认开启钓鱼托管", "\n\n".join(prompt), parent=self.root):
                self.app.invoke("fishing-start", account=d["account"], config=config)

    def details(self):
        if not self.data:
            show_details(self.root, "果果渔场", "设置 HTTPS 站点和具有 fishing 读写权限的个人令牌后，选择目标鱼进行免费练习。")
            return
        d = self.data
        totals = d["totals"]
        lines = [f"今日托管 {totals['casts']} 竿，钓获 {totals['caught']} 尾，自动出售 {totals['sold']} 尾，"
                 f"保留 {max(0, totals['caught'] - totals['sold'])} 尾，饵费 {totals['cost']} 果果。"]
        if active_plans(self.options):
            lines.extend(plan_summary(d["snapshot"], self.options, self.server_now()))
        if self.sell.get():
            lines.append("自动出售保留    " + ("、".join(self.options["protected"]) or "仅保留未知稀有度"))
        if self.choice:
            c = self.choice
            mode = "手动" if c["manual"] else "自动"
            lines.extend([f"默认目标    {c['fish']['name']} · {c['fish']['temperament']}    {c['area']['region']['name']} / {c['spot']['name']}",
                          f"{mode}选饵  {c['bait']['name']} · 偏好 {c['bait']['preference']} · 赠饵余 {c['gifts']} 份 · 预计 {c['cost']} 果果 / 竿",
                          c["bait"]["description"]])
        if d["active"] and d["nextRun"]:
            lines.append(datetime.fromtimestamp(d["nextRun"], BEIJING).strftime("预计下次检查 %m-%d %H:%M 后"))
        lines.append("收线时按每竿的搏鱼参数估算张力。蓝区收紧，绿区适度收线，接近黄区松手，"
                     "红区保持松手。站点未提供实时张力，实际结果以结算为准。")
        lines.append(d.get("status", ""))
        show_details(self.root, "钓鱼托管详情", "\n\n".join(filter(None, lines)))

    def tick(self):
        if self.future or not self.data or self.rod_dialog:
            return
        d = self.data
        self.show_live_plan()
        if self.section == "spots":
            self.draw_spots()
        try:
            current = fishing_status(d["account"])
        except (ValueError, OSError):
            return
        self.lake.set_meter(current.get("meter"))
        if current.get("meter"):
            self.tip.configure(text=current["status"])
            return
        age = monotonic() - self.last_refresh
        if age > 3 and (d["updated"] != current["updated"] or d["active"] != current["active"]):
            self.refresh(page=1)
        elif age > 60 or (age > 3 and any(
                area.get("nextChangeUtc") and timestamp(area["nextChangeUtc"]) <= self.server_now().timestamp()
                for area in d["snapshot"]["regions"])):
            self.refresh()
