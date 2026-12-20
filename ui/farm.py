"""果果农场。读操作共享展示快照，写操作统一预览和确认。"""

from datetime import datetime
from functools import partial
from math import ceil
from time import monotonic, time as epoch_now
import tkinter as tk
from tkinter import simpledialog, ttk

from PIL import ImageTk

from core.api import page_info
from core.bistro_store import inventory_plan
from core.farm import farm_enabled, farm_feed_offer, farm_land_offer, farm_time, load_farm_settings, waterable
from core.manual import action_preview, duration_text, order_shortages, steal_reason, trade_quantity
from core.settings import BEIJING, FARM_MODES, CheckinError
from ui.plots import PlotGrid, SeedGrid, status
from ui.golden import GoldenFarm
from ui.dpi import font, on_scale, px
from ui.atlas_art import CROPS, thumbnail
from ui.farm_details import OrderDetails, PatrolDetails, allocation_text, crop_icons
from ui.notices import NoticeBar, show_details
from ui.scenery import PageBanner
from ui.theme import Action, label, panel, table, toggle_switch, palette

LOG_CATEGORIES = {"all": "全部记录", "stolen": "被采摘", "golden": "黄金收获", "guard": "看门狗与拦截"}

SECTIONS = {
    "plots": "我的农场",
    "orders": "订单中心",
    "inventory": "仓库",
    "breeding": "育种室",
    "shop": "种子商店",
    "neighbors": "邻居农场",
    "logs": "操作记录",
}


def stamp(value):
    """输入 value 为 UTC 时间字符串，返回北京时间日期和时分，精度分钟；无时间则返回横杠。"""
    return datetime.fromtimestamp(farm_time(value), BEIJING).strftime("%m-%d %H:%M") if value else "—"


