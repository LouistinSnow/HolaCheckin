"""余额、耕种与分类流水。"""

from datetime import date, datetime
from functools import partial
from time import monotonic

from core.api import HolaApi, close_connection
from core.settings import BEIJING, FRUIT_DIRECTIONS, CheckinError, beijing_now, statement_start_date
from ui.account_card import AccountCard
from ui.dialogs import CalendarDialog
from ui.dpi import font, on_scale, px
from ui.scenery import PageBanner
from ui.theme import Action, label, row_hover, palette


def read_profile(origin):
    """独立请求装扮，不延迟余额查询。"""
    try:
        return HolaApi(origin, module="profile").wallet_profile()
    finally:
        close_connection()


class WalletPage:
    """由主窗口调度的果果账户页面。"""

    def add_fruit_page(self, parent):
        """在果果标签页 parent 创建余额、耕种和账单部件。无返回值。"""
        today = beijing_now().date()
        self.ledger_start = self.tk.StringVar(self.root, today.replace(day=1).isoformat())
        self.ledger_end = self.tk.StringVar(self.root, today.isoformat())
        self.ledger_direction = self.tk.StringVar(self.root, "全部")
        self.ledger_summary = self.tk.StringVar(self.root, "选择日期和收支方向后查询。")
        self.ledger_query = None
        self.ledger_pending = None
        self.ledger_page = 0
        self.ledger_cursors = [None]
        self.ledger_snapshot = None
        self.ledger_next = None

        self.profile_future = None
        self.profile_at = 0
        wallet = self.ttk.Frame(parent)
        wallet.pack(fill="x")
        wallet.columnconfigure((0, 1), weight=1, uniform="cards")
        self.account_card = AccountCard(wallet, self.balance_text)
        self.account_card.grid(row=0, column=0, sticky="nsew")
        box = PageBanner(wallet, "cultivation")
        box.grid(row=0, column=1, sticky="nsew", padx=(12, 0))
        cultivation = box.content
        label(cultivation, "每日耕种", 18, palette.INK, True, bg=box.base).pack(anchor="w")
        label(cultivation, textvariable=self.cultivation_text, size=14, color=palette.GREEN, bg=box.base).pack(
            anchor="w", pady=(px(6), px(13)))
        actions = self.tk.Frame(cultivation, bg=cultivation.cget("bg"))
        actions.pack(anchor="w")
        self.cultivate_button = self.button(actions, "今日耕种", self.cultivate, primary=True)
        self.cultivate_button.pack(side="left")
        self.refresh_account_button = self.button(actions, "刷新账户", self.refresh_wallet)
        self.refresh_account_button.configure(
            border_width=0, fg_color=palette.MINT, text_color=palette.GREEN, hover_color=palette.MINT_HOVER
        )
        self.refresh_account_button.pack(side="left", padx=(10, 0))
        self.badges_button = Action(actions, "我的勋章", lambda: self.open_guide("badges"))
        self.badges_button.configure(border_width=0, fg_color=palette.MINT, text_color=palette.GREEN,
                                     hover_color=palette.MINT_HOVER)
        self.badges_button.pack(side="left", padx=(10, 0))

        label(parent, "收支流水", 17, palette.INK, True).pack(anchor="w", pady=(px(15), px(8)))
        filters = self.ttk.Frame(parent)
        filters.pack(fill="x", pady=(0, 8))
        for column, title, value in ((0, "起始日期", self.ledger_start), (1, "截止日期", self.ledger_end)):
            self.ttk.Label(filters, text=title).grid(row=0, column=column, sticky="w")
            choose_date = self.button(filters, value.get(), partial(self.pick_ledger_date, value))
            choose_date.configure(textvariable=value, width=140)
            choose_date.grid(row=1, column=column, sticky="w", padx=(0, 10))
        self.ttk.Label(filters, text="收支方向").grid(row=0, column=2, sticky="w")
        direction = self.ttk.Combobox(
            filters,
            textvariable=self.ledger_direction,
            values=tuple(FRUIT_DIRECTIONS),
            state="readonly",
            width=8,
            font=font(parent),
        )
        direction.grid(row=1, column=2, sticky="w", padx=(0, 10))
        direction.bind("<<ComboboxSelected>>", self.update_fruit_buttons)
        self.button(filters, "查询流水", self.query_ledger, primary=True).grid(row=1, column=3, sticky="w")

        ledger = self.ttk.Frame(parent)
        ledger.pack(fill="both", expand=True)
        columns = ("time", "amount", "balance", "source", "description")
        self.ledger_tree = self.ttk.Treeview(
            ledger, columns=columns, show="headings", selectmode="browse", height=5
        )
        row_hover(self.ledger_tree)
        for key, title in zip(columns, ("入账时间（北京）", "变动（果果）", "入账后余额", "来源", "说明")):
            self.ledger_tree.heading(key, text=title, anchor="w")

        def size_columns():
            for key, width in zip(columns, (170, 110, 116, 150, 290)):
                self.ledger_tree.column(key, width=px(width), minwidth=px(80), stretch=key == "description")

        on_scale(self.ledger_tree, size_columns)
        scroll = self.ttk.Scrollbar(ledger, orient="vertical", command=self.ledger_tree.yview)
        self.ledger_tree.configure(yscrollcommand=scroll.set)
        self.ledger_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.ledger_tree.tag_configure("income", foreground=palette.GREEN)
        self.ledger_tree.tag_configure("expense", foreground=palette.RED)
        footer = self.ttk.Frame(parent)
        footer.pack(side="bottom", fill="x", pady=(8, 0), before=ledger)
        self.ledger_next_button = self.button(footer, "下一页", partial(self.query_ledger, 1))
        self.ledger_next_button.pack(side="right")
        self.ledger_previous_button = self.button(footer, "上一页", partial(self.query_ledger, -1))
        self.ledger_previous_button.pack(side="right", padx=(0, 6))
        summary = label(footer, textvariable=self.ledger_summary, color=palette.SUB, size=13, justify="left")
        summary.pack(side="left", fill="x", expand=True)
        summary.bind("<Configure>", lambda e: summary.configure(wraplength=max(1, e.width-6)))
        self.update_fruit_buttons()

    def load_profile(self, force=False):
        if not self.origin or self.profile_future is not None:
            return
        if not force and self.profile_at and monotonic() - self.profile_at < 300:
            return
        self.profile_future = self.read_async(read_profile, self.finish_profile, origin=self.origin)

    def finish_profile(self, future):
        if future is not self.profile_future:
            return
        self.profile_future = None
        try:
            self.account_card.profile = future.result()
            self.profile_at = monotonic()
        except (CheckinError, OSError, ValueError, TypeError):
            self.account_card.profile = {}
        self.account_card.render()

    def refresh_wallet(self):
        """向站点刷新果果余额和耕种状态。无输入，无返回值。"""
        self.load_profile(force=True)
        self.invoke("wallet", origin=self.origin)

    def cultivate(self):
        """提交用户点击的今日耕种。无输入，无返回值。"""
        self.invoke("cultivate", origin=self.origin)

    def pick_ledger_date(self, field):
        """用日历填写记录起始或截止日期的单个控件 field。无返回值。"""
        today = beijing_now().date()
        picker = CalendarDialog(
            self.root,
            self.tk,
            self.ttk,
            [date.fromisoformat(field.get())],
            statement_start_date(today),
            today,
            True,
        )
        self.root.wait_window(picker.window)
        if picker.result:
            field.set(picker.result[0].isoformat())
            self.update_fruit_buttons()

    def ledger_filters(self):
        """返回选择的起始日、截止日和收支方向。日期均为标量北京时间字符串。"""
        return self.ledger_start.get(), self.ledger_end.get(), FRUIT_DIRECTIONS[self.ledger_direction.get()]

    def query_ledger(self, step=0):
        """查询账单。step 为上一页、第一页或下一页的无量纲位移。无返回值。"""
        filters = self.ledger_filters()
        page, cursors = 0, [None]
        if step:
            if filters != self.ledger_query:
                self.notice.set("查询条件已变化，请点「查询流水」。")
                return
            page, cursors = self.ledger_page + step, list(self.ledger_cursors)
            if page < 0 or (step > 0 and not self.ledger_next):
                return
            if step > 0:
                cursors = cursors[:page] + [self.ledger_next]
        self.ledger_pending = (filters, page, cursors)
        start, end, direction = filters
        self.invoke(
            "statement", origin=self.origin, start=start, end=end, direction=direction, after=cursors[page],
            snapshot=self.ledger_snapshot if step else None,
        )

    def update_fruit_buttons(self, event=None):
        """根据当前日期、账单页码和查询条件更新按钮。event 为 Tk 事件或 None。无返回值。"""
        if self.busy:
            return
        same_filters = self.ledger_filters() == self.ledger_query
        self.ledger_previous_button.state(
            ["!disabled"] if same_filters and self.ledger_page > 0 else ["disabled"]
        )
        self.ledger_next_button.state(["!disabled"] if same_filters and self.ledger_next else ["disabled"])
        if self.wallet_day is not None and self.wallet_day != beijing_now().date():
            self.wallet_day = None
            self.cultivated_today = False
            self.cultivation_text.set("刷新账户可查看今日耕种状态。")
        self.cultivate_button.state(["disabled"] if self.cultivated_today else ["!disabled"])

    def show_cultivation(self, data, done):
        """展示耕种状态。data 是站点结果映射，done 为今日已领取的布尔值。无返回值。"""
        self.wallet_day = beijing_now().date()
        self.cultivated_today = done
        streak = data.get("consecutiveDays")
        state = "今日已耕种" if done else "今日可耕种"
        self.cultivation_text.set(state if streak is None else f"{state} · 连续 {streak} 天")

    def finish_fruit(self, command, result, notify=True):
        """渲染果果响应。command 为命令名，result 含果果余额或流水，notify 控制余额成功提示，无返回值。"""
        if command == "statement":
            self.draw_ledger(result)
            self.notice.set("已更新果果流水。")
        else:
            # 余额以本次服务端返回为准，重复耕种回执不叠加奖励。
            self.balance_text.set(f"{int(result['balance']):,} 果果")
            if command == "wallet":
                cultivation = result.get("cultivation") or {}
                if "cultivatedToday" in cultivation:
                    self.show_cultivation(cultivation, cultivation["cultivatedToday"] is True)
                if notify:
                    self.notice.set("已刷新果果余额。")
            else:
                self.show_cultivation(result, True)
                if result.get("alreadyCultivated"):
                    self.notice.set("今天已经耕种，余额已更新。")
                else:
                    reward = result.get("reward")
                    if reward is None:
                        reward = sum(
                            int(result.get(key, 0)) for key in ("dailyReward", "weeklyBonus", "monthlyBonus")
                        )
                    self.notice.set(f"今日耕种完成，领取 {int(reward):,} 果果。")
        self.update_fruit_buttons()

    def draw_ledger(self, result):
        """显示站点返回的单页流水 result。金额为果果，时间转换为北京时间。无返回值。"""
        ledger = []
        for item in result["items"]:
            moment = datetime.fromisoformat(item["createdAt"].replace("Z", "+00:00")).astimezone(BEIJING)
            amount = int(item["amount"])
            source = item.get("sourceDisplayName") or item.get("sourceApplication", "")
            tag = "income" if amount > 0 else "expense" if amount < 0 else ""
            values = (
                moment.strftime("%Y-%m-%d %H:%M:%S"),
                f"{amount:+,}",
                f"{int(item['balanceAfter']):,}",
                source,
                item.get("description", ""),
            )
            ledger.append((values, tag))
        income, expense = int(result["income"]), int(result["expense"])
        self.ledger_query, self.ledger_page, self.ledger_cursors = self.ledger_pending
        self.ledger_next = result.get("nextCursor")
        self.ledger_snapshot = result.get("snapshot")
        self.ledger_tree.delete(*self.ledger_tree.get_children())
        for values, tag in ledger:
            self.ledger_tree.insert("", "end", values=values, tags=(tag,))
        start, end, _ = self.ledger_query
        self.ledger_summary.set(
            f"{start} 至 {end}   收入 {income:,} · 支出 {expense:,} 果果   第 {self.ledger_page + 1} 页"
        )

    def clear_fruit_view(self):
        """令牌更换时重置账户数据显示。无输入，无返回值。"""
        self.discard_startup_wallet()
        if self.profile_future:
            self.profile_future.cancel()
        self.profile_future = None
        self.profile_at = 0
        self.account_card.profile = {}
        self.balance_text.set("余额待查询")
        self.cultivation_text.set("刷新账户可查看今日耕种状态。")
        self.wallet_day = None
        self.cultivated_today = False
        self.ledger_query, self.ledger_next, self.ledger_snapshot = None, None, None
        self.ledger_tree.delete(*self.ledger_tree.get_children())
        self.ledger_summary.set("选择日期和收支方向后查询。")
        self.update_fruit_buttons()
