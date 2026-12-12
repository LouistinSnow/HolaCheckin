"""农场与种子商店共用的本地作物小图。按作物轮廓绘制，支持高 DPI 和离线显示。"""

from hashlib import sha256
from math import cos, hypot, pi, sin

from PIL import Image, ImageDraw


# 先匹配较长的品种名，避免将胡萝卜、樱桃萝卜识别成普通萝卜。
_NAMES = {
    "carrot": ("胡萝卜", "红萝卜"),
    "daikon": ("白萝卜", "白玉萝卜", "萝卜", "turnip"),
    "radish": ("樱桃萝卜", "水萝卜", "小红萝卜", "甜菜", "beet"),
    "sweetpotato": ("红薯", "番薯", "地瓜", "紫薯"),
    "potato": ("土豆", "马铃薯", "洋芋"),
    "onion": ("洋葱", "紫葱"),
    "garlic": ("大蒜", "蒜头"),
    "corn": ("玉米", "苞米", "maize"),
    "wheat": ("小麦", "麦子", "麦穗", "麦"),
    "barley": ("大麦", "燕麦", "oat"),
    "rice": ("水稻", "稻谷", "大米", "稻米", "稻", "paddy"),
    "cotton": ("棉花", "彩棉"),
    "sunflower": ("向日葵", "葵花"),
    "tomato": ("西红柿", "番茄", "圣女果"),
    "strawberry": ("草莓",),
    "grape": ("葡萄", "提子"),
    "blueberry": ("蓝莓",),
    "cherry": ("樱桃", "车厘子"),
    "eggplant": ("茄子", "紫茄", "aubergine"),
    "chili": ("辣椒", "朝天椒", "小米椒", "chilli"),
    "pepper": ("青椒", "彩椒", "甜椒", "灯笼椒", "bellpepper"),
    "cucumber": ("黄瓜", "青瓜", "丝瓜"),
    "pumpkin": ("南瓜", "金瓜"),
    "watermelon": ("西瓜",),
    "melon": ("哈密瓜", "甜瓜", "香瓜"),
    "pineapple": ("菠萝", "凤梨"),
    "apple": ("苹果",),
    "orange": ("橙子", "橘子", "柑橘", "蜜桔", "柑桔"),
    "peach": ("桃子", "水蜜桃", "蜜桃", "蟠桃"),
    "broccoli": ("西兰花", "绿花菜"),
    "cauliflower": ("花椰菜", "菜花", "花菜"),
    "cabbage": ("卷心菜", "包菜", "甘蓝", "圆白菜", "大头菜"),
    "bokchoy": ("白菜", "青菜", "油菜", "小青菜", "pakchoi"),
    "lettuce": ("生菜", "莴苣", "菠菜"),
    "pea": ("豌豆", "荷兰豆", "毛豆"),
    "soybean": ("黄豆", "大豆", "豆角", "四季豆"),
    "mushroom": ("蘑菇", "香菇", "松茸", "菌菇"),
}
_CODES = {alias: kind for kind, aliases in _NAMES.items() for alias in (kind, *aliases)}
_MATCHES = sorted((key for key in _CODES if not key.isascii()), key=len, reverse=True)


def crop_kind(code, name):
    """先识别完整名称与编码，再匹配带有前后缀的品种。"""
    code = code.lower().strip().replace("-", "").replace("_", "")
    name = name.lower().replace(" ", "").replace("-", "").replace("_", "")
    return (
        _CODES.get(name)
        or _CODES.get(code)
        or next((_CODES[key] for key in _MATCHES if key in name), "special")
    )