class FarmPanel(GoldenFarm):
    """托管状态和各个农场视图。"""

    def __init__(self, desktop, parent):
        """输入 desktop 为主窗口，parent 为主页面容器，无单位。无返回值。"""
        self.app, self.root, self.parent = desktop, desktop.root, parent
        self.selected, self.buttons = set(), []
        self.search = tk.StringVar(self.root)
        self.heading = tk.StringVar(self.root)
        self.summary = tk.StringVar(self.root)
        self.tip = tk.StringVar(self.root)
        banner = PageBanner(parent, "farm")
        banner.pack(fill="x", pady=(0, 10))
        head = tk.Frame(banner.content, bg=banner.base)
        head.pack(anchor="w")
        self.toolbar = tk.Frame(banner.content, bg=banner.base)
        self.toolbar.pack(anchor="w", pady=(px(9), 0))
        label(head, textvariable=self.heading, size=24, bold=True, color="white", bg=banner.base).pack(side="left")
        self.badge = label(head, "未加载", 13, "#d8f3e6", bg=banner.base)
        self.badge.pack(side="left", padx=12)
        self.badge.configure(cursor="hand2")
        self.badge.bind("<Button-1>", self.show_run_status)
        self.patrol = self.allocation_window = None
        card = panel(parent, 12)
        card.shell.pack(fill="both", expand=True)
        self.card = card
        self.nav = tk.Frame(card, bg=palette.PAPER)
        self.nav.pack(fill="x")
        self.description = label(card, textvariable=self.summary, size=13, color=palette.SUB)
        self.description.configure(justify="left")
        self.description.bind("<Configure>", lambda e: self.description.configure(wraplength=max(1, e.width - 6)))
        self.description.pack(fill="x", pady=(10, 4))
        self.actions = tk.Frame(card, bg=palette.PAPER)
        self.actions.pack(fill="x", pady=(4, 9))
        self.bottom = tk.Frame(card, bg=palette.PAPER)
        self.bottom.pack(side="bottom", fill="x", pady=(7, 0))
        self.tipline = NoticeBar(card, self.tip)
        self.tipline.pack(side="bottom", fill="x", pady=(6, 0))
        self.content = tk.Frame(card, bg=palette.PAPER)
        self.content.pack(fill="both", expand=True)
        self.clear()

    def clear(self):
        """清空原账号所有地块、订单、访问对象和种植选择。无输入，无返回值。"""
        self.data, self.tree, self.section, self.page = None, None, "plots", 1
        self.bistro_changed = False
        self.bistro_items = {}
        self.last_notice = ""
        self.owner, self.suggest, self.shortage = None, None, 0
        self.shop_list = False
        self.neighbor_filter = self.following = False
        self.log_category = "all"
        for window in (self.patrol, self.allocation_window):
            if window is not None and window.winfo_exists():
                window.destroy()
        self.patrol = self.allocation_window = None
        self.order_count = None
        self.keyword, self.stock_type, self.last_refresh = "", "全部收成", 0
        self.search.set("")
        self.selected.clear()
        self.reset_goldens()
        self.heading.set("果果农场")
        self.summary.set("")
        self.tip.set("")
        self.badge.configure(text="尚未加载", fg="#d8f3e6")
        self.reset()
        label(self.content, "查看地块、订单与库存", 19, palette.INK, True).pack(pady=(75, 12))
        self.button("刷新农场", self.refresh, True, self.content, side="top")

    def reset(self):
        """清空当前分区的控件与按钮引用，保留顶部标题。无输入，无返回值。"""
        for b in self.buttons:
            if b in self.app.action_buttons:
                self.app.action_buttons.remove(b)
        self.buttons.clear()
        for frame in (self.toolbar, self.nav, self.actions, self.content, self.bottom):
            for widget in frame.winfo_children():
                widget.destroy()
        self.tree, self.records, self.grid = None, {}, None

    def button(self, text, action, primary=False, parent=None, side="left", enabled=True):
        """输入 text 为标题、action 为回调、primary 为强调标志、parent 为容器、side 为方向、enabled 为可用标志。输出按钮。"""
        b = self.app.button(parent or self.actions, text, action, primary)
        if parent is self.toolbar:
            b.configure(border_width=0, fg_color=palette.MINT if primary else "#30654e",
                        text_color=palette.GREEN if primary else "white", hover_color=palette.MINT_HOVER if primary else "#387960")
        b.pack(side=side, padx=3)
        b.allowed = enabled
        if not enabled:
            b.state(["disabled"])
        self.buttons.append(b)
        return b

    def update_buttons(self, event=None):
        """输入 event 为可选界面事件。恢复业务上仍可用的按钮，无返回值。"""
        if not self.app.busy:
            for b in self.buttons:
                b.state(["!disabled" if b.allowed else "disabled"])

    def go(self, section, page=1, owner=None):
        """读取分区。输入 section 为页名、page 为页号、owner 为邻居编号，均无单位。无返回值。"""
        if self.app.busy:
            return
        self.target = (section, page, owner)
        self.last_refresh = monotonic()
        filters = {}
        if section == "neighbors" and not owner and self.following:
            filters["following"] = True
        if section == "logs" and self.log_category != "all":
            filters["category"] = self.log_category
        self.app.invoke("farm-view", section=section, page=page, search=self.keyword, owner=owner, **filters)

    def refresh(self):
        """使用当前页码刷新农场快照。无输入，无返回值。"""
        self.go(self.section, self.page, self.owner)

    def update_summary(self):
        d = self.data
        text = self.summary_base
        if d["active"] and d["nextRun"]:
            text += "    ·    下次检查 " + datetime.fromtimestamp(d["nextRun"], BEIJING).strftime("%H:%M:%S")
        self.summary.set(text)

    def update_countdown(self):
        d = self.data
        if self.section == "goldens" or self.section == "logs" and self.tree and self.tree.selection():
            return
        if d and d["active"] and d["nextRun"] and not d["pending"]:
            left = max(0, int(d["nextRun"] - epoch_now()))
            timer = f"还有 {left//3600:02d}:{left//60%60:02d}:{left%60:02d}" if left else "等待后台检查"
            self.tip.set(f"{d.get('nextReason') or '托管检查'}  ·  {timer}    点击托管状态查看详情。")

    def tick(self):
        """比较托管记录与界面快照。无输入，输出是否发起更新的无单位标志。"""
        self.update_countdown()
        if self.data and self.section == "breeding" and (self.s.get("breedingRoom") or {}).get("job"):
            self.breeding_progress()
        if not self.data or monotonic() - self.last_refresh < 30:
            return False
        self.last_refresh = monotonic()
        if self.section == "plots" and self.grid:
            self.grid.draw()
        if self.section == "neighbors" and self.owner and self.data["neighbor"]:
            neighbor = self.data["neighbor"]
            then = farm_time(neighbor["serverUtc"])
            now = then + monotonic() - self.received
            # 刚成熟或解除保护时重新获取站点资格，避免继续展示已过时的禁用状态。
            if any(
                then < farm_time(t) <= now
                for p in neighbor["plots"]
                for t in (p["matureUtc"], p["protectedUntilUtc"], neighbor["protectionUntilUtc"])
            ):
                self.refresh()
                return True
        try:
            settings = load_farm_settings()
        except (OSError, ValueError):
            self.tip.set("暂时无法读取托管状态，可点击刷新重试。")
            return False
        account = self.data["account"]
        active = settings["active"] == account
        state = settings["accounts"].get(account, {})
        if (active and self.data["active"] and state.get("lastProbe")
                and state["lastProbe"] == state.get("lastRun") and state["lastProbe"] != self.data.get("lastProbe")):
            # 只读复查已经取过快照，界面从本机同步，避免再向站点发请求。
            for key in ("lastProbe", "lastRun", "nextRun", "nextReason", "maturesAt"):
                self.data[key] = state[key]
            watch = state.get("cropWatch")
            for plot in self.s["plots"] if watch else ():
                if [str(plot["slot"]), plot.get("seasonId") or plot.get("plantedUtc")] == watch["season"]:
                    plot["matureUtc"] = watch["matureUtc"]
            self.update_countdown()
            self.update_summary()
            if self.section == "plots" and self.grid:
                self.grid.draw()
            return False
        if (
            active != self.data["active"]
            or state.get("nextRun", 0) != self.data["nextRun"]
        ):
            self.refresh()
            return True
        if active and self.data["nextRun"] and epoch_now() > self.data["nextRun"] + 90:
            self.badge.configure(text="● 托管延迟 · 查看详情", fg="#ffe19c")
        return False

    def show_run_status(self, event=None):
        """只访问已加载的快照、本机设置和七日巡查库。"""
        if not self.data:
            self.app.notice.set("请先加载当前账号的自家农场。")
            return
        if self.patrol is None or not self.patrol.winfo_exists():
            self.patrol = PatrolDetails(self)
        else:
            self.patrol.reload()
            self.patrol.deiconify()
            self.patrol.lift()
        return self.patrol

    def mode_title(self):
        config = self.data["config"]
        title = FARM_MODES[config["mode"]]
        code = config.get("spareCrop") if config["mode"] == "orders" else config.get("crop")
        if code:
            name = next((c["name"] for c in self.s["rules"]["crops"] if c["code"] == code), code)
            title += (" · 空地种植 " if config["mode"] == "orders" else " · ") + name
        return title

    def render(self, command, data):
        """接收命令结果。输入 command 为命令名、data 为视图或动作回执（费用单位果果）。无返回值。"""
        if command != "farm-view":
            if command == "farm-action":
                self.receipt(data)
                self.selected.clear()
                if self.section == "plant":
                    self.go("plots")
                    return
            else:
                self.app.notice.set(data.get("status") or "已暂停所有自动操作。")
                if command == "farm-pause" and self.data:
                    self.data.update(active=False, nextRun=0)
                    self.draw()
            self.refresh()
            return
        if self.data and data["account"] != self.data["account"]:
            self.clear()
            self.app.notice.set("农场账号已变化，请重新刷新。")
            return
        self.section, self.page, self.owner = self.target
        self.data, self.s = data, data["snapshot"]
        self.bistro_changed = False
        self.bistro_items, _ = inventory_plan("仓库")
        if self.section == "logs":
            self.log_category = data.get("category", "all")
        if self.section == "neighbors" and not self.owner:
            self.following = data.get("following", False)
        if self.allocation_window is not None and self.allocation_window.winfo_exists():
            self.allocation_window.destroy()
        if self.patrol is not None and self.patrol.winfo_exists():
            self.patrol.reload()
        self.last_refresh = monotonic()
        self.received = self.last_refresh
        if "board" in data:
            self.order_count = sum(
                1
                for o in data["board"]["items"]
                if o["acceptedUtc"] and not o["completedUtc"] and o["canDeliver"]
            )
        self.app.show_balance(self.s.get("balance"))
        self.draw()

    def draw(self):
        """根据当前页面与服务器快照生成工具栏和内容。无输入，无返回值。"""
        self.reset()
        d, s = self.data, self.s
        self.manual = (
            not d["active"] and not d["pending"] and s["rules"]["enabled"] and not s["rules"]["readOnly"]
        )
        self.heading.set(f"果果农场   Lv. {s['level']}")
        status_text = "自动托管中" if d["active"] else ("托管已暂停 · 手动操作" if farm_enabled(d["config"]) else "手动操作")
        self.badge.configure(text=f"● {status_text} · 详情", fg="#adf7c8" if d["active"] else "#ffe19c")
        self.button("刷新", self.refresh, parent=self.toolbar, side="right")
        if not s["opened"]:
            self.summary.set("请先在 Hola 网页开通果果农场。")
            return
        self.button("托管设置", self.settings, parent=self.toolbar, side="right")
        if d["active"]:
            self.button(
                "暂停全部",
                partial(self.app.invoke, "farm-pause", account=d["account"]),
                True,
                self.toolbar,
                "right",
            )
            self.button(
                "立即检查",
                partial(self.app.invoke, "farm-once", account=d["account"]),
                False,
                self.toolbar,
                "right",
                not d["pending"],
            )
        elif farm_enabled(d["config"]):
            self.button(
                "恢复托管", partial(self.save_config, d["config"]), True, self.toolbar, "right", not d["pending"]
            )
        if d["pending"]:
            self.button("核对上次操作", self.reconcile, True, self.toolbar, "right")
        section = {"plant": "inventory", "goldens": "inventory", "history": "orders", "breeding_logs": "breeding"}.get(self.section, self.section)
        job = (s.get("breedingRoom") or {}).get("job")
        for key, name in SECTIONS.items():
            if key == "orders" and self.order_count:
                name += f" ({self.order_count})"
            if key == "breeding" and job and farm_time(job["readyUtc"]) <= farm_time(s["serverUtc"]):
                name += " · 可领"
            self.button(name, partial(self.go, key), key == section, self.nav)
            if key == "inventory":
                self.button("作物图鉴", lambda: self.app.open_guide("atlas"), parent=self.nav)
        dog = farm_feed_offer(s)
        summary = (
            f"经验 {s['experience']} / {s['nextLevelExperience'] or '满级'}    ·    "
            f"看门狗 Lv. {dog['level']}    ·    守护至 {stamp(dog['until'])}"
        )
        if d["active"]:
            summary = self.mode_title() + "    ·    " + summary
        self.summary_base = summary
        self.update_summary()
        self.tip.set("上次操作待核对，请核对后继续。" if d["pending"] else "已开启自动托管，暂停全部后可手动操作。" if d["active"] else "")
        self.update_countdown()
        getattr(self, "show_" + self.section)()
        if d["status"] and self.app.active_kind() == "farm" and self.app.notice.get() in ("", self.last_notice):
            self.last_notice = d["status"]
            self.app.notice.set(self.last_notice)

    def settings(self):
        """按种植模式展示相关字段，切换选项不会在确认前改变托管状态。"""
        win = tk.Toplevel(self.root, bg=palette.PAPER)
        win.title("自动托管设置")
        win.transient(self.root)
        win.bind("<Escape>", lambda _: win.destroy())
        win.resizable(False, False)
        body = ttk.Frame(win, padding=px(20))
        body.pack(fill="both", expand=True)
        config = self.data["config"]
        crops = {
            f"{c['name']} · {c['code']}": c["code"] for c in self.s["rules"]["crops"]
            if c["enabled"] and int(c["requiredLevel"]) <= int(self.s["level"])
        }

        def choice(field):
            return tk.StringVar(win, next((k for k, v in crops.items() if v == config.get(field)), ""))

        def switch(text, var, row):
            toggle = toggle_switch(body, var, text)
            toggle.grid(row=row, column=0, sticky="w", pady=px(7))
            return toggle

        mode = tk.StringVar(win, FARM_MODES[config["mode"]])
        crop, spare = choice("crop"), choice("spareCrop")
        fill = tk.BooleanVar(win, bool(config.get("spareCrop")))
        feed, steal = tk.BooleanVar(win, config["feed"]), tk.BooleanVar(win, config["steal"])
        label(body, "种植模式", 15, palette.INK, True).grid(row=0, column=0, sticky="w", pady=(0, px(6)))
        ttk.Combobox(body, textvariable=mode, values=tuple(FARM_MODES.values()), font=font(win),
                     state="readonly", width=35).grid(row=1, column=0, sticky="ew", pady=(0, px(5)))
        toggle = switch("剩余空地自动种植", fill, 2)
        caption = label(body, size=13, color=palette.SUB)
        caption.grid(row=3, column=0, sticky="w", pady=px(4))
        picker = ttk.Combobox(body, values=tuple(crops), state="readonly", font=font(win))
        picker.grid(row=4, column=0, sticky="ew")
        note = label(body, size=13, color=palette.GREEN,
                     wraplength=px(306), justify="left")
        note.grid(row=5, column=0, sticky="w", pady=px(7))
        ttk.Separator(body).grid(row=6, column=0, sticky="ew", pady=px(10))
        switch("自动喂狗", feed, 7)
        switch("邻居采摘", steal, 8)

        def update_fields(*_):
            orders = mode.get() == FARM_MODES["orders"]
            visible = mode.get() == FARM_MODES["crop"] or orders and fill.get()
            if orders:
                toggle.grid()
            else:
                toggle.grid_remove()
            note.configure(text="托管期间自动为自家作物浇水。" + (
                "先满足当前订单，在种订单地块计入下一批三单的预留。" if orders and fill.get() else ""))
            if visible:
                caption.configure(text="空地种植作物" if orders else "指定作物")
                picker.configure(textvariable=spare if orders else crop)
                caption.grid()
                picker.grid()
            else:
                caption.grid_remove()
                picker.grid_remove()

        def confirm():
            code = next(k for k, v in FARM_MODES.items() if v == mode.get())
            use_spare = code == "orders" and fill.get()
            selected = crops.get((spare if use_spare else crop).get(), "")
            if (code == "crop" or use_spare) and not selected:
                self.app.dialog.showinfo("种植设置", "请选择已解锁的作物。", parent=win)
                return
            settings = dict(mode=code, crop=selected if code == "crop" else "",
                            spareCrop=selected if use_spare else "", feed=feed.get(), steal=steal.get())
            if self.save_config(settings, win):
                win.destroy()

        mode.trace_add("write", update_fields)
        fill.trace_add("write", update_fields)
        update_fields()
        actions = tk.Frame(body, bg=palette.PAPER)
        actions.grid(row=9, column=0, sticky="ew", pady=(px(13), 0))
        Action(actions, "保存并启用", confirm, True).pack(side="right")
        Action(actions, "取消", win.destroy).pack(side="right", padx=px(8))
        win.grab_set()
        return win

    def save_config(self, config, parent=None):
        """确认自动购种和出售范围后再启动，暂停时仍保留原配置。"""
        rules = self.s["rules"]
        text = [FARM_MODES[config["mode"]], "托管会为自家生长中的作物浇水，按成熟时间安排下一次检查。"]
        if config["mode"] == "orders":
            text.append("将逐单接受可完成的委托，按合计缺口种植，库存足够时自动交付。")
            code = config.get("spareCrop")
            if code:
                name = next((c["name"] for c in rules["crops"] if c["code"] == code), code)
                text.append(f"在种订单地块抵扣下一批三单的预留，剩余空地种植{name}。仅出售补种收成中订单不需要的部分。")
        if config["mode"] != "off":
            text.append("种子不足时将自动购买可购种子。")
        if config["feed"]:
            text.append(f"自动喂狗，每份 {rules['dogFoodPrice']} 果果。")
        if config["steal"]:
            text.append(f"邻居作物仍可浇水时提前复查，保护结束后按资格采摘。被拦截扣 {rules['catchFine']} 果果。")
        if not farm_enabled(config):
            self.app.invoke("farm-pause", account=self.data["account"])
        elif self.app.dialog.askyesno("确认自动托管", "\n".join(text), parent=parent or self.root):
            self.app.invoke("farm-settings", account=self.data["account"], config=config)
        else:
            return False
        return True

    def reconcile(self):
        """用户确认后按原编号核对手动或托管操作。无输入，无返回值。"""
        if self.app.dialog.askyesno("核对上次操作", "条件仍相同时，将按原编号重送同一笔请求。继续吗？", parent=self.root):
            self.app.invoke("farm-reconcile", account=self.data["account"])

    def transact(self, *intents):
        """输入 intents 为 N 项待确认选择（交易金额单位为果果）。逐项试算并统一确认，无返回值。"""
        if not self.manual:
            self.tip.set("请先暂停自动操作，或核对上次请求。")
            return
        try:
            # 预览按服务器时钟推进；实际提交还会重新读取最新农场。
            snapshot = dict(
                self.s,
                serverUtc=datetime.fromtimestamp(
                    farm_time(self.s["serverUtc"]) + monotonic() - self.received, BEIJING
                ).isoformat(),
            )
            current = dict(self.data, snapshot=snapshot)
            jobs = [
                dict(intent=it, section=self.section, preview=action_preview(current, it)) for it in intents
            ]
        except CheckinError as exc:
            self.tip.set(str(exc))
            return
        if not jobs:
            self.tip.set("当前没有符合条件的项目。")
            return
        details = "\n\n".join(j["preview"]["text"] for j in jobs)
        if jobs[0]["intent"]["action"] == "Sell":
            amount = sum(j["preview"]["fields"]["expectedSale"]["amount"] for j in jobs)
            details = f"预计共到账 {amount} 果果。\n" + details
        if len(details) > 600:
            details = f"共 {len(jobs)} 项，依次处理，任一操作失败时停止。\n" + details[:520] + "…"
        if self.app.dialog.askyesno("确认农场操作", details, parent=self.root):
            self.app.invoke("farm-action", account=self.data["account"], jobs=jobs)

    def receipt(self, result):
        """输入 result 为一批服务端回执，金额单位为果果。更新余额和交易摘要，无返回值。"""
        messages = []
        for r in result["receipts"]:
            if r["succeeded"]:
                self.app.show_balance(r.get("balance"))
            order = r.get("orderReceipt")
            if order:
                reward = (order.get("rewardSeed") or {}).get("name") or f"加奖 {order['bonus']} 果果"
                messages.append(f"交付成功 · 货款 {order['saleValue']} 果果 · {reward} · 经验 {order['experience']}")
            elif r["succeeded"] and self.section == "breeding" and self.s["breedingRoom"].get("job"):
                messages.append(f"已领取，原种已归还仓库，额外获得 {r['quantity']} 颗种子。")
            elif r["succeeded"]:
                messages.append(r.get("message") or "操作成功")
        if result["failure"]:
            messages.append(result["failure"])
        summary = "\n".join(messages)
        self.app.notice.set(summary)
        show_details(self.root, "农场回执", summary)

    def listing(self, columns, rows, select=None, tag=None):
        """输入 columns 为表头与像素宽度，rows 为 N 对原始记录及显示值，select 为可选回调，tag 为样式回调。无返回值。"""
        self.tree = table(self.content, columns)
        for i, (record, values) in enumerate(rows):
            self.records[str(i)] = record
            tags = (["stripe"] if i % 2 else []) + ([tag(record)] if tag else [])
            self.tree.insert("", "end", iid=str(i), values=values, tags=tags)
        if rows and self.section in {"plant", "inventory", "shop", "orders", "history", "breeding"}:
            def crops_of(record):
                if self.section in ("orders", "history"):
                    return [item["crop"].get("code") for item in record["items"]]
                return [(record.get("crop") or record).get("code")]
            crop_icons(self.tree, [crops_of(record) for record, _ in rows])
        if select:
            self.tree.bind("<<TreeviewSelect>>", select)
        if not rows:
            self.tip.set("暂无记录。")

    def pick(self):
        """无输入，返回当前选中的单条数据或 None，记录无固定单位。"""
        selection = self.tree.selection()
        if not selection:
            self.tip.set("请先在列表中选择一项。")
            return None
        return self.records[selection[0]]

    def pager(self, size):
        """输入 size 为单页条数。生成翻页操作，无返回值。"""
        page = self.data["page"]
        self.page, last, _ = page_info(page, size)
        self.button(
            "下一页",
            partial(self.go, self.section, self.page + 1),
            False,
            self.bottom,
            "right",
            self.page < last,
        )
        self.button(
            "上一页", partial(self.go, self.section, self.page - 1), False, self.bottom, "right", self.page > 1
        )
        label(self.bottom, f"第 {self.page} / {last} 页", 13, palette.SUB).pack(side="right", padx=8)

    def show_plots(self):
        """显示多选地块与当前允许的操作。无输入，无返回值。"""
        self.selected.intersection_update(int(p["slot"]) for p in self.s["plots"])
        for title, cmd in (
            ("种植", "Plant"),
            ("浇水", "Water"),
            ("收获", "Harvest"),
            ("一键浇水", "WaterAll"),
            ("一键收获", "HarvestAll"),
        ):
            self.button(title, partial(self.plot_action, cmd), cmd == "Plant", enabled=self.manual)
        self.button("分享农场", self.share_farm)
        self.button("分享地块", self.share_plot)
        for title, cmd in (("喂狗", "FeedDog"), ("升级土地", "UpgradeSoil"), ("开垦地块", "Expand")):
            self.button(title, partial(self.land, cmd), side="right", enabled=self.manual)
        grid = self.grid = PlotGrid(self.content, self.s, self.selected, self.selection_note)
        scroll = ttk.Scrollbar(self.content, orient="vertical", command=grid.yview)
        grid.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        grid.pack(fill="both", expand=True)
        self.selection_note()
        if self.bistro_items:
            gaps = [f"{v['name']} × {int(v['amount']) - int(v['available'])}" for v in self.bistro_items.values()
                    if int(v["amount"]) > int(v["available"])]
            if gaps:
                label(self.bottom, "小馆建议补种　" + "、".join(gaps), 12, palette.GOLD,
                      wraplength=px(780), justify="left").pack(side="left")

    def selection_note(self):
        """显示所选地块和操作提示。无输入，无返回值。"""
        if self.manual:
            self.tip.set(
                f"已选 {len(self.selected)} 块地    ·    点击地块可多选，再点击取消选择。"
                if self.selected
                else "选择一块或多块地，点击上方按钮操作。一键操作会处理全部符合条件的地块。"
            )

    def plot_action(self, action):
        """输入 action 为播种、收获或浇水动作名字符串。无返回值。"""
        now = farm_time(self.s["serverUtc"]) + monotonic() - self.received
        slots = sorted(self.selected)
        if action == "Plant":
            if not slots or any(
                (not p["unlocked"] or p["crop"]) for p in self.s["plots"] if int(p["slot"]) in slots
            ):
                self.tip.set("请先选择要播种的空地。")
                return
            self.go("plant")
            return
        if action.endswith("All"):
            action = action[:-3]
            slots = [
                int(p["slot"])
                for p in self.s["plots"]
                if (waterable(p, now) if action == "Water" else status(p, now)[1] == palette.GREEN)
            ]
        if not slots:
            self.tip.set("请选择地块，或检查是否有可操作的作物。")
            return
        self.transact(dict(action=action, slots=slots))

    def land(self, action):
        """输入 action 为单个土地或喂狗动作名。按果果报价确认，无返回值。"""
        if action == "FeedDog":
            offer = farm_feed_offer(self.s)
            title = "喂狗"
        else:
            if len(self.selected) != 1:
                self.tip.set("请只选择一块地。")
                return
            plot = next(p for p in self.s["plots"] if int(p["slot"]) in self.selected)
            offer = farm_land_offer(self.s, plot)
            if not offer or offer["action"] != action:
                self.tip.set("该地块当前不能执行此操作。")
                return
            title = ("开垦" if action == "Expand" else "升级") + f" {plot['slot']} 号地"
        if offer["reason"]:
            self.tip.set(offer["reason"])
            return
        offer["version"] = str(self.s["version"])
        if self.app.dialog.askyesno(title, f"确认支付 {offer['price']} 果果{title}？", parent=self.root):
            self.app.invoke(
                "farm-feed" if action == "FeedDog" else "farm-land",
                account=self.data["account"],
                expected=offer,
            )

    def show_plant(self):
        """按地块数量选择一个种子批次。无输入，无返回值。"""
        self.button("返回地块", partial(self.go, "plots"))
        self.button(f"种植到 {len(self.selected)} 块地", self.plant, True, enabled=self.manual)
        self.button("前往商店", partial(self.go, "shop"))
        self.seed_table()

    def seed_table(self):
        """按种子批次显示剩余包数及生长时间。无输入，无返回值。"""
        rows = [
            (
                b,
                (
                    b["crop"]["name"],
                    b["quantity"],
                    b["crop"]["growthMinutes"],
                    b["crop"]["yield"],
                    "新手" if b["tutorial"] else "普通",
                ),
            )
            for b in self.data["seeds"]
        ]
        self.listing(
            [
                ("name", "作物", 180),
                ("n", "库存 / 包", 100),
                ("min", "基础耗时 / 分钟", 160),
                ("qty", "基础产量", 120),
                ("type", "批次", 100),
            ],
            rows,
        )
        self.focus_crop("crop")

    def focus_crop(self, field=None):
        """输入 field 为可选的作物子字段名。自动选中来自订单的目标作物，无返回值。"""
        if self.suggest:
            for i, r in self.records.items():
                if (r[field] if field else r)["code"] == self.suggest:
                    self.tree.selection_set(i)
                    self.tree.see(i)
                    break

    def plant(self):
        """使用所选库存批次播种。无输入，无返回值。"""
        b = self.pick()
        if b:
            self.transact(dict(action="Plant", slots=sorted(self.selected), id=b["id"]))

    def show_inventory(self):
        """按来源查看仓库，可按数量或全部可售数量出售。无输入，无返回值。"""
        for text in ("全部收成", "自种收成", "偷菜收成", "种子"):
            self.button(text, partial(self.stock, text), text == self.stock_type)
        self.button("黄金收藏", self.open_goldens)
        if self.stock_type == "种子":
            self.button("去种植", self.choose_empty, side="right", enabled=self.manual)
            self.seed_table()
            return
        self.button("出售本组全部", partial(self.sell, True), side="right", enabled=self.manual)
        self.button("按数量出售", partial(self.sell, False), True, side="right", enabled=self.manual)
        self.button("出售全部可售", partial(self.sell, True, True), side="right", enabled=self.manual)
        self.groups = [
            g
            for g in self.data["produce"]
            if self.stock_type == "全部收成" or (self.stock_type == "偷菜收成") == g["stolen"]
        ]
        rows = [
            (
                g,
                (
                    g["crop"]["name"] + (" · 小馆" if g["crop"]["code"] in self.bistro_items else ""),
                    "邻居采摘" if g["stolen"] else "自种",
                    g["quantity"],
                    g.get("reservedQuantity", 0),
                    trade_quantity(g),
                    g["crop"]["unitPrice"],
                    int(g["crop"]["unitPrice"]) * trade_quantity(g),
                ),
            )
            for g in self.groups
        ]
        self.listing(
            [
                ("name", "作物", 150),
                ("src", "来源", 120),
                ("qty", "库存", 90),
                ("hold", "订单预留", 110),
                ("can", "可售", 80),
                ("price", "批次单价", 98),
                ("amount", "预计到账 / 果果", 145),
            ],
            rows,
        )
        if rows:
            self.tip.set("出售会保留已接订单所需的库存。批量出售仅处理当前分类。")

    def stock(self, category):
        """输入 category 为仓库分类名称。切换本地显示，无返回值。"""
        self.stock_type = category
        self.draw()

    def sell(self, all_units, every=False):
        """输入 all_units、every 为是否全量及跨组出售的标志，均无单位。无返回值。"""
        groups = self.groups if every else [self.pick()]
        intents = []
        for g in groups:
            if not g or not trade_quantity(g):
                continue
            price = int(g["crop"]["unitPrice"])
            qty = (
                trade_quantity(g)
                if all_units
                else simpledialog.askinteger(
                    "出售作物",
                    f"单价 {price} 果果，输入出售数量",
                    parent=self.root,
                    minvalue=1,
                    maxvalue=min(100, trade_quantity(g)),
                    initialvalue=1,
                )
            )
            if not qty:
                return
            intents.append(
                dict(
                    action="Sell", group=(g["crop"]["code"], price, g["stolen"]), all=all_units, quantity=qty
                )
            )
        linked = inventory_plan("仓库")[0]
        names = {linked[j["group"][0]]["name"] for j in intents if j["group"][0] in linked}
        if names and not self.app.dialog.askyesno("小馆用料提醒", "小馆待客需要" + "、".join(sorted(names)) +
                                                 "。仍要继续手动出售预览吗？", parent=self.root):
            return
        self.transact(*intents)

    def toggle_shop(self):
        """切换商店表格与卡片。无输入，无返回值。"""
        self.shop_list = not self.shop_list
        self.draw()

    def select_seed(self, index):
        """输入 index 为当前商品行号（无单位）。同步列表和卡片选中项，无返回值。"""
        self.tree.selection_set(str(index))
        crop = self.records[str(index)]
        self.tip.set(f"{crop['name']}    ·    " + (crop.get("description") or "选择购买种子或前往种植。"))

    def show_shop(self):
        """按规则列出种子价格和基础种植收益（果果）。无输入，无返回值。"""
        self.button("切换卡片" if self.shop_list else "切换列表", self.toggle_shop, side="right")
        self.button("购买种子", self.buy, True, enabled=self.manual)
        self.button("去种植", self.choose_empty, enabled=self.manual)
        rows = []
        for c in self.s["rules"]["crops"]:
            if not c["enabled"]:
                continue
            state = (
                "订单专属"
                if c["orderOnly"]
                else "商城回礼"
                if c.get("shopGift")
                else f"需 {c['requiredLevel']} 级"
                if int(c["requiredLevel"]) > int(self.s["level"])
                else "可购买"
                if self.s["rules"]["purchasesEnabled"]
                else "暂停购买"
            )
            net = int(c["yield"]) * int(c["unitPrice"]) - int(c["seedPrice"])
            rows.append(
                (c, (c["name"], c["seedPrice"], c["growthMinutes"], c["yield"], c["unitPrice"], net, state))
            )
        self.listing(
            [
                ("crop", "作物", 145),
                ("cost", "种子 / 果果", 120),
                ("min", "成熟 / 分钟", 120),
                ("yield", "基础产量", 110),
                ("price", "售价", 80),
                ("net", "基础净收益", 120),
                ("state", "购买条件", 130),
            ],
            rows,
        )
        self.focus_crop()
        if not self.shop_list and rows:
            self.tree.master.pack_forget()
            grid = SeedGrid(self.content, rows, self.suggest, self.select_seed)
            scroll = ttk.Scrollbar(self.content, orient="vertical", command=grid.yview)
            grid.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            grid.pack(fill="both", expand=True)
            grid.bind("<Double-1>", lambda e: self.buy() if self.manual and not self.app.busy else None)
            if self.tree.selection():
                grid.update_idletasks()
                index = int(self.tree.selection()[0])
                grid.yview_moveto((index // grid.cols) / max(1, (len(rows) + grid.cols - 1) // grid.cols))
        if self.shortage:
            self.tip.set(f"已定位订单所缺作物，扣除预计收成后还缺 {self.shortage} 个。")

    def buy(self):
        """按当前单价选择购买包数，按预计缺口推荐购买量。无输入，无返回值。"""
        c = self.pick()
        if not c:
            return
        n = max(1, int(c["yield"]))
        rec = min(100, max(1, (self.shortage + n - 1) // n)) if self.suggest == c["code"] else 1
        qty = simpledialog.askinteger(
            "购买种子",
            f"{c['name']}  ·  每包 {c['seedPrice']} 果果\n购买数量（包）",
            minvalue=1,
            maxvalue=100,
            initialvalue=rec,
            parent=self.root,
        )
        if qty:
            self.suggest = c["code"]
            self.transact(dict(action="BuySeeds", code=c["code"], quantity=qty))

    def choose_empty(self):
        """根据作物基础产量选取推荐空地。无输入，无返回值。"""
        record = self.pick()
        if record:
            crop = record.get("crop", record)
            if self.suggest != crop["code"]:
                self.shortage = 0
            self.suggest = crop["code"]
            self.to_plant(crop)

    def to_plant(self, crop):
        """输入 crop 为单个作物规则（产量单位为个）。按缺口推荐地块，无返回值。"""
        free = [int(p["slot"]) for p in self.s["plots"] if p["unlocked"] and not p["crop"]]
        if not free:
            self.tip.set("暂无空地。")
            return
        n = max(1, int(crop["yield"]))
        self.selected = set(free[: max(1, (self.shortage + n - 1) // n)])
        self.go("plant")

    def show_orders(self):
        """查看订单、库存进度、货款及种子奖励。无输入，无返回值。"""
        b = self.data["board"]
        plan = self.data.get("allocation")
        if plan:
            self.button("留地明细", self.open_allocation, parent=self.bottom)
            label(self.bottom, allocation_text(plan, compact=True), 13, palette.GREEN, True).pack(side="left", padx=px(7))
        self.summary.set(
            f"今日完成 {b['completedToday']}    ·    累计 {b['completedTotal']}    ·    今日可换 {b['replacementsLeft']} 次"
            f"    ·    下次刷新 {stamp(b['nextRefreshUtc'])}    ·    可获种子 {b['seedRewardsLeft']} 次"
        )
        for name, action in (
            ("接受", "AcceptOrder"),
            ("交付", "DeliverOrder"),
            ("换单", "ReplaceOrder"),
            ("放弃", "AbandonOrder"),
        ):
            self.button(name, partial(self.order, action), action == "DeliverOrder", enabled=self.manual)
        self.button("一键交付", partial(self.order, "all"), enabled=self.manual)
        self.button("历史订单", partial(self.go, "history"), side="right")
        if b["needsRefresh"]:
            self.button(
                "生成今日订单",
                partial(self.transact, dict(action="PrepareOrders")),
                True,
                side="right",
                enabled=self.manual,
            )
        self.button("去种植", partial(self.shortcut, False), parent=self.bottom, enabled=self.manual)
        self.button("去商店", partial(self.shortcut, True), parent=self.bottom, enabled=self.manual)
        rows = []
        for o in b["items"]:
            state = (
                "已完成"
                if o["completedUtc"]
                else "待接受"
                if not o["acceptedUtc"]
                else "可交付"
                if o["canDeliver"]
                else "进行中"
            )
            needs = " · ".join(f"{i['crop']['name']} {i['owned']}/{i['quantity']}" for i in o["items"])
            rows.append(
                (o, (o["customer"]["title"], needs, o["saleValue"], o["bonus"], o["experience"], state))
            )
        self.listing(
            [
                ("title", "委托", 180),
                ("need", "库存 / 需要", 280),
                ("amount", "货款", 76),
                ("reward", "加奖", 76),
                ("xp", "经验", 65),
                ("status", "状态", 96),
            ],
            rows,
            self.order_detail,
            lambda o: "success"
            if o["canDeliver"] and o["acceptedUtc"]
            else "active"
            if o["acceptedUtc"]
            else "quiet",
        )
        count = sum(1 for o in b["items"] if o["acceptedUtc"] and not o["completedUtc"] and o["canDeliver"])
        if count:
            label(self.bottom, f"● 可交付 {count} 单", 14, palette.GREEN, True).pack(side="right", padx=8)

    def open_allocation(self):
        if not self.data or "allocation" not in self.data:
            return
        if self.allocation_window is None or not self.allocation_window.winfo_exists():
            self.allocation_window = OrderDetails(self.root, self.data["allocation"], self.data["config"])
        else:
            self.allocation_window.deiconify()
            self.allocation_window.lift()
        return self.allocation_window

    def order_detail(self, event=None):
        """输入 event 为选择事件，展示订单明细与回礼概率，无返回值。"""
        o = self.pick()
        if o:
            info = "、".join(f"{i['crop']['name']} {i['owned']}/{i['quantity']}" for i in o["items"])
            self.tip.set(
                f"{o['customer']['name']}  ·  {info}  ·  种子回礼概率 {o.get('seedChancePercent',0)}%（替代加奖）"
            )

    def order(self, action):
        """输入 action 为单笔订单动作或一键交付标记。只处理已确认的订单，无返回值。"""
        if action == "all":
            self.transact(
                *(
                    dict(action="DeliverOrder", id=o["id"])
                    for o in self.data["board"]["items"]
                    if o["acceptedUtc"] and not o["completedUtc"] and o["canDeliver"]
                )
            )
        else:
            o = self.pick()
            if o:
                self.transact(dict(action=action, id=o["id"]))

    def shortcut(self, shop):
        """输入 shop 为是否前往商店的布尔标志。定位第一种有缺口的作物，无返回值。"""
        o = self.pick()
        if not o:
            return
        board = self.data["board"]
        if not o["acceptedUtc"]:
            board = {"items": [dict(o, acceptedUtc=True)]}
        short = order_shortages(board, self.s)
        crop = next((i["crop"] for i in o["items"] if short[i["crop"]["code"]]), None)
        if not crop:
            self.tip.set("当前库存和在种作物的预计收成已满足需求。")
            return
        self.suggest = crop["code"]
        self.shortage = short[self.suggest]
        self.go("shop") if shop else self.to_plant(crop)

    def show_history(self):
        """显示已交付订单的实际奖励。无输入，无返回值。"""
        self.button("返回订单板", partial(self.go, "orders"))
        self.pager(20)
        self.listing(
            [
                ("time", "交付时间", 145),
                ("order", "订单", 160),
                ("items", "交付内容", 230),
                ("amount", "货款", 75),
                ("bonus", "加奖", 75),
                ("xp", "经验", 70),
                ("seed", "种子", 110),
            ],
            [
                (
                    o,
                    (
                        stamp(o["completedUtc"]),
                        o["customer"]["title"],
                        "、".join(f"{i['crop']['name']} × {i['quantity']}" for i in o["items"]),
                        o["saleValue"],
                        o["bonus"],
                        o["experience"],
                        (o.get("rewardSeed") or {}).get("name", "—"),
                    ),
                )
                for o in self.data["page"]["items"]
            ],
        )

    def filter_visits(self):
        """在已进入的邻居地块中筛选当前可摘项。无输入，无返回值。"""
        self.neighbor_filter = not self.neighbor_filter
        self.draw()

    def show_neighbors(self):
        """展示邻居目录或某一户可见地块。无输入，无返回值。"""
        if self.owner:
            self.button("返回邻居", partial(self.go, "neighbors", self.page))
            n = self.data["neighbor"]
            if not n:
                self.tip.set("该农场已不可访问。")
                return
            self.button("偷菜", partial(self.visit, "Steal"), True, enabled=self.manual)
            self.button("全部地块" if self.neighbor_filter else "仅看可偷", self.filter_visits, side="right")
            self.button(
                "帮忙浇水", partial(self.visit, "Water"), enabled=self.manual and n["rules"]["allowNeighborWater"]
            )
            self.summary.set(
                f"{n['ownerName']}  ·  农场 {n['level']} 级    ·    拦截概率 {n['dogCatchPercent']}%"
                f"    ·    今日剩余 {max(0,int(self.s['rules']['theftDailyAttempts'])-int(self.s['dailyTheftAttempts']))} 次"
            )
            rows = []
            for p in n["plots"]:
                reason = steal_reason(n, p)
                if self.neighbor_filter and reason:
                    continue
                name = p["crop"]["name"] if p["crop"] else "—"
                protect = max(farm_time(n["protectionUntilUtc"]), farm_time(p["protectedUntilUtc"]))
                end = datetime.fromtimestamp(protect, BEIJING).strftime("%m-%d %H:%M") if protect else "—"
                rows.append(
                    (
                        p,
                        (
                            p["slot"],
                            name,
                            stamp(p["matureUtc"]),
                            end,
                            "—" if reason else p.get("stealableQuantity", "待结算"),
                            reason or "可偷菜",
                        ),
                    )
                )
            self.listing(
                [
                    ("slot", "地块", 60),
                    ("crop", "作物", 120),
                    ("time", "成熟时间", 145),
                    ("guard", "保护结束", 145),
                    ("qty", "可摘", 80),
                    ("status", "采摘资格", 230),
                ],
                rows,
                tag=lambda p: "quiet" if steal_reason(n, p) else "success",
            )
            if rows and self.manual:
                self.tip.set("选中显示「可偷菜」的地块，再点击偷菜。每次只采摘所选的一块地。")
            return
        entry = ttk.Entry(self.actions, textvariable=self.search, width=23)
        entry.pack(side="left", padx=(3, 9))
        entry.bind("<Return>", self.find)
        self.button("搜索", self.find)
        self.button("进入农场", self.enter, True)
        self.button("仅看已关注" if not self.following else "✓ 仅看已关注", self.toggle_following, self.following)
        self.pager(20)
        self.listing(
            [("name", "邻居", 210), ("level", "农场等级", 120), ("plots", "地块数", 120), ("mature", "已成熟", 120)],
            [
                (n, (n["name"], n["level"], n["plotCount"], n["matureCount"]))
                for n in self.data["page"]["items"]
            ],
        )
        self.tree.bind("<Double-1>", self.enter)
        self.tip.set("成熟地块可能仍处于保护期，进入农场后可查看实际可摘数量。")

    def toggle_following(self):
        if not self.app.busy:
            self.following = not self.following
            self.find()

    def find(self, event=None):
        """输入 event 为可选按键事件。按关键词从第一页开始查询，无返回值。"""
        self.keyword = self.search.get().strip()
        self.go("neighbors")

    def enter(self, event=None):
        """输入 event 为可选鼠标事件。打开已选邻居，无返回值。"""
        record = self.pick()
        if record:
            self.go("neighbors", self.page, record["userId"])

    def visit(self, action):
        """输入 action 为采摘或浇水动作名。选取一块地提交确认，无返回值。"""
        p = self.pick()
        if p:
            self.transact(dict(action=action, owner=self.owner, slots=[int(p["slot"])]))

    def show_breeding(self):
        """只使用库存中的实时批次报价。种子被占用时，显示锁定报价和站点时间。"""
        room, rules = self.s.get("breedingRoom"), self.s["rules"]
        self.button("育种记录", partial(self.go, "breeding_logs"), side="right")
        if not room:
            label(self.content, "此站点暂未提供育种室。", 16, palette.SUB).pack(pady=px(36))
            return
        job = room.get("job")
        if job:
            quote = job["quote"]
            self.collect = self.button("领取成果", partial(self.transact, dict(action="CollectBreeding", id=job["id"])),
                                       True, enabled=False)
            label(self.actions, f"已付 {quote['fee']} 果果    ·    额外获得 1 颗的概率 {quote['successPercent']}%",
                  14, palette.SUB).pack(side="left", padx=px(12))
            body = tk.Frame(self.content, bg=palette.PAPER)
            body.place(relx=.5, rely=.48, relwidth=.74, anchor="center")
            title = label(body, job["crop"]["name"] + "   × 1", 22, palette.GREEN, True, compound="left", padx=px(8))
            def paint():
                art = thumbnail(CROPS.get(job["crop"].get("code")), px(58), px(42))
                title.icon = ImageTk.PhotoImage(art, master=title)
                title.configure(image=title.icon)
            on_scale(title, paint)
            title.pack()
            self.breed_status = label(body, size=16, bold=True)
            self.breed_status.pack(pady=px(8))
            self.progress = ttk.Progressbar(body, maximum=100)
            self.progress.pack(fill="x", pady=px(5))
            label(body, f"开始 {stamp(job['startedUtc'])}    ·    可领取 {stamp(job['readyUtc'])}    ·    领取时归还原种",
                  13, palette.SUB).pack(pady=px(6))
            self.breeding_progress()
            return
        unlocked = room["unlocked"]
        if unlocked:
            self.breed_button = self.button("开始育种", self.start_breeding, True, enabled=False)
        else:
            fee = int(rules["breedingUnlockPrice"])
            self.button(f"永久解锁 · {fee} 果果", partial(self.transact, dict(action="UnlockBreeding")), True,
                        enabled=self.manual and rules["purchasesEnabled"] and int(self.s["balance"]) >= fee)
        label(self.actions, "每次培育 1 颗，领取时归还原种，成功额外获得同品种种子 1 颗。", 13, palette.SUB).pack(
            side="left", padx=px(8))
        rows = []
        for seed in self.data["seeds"]:
            q = seed.get("breeding")
            if not q or seed["tutorial"] or int(seed["quantity"]) < 1:
                continue
            crop = seed["crop"]
            source = "商城赠种" if crop.get("shopGift") else "订单奖励" if crop.get("orderOnly") else "普通"
            rows.append((seed, (crop["name"], source, seed["quantity"], f"{q['fee']} 果果",
                                duration_text(q["durationSeconds"]), f"{q['successPercent']}%")))
        self.listing([("crop", "品种", 155), ("type", "类型", 115), ("available", "可用种子", 95),
                      ("fee", "单次费用", 108), ("time", "育种耗时", 118), ("chance", "成功率", 90)],
                     rows, self.select_breeding)
        if rows:
            self.tree.selection_set("0")
            self.select_breeding()
        else:
            self.tip.set("仓库暂无可培育的种子。新手种子不能育种。")

    def select_breeding(self, event=None):
        seed = self.pick()
        if not seed:
            return
        q, room = seed["breeding"], self.s["breedingRoom"]
        price = q["fee"] if room["unlocked"] else self.s["rules"]["breedingUnlockPrice"]
        if self.data["pending"]:
            self.tip.set("请先核对上次农场操作。")
        elif self.data["active"]:
            self.tip.set("已开启托管，暂停全部后可手动育种。")
        elif not self.manual:
            self.tip.set("站点已暂停农场操作。")
        elif not self.s["rules"]["purchasesEnabled"]:
            self.tip.set("站点已暂停解锁和开始育种。")
        elif int(self.s["balance"]) < int(price):
            self.tip.set("果果不足。请核对当前余额。")
        elif not room["unlocked"]:
            self.tip.set("解锁后可从下列库存批次中选择原种。")
        elif str(q["version"]) != str(self.s["version"]):
            self.tip.set("批次报价已变化，请刷新农场。")
        else:
            basis = "最高收成总价" if q.get("usesHarvestValue") else "种子价格"
            self.tip.set(f"{seed['crop']['name']} · 按{basis} {q['basisPrice']} 果果计费 · "
                         f"预计余额 {int(self.s['balance']) - int(price)} 果果")
        if room["unlocked"]:
            self.breed_button.allowed = (self.manual and self.s["rules"]["purchasesEnabled"]
                                         and int(self.s["balance"]) >= int(price)
                                         and str(q["version"]) == str(self.s["version"]))
            self.update_buttons()

    def start_breeding(self):
        seed = self.pick()
        if seed:
            self.transact(dict(action="StartBreeding", id=seed["id"]))

    def breeding_progress(self):
        job = self.s["breedingRoom"]["job"]
        start, ready = farm_time(job["startedUtc"]), farm_time(job["readyUtc"])
        now = farm_time(self.s["serverUtc"]) + monotonic() - self.received
        remaining = max(0, ready - now)
        self.progress.configure(value=max(0, 100 * (1 - remaining / max(1, ready - start))))
        self.breed_status.configure(text="培育完成，可以领取" if not remaining else
                                    "距领取还有 " + duration_text(ceil(remaining)))
        self.collect.allowed = self.manual and not remaining
        self.update_buttons()

    def show_breeding_logs(self):
        self.button("返回育种室", partial(self.go, "breeding"))
        label(self.actions, "仅显示当前农场记录页中的育种操作", 13, palette.SUB).pack(side="left", padx=px(10))
        self.show_logs()

    def show_logs(self):
        """分页查看当前账号的服务端操作记录。无输入，无返回值。"""
        if self.section == "logs":
            for key, title in LOG_CATEGORIES.items():
                self.button(title, partial(self.filter_logs, key), self.log_category == key)
        self.pager(30)
        items = self.data["page"]["items"]
        if self.section == "breeding_logs":
            items = [r for r in items if "breed" in r["kind"].lower() or "育种" in r["kind"] + r["text"]]
        self.listing(
            [("date", "北京时间", 150), ("type", "类别", 150), ("text", "操作内容", 565)],
            [(r, (stamp(r["createdUtc"]), "黄金收获" if r["kind"] == "golden" else r["kind"], r["text"])) for r in items],
        )
        self.tree.bind("<<TreeviewSelect>>", self.log_detail)
        if self.section == "logs" and self.log_category == "golden":
            self.golden_log_tools(items)

    def filter_logs(self, category):
        if not self.app.busy and (category != self.log_category or self.section != "logs"):
            self.log_category = category
            self.go("logs")

    def log_detail(self, event):
        """输入 event 为行选择事件。显示完整记录，无返回值。"""
        record = self.pick()
        if record:
            self.tip.set(record["text"])
