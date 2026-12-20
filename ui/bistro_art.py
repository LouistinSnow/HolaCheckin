"""小馆原创插图与消息预览。图集坐标由稳定编号确定，不依赖当天的排序。"""
from base64 import b64encode
from io import BytesIO
from zlib import crc32
import tkinter as tk
from PIL import ImageTk

from ui.atlas_art import thumbnail
from ui.dpi import on_scale, px

MENU = ("soup noodles cake tart pumpkin carp dumplings rolls ice bream trout eel cabbage mash eggplant "
        "pastry minnow catfish garden chowder puffs skewers roast pockets velvet stew unagi braise fritters fishpot").split()
PLATES = {code: ("dishes.png", i % 5 * 229, i // 5 * 229, 229, 229) for i, code in enumerate(MENU)}


def portrait(code, special=False):
    seed = crc32(code.encode("utf8"))
    i = 10 + seed % 6 if special else {"shi": 0, "tao": 1, "che": 2}.get(code, 3 + seed % 7)
    return ("guests.png", round(i % 4 * 307.5), round(i // 4 * 319.5), 307, 319)


def picture(parent, art, size):
    node = tk.Canvas(parent, bg=parent.cget("bg"), bd=0, highlightthickness=0)

    def paint():
        side = px(size)
        bg = parent.cget("bg")
        node.configure(width=side, height=side, bg=bg)
        node.delete("all")
        node.photo = ImageTk.PhotoImage(thumbnail(art, side, side), master=node)
        node.create_image(0, 0, image=node.photo, anchor="nw")
        # 在控件上留圆角，让白底画片在深色模式也能和卡片衔接。
        r = side * .25
        for x, dx in ((0, 1), (side, -1)):
            for y, dy in ((0, 1), (side, -1)):
                node.create_polygon(x, y, x, y, x+r*dx, y, x+r*dx, y,
                                    x+.20*r*dx, y+.20*r*dy, x, y+r*dy, x, y+r*dy,
                                    fill=bg, outline=bg, smooth=True, splinesteps=16)

    on_scale(node, paint)
    return node


def postcard(title, lines, art):
    with BytesIO() as buffer:
        thumbnail(art, 224, 224).save(buffer, "PNG")
        photo = "data:image/png;base64," + b64encode(buffer.getvalue()).decode("ascii")
    return {"gameShare": dict(kind="bistro.report", title=title, lines=lines, image=photo)}