class _Bed:
    """以 96 × 90 为设计尺寸，最后一次性抗锯齿采样到当前屏幕。"""

    def __init__(self):
        self.image = Image.new("RGBA", (384, 360))
        self.pen = ImageDraw.Draw(self.image)
        self.zoom = 1

    def point(self, x, y):
        return (round(4 * (48 + (x - 48) * self.zoom)), round(4 * (63 + (y - 63) * self.zoom)))

    def oval(self, x, y, rx, ry, color):
        self.pen.ellipse((self.point(x - rx, y - ry), self.point(x + rx, y + ry)), fill=color)

    def poly(self, color, *points):
        self.pen.polygon([self.point(*p) for p in points], fill=color)

    def line(self, color, width, *points):
        self.pen.line(
            [self.point(*p) for p in points],
            fill=color,
            width=max(1, round(width * 4 * self.zoom)),
            joint="curve",
        )

    def soil(self, locked):
        self.oval(48, 72, 41, 15, "#22463025")
        self.poly("#844328", (4, 55), (48, 74), (48, 86), (6, 66), (4, 63))
        self.poly("#aa5e30", (48, 74), (92, 55), (92, 63), (90, 66), (48, 86))
        self.poly("#79ad43" if locked else "#efb664", (4, 55), (48, 34), (92, 55), (48, 77))
        self.poly("#9fcf61" if locked else "#cc8344", (8, 55), (48, 36), (88, 55), (48, 74))
        for i in range(4):
            x, y = 17 + i * 10, 52 - i * 4.8
            self.line("#76b347" if locked else "#ac6031", 2.6, (x, y), (x + 34, y + 16))
            self.line("#b6dd75" if locked else "#e9a357", 1.5, (x, y - 2), (x + 34, y + 14))
        for x, y in ((15, 63), (27, 70), (44, 80), (66, 74), (76, 67), (86, 62)):
            self.oval(x, y, 1.7, 1, "#da925a")
        if locked:
            self.pen.rounded_rectangle((153, 124, 231, 211), 36, outline="#40584b", width=17)
            self.pen.rounded_rectangle((128, 174, 256, 259), 15, fill="#c48429")
            self.pen.rounded_rectangle((128, 166, 256, 246), 15, fill="#ffca5e")
            self.oval(48, 50, 3.2, 3.2, "#79512a")
            self.line("#79512a", 3, (48, 50), (48, 56))

    def leaf(self, x, y, tx, ty, width, dark="#28733e", light="#7cbf37"):
        """朝向叶尖的两片叶肉，保留主叶脉与受光面的明暗差。"""
        dx, dy = tx - x, ty - y
        k = width / hypot(dx, dy)
        for side, color in ((1, dark), (-1, light)):
            edge = []
            for t in (0, 0.18, 0.39, 0.62, 0.83, 1):
                bend = k * sin(t * pi) * side
                edge.append((x + t * dx - bend * dy, y + t * dy + bend * dx))
            self.poly(color, *edge)

    def foliage(self, x, y, size):
        for dx, dy in ((-1, -0.6), (0.92, -0.8), (-0.22, -1.25), (0.72, -0.28)):
            self.leaf(x, y, x + dx * size, y + dy * size, size * 0.27)

    def fruit(self, x, y, rx, ry, dark, light):
        self.oval(x, y, rx, ry, dark)
        self.oval(x - rx * 0.12, y - ry * 0.15, rx * 0.86, ry * 0.81, light)
        self.oval(x - rx * 0.4, y - ry * 0.45, rx * 0.21, ry * 0.15, "#fff4c9")

    def star(self, x, y, radius, color):
        points = []
        for i in range(10):
            r = radius * (0.43 if i % 2 else 1)
            points.append((x + cos(i * pi / 5) * r, y + sin(i * pi / 5) * 0.7 * r))
        self.poly(color, *points)

    def roots(self, kind):
        for x, y, lean in ((33, 48, -6), (63, 48, 5), (48, 59, 2)):
            self.foliage(x, y - 9, 17)
            if kind in ("radish", "onion", "garlic"):
                dark, light = {
                    "radish": ("#b62352", "#f24d65"),
                    "onion": ("#7b416e", "#c276a3"),
                    "garlic": ("#c6ac98", "#fffce2"),
                }[kind]
                if kind == "radish":
                    self.line("#fff9dc", 2, (x, y + 5), (x + 1, y + 11), (x + 5, y + 13))
                else:
                    self.poly(light, (x - 8, y - 6), (x, y - 20), (x + 9, y - 6))
                self.fruit(x, y, 12, 10, dark, light)
                if kind == "garlic":
                    for dx in (-6, 6, 0):
                        self.fruit(x + dx, y + 1, 5.5, 9, dark, light)
                elif kind == "onion":
                    for side in (-1, 1):
                        self.line(dark, 1.1, (x, y - 12), (x + side * 4, y - 2), (x + side * 2, y + 8))
            elif kind == "daikon":
                self.oval(x, y - 3, 9, 12, "#bdd6a8")
                self.oval(x - 1, y - 4, 7.5, 12, "#fffef0")
                self.oval(x, y - 10, 8, 4, "#e1efad")
                self.line("#fffef0", 2, (x, y + 6), (x - 1, y + 11), (x + 2, y + 14))
                for dy in (-6, -2, 2):
                    self.line("#c3d7a2", 1.1, (x + 2, y + dy), (x + 6, y + dy - 1))
            else:
                dark, light = "#df611e", "#ff9927"
                self.poly(
                    dark, (x - 9, y - 5), (x + 9, y - 6), (x + 6, y + 4), (x - lean, y + 13), (x - 7, y + 3)
                )
                self.oval(x, y - 6, 9, 6, dark)
                self.oval(x - 1, y - 7, 8, 5, light)
                self.poly(light, (x - 8, y - 6), (x + 5, y - 5), (x - lean, y + 11), (x - 7, y))
                self.line(dark, 1.4, (x - 7, y - 3), (x - 1, y - 2))
                self.line(dark, 1.4, (x + 4, y + 1), (x, y + 2))
                self.line("#fff3bb", 1.4, (x - 5, y - 8), (x - 2, y - 9))

    def grain(self, kind):
        if kind == "corn":
            for x, y in ((33, 51), (63, 51), (48, 63)):
                self.line("#427c28", 3, (x, y), (x, y - 37))
                for d in (-1, 1):
                    self.leaf(x, y - 17, x + 16 * d, y - 36, 4)
                self.oval(x, y - 20, 8, 16, "#db8e13")
                for row in range(7):
                    for dx in (-4.5, 0, 4.5):
                        if row == 0 and dx:
                            continue
                        self.oval(x + dx, y - 33 + row * 4, 2.1, 2, "#ffed76" if dx < 0 else "#ffc328")
                for d in (-1, 1):
                    self.leaf(x, y + 1, x + 12 * d, y - 20, 4.7, "#438430", "#93c637")
            return

        rice = kind == "rice"
        for x, y, side in ((24, 55, -1), (39, 51, -1), (57, 52, 1), (73, 57, 1), (46, 66, -1), (56, 64, 1)):
            h = y - 31 - x % 9
            self.line("#af8029", 2, (x, y), (x + side * 2, h))
            self.leaf(x, y, x - side * 10, y - 22, 3, "#49923b", "#8dc030")
            self.leaf(x, y, x + side * 12, y - 16, 3, "#82a326", "#c4cb42")
            if rice:
                self.line(
                    "#a68c29",
                    1.6,
                    (x, h + 10),
                    (x + 4 * side, h),
                    (x + 10 * side, h + 1),
                    (x + 15 * side, h + 10),
                )
                for k in range(5):
                    self.oval(x + (4 + k * 2.6) * side, h + 3 + k * k * 0.6, 1.9, 4, "#eebc3e")
            else:
                for k in range(4):
                    a, b = x + side * k, h + 12 - k * 5
                    for d in (-1, 1):
                        self.leaf(a, b, a + 6 * d, b - 7, 2.6, "#dd9020", "#ffce48")
                        if kind == "barley":
                            self.line("#c98929", 0.9, (a + 5 * d, b - 6), (a + 8 * d, b - 15))
                self.leaf(x + side * 3, h - 2, x + side * 5, h - 12, 2.7, "#e79f1e", "#ffe279")

    def berries(self, kind):
        if kind == "grape":
            for x, y in ((34, 29), (63, 32), (47, 46)):
                self.line("#724429", 2, (x, y), (x - 3, y - 11), (x + 6, y - 15))
                self.foliage(x, y, 17)
                for dx, dy in ((-10, 1), (0, -2), (10, 1), (-6, 9), (6, 9), (0, 18)):
                    self.fruit(x + dx, y + dy, 6.6, 7, "#603091", "#a061ce")
            return
        for x, y in ((48, 32), (28, 47), (67, 48), (46, 60)):
            self.foliage(x, y - 7, 15)
            if kind == "strawberry":
                self.poly(
                    "#ba1743", (x - 11, y - 4), (x + 11, y - 4), (x + 8, y + 6), (x, y + 14), (x - 8, y + 6)
                )
                self.oval(x, y - 2, 11, 8, "#e62449")
                self.poly("#fc4260", (x - 10, y - 4), (x + 7, y - 4), (x - 1, y + 12), (x - 8, y + 4))
                for dx, dy in ((-6, -3), (0, -2), (5, -3), (-4, 3), (3, 3), (0, 8)):
                    self.oval(x + dx, y + dy, 0.9, 1.4, "#ffefa5")
                self.star(x, y - 9, 8, "#408333")
            elif kind == "blueberry":
                for dx, dy in ((-7, 2), (6, 4), (1, -6)):
                    self.fruit(x + dx, y + dy, 6.9, 6.8, "#283a86", "#5985e4")
                    self.star(x + dx + 1, y + dy - 1, 3.6, "#243c80")
            elif kind == "cherry":
                for d in (-1, 1):
                    self.line("#5c7927", 1.6, (x, y - 13), (x + 7 * d, y + 5))
                    self.fruit(x + 7 * d, y + 5, 6.6, 7, "#971833", "#d92b43")
            else:
                self.fruit(x, y, 12, 10, "#c53220", "#fa5430")
                self.star(x, y - 8, 8, "#287443")
                self.line("#367332", 2, (x, y - 8), (x + 3, y - 14))

    def blossom(self, x, y, radius, color, petals, shade="#e89a23"):
        for i in range(petals):
            t = 2 * pi * i / petals
            self.leaf(x, y, x + radius * cos(t), y + radius * sin(t), radius * 3 / petals, shade, color)
        self.oval(x, y, radius * 0.48, radius * 0.48, "#844627")
        for dx, dy in ((-3, 0), (0, -3), (3, 0), (0, 3)):
            self.oval(x + dx, y + dy, 1, 1, "#e4a340")

    def stalks(self, kind, seed):
        for i, (x, y) in enumerate(((49, 22), (26, 37), (70, 39))):
            if kind == "special":
                y += seed[6 + i] % 10
            self.line("#49752b", 3, (x, 61), (x, y))
            self.leaf(x, 60, x - 14, 45, 5)
            self.leaf(x, 55, x + 13, 40, 5)
            if kind == "cotton":
                self.star(x, y + 8, 14, "#9a572a")
                for dx, dy in ((-6, 2), (6, 3), (0, -5)):
                    self.fruit(x + dx, y + dy, 8, 9, "#d4dad9", "#fffffb")
            elif kind == "sunflower":
                self.blossom(x, y, 16, "#ffde36", 14)
            else:
                # 站点可新增品种，按标识稳定分配花形、果串、颜色和株高。
                color = tuple(90 + n % 165 for n in seed[:3])
                shade = tuple(int(v * 0.62) for v in color)
                size = 11 + seed[3] % 6
                if seed[5] % 3 == 0:
                    self.blossom(x, y, size, color, 5 + seed[4] % 5, shade)
                elif seed[5] % 3 == 1:
                    for dx, dy in ((-6, 4), (6, 4), (0, -5)):
                        self.fruit(x + dx, y + dy, size * 0.48, 6 + seed[4] % 5, shade, color)
                else:
                    for dx in (-8, 8, 0):
                        self.leaf(x, y + 10, x + dx, y - size + abs(dx), 5 + seed[4] % 4, shade, color)

    def vegetables(self, kind):
        for x, y in ((48, 33), (27, 48), (65, 52), (45, 62)):
            self.foliage(x, y - 5, 17)
            if kind == "mushroom":
                self.oval(x, y + 4, 5, 9, "#fff3ce")
                self.oval(x, y - 5, 12, 8, "#9b4928")
                self.oval(x - 1, y - 7, 11, 6, "#cc7037")
                for dx in (-5, 0, 5):
                    self.oval(x + dx, y - 7 - dx % 3, 1.7, 1.3, "#ffe4ad")
            elif kind in ("potato", "sweetpotato"):
                if kind == "potato":
                    self.fruit(x, y, 13, 9, "#b57931", "#edbb63")
                    for dx, dy in ((1, -5), (6, 3), (-4, 4)):
                        self.oval(x + dx, y + dy, 1.3, 1, "#b57736")
                else:
                    self.leaf(x - 16, y + 7, x + 16, y - 8, 10, "#943559", "#cf5777")
                    self.line("#ffb597", 1.6, (x - 7, y), (x - 2, y - 4))
            elif kind == "pea":
                self.leaf(x - 12, y + 10, x + 13, y - 12, 8, "#38832e", "#95cf43")
                for k in (-6, 0, 6):
                    self.oval(x + k, y - k * 0.8, 3.3, 3.5, "#d1ef7b")
            elif kind == "soybean":
                for d in (-1, 1):
                    self.leaf(x, y - 13, x + 11 * d, y + 11, 6.5, "#b1762e", "#e7b44d")
                    for k in (3, 7):
                        self.fruit(x + d * k, y - 6 + (k - 3) * 2.4, 4.3, 4.6, "#cb8524", "#ffe27a")
            elif kind == "chili":
                self.poly(
                    "#c62221",
                    (x - 5, y - 10),
                    (x + 6, y - 9),
                    (x + 4, y + 4),
                    (x - 2, y + 10),
                    (x - 13, y + 13),
                    (x - 4, y + 3),
                )
                self.oval(x, y - 5, 6, 7, "#f74023")
                self.line("#ff9a46", 2, (x - 3, y - 8), (x - 4, y + 1))
                self.star(x, y - 11, 6, "#317431")
            elif kind == "pepper":
                for dx in (-6, 6, 0):
                    self.fruit(x + dx, y, 6, 10, "#1d7738", "#8dcf39")
                self.star(x, y - 10, 7, "#206837")
            elif kind == "cucumber":
                self.fruit(x, y, 7, 14, "#18673d", "#57ad3c")
                for dy in (-3, 3, 8):
                    self.oval(x + 1, y + dy, 1, 1, "#b7de67")
            else:
                self.oval(x + 1, y - 5, 6, 9, "#592273")
                self.fruit(x - 2, y + 3, 9, 10, "#472265", "#8742ae")
                self.star(x + 2, y - 12, 7, "#48672b")

    def leafy(self, kind):
        for x, y in ((47, 37), (25, 50), (69, 51), (47, 61)):
            if kind in ("cauliflower", "broccoli"):
                self.foliage(x, y + 7, 17)
                colors = ("#dbd59b", "#fff3bf") if kind == "cauliflower" else ("#155a35", "#38984d")
                for dx, dy in ((-7, -7), (8, -6), (0, -13), (0, -3)):
                    self.fruit(x + dx, y + dy, 7.4, 7, *colors)
            elif kind == "cabbage":
                self.fruit(x, y - 4, 14, 13, "#38853e", "#b4d956")
                self.leaf(x - 1, y + 8, x + 13, y - 8, 6, "#418b47", "#8dbe44")
                self.leaf(x + 5, y + 8, x - 14, y - 7, 6, "#307647", "#74b33e")
            elif kind == "lettuce":
                for dx, dy in ((-9, -5), (9, -5), (0, -10), (-4, 0), (5, 0)):
                    self.oval(x + dx, y + dy, 6, 8, "#459240")
                    self.oval(x + dx, y + dy - 2, 5.4, 6, "#86c640")
                    self.line("#d9eb77", 1.4, (x, y + 6), (x + dx, y + dy - 3))
            else:
                for dx, dy in ((0, -23), (-9, -17), (10, -16), (-5, -12), (5, -11)):
                    self.leaf(x, y + 6, x + dx, y + dy, 6, "#3d8838", "#91c840")
                    self.line("#e6f5b3", 3, (x, y + 6), (x + dx * 0.8, y + dy * 0.55))

    def orchard(self, kind):
        self.line("#784326", 7, (48, 64), (48, 25))
        for x, y in ((48, 21), (32, 32), (65, 32), (48, 40)):
            self.oval(x, y, 19, 16, "#347944")
            self.oval(x - 2, y - 4, 16, 12, "#63ae3c")
        for x, y in ((45, 16), (26, 30), (67, 26), (45, 39), (65, 45), (32, 46)):
            self.leaf(x, y - 5, x + 9, y - 12, 3)
            if kind == "peach":
                self.fruit(x - 3, y, 5, 7, "#e5685b", "#ffb086")
                self.fruit(x + 3, y, 5, 7, "#ef8468", "#ffd1a5")
            elif kind == "apple":
                self.fruit(x, y, 7, 6, "#ae2823", "#f44b31")
                self.line("#703c25", 1.5, (x, y - 4), (x - 1, y - 9))
            else:
                self.fruit(x, y, 7, 7, "#d66b12", "#ffad20")

    def melons(self, kind):
        self.foliage(46, 55, 30)
        for x, y in ((32, 44), (64, 47), (45, 59)):
            if kind == "pumpkin":
                for dx in (-9, 9, -5, 5, 0):
                    self.fruit(x + dx, y, 7, 12 - abs(dx) * 0.25, "#d46318", "#ff9921")
                self.line("#59772c", 3, (x, y - 10), (x - 2, y - 16), (x + 3, y - 18))
            elif kind == "pineapple":
                self.foliage(x, y - 11, 17)
                self.fruit(x, y, 11, 14, "#d5851e", "#ffcd42")
                for k in (-5, 0, 5):
                    self.line("#da8b1d", 1.2, (x - 8, y + k - 4), (x, y + k + 2), (x + 8, y + k - 4))
            elif kind == "melon":
                self.fruit(x, y, 12, 15, "#bd8737", "#ffdc75")
                for offset in (-6, 0, 6):
                    for d in (-1, 1):
                        self.line("#f5b849", 1.4, (x - 8, y + offset - 5 * d), (x + 8, y + offset + 5 * d))
                self.line("#678536", 2, (x, y - 14), (x + 2, y - 17), (x + 6, y - 16))
            else:
                self.fruit(x, y, 16, 13, "#16683c", "#64bb53")
                for dx in (-9, 0, 9):
                    self.line(
                        "#16683c",
                        2,
                        (x + dx * 0.5, y - 11),
                        (x + dx, y - 6),
                        (x + dx - 2, y),
                        (x + dx, y + 4),
                        (x + dx * 0.5, y + 10),
                    )


