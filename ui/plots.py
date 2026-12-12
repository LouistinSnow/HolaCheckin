"""自家农场的矢量地块视图，随窗口宽度调整列数。"""

from datetime import datetime
from time import monotonic
import tkinter as tk

from core.settings import BEIJING
from core.farm import farm_time
from ui.theme import FONT, GREEN, SUB, GOLD, INK, LINE


def status(plot, now):
    """输入 plot 为地块，now 为服务器 Unix 秒。输出状态文字和颜色两个字符串（无单位）。"""
    if not plot["unlocked"]:
        return "未开垦", SUB
    if not plot["crop"]:
        return "等待播种", SUB
    due = farm_time(plot["matureUtc"])
    if due and due <= now:
        return "● 已成熟", GREEN
    if due:
        days = (
            datetime.fromtimestamp(due, BEIJING).date() - datetime.fromtimestamp(now, BEIJING).date()
        ).days
        stamp = datetime.fromtimestamp(due, BEIJING).strftime("%m-%d %H:%M" if days else "%H:%M")
        return stamp + " 成熟", INK
    return "生长中", GOLD


def draw_bed(canvas, x, y, plot, mature):
    """输入 canvas 为画布，x、y 为地块中心像素坐标，plot 为地块字典，mature 为成熟标志。无返回值。"""
    # 菱形土床与两侧高度，地表信息在无网络时也可用。
    locked = not plot["unlocked"]
    canvas.create_oval(x - 39, y + 13, x + 40, y + 28, fill="#e7eee4", outline="")
    canvas.create_polygon(x - 41, y, x, y + 19, x, y + 29, x - 41, y + 10, fill="#835331", outline="")
    canvas.create_polygon(x + 41, y, x, y + 19, x, y + 29, x + 41, y + 10, fill="#aa7144", outline="")
    canvas.create_polygon(
        x - 41, y, x, y - 19, x + 41, y, x, y + 19, fill="#86b750" if locked else "#cb904b", outline=""
    )
    for i in (-20, 0, 20):
        a, b = x - 20 + i // 2, y - 9 - i // 4
        canvas.create_line(a, b, a + 40, b + 18, fill="#72a33e" if locked else "#ad6f37", width=3)
    if locked:
        canvas.create_oval(x - 8, y - 19, x + 8, y, outline=SUB, width=3)
        canvas.create_rectangle(x - 11, y - 10, x + 11, y + 6, fill="#ffc957", outline="#dc9a2a")
        canvas.create_oval(x - 2, y - 6, x + 2, y, fill=INK, outline="")
    if not plot["crop"]:
        return
    name = plot["crop"]["name"]
    for dx, dy in ((0, -9), (-19, 0), (19, 0), (0, 9)):
        cx, cy = x + dx, y + dy
        size = 24 if mature else 17
        canvas.create_line(cx, cy, cx, cy - size, fill="#498039", width=3)
        for j, sign in enumerate((-1, 1, -1, 1)):
            h = cy - 5 - j * 4
            canvas.create_polygon(
                cx,
                h,
                cx + sign * 5,
                h - 10,
                cx + sign * 14,
                h - 12,
                cx + sign * 10,
                h - 3,
                fill=("#4a9632", "#76b737", "#54a62d", "#95cd3c")[j],
                outline="",
            )
        if "萝卜" in name:
            canvas.create_polygon(
                cx - 7,
                cy - 9,
                cx - 3,
                cy - 12,
                cx + 6,
                cy - 10,
                cx + 3,
                cy + 2,
                cx - 3,
                cy + 3,
                fill="#ff8524",
                outline="",
            )
        elif "玉米" in name or "麦" in name:
            canvas.create_oval(cx - 3, cy - size - 6, cx + 6, cy - 5, fill="#ffcc35", outline="#e9ad22")
        elif "番茄" in name or "西红柿" in name or "草莓" in name:
            canvas.create_oval(cx - 6, cy - 14, cx + 6, cy - 2, fill="#f35137", outline="#d8402b")
            canvas.create_oval(cx - 3, cy - 12, cx, cy - 9, fill="#ffd499", outline="")


