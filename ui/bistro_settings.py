"""果果小馆托管设置。修改先保存在弹窗内，明确保存时才交给营业线程。"""
from functools import partial
import tkinter as tk
import customtkinter as ctk

from core.bistro_rules import STRATEGIES, ingredients, options
from core.settings import CheckinError
from ui.dpi import FONT, font, on_scale, px, work_area
from ui.theme import Action, label, palette, table, toggle_switch


STRATEGY_HELP = {
    "利润优先": "自备食材的直接售价低于进货价时才用库存。同价时采购，保留库存。",
    "优先自备": "先用符合条件的库存，同价时也优先自备。缺少或受保护的食材再采购。",
    "全部采购": "除首桌赠料外，全部按市价进货。费用从菜金中扣除，保留仓库和鱼篓库存。",
}
SWITCHES = {
    "rareFirst": ("优先招待稀客", "营业时先处理稀客桌次，仍会检查采购上限和最低净收益。关闭后按站点顺序接待。"),
    "meet": ("自动登记来访", "营业时先为未登记的稀客记录来访。登记本身不消耗食材，是否下厨由营业策略决定。"),
    "farm": ("农场自动出售预留", "农场自动出售时，在订单预留之外保留小馆所需作物。未读取当天菜单或还有待核对操作时，暂缓自动出售。"),
    "fish": ("渔场自动出售预留", "钓鱼托管会留下小馆需要的鱼种。未读取当天菜单或还有待核对操作时，暂缓自动出售新渔获。"),
    "rareAlert": ("稀客来访提醒", "首次发现当天的稀客时，在本机提醒你查看客单。重复刷新同一桌不会重复提醒。"),
    "dailyAlert": ("营业完成提醒", "当天所有桌次上菜后，在本机提醒你查看完成桌数和到账果果。每天提醒一次。"),
    "errorAlert": ("托管异常提醒", "自动营业遇到网络、权限或回执问题时，在本机提示原因。关闭提醒后仍会保留操作记录。"),
    "exclude": ("禁止自备", "小馆不再使用所选食材的库存，缺料时从市场进货。只影响这个品种，点「应用此项」后再保存。"),
}
MAIN_HINT = ("托管说明", "自动营业使用稳火慢做，手动下厨的菜由你上菜。采购超出每日上限或预计净收益低于设定值时，会跳过该桌。")
STOCK_HINT = ("库存保护", "选择一种食材，设置最低保留份数或禁止自备。点「应用此项」可继续设置其他食材，最后统一保存。")


def bind_explanation(control, show, restore):
    """整个开关和文字都可悬停，键盘用户聚焦时也会看到解释。"""
    for event, callback in (("<Enter>", show), ("<FocusIn>", show), ("<Leave>", restore), ("<FocusOut>", restore)):
        control.bind(event, lambda _, fn=callback: fn(), add="+")


class Choices(tk.Frame):
    """同组圆角选项以左右键切换，选中状态和键盘焦点分别着色。"""
    def __init__(self, parent, items, change, tabs=False):
        super().__init__(parent, bg=palette.PAPER, takefocus=True)
        self.items, self.change, self.tabs = items, change, tabs
        self.value, self.buttons = None, {}
        self.track = ctk.CTkFrame(self, fg_color=palette.NEUTRAL if tabs else palette.PAPER,
                                  bg_color=palette.PAPER, corner_radius=13, height=1, width=1)
        self.track.pack(fill="x")
        row = tk.Frame(self.track, bg=palette.NEUTRAL if tabs else palette.PAPER)
        row.pack(fill="x", padx=px(4 if tabs else 0), pady=px(4 if tabs else 0))
        for i, item in enumerate(items):
            row.columnconfigure(i, weight=1, uniform="choice")
            b = self.buttons[item] = Action(row, item, partial(self.select, item), width=90)
            b.configure(height=34 if tabs else 31, corner_radius=10 if tabs else 9)
            b.grid(row=0, column=i, padx=(0 if not i else 3, 0 if i == len(items)-1 else 3), sticky="ew")
        self.bind("<Left>", lambda _: self.step(-1))
        self.bind("<Right>", lambda _: self.step(1))
        self.bind("<FocusIn>", lambda _: self.paint())
        self.bind("<FocusOut>", lambda _: self.paint())

    def select(self, item):
        self.value = item
        self.paint()
        self.change(item)

    def step(self, delta):
        self.select(self.items[(self.items.index(self.value) + delta) % len(self.items)])
        return "break"

    def paint(self):
        focused = self.focus_get() is self
        for name, button in self.buttons.items():
            selected = name == self.value
            accent = palette.GREEN if self.tabs else palette.MINT
            base = palette.NEUTRAL if self.tabs else palette.PAPER
            button.configure(fg_color=accent if selected else base,
                             text_color=(palette.PAPER if self.tabs else palette.GREEN) if selected else palette.SUB,
                             hover_color=(palette.PRIMARY_HOVER if self.tabs else palette.MINT_HOVER) if selected else palette.HOVER,
                             border_width=2 if selected and focused else 0 if self.tabs else 1,
                             border_color=palette.INK if selected and focused else palette.GREEN if selected else palette.BORDER,
                             font=(FONT, 14 if self.tabs else 13, "bold" if selected else "normal"))


