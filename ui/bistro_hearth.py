"""手动烹饪场景。底图、温度刻度与动效分层，火力变化只影响显示。"""
from functools import lru_cache
from math import exp, pi, sin
from pathlib import Path
from random import Random
import tkinter as tk

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk

from ui.dpi import font, on_scale, px, work_area
from ui.theme import palette


KITCHEN = Path(__file__).parent / "scenes" / "hearth.png"
WIDTH, HEIGHT = 552, 310
CX, TOP, BOTTOM = 462, 55, 255
# 坐标基于画布中的液面空隙，避开食材与锅沿。
SPRINGS = ((91, 130), (182, 137), (130, 105), (252, 115), (194, 113), (157, 128),
           (235, 151), (301, 137), (135, 146), (268, 107), (213, 146), (80, 113))


def level(value):
    """火候表由低到高，绿区和目标都使用站点的 0 至 1000 标度。"""
    return BOTTOM - (BOTTOM - TOP) * value / 1000


def kitchen(size):
    with Image.open(KITCHEN) as source:
        return source.convert("RGB").resize(size, Image.Resampling.LANCZOS)


def vapor(t, intensity):
    """不同高度的蒸汽受不同方向的气流影响，在弯折、扩散之后淡出。"""
    image = Image.new("RGBA", (326, 163))
    pen = ImageDraw.Draw(image)
    for i, (x, y) in enumerate(((74, 125), (123, 110), (176, 135), (222, 113), (268, 139))):
        phase = i*3.79 + t*1.54
        height = (71 + 16*sin(phase*.6)) * (.77 + intensity*.31)
        for k in range(30):
            u = k/30
            drift = sin(phase - u*7) * (3 + u*12) + u*12*sin(phase*.35)
            left = x + drift
            top = y - height*u
            r = 2 + 12*u + sin(phase-u*9)*1.8
            opacity = int((45 + 36*intensity) * sin(pi*u)**.8 * (.78+.22*sin(phase-5*u)))
            pen.ellipse((left-r, top-r, left+r, top+r), fill=(255, 247, 212, opacity))
    # 只模糊透明度，避免暗色轮廓。
    alpha = image.getchannel("A").filter(ImageFilter.GaussianBlur(3))
    image.paste((255, 246, 219), (0, 0, *image.size))
    image.putalpha(alpha)
    return image


def broth(t, strength):
    """气泡从液面升起、破裂，再向外扩散成一圈椭圆波纹。"""
    image = Image.new("RGBA", (600, 168))
    pen = ImageDraw.Draw(image)
    for i, (x, y) in enumerate(SPRINGS):
        phase = (t*(.72 + (i % 5)*.06) + i*.618) % 1
        if phase > .87 or strength <= 0:
            continue
        x, y = (x-46+1.5*sin(t*2+i))*2, (y-82)*2
        r = (8 + 4*strength + i % 4) * min(1, phase*2.3)
        if phase < .5:
            bounds = (x-r, y-r, x+r, y+.25*r)
            pen.ellipse(bounds, (241, 159, 42, 105), (255, 226, 129, 210), 1)
            pen.arc(bounds, 203, 297, (255, 251, 215, 248), 2)
            pen.ellipse((x-.6*r, y-.77*r, x-.3*r, y-.53*r), (255, 253, 230, 242))
        else:
            u = (phase-.5)/.37
            r *= 1 + 1.2*u
            pen.ellipse((x-r, y-r*.34, x+r, y+r*.34), outline=(255, 248, 182, int(190*(1-u))), width=2)
    return image


