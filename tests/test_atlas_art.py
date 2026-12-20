"""覆盖站点当前所有作物、四个水域以及后续新增品种的降级行为。"""

from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from ui import atlas_art as art


class AtlasArtTests(TestCase):
    def test_original_sheets_cover_every_code_and_stay_in_bounds(self):
        self.assertEqual(set(art.CROPS), set((
            "radish potato corn tomato strawberry pumpkin cabbage wheat eggplant peas grape "
            "watermelon linguo gangguo moonberry dewmelon starpepper gift:stardew"
        ).split()))
        regions = {
            "brook": "crucian carp bitterling loach goldtail redcarp",
            "marsh": "bream perch tench gudgeon jadefish goldtench",
            "falls": "trout minnow stonefish char redtrout rainbow",
            "moon": "catfish eel whitefish blackcarp mooncarp starfish",
        }
        self.assertEqual({c: s[0] for c, s in art.FISH.items()},
                         {c: f"fish-{key}-v1.webp" for key, fish in regions.items() for c in fish.split()})
        sheets = {name: art._sheet(name) for name in {s[0] for s in (*art.CROPS.values(), *art.FISH.values())}}
        self.assertEqual(len(sheets), 6)
        icons = set()
        for code, sprite in {**art.CROPS, **art.FISH}.items():
            with self.subTest(code=code):
                name, x, y, w, h = sprite
                self.assertTrue(0 <= x < x+w <= sheets[name].width and 0 <= y < y+h <= sheets[name].height)
                icon = art.thumbnail(sprite, 48, 36)
                self.assertEqual(icon.size, (48, 36))
                self.assertTrue(icon.getbbox())
                self.assertEqual(icon.getchannel("A").getextrema(), (0, 255))
                self.assertNotIn(icon.tobytes(), icons)
                icons.add(icon.tobytes())
        self.assertEqual(len(icons), 42)

    def test_unknown_codes_and_unavailable_images_never_show_another_species(self):
        with patch.object(Image, "open", side_effect=OSError) as open_file:
            for index in (art.CROPS, art.FISH):
                for code in ("future", "../../image", "https://example.invalid/any.webp"):
                    self.assertIsNone(art.thumbnail(index.get(code), 42, 31).getbbox())
            open_file.assert_not_called()
            self.assertIsNone(art.thumbnail(("missing.webp", 1, 2, 3, 4), 42, 31).getbbox())
            open_file.assert_called_once_with(art.HERE / "missing.webp")
