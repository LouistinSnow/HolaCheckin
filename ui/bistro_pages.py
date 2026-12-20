"""小馆图鉴、经营账本与托管设置。展示和筛选均使用已加载的快照。"""
from datetime import datetime
from functools import partial
import tkinter as tk
from tkinter import ttk
import customtkinter as ctk

from core.bistro_rules import can_supply, guest, ingredients, need, summarize
from core.settings import BEIJING
from ui.bistro_art import PLATES, picture, portrait
from ui.atlas_art import CROPS, FISH
from ui.dpi import font, px
from ui.notices import show_details
from ui.theme import Action, label, palette, panel, table
from ui.bistro_settings import BistroSettings


def filter_field(parent, current, width, values=None):
    """圆角外框内保留系统输入、方向键选择和中文输入法。"""
    box = ctk.CTkFrame(parent, corner_radius=9, border_width=1, border_color=palette.BORDER,
                       bg_color=palette.PAPER, fg_color=palette.PAPER, width=1, height=1)
    box.pack(side="left", padx=4)
    if values:
        field = ttk.Combobox(box, values=values, state="readonly", font=font(parent, 13),
                             style="Bistro.TCombobox", width=width)
        field.set(current)
    else:
        field = ttk.Entry(box, font=font(parent), style="Bistro.TEntry", width=width)
        field.insert(0, current)
    field.pack(padx=px(7), pady=px(4))
    field.bind("<FocusIn>", lambda _: box.configure(border_color=palette.GREEN), add="+")
    field.bind("<FocusOut>", lambda _: box.configure(border_color=palette.BORDER), add="+")
    return field


