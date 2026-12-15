"""桌面和消息中心共用同一套站点装扮，离线检查映射、图片解码和默认款。"""

import json
import re
from unittest import TestCase
from xml.etree import ElementTree

from ui.account_card import SKINS, WALLET, avatar_art, card_art, designs, resource


class AppearanceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        script = (SKINS / "artwork.js").read_text(encoding="utf-8")
        cls.art = json.loads(script.split("const SHOP_ART = ", 1)[1].strip().removesuffix(";"))

    def test_wallet_and_chat_keys_match(self):
        colors, faces, portraits = designs()
        self.assertEqual(set(colors), set(self.art["card"]))
        self.assertEqual(set(portraits), set(self.art["avatar"]))
        self.assertEqual(len(faces), 30)
        self.assertEqual(len(set(faces)), len(faces))
        self.assertEqual(len(portraits), 19)
        self.assertEqual(len(colors), 20)  # 包含默认卡面。
        for key, path in portraits.items():
            self.assertEqual(resource(path).size, (256, 256))
            self.assertEqual(avatar_art(64, key).getpixel((0, 0))[3], 0)
        self.assertEqual(len({avatar_art(56, key).tobytes() for key in faces}), len(faces))
        for key in colors:
            self.assertIsNotNone(resource(WALLET / (key + ".webp")))
            plate, ink = card_art(620, 162, key)
            self.assertEqual(plate.size, (620, 162))
            self.assertEqual(plate.getpixel((0, 0))[3], 0)
            self.assertEqual(ink, colors[key])
        self.assertNotEqual(colors["c-tide"], colors["c-courier"])

    def test_missing_keys_fall_back_without_resolving_server_paths(self):
        for key in ("", "../av-fox", "not-listed", "https://example.invalid/a.webp", "__proto__"):
            self.assertEqual(avatar_art(36, key).tobytes(), avatar_art(36, "sprout").tobytes())
            img, ink = card_art(510, 162, key)
            default, color = card_art(510, 162, "default")
            self.assertEqual((img.tobytes(), ink), (default.tobytes(), color))

    def test_only_local_decorative_assets(self):
        css = "\n".join(p.read_text(encoding="utf-8") for p in SKINS.glob("*.css"))
        self.assertNotRegex(css.lower(), r"@import|https?:|/web/|javascript:")
        self.assertEqual(set(re.findall(r"data-bubble-skin=([\w-]+)", css)), set(self.art["bubble"]))
        self.assertEqual(len(self.art["bubble"]), 19)
        self.assertEqual(set(re.findall(r"data-card-skin=([\w-]+)", css)), set(self.art["card"]))
        images = set(re.findall(r"url\((.*?)\)", css))
        allowed = set("span i svg g image circle defs mask rect clipPath use path ellipse linearGradient stop".split())
        for group in self.art.values():
            for item in group.values():
                svg = item if isinstance(item, str) else item["svg"]
                self.assertNotRegex(svg.lower(), r"\son\w+\s*=|https?:|javascript:|@import")
                for node in ElementTree.fromstring(svg).iter():
                    self.assertIn(node.tag, allowed)
                    href = node.get("href")
                    if href and not href.startswith("#"):
                        self.assertRegex(href, r"^skins/b-[a-z]+\.webp$")
                        images.add(href.split("/")[1])
        self.assertEqual(images, {p.name for p in SKINS.glob("*.webp") if not p.name.startswith("av-")})
        for name in images:
            self.assertIsNotNone(resource(SKINS / name))
