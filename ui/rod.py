"""渔场内的装备比较面板，所有数值来自同一份服务器快照。"""

import tkinter as tk

from core.fishing import rod_blocker
from ui.dpi import font, px
from ui.notices import fit
from ui.theme import Action, label, palette


def rod_picture(box, upgraded):
    """依据档位绘制卷线器、竿节和浮标。"""
    bg = box.cget("bg")
    c = tk.Canvas(box, width=px(180), height=px(72), bg=bg, highlightthickness=0)
    c.pack()
    shaft, ring, water = (("#0a6657", "#e4a13b", "#acded1") if upgraded
                          else ("#815736", "#bda27a", "#d9e2df"))

    def stroke(points, color, width):
        c.create_line(*(px(i) for i in points), fill=color, width=max(1, px(width)), capstyle="round")

    def dot(x, y, size, color):
        c.create_oval(px(x-size), px(y-size), px(x+size), px(y+size), fill=color, outline="")

    for x, y, width in ((110, 60, 38), (127, 64, 32), (66, 55, 22), (89, 59, 12)):
        stroke([x, y, x+width, y], water, 1.5)
    stroke([43, 52, 102, 24, 147, 9, 147, 49], "#86a69c", 1)
    stroke([23, 58, 84, 31], shaft, 5)
    stroke([84, 31, 119, 17], shaft, 3.5)
    stroke([119, 17, 147, 9], shaft, 2)
    stroke([22, 58, 41, 50], "#24403c", 8)
    for x, y, size in ((23, 58, 4), (41, 50, 4), (62, 41, 3), (85, 31, 2.5), (119, 17, 2)):
        dot(x, y, size, ring)
    dot(54, 52, 9, shaft)
    dot(54, 52, 6, ring)
    dot(54, 52, 3, "white")
    stroke([54, 52, 61, 57], shaft, 2)
    dot(62, 58, 2, shaft)
    stroke([147, 37, 147, 56], shaft, 1.5)
    stroke([147, 43, 147, 49], "white", 7)
    stroke([147, 42, 147, 44], "#ef7856", 7)
    if upgraded:
        for x, y in ((71, 18), (108, 39), (97, 44)):
            stroke([x-3, y, x+3, y], ring, 2)
            stroke([x, y-3, x, y+3], ring, 2)


class RodDialog:
    def __init__(self, page, offer):
        self.page, self.offer = page, offer
        self.account = page.data["account"]
        home = page.data["snapshot"]
        shell = self.shell = tk.Frame(page.parent, bg=palette.PAPER, highlightbackground="#9cbfb4", highlightcolor="#80b39f",
                                     highlightthickness=px(2), padx=px(22), pady=px(17))
        shell.place(relx=.5, rely=.56, anchor="center")
        title = tk.Frame(shell, bg=palette.PAPER)
        title.pack(fill="x")
        label(title, "升级鱼竿", 20, palette.INK, True).pack(side="left")
        label(title, f"当前垂钓等级   Lv. {home['level']}", 13, palette.SUB).pack(side="right")
        row = tk.Frame(shell, bg=palette.PAPER)
        row.pack(pady=px(14))
        for new, name, level, control in (
            (False, offer["name"], offer["level"], offer["control"]),
            (True, offer["newName"], offer["target"], offer["newControl"]),
        ):
            if new:
                label(row, "→", 22, palette.GREEN, True).pack(side="left", padx=px(9))
            bg, accent = (palette.MINT, palette.GREEN) if new else (palette.BG, palette.SUB)
            box = tk.Frame(row, bg=bg, padx=px(8), pady=px(9))
            box.pack(side="left")
            label(box, ("升级后" if new else "当前装备") + f"    Lv. {level}", 12, accent, True, bg).pack()
            rod_picture(box, new)
            label(box, fit(name, font(box, 17, True), px(174)), 17, palette.INK, True, bg).pack()
            label(box, f"收线控制力  +{control}", 13, accent, True, bg).pack(pady=(px(3), 0))
        line = tk.Frame(shell, bg=palette.PAPER)
        line.pack(fill="x")
        label(line, f"解锁条件    垂钓 Lv. {offer['required']}", 13, palette.SUB).pack(side="left")
        label(line, f"升级费用    {offer['price']:,} 果果", 14, palette.GOLD, True).pack(side="right")
        tk.Frame(shell, bg=palette.LINE, height=1).pack(fill="x", pady=px(9))
        block = rod_blocker(home, offer)
        if page.data["active"] or page.data["pending"]:
            block = "请先暂停托管并核对待处理操作。"
        balance = offer["balance"]
        note = block or f"余额  {balance:,}  →  {balance - offer['price']:,} 果果"
        label(shell, note, 14, palette.GOLD if block else palette.GREEN, True).pack(anchor="w")
        actions = tk.Frame(shell, bg=palette.PAPER)
        actions.pack(fill="x", pady=(px(14), 0))
        self.confirm = Action(actions, f"确认升级  ·  {offer['price']:,} 果果", self.accept, True)
        self.confirm.pack(side="right")
        if block:
            self.confirm.state(["disabled"])
        Action(actions, "取消", self.close).pack(side="right", padx=px(9))
        shell.bind("<Escape>", lambda e: self.close())
        shell.focus_set()
        shell.grab_set()

    def close(self):
        self.shell.destroy()
        self.page.rod_dialog = None

    def accept(self):
        page = self.page
        self.close()
        if not page.future and not page.app.busy and page.data and page.data["account"] == self.account:
            page.app.invoke("fishing-upgrade", account=self.account, config=self.offer)
        else:
            page.app.notice.set("渔场状态正在更新，请稍后重新确认。")
