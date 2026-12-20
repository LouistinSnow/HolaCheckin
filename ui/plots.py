"""农场和种子商店的卡片视图，随窗口宽度调整列数。"""

from datetime import datetime
from time import monotonic
import tkinter as tk
from PIL import ImageTk

from core.settings import BEIJING
from core.farm import farm_time
from ui.theme import palette
from ui.dpi import factor, font, px
from ui.crops import bed_icon
from ui.atlas_art import CROPS, thumbnail


def status(plot, now):
    """输入 plot 为地块，now 为服务器 Unix 秒。输出状态文字和颜色两个字符串（无单位）。"""
    if not plot["unlocked"]:
        return "未开垦", palette.SUB
    if not plot["crop"]:
        return "等待播种", palette.SUB
    due = farm_time(plot["matureUtc"])
    if due and due <= now:
        return "● 已成熟", palette.GREEN
    if due:
        days = (
            datetime.fromtimestamp(due, BEIJING).date() - datetime.fromtimestamp(now, BEIJING).date()
        ).days
        stamp = datetime.fromtimestamp(due, BEIJING).strftime("%m-%d %H:%M" if days else "%H:%M")
        return stamp + " 成熟", palette.INK
    return "生长中", palette.GOLD


def draw_bed(canvas, x, y, plot, mature):
    """地块和商店使用相同的本地插画。缩放坐标由画布处理，图像按实际像素生成。"""
    crop = plot.get("crop") or {}
    if not plot["unlocked"]:
        state = "locked"
    elif not crop:
        state = "empty"
    else:
        state = "ripe" if mature else "growing"
    key = (crop.get("code") or "", crop.get("name") or "", state, px(96), px(90))
    if key not in canvas.icons:
        canvas.icons[key] = ImageTk.PhotoImage(bed_icon(*key), master=canvas)
    canvas.create_image(x, y - 12, image=canvas.icons[key])