class BistroPages:
    def recipes(self):
        unlocked = set(self.home["unlocked"])
        self.summary.configure(text=f"已解锁 {len(unlocked)} / {len(self.menu)} 道    ·    做出可口或绝佳品质即可解锁"
                               "    ·    基础利润按全部市场进货计算")
        state = filter_field(self.actions, self.filter, 10, ["全部菜品", "已解锁", "未解锁"])
        order = filter_field(self.actions, self.sort, 13, ["菜谱顺序", "利润从高到低", "售价从高到低"])
        label(self.actions, "菜名或食材", 13, palette.SUB).pack(side="left", padx=px(4))
        keyword = filter_field(self.actions, self.term, 15)

        def apply(*_):
            self.filter, self.term, self.sort = state.get(), keyword.get().strip(), order.get()
            self.switch("recipes")

        state.bind("<<ComboboxSelected>>", apply)
        order.bind("<<ComboboxSelected>>", apply)
        keyword.bind("<Return>", apply)
        self.button(self.actions, "查找", apply, True)
        self.button(self.actions, "分享进度", self.share_progress)
        rows = [d for d in self.menu.values() if (self.filter == "全部菜品" or
                (d["code"] in unlocked) == (self.filter == "已解锁"))
                and self.term.casefold() in " ".join([d["name"], d["code"]] +
                    [i["name"] for i in d["ingredients"]]).casefold()]
        if self.sort != "菜谱顺序":
            rows.sort(key=lambda d: -int(d["margin" if self.sort.startswith("利润") else "price"]))
        self.tip.configure(text="点击菜品可查看配方和库存。" if rows else "没有匹配的菜品，请修改筛选条件。")
        for i, d in enumerate(self.pager(rows, 6)):
            box = self.cell(i)
            left = picture(box, PLATES.get(d["code"]), 77)
            left.pack(side="left", padx=px(6))
            text = tk.Frame(box, bg=palette.PAPER)
            text.pack(side="left", expand=True, fill="x")
            lines = [(d["name"], palette.INK), (" · ".join(it["name"] for it in d["ingredients"]), palette.SUB),
                     (f"售价 {d['price']}　利润 {d['margin']}", palette.GOLD),
                     ("已解锁", palette.GREEN) if d["code"] in unlocked else ("尚未解锁", palette.SUB)]
            for j, (line, color) in enumerate(lines):
                label(text, line, 15 if j == 0 else 12, color, not j).pack(anchor="w")
            for w in [box, left, text, *text.winfo_children()]:
                w.configure(cursor="hand2")
                w.bind("<Button-1>", lambda e, dish=d: self.recipe(dish))

    def cell(self, index):
        row, col = divmod(index, 3)
        self.content.columnconfigure(col, weight=1, uniform="tables")
        self.content.rowconfigure(row, weight=1, uniform="cards")
        box = panel(self.content, pad=4)
        box.shell.configure(bg_color=palette.PAPER, corner_radius=10, width=1, height=1)
        box.shell.grid(row=row, column=col, sticky="nsew", padx=3, pady=3)
        box.shell.pack_propagate(False)
        return box

    def recipe(self, dish):
        w = self.dialog("菜谱详情")
        picture(w, PLATES.get(dish["code"]), 180).pack()
        label(w, dish["name"], 20, bold=True).pack()
        label(w, f"菜金 {dish['price']} 果果　·　基础利润 {dish['margin']} 果果", 14, palette.GREEN).pack(pady=8)
        for item in dish["ingredients"]:
            row = tk.Frame(w, bg=palette.PAPER)
            row.pack(fill="x")
            picture(row, (FISH if item["source"] == "鱼篓" else CROPS).get(item["code"]), 48).pack(side="left")
            label(row, f"{item['name']}　{item['source']}可用 {item['available']} 份　·　进货 {item['marketPrice']} 果果",
                  14).pack(side="left", padx=8)
        Action(w, "关闭", w.destroy).pack(pady=6)

    def share_progress(self):
        sk, unlocked = self.home["skill"], self.home["unlocked"]
        self.share("小馆厨艺手记", [f"厨艺 Lv. {sk['level']}  ·  已招待 {sk['served']} 桌",
                   f"解锁菜谱 {len(unlocked)} / {len(self.menu)}", self.home["day"]],
                   PLATES.get(unlocked[-1] if unlocked else "tart"))

    def stock(self):
        cfg = self.data["config"]
        demand = need(self.home)
        items = ingredients(self.home)
        self.summary.configure(text="每道菜每种食材使用 1 份    ·    可用量已扣除站点预留、锁定和价格不合适的批次")
        self.button(self.actions, "食材保护", partial(self.settings, True), True)
        self.button(self.actions, "前往仓库", self.go_farm)
        self.button(self.actions, "前往鱼篓", self.go_fish)
        self.button(self.actions, "查看用途", self.uses)
        self.stock_rows = sorted(items.values(), key=lambda i: (-demand[i["code"]], i["source"]))
        self.stock_table = tree = table(self.content, [
            ("name", "食材", 94), ("source", "来源", 65), ("need", "待客需要", 85), ("stock", "可用", 65),
            ("hold", "保留", 60), ("miss", "缺口", 55), ("price", "进货价", 71), ("value", "直接售价", 85),
            ("action", "备料建议", 116)])
        for n, item in enumerate(self.stock_rows):
            code = item["code"]
            keep = cfg["keep"].get(code, 0)
            available = int(item["available"])
            gap = max(0, demand[code]-max(0, available-keep))
            advice = ("禁止自备" if code in cfg["exclude"] else "全部采购" if cfg["strategy"] == "全部采购" else
                      "可自备" if can_supply(item, cfg) else "市场进货")
            tree.insert("", "end", iid=str(n), values=(item["name"], item["source"], demand[code], available,
                        keep, gap, item["marketPrice"], item["saleValue"] if item["saleValue"] is not None else "—", advice),
                        tags=("warn",) if gap else ("stripe",) if n % 2 else ())
        tree.bind("<Double-1>", self.uses)
        self.tip.configure(text="缺口按待客配方和保留量估算，未抵扣赠料。双击查看对应菜谱和补货建议。")

    def go_farm(self):
        self.app.farm.go("inventory")
        self.app.tabs.select(2)

    def go_fish(self):
        fish = self.app.fishing
        if fish.future:
            fish.future.cancel()
            fish.future = None
        fish.refresh("inventory", 1)
        self.app.tabs.select(4)

    def uses(self, *_):
        choice = self.stock_table.selection()
        if not choice:
            self.tip.configure(text="请先选择一种食材。")
            return
        item = self.stock_rows[int(choice[0])]
        code = item["code"]
        names = [d["name"] for d in self.menu.values() if any(i["code"] == code for i in d["ingredients"])]
        info = ["可以制作　" + "、".join(names)]
        if item["source"] == "鱼篓":
            home = (self.app.fishing.data or {}).get("snapshot", {})
            region = {r["region"]["code"]: r["region"]["name"] for r in home.get("regions", [])}
            zones = {region.get(f["region"], f["region"]) for f in home.get("rules", {}).get("fish", [])
                     if f["code"] == code}
            info.append("推荐水域　" + "、".join(zones) if zones else "请先加载果果渔场，再查看鱼种所在水域。")
        else:
            gap = max(0, need(self.home)[code] - max(0, int(item["available"])-self.data["config"]["keep"].get(code, 0)))
            info.append(f"建议补种可收获至少 {gap} 个{item['name']}的地块。" if gap else "当前配方暂无种植缺口。")
        show_details(self.root, item["name"] + " · 补货建议", "\n\n".join(info))

    def album(self):
        rows = self.home["memories"]
        count = max(6, len(rows))
        self.summary.configure(text=f"初见 {len(rows)} / {count} 位    ·    已招待 {sum(bool(r.get('servedOn')) for r in rows)} 位"
                               f"    ·    今日额外稀客概率 {self.home.get('play', {}).get('rarePercent', '—')}%")
        self.tip.configure(text="稀客来访时可在今日营业登记。重逢不会重复增加收集人数。")
        for i, row in enumerate(self.pager(rows + [None] * (count-len(rows)), 6)):
            cell = self.cell(i)
            if row:
                picture(cell, portrait(row["guest"], True), 80).pack(side="left", padx=px(7))
                label(cell, "★ " + guest(row), 15, palette.GOLD, True).pack(anchor="w", pady=(px(7), 0))
                label(cell, "初见 " + row["metOn"], 12, palette.SUB).pack(anchor="w")
                label(cell, "招待 " + (row.get("servedOn") or "尚未上菜"), 12, palette.SUB).pack(anchor="w")
                button = Action(cell, "查看与分享", partial(self.memory, row))
                button.configure(height=26)
                button.pack(anchor="w", pady=2)
            else:
                label(cell, "☆", 26, palette.DIM).pack(expand=True, anchor="s")
                label(cell, "尚未遇见", 13, palette.SUB).pack(expand=True, anchor="n")

    def memory(self, row):
        w = self.dialog("稀客手帐")
        art = portrait(row["guest"], True)
        picture(w, art, 130).pack()
        label(w, guest(row), 19, palette.GOLD, True).pack()
        text = self.data["voices"].get(row["guest"], {})
        openings = (text.get("order") or {}).get("opening") or []
        lines = ["初见 " + row["metOn"], "首次招待 " + (row.get("servedOn") or "尚未上菜")]
        label(w, "　·　".join(lines), 13, palette.SUB).pack(pady=8)
        if openings:
            label(w, openings[int(row.get("firstLine") or 0) % len(openings)], 14, wraplength=px(380)).pack()
        reunion = (text.get("voice") or {}).get("reunion")
        if reunion:
            label(w, "重逢　" + reunion, 14, wraplength=px(380)).pack()
        if not text:
            label(w, "本机尚未记录这位客人的对白。", 13, palette.SUB).pack()

        def share():
            w.destroy()
            self.share("遇见稀客", [guest(row)] + lines, art)
        Action(w, "分享这次相遇", share, True).pack(pady=10)

    def stats(self):
        day = self.home["day"]
        s = summarize(self.data["rows"], day, self.period)
        for n, name in [(1, "今日"), (7, "近七日"), (30, "近三十日"), (0, "累计")]:
            def change(period=n):
                self.period = period
                self.draw()
            self.button(self.actions, name, change, self.period == n)
        self.button(self.actions, "分享厨艺进度", self.share_progress, side="right")
        self.summary.configure(text=f"招待 {s['served']} 桌    ·    菜金 {s['price']}    ·    小费 {s['tip']}    ·    "
                               f"采购 {s['cost']}    ·    到账 {s['cash']}    ·    自备价值 {s['ownValue']}    ·    净收益 {s['net']} 果果")
        counts = s["quality"]
        line = "    ".join(f"{k} {counts[k]} 桌 ({counts[k]/max(s['served'],1):.0%})" for k in ("家常", "可口", "绝佳"))
        label(self.content, line+f"    ·    趁热 {s['hot']} 桌    ·    稀客 {s['rare']} 次 / 招待 {s['hosted']} 次",
              13, palette.GREEN).pack(anchor="w", pady=5)
        tree = table(self.content, [("name", "菜品", 210), ("n", "完成桌数", 110),
                     ("avg", "平均净收益", 140), ("sum", "累计净收益 / 果果", 165)])
        for name, count, value in s["rank"]:
            tree.insert("", "end", values=(name, count, f"{value/count:.1f}", value))
        first = min((r["day"] for r in self.data["rows"]), default=day)
        self.tip.configure(text=f"本机从 {first} 起观察到的客单，按首次记录的营业日归集。净收益已扣除自备食材直接出售价值。")

    def history(self):
        self.summary.configure(text="本机操作记录    ·    按北京时间倒序显示最近 120 条")
        tree = table(self.content, [("at", "时间", 165), ("log", "营业详情", 550)])
        for at, msg in self.data["logs"]:
            tree.insert("", "end", values=(datetime.fromtimestamp(at, BEIJING).strftime("%Y-%m-%d %H:%M:%S"), msg))
        self.tip.configure(text="点标题旁的托管状态可查看下次复查时间和经营策略。")

    def settings(self, stock=False):
        return BistroSettings(self, stock)
