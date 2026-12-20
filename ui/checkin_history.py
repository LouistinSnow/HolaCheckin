"""站点历史只用于展示。查询结果按站点、令牌与窗口隔离，不写入本机计划库。"""

import tkinter as tk
from tkinter import ttk

from core.api import HolaApi
from core.settings import CheckinError, identity_key, token_for
from ui.dpi import font, px
from ui.theme import Action, label, palette, table


STATES = {
    "pending": ("处理中", "warn"),
    "succeeded": ("成功", "success"),
    "refunded": ("已退款", "error"),
}


class SiteHistory(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.origin = app.origin
        self.account = identity_key(self.origin, token_for(self.origin))
        self.rows = {}
        self.page = self.pages = 1
        self.loading = False
        self.title("Hola · 站点签到历史")
        self.transient(app.root)
        self.configure(bg=palette.PAPER, padx=px(22), pady=px(18))
        self.minsize(px(590), px(390))
        self.geometry(f"{px(690)}x{px(500)}")
        self.bind("<Escape>", lambda _: self.destroy())
        head = tk.Frame(self, bg=palette.PAPER)
        head.pack(fill="x")
        label(head, "站点签到历史", 20, palette.INK, True).pack(side="left")
        self.refresh = Action(head, "刷新", lambda: self.load(self.page))
        self.refresh.pack(side="right")
        self.summary = label(self, size=13, color=palette.SUB)
        self.summary.pack(fill="x", pady=(px(6), px(12)))
        nav = tk.Frame(self, bg=palette.PAPER)
        nav.pack(side="bottom", fill="x", pady=(px(14), 0))
        self.previous = Action(nav, "上一页", lambda: self.load(self.page - 1))
        self.previous.pack(side="left")
        self.next_page = Action(nav, "下一页", lambda: self.load(self.page + 1))
        self.next_page.pack(side="left", padx=px(6))
        self.go = Action(nav, "跳转", self.jump)
        self.go.pack(side="right")
        self.entry = ttk.Entry(nav, width=5, justify="center", font=font(nav))
        self.entry.pack(side="right", padx=px(8))
        self.entry.bind("<Return>", lambda _: self.jump())
        self.position = label(nav, size=13, color=palette.SUB)
        self.position.pack(side="left", padx=px(8))
        label(self, "原始费用不含整单打包费。退款记录保留原价，免费单未扣费。",
              13, palette.SUB).pack(side="bottom", fill="x")
        self.detail = label(self, size=13, color=palette.SUB, justify="left", wraplength=px(530))
        self.detail.pack(side="bottom", fill="x", pady=(px(10), px(5)))
        self.tree = table(self, [
            ("day", "日期", 124), ("time", "北京时间", 117), ("kind", "类型", 92),
            ("fee", "原始费用 / 果果", 142), ("state", "状态", 80),
        ], height=5)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.load(1)

    def select(self, _event=None):
        selected = self.tree.selection()
        if selected and selected[0] in self.rows:
            row = self.rows[selected[0]]
            self.detail.configure(text=f"站点记录编号   {row['id']}")

    def jump(self):
        value = self.entry.get().strip()
        if not value.isdecimal() or len(value) > 10 or not 1 <= int(value) <= self.pages:
            self.summary.configure(text=f"请输入 1 到 {self.pages} 之间的页码。", fg=palette.RED)
            return
        self.load(int(value))

    def load(self, page):
        if self.loading:
            return
        self.loading = True
        self.summary.configure(text="正在读取当前账号的站点历史…", fg=palette.SUB)
        for button in (self.refresh, self.previous, self.next_page, self.go):
            button.state(["disabled"])
        self.app.read_async(self.read, self.finish, page=page)

    def read(self, page):
        api = HolaApi(self.origin)
        if identity_key(api.origin, api.token) != self.account:
            raise CheckinError("账号已切换，请重新打开站点历史。")
        return api.history(page)

    def finish(self, future):
        if not self.winfo_exists():
            return
        if self.app.origin != self.origin or self.account != identity_key(self.origin, token_for(self.origin)):
            self.destroy()
            return
        self.loading = False
        try:
            data = future.result()
        except (CheckinError, OSError, ValueError) as exc:
            self.summary.configure(text="读取失败，可刷新重试。", fg=palette.RED)
            self.detail.configure(text=str(exc), fg=palette.RED)
        else:
            self.page, self.pages = data["page"], data["totalPages"]
            self.summary.configure(text=f"当前站点账号  ·  共 {data['totalCount']} 笔  ·  按北京时间从新到旧排列")
            self.position.configure(text=f"第 {self.page} / {self.pages} 页")
            self.entry.delete(0, "end")
            self.entry.insert(0, str(self.page))
            self.tree.delete(*self.tree.get_children())
            self.rows = {}
            for item in data["items"]:
                state, tag = STATES[item["status"]]
                kind = "补签" if item["isMakeUp"] else "普通签到"
                values = (item["date"], item["time"], kind, f"{item['fruitCost']:,}", state)
                key = self.tree.insert("", "end", values=values, tags=(tag,))
                self.rows[key] = item
            self.detail.configure(text="选中记录可查看站点编号。" if self.rows else "该账号暂无签到记录。",
                                  fg=palette.SUB)
        self.refresh.state(["!disabled"])
        self.go.state(["!disabled"])
        self.previous.state(["disabled" if self.page <= 1 else "!disabled"])
        self.next_page.state(["disabled" if self.page >= self.pages else "!disabled"])