@lru_cache(maxsize=1)
def coals():
    """只生成一次热量分布和可循环的气流纹理，运行时让不同尺度的气流向上错动。"""
    rng = Random(413)

    def currents(width, period, amplitude):
        grid = Image.new("L", (width, period+16))
        grid.putdata([rng.randrange(128-amplitude, 129+amplitude) for _ in range(width*period)])
        grid.paste(grid.crop((0, 0, width, 16)), (0, period))
        scaled = grid.resize((222, 512+8192//period), Image.Resampling.BICUBIC)
        return scaled.crop((0, 12, 222, 606))

    # 炉膛中间热、两侧冷。焰根随木炭的起伏分布。
    heat = Image.new("L", (222, 74))
    field = []
    for y in range(74):
        for x in range(222):
            edge = abs((x-111)/89)
            root = 63 + 3*sin(x*.14) + 1.2*sin(x*.47)
            height = root - y
            value = (220 - 140*edge**4 - 3.5*max(0, height) - 6*max(0, 16+16*edge**2-y)
                     + 24*sin(x*.18+y*.055) + 18*sin(x*.31-y*.11) - 30*max(0, -height))
            field.append(max(0, int(value)))
    heat.putdata(field)
    # 由半透明红焰过渡到淡金色焰心。
    ramp = [(0, (225, 40, 0, 0)), (77, (245, 53, 0, 0)), (116, (251, 62, 1, 111)),
            (151, (255, 105, 4, 208)), (203, (255, 181, 30, 239)), (255, (255, 242, 148, 255))]
    colors = []
    for (lo, a), (hi, b) in zip(ramp, ramp[1:]):
        colors.extend(tuple(round(v + (w-v)*(i-lo)/(hi-lo)) for v, w in zip(a, b)) for i in range(lo, hi))
    colors.append(ramp[-1][1])
    return heat, currents(20, 32, 74), currents(45, 64, 44), tuple(zip(*colors))


def fire(t, strength):
    heat, coarse, fine, colors = coals()
    field = heat
    for texture, speed in ((coarse, 58), (fine, 89)):
        top = int(t*speed) % 512
        field = ImageChops.add(field, texture.crop((0, top, 222, top+74)), offset=-128)
    height = round(21 + 53*strength)
    field = field.resize((222, height), Image.Resampling.BILINEAR)
    flames = Image.merge("RGBA", [field.point(table) for table in colors])
    image = Image.new("RGBA", (222, 82))
    image.paste(flames, (0, 70-height))
    glow = Image.new("RGBA", image.size, "#ff7207")
    glow.putalpha(image.getchannel("A").filter(ImageFilter.GaussianBlur(6)))
    glow.alpha_composite(image)
    sparks = Image.new("RGBA", image.size)
    pen = ImageDraw.Draw(sparks)
    for i in range(13):
        phase = (t*(.63 + i % 4*.1)+i*.41) % 1
        x = 44 + (i*53 % 128) + sin(t*3+i)*5
        y = 66 - phase*(24+28*strength)
        pen.line((x, y, x+sin(i), y+2), fill=(255, 219, 116, int(210*(1-phase))))
    glow.alpha_composite(sparks)
    return glow


def instrument(band, size):
    """表盘、目标指针和绿区按当前 DPI 缓存，指针两侧的小三角正对目标值。"""
    face = Image.new("RGBA", (420, 888))
    d = ImageDraw.Draw(face)
    d.rounded_rectangle((2, 2, 417, 885), 84, "#082822df", "#f3ca7880", 3)
    d.rounded_rectangle((97, 91, 324, 797), 75, "#051d1c", "#558376", 4)
    d.rounded_rectangle((109, 103, 312, 785), 65, "#193e39")
    for i in range(21):
        y = 744 - 30*i
        major = i % 5 == 0
        color = ("#9cd9ff", "#9ae6dd", "#d2f0b5", "#ffc677", "#ff9264")[i//5]
        for x in (32, 349):
            length = 40 if major else 23
            start = x if major or x > 100 else x+17
            d.rounded_rectangle((start, y-3, start+length, y+3), 3, color if major else "#65897f")
        d.ellipse((207, y-3, 213, y+3), "#427566")
    # 移动目标用暖金色小锅，绿区保留亮边与中线，脱离时仍能看清两者。
    pin = Image.new("RGBA", (270, 102))
    d = ImageDraw.Draw(pin)
    for x, sign in ((2, 1), (268, -1)):
        d.polygon((x, 32, x+sign*25, 51, x, 70), "#ffe8a1")
    d.rounded_rectangle((153, 39, 225, 60), 10, "#ffb344", "#5a301b", 5)
    d.ellipse((63, 13, 183, 93), "#dc761b", "#52291a", 6)
    d.ellipse((63, 11, 183, 76), "#e67f15", "#fff0b3", 6)
    d.ellipse((77, 26, 169, 68), "#ab501e")
    d.ellipse((81, 36, 165, 68), "#ffd453")
    d.ellipse((96, 38, 121, 47), "#fff6cb")
    height = max(2, round(band * .6))
    zone = Image.new("RGBA", (174, height))
    d = ImageDraw.Draw(zone)
    d.rounded_rectangle((0, 0, 173, height-1), 28, "#169560", "#80f4ae", 6)
    if height > 76:
        for y in (15, height-21):
            d.rounded_rectangle((58, y, 116, y+5), 2, "#a6ffd2")
    return tuple(img.resize((size(w), max(1, size(img.height/3))), Image.Resampling.LANCZOS)
                 for img, w in ((face, 140), (zone, 58), (pin, 90)))


class Hearth(tk.Canvas):
    def __init__(self, parent, band):
        super().__init__(parent, bg=palette.PAPER, bd=0, highlightthickness=0)
        self.band = band
        self.strength, self.clock, self.previous = .24, 0., None
        self.last = None
        on_scale(self, self.layout)

    def layout(self):
        compact = work_area(self)[1] < px(580)
        self.unit = lambda n: px(n*(.84 if compact else 1))
        u = self.unit
        self.delete("all")
        self.configure(width=u(WIDTH), height=u(HEIGHT))
        self.images, self.layers = {}, {}
        bg = kitchen((u(WIDTH), u(HEIGHT)))
        mask = Image.new("L", bg.size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, bg.width-1, bg.height-1), u(15), fill=255)
        bg.putalpha(mask)
        self.sprite("kitchen", bg, 0, 0)
        face, zone, pin = instrument(self.band, u)
        self.sprite("dial", face, CX-70, 7)
        self.sprite("zone", zone, CX, 155, "center")
        self.sprite("pin", pin, CX, 155, "center")
        for y, title, color in ((26, "高温", "#ffc278"), (284, "低温", "#a5dbf8")):
            self.create_text(u(CX), u(y), fill=color, text=title, font=font(self, 12, True))
        self.check = self.create_line(u(CX-16), u(156), u(CX-5), u(168), u(CX+16), u(142),
                                      width=u(5), fill="#90f8bc", capstyle="round", joinstyle="round", state="hidden")
        if self.last:
            self.draw(*self.last)

    def sprite(self, name, image, x, y, anchor="nw"):
        photo = ImageTk.PhotoImage(image, master=self)
        self.images[name] = photo
        u = self.unit
        if name not in self.layers:
            self.layers[name] = self.create_image(u(x), u(y), image=photo, anchor=anchor)
        else:
            self.itemconfigure(self.layers[name], image=photo)

    def draw(self, now, held, center, target, remaining):
        self.last = now, held, center, target, remaining
        dt = 0 if self.previous is None else max(0, min(.15, now-self.previous))
        self.previous = now
        desired = 0 if remaining <= 0 else 1 if held else .23
        self.strength += (desired - self.strength) * (1 - exp(-dt*8))
        self.clock += dt * (.65 + self.strength*.85)
        u = self.unit
        for name, value in (("zone", center), ("pin", target)):
            self.coords(self.layers[name], u(CX), u(level(value)))
            self.itemconfigure(self.layers[name], state="normal" if remaining > 0 else "hidden")
        self.itemconfigure(self.check, state="hidden" if remaining > 0 else "normal")
        # 烟汽比炉火消散慢。只重绘小区域，避免在控火输入时重采样整张底图。
        strength = self.strength if remaining > 0 else max(0, self.strength + remaining*.24)
        steam = vapor(self.clock, .32 + self.strength)
        self.sprite("steam", steam.resize((u(326), u(163)), Image.Resampling.BILINEAR), 26, 0)
        for name, image, x, y, w, h in (("broth", broth(self.clock, strength), 46, 82, 300, 84),
                                        ("fire", fire(self.clock, strength), 79, 219, 222, 82)):
            if remaining <= 0:
                opacity = max(0., 1 + remaining*(2 if name == "fire" else .8))
                image.putalpha(image.getchannel("A").point(lambda alpha: alpha*opacity))
            small = image.resize((u(w), u(h)), Image.Resampling.BILINEAR)
            self.sprite(name, small, x, y)
