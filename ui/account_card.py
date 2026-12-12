"""将站点返回的装扮标识映射为桌面端的账户卡面和头像，不请求第三方图片。"""

from hashlib import sha256
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from ui.dpi import font, px
from ui.notices import fit
from ui.theme import PAPER


PALETTES = (
    ("#084c41", "#12856c", "#ffdf91"),
    ("#202e5a", "#5c6ab9", "#ffde94"),
    ("#4c2858", "#a64e79", "#ffe8ba"),
    ("#164061", "#198694", "#d8fff2"),
    ("#583930", "#b85b38", "#ffdf85"),
    ("#332660", "#7854aa", "#ffc5d2"),
)


def card_art(width, height, key):
    """在目标像素尺寸绘制渐变、星点和层叠远景。同款在刷新和重启后保持一致。"""
    seed = sha256(key.encode()).digest()
    palette = 0 if key in ("", "default") else 1 + seed[0] % (len(PALETTES) - 1)
    dark, light, sun = PALETTES[palette]
    image = Image.new("RGB", (2, 1), dark)
    image.putpixel((1, 0), tuple(bytes.fromhex(light[1:])))
    image = image.resize((width, height), Image.Resampling.BILINEAR)
    pen = ImageDraw.Draw(image, "RGBA")
    x, y = int(width * .79), int(height * .34)
    for ratio, fill in ((.33, "#ffffff12"), (.25, "#ffffff26"), (.17, sun)):
        radius = round(height * ratio)
        pen.ellipse((x-radius, y-radius, x+radius, y+radius), fill)
    for i in range(0, 30, 3):
        u = round(width * (.45 + .52 * seed[i] / 255))
        v = round(height * (.09 + .46 * seed[i+1] / 255))
        r = max(2, round(height * (.009 + seed[i+2] / 15000)))
        pen.polygon([(u, v-r), (u+r//3, v-1), (u+r, v), (u+1, v+1),
                     (u, v+r), (u-1, v+1), (u-r, v), (u-1, v-1)], fill="#ffffffbc")
    for cx, cy, rx, ry, color in (
        (1.08, 1.32, .58, 1.03, dark + "99"),
        (.54, 1.25, .40, .70, "#ffffff16"),
        (.95, 1.34, .46, .78, dark + "aa"),
        (.38, 1.32, .47, .62, dark + "60"),
    ):
        pen.ellipse(((cx-rx)*width, (cy-ry)*height, (cx+rx)*width, (cy+ry)*height), color)
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width-1, height-1), radius=px(15), fill=255)
    image.putalpha(mask)
    return image


def avatar_art(size, key):
    """基础头像按站点标识绘制。其他款式用标识生成固定配色和脸部细节。"""
    seed = sha256(key.encode()).digest()
    image = Image.new("RGBA", (200, 200))
    draw = ImageDraw.Draw(image)
    ink = "#253e3c"
    bg = ("#d6f5d6", "#ffe1ca", "#c3e9f9", "#dfdafc", "#ffe1eb")[seed[0] % 5]
    draw.ellipse((0, 0, 199, 199), fill=bg, outline="white", width=7)
    kind = key.casefold()
    if "owl" in kind:
        draw.polygon([(31, 44), (100, 68), (169, 44), (161, 124), (39, 124)], fill="#81513c")
        draw.ellipse((35, 65, 165, 171), fill="#ad704b")
        for cx in (71, 129):
            draw.ellipse((cx-32, 69, cx+32, 134), fill="#fff5d8")
        draw.polygon([(88, 126), (100, 143), (112, 126)], fill="#ffd356")
    else:
        if "cat" in kind:
            draw.polygon([(33, 97), (39, 36), (80, 71), (120, 71), (161, 36), (167, 97)], fill="#fff8eb")
            draw.polygon([(43, 80), (46, 53), (66, 72)], fill="#f29a83")
            draw.polygon([(157, 80), (154, 53), (134, 72)], fill="#f29a83")
        elif kind in ("sprout", "default", ""):
            draw.line((100, 85, 100, 51), fill="#187050", width=9)
            draw.ellipse((46, 29, 101, 61), fill="#399c65")
            draw.ellipse((99, 19, 146, 54), fill="#85bd4a")
        else:
            draw.polygon([(64, 71), (56, 34), (85, 51), (100, 24),
                          (115, 51), (144, 34), (136, 71)], fill="#eba535")
        draw.ellipse((29, 61, 171, 166), fill="#fff8eb")
        for cx in (52, 148):
            draw.ellipse((cx-11, 120, cx+11, 132), fill="#ffb3a1")
        draw.arc((85, 111, 115, 140), 18, 162, fill=ink, width=5)
    for cx in (71, 129):
        draw.ellipse((cx-8, 96, cx+8, 116), fill=ink)
        draw.ellipse((cx-4, 98, cx+1, 103), fill=PAPER)
    return image.resize((size, size), Image.Resampling.LANCZOS)


class AccountCard(tk.Canvas):
    """可缩放的余额卡，金额变化只需更新文字。"""

    def __init__(self, parent, balance):
        super().__init__(parent, bg=PAPER, height=px(162), width=1, highlightthickness=0)
        self.profile = {}
        self.balance = balance
        self.art_key = None
        balance.trace_add("write", self.render)
        self.bind("<Configure>", self.render)
        self.hola_scale = self.render

    def render(self, *_):
        width, height = self.winfo_width(), px(162)
        self.configure(height=height)
        if width < px(200):
            return
        data = self.profile
        art_key = width, height, data.get("cardKey", ""), data.get("avatarKey", "")
        if art_key != self.art_key:
            self.art_key = art_key
            self.art = ImageTk.PhotoImage(card_art(width, height, art_key[2]))
            self.avatar = ImageTk.PhotoImage(avatar_art(px(52), art_key[3]))
        self.delete("all")
        self.create_image(0, 0, anchor="nw", image=self.art)
        self.create_image(px(20), px(17), anchor="nw", image=self.avatar)
        name = data.get("displayName") or data.get("userName") or "果果账户"
        login = data.get("userName")
        subtitle = "@" + login if login and login != name else ""
        self.create_text(px(85), px(31 if subtitle else 43), anchor="w", fill=PAPER,
                         text=fit(name, font(self, 18, True), width-px(190)), font=font(self, 18, True))
        if subtitle:
            self.create_text(px(85), px(55), anchor="w", fill="#e9fff5", font=font(self, 13),
                             text=fit(subtitle, font(self, 13), width-px(190)))
        self.create_text(px(22), px(94), text="可用余额", anchor="w", fill="#e6fff3", font=font(self, 13))
        amount = self.balance.get()
        face = font(self, 29 if len(amount) <= 16 else 20, True)
        self.create_text(px(20), px(126), text=amount, anchor="w", fill=PAPER, font=face)
        names = [s for s in (data.get("cardName"), data.get("avatarName")) if s]
        caption = "  ·  ".join(names)
        if caption:
            room = width - face.measure(amount) - px(60)
            self.create_text(width-px(20), px(133), text=fit(caption, font(self, 12), room),
                             anchor="e", fill="#ffffff", font=font(self, 12))