def amount(parent, var, unit, width=10):
    box = ctk.CTkFrame(parent, fg_color=palette.PAPER, bg_color=palette.PAPER, corner_radius=9,
                       border_color=palette.BORDER, border_width=1, width=1, height=1)
    label(box, unit, 12, palette.SUB).pack(side="right", padx=(0, px(10)))
    entry = tk.Entry(box, textvariable=var, width=width, font=font(parent), relief="flat",
                     fg=palette.INK, bg=palette.PAPER, borderwidth=0, highlightthickness=0)
    entry.pack(fill="x", expand=True, padx=px(11), pady=px(7))
    entry.bind("<FocusIn>", lambda _: box.configure(border_color=palette.GREEN))
    entry.bind("<FocusOut>", lambda _: box.configure(border_color=palette.BORDER))
    return box


class BistroSettings:
    def __init__(self, panel, stock=False):
        self.panel = panel
        self.win = win = panel.dialog("托管设置")
        self.compact = work_area(panel.root)[1] < px(600)
        if self.compact:
            win.configure(pady=px(8))
        self.config = cfg = panel.data["config"]
        self.keep, self.exclude = dict(cfg["keep"]), set(cfg["exclude"])
        self.values, self.switches = {}, {}
        self.tabs = Choices(win, ("营业策略", "食材与库存保护"), self.change_page, tabs=True)
        self.tabs.pack(fill="x")
        self.stack = tk.Frame(win, bg=palette.PAPER)
        self.stack.pack(fill="x", pady=(px(8 if self.compact else 15), 0))
        self.main, self.stock = (tk.Frame(self.stack, bg=palette.PAPER) for _ in range(2))
        self.build_main()
        self.build_stock()
        self.build_help()
        footer = tk.Frame(win, bg=palette.PAPER)
        footer.pack(fill="x", pady=(px(8 if self.compact else 16), 0))
        Action(footer, "取消", win.destroy).pack(side="left")
        Action(footer, "保存并启用", partial(self.save, True), True).pack(side="right")
        Action(footer, "保存为手动", partial(self.save, False)).pack(side="right", padx=8)
        win.bind("<Control-Tab>", lambda _: self.tabs.step(1))
        win.bind("<Control-Shift-Tab>", lambda _: self.tabs.step(-1))
        self.stack.columnconfigure(0, weight=1)
        on_scale(self.stack, self.size_pages)
        self.tabs.select(self.tabs.items[int(stock)])

    def size_pages(self):
        self.stack.columnconfigure(0, minsize=px(502))
        self.stack.rowconfigure(0, minsize=px(244 if self.compact else 309))

    def change_page(self, name):
        stock = name == self.tabs.items[1]
        self.page = self.stock if stock else self.main
        (self.main if stock else self.stock).grid_remove()
        self.page.grid(row=0, column=0, sticky="nsew")
        self.status = STOCK_HINT if stock else MAIN_HINT
        self.restore()

    def build_help(self):
        block = ctk.CTkFrame(self.win, fg_color=palette.SOFT, corner_radius=11, bg_color=palette.PAPER)
        block.pack(fill="x", pady=(4 if self.compact else 10, 0))
        heading = tk.Frame(block, bg=palette.SOFT)
        heading.pack(fill="x", padx=px(12), pady=(px(8), 0))
        self.hint_title = label(heading, "", 13, palette.GREEN, True, palette.SOFT)
        self.hint_title.pack(side="left")
        label(heading, "悬停开关查看说明", 12, palette.SUB, bg=palette.SOFT).pack(side="right")
        self.hint = label(block, "", 13, palette.SUB, bg=palette.SOFT, width=1, height=2, justify="left")
        self.hint.pack(fill="x", padx=px(12), pady=(px(2), px(9)))
        on_scale(self.hint, lambda: self.hint.configure(wraplength=px(470)))

    def explain(self, title, body, warning=False):
        self.hint_title.configure(text=title, fg=palette.RED if warning else palette.GREEN)
        self.hint.configure(text=body)

    def restore(self):
        self.explain(*self.status)

    def switch(self, parent, key, title=None):
        var = self.values[key] = tk.BooleanVar(parent, False if key == "exclude" else self.config[key])
        node = self.switches[key] = toggle_switch(parent, var, title or SWITCHES[key][0])
        bind_explanation(node, partial(self.explain, *SWITCHES[key]), self.restore)
        return node

    def build_main(self):
        top = tk.Frame(self.main, bg=palette.PAPER)
        top.pack(fill="x")
        label(top, "备料策略", 14, bold=True).pack(side="left", padx=(0, px(28)))
        self.description = label(self.main, "", 13, palette.SUB, width=1)
        self.strategy = Choices(top, STRATEGIES, lambda name: self.description.configure(text=STRATEGY_HELP[name]))
        self.strategy.pack(side="right", fill="x", expand=True)
        self.strategy.select(self.config["strategy"])
        gap = px(6 if self.compact else 14)
        self.description.pack(fill="x", pady=(px(5), gap))
        budget = tk.Frame(self.main, bg=palette.PAPER)
        budget.pack(fill="x", pady=(0, gap))
        for i, (key, name) in enumerate((("cap", "每日采购上限"), ("minimum", "单桌最低净收益"))):
            budget.columnconfigure(i, weight=1, uniform="amount")
            cell = tk.Frame(budget, bg=palette.PAPER)
            cell.grid(row=0, column=i, sticky="ew", padx=(px(8)*i, px(8)*(1-i)))
            label(cell, name, 13, bold=True).pack(anchor="w", pady=(0, px(5)))
            var = self.values[key] = tk.StringVar(cell, str(self.config[key]))
            amount(cell, var, "果果").pack(fill="x")
        for title, items in (("来客接待", ("rareFirst", "meet")), ("库存联动", ("farm", "fish")),
                             ("本机提醒", ("rareAlert", "dailyAlert", "errorAlert"))):
            tk.Frame(self.main, bg=palette.LINE, height=1).pack(fill="x")
            row = tk.Frame(self.main, bg=palette.PAPER)
            row.pack(fill="x", expand=True, pady=px(3 if self.compact else 7))
            label(row, title, 13, bold=True).grid(row=0, column=0, sticky="w")
            row.columnconfigure(0, minsize=px(86))
            for i, key in enumerate(items, 1):
                row.columnconfigure(i, weight=1, uniform="switch")
                short = SWITCHES[key][0].removesuffix("提醒") if len(items) == 3 else None
                self.switch(row, key, short).grid(row=0, column=i, sticky="w")

    def build_stock(self):
        controls = tk.Frame(self.stock, bg=palette.PAPER)
        controls.pack(side="bottom", fill="x", pady=(px(11), 0))
        self.tree = tree = table(self.stock, [("item", "食材", 125), ("src", "来源", 82),
                                             ("n", "最低保留", 110), ("allow", "自备", 94)], height=3 if self.compact else 5)
        for k, item in ingredients(self.panel.home).items():
            tree.insert("", "end", iid=k, values=(item["name"], item["source"], self.keep.get(k, 0),
                                                "禁用" if k in self.exclude else "允许"))
        self.qty = tk.StringVar(controls, "0")
        label(controls, "最低保留", 13, bold=True).pack(side="left")
        amount(controls, self.qty, "份", 6).pack(side="left", padx=(10, 22))
        self.switch(controls, "exclude").pack(side="left")
        Action(controls, "应用此项", self.apply).pack(side="right")
        tree.bind("<<TreeviewSelect>>", self.choose)

    def choose(self, *_):
        if self.tree.selection():
            code = self.tree.selection()[0]
            self.qty.set(str(self.keep.get(code, 0)))
            self.values["exclude"].set(code in self.exclude)
            self.status = STOCK_HINT
            self.restore()

    def apply(self):
        if not self.tree.selection() or not self.qty.get().isdecimal() or len(self.qty.get()) > 8:
            self.status = ("请检查保留数量", "请选择一种食材，并填写不超过八位的非负整数。", True)
        else:
            code = self.tree.selection()[0]
            self.keep[code] = int(self.qty.get())
            (self.exclude.add if self.values["exclude"].get() else self.exclude.discard)(code)
            self.tree.set(code, "n", self.keep[code])
            self.tree.set(code, "allow", "禁用" if code in self.exclude else "允许")
            self.status = ("已应用到本次设置", "可以继续设置其他食材，最后点击下方保存按钮生效。")
        self.restore()

    def save(self, enable):
        try:
            fields = options(dict(strategy=self.strategy.value, keep=self.keep, exclude=list(self.exclude),
                                  **{k: v.get() for k, v in self.values.items() if k != "exclude"}))
        except (ValueError, CheckinError):
            self.tabs.select("营业策略")
            self.status = ("请检查金额", "每日采购上限和单桌最低净收益都需要填写非负整数。", True)
            self.restore()
            return
        if enable and not self.panel.app.dialog.askyesno("开启自动营业",
                f"每日最多进货 {fields['cap']} 果果。允许自动使用符合条件的食材并结算？\n"
                "这是独立的 Windows 计划任务，主窗口关闭后仍会运行，直至暂停。", parent=self.win):
            return
        self.win.destroy()
        self.panel.invoke("bistro-settings", config=fields, enable=enable)
