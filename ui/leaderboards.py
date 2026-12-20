"""小游戏排行榜页。每次切榜或换账号后丢弃之前的读取结果。"""

import tkinter as tk
from tkinter import ttk
from functools import partial

from PIL import ImageTk

from core.leaderboards import BOARDS, PERIODS, periods, read_board
from core.settings import CheckinError, identity_key, token_for
from ui.account_card import avatar_art
from ui.dpi import on_scale, px
from ui.theme import Action, label, panel, table, palette


class Leaderboards:
    def __init__(self, app, parent):
        self.app, self.board, self.period = app, "2048", "all"
        self.future = None
        self.images = []
        top = panel(parent, 16)
        top.shell.pack(fill="x", pady=(0, px(12)))
        bar = tk.Frame(top, bg=palette.PAPER)
        bar.pack(fill="x")
        label(bar, "排行榜", 23, palette.INK, True).pack(side="left", padx=(0, px(18)))
        self.choice = ttk.Combobox(bar, values=[name for name, _ in BOARDS.values()], state="readonly", width=20)
        self.choice.current(0)
        self.choice.bind("<<ComboboxSelected>>", self.select_board)
        self.choice.pack(side="left", padx=(0, px(12)))
        self.options = {}
        for key, name in PERIODS.items():
            b = ttk.Button(bar, text=name, width=6, command=partial(self.change_period, key))
            b.pack(side="left", padx=px(3))
            self.options[key] = b
        self.refresh = Action(bar, "刷新", self.open)
        self.refresh.pack(side="right")
        self.kings = Action(bar, "鱼王榜", lambda: app.open_guide("species"))
        self.kings.pack(side="right", padx=px(8))
        self.personal = label(top, size=16, color=palette.GREEN, bold=True)
        self.personal.pack(fill="x", pady=(px(12), 0))
        box = panel(parent, 12)
        box.shell.pack(fill="both", expand=True)
        foot = tk.Frame(box, bg=palette.PAPER)
        foot.pack(side="bottom", fill="x", pady=(px(10), 0))
        self.next = Action(foot, "下一页", lambda: self.load(self.page + 1))
        self.next.pack(side="right")
        self.page_label = label(foot, size=13, color=palette.SUB)
        self.page_label.pack(side="right", padx=px(10))
        self.prev = Action(foot, "上一页", lambda: self.load(self.page - 1))
        self.prev.pack(side="right")
        self.status = label(foot, size=13, color=palette.SUB)
        self.status.pack(side="left", fill="x", expand=True)
        self.tree = table(box, [("rank", "名次", 85), ("name", "玩家", 245), ("score", "成绩", 310)])
        self.tree.configure(show="tree headings")
        self.tree.column("#0", stretch=False)
        self.tree.heading("#0", text="头像")
        self.tree.tag_configure("self", background=palette.MINT, foreground=palette.GREEN)
        self.tree.tag_configure("medal", foreground=palette.GOLD)
        self.empty = label(self.tree, size=15, color=palette.SUB)
        on_scale(box, self.resize)
        self.clear()

    def resize(self):
        self.tree.column("#0", width=px(66))
        for iid, (key, _) in zip(self.tree.get_children(), self.images):
            photo = ImageTk.PhotoImage(avatar_art(px(31), key), master=self.tree)
            self.tree.item(iid, image=photo)
            self.images[int(iid)] = (key, photo)

    def clear(self):
        if self.future:
            self.future.cancel()
        self.future = None
        self.tree.delete(*self.tree.get_children())
        self.images.clear()
        self.page = 1
        for b in (self.next, self.prev):
            b.state(["disabled"])
        self.refresh.state(["!disabled"])
        self.page_label.configure(text="")
        self.status.configure(text="")
        self.personal.configure(text="我的成绩    —")
        self.empty.configure(text="请先设置站点和具备 rank 读取权限的令牌。")
        self.empty.place(relx=.5, rely=.5, anchor="center")
        for key, button in self.options.items():
            button.configure(style="Picked.TButton" if key == self.period else "TButton")
            button.state(["!disabled" if key in periods(self.board) else "disabled"])

    def select_board(self, _event=None):
        self.board = tuple(BOARDS)[self.choice.current()]
        if self.period not in periods(self.board):
            self.period = "all"
        self.load(1)

    def change_period(self, key):
        if key in periods(self.board):
            self.period = key
            self.load(1)

    def open(self):
        self.load(self.page)

    def load(self, page):
        self.clear()
        origin = self.app.origin
        token = token_for(origin) if origin else ""
        if not token:
            if self.board == "fishing-catches" and self.period == "month":
                self.empty.configure(text="请先设置站点和具备 fishing 读取权限的令牌。")
            return
        self.page = page
        self.empty.configure(text="正在读取排行榜…")
        self.refresh.state(["disabled"])
        self.future = self.app.read_async(read_board, self.finish, origin=origin, board=self.board,
                                          period=self.period, page=page, account=identity_key(origin, token))

    def finish(self, future):
        if future is not self.future:
            return
        self.future = None
        self.refresh.state(["!disabled"])
        try:
            data = future.result()
        except (CheckinError, OSError, ValueError) as exc:
            self.empty.configure(text=str(exc), wraplength=px(560))
            return
        me = data["me"]
        rank = f"第 {me['rank']} 名" if me["rank"] else "暂未上榜" if data["eligible"] else "不参与排名"
        self.personal.configure(text=f"我的成绩    {me['score']}        ·        {rank}")
        if data["items"]:
            self.empty.place_forget()
        else:
            self.empty.configure(text="这个周期还没有上榜记录。")
        for i, row in enumerate(data["items"]):
            rank = row["rank"]
            podium = rank in (1, 2, 3)
            tag = "self" if row["mine"] else "medal" if podium else "stripe" if i % 2 else ""
            name = ("我  ·  " if row["mine"] else "") + row["name"]
            self.tree.insert("", "end", iid=str(i), tags=(tag,) if tag else (),
                             values=(f"★  {rank}" if podium else rank, name, row["score"]))
            self.images.append((row["avatar"], None))
        self.resize()
        self.page = data["page"]
        self.page_label.configure(text=f"{self.page} / {data['pages']}")
        self.prev.state(["!disabled" if self.page > 1 else "disabled"])
        self.next.state(["!disabled" if self.page < data["pages"] else "disabled"])
        note = f"{data['total']:,} 人上榜    ·    {data['updated']} 更新"
        if data["rewards"]:
            note += "    ·    月榜前三奖励 " + " / ".join(map(str, data["rewards"])) + " 果果"
        self.status.configure(text=note)