def bed_icon(code, name, state, width, height):
    """返回一块透明底地块。生长期保留作物本身的辨识特征，成熟时植株更饱满。"""
    bed = _Bed()
    bed.soil(state == "locked")
    if state not in ("locked", "empty"):
        kind = crop_kind(code, name)
        bed.oval(48, 57, 28, 10, "#91572c")
        bed.zoom = 1 if state == "ripe" else 0.82
        if kind in ("carrot", "daikon", "radish", "onion", "garlic"):
            bed.roots(kind)
        elif kind in ("corn", "wheat", "barley", "rice"):
            bed.grain(kind)
        elif kind in ("strawberry", "tomato", "cherry", "blueberry", "grape"):
            bed.berries(kind)
        elif kind in ("cotton", "sunflower", "special"):
            bed.stalks(kind, sha256((code + "/" + name).encode()).digest())
        elif kind in ("cabbage", "cauliflower", "broccoli", "lettuce", "bokchoy"):
            bed.leafy(kind)
        elif kind in ("apple", "orange", "peach"):
            bed.orchard(kind)
        elif kind in ("pumpkin", "melon", "watermelon", "pineapple"):
            bed.melons(kind)
        else:
            bed.vegetables(kind)
    return bed.image.resize((width, height), Image.Resampling.LANCZOS)
