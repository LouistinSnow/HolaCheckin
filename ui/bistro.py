"""果果小馆页面和逐桌交互。只在确认操作时把编号、备料方案或真实控火帧交给工作线程。"""
from datetime import datetime
from functools import partial
import sqlite3
from time import monotonic, time
import tkinter as tk

from core import notifications
from core.bistro_rules import STATES, can_supply, dishes, guest, quality, quote, rare, script, summarize
from core.bistro_store import binding, is_active, local_state
from core.settings import BEIJING, CheckinError, token_for
from ui.bistro_art import PLATES, picture, portrait, postcard
from ui.bistro_pages import BistroPages
from ui.bistro_settings import bind_explanation
from ui.bistro_stove import Stove
from ui.dpi import px
from ui.notices import show_details
from ui.scenery import PageBanner
from ui.theme import Action, label, panel, palette, toggle_switch

NAV = {"today": "今日营业", "recipes": "菜谱图鉴", "stock": "食材管理", "album": "稀客手帐",
       "stats": "营业统计", "history": "操作记录"}


class BistroPanel(BistroPages):
    def __init__(self, app, parent):
        self.app, self.root = app, app.root
        self.buttons, self.window = [], None
        self.banner = PageBanner(parent, "bistro")
        self.banner.pack(fill="x", pady=(0, 10))
        frame = self.banner.content
        self.head = tk.Frame(frame, bg=self.banner.base)
        self.head.pack(anchor="w")
        self.title = label(self.head, "果果小馆", 24, "white", True, self.banner.base)
        self.title.pack(side="left")
        self.badge = label(self.head, "", 13, "#caeedb", bg=self.banner.base, cursor="hand2")
        self.badge.bind("<Button-1>", self.details)
        self.badge.pack(side="left", padx=px(14))
        self.tools = tk.Frame(frame, bg=self.banner.base)
        self.tools.pack(anchor="w", pady=(px(8), 0))
        body = panel(parent, 12)
        body.shell.pack(fill="both", expand=True)
        self.nav = tk.Frame(body, bg=palette.PAPER)
        self.nav.pack(fill="x")
        self.summary = label(body, "", 13, palette.SUB)
        self.summary.pack(fill="x", pady=(px(7), px(5)))
        self.tip = label(body, "", 13, palette.SUB)
        self.tip.pack(side="bottom", fill="x", pady=(px(5), 0))
        self.actions = tk.Frame(body, bg=palette.PAPER)
        self.actions.pack(fill="x", pady=(0, px(7)))
        self.content = tk.Frame(body, bg=palette.PAPER)
        self.content.pack(fill="both", expand=True)
        # 列表和卡片切换时始终按可用空间布局，避免 Tk 等待一次不会发生的窗口缩放。
        self.content.pack_propagate(False)
        self.content.grid_propagate(False)
        self.clear()

    def clear(self):
        self.close_dialog()
        self.data = self.home = None
        self.menu = {}
        self.page, self.section, self.period = 0, "today", 1
        self.filter, self.term, self.sort = "全部菜品", "", "菜谱顺序"
        self.last_event, self.last_check, self.retry, self.waiting = time(), 0, 0, False
        self.draw()

    def close_dialog(self):
        if self.window and self.window.winfo_exists():
            self.window.destroy()
        self.window = None

    def dialog(self, title):
        self.close_dialog()
        win = self.window = tk.Toplevel(self.root, bg=palette.PAPER, padx=px(20), pady=px(17))
        win.title("果果小馆 · " + title)
        win.transient(self.root)
        win.resizable(False, False)
        win.bind("<Escape>", lambda _: win.destroy())
        win.grab_set()
        return win

    def button(self, parent, name, fn, primary=False, side="left"):
        b = self.app.button(parent, name, fn, primary)
        if parent == self.tools:
            b.configure(border_width=0, fg_color="#d8f3e6" if primary else "#36614e",
                        text_color="#164533" if primary else "white", hover_color="#b6ebd0" if primary else "#427462")
        b.pack(side=side, padx=3)
        self.buttons.append(b)
        return b

    def open(self):
        if self.app.busy:
            self.waiting = True
        elif not self.app.origin:
            self.tip.configure(text="设置 Hola 站点后即可读取小馆。")
        elif not token_for(self.app.origin):
            self.tip.configure(text="请配置具有 bistro 读取权限的个人令牌。")
        else:
            self.refresh()

    def refresh(self):
        self.waiting = False
        self.app.invoke("bistro-view")

    def invoke(self, command, **fields):
        if self.data and not self.app.busy:
            self.app.invoke(command, account=self.data["account"], **fields)

    def tick(self):
        if self.app.active_kind() == "bistro" and self.waiting and not self.app.busy:
            self.waiting = False
            self.open()
            return
        if self.last_check > monotonic() or not self.app.origin:
            return
        self.last_check = monotonic() + 6
        try:
            key = binding()
            update, event = local_state(key, self.last_event)
            if event:
                self.last_event, message, kind = event
                alerts = self.app.messaging.alerts
                if not notifications.silenced(alerts.settings):
                    title = {"rare": "稀客来访", "daily": "今日营业完成", "error": "托管提醒"}[kind]
                    alerts.activity("小馆 · " + title, message if alerts.settings["preview"] else "请打开小馆查看详情",
                                    lambda: self.app.tabs.select(7))
            if (self.data and self.app.active_kind() == "bistro" and not self.app.busy and monotonic() > self.retry
                    and not (self.window and self.window.winfo_exists())):
                day = datetime.fromtimestamp(self.server_time(), BEIJING).date().isoformat()
                if update != self.data["updated"] or day != self.home["day"]:
                    self.refresh()
        except (KeyError, sqlite3.Error, OSError, TypeError, ValueError):
            return

    def failed(self, command, message):
        self.retry = monotonic() + 120
        self.tip.configure(text=message)
        if command == "bistro-view" and not self.data:
            try:
                key = binding()
                if is_active(key) and not any(b.cget("text") == "暂停托管" for b in self.buttons):
                    self.button(self.tools, "暂停托管", lambda: self.app.invoke("bistro-pause", account=key), True)
            except (OSError, sqlite3.Error):
                pass
        if command in ("bistro-action", "bistro-once", "bistro-reconcile") and self.data:
            self.waiting = True

    def server_time(self):
        return datetime.fromisoformat(self.home["serverUtc"]).timestamp() + time() - self.data["received"]

    def render(self, command, result):
        if result.get("paused"):
            if not self.data:
                self.draw()
                self.tip.configure(text="小馆托管已暂停。")
                self.app.notice.set("小馆托管已暂停。")
                return
            self.data.update(active=False, status="小馆托管已暂停。")
        else:
            if binding() != result["account"]:
                self.clear()
                return
            self.data, self.home = result, result["home"]
            self.menu = dishes(self.home)
            self.app.show_balance(self.home.get("balance"))
            self.retry = 0
        self.draw()
        self.app.notice.set(self.data["status"] or "已读取果果小馆。")
        if command in ("bistro-action", "bistro-reconcile", "bistro-once"):
            self.app.farm.last_refresh = 0
            self.app.fishing.last_refresh = 0
            self.app.farm.bistro_changed = True
            if self.app.active_kind() == "fishing":
                self.app.fishing.open()
            if self.app.active_kind() == "bistro":
                cooking = next((t for t in self.home["tickets"] if t["status"] == "cooking"), None)
                if cooking and command != "bistro-once" and not self.data["pending"]:
                    self.stove(cooking)

    def switch(self, name):
        self.page, self.section = 0, name
        self.draw()

    def draw(self):
        for button in self.buttons:
            if button in self.app.action_buttons:
                self.app.action_buttons.remove(button)
        self.buttons.clear()
        for f in (self.tools, self.nav, self.actions, self.content):
            for w in f.winfo_children():
                w.destroy()
        for i in range(2):
            self.content.rowconfigure(i, weight=0, uniform="")
        self.summary.configure(text="")
        self.tip.configure(text="")
        if not self.data:
            self.title.configure(text="果果小馆")
            self.badge.configure(text="尚未加载")
            label(self.content, "查看今日来客、菜谱和小馆收益", 18, bold=True).pack(pady=(px(62), px(14)))
            self.button(self.content, "刷新小馆", self.open, True, "top")
            self.button(self.tools, "设置站点", self.app.edit_origin)
            self.button(self.tools, "设置令牌", self.app.edit_token)
            return
        active, skill = self.data["active"], self.home["skill"]
        self.title.configure(text=f"果果小馆   厨艺 Lv. {skill['level']}")
        self.badge.configure(text="● 自动托管中 · 详情" if active else "● 手动营业 · 详情")
        if self.data["pending"]:
            self.button(self.tools, "核对操作", self.reconcile, True)
        else:
            self.button(self.tools, "立即营业", self.once)
        if active:
            self.button(self.tools, "暂停托管", lambda: self.invoke("bistro-pause"), True)
        self.button(self.tools, "托管设置", self.settings, not active)
        self.button(self.tools, "刷新", self.refresh)
        for key, name in NAV.items():
            self.button(self.nav, name, partial(self.switch, key), key == self.section)
        self.tip.configure(text=self.data["status"] or "点客人卡片上的「听客点菜」开始招待。")
        if self.data["pending"]:
            self.tip.configure(text="上一笔操作还在等待核对，请点击上方「核对操作」。")
        getattr(self, self.section)()

    def question(self, title, message):
        return not self.app.busy and self.app.dialog.askyesno(title, message, parent=self.root)

    def details(self, *_):
        if self.data:
            d, cfg = self.data, self.data["config"]
            next_at = datetime.fromtimestamp(d["next"], BEIJING).strftime("%m-%d %H:%M") if d["next"] else "等待下一轮"
            text = ["已开启自动托管" if d["active"] else "手动营业", d["status"], cfg["strategy"],
                    f"托管每日进货上限 {cfg['cap']} 果果，单桌至少净赚 {cfg['minimum']} 果果。",
                    "预计复查　" + next_at if d["active"] else "", "最近操作"]
            show_details(self.root, "营业详情", "\n".join(text + [msg for _, msg in d["logs"][:10]]))

    def once(self):
        cfg = self.data["config"]
        if self.question("立即营业", f"按「{cfg['strategy']}」逐桌稳火，处理所有符合条件的客单？\n"
                         f"每日进货上限 {cfg['cap']} 果果，最低净收益 {cfg['minimum']} 果果。\n"
                         "会消耗可用食材并结算，遇到手动下厨的客单将停止。"):
            self.invoke("bistro-once", config=cfg, day=self.home["day"])

    def reconcile(self):
        p = self.data["pending"]
        win = self.dialog("核对操作")
        action = {"Cook": "手动下厨", "Serve": "上菜", "Meet": "登记来访", "Steady": "稳火慢做"}
        label(win, f"{p['guest']}　{action[p['body']['action']]}　{p['day']}", 17, bold=True).pack(anchor="w")
        text = ("刷新仅核对站点状态。原请求重试会先核对客单，只有当天的原报价仍然有效时才使用原编号重新提交。"
                "请先确认没有在网页重复操作。")
        if self.data["active"]:
            text += "如需放弃重试，请先暂停托管。"
        label(win, text, 14, palette.SUB, wraplength=px(455), justify="left").pack(pady=px(15))

        def choose(command):
            if command == "bistro-discard" and not self.app.dialog.askyesno("放弃重试",
                    "已核实站点记录？只清除本机待核对请求，无法撤销扣款或返还食材。", parent=win):
                return
            win.destroy()
            if command == "bistro-view":
                self.refresh()
            else:
                self.invoke(command, operation=p["body"]["operationId"])

        if not self.data["active"]:
            Action(win, "放弃重试", partial(choose, "bistro-discard")).pack(side="left")
        Action(win, "只刷新核对", partial(choose, "bistro-view"), True).pack(side="right")
        if p["day"] == self.home["day"]:
            Action(win, "原请求重试", partial(choose, "bistro-reconcile")).pack(side="right", padx=7)

    def perform(self, action, t, **fields):
        self.invoke("bistro-action", action=action, target=t["id"], **fields)

    def pager(self, items, size):
        pages = max(1, (len(items)+size-1)//size)
        self.page = min(self.page, pages-1)
        if pages > 1:
            def turn(delta):
                self.page += delta
                self.draw()
            if self.page+1 < pages:
                self.button(self.actions, "下页", lambda: turn(1), side="right")
            label(self.actions, f"{self.page+1} / {pages}", 13, palette.SUB).pack(side="right", padx=5)
            if self.page:
                self.button(self.actions, "上页", lambda: turn(-1), side="right")
        return items[self.page*size:(self.page+1)*size]

    def today(self):
        h, sk = self.home, self.home["skill"]
        total = summarize(self.data["rows"], h["day"])
        done = sum(t["status"] == "served" for t in h["tickets"])
        level = f"升级还需 {sk['untilNext']} 桌" if sk["untilNext"] is not None else "厨艺已满级"
        self.summary.configure(text=f"{h['day']}    ·    已招待 {done} / {len(h['tickets'])} 桌    ·    "
                              f"今日到账 {total['cash']} 果果    ·    累计 {sk['served']} 桌    ·    {level}"
                              f"    ·    绿区 {sk['bandPercent']}%")
        self.button(self.actions, "分享战报", self.share_day)
        if h["openingGift"]:
            label(self.actions, "首桌赠送食材", 13, palette.GOLD, True).pack(side="left", padx=9)
        if not h["tickets"]:
            label(self.content, "暂时没有来客", 17, palette.SUB).pack(pady=px(44))
            return
        for i in range(3):
            self.content.columnconfigure(i, weight=1, uniform="tables")
        self.content.rowconfigure(0, weight=1)
        for index, t in enumerate(self.pager(h["tickets"], 3)):
            self.card(t, index)

    def card(self, t, idx):
        special = rare(self.home, t)
        clr = palette.GOLD if special else palette.GREEN
        box = panel(self.content, pad=6)
        box.shell.configure(bg_color=palette.PAPER, border_color=palette.GOLD if special else palette.BORDER,
                            width=1, height=1)
        box.shell.grid(row=0, column=idx, sticky="nsew", padx=3)
        box.shell.pack_propagate(False)
        box.grid_columnconfigure(0, weight=1)
        box.grid_rowconfigure(1, weight=1)
        row = tk.Frame(box, bg=palette.GOLD_BG if special else palette.SOFT, padx=px(8), pady=px(4))
        row.grid(row=0, column=0, sticky="ew")
        label(row, f"第 {self.page*3+idx+1} 桌" + ("  ★ 稀客" if special else ""), 13, clr, True,
              row.cget("bg")).pack(side="left")
        label(row, STATES[t["status"]], 13, clr, bg=row.cget("bg")).pack(side="right")
        content = tk.Frame(box, bg=palette.PAPER)
        content.grid(row=1, column=0)
        header = tk.Frame(content, bg=palette.PAPER)
        header.pack(pady=(px(4), 0))
        picture(header, portrait(t["guest"], special), 76).pack(side="left")
        label(header, "·", 17, palette.DIM).pack(side="left", padx=px(6))
        picture(header, PLATES.get(t["dish"]), 76).pack(side="left")
        label(content, guest(t) + "   " + t.get("mood", ""), 15, bold=True).pack()
        dish = self.menu.get(t["dish"], {})
        detail = dish.get("name", t["dish"]) + "   ·   " + str(dish.get("price", t["price"])) + " 果果"
        if t["status"] == "served":
            detail = f"{dish.get('name', t['dish'])}   ·   {quality(t)}" + (" · 趁热" if t["hot"] else "")
        label(content, detail, 13, palette.SUB).pack()
        buttons = tk.Frame(box, bg=palette.PAPER)
        buttons.grid(row=2, column=0, pady=px(8))
        if t["status"] == "served":
            self.button(buttons, "查看评价", partial(self.review, t))
            self.button(buttons, "分享菜品", partial(self.share_meal, t))
        elif self.data["pending"]:
            self.button(buttons, "核对操作", self.reconcile)
        elif t["status"] == "cooking":
            self.button(buttons, "继续控火与上菜", partial(self.stove, t), True)
        elif special and not self.home.get("rareRegistered"):
            self.button(buttons, "登记来访", partial(self.meet, t), True)
            self.button(buttons, "备料", partial(self.prepare, t))
        else:
            self.button(buttons, "听客点菜", partial(self.guess, t))
            self.button(buttons, "备料下厨", partial(self.prepare, t), True)

    def meet(self, t):
        if self.question("招呼稀客", f"登记 {guest(t)} 今日到店？本次不会消耗食材。"):
            self.perform("Meet", t)

    def guess(self, t):
        win = self.dialog("听客点菜")
        data = script(self.home, t)
        order, voice = data.get("order") or {}, data.get("voice") or {}
        dish = self.menu[t["dish"]]
        picture(win, portrait(t["guest"], rare(self.home, t)), 96).pack()
        label(win, guest(t) + "　" + t["mood"], 18, bold=True).pack()
        clues = order.get("opening") or ["猜猜我想吃哪道菜？"]
        words = [clues[int(t["line"] or 0) % len(clues)]] + (voice.get("exchanges") or [])
        if voice.get("reunion") and any(m["guest"] == t["guest"] and m["metOn"] != self.home["day"]
                                       for m in self.home["memories"]):
            words.insert(0, voice["reunion"])
        speech = label(win, words[0], 15, palette.GREEN, wraplength=px(480), justify="left")
        speech.pack(pady=px(12))
        position = misses = 0

        def more():
            nonlocal position
            position = (position+1) % len(words)
            speech.configure(text=words[position])

        def check(d):
            nonlocal misses
            if d == dish:
                self.prepare(t)
                return
            errors = voice.get("wrong") or ["再想想。"]
            text = errors[misses % len(errors)].replace("{guess}", d["name"])
            clue = order.get("clue", "").replace("{price}", str(dish["price"]))
            misses += 1
            if misses > 1:
                clue = voice.get("hint", "我想吃#。").replace("#", dish["name"])
            speech.configure(text=text + "\n" + clue)

        choices = [d for d in self.menu.values() if d != dish][:2]
        choices.insert(sum(map(ord, t["id"])) % 3, dish)
        row = tk.Frame(win, bg=palette.PAPER)
        row.pack()
        for d in choices:
            cell = tk.Frame(row, bg=palette.PAPER)
            cell.pack(side="left", padx=5)
            picture(cell, PLATES.get(d["code"]), 91).pack()
            Action(cell, d["name"], partial(check, d), width=152).pack()
        Action(win, "再听一句", more).pack(pady=(px(15), 0))

    def prepare(self, t):
        cfg = self.data["config"]
        try:
            initial = quote(self.home, t, cfg)
        except CheckinError as exc:
            self.tip.configure(text=str(exc))
            return
        dish = self.menu[t["dish"]]
        win = self.dialog("确认备料")
        picture(win, PLATES.get(t["dish"]), 122).pack()
        label(win, f"{guest(t)}  ·  {dish['name']}", 18, bold=True).pack()
        voice = script(self.home, t).get("voice") or {}
        label(win, voice.get("confirmed") or "选择食材和烹饪方式", 13, palette.SUB,
              wraplength=px(455)).pack(pady=(3, px(8)))
        checks = {}

        def current():
            return quote(self.home, t, cfg, [k for k, var in checks.items() if var.get()])

        def update(*_):
            q = current()
            cost.configure(text="\n".join(q["lines"]) +
                           f"\n\n菜金 {q['price']}　进货 {q['cost']}　自备价值 {q['own']}\n"
                           f"预计净收益 {q['net']} 果果（未计小费）")

        default_tip = "确认后会消耗所选食材。稳火直接结算，手动下厨需控火后另行上菜。"
        tip = label(win, default_tip, 12, palette.SUB, wraplength=px(420), justify="left")
        for item in dish["ingredients"]:
            code = item["code"]
            if not initial["gift"] and can_supply(item, cfg):
                var = checks[code] = tk.BooleanVar(win, code in initial["selected"])
                switch = toggle_switch(win, var, f"自备{item['name']}　可用 {item['available']} 份，进货价 {item['marketPrice']}")
                switch.configure(command=update)
                switch.pack(anchor="w", pady=px(4))
                explanation = f"开启后从{item['source']}使用 1 份{item['name']}。关闭后改为进货，花费 {item['marketPrice']} 果果。"
                bind_explanation(switch, partial(tip.configure, text=explanation), partial(tip.configure, text=default_tip))
        cost = label(win, "", 14, palette.GREEN, bg=palette.SOFT, padx=px(18), pady=px(10), justify="left")
        cost.pack(fill="x", pady=px(9))
        update()
        tip.pack(fill="x")
        row = tk.Frame(win, bg=palette.PAPER)
        row.pack(pady=(px(14), 0))

        def submit(action):
            q = current()
            win.destroy()
            self.perform(action, t, proposal=q)

        for name, action in (("确认稳火慢做", "Steady"), ("确认手动下厨", "Cook")):
            Action(row, name, partial(submit, action), action == "Cook").pack(side="left", padx=4)

    def stove(self, t):
        try:
            Stove(self, t)
        except (CheckinError, KeyError, TypeError, ValueError) as exc:
            self.tip.configure(text=str(exc))

    def review(self, t):
        data = script(self.home, t)
        order, voice = data.get("order") or {}, data.get("voice") or {}
        comment = voice.get({"家常": "ordinary", "可口": "good", "绝佳": "great"}.get(quality(t), ""))
        lines = [self.menu[t["dish"]]["name"] + " · " + quality(t), "趁热上菜" if t["hot"] else voice.get("late"),
                 comment, order.get("advice" if quality(t) == "家常" else "flavor"), voice.get("farewell"),
                 f"菜金 {t['price']}　进货 {t['cost']}　自备价值 {t['ownValue']}　小费 {t['tip']}"]
        show_details(self.root, guest(t) + " · 评价", "\n\n".join(filter(None, lines)))

    def share(self, title, lines, art):
        self.app.messaging.navigate(postcard(title, lines, art))

    def share_meal(self, t):
        self.share(self.menu[t["dish"]]["name"], [guest(t) + " · " + quality(t), "趁热上菜" if t["hot"] else "已上菜",
                   f"菜金 {t['price']} 果果  ·  小费 {t['tip']} 果果"], PLATES.get(t["dish"]))

    def share_day(self):
        total = summarize(self.data["rows"], self.home["day"])
        art = next((PLATES.get(r["dish"]) for r in self.home["tickets"] if r["status"] == "served"), PLATES["soup"])
        self.share("小馆营业战报", [self.home["day"], f"完成 {total['served']} 桌  ·  趁热上菜 {total['hot']} 桌",
                   f"到账 {total['cash']} 果果  ·  净收益 {total['net']} 果果"], art)
