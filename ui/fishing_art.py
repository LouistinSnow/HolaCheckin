"""渔场页的湖景、耐心刻度与按鱼种着色的列表图标。所有尺寸随窗口缩放。"""

from datetime import datetime
import re

from PIL import Image, ImageDraw, ImageTk

from core.angling import GREEN_START, RED_START, YELLOW_START, timestamp
from core.settings import BEIJING
from ui.dpi import font, px
from ui.notices import fit
from ui.scenery import Scene
from ui.theme import PAPER


class Lake(Scene):
    def __init__(self, parent):
        super().__init__(parent, "fishing", 184)
        self.home = None
        self.meter = None
        self.info_width = px(260)

    def set_meter(self, meter):
        """收线期间临时显示本机估算，离开搏鱼阶段后恢复耐心条。"""
        if self.meter != meter:
            self.meter = meter
            self.draw()

    def draw_tension(self, x, y, length, baseline):
        meter = self.meter
        tension = max(0, min(100, meter["tension"]))
        segments = ((0, GREEN_START, "#72caff"), (GREEN_START, YELLOW_START, "#6be0ad"),
                    (YELLOW_START, RED_START, "#ffd66d"), (RED_START, 100, "#ff8175"))
        for low, high, color in segments:
            self.create_rectangle(x + length * low / 100, baseline, x + length * high / 100 - px(2),
                                  baseline + px(7), fill=color, outline="")
        cursor = x + (length - px(2)) * tension / 100
        self.create_rectangle(cursor-px(2), baseline-px(4), cursor+px(2), baseline+px(11),
                              fill=PAPER, outline="#073e43")
        self.create_text(x, y, anchor="w", text=f"预估张力   {tension}%", fill=PAPER, font=font(self, 14, True))
        if meter["held"]:
            label, color = "收线", "#a3efc6"
        elif tension >= RED_START:
            label, color = "保持松线", "#ffac9e"
        else:
            label, color = ("预计拉力增强 · 松线" if meter["surge"] else "松线卸力"), "#ffe2a4"
        self.create_text(x+length, y, anchor="e", text=label, font=font(self, 14, True), fill=color)

    def draw(self, event=None):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            return
        home = self.home
        if home:
            rules = home["rules"]
            rod = next((r["name"] for r in rules["rods"] if int(r["level"]) == int(home["rodLevel"])), "鱼竿")
            exp = f"{home['experience']} / {home['nextExperience']}" if home["nextExperience"] is not None else "已满级"
            info = f"{rod}  Lv. {home['rodLevel']}     ·     经验  {exp}"
            info = fit(info, font(self), min(px(330), w//3))
            self.info_width = font(self).measure(info)
        # 为升级按钮保留实色背景，避免圆角处露出深色方块。
        super().draw(event, reserve=self.info_width + px(150) if home else 0)
        x = px(26)
        self.create_text(x, h*.22, anchor="w", text="果果渔场", fill=PAPER, font=font(self, 26, True))
        if not home:
            self.create_text(x, h*.56, anchor="w", text="选择目标鱼，自动匹配钓点和鱼饵",
                             fill="#ceede8", font=font(self, 15))
            return
        level = "Lv. " + str(home["level"])
        self.create_text(x+px(120), h*.23, anchor="w", text=level, font=font(self, 16, True), fill="#ffe2a4")
        self.create_text(x, h*.45, anchor="w", text=info,
                         font=font(self), fill="#c9e5e4")
        length = min(px(290), int(w * .31))
        if self.meter:
            self.draw_tension(x, h*.68, length, h*.82)
            return
        value, capacity = int(home["patience"]), max(1, int(rules["patienceCapacity"]))
        self.create_text(x, h*.68, anchor="w", text=f"耐心   {value} / {capacity}",
                         font=font(self, 14, True), fill=PAPER)
        next_time = home.get("nextPatienceUtc")
        hint = "已回满" if value >= capacity else "恢复中"
        if next_time and value < capacity:
            hint = datetime.fromtimestamp(timestamp(next_time), BEIJING).strftime("%H:%M 恢复 1 点")
        self.create_text(x+length, h*.68, anchor="e", text=hint, font=font(self, 13), fill="#b1ebd4")
        count = min(20, capacity)
        for i in range(count):
            left = x + length * i / count
            right = x + length * (i+1) / count - px(3)
            self.create_rectangle(left, h*.82, right, h*.82+px(6), fill="#387071", outline="")
            amount = min(1, value * count / capacity - i)
            if amount > 0:
                self.create_rectangle(left, h*.82, left+(right-left)*amount, h*.82+px(6),
                                      fill="#8ce5bb", outline="")


def fish_icon(parent, fish, checked=None, scale=1):
    """列表鱼形采用站点配色，允许不同体型，忽略无效颜色。"""
    color = fish.get("color", "")
    if not re.fullmatch("#[0-9a-fA-F]{6}", color):
        color = "#2b9985"
    body = Image.new("RGBA", (192, 144))
    pen = ImageDraw.Draw(body)
    pen.rounded_rectangle((0, 0, 191, 143), 36, "#eff7f5")
    slim = (int(fish.get("shape", 0)) % 3) * 7
    pen.polygon(((118, 73), (164, 38), (157, 72), (167, 108)), fill=color)
    pen.polygon(((66, 53), (108, 19+slim), (118, 54)), fill=color)
    pen.ellipse((24, 34+slim, 138, 110-slim), fill=color)
    pen.ellipse((28, 52+slim, 132, 110-slim), fill="#ffdfaa")
    pen.ellipse((24, 34+slim, 137, 95-slim), fill=color)
    pen.polygon(((78, 74), (111, 69), (99, 93)), fill="#ffcb79")
    pen.ellipse((47, 57, 67, 77), fill=PAPER)
    pen.ellipse((50, 60, 62, 73), fill="#16353d")
    width = 48
    if checked is not None:
        width += 26
        row = Image.new("RGBA", (width * 4, 144))
        row.paste(body, (104, 0))
        pen = ImageDraw.Draw(row)
        pen.rounded_rectangle((1, 39, 66, 104), 15, "#08684e" if checked else PAPER,
                              outline="#08684e" if checked else "#9bb5ae", width=5)
        if checked:
            pen.line((15, 72, 28, 85, 53, 58), fill=PAPER, width=8, joint="curve")
        body = row
    size = px(width * scale), px(36 * scale)
    return ImageTk.PhotoImage(body.resize(size, Image.Resampling.LANCZOS), master=parent)
