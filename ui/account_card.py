"""果果账户与消息中心共用站点的装扮编号和头像，卡面是网页图层在桌面比例下的静态渲染。"""

from functools import lru_cache
import json
from pathlib import Path
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from ui.dpi import font, px
from ui.notices import fit
from ui.theme import palette


SKINS = Path(__file__).parent / "messages" / "skins"
WALLET = SKINS / "wallet"


@lru_cache(maxsize=1)
def designs():
    """只允许本地资源清单中的编号，站点返回的字符串不能直接用作文件名。"""
    try:
        catalog = json.loads((WALLET / "index.json").read_text(encoding="utf-8"))
        return catalog["colors"], catalog["faces"], {p.stem: p for p in SKINS.glob("av-*.webp")}
    except (OSError, KeyError, ValueError):
        return {}, [], {}


@lru_cache(maxsize=4)
def resource(path):
    try:
        with Image.open(path) as image:
            return image.convert("RGB")
    except OSError:
        return None


def card_art(width, height, key):
    """图案保持原比例，宽屏时只延长左侧留给账户文字的底色。"""
    colors, _, _ = designs()
    key = key if key in colors else "default"
    plate = resource(WALLET / (key + ".webp"))
    if plate is None:
        image = Image.new("RGB", (width, height), "#e4ebe2")
        ink = "#213d31"
    else:
        ink = colors.get(key, "#213d31")
        w = min(width, round(plate.width * height / plate.height))
        split = plate.width // 5
        right = plate.crop((split, 0, plate.width, plate.height))
        left = plate.crop((0, 0, split, plate.height))
        right_width = round(w * right.width / plate.width)
        image = Image.new("RGB", (width, height))
        image.paste(left.resize((width - right_width, height), Image.Resampling.BILINEAR))
        image.paste(right.resize((right_width, height), Image.Resampling.LANCZOS), (width - right_width, 0))
    if palette.dark:
        ink = palette.INK
        shade = Image.linear_gradient("L").rotate(90).resize((width, height))
        shade = shade.point(lambda x: min(233, 50 + (255 - x) * 1.55))
        image.paste(palette.BG, (0, 0, width, height), shade)
    mask = Image.new("L", (width * 2, height * 2))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width * 2 - 1, height * 2 - 1), px(30), fill=255)
    image.putalpha(mask.resize(image.size, Image.Resampling.LANCZOS))
    return image, ink


def avatar_art(size, key):
    """商城款使用 256 像素原图。基础头像来自网页同款表情的十列图集。"""
    _, faces, portraits = designs()
    portrait = resource(portraits[key]) if key in portraits else None
    if portrait is None:
        sheet = resource(WALLET / "faces.webp")
        if sheet and faces:
            if key == "bunny":
                key = "rabbit"
            row, col = divmod(faces.index(key) if key in faces else 0, 10)
            side = sheet.width // 10
            portrait = sheet.crop((col * side, row * side, (col+1) * side, (row+1) * side))
        else:
            portrait = Image.new("RGB", (size, size), "#d9f4e8")
    image = portrait.resize((size * 3, size * 3), Image.Resampling.LANCZOS)
    bounds = (0, 0, image.width - 1, image.height - 1)
    ImageDraw.Draw(image).ellipse(bounds, outline=palette.PAPER, width=px(5))
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).ellipse(bounds, fill=255)
    image.putalpha(mask)
    return image.resize((size, size), Image.Resampling.LANCZOS)


class AccountCard(tk.Canvas):
    """可缩放的余额卡，金额变化只需更新文字。"""

    def __init__(self, parent, balance):
        super().__init__(parent, bg=palette.PAPER, height=px(162), width=1, highlightthickness=0)
        self.profile = {}
        self.balance = balance
        self.art_key = None
        balance.trace_add("write", self.render)
        self.bind("<Configure>", self.render)
        self.hola_scale = self.render

    def hola_theme(self):
        self.art_key = None

    def render(self, *_):
        width, height = self.winfo_width(), px(162)
        self.configure(height=height)
        if width < px(200):
            return
        data = self.profile
        art_key = width, height, data.get("cardKey", ""), data.get("avatarKey", "")
        if art_key != self.art_key:
            self.art_key = art_key
            plate, self.ink = card_art(width, height, art_key[2])
            self.art = ImageTk.PhotoImage(plate, master=self)
            self.avatar = ImageTk.PhotoImage(avatar_art(px(52), art_key[3]), master=self)
        self.delete("all")
        self.create_image(0, 0, anchor="nw", image=self.art)
        self.create_image(px(20), px(17), anchor="nw", image=self.avatar)
        name = data.get("displayName") or data.get("userName") or "果果账户"
        login = data.get("userName")
        subtitle = "@" + login if login and login != name else ""
        room = max(px(120), width - px(290))
        self.create_text(px(85), px(31 if subtitle else 43), anchor="w", fill=self.ink,
                         text=fit(name, font(self, 18, True), room), font=font(self, 18, True))
        if subtitle:
            self.create_text(px(85), px(55), anchor="w", fill=self.ink, font=font(self, 13),
                             text=fit(subtitle, font(self, 13), room))
        caption = "   ·   ".join(s for s in ("可用余额", data.get("cardName"), data.get("avatarName")) if s)
        self.create_text(px(22), px(94), text=fit(caption, font(self, 13), room + px(65)),
                         anchor="w", fill=self.ink, font=font(self, 13))
        amount = self.balance.get()
        face = font(self, 29 if len(amount) <= 16 else 20, True)
        self.create_text(px(20), px(126), text=amount, anchor="w", fill=self.ink, font=face)
