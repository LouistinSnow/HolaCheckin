"""Hola 图鉴原图。按网页 SVG 的 viewBox 取图，API 的品种编号只用于查表。"""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps


HERE = Path(__file__).parent / "atlas"
FARM = "farm-sprites-Bb0xYMZ3.webp"
# 网页农场图鉴使用紧密排版的图集，与 API 的旧版等宽格子不同。
# 每行依次为原图、左、上、宽、高，单位为原图像素。
CROPS = {
    "radish":       (FARM, 4, 836, 91, 108),
    "potato":       (FARM, 4, 420, 196, 148),
    "corn":         (FARM, 212, 836, 103, 108),
    "tomato":       (FARM, 420, 836, 108, 105),
    "strawberry":   (FARM, 628, 836, 108, 105),
    "pumpkin":      (FARM, 836, 836, 108, 108),
    "cabbage":      (FARM, 212, 420, 196, 140),
    "wheat":        (FARM, 420, 420, 196, 143),
    "eggplant":     (FARM, 836, 420, 196, 147),
    "peas":         (FARM, 628, 420, 196, 156),
    "grape":        (FARM, 1044, 420, 196, 140),
    "watermelon":   (FARM, 4, 628, 196, 135),
    "linguo":       (FARM, 212, 628, 196, 141),
    "gangguo":      (FARM, 420, 628, 196, 134),
    "moonberry":    (FARM, 628, 628, 196, 145),
    "dewmelon":     (FARM, 836, 628, 196, 140),
    "starpepper":   (FARM, 1044, 628, 196, 140),
    "gift:stardew": ("starfruit.webp", 0, 0, 512, 512),
}

FISH = {
    "crucian":    ("fish-brook-v1.webp", 40, 111, 472, 323),
    "carp":       ("fish-brook-v1.webp", 531, 120, 514, 291),
    "bitterling": ("fish-brook-v1.webp", 1095, 134, 406, 274),
    "loach":      ("fish-brook-v1.webp", 12, 653, 532, 179),
    "goldtail":   ("fish-brook-v1.webp", 545, 579, 423, 292),
    "redcarp":    ("fish-brook-v1.webp", 977, 537, 553, 380),
    "bream":      ("fish-marsh-v1.webp", 29, 92, 480, 348),
    "perch":      ("fish-marsh-v1.webp", 537, 115, 468, 298),
    "tench":      ("fish-marsh-v1.webp", 1034, 130, 477, 288),
    "gudgeon":    ("fish-marsh-v1.webp", 28, 644, 476, 212),
    "jadefish":   ("fish-marsh-v1.webp", 520, 559, 496, 369),
    "goldtench":  ("fish-marsh-v1.webp", 1033, 573, 477, 355),
    "trout":      ("fish-falls-v1.webp", 22, 143, 487, 249),
    "minnow":     ("fish-falls-v1.webp", 550, 184, 447, 206),
    "stonefish":  ("fish-falls-v1.webp", 1036, 145, 486, 276),
    "char":       ("fish-falls-v1.webp", 24, 610, 482, 251),
    "redtrout":   ("fish-falls-v1.webp", 534, 607, 467, 256),
    "rainbow":    ("fish-falls-v1.webp", 1019, 616, 502, 258),
    "catfish":    ("fish-moon-v1.webp", 12, 180, 539, 254),
    "eel":        ("fish-moon-v1.webp", 567, 180, 461, 275),
    "whitefish":  ("fish-moon-v1.webp", 1031, 184, 496, 233),
    "blackcarp":  ("fish-moon-v1.webp", 15, 565, 510, 300),
    "mooncarp":   ("fish-moon-v1.webp", 536, 590, 517, 296),
    "starfish":   ("fish-moon-v1.webp", 1065, 577, 461, 295),
}


@lru_cache(maxsize=2)
def _sheet(filename):
    with Image.open(HERE / filename) as source:
        return source.convert("RGBA")


@lru_cache(maxsize=160)
def thumbnail(sprite, width, height):
    """缓存与 Tk 窗口无关的透明缩略图。新物种或图片缺失时仍可查看文字。"""
    if sprite:
        name, x, y, w, h = sprite
        try:
            image = _sheet(name).crop((x, y, x+w, y+h))
            return ImageOps.pad(image, (width, height), method=Image.Resampling.LANCZOS)
        except OSError:
            pass
    return Image.new("RGBA", (width, height))
