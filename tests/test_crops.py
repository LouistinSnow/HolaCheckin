"""离线检查农场与种子商店共用的作物图案。"""

from hashlib import sha256
from unittest import TestCase

from ui.crops import _NAMES, bed_icon, crop_kind


class CropIconTests(TestCase):
    def test_crop_names_and_codes(self):
        for kind, names in _NAMES.items():
            with self.subTest(kind=kind):
                self.assertEqual(crop_kind(kind.upper(), ""), kind)
                for name in names:
                    self.assertEqual(crop_kind("", name), kind)
        self.assertEqual(crop_kind("", "有机樱桃萝卜"), "radish")
        self.assertEqual(crop_kind("", "金色大麦"), "barley")
        self.assertEqual(crop_kind("bell_pepper", ""), "pepper")
        self.assertEqual(crop_kind("", "Sweet Potato"), "sweetpotato")

    def test_distinct_beds_at_display_size(self):
        images = {}
        cases = [("", "", "empty"), ("", "", "locked")]
        cases.extend(
            (kind, names[0], state)
            for kind, names in _NAMES.items()
            for state in ("growing", "ripe")
        )
        for case in cases:
            with self.subTest(case=case):
                image = bed_icon(*case, 96, 90)
                self.assertEqual(image.size, (96, 90))
                self.assertEqual(image.getpixel((0, 0))[3], 0)
                digest = sha256(image.tobytes()).digest()
                self.assertNotIn(digest, images, f"{case} 与 {images.get(digest)} 图案相同")
                images[digest] = case

    def test_custom_crops_are_stable_and_distinguishable(self):
        def pixels(code):
            return bed_icon(code, "新品种", "ripe", 144, 135).tobytes()

        self.assertEqual(pixels("aurora"), pixels("aurora"))
        self.assertNotEqual(pixels("aurora"), pixels("mint"))
