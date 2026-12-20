"""The look: one theme for the page and every saved file, in the Haedo Labs™ design language. Color means one thing
(sapphire, and the neutrals), every text color reads on its ground, and a saved file fetches nothing."""
import hashlib
import re
import unittest
from xml.etree import ElementTree as ET

from collator import theme


def lum(hex_color):
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    n = int(hex_color[1:], 16)
    return 0.2126 * lin(n >> 16 & 255) + 0.7152 * lin(n >> 8 & 255) + 0.0722 * lin(n & 255)


def ratio(a, b):
    x, y = lum(a), lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


class ThemeTests(unittest.TestCase):
    def test_the_page_and_fold_in_the_logo(self):
        for name in ("logo.svg", "logo-square.svg", "mark.svg"):
            with self.subTest(name=name):
                svg = ET.parse(theme.BRAND / name).getroot()
                self.assertEqual(svg.get("viewBox"), "0 0 64 64")
                self.assertEqual(svg.find("{*}circle").attrib, {"cx": "32", "cy": "32", "r": "15.6", "fill": theme.SAPPHIRE})
                self.assertEqual(svg.find("{*}g").get("stroke"), "#ece7df")
                self.assertEqual([p.get("d") for p in svg.findall(".//{*}path")],
                                 ["M10 6L45.4272 6L54 14.5728L54 58L10 58Z",
                                  "M45.4272 6L45.4272 14.5728L54 14.5728"])
                tile = svg.find("{*}rect")
                if name == "mark.svg":
                    self.assertIsNone(tile)
                else:
                    self.assertIsNotNone(tile)
                    self.assertEqual(tile.get("fill"), "#111110")
                    self.assertEqual(tile.get("rx"), "14" if name == "logo.svg" else None)
        icon = (theme.BRAND / "logo-32.png").read_bytes()
        self.assertEqual(hashlib.sha256(icon).hexdigest(), "03f560537a6c0f5deaa09bf42d2861ab8fb76264edbe1759be342f0d980e2604")

    def test_every_text_color_reads_on_its_ground(self):
        for name, tokens in (("light", theme.LIGHT), ("dark", {**theme.LIGHT, **theme.DARK})):
            ground = tokens["--plane"]
            for token in ("--ink", "--ink-2", "--muted", "--brand-text", "--maker-text", "--warning", "--critical"):
                with self.subTest(theme=name, token=token):
                    self.assertGreaterEqual(ratio(tokens[token], ground), 4.5)

    def test_color_means_one_thing(self):
        """Sapphire and its text tint are the only colors; everything else is a neutral. No red, no green."""
        for tokens in (theme.LIGHT, theme.DARK):
            for token, value in tokens.items():
                if not re.fullmatch(r"#[0-9a-f]{6}", value):
                    continue
                r, g, b = (int(value[i:i + 2], 16) for i in (1, 3, 5))
                if value not in (theme.SAPPHIRE, "#3879e4"):
                    self.assertLessEqual(max(r, g, b) - min(r, g, b), 40, f"{token} {value} is not a neutral")

    def test_a_saved_file_carries_its_face_and_header_and_fetches_nothing(self):
        doc = theme.open_doc("Issue: a made-up question", "main { max-width: 900px; }") + "<h1>A made-up question</h1>" + theme.close_doc()
        self.assertIn("data:font/woff2;base64,", doc)
        self.assertIn('aria-label="Collator"', doc, "the name, drawn")
        self.assertIn('href="https://haedolabs.com/"', doc)
        self.assertIn('>By Haedo Labs™.</a>', re.sub(r'<span class="tm2">(™)</span>', r'\1', doc))
        self.assertIn("<title>Issue: a made-up question</title>", doc)
        self.assertNotRegex(doc, r"(src=|url\()[\"']?(https?:|/)", "nothing is fetched, from this computer or elsewhere")
        self.assertNotIn("lines.svg", doc, "the numbered lines stay off saved files")

    def test_the_mac_accent_reads_as_a_color(self):
        a = theme.accent()
        self.assertRegex(a["color"], r"^#[0-9a-f]{6}$")
        self.assertTrue(a["name"])


if __name__ == "__main__":
    unittest.main()
