"""页面插画。左边保留实色控件区，右边按画面焦点裁切，只在显示或尺寸变化时绘制。"""

from pathlib import Path
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from ui.dpi import on_scale, px
from ui.theme import palette

_ROOT = Path(__file__).parent
# 文件，文字区底色，画面最宽比例，垂直裁切位置（0 为保留顶部，1 为保留底部）。
SCENES = {
    "normal": ("scenes/schedule.png", "#07494b", 4.85, .32),
    "makeup": ("scenes/makeup.png", "#172854", 4.15, .06),
    "farm": ("scenes/farm.png", "#164533", 4.40, .52),
    "bistro": ("scenes/bistro.png", "#204737", 4.10, .52),
    "cultivation": ("scenes/cultivation.png", "#edf8f1", 3, .5),
    "fishing": ("fishing_lake.png", "#073e43", 4.55, .5),
}


class Scene(tk.Canvas):
    """按显示尺寸缓存背景，支持在画布上叠加动态数据或原生控件。"""

    def __init__(self, parent, kind, height, bg=None):
        super().__init__(parent, height=px(height), width=1, bg=bg or palette.BG, highlightthickness=0)
        self.filename, self.base, self.aspect, self.focus = SCENES[kind]
        self.kind = kind
        if kind == "cultivation":
            self.base = palette.CULTIVATION
        self.art = self.photo = self.size = None
        self.bind("<Configure>", self.draw)

    def hola_theme(self):
        if self.kind == "cultivation":
            self.base = palette.CULTIVATION
        self.size = None
        self.draw()

    def backdrop(self, width, height, reserve=0):
        if self.art is None:
            with Image.open(_ROOT / self.filename) as src:
                self.art = src.convert("RGB")
        scene = Image.new("RGB", (width, height), self.base)
        # 耕种小卡片可比原图窄，优先展示右侧的果篮和猫。
        ratio = self.art.width / self.art.height
        size = max(round(height * ratio), min(width, round(height * self.aspect)))
        picture = self.art.resize((size, round(size / ratio)), Image.Resampling.LANCZOS)
        if palette.dark:
            picture = Image.blend(picture, Image.new("RGB", picture.size, self.base), .25)
        x = width - size
        y = round((height - picture.height) * self.focus)
        start = max(0, reserve - x)
        fade = max(round(size * .10), round(size * .40) - start)
        mask = Image.new("L", (size, 1))
        mask.putdata([max(0, min(255, round(255 * (i-start) / fade))) for i in range(size)])
        scene.paste(picture, (x, y), mask.resize(picture.size))
        corners = Image.new("L", (width, height))
        ImageDraw.Draw(corners).rounded_rectangle((0, 0, width-1, height-1), px(15), fill=255)
        scene.putalpha(corners)
        return ImageTk.PhotoImage(scene, master=self)

    def draw(self, event=None, reserve=0):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            return
        if (w, h, reserve) != self.size:
            self.photo = self.backdrop(w, h, reserve)
            self.size = w, h, reserve
        self.delete("all")
        self.create_image(0, 0, image=self.photo, anchor="nw")


class PageBanner(Scene):
    """随可用高度收窄的功能页标题，或与账户卡等高的每日耕种区。"""

    def __init__(self, parent, kind):
        self.compact = kind == "cultivation"
        super().__init__(parent, kind, 162 if self.compact else 150, palette.PAPER if self.compact else palette.BG)
        self.content = tk.Frame(self, bg=self.base)
        self.content.bind("<Configure>", self.draw)
        if not self.compact:
            parent.bind("<Configure>", self.resize, add="+")
        on_scale(self, self.resize)

    def resize(self, event=None):
        offset = px(18 if self.compact else 24)
        self.content.place(x=offset, rely=.5, anchor="w")
        if self.compact:
            height = px(162)
        else:
            height = min(px(154), max(px(98), self.master.winfo_height() - px(426)))
        if self.winfo_reqheight() != height:
            self.configure(height=height)

    def draw(self, event=None):
        super().draw(reserve=self.content.winfo_x() + self.content.winfo_width() + px(4))