class FarmGrid(tk.Canvas):
    """画布的布局与命中测试共用逻辑坐标，字体按原生像素渲染。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icons = {}
        self.hola_scale = self.rescale

    def rescale(self):
        self.icons.clear()
        self.draw()

    def tile_at(self, event):
        return int(self.canvasy(event.y) / factor() // self.pitch) * self.cols + int(
            event.x / factor() // self.width
        )

    def finish_grid(self, count):
        scale = factor()
        if scale != 1:
            self.scale("all", 0, 0, scale, scale)
        height = self.pitch * ((count + self.cols - 1) // self.cols)
        self.configure(scrollregion=(0, 0, self.winfo_width(), px(height)), yscrollincrement=px(24))


class PlotGrid(FarmGrid):
    """支持多选和滚动的自家地块卡片。"""

    def __init__(self, parent, snapshot, selected, changed):
        """输入 parent 为容器、snapshot 为农场快照、selected 为地块编号集合、changed 为选择回调，无单位。无返回值。"""
        super().__init__(parent, bg=palette.PAPER, highlightthickness=0, height=px(150))
        self.pitch = 132
        self.snapshot, self.selected, self.changed = snapshot, selected, changed
        self.received = monotonic()
        self.bind("<Configure>", self.draw)
        self.bind("<MouseWheel>", lambda e: self.yview_scroll(-int(e.delta / 120) * 2, "units"))
        self.bind("<Button-1>", self.click)

    def click(self, event):
        """输入 event 为点击事件，位置单位为像素。无返回值。"""
        index = self.tile_at(event)
        if 0 <= index < len(self.snapshot["plots"]):
            slot = int(self.snapshot["plots"][index]["slot"])
            self.selected.symmetric_difference_update({slot})
            self.draw()
            self.changed()

    def draw(self, event=None):
        """按视口重新绘制卡片。event 为可选窗口尺寸事件，无返回值。"""
        self.delete("all")
        width = self.winfo_width() / factor()
        # 小窗口给插画留出空间后，仍尽量展示两行完整地块。点击与滚动沿用同一行高。
        self.pitch = max(110, min(132, int(self.winfo_height() / (2 * factor()))))
        spacing = self.pitch / 132
        self.cols = max(1, min(4, int(width // 275)))
        self.width = width / self.cols
        now = farm_time(self.snapshot["serverUtc"]) + monotonic() - self.received
        for i, p in enumerate(self.snapshot["plots"]):
            slot = int(p["slot"])
            on = slot in self.selected
            x, y = (i % self.cols) * self.width + 4, (i // self.cols) * self.pitch + 4
            right = x + self.width - 9
            note, color = status(p, now)
            self.create_rectangle(
                x,
                y,
                right,
                y + self.pitch - 10,
                outline=palette.GREEN if on else palette.LINE,
                width=px(2) if on else 1,
                fill=palette.CHECKED if on else palette.STRIPE if color == palette.GREEN else palette.PAPER,
            )
            draw_bed(self, x + 54, y + 64 * spacing, p, color == palette.GREEN)
            soil = f"  ·  土壤 {p['soilLevel']} 级" if p["unlocked"] else ""
            name = p["crop"]["name"] if p["crop"] else "空地" if p["unlocked"] else "未开垦"
            water = f"已浇水 {p['waterCount']}/{p['maxWaters']}" if p["crop"] else ""
            if not p["unlocked"]:
                note = f"开垦 {p.get('expandPrice','—')} 果果"
            mature = farm_time(p["matureUtc"])
            left = mature - now
            if p["crop"] and left > 0:
                water += f"   ·   剩 {max(1,int((left+59)//60))} 分钟"
            start = farm_time(p.get("plantedUtc"))
            if p["crop"] and mature > start > 0:
                progress = min(1, max(0, (now - start) / (mature - start)))
                a, b = x + 16, right - 16
                bottom = y + self.pitch - 18
                self.create_rectangle(a, bottom-4, b, bottom, fill=palette.LINE, outline="")
                self.create_rectangle(a, bottom-4, a+(b-a)*progress, bottom, fill="#36a476", outline="")
            for text, dy, fg, size in (
                (f"{slot:02d} 号地{soil}", 19, palette.SUB, 12),
                (name, 45, palette.INK, 18),
                (note, 72, color, 14),
                (water, 95, palette.SUB, 12),
            ):
                self.create_text(
                    x + 108,
                    y + dy * spacing,
                    text=text,
                    fill=fg,
                    font=font(self, size, size == 18),
                    anchor="w",
                )
            self.create_text(
                right - 16, y + 18 * spacing, text="✓" if on else "□", fill=palette.GREEN if on else "#9aafa6", font=font(self, 17)
            )
        self.finish_grid(len(self.snapshot["plots"]))


class SeedGrid(FarmGrid):
    """商品卡片视图，轻量展示所有已开放种子。"""

    def __init__(self, parent, rows, code, choose):
        """输入 parent 为容器、rows 为 N 项商品及价格（果果）、code 为选中编码、choose 为选择回调。无返回值。"""
        super().__init__(parent, bg=palette.PAPER, height=px(140), highlightthickness=0)
        self.pitch = 134
        self.rows, self.code, self.choose = rows, code, choose
        self.bind("<Configure>", self.draw)
        self.bind("<Button-1>", self.click)
        self.bind("<MouseWheel>", lambda e: self.yview_scroll(-int(e.delta / 120) * 2, "units"))

    def click(self, event):
        """输入 event 为鼠标位置事件，坐标单位像素。选择一种商品，无返回值。"""
        index = self.tile_at(event)
        if 0 <= index < len(self.rows):
            self.code = self.rows[index][0]["code"]
            self.choose(index)
            self.draw()

    def draw(self, event=None):
        """输入 event 为可选窗口尺寸事件。显示单价、成长耗时和基础净收益，无返回值。"""
        self.delete("all")
        width = self.winfo_width() / factor()
        self.cols = max(1, min(4, int(width // 285)))
        self.width = width / self.cols
        for i, (crop, values) in enumerate(self.rows):
            name, cost, minutes, count, price, net, state = values
            x, y = (i % self.cols) * self.width + 4, (i // self.cols) * self.pitch + 4
            selected = self.code == crop["code"]
            self.create_rectangle(
                x,
                y,
                x + self.width - 9,
                y + 124,
                outline=palette.GREEN if selected else palette.LINE,
                width=px(2) if selected else 1,
                fill=palette.CHECKED if selected else palette.PAPER,
            )
            key = crop["code"], px(84), px(74)
            if key not in self.icons:
                self.icons[key] = ImageTk.PhotoImage(thumbnail(CROPS.get(key[0]), *key[1:]), master=self)
            self.create_image(x + 54, y + 47, image=self.icons[key])
            self.create_text(
                x + 54, y + 104, text=state, font=font(self, 12), fill=palette.GREEN if state == "可购买" else palette.GOLD
            )
            for text, dy, fg, size in (
                (name, 21, palette.INK, 17),
                (f"{cost} 果果 / 包", 48, palette.GREEN, 15),
                (f"{minutes} 分钟  ·  产量 {count} 个", 74, palette.SUB, 12),
                (f"售价 {price}  ·  净收益 {net}", 98, palette.SUB, 12),
            ):
                self.create_text(
                    x + 108,
                    y + dy,
                    text=text,
                    fill=fg,
                    anchor="w",
                    font=font(self, size, size == 17),
                )
        self.finish_grid(len(self.rows))