class PlotGrid(tk.Canvas):
    """支持多选和滚动的自家地块卡片。"""

    def __init__(self, parent, snapshot, selected, changed):
        """输入 parent 为容器、snapshot 为农场快照、selected 为地块编号集合、changed 为选择回调，无单位。无返回值。"""
        super().__init__(parent, bg="white", highlightthickness=0, height=150)
        self.snapshot, self.selected, self.changed = snapshot, selected, changed
        self.received = monotonic()
        self.bind("<Configure>", self.draw)
        self.bind("<MouseWheel>", lambda e: self.yview_scroll(-int(e.delta / 120) * 2, "units"))
        self.bind("<Button-1>", self.click)

    def click(self, event):
        """输入 event 为点击事件，位置单位为像素。无返回值。"""
        index = int(self.canvasy(event.y) // 124) * self.cols + int(event.x // self.width)
        if index < len(self.snapshot["plots"]):
            slot = int(self.snapshot["plots"][index]["slot"])
            self.selected.symmetric_difference_update({slot})
            self.draw()
            self.changed()

    def draw(self, event=None):
        """按视口重新绘制卡片。event 为可选窗口尺寸事件，无返回值。"""
        self.delete("all")
        width = self.winfo_width()
        self.cols = max(1, min(4, width // 275))
        self.width = width / self.cols
        now = farm_time(self.snapshot["serverUtc"]) + monotonic() - self.received
        for i, p in enumerate(self.snapshot["plots"]):
            slot = int(p["slot"])
            on = slot in self.selected
            x, y = (i % self.cols) * self.width + 4, (i // self.cols) * 124 + 4
            right = x + self.width - 9
            self.create_rectangle(
                x,
                y,
                right,
                y + 114,
                outline=GREEN if on else LINE,
                width=2 if on else 1,
                fill="#effaf4" if on else "white",
            )
            note, color = status(p, now)
            draw_bed(self, x + 54, y + 64, p, color == GREEN)
            soil = f"  ·  土壤 {p['soilLevel']} 级" if p["unlocked"] else ""
            name = p["crop"]["name"] if p["crop"] else "空地" if p["unlocked"] else "未开垦"
            water = f"已浇水 {p['waterCount']}/{p['maxWaters']}" if p["crop"] else ""
            if not p["unlocked"]:
                note = f"开垦 {p.get('expandPrice','—')} 果果"
            left = farm_time(p["matureUtc"]) - now
            if p["crop"] and left > 0:
                water += f"   ·   剩 {max(1,int((left+59)//60))} 分钟"
            for text, dy, fg, size in (
                (f"{slot:02d} 号地{soil}", 19, SUB, 12),
                (name, 45, INK, 18),
                (note, 72, color, 14),
                (water, 95, SUB, 12),
            ):
                self.create_text(
                    x + 108,
                    y + dy,
                    text=text,
                    fill=fg,
                    font=(FONT, -size, "bold" if size == 18 else "normal"),
                    anchor="w",
                )
            self.create_text(
                right - 16, y + 18, text="✓" if on else "□", fill=GREEN if on else "#9aafa6", font=(FONT, -17)
            )
        self.configure(
            scrollregion=(0, 0, width, 124 * ((len(self.snapshot["plots"]) + self.cols - 1) // self.cols)),
            yscrollincrement=24,
        )


class SeedGrid(tk.Canvas):
    """商品卡片视图，轻量展示所有已开放种子。"""

    def __init__(self, parent, rows, code, choose):
        """输入 parent 为容器、rows 为 N 项商品及价格（果果）、code 为选中编码、choose 为选择回调。无返回值。"""
        super().__init__(parent, bg="white", height=140, highlightthickness=0, yscrollincrement=24)
        self.rows, self.code, self.choose = rows, code, choose
        self.bind("<Configure>", self.draw)
        self.bind("<Button-1>", self.click)
        self.bind("<MouseWheel>", lambda e: self.yview_scroll(-int(e.delta / 120) * 2, "units"))

    def click(self, event):
        """输入 event 为鼠标位置事件，坐标单位像素。选择一种商品，无返回值。"""
        index = int(self.canvasy(event.y) // 134) * self.cols + int(event.x // self.width)
        if index < len(self.rows):
            self.code = self.rows[index][0]["code"]
            self.choose(index)
            self.draw()

    def draw(self, event=None):
        """输入 event 为可选窗口尺寸事件。显示单价、成长耗时和基础净收益，无返回值。"""
        self.delete("all")
        width = self.winfo_width()
        self.cols = max(1, min(4, width // 285))
        self.width = width / self.cols
        for i, (crop, values) in enumerate(self.rows):
            name, cost, minutes, count, price, net, state = values
            x, y = (i % self.cols) * self.width + 4, (i // self.cols) * 134 + 4
            selected = self.code == crop["code"]
            self.create_rectangle(
                x,
                y,
                x + self.width - 9,
                y + 124,
                outline=GREEN if selected else LINE,
                width=2 if selected else 1,
                fill="#effaf4" if selected else "white",
            )
            draw_bed(self, x + 54, y + 57, dict(crop=crop, unlocked=True), True)
            self.create_text(
                x + 54, y + 104, text=state, font=(FONT, -12), fill=GREEN if state == "可购买" else GOLD
            )
            for text, dy, fg, size in (
                (name, 21, INK, 17),
                (f"{cost} 果果 / 包", 48, GREEN, 15),
                (f"{minutes} 分钟  ·  产量 {count} 个", 74, SUB, 12),
                (f"售价 {price}  ·  净收益 {net}", 98, SUB, 12),
            ):
                self.create_text(
                    x + 108,
                    y + dy,
                    text=text,
                    fill=fg,
                    anchor="w",
                    font=(FONT, -size, "bold" if size == 17 else "normal"),
                )
        self.configure(scrollregion=(0, 0, width, 134 * ((len(self.rows) + self.cols - 1) // self.cols)))
